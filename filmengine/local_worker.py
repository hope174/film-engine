"""Speaks lines with Chatterbox, a voice model that runs on this computer.

This file is run by the separate Python that has Chatterbox installed (see
"Local voices.txt"), not by the film engine's own Python, so it must not
import anything from filmengine.

Chatterbox sometimes adds, drops or garbles words, most often on very short
lines. Every take is therefore listened back to with speech recognition, and
a poor one is made again. The best take is kept. A take also has to be clear
(recognition is sure of the words). The short hiss the model often puts before
the first word is cut off. voice-habits.json, next to server.json, can ask for
more care with certain voices: see HABITS below.

Loading the models is slow, so this stays running between films and takes
requests over a connection that only this computer can reach. It closes itself
after a few quiet minutes, or when asked to stop, which frees all its memory.

The speech recognition runs on the graphics card, which is much faster. If that
fails, it moves to the processor. Why each take was kept or made again is added
to take-log.txt, next to server.json.

    python local_worker.py server.json [turbo|regular]

It writes its port, key and process number to server.json once it is ready.
A request is {"jobs": [{"id", "text", "sample", "feeling", "path"}]} or {"stop": true}.
It answers "LINE <score> <id>" for every line finished, then "DONE".
"""

import difflib
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import warnings
from multiprocessing.connection import Listener

warnings.filterwarnings("ignore")

import numpy as np
import soundfile as sf
import torch
from chatterbox.tts import ChatterboxTTS
from faster_whisper import WhisperModel

# How strongly the feeling comes through ("exaggeration"), and how closely the
# voice keeps to its normal pacing ("cfg_weight").
FEELINGS = {
    "neutral": {"exaggeration": 0.5, "cfg_weight": 0.5},
    "tender": {"exaggeration": 0.35, "cfg_weight": 0.5},
    "cold": {"exaggeration": 0.25, "cfg_weight": 0.6},
    "angry": {"exaggeration": 0.8, "cfg_weight": 0.4},
    "furious": {"exaggeration": 1.05, "cfg_weight": 0.35},
}
# When a voice has its own recording for a feeling, the recording already carries it.
# Pushing hard on top of that distorts the voice.
OWN_RECORDING = {"exaggeration": 0.5, "cfg_weight": 0.5}
OWN_RECORDING_FURIOUS = {"exaggeration": 0.7, "cfg_weight": 0.45}
# How many passes regular Chatterbox takes to turn a line into sound. 10 is its own
# number. 5 was tried to save time, but the voices sounded somewhat robotic.
SOUND_PASSES = 10
TAKES = 8
CLARITY_TAKES = TAKES  # lower this to stop sooner when only clarity falls short
GOOD_ENOUGH = 0.92
CLEAR_ENOUGH = 0.8  # how sure recognition is of the words
CALMER_FROM, CALMER = 4, 0.65  # later takes vary less, which makes the words crisper
ACCENT_MODEL = "dima806/english_accents_classification"
TOO_BRITISH = 0.5
LEAD_IN = "Okay, wait. "
# Extra care for certain voices, read from voice-habits.json. It belongs to this
# computer, because it names the voices on it. Leave anything out to turn it off.
#   "not_british": samples whose names start like this are made again if they sound British.
#   "lead_in_voices", "lead_in_word": when a sample whose name starts like the first begins
#       a line by shouting the second, throwaway words are spoken first and then cut off,
#       because starting on a shout can make a strange noise.
#   "same_word": {"heard": "written"} for names that recognition spells differently.
HABITS = {"not_british": "", "lead_in_voices": "", "lead_in_word": "", "same_word": {}}


