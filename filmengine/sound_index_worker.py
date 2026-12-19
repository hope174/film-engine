"""The part of the sound index that could crash: it opens sound files and describes them with the CLAP model.

It runs on its own, in the Python environment of the local voices, and is watched over by sound_index.py. Everything
it finishes goes into the index straight away. Before it opens files it writes down which ones, so if it crashes
or freezes, it is known which files to be careful with.

    python sound_index_worker.py scan <index file> <model>
    python sound_index_worker.py words <model>        (reads one line of words, prints numbers)
"""

import concurrent.futures
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile
from scipy.signal import resample_poly

if __package__:
    from . import loudness
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from filmengine import loudness

RATE, WINDOW = 48000, 10       # what CLAP listens to: ten seconds at a time
MOST_WINDOWS = 5               # for a long sound, taken from all the way through it
MEASURED = 120                 # seconds of a long sound that are measured
BATCH, READERS = 48, 6
FFMPEG_SECONDS = 60


class Unreadable(Exception):
    """A file that can't be opened, or has nothing in it."""


# ---------------------------------------------------------------- opening and measuring

def _resampled(sound, rate, wanted):
    if rate == wanted or not len(sound):
        return sound
    shared = np.gcd(int(rate), wanted)
    return resample_poly(sound, wanted // shared, int(rate) // shared, axis=0).astype(np.float32)


def _with_ffmpeg(path, ffmpeg):
    if not ffmpeg:
        raise Unreadable("it can't be opened")
    try:
        result = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", path, "-vn", "-t", str(MEASURED), "-f", "f32le", "-ac", "2",
                                 "-ar", str(RATE), "-"], capture_output=True, timeout=FFMPEG_SECONDS,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Unreadable("it takes too long to open")
    sound = np.frombuffer(result.stdout[:len(result.stdout) // 8 * 8], dtype=np.float32).reshape(-1, 2)
    if not len(sound):
        raise Unreadable("it can't be opened")
    return sound, RATE, len(sound) / RATE, []


def _open(path, ffmpeg):
    """(stereo sound from the start, its rate, the whole length in seconds, mono windows from later on)."""
    try:
        with soundfile.SoundFile(path) as file:
            rate, total = file.samplerate, file.frames
            sound = file.read(MEASURED * rate, dtype="float32", always_2d=True)
            later = []
            if total > MEASURED * rate and len(sound) == MEASURED * rate:
                for at in np.linspace(MEASURED * rate, max(MEASURED * rate, total - WINDOW * rate), 3)[1:]:
                    file.seek(int(at))
                    later.append(file.read(WINDOW * rate, dtype="float32", always_2d=True).mean(axis=1))
    except (soundfile.LibsndfileError, RuntimeError, OSError, ValueError):
        return _with_ffmpeg(path, ffmpeg)
    if not len(sound):
        return _with_ffmpeg(path, ffmpeg)
    sound = sound[:, :2] if sound.shape[1] > 1 else np.repeat(sound, 2, axis=1)
    return sound, rate, max(total, len(sound)) / rate, later


def _ring(sound, rate):
    """Seconds a sound goes on fading after it is last properly loud: long for an echo or a bell, short for a dry knock."""
    step = max(1, rate // 100)
    count = len(sound) // step
    if count < 2:
        return 0.0
    level = 10 * np.log10((sound[:count * step].astype(np.float64) ** 2).reshape(count, -1).mean(axis=1) + 1e-12)
    top = level.max()
    return float((np.nonzero(level > top - 40)[0][-1] - np.nonzero(level > top - 10)[0][-1]) / 100)


def read(path, ffmpeg=None):
    """Open a sound and measure it: (measurements, [ten second windows for CLAP])."""
    sound, rate, seconds, later = _open(path, ffmpeg)
    sound = np.nan_to_num(sound, copy=False, posinf=0.0, neginf=0.0)
    peak = float(np.abs(sound).max())
    if peak < 1e-5:
        raise Unreadable("it is silent")
    loud = np.nonzero(np.abs(sound).max(axis=1) > peak * 0.01)[0]
    facts = {"seconds": seconds, "peak": 20 * np.log10(peak), "starts": float(loud[0] / rate), "ring": _ring(sound, rate),
             "loudness": loudness.loudness(_resampled(sound, rate, loudness.SAMPLE_RATE))}
    size, mono = WINDOW * rate, sound.mean(axis=1)
    if np.abs(mono).max() < peak * 0.01:
        mono = sound[:, 0]  # its two sides cancel out
    if len(mono) <= size * 1.2:
        windows = [mono[:size]]
    else:
        count = min(MOST_WINDOWS - len(later), -(-len(mono) // size))
        windows = [mono[int(at):int(at) + size] for at in np.linspace(0, len(mono) - size, count)]
    out = []
    for window in windows + later:
        top = np.abs(window).max() if len(window) else 0
        if top > 1e-5:  # a quiet recording is described as well as a loud one
            out.append(_resampled(window / top * 0.5, rate, RATE)[:RATE * WINDOW].astype(np.float32))
    if not out:
        raise Unreadable("it is silent")
    return facts, out


# ---------------------------------------------------------------- the model

class Clap:
    def __init__(self, model, device=None):
        import torch
        from transformers import AutoTokenizer, ClapFeatureExtractor, ClapModel

        self.torch, self.name = torch, model
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model = ClapModel.from_pretrained(model, local_files_only=True).eval().to(self.device)
        self.tokens = AutoTokenizer.from_pretrained(model, local_files_only=True)
        self.extractor = ClapFeatureExtractor.from_pretrained(model, local_files_only=True)
        self.filters = torch.tensor(np.asarray(self.extractor.mel_filters_slaney), dtype=torch.float32, device=self.device)
        self.hann = torch.hann_window(1024, device=self.device)

    def pictures(self, windows):
        """What ClapFeatureExtractor makes of some sounds, done many at a time on the graphics card."""
        torch, size = self.torch, RATE * WINDOW
        full = np.zeros((len(windows), size), dtype=np.float32)
        for row, window in zip(full, windows):
            times = max(1, size // len(window))
            row[:len(window) * times] = np.tile(window, times)
        spectrum = torch.stft(torch.from_numpy(full).to(self.device), 1024, 480, window=self.hann, center=True, pad_mode="reflect",
                              return_complex=True).abs() ** 2
        mel = spectrum.transpose(1, 2) @ self.filters
        return (10 * torch.log10(mel.clamp(min=1e-10)))[:, None]

    def _numbers(self, features):
        features = features if self.torch.is_tensor(features) else features.pooler_output
        return self.torch.nn.functional.normalize(features.float(), dim=-1).cpu().numpy()

    def describe(self, windows):
        """512 numbers for each window. When graphics memory runs out it takes fewer at a time."""
        out, at, many = [], 0, 64
        with self.torch.inference_mode():
            while at < len(windows):
                try:
                    pictures = self.pictures(windows[at:at + many])
                    longer = self.torch.zeros(len(pictures), 1, dtype=self.torch.bool, device=self.device)
                    out.append(self._numbers(self.model.get_audio_features(input_features=pictures, is_longer=longer)))
                    at += many
                except self.torch.cuda.OutOfMemoryError:
                    self.torch.cuda.empty_cache()
                    if many == 1:
                        raise
                    many = max(1, many // 2)
        return np.concatenate(out)

    def words(self, words):
        with self.torch.inference_mode():
            tokens = self.tokens([words, f"This is a sound of {words}."], padding=True, truncation=True, max_length=77, return_tensors="pt")
            return self._numbers(self.model.get_text_features(**tokens.to(self.device))).mean(axis=0)


# ---------------------------------------------------------------- the index

def connect(path):
    index = sqlite3.connect(path, timeout=60)
    index.execute("PRAGMA journal_mode=WAL")
    index.execute("PRAGMA synchronous=NORMAL")
    return index


def scan(path, describe, opened=read, batch=BATCH, readers=READERS, tell=print):
    """Describe every file in the index that isn't done. Files that were open in a crash are done alone, first."""
    index = connect(path)

    def take(state, many):
        rows = [r[0] for r in index.execute("SELECT path FROM sounds WHERE state = ? ORDER BY path LIMIT ?", (state, many))]
        with index:
            index.executemany("UPDATE sounds SET state = 'trying' WHERE path = ?", [(p,) for p in rows])
        return rows

    def finish(paths, results):
        windows, whose, done = [], [], []
        for name, result in zip(paths, results):
            try:
                facts, mine = result.result()
            except Unreadable as e:
                done.append(("bad", str(e), None, None, None, None, None, None, name))
                continue
            except Exception as e:
                done.append(("bad", f"it can't be read ({type(e).__name__})", None, None, None, None, None, None, name))
                continue
            whose.append((name, facts, len(mine)))
            windows += mine
        numbers = describe(windows) if windows else []
        at = 0
        for name, facts, count in whose:
            mine = np.asarray(numbers[at:at + count], dtype=np.float16)
            at += count
            good = np.isfinite(mine).all()
            done.append(("done" if good else "bad", "" if good else "the model couldn't describe it", facts["seconds"], facts["loudness"],
                         facts["peak"], facts["starts"], facts["ring"], mine.tobytes() if good else None, name))
        with index:
            index.executemany("UPDATE sounds SET state = ?, why = ?, seconds = ?, loudness = ?, peak = ?, starts = ?, ring = ?, "
                              "numbers = ? WHERE path = ?", done)
        tell(f"did {len(done)}", flush=True)

    with concurrent.futures.ThreadPoolExecutor(readers) as pool:
        while paths := take("alone", 1):
            finish(paths, [pool.submit(opened, p) for p in paths])
        paths = take("new", batch)
        results = [pool.submit(opened, p) for p in paths]
        while paths:
            following = take("new", batch)   # opened while the model is busy with the ones before
            waiting = [pool.submit(opened, p) for p in following]
            finish(paths, results)
            paths, results = following, waiting
    index.close()


def main():
    if sys.argv[1] == "scan":
        _, _, path, model, ffmpeg = sys.argv
        clap = Clap(model)
        print(f"ready on {clap.device}", flush=True)
        scan(path, clap.describe, lambda name: read(name, ffmpeg))
    elif sys.argv[1] == "words":
        sys.stdin.reconfigure(encoding="utf-8")
        print(json.dumps(Clap(sys.argv[2], "cpu").words(sys.stdin.readline().strip()).tolist()))
    elif sys.argv[1] == "fetch":
        from huggingface_hub import snapshot_download
        for attempt in range(5):  # a download that was cut off carries on where it stopped
            try:
                print(snapshot_download(sys.argv[2], revision=sys.argv[3], allow_patterns=["*.json", "*.txt", "pytorch_model.bin"]))
                return
            except Exception as e:
                if attempt == 4:
                    raise
                print(e, file=sys.stderr)
                time.sleep(5 * (attempt + 1))


if __name__ == "__main__":
    main()
