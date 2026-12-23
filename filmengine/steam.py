"""Steam Audio, by Valve: how much of a sound furniture hides.

It sends many rays from a source the size of a head, so a sound fades smoothly behind the edge, or over the top, of
something in the way. shapes.py asks for it, and uses its own simpler sums when Steam Audio isn't here.

Nothing else uses it. OpenAL still gives sounds their direction, so films keep the heads and loudness they have.

The library is 50 MB, so it isn't kept with the engine: install() fetches Valve's own release into the user's
AppData folder, checks it is the right file, and tries it out in another process. Only then is it ever used.
"""

import ctypes
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from ctypes import POINTER, Structure, byref, c_float, c_int, c_uint, c_void_p
from pathlib import Path

import numpy as np

from .audio import NO_WINDOW
from .errors import FilmError
from .paths import ROOT

VERSION = (4, 8, 1)
NAME = ".".join(map(str, VERSION))
URL = f"https://github.com/ValveSoftware/steam-audio/releases/download/v{NAME}/steamaudio_{NAME}.zip"
ZIP_HASH = "4a0aa5ec1176f38f0b0993a37c2259d9e86f27e22d5e24f83ec4c3cb9a1d5449"
INSIDE = "steamaudio/lib/windows-x64/phonon.dll"
FOLDER = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "FilmEngine" / "steam-audio" / NAME
LIBRARY = FOLDER / "phonon.dll"
WORKS = FOLDER / "works.txt"     # written once it has been tried out on this computer
TEST_SECONDS = 60

HEAD = 0.3          # metres: how big a source is. Bigger fades more slowly
SAMPLES = 128
DIRECT, OCCLUSION, VOLUMETRIC = 1, 8, 1      # from phonon.h


class SteamError(Exception):
    pass


# These follow phonon.h, version 4.8.1. A different version may need different ones.
class Vector(Structure):
    _fields_ = [("x", c_float), ("y", c_float), ("z", c_float)]


class Space(Structure):
    _fields_ = [("right", Vector), ("up", Vector), ("ahead", Vector), ("origin", Vector)]


class ContextSettings(Structure):
    _fields_ = [("version", c_uint), ("log", c_void_p), ("allocate", c_void_p), ("free", c_void_p), ("simd", c_int), ("flags", c_int)]


class SceneSettings(Structure):
    _fields_ = [("type", c_int)] + [(name, c_void_p) for name in
                                    ("closest", "any", "batched_closest", "batched_any", "user", "embree", "radeon")]


class Material(Structure):
    _fields_ = [("absorption", c_float * 3), ("scattering", c_float), ("transmission", c_float * 3)]


class MeshSettings(Structure):
    _fields_ = [("vertices_count", c_int), ("triangles_count", c_int), ("materials_count", c_int),
                ("vertices", c_void_p), ("triangles", c_void_p), ("indices", c_void_p), ("materials", c_void_p)]


class SimulationSettings(Structure):
    _fields_ = [("flags", c_int), ("scene", c_int), ("reflection", c_int), ("occlusion_samples", c_int), ("rays", c_int),
                ("diffuse", c_int), ("duration", c_float), ("order", c_int), ("sources", c_int), ("threads", c_int),
                ("ray_batch", c_int), ("vis_samples", c_int), ("rate", c_int), ("frame", c_int),
                ("opencl", c_void_p), ("radeon", c_void_p), ("tan", c_void_p)]


class SourceSettings(Structure):
    _fields_ = [("flags", c_int)]


class DistanceModel(Structure):
    _fields_ = [("type", c_int), ("least", c_float), ("callback", c_void_p), ("user", c_void_p), ("dirty", c_int)]


class AirModel(Structure):
    _fields_ = [("type", c_int), ("coefficients", c_float * 3), ("callback", c_void_p), ("user", c_void_p), ("dirty", c_int)]


class Directivity(Structure):
    _fields_ = [("weight", c_float), ("power", c_float), ("callback", c_void_p), ("user", c_void_p)]


class BakedData(Structure):
    _fields_ = [("type", c_int), ("variation", c_int), ("center", Vector), ("radius", c_float)]


class Inputs(Structure):
    _fields_ = [("flags", c_int), ("direct", c_int), ("source", Space), ("distance", DistanceModel), ("air", AirModel),
                ("directivity", Directivity), ("occlusion", c_int), ("radius", c_float), ("samples", c_int),
                ("reverb_scale", c_float * 3), ("hybrid_time", c_float), ("hybrid_overlap", c_float), ("baked", c_int),
                ("baked_data", BakedData), ("probes", c_void_p), ("vis_radius", c_float), ("vis_threshold", c_float),
                ("vis_range", c_float), ("path_order", c_int), ("validate", c_int), ("alternate", c_int),
                ("transmission_rays", c_int), ("deviation", c_void_p)]


