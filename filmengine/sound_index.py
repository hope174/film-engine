"""Finding sounds by what they sound like, such as "a heavy wooden door closing softly".

Every sound in the shared folders is described once by the CLAP model, and measured: its length, how loud it is and
how long it rings on. The descriptions are kept in a small database outside the films folder. Words are
described by the same model, and the sounds with the closest descriptions are the answer.

Scanning is done by sound_index_worker.py in another process. A damaged sound file can crash or freeze whatever opens
it, so when that happens the worker is started again, the files it had open are tried one at a time, and a file that keeps
crashing is left out. Nothing is done twice: stopping, a crash or a power cut loses a few seconds of work.
"""

import ctypes
import json
import msvcrt
import os
import queue
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from . import audio
from .errors import FilmError
from .local_voices import PYTHON
from .sound_index_worker import connect

MODEL, REVISION = "laion/clap-htsat-unfused", "8fa0f1c6d0433df6e97c127f64b2a1d6c0dcda8a"
FOLDER = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "FilmEngine"
INDEX = FOLDER / "sound-index.db"
WORKER = Path(__file__).with_name("sound_index_worker.py")
FROZEN_SECONDS = 180      # with nothing finished for this long, the worker has frozen
STARTING_SECONDS = 300    # loading the model can take a while
MOST_TRIES = 3            # a file that was open in this many crashes is left out
MOST_FAILURES = 4         # crashes in a row with nothing finished in between, before giving up
AWAKE, AWAKE_OFF = 0x80000001, 0x80000000

COLUMNS = """path TEXT PRIMARY KEY, size INTEGER, changed INTEGER, state TEXT, tries INTEGER DEFAULT 0, why TEXT DEFAULT '',
    seconds REAL, loudness REAL, peak REAL, starts REAL, ring REAL, numbers BLOB"""


def _folders():
    from .paths import SHARED_SOUNDS_DIR
    from .render import extra_sound_folders

    return [f.resolve() for f in [SHARED_SOUNDS_DIR] + extra_sound_folders() if f.is_dir()]


def _need_python():
    if not PYTHON.is_file():
        raise FilmError('Finding sounds by description uses the local voice software, which is not set up on this computer. '
                        '"Local voices.txt" says how.')


def _model(say=print):
    """Where the model is, after downloading it if it isn't here yet (about 615 MB, once)."""
    _need_python()
    look = ("from huggingface_hub import snapshot_download;"
            f"print(snapshot_download({MODEL!r}, revision={REVISION!r}, local_files_only=True,"
            "allow_patterns=['*.json', '*.txt', 'pytorch_model.bin']))")
    found = subprocess.run([str(PYTHON), "-c", look], capture_output=True, text=True, creationflags=audio.NO_WINDOW)
    if found.returncode == 0 and (Path(found.stdout.strip()) / "pytorch_model.bin").exists():
        return found.stdout.strip()
    say("Downloading the model that describes sounds. It is about 615 megabytes, and this is only done once.")
    got = subprocess.run([str(PYTHON), str(WORKER), "fetch", MODEL, REVISION], stdout=subprocess.PIPE, text=True,
                         creationflags=audio.NO_WINDOW)
    if got.returncode:
        raise FilmError("The model could not be downloaded. Check the internet connection and try again. It carries on "
                        "from where it stopped.")
    return got.stdout.strip().splitlines()[-1]


def _ready(index):
    """Make the index if it is new. If it was made with another model, start again."""
    index.execute(f"CREATE TABLE IF NOT EXISTS sounds ({COLUMNS})")
    index.execute("CREATE INDEX IF NOT EXISTS by_state ON sounds (state, path)")
    index.execute("CREATE TABLE IF NOT EXISTS words (words TEXT PRIMARY KEY, numbers BLOB)")
    index.execute("CREATE TABLE IF NOT EXISTS about (name TEXT PRIMARY KEY, value TEXT)")
    made_with = index.execute("SELECT value FROM about WHERE name = 'model'").fetchone()
    if made_with != (REVISION,):
        with index:
            index.execute("UPDATE sounds SET state = 'new', tries = 0")
            index.execute("DELETE FROM words")
            index.execute("INSERT OR REPLACE INTO about VALUES ('model', ?)", (REVISION,))


