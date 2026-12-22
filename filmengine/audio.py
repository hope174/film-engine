"""Loading, saving and basic shaping of audio.

All audio inside the engine is a float32 numpy array of shape (samples, 2)
at SAMPLE_RATE, with values roughly between -1 and 1.
"""

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import miniaudio
import numpy as np
import soundfile

from .errors import FilmError

SAMPLE_RATE = 44100
SLOW_SECONDS = 0.25   # a sound file that takes longer than this to open is kept ready opened
# Stops ffmpeg and PowerShell flashing a black window when run from Film Maker.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
AUDIO_EXTENSIONS = {".wav", ".mp3", ".ogg", ".flac", ".m4a", ".aac", ".opus", ".wma", ".aif", ".aiff"}


def find_ffmpeg():
    found = shutil.which("ffmpeg")
    if found:
        return found
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    links = local / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"
    if links.exists():
        return str(links)
    packages = local / "Microsoft" / "WinGet" / "Packages"
    if packages.exists():
        for candidate in packages.glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"):
            return str(candidate)
    return None


def silence(seconds):
    return np.zeros((max(0, int(round(seconds * SAMPLE_RATE))), 2), dtype=np.float32)


def seconds(audio):
    return len(audio) / SAMPLE_RATE


def load(path):
    """Read any common audio file as stereo float32 at SAMPLE_RATE. One that is slow to open is kept ready opened."""
    from . import pieces

    path = Path(path)
    try:
        about = path.stat()
    except OSError:
        return _open(path)
    key = pieces.fingerprint("file", str(path.resolve()), about.st_mtime_ns, about.st_size)
    opened = pieces.find(key)
    if opened is None:
        started = time.perf_counter()
        opened = _open(path)
        if time.perf_counter() - started > SLOW_SECONDS:
            pieces.save(key, opened)
    return opened


def _open(path):
    try:
        decoded = miniaudio.decode_file(
            str(path), output_format=miniaudio.SampleFormat.FLOAT32,
            nchannels=2, sample_rate=SAMPLE_RATE,
        )
        return np.asarray(decoded.samples, dtype=np.float32).reshape(-1, 2)
    except Exception:
        pass
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise FilmError(
            f"I can't read the sound file {path.name}. Try saving it as a WAV or MP3 file, "
            "or install ffmpeg so more file types work."
        )
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "2", "-ar", str(SAMPLE_RATE), "-"],
        capture_output=True, creationflags=NO_WINDOW,
    )
    if result.returncode != 0 or not result.stdout:
        raise FilmError(f"I can't read the sound file {path.name}. It may be damaged or not a sound file.")
    return np.frombuffer(result.stdout, dtype=np.float32).reshape(-1, 2).copy()


def _chapter_tags(chapters):
    """Chapters as OGG files hold them. ffmpeg reads these but doesn't write them by itself."""
    out = []
    for i, (start, name) in enumerate(chapters, 1):
        ms = round(start * 1000)
        clock = f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"
        out += ["-metadata", f"CHAPTER{i:03d}={clock}", "-metadata", f"CHAPTER{i:03d}NAME={' '.join(name.split())}"]
    return out


def _chapter_file(title, chapters, length):
    """What ffmpeg needs to be told to put chapters in a file. chapters is [(when it starts, name)]."""
    def plain(text):
        return "".join("\\" + c if c in "=;#\\" else c for c in " ".join(text.split()))

    out = [";FFMETADATA1"] + ([f"title={plain(title)}"] if title else [])
    ends = [start for start, _ in chapters[1:]] + [length]
    for (start, name), end in zip(chapters, ends):
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(start * 1000)}", f"END={round(end * 1000)}", f"title={plain(name)}"]
    return "\n".join(out) + "\n"


