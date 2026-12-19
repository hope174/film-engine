"""Piper voices, written in a script as "Piper <name>". They run on this computer and are fast.

Each is a pair of files, such as en_US-ryan-high.onnx and .onnx.json, in the piper-voices folder.
Piper is installed in its own Python environment. See "Local voices.txt".
"""

import json
import subprocess
from pathlib import Path

from .audio import NO_WINDOW
from .errors import FilmError
from .local_voices import HOME

PREFIX = "piper:"
MODELS = HOME / "piper-voices"
PYTHON = HOME / "piper-env" / "Scripts" / "python.exe"
WORKER = Path(__file__).with_name("piper_worker.py")


def names():
    """Short name -> file name without .onnx. en_US-ryan-high is 'ryan'."""
    stems = sorted(p.stem for p in MODELS.glob("*.onnx")) if MODELS.is_dir() else []
    return {stem.split("-")[1]: stem for stem in stems}


def resolve(name):
    """'ryan' -> 'piper:en_US-ryan-high'. Raises FilmError if it can't be used."""
    if not PYTHON.is_file():
        raise FilmError('Piper voices are not set up on this computer. "Local voices.txt" says how.')
    known = names()
    wanted = name.strip().lower().replace(" ", "_")
    if wanted in known:
        return PREFIX + known[wanted]
    have = ", ".join(known) or "none"
    raise FilmError(f'There is no Piper voice called "{name}". The Piper voices are: {have}.')


def speak(jobs, progress):
    """jobs: list of (text, voice, rate, path)."""
    request = json.dumps([
        {"text": text, "model": str(MODELS / f"{voice[len(PREFIX):]}.onnx"),
         "speed": max(0.1, 1 + rate / 100), "path": str(path.resolve())}
        for text, voice, rate, path in jobs])
    process = subprocess.Popen([str(PYTHON), str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=NO_WINDOW)
    process.stdin.write(request)
    process.stdin.close()
    for line in process.stdout:
        if line.strip() == "done":
            progress()
    errors = process.stderr.read()
    if process.wait() or any(not job[3].exists() for job in jobs):
        raise FilmError(f"The Piper voices stopped working.\n(Details: {errors.strip()[-800:]})")