def _note_files(index, folders, again=False):
    """Bring the list of files up to date: new and changed ones are to be done, and ones that are gone are taken out."""
    known = {p: (size, changed) for p, size, changed in index.execute("SELECT path, size, changed FROM sounds")}
    here, fresh, seen = set(), [], set()
    for folder in reversed(folders):   # the folders people chose come last, so their copy of a sound is the one kept
        for where, _, names in os.walk(folder):
            for name in names:
                if os.path.splitext(name)[1].lower() not in audio.AUDIO_EXTENSIONS:
                    continue
                path = os.path.join(where, name)
                try:
                    about = os.stat(path)
                except OSError:
                    continue
                same = os.path.relpath(path, folder).lower(), about.st_size
                if same in seen:
                    continue   # the whole library can be in two places
                seen.add(same)
                here.add(path)
                if known.get(path) != (about.st_size, about.st_mtime_ns):
                    fresh.append((path, about.st_size, about.st_mtime_ns))
    # A folder that can't be reached just now, such as a drive that is unplugged, keeps its sounds.
    gone = [(p,) for p in known if p not in here and any(Path(p).is_relative_to(f) for f in folders)]
    with index:
        index.executemany("INSERT OR REPLACE INTO sounds (path, size, changed, state) VALUES (?, ?, ?, 'new')", fresh)
        index.executemany("DELETE FROM sounds WHERE path = ?", gone)
        if again:
            index.execute("UPDATE sounds SET state = 'new', tries = 0 WHERE state = 'bad'")


def _after_a_stop(index):
    """Files that were open when the worker last stopped are tried alone. One that keeps crashing is left out."""
    with index:
        index.execute("UPDATE sounds SET tries = tries + 1 WHERE state = 'trying'")
        index.execute("UPDATE sounds SET state = 'bad', why = 'it crashes or freezes whatever opens it' "
                      "WHERE state = 'trying' AND tries >= ?", (MOST_TRIES,))
        index.execute("UPDATE sounds SET state = 'alone' WHERE state = 'trying'")


def counts(index):
    told = dict(index.execute("SELECT state, COUNT(*) FROM sounds GROUP BY state"))
    done, bad = told.get("done", 0), told.get("bad", 0)
    return done, bad, sum(told.values()) - done - bad


def _watch(command, log, progress):
    """Run the worker until it ends. Returns True if it finished by itself with no trouble."""
    quiet = audio.NO_WINDOW | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, text=True, creationflags=quiet)
    heard = queue.Queue()

    def listen():
        for line in worker.stdout:
            heard.put(line)
        heard.put(None)

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    patience = STARTING_SECONDS
    try:
        while True:
            try:
                line = heard.get(timeout=patience)
            except queue.Empty:
                log.write(f"\nNothing happened for {patience} seconds, so the worker was stopped.\n")
                log.flush()
                return False
            if line is None:
                return worker.wait() == 0
            patience = FROZEN_SECONDS
            if line.startswith("did"):
                progress()
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()
        listener.join(5)
        worker.stdout.close()


class _OnlyOne:
    """Keeps two scans from running at once. The lock goes away by itself if the program does."""

    def __enter__(self):
        self.file = open(INDEX.with_suffix(".lock"), "a+")
        try:
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.file.close()
            raise FilmError("The sounds are already being scanned in another window. See how far it is with  "
                            "filmengine\\run.bat index-sounds --status")

    def __exit__(self, *_):
        self.file.close()


def _time_words(seconds):
    minutes = round(seconds / 60)
    return "less than a minute" if minutes < 1 else f"about {minutes} minute{'s' if minutes != 1 else ''}"


def scan(say=print, again=False, folders=None, command=None):
    """Describe every sound that isn't in the index yet. Returns (done, left out)."""
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    with _OnlyOne():
        if command is None:
            model = _model(say)
            command = [str(PYTHON), str(WORKER), "scan", str(INDEX), model, audio.find_ffmpeg() or ""]
        index = connect(INDEX)
        try:
            _ready(index)
            _after_a_stop(index)
            _note_files(index, folders or _folders(), again)
            before, _, left = counts(index)
            say(f"{before} sounds are already done. {left} to do.")
            started, told, failures = time.monotonic(), [time.monotonic()], 0

            def progress():
                if time.monotonic() - told[0] >= 60:
                    told[0] = time.monotonic()
                    done, bad, left_now = counts(index)
                    each = (told[0] - started) / max(1, left - left_now)
                    say(f"{done} done, {left_now} to do, {_time_words(left_now * each)} left.")

            ctypes.windll.kernel32.SetThreadExecutionState(AWAKE)
            with open(INDEX.with_name("sound-index-log.txt"), "w", encoding="utf-8") as log:
                while counts(index)[2]:
                    had = counts(index)[:2]
                    finished = _watch(command, log, progress)
                    _after_a_stop(index)
                    if finished:
                        continue
                    failures = 0 if counts(index)[:2] != had else failures + 1
                    if failures >= MOST_FAILURES:
                        raise FilmError("The scan keeps stopping before it gets anywhere. What is done so far is kept. The details "
                                        f"are in {log.name}")
                    say("Something stopped the scan, perhaps a damaged sound file. Carrying on from there.")
            return counts(index)[:2]
        finally:
            ctypes.windll.kernel32.SetThreadExecutionState(AWAKE_OFF)
            index.close()


