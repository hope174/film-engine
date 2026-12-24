"""Finished pieces of sound, kept so that making a film again only redoes what changed.

A piece is saved under a fingerprint of everything that went into it, so a piece that is found is always right and
nothing ever has to be thrown away by hand. They live outside the films folder, which may be copied to OneDrive,
and the ones used longest ago are deleted when they take up too much room.
"""

import hashlib
import os
import threading
from pathlib import Path

import numpy as np

from .paths import ENGINE_DIR

FOLDER = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "FilmEngine" / "pieces"
MOST_BYTES = 5_000_000_000
VERSION = "1"


def _code():
    """A fingerprint of the code that makes pieces, so a change to it never brings back an old sound."""
    made = hashlib.blake2b(VERSION.encode())
    for name in ("openal3d.py", "effects.py", "reverb.py", "audio.py"):
        try:
            made.update((ENGINE_DIR / name).read_bytes())
        except OSError:  # in the built program, where a new version has a new library folder anyway
            made.update(name.encode())
    return made.digest()


CODE = _code()


def fingerprint(*parts):
    made = hashlib.blake2b(CODE, digest_size=20)
    for part in parts:
        if isinstance(part, np.ndarray):
            made.update(f"{part.dtype}{part.shape}".encode())
            made.update(np.ascontiguousarray(part).data if part.size else b"")
        else:
            made.update(repr(part).encode())
        made.update(b"|")
    return made.hexdigest()


def _path(key):
    return FOLDER / key[:2] / f"{key}.npy"


def find(key):
    """The piece saved under a fingerprint, or None."""
    try:
        piece = np.load(_path(key), allow_pickle=False)
        os.utime(_path(key))
        return piece
    except (OSError, ValueError, EOFError):
        return None


def save(key, piece):
    """Save a piece. Trouble with the disk is never a problem: it is only made again next time."""
    path = _path(key)
    temp = path.with_name(f"{key}.{os.getpid()}.{threading.get_ident()}.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(temp, "wb") as f:
            np.save(f, piece, allow_pickle=False)
        os.replace(temp, path)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def keep(key, make):
    """The piece saved under a fingerprint, or make() it and save it."""
    piece = find(key)
    if piece is None:
        piece = make()
        save(key, piece)
    return piece


def tidy():
    """Delete the pieces used longest ago, if there are too many."""
    try:
        files = [(s.st_mtime, s.st_size, f) for f in FOLDER.rglob("*") if f.is_file() for s in [f.stat()]]
    except OSError:
        return
    room = sum(size for _, size, _ in files) - MOST_BYTES
    for _, size, file in sorted(files, key=lambda f: f[0]):
        if room <= 0:
            break
        try:
            file.unlink()
            room -= size
        except OSError:
            pass
