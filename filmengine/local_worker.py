"""Speaks lines with Chatterbox, a voice model that runs on this computer.

This file is run by the separate Python that has Chatterbox installed (see
"Local voices.txt"), not by the film engine's own Python, so it must not
import anything from filmengine.

Chatterbox sometimes adds, drops or garbles words, most often on very short
lines. Every take is therefore listened back to with speech recognition, and
a poor one is made again. The best take is kept.

    python local_worker.py jobs.json

The job file is a list of {"id", "text", "sample", "feeling", "path"}.
Prints one "LINE <score> <id>" for every line finished.
"""

import difflib
import json
import os
import re
import sys
import warnings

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
TAKES = 5
GOOD_ENOUGH = 0.92
LOUDNESS = 0.09  # every line comes out equally loud; the script's volume words do the rest
KNEE, CEILING = 0.3, 0.48


def words(text):
    return re.sub(r"[^a-z0-9 ]", "", text.lower().replace("-", " ")).split()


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


def even_loudness(audio):
    level = np.sqrt((audio ** 2).mean())
    if level > 0:
        audio = audio * (LOUDNESS / level)
    # Round off the few sharp peaks. Otherwise they force the whole film to be turned down.
    size = np.abs(audio)
    rounded = KNEE + (CEILING - KNEE) * np.tanh((size - KNEE) / (CEILING - KNEE))
    return np.where(size > KNEE, np.sign(audio) * rounded, audio).astype(np.float32)


def score(listener, audio, rate, text):
    """1.0 means every word was heard, once, in a sensible length of time."""
    temp_audio = audio.astype(np.float32)
    steps = int(len(temp_audio) * 16000 / rate)
    resampled = np.interp(np.linspace(0, len(temp_audio) - 1, steps),
                          np.arange(len(temp_audio)), temp_audio).astype(np.float32)
    segments, _ = listener.transcribe(resampled, language="en", beam_size=5, condition_on_previous_text=False)
    heard = words(" ".join(s.text for s in segments))
    wanted = words(text)
    match = difflib.SequenceMatcher(None, "".join(wanted), "".join(heard)).ratio()
    seconds = len(audio) / rate
    longest = 1.6 + 0.65 * len(wanted)
    if seconds > longest:  # drawn out, or noises that recognition ignores
        match -= min(0.5, (seconds - longest) / longest)
    return match


def main(job_file):
    with open(job_file, encoding="utf-8") as f:
        jobs = json.load(f)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = ChatterboxTTS.from_pretrained(device=device)
    listener = WhisperModel("small.en", device="cpu", compute_type="int8")
    sample, feeling = None, None
    # one voice at a time, so each sample is only studied once per feeling
    for job in sorted(jobs, key=lambda j: (j["sample"], j["feeling"])):
        settings = FEELINGS[job["feeling"]]
        if job.get("own_recording"):
            settings = OWN_RECORDING_FURIOUS if job["feeling"] == "furious" else OWN_RECORDING
        if (job["sample"], job["feeling"]) != (sample, feeling):
            sample, feeling = job["sample"], job["feeling"]
            model.prepare_conditionals(sample, exaggeration=settings["exaggeration"])
        best = None
        for take in range(TAKES):
            torch.manual_seed(int(job["id"][:8], 16) + take)
            wave = model.generate(job["text"], **settings)
            audio = trim(wave.squeeze(0).cpu().numpy(), model.sr)
            rating = score(listener, audio, model.sr, job["text"])
            if best is None or rating > best[0]:
                best = (rating, audio)
            if rating >= GOOD_ENOUGH:
                break
        temp = job["path"] + ".part"
        sf.write(temp, even_loudness(best[1]), model.sr, format="WAV")
        os.replace(temp, job["path"])
        print(f"LINE {best[0]:.2f} {job['id']}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