def left_out():
    """[(path, why)] for the sounds that couldn't be used."""
    if not INDEX.exists():
        return []
    index = connect(INDEX)
    try:
        return index.execute("SELECT path, why FROM sounds WHERE state = 'bad' ORDER BY path").fetchall()
    finally:
        index.close()


def status():
    if not INDEX.exists():
        return 0, 0, 0
    index = connect(INDEX)
    try:
        return counts(index)
    finally:
        index.close()


def _describe_words(index, words):
    key = " ".join(words.lower().split())
    saved = index.execute("SELECT numbers FROM words WHERE words = ?", (key,)).fetchone()
    if saved:
        return np.frombuffer(saved[0], dtype=np.float32)
    told = subprocess.run([str(PYTHON), str(WORKER), "words", _model()], input=key + "\n", capture_output=True, encoding="utf-8",
                          creationflags=audio.NO_WINDOW)
    if told.returncode:
        raise FilmError("The model that describes sounds could not be started.\n" + told.stderr.strip()[-300:])
    numbers = np.array(json.loads(told.stdout.strip().splitlines()[-1]), dtype=np.float32)
    with index:
        index.execute("INSERT OR REPLACE INTO words VALUES (?, ?)", (key, numbers.tobytes()))
    return numbers


def find(words, count=10, longest=None, shortest=None, dry=False, folder=None):
    """The sounds closest to a description, best first, as dicts with path, seconds, loudness, ring and match."""
    if not words.strip():
        raise FilmError("Say what to look for, such as:  filmengine\\run.bat find-sound heavy wooden door closing")
    if not status()[0]:
        raise FilmError("The sounds haven't been scanned yet. Do that once with:  filmengine\\run.bat index-sounds")
    index = connect(INDEX)
    try:
        wanted = _describe_words(index, words)
        rules, values = ["state = 'done'"], []
        for rule, value in (("seconds <= ?", longest), ("seconds >= ?", shortest), ("path LIKE ?", folder and f"%{folder}%")):
            if value is not None:
                rules.append(rule)
                values.append(value)
        if dry:
            rules.append("ring <= 0.3")
        rows = index.execute("SELECT path, seconds, loudness, ring, numbers FROM sounds WHERE " + " AND ".join(rules), values).fetchall()
    finally:
        index.close()
    if not rows:
        return []
    sizes = [len(r[4]) // 1024 for r in rows]   # 512 numbers of two bytes for each window
    numbers = np.frombuffer(b"".join(r[4] for r in rows), dtype=np.float16).reshape(-1, 512).astype(np.float32)
    best = np.maximum.reduceat(numbers @ wanted, np.cumsum([0] + sizes[:-1]))
    out, seen = [], set()
    for i in np.argsort(-best):
        path, seconds, loud, ring, _ = rows[i]
        same = Path(path).stem.lower(), round(seconds, 1)  # the same recording kept in two kinds of file
        if same in seen:
            continue
        seen.add(same)
        out.append({"path": Path(path), "seconds": seconds, "loudness": loud, "ring": ring, "match": float(best[i])})
        if len(out) == count:
            break
    return out


def script_name(path, finder, folders):
    """What to write in a script to get exactly this file, or None if its name can't be written in one."""
    short = path.stem
    found = finder.path_for(short)
    if found and found.name == path.name and found.stat().st_size == path.stat().st_size and "," not in short:
        return short
    for folder in folders:
        if path.is_relative_to(folder):
            name = path.relative_to(folder).as_posix()
            return None if "," in name else name
    return None