class SharedInputs(Structure):
    _fields_ = [("listener", Space), ("rays", c_int), ("bounces", c_int), ("duration", c_float), ("order", c_int),
                ("irradiance", c_float), ("callback", c_void_p), ("user", c_void_p)]


class Outputs(Structure):
    """Only the start of it is needed. The rest is room for what the library has after it."""
    _fields_ = [("flags", c_int), ("transmission_type", c_int), ("distance", c_float), ("air", c_float * 3),
                ("directivity", c_float), ("occlusion", c_float), ("transmission", c_float * 3), ("more", ctypes.c_byte * 2048)]


def _space(x=0.0, y=0.0, z=0.0):
    return Space(Vector(1, 0, 0), Vector(0, 1, 0), Vector(0, 0, -1), Vector(x, y, z))


class Steam:
    """Steam Audio, ready to say how much of a source can be seen past a box."""

    def __init__(self):
        if sys.platform != "win32" or ctypes.sizeof(c_void_p) != 8:
            raise SteamError("Steam Audio needs 64-bit Windows here.")
        try:
            self.ipl = ipl = ctypes.CDLL(str(LIBRARY))
        except OSError as e:
            raise SteamError(f"Steam Audio could not be opened. ({e})")
        for name, arguments in {
            "iplContextCreate": [c_void_p, c_void_p], "iplSceneCreate": [c_void_p] * 3, "iplStaticMeshCreate": [c_void_p] * 3,
            "iplSimulatorCreate": [c_void_p] * 3, "iplSourceCreate": [c_void_p] * 3, "iplStaticMeshAdd": [c_void_p] * 2,
            "iplSceneCommit": [c_void_p], "iplSimulatorSetScene": [c_void_p] * 2, "iplSimulatorCommit": [c_void_p],
            "iplSourceAdd": [c_void_p] * 2, "iplSourceSetInputs": [c_void_p, c_int, c_void_p],
            "iplSimulatorSetSharedInputs": [c_void_p, c_int, c_void_p], "iplSimulatorRunDirect": [c_void_p],
            "iplSourceGetOutputs": [c_void_p, c_int, c_void_p],
        }.items():
            call = getattr(ipl, name)
            call.argtypes, call.restype = arguments, c_int if name.endswith("Create") else None
        major, minor, patch = VERSION
        self.context = self._made("iplContextCreate", byref(ContextSettings(version=major << 16 | minor << 8 | patch, simd=3)))
        settings = SimulationSettings(flags=DIRECT, occlusion_samples=SAMPLES, rays=1, diffuse=1, duration=0.1, order=0, sources=1,
                                      threads=1, ray_batch=1, vis_samples=1, rate=44100, frame=1024)
        self.simulator = self._made("iplSimulatorCreate", self.context, byref(settings))
        self.source = self._made("iplSourceCreate", self.simulator, byref(SourceSettings(DIRECT)))
        self.scenes, self.scene = {}, None
        ipl.iplSourceAdd(self.source, self.simulator)

    def _made(self, call, *arguments):
        out = c_void_p()
        if getattr(self.ipl, call)(*arguments, byref(out)) or not out:
            raise SteamError(f"Steam Audio would not start. ({call})")
        return out

    def _box(self, width, height, depth):
        """A scene with one box in it, standing on the floor in the middle."""
        key = round(width, 4), round(height, 4), round(depth, 4)
        if key not in self.scenes:
            corners = np.array([(x, y, z) for x in (-width / 2, width / 2) for y in (0, height) for z in (-depth / 2, depth / 2)],
                               dtype=np.float32)
            sides = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
            triangles = np.array([t for a, b, c, d in sides for t in ((a, b, c), (a, c, d))], dtype=np.int32)
            indices = np.zeros(len(triangles), dtype=np.int32)
            material = Material((0.1, 0.1, 0.1), 0.5, (0.0, 0.0, 0.0))
            scene = self._made("iplSceneCreate", self.context, byref(SceneSettings()))
            mesh = self._made("iplStaticMeshCreate", scene, byref(MeshSettings(
                len(corners), len(triangles), 1, corners.ctypes.data, triangles.ctypes.data, indices.ctypes.data,
                ctypes.addressof(material))))
            self.ipl.iplStaticMeshAdd(mesh, scene)
            self.ipl.iplSceneCommit(scene)
            self.scenes[key] = scene
        return self.scenes[key]

    def seen(self, width, height, depth, sources, listeners):
        """How much of each source can be seen from each listener past a box, from 0 to 1. Both are (n, 3) arrays in
        metres: across, up, and along the depth of the box, from the middle of its bottom."""
        ipl, scene = self.ipl, self._box(width, height, depth)
        if scene is not self.scene:
            ipl.iplSimulatorSetScene(self.simulator, scene)
            ipl.iplSimulatorCommit(self.simulator)
            self.scene = scene
        inputs = Inputs(flags=DIRECT, direct=OCCLUSION, source=_space(), occlusion=VOLUMETRIC, radius=HEAD, samples=SAMPLES)
        shared, outputs = SharedInputs(listener=_space()), Outputs()
        out = np.empty(len(sources))
        for i, (s, e) in enumerate(zip(sources.tolist(), listeners.tolist())):
            inputs.source.origin, shared.listener.origin = Vector(*s), Vector(*e)
            ipl.iplSourceSetInputs(self.source, DIRECT, byref(inputs))
            ipl.iplSimulatorSetSharedInputs(self.simulator, DIRECT, byref(shared))
            ipl.iplSimulatorRunDirect(self.simulator)
            ipl.iplSourceGetOutputs(self.source, DIRECT, byref(outputs))
            out[i] = outputs.occlusion
        if not np.isfinite(out).all():
            raise SteamError("Steam Audio gave an answer that makes no sense.")
        return np.clip(out, 0, 1)


