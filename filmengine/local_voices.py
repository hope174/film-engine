"""Voices that run on this computer, written in a script as "Local <name>".

Each one is a short sample recording, <name>.wav, in the voices folder.
Chatterbox, installed in its own Python environment, speaks in that voice.
See "Local voices.txt".
"""

import hashlib
import json
import os
import subprocess
from pathlib import Path

from .audio import NO_WINDOW
from .errors import FilmError
from .paths import TTS_CACHE_DIR

PREFIX = "local:"
HOME = Path(os.environ.get("FILM_VOICES_DIR")
            or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "FilmVoices")
SAMPLES = HOME / "voices"
PYTHON = HOME / "env" / "Scripts" / "python.exe"
WORKER = Path(__file__).with_name("local_worker.py")
WEAK = 0.75  # below this, tell the user to listen to the line


FEELING_ENDINGS = ("-neutral", "-tender", "-cold", "-angry", "-furious")


def names():
    """Every voice. Files such as sam-angry.wav belong to the voice sam."""
    stems = {p.stem for p in SAMPLES.glob("*.wav")} if SAMPLES.is_dir() else set()
    return sorted(s for s in stems
                  if not any(s.endswith(e) and s[:-len(e)] in stems for e in FEELING_ENDINGS))


def resolve(name):
    """'sam' -> 'local:sam'. Raises FilmError if it can't be used."""
    if not PYTHON.is_file():
        raise FilmError('Local voices are not set up on this computer. "Local voices.txt" says how.')
    for known in names():
        if known.lower() == name.strip().lower():
            return PREFIX + known
    have = ", ".join(names()) or "none"
    raise FilmError(f'There is no local voice called "{name}". The local voices are: {have}.')


def sample_path(voice, feeling="neutral"):
    """The recording to copy: the one for this feeling if there is one, else the usual one.
    Furious uses the angry recording if it has none of its own."""
    name = voice[len(PREFIX):]
    for mood in [feeling] + (["angry"] if feeling == "furious" else []):
        path = SAMPLES / f"{name}-{mood}.wav"
        if path.is_file():
            return path
    return SAMPLES / f"{name}.wav"


def has_own_recording(voice, feeling):
    return sample_path(voice, feeling).stem != voice[len(PREFIX):]


def cache_key(voice, text, feeling):
    """Changes if the words, the feeling or the voice's sample recording change."""
    sample = hashlib.sha1(sample_path(voice, feeling).read_bytes()).hexdigest()[:12]
    own = "|own recording" if has_own_recording(voice, feeling) else ""
    return hashlib.sha1(f"{voice}|{sample}|{feeling}|{text}{own}".encode("utf-8")).hexdigest()[:20]


def speak(jobs, progress):
    """jobs: list of (text, voice, feeling, path). Returns the lines that came out badly."""
    job_file = TTS_CACHE_DIR / "local-jobs.json"
    log_file = TTS_CACHE_DIR / "local-errors.txt"
    job_file.write_text(json.dumps([
        {"id": path.stem, "text": text, "sample": str(sample_path(voice, feeling)),
         "feeling": feeling, "own_recording": has_own_recording(voice, feeling), "path": str(path)}
        for text, voice, feeling, path in jobs]), encoding="utf-8")
    texts = {path.stem: text for text, voice, feeling, path in jobs}
    weak = []
    with open(log_file, "w", encoding="utf-8") as errors:
        process = subprocess.Popen([str(PYTHON), str(WORKER), str(job_file)], stdout=subprocess.PIPE,
                                   stderr=errors, text=True, encoding="utf-8", errors="replace",
                                   creationflags=NO_WINDOW)
        for line in process.stdout:
            if line.startswith("LINE "):
                _, rating, key = line.split()
                if float(rating) < WEAK:
                    weak.append(texts[key])
                progress()
        process.wait()
    if process.returncode or any(not job[3].exists() for job in jobs):
        details = log_file.read_text(encoding="utf-8", errors="replace").strip()[-800:]
        raise FilmError(f"The local voices stopped working.\n(Details: {details})")
    return weak