def load_habits(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            HABITS.update(json.load(f))
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        traceback.print_exc()


def has_habit(job, habit):
    start = HABITS[habit].lower()
    return bool(start) and os.path.basename(job["sample"]).lower().startswith(start)


SILENT_GAP = -42  # in dB below the peak: how quiet the cut after the lead-in must be
LOUDNESS = 0.09  # every line comes out equally loud; the script's volume words do the rest
KNEE, CEILING = 0.3, 0.48
IDLE_SECONDS = 60 * float(os.environ.get("FILM_VOICES_IDLE_MINUTES") or 5)


class Checker:
    """Speech recognition for checking takes: on the graphics card if it works there,
    otherwise on the processor. Set FILM_VOICES_CHECK=cpu to use only the processor."""

    def __init__(self, device):
        self.model, self.device = None, "cpu"
        if device == "cuda" and os.environ.get("FILM_VOICES_CHECK") != "cpu":
            try:
                self.model = WhisperModel("small.en", device="cuda", compute_type="int8_float16")
                self.device = "cuda"
            except Exception:
                traceback.print_exc()
        if self.model is None:
            self._use_processor()

    def _use_processor(self):
        self.model, self.device = WhisperModel("small.en", device="cpu", compute_type="int8"), "cpu"

    def transcribe(self, audio, **options):
        try:
            segments, info = self.model.transcribe(audio, **options)
            return list(segments), info  # the work, and any failure, happens while listing
        except Exception:
            if self.device == "cpu":
                raise
            traceback.print_exc()
            self._use_processor()
            return self.transcribe(audio, **options)


def words(text):
    found = re.sub(r"[^a-z0-9 ]", "", text.lower().replace("-", " ")).split()
    return [HABITS["same_word"].get(w, w) for w in found]


def trim(audio, rate):
    """Cut the quiet from both ends."""
    block = rate // 100
    n = len(audio) // block
    if n == 0:
        return audio
    level = np.sqrt((audio[:n * block].reshape(n, block) ** 2).mean(axis=1))
    loud = np.nonzero(level > max(level.max() * 0.03, 1e-4))[0]
    if len(loud) == 0:
        return audio
    return audio[max(0, loud[0] - 5) * block:(loud[-1] + 15) * block]


def cut_onset_hiss(audio, rate):
    """Chatterbox often starts with a short faint hiss, then a tiny gap, then the first
    word. Cut up to the gap. A real soft sound such as "f" runs into its word with no
    gap, so it is left alone. The start is then faded in, so nothing clicks."""
    block = rate // 100
    n = min(len(audio) // block, 100)
    if n < 20:
        return audio
    level = np.sqrt((audio[:n * block].reshape(n, block) ** 2).mean(axis=1))
    db = 20 * np.log10(level / max(level.max(), 1e-9) + 1e-9)
    start = 0
    for gap in range(3, min(45, n - 8)):
        if db[:gap].max() > -16:  # as loud as speech, so it is not just hiss
            break
        heard = db[:gap][db[:gap] > -50]
        if len(heard) and db[gap] < np.median(heard) - 9 and db[gap + 1:gap + 16].max() > -14:
            start = gap
    while start and start + 1 < n and db[start + 1] < db[start]:
        start += 1  # the quietest point of the gap
    audio = audio[start * block:].copy()
    fade = min(len(audio), rate * 25 // 1000)
    audio[:fade] *= np.linspace(0.0, 1.0, fade) ** 2
    return audio


def cut_lead_in(listener, audio, rate):
    """Cut off the lead-in, in the quietest spot before the shouted word. Returns None
    if there is no silent gap to cut in."""
    steps = int(len(audio) * 16000 / rate)
    resampled = np.interp(np.linspace(0, len(audio) - 1, steps), np.arange(len(audio)), audio)
    segments, _ = listener.transcribe(resampled.astype(np.float32), language="en", beam_size=5,
                                      condition_on_previous_text=False, word_timestamps=True)
    heard = [w for s in segments for w in s.words or []]
    block = rate // 100
    for before, word in zip(heard, heard[1:]):
        if not word.word.strip().lower().startswith(HABITS["lead_in_word"].lower()):
            continue
        low = int(max(before.end - 0.15, 0) * rate)
        high = min(int((word.start + 0.12) * rate), len(audio))
        levels = [np.sqrt((audio[k:k + block] ** 2).mean()) for k in range(low, high - block, block)]
        if not levels:
            return None
        quietest = int(np.argmin(levels))
        if 20 * np.log10(levels[quietest] / max(np.abs(audio).max(), 1e-9) + 1e-9) > SILENT_GAP:
            return None
        audio = trim(audio[low + quietest * block:], rate).copy()
        fade = min(len(audio), rate * 30 // 1000)
        audio[:fade] *= np.linspace(0.0, 1.0, fade) ** 2
        return audio
    return None


def even_loudness(audio):
    level = np.sqrt((audio ** 2).mean())
    if level > 0:
        audio = audio * (LOUDNESS / level)
    # Round off the few sharp peaks. Otherwise they force the whole film to be turned down.
    size = np.abs(audio)
    rounded = KNEE + (CEILING - KNEE) * np.tanh((size - KNEE) / (CEILING - KNEE))
    return np.where(size > KNEE, np.sign(audio) * rounded, audio).astype(np.float32)


def score(listener, audio, rate, text):
    """How well the words match (1.0 means every word was heard, once, in a sensible
    length of time), and how clear they were (how sure recognition was of them)."""
    temp_audio = audio.astype(np.float32)
    steps = int(len(temp_audio) * 16000 / rate)
    resampled = np.interp(np.linspace(0, len(temp_audio) - 1, steps),
                          np.arange(len(temp_audio)), temp_audio).astype(np.float32)
    segments, _ = listener.transcribe(resampled, language="en", beam_size=5, condition_on_previous_text=False,
                                      word_timestamps=True)
    segments = list(segments)
    heard = words(" ".join(s.text for s in segments))
    sure = sorted(w.probability for s in segments for w in s.words or [])
    # the average, pulled down by the least clear words, so one mumbled word counts
    clarity = (np.mean(sure) + np.mean(sure[:2])) / 2 if sure else 0.0
    wanted = words(text)
    match = difflib.SequenceMatcher(None, "".join(wanted), "".join(heard)).ratio()
    seconds = len(audio) / rate
    longest = 1.6 + 0.65 * len(wanted)
    if seconds > longest:  # drawn out, or noises that recognition ignores
        match -= min(0.5, (seconds - longest) / longest)
    return match, float(clarity)


def load_accent_check():
    """Returns a function giving how British a take sounds, from 0 to 1, or None if
    the accent model cannot be loaded (it is downloaded the first time)."""
    try:
        from transformers import AutoFeatureExtractor, AutoModelForAudioClassification

        extractor = AutoFeatureExtractor.from_pretrained(ACCENT_MODEL)
        judge = AutoModelForAudioClassification.from_pretrained(ACCENT_MODEL, use_safetensors=True).eval()
        england = next(i for i, label in judge.config.id2label.items() if label == "england")
    except Exception:
        traceback.print_exc()
        return None

    def british(audio, rate):
        steps = int(len(audio) * 16000 / rate)
        resampled = np.interp(np.linspace(0, len(audio) - 1, steps), np.arange(len(audio)), audio)
        with torch.no_grad():
            logits = judge(**extractor(resampled.astype(np.float32), sampling_rate=16000,
                                       return_tensors="pt")).logits
        return float(logits.softmax(-1)[0][int(england)])

    return british


def speak(model, listener, british, jobs, report, note=lambda text: None):
    sample, feeling = None, None
    # one voice at a time, so each sample is only studied once per feeling
    for job in sorted(jobs, key=lambda j: (j["sample"], j["feeling"])):
        settings = FEELINGS[job["feeling"]]
        if job.get("own_recording"):
            settings = OWN_RECORDING_FURIOUS if job["feeling"] == "furious" else OWN_RECORDING
        if (job["sample"], job["feeling"]) != (sample, feeling):
            sample, feeling = job["sample"], job["feeling"]
            model.prepare_conditionals(sample, exaggeration=settings["exaggeration"])
        check_accent = british and has_habit(job, "not_british")
        lead_in = (has_habit(job, "lead_in_voices") and HABITS["lead_in_word"]
                   and job["text"].lower().startswith(HABITS["lead_in_word"].lower() + "!"))
        best = None
        # a lead-in take is thrown away if it cannot be cut cleanly, so allow more tries
        for take in range(TAKES * 2 if lead_in else TAKES):
            if lead_in and take >= TAKES and best:
                break
            torch.manual_seed(int(job["id"][:8], 16) + take)
            calmer = {"temperature": CALMER} if take >= CALMER_FROM else {}
            # the last try goes without a lead-in if none could be cut, so there is always a take
            leading = lead_in and not (take == TAKES * 2 - 1 and best is None)
            wave = model.generate((LEAD_IN if leading else "") + job["text"], **settings,
                                  **({} if lead_in else calmer))
            audio = trim(wave.squeeze(0).cpu().numpy(), model.sr)
            audio = cut_lead_in(listener, audio, model.sr) if leading else cut_onset_hiss(audio, model.sr)
            if audio is None:
                note(f"{job['id']} take {take + 1}: again, lead-in could not be cut. {job['text']}")
                continue
            match, clarity = score(listener, audio, model.sr, job["text"])
            reasons = []
            if match < GOOD_ENOUGH:
                reasons.append("words did not match")
            if clarity < CLEAR_ENOUGH:
                reasons.append("not clear enough")
            words_match = match
            if check_accent and british(audio, model.sr) > TOO_BRITISH:
                match -= 1.0  # only kept if every take is like this, and then it is reported
                reasons.append("sounded British")
            if lead_in and not leading:
                match = min(match, 0.5)  # made the old way, so ask for it to be listened to
            rank = match + 0.5 * clarity
            if best is None or rank > best[0]:
                best = (rank, match, audio)
            passed = match >= GOOD_ENOUGH and clarity >= CLEAR_ENOUGH
            verdict = "kept" if passed else "again, " + " and ".join(reasons or ["old way, no lead-in"])
            note(f"{job['id']} take {take + 1}: {verdict} (match {words_match:.2f}, clarity {clarity:.2f}, "
                 f"{os.path.basename(job['sample'])}) {job['text']}")
            if passed:
                break
            # best[1] is high enough only for a take with the right words that is not British
            if not lead_in and take + 1 >= CLARITY_TAKES and best[1] >= GOOD_ENOUGH:
                note(f"{job['id']} stopped after {take + 1} takes, only clarity fell short. {job['text']}")
                break
        temp = job["path"] + ".part"
        sf.write(temp, even_loudness(best[2]), model.sr, format="WAV")
        os.replace(temp, job["path"])
        report(f"LINE {max(best[1], 0.0):.2f} {job['id']}")


def load_model(which, device):
    if which == "turbo":
        from chatterbox.tts_turbo import ChatterboxTurboTTS
        return ChatterboxTurboTTS.from_pretrained(device=device)
    model = ChatterboxTTS.from_pretrained(device=device)
    # generate() has no setting for this, so it is added where generate() makes the sound
    make_sound = model.s3gen.inference
    model.s3gen.inference = lambda *args, **kwargs: make_sound(*args, **{**kwargs, "n_cfm_timesteps": SOUND_PASSES})
    return model


def main(state_file, which="regular"):
    load_habits(os.path.join(os.path.dirname(os.path.abspath(state_file)), "voice-habits.json"))
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = load_model(which, device)
    listener = Checker(device)
    british = load_accent_check()
    key = secrets.token_hex(32)
    server = Listener(("127.0.0.1", 0), authkey=key.encode())
    take_log = os.path.join(os.path.dirname(os.path.abspath(state_file)), "take-log.txt")

    def note(text):
        try:
            with open(take_log, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [check on {listener.device}] {text}\n")
        except OSError:
            pass

    busy = threading.Lock()  # held while a request is being worked on
    last_used = [time.monotonic()]

    def close():
        try:
            with open(state_file, encoding="utf-8") as f:
                ours = json.load(f)["pid"] == os.getpid()
            if ours:
                os.remove(state_file)
        except (OSError, ValueError, KeyError):
            pass
        os._exit(0)  # ending the program is what frees the graphics card

    def close_when_quiet():
        while True:
            time.sleep(2)
            if busy.acquire(blocking=False):
                if time.monotonic() - last_used[0] > IDLE_SECONDS:
                    close()
                busy.release()

    with open(state_file + ".part", "w", encoding="utf-8") as f:
        json.dump({"port": server.address[1], "key": key, "pid": os.getpid()}, f)
    os.replace(state_file + ".part", state_file)
    threading.Thread(target=close_when_quiet, daemon=True).start()

    while True:
        try:
            connection = server.accept()
        except Exception:  # a caller that gave up, or had an old key
            continue
        with busy:
            failed = False
            try:
                request = json.loads(connection.recv_bytes())
                if request.get("stop"):
                    connection.send_bytes(b"DONE")
                    close()
                try:
                    speak(model, listener, british, request["jobs"],
                          lambda line: connection.send_bytes(line.encode()), note)
                    connection.send_bytes(b"DONE")
                except ConnectionError:
                    raise  # the film was cancelled, so stop speaking its lines
                except Exception:
                    failed = True
                    connection.send_bytes(("ERROR " + traceback.format_exc()[-800:]).encode())
            except (EOFError, OSError):
                pass
            finally:
                connection.close()
                last_used[0] = time.monotonic()
            if failed:
                close()  # start fresh next time


if __name__ == "__main__":
    main(*sys.argv[1:3])