_steam = None       # a Steam, or False once it is known not to work
_lock = threading.RLock()


def ready():
    """True if Steam Audio is installed and has been tried out on this computer."""
    return _steam is not False and WORKS.is_file() and LIBRARY.is_file()


def seen(*box_and_places):
    """See Steam.seen. None if Steam Audio can't be used, so the caller does without it."""
    global _steam
    with _lock:
        if not ready():
            return None
        try:
            _steam = _steam or Steam()
            return _steam.seen(*box_and_places)
        except (SteamError, OSError, AttributeError):
            _steam = False
            return None


def self_test():
    """Raises SteamError if it doesn't work. Run in a process of its own, as it could crash."""
    steam = Steam()
    ears = np.array([[0.0, 1.5, -2.0]] * 4)
    places = np.array([[0.0, 1.5, 2.0], [5.0, 1.5, -2.0], [2.0, 1.5, 2.0], [0.0, 1.5, 2.0]])
    for _ in range(2):
        behind, beside, edge, again = steam.seen(2.0, 2.0, 0.5, places, ears)
        low = steam.seen(2.0, 0.7, 0.5, places[:1], ears[:1])[0]
        if not (behind == again < 0.05 and beside > 0.95 and low > 0.95 and 0 < edge < 1):
            raise SteamError("Steam Audio got a simple room wrong.")


def _try_out():
    start = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "filmengine"]
    try:
        result = subprocess.run(start + ["steam-audio", "--inside"], cwd=str(ROOT), capture_output=True, text=True,
                                timeout=TEST_SECONDS, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as e:
        return f"It could not be tried out. ({type(e).__name__})"
    lines = (result.stdout or "").strip().splitlines()
    return "" if result.returncode == 0 else lines[-1] if lines and result.returncode == 1 else "It crashed when it was tried out."


def install(say=print):
    """Download Steam Audio, check it is the file it should be, and try it out."""
    global _steam
    if ready():
        say(f"Steam Audio {NAME} is already here and works.")
        return
    if not LIBRARY.is_file():
        FOLDER.mkdir(parents=True, exist_ok=True)
        say("Downloading Steam Audio from Valve. It is about 180 MB, and only 50 MB of it is kept.")
        with tempfile.TemporaryDirectory() as folder:
            packed, made = Path(folder) / "steam.zip", hashlib.sha256()
            try:
                with urllib.request.urlopen(URL, timeout=60) as page, open(packed, "wb") as f:
                    while block := page.read(1 << 20):
                        made.update(block)
                        f.write(block)
            except OSError as e:
                raise FilmError(f"Steam Audio could not be downloaded. Films work without it. ({e})")
            if made.hexdigest() != ZIP_HASH:
                raise FilmError("The Steam Audio download isn't the file it should be, so it was thrown away. Films work without it.")
            part = FOLDER / "phonon.part"
            with zipfile.ZipFile(packed) as z:
                part.write_bytes(z.read(INSIDE))
            os.replace(part, LIBRARY)
    problem = _try_out()
    if problem:
        raise FilmError(f"Steam Audio does not work on this computer, so films will do without it. {problem}")
    WORKS.write_text("Steam Audio was tried out here, and it works.\n", encoding="utf-8")
    _steam = None
    say(f"Steam Audio {NAME} is ready.")