def save(audio, path, title=None, chapters=()):
    """Save as .wav, .ogg or .mp3 (mp3 needs ffmpeg). Returns the path actually written. chapters, as [(seconds, name)],
    need ffmpeg too, and a WAV can't have any."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    audio = np.clip(audio, -1.0, 1.0).astype(np.float32)
    suffix = path.suffix.lower()
    if suffix in (".mp3", ".ogg"):
        ffmpeg = find_ffmpeg()
        if ffmpeg:
            command = [ffmpeg, "-y", "-v", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "2", "-i", "-"]
            with tempfile.TemporaryDirectory() as folder:
                if chapters and suffix == ".mp3":
                    notes = Path(folder) / "chapters.txt"
                    notes.write_text(_chapter_file(title, list(chapters), seconds(audio)), encoding="utf-8")
                    command += ["-i", str(notes), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
                else:
                    command += (["-metadata", f"title={title}"] if title else []) + _chapter_tags(chapters)
                command += (["-b:a", "192k"] if suffix == ".mp3" else ["-c:a", "libvorbis", "-q:a", "6"]) + [str(path)]
                result = subprocess.run(command, input=audio.tobytes(), capture_output=True, creationflags=NO_WINDOW)
            if result.returncode == 0:
                return path
        # No ffmpeg: libsndfile can write both. Its encoders crash on big writes, so feed it small pieces.
        kind = ("OGG", "VORBIS") if suffix == ".ogg" else ("MP3", "MPEG_LAYER_III")
        try:
            with soundfile.SoundFile(str(path), "w", SAMPLE_RATE, 2, format=kind[0], subtype=kind[1]) as f:
                for i in range(0, len(audio), 4096):
                    f.write(audio[i:i + 4096])
            return path
        except (soundfile.LibsndfileError, ValueError, TypeError):
            if suffix == ".ogg":
                raise
        path = path.with_suffix(".wav")  # this libsndfile can't write MP3: fall back to WAV
    soundfile.write(str(path), audio, SAMPLE_RATE, subtype="PCM_16")
    return path


def fade(audio, fade_in=0.0, fade_out=0.0):
    audio = audio.copy()
    n = len(audio)
    fi = min(n, int(fade_in * SAMPLE_RATE))
    fo = min(n, int(fade_out * SAMPLE_RATE))
    if fi > 0:
        audio[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)[:, None]
    if fo > 0:
        audio[n - fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)[:, None]
    return audio


def words_in(audio):
    """When the words of a spoken line begin and end, in seconds. Recorded voices have quiet at both ends."""
    level = np.abs(audio) if audio.ndim == 1 else np.abs(audio).max(axis=1)
    loud = np.flatnonzero(level > 0.02 * level.max()) if len(level) else []
    return (loud[0] / SAMPLE_RATE, (loud[-1] + 1) / SAMPLE_RATE) if len(loud) else (0.0, seconds(audio))


def trim(audio, skip=0.0, length=None):
    start = int(skip * SAMPLE_RATE)
    audio = audio[start:]
    if length is not None:
        audio = audio[: int(length * SAMPLE_RATE)]
    return audio


def loop_to(audio, total_samples):
    if len(audio) == 0 or total_samples <= 0:
        return np.zeros((max(total_samples, 0), 2), dtype=np.float32)
    repeats = int(np.ceil(total_samples / len(audio)))
    return np.tile(audio, (repeats, 1))[:total_samples]


STEADY_RANGE = 10.0  # dB between the quiet and loud moments of a steady sound
EDGE_DROP = 5.0      # dB under its usual level where a steady sound counts as dying away


def steady_part(audio):
    """The part of a steady sound (sizzling, boiling, rain) without its quiet or silent ends.

    Returns None for a sound with a rhythm or gaps of its own, such as snoring or a clock."""
    block = SAMPLE_RATE // 10
    count = len(audio) // block
    if count < 15:
        return None
    power = (audio[:count * block].astype(np.float64) ** 2).reshape(count, -1).mean(axis=1) + 1e-12
    level = 10 * np.log10(power)
    smooth = 10 * np.log10(np.array([power[max(0, i - 2):i + 3].mean() for i in range(count)]))
    good = np.minimum(smooth, level + EDGE_DROP) >= np.median(level[level > -80] if (level > -80).any() else level) - EDGE_DROP
    # Only the ends are cut, never a quiet moment in the middle: that shows up as unsteady.
    best, start = (0, 0), None
    for i, ok in enumerate(list(good) + [False]):
        if ok and start is None:
            start = i
        elif not ok and start is not None:
            if i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    first, last = best
    if last - first < max(15, count * 0.5):
        return None
    low, high = np.percentile(level[first:last], [10, 90])
    if high - low > STEADY_RANGE:
        return None
    return audio[first * block:last * block]


def seamless_loop(audio, total_samples):
    """Repeat a steady sound with no gap: each repeat fades in while the last one fades out."""
    part = steady_part(audio) if total_samples > len(audio) else None
    if part is None:
        return loop_to(audio, total_samples)
    cross = min(int(0.6 * SAMPLE_RATE), len(part) // 4)
    ramp = np.sin(np.linspace(0.0, np.pi / 2, cross, dtype=np.float32))[:, None]
    rng = np.random.default_rng(len(part))
    out = np.zeros((total_samples + len(part), 2), dtype=np.float32)
    at = 0
    while at < total_samples:
        # Later repeats start at slightly different places, so a short sound has no regular beat.
        piece = part[int(rng.uniform(0, 0.25) * len(part)) if at else 0:].copy()
        if at:
            piece[:cross] *= ramp
        piece[-cross:] *= ramp[::-1]
        out[at:at + len(piece)] += piece
        at += len(piece) - cross
    return out[:total_samples]
