"""Voices that run on this computer, written in a script as "Local <name>".

Each one is a short sample recording, <name>.wav, in the voices folder.
Chatterbox, installed in its own Python environment, speaks in that voice.
See "Local voices.txt".
"""

import hashlib
import json
import os
import subprocess
import time
from multiprocessing.connection import Client
from pathlib import Path

from .audio import NO_WINDOW
from .errors import FilmError

PREFIX = "local:"
HOME = Path(os.environ.get("FILM_VOICES_DIR")
            or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "FilmVoices")
SAMPLES = HOME / "voices"
PYTHON = HOME / "env" / "Scripts" / "python.exe"
WORKER = Path(__file__).with_name("local_worker.py")
SERVER_FILE = HOME / "server.json"  # how to reach the voice software while it is running
VERSION_FILE = HOME / "server-version.txt"
LOG_FILE = HOME / "server-log.txt"
WEAK = 0.75  # below this, tell the user to listen to the line
# Which Chatterbox speaks: "turbo" (faster, but takes no notice of the feeling settings)
# or "regular". Each keeps its own saved lines, so switching back brings the old ones back.
MODEL = "regular"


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
    model = "|turbo" if MODEL == "turbo" else ""
    return hashlib.sha1(f"{voice}|{sample}|{feeling}|{text}{own}{model}".encode("utf-8")).hexdigest()[:20]


def _version():
    """So that a voice program left running with old code is not used."""
    return hashlib.sha1(WORKER.read_bytes() + MODEL.encode()).hexdigest()


def _connect():
    """A connection to the running voice software, or None if it is not running."""
    try:
        state = json.loads(SERVER_FILE.read_text(encoding="utf-8"))
        return Client(("127.0.0.1", state["port"]), authkey=state["key"].encode())
    except Exception:  # not running, or the file was left behind by one that was ended
        return None


def stop():
    """Close the voice software if it is running. True if it was."""
    connection = _connect()
    if connection is None:
        SERVER_FILE.unlink(missing_ok=True)
        return False
    with connection:
        try:
            connection.send_bytes(json.dumps({"stop": True}).encode())
            connection.recv_bytes()
        except (EOFError, OSError):
            pass
    return True


def _failure(details=None):
    if details is None:
        details = LOG_FILE.read_text(encoding="utf-8", errors="replace").strip()[-800:] if LOG_FILE.is_file() else ""
    return FilmError(f"The local voices stopped working.\n(Details: {details})")


def _running_voices():
    """A connection to the voice software, starting it first if needed."""
    connection = _connect()
    if connection is not None:
        if VERSION_FILE.is_file() and VERSION_FILE.read_text() == _version():
            return connection
        connection.close()
        stop()
    SERVER_FILE.unlink(missing_ok=True)
    VERSION_FILE.write_text(_version())
    with open(LOG_FILE, "w", encoding="utf-8") as log:
        process = subprocess.Popen([str(PYTHON), str(WORKER), str(SERVER_FILE), MODEL], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=log, cwd=str(HOME),
                                   creationflags=NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    while process.poll() is None:
        connection = _connect()
        if connection is not None:
            return connection
        time.sleep(0.5)
    raise _failure()


def speak(jobs, progress):
    """jobs: list of (text, voice, feeling, path). Returns the lines that came out badly."""
    request = json.dumps({"jobs": [
        {"id": path.stem, "text": text, "sample": str(sample_path(voice, feeling).resolve()),
         "feeling": feeling, "own_recording": has_own_recording(voice, feeling), "path": str(path.resolve())}
        for text, voice, feeling, path in jobs]}).encode()
    texts = {path.stem: text for text, voice, feeling, path in jobs}
    weak = []
    with _running_voices() as connection:
        try:
            connection.send_bytes(request)
            while True:
                answer = connection.recv_bytes().decode()
                if answer == "DONE":
                    break
                if answer.startswith("ERROR "):
                    raise _failure(answer[6:])
                _, rating, key = answer.split()
                if float(rating) < WEAK:
                    weak.append(texts[key])
                progress()
        except (EOFError, OSError):
            raise _failure()
    if any(not job[3].exists() for job in jobs):
        raise _failure()
    return weak
