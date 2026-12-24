"""3D sound for headphones, using OpenAL Soft. Every film is placed with it.

OpenAL is only used for direction: it copies what a head and two ears do to a sound, so that
behind, above and to one side are heard as they really are. Loudness, distance and closed doors are
worked out by effects.py. There is no echo unless the script gives a place a [reverb: ...], and then
OpenAL's room reverb is drawn apart from the sound itself, which stays exactly as it was.

Everyone's ears are different, so there are several heads to choose from, in openal/heads. See heads().

Nothing is played. OpenAL draws the sound straight into memory (a "loopback" device), so no
sound card is needed. OpenAL can misbehave on some computers, so it is first tried out in
a separate process, where a crash does no harm: see works_here(). When it can't be used,
films fall back to the old panning in effects.OldPlacer, with a warning.
"""

import ctypes
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from ctypes import POINTER, byref, c_char_p, c_float, c_int, c_uint, c_void_p

import numpy as np

from . import effects, pieces
from .audio import NO_WINDOW, SAMPLE_RATE
from .paths import EARS_FILE, ENGINE_DIR, ROOT

FOLDER = ENGINE_DIR / "openal"
LIBRARY = FOLDER / "soft_oal.dll"
HEADS = FOLDER / "heads"
BUILT_IN = "Built-In HRTF"
USUAL_HEAD = "average"          # the one built in to OpenAL
BLOCK = SAMPLE_RATE // 100      # positions change this often
TAIL = 2048                     # silence drawn after each sound, so nothing is left for the next one
CLEAN_ANGLE, FULL_ANGLE = 5, 20   # straight ahead stays untouched; by the second angle it is all 3D
BEHIND = 0.65                   # how much duller things are behind you, as ears alone mix up front and back
TEST_SECONDS = 30
STRETCH, RUN_UP = 1000, 25      # blocks: long sounds are drawn in stretches, each with a run-up to settle in

ALC_FREQUENCY, ALC_FORMAT_CHANNELS, ALC_FORMAT_TYPE = 0x1007, 0x1990, 0x1991
ALC_STEREO, ALC_FLOAT = 0x1501, 0x1406
ALC_HRTF, ALC_OUTPUT_LIMITER = 0x1992, 0x199A
AL_POSITION, AL_VELOCITY, AL_BUFFER, AL_RADIUS = 0x1004, 0x1006, 0x1009, 0x1031
AL_FORMAT_MONO_FLOAT32 = 0x10010
ALC_HRTF_COUNT, ALC_HRTF_NAME, ALC_HRTF_ID = 0x1994, 0x1995, 0x1996
AL_DIRECT_FILTER, AL_AUXILIARY_SEND_FILTER = 0x20005, 0x20006
AL_FILTER_TYPE, AL_FILTER_LOWPASS, AL_LOWPASS_GAIN = 0x8001, 1, 1
AL_EFFECT_TYPE, AL_EFFECT_EAXREVERB, AL_EFFECTSLOT_EFFECT = 0x8001, 0x8000, 1
# The settings of OpenAL's reverb that a room uses. The rest keep their usual values: no repeats and no wobble.
REVERB_SETTINGS = {"density": 1, "diffusion": 2, "gain": 3, "gain_high": 4, "decay": 6, "decay_high": 7,
                   "first_gain": 9, "first_delay": 10, "late_gain": 12, "late_delay": 13}


class OpenALError(Exception):
    """3D sound can't be used. Films fall back to the old panning, with a warning."""


_library = None
_lock = threading.RLock()   # held while OpenAL is loaded, opened or closed. Each thread draws with Ears of its own.
AT_ONCE = max(1, min(8, (os.cpu_count() or 2) // 2))   # how many sounds are placed at the same time


def _load():
    global _library
    if _library is not None:
        return _library
    if sys.platform != "win32" or ctypes.sizeof(c_void_p) != 8:
        raise OpenALError("3D sound needs 64-bit Windows.")
    if not LIBRARY.is_file():
        raise OpenALError("The file soft_oal.dll is missing.")
    os.environ["ALSOFT_CONF"] = str(FOLDER / "settings.ini")
    os.environ["FILM_HEADS"] = str(HEADS)   # settings.ini uses it
    try:
        al = ctypes.CDLL(str(LIBRARY))
        for name, result, arguments in [
            ("alcLoopbackOpenDeviceSOFT", c_void_p, [c_char_p]),
            ("alcIsRenderFormatSupportedSOFT", ctypes.c_byte, [c_void_p, c_int, c_int, c_int]),
            ("alcRenderSamplesSOFT", None, [c_void_p, c_void_p, c_int]),
            ("alcCreateContext", c_void_p, [c_void_p, POINTER(c_int)]),
            ("alcMakeContextCurrent", ctypes.c_byte, [c_void_p]),
            ("alcDestroyContext", None, [c_void_p]),
            ("alcCloseDevice", ctypes.c_byte, [c_void_p]),
            ("alcGetIntegerv", None, [c_void_p, c_int, c_int, POINTER(c_int)]),
            ("alGetError", c_int, []),
            ("alDistanceModel", None, [c_int]),
            ("alGenBuffers", None, [c_int, POINTER(c_uint)]),
            ("alDeleteBuffers", None, [c_int, POINTER(c_uint)]),
            ("alBufferData", None, [c_uint, c_int, c_void_p, c_int, c_int]),
            ("alGenSources", None, [c_int, POINTER(c_uint)]),
            ("alDeleteSources", None, [c_int, POINTER(c_uint)]),
            ("alSourcei", None, [c_uint, c_int, c_int]),
            ("alSource3f", None, [c_uint, c_int, c_float, c_float, c_float]),
            ("alSourcef", None, [c_uint, c_int, c_float]),
            ("alSourcePlay", None, [c_uint]),
            ("alcSetThreadContext", ctypes.c_byte, [c_void_p]),
            ("alcResetDeviceSOFT", ctypes.c_byte, [c_void_p, POINTER(c_int)]),
            ("alcGetStringiSOFT", c_char_p, [c_void_p, c_int, c_int]),
            ("alSource3i", None, [c_uint, c_int, c_int, c_int, c_int]),
            ("alGenFilters", None, [c_int, POINTER(c_uint)]),
            ("alDeleteFilters", None, [c_int, POINTER(c_uint)]),
            ("alFilteri", None, [c_uint, c_int, c_int]),
            ("alFilterf", None, [c_uint, c_int, c_float]),
            ("alGenEffects", None, [c_int, POINTER(c_uint)]),
            ("alDeleteEffects", None, [c_int, POINTER(c_uint)]),
            ("alEffecti", None, [c_uint, c_int, c_int]),
            ("alEffectf", None, [c_uint, c_int, c_float]),
            ("alGenAuxiliaryEffectSlots", None, [c_int, POINTER(c_uint)]),
            ("alDeleteAuxiliaryEffectSlots", None, [c_int, POINTER(c_uint)]),
            ("alAuxiliaryEffectSloti", None, [c_uint, c_int, c_int]),
        ]:
            function = getattr(al, name)
            function.restype, function.argtypes = result, arguments
    except (OSError, AttributeError) as e:
        raise OpenALError(f"OpenAL could not be loaded. ({e})")
    _library = al
    return al


def chosen_head():
    """The head chosen on this computer with the ears command, for films that don't name one."""
    try:
        name = EARS_FILE.read_text(encoding="utf-8-sig").strip().lower()
    except OSError:
        return USUAL_HEAD
    return name if name in heads() else USUAL_HEAD


def heads():
    """The names of the heads a film can be heard through."""
    return [USUAL_HEAD] + sorted(f.stem for f in HEADS.glob("*.mhr"))


class Ears:
    """An OpenAL listener that draws sounds into memory. Use it in a with block."""

    def __init__(self):
        self.al = _load()
        self.device = self.context = None
        self.delay, self.level = 0, 1.0
        self.head, self._measured = None, {}
        self._reverb_levels = {}

    def __enter__(self):
        try:
            with _lock:
                self._open()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _open(self):
        al = self.al
        self.device = al.alcLoopbackOpenDeviceSOFT(None)
        if not self.device:
            raise OpenALError("OpenAL would not start.")
        if not al.alcIsRenderFormatSupportedSOFT(self.device, SAMPLE_RATE, ALC_STEREO, ALC_FLOAT):
            raise OpenALError("OpenAL can't make this kind of sound here.")
        self.context = al.alcCreateContext(self.device, self._wanted())
        if not self.context or not al.alcSetThreadContext(self.context):
            raise OpenALError("OpenAL would not start.")
        al.alDistanceModel(0)
        count = c_int(0)
        al.alcGetIntegerv(self.device, ALC_HRTF_COUNT, 1, byref(count))
        self._ids = {al.alcGetStringiSOFT(self.device, ALC_HRTF_NAME, i).decode("utf-8", "replace"): i
                     for i in range(count.value)}
        if BUILT_IN not in self._ids:
            raise OpenALError("OpenAL's usual head is missing.")
        self._ids[USUAL_HEAD] = self._ids[BUILT_IN]
        self.wear(USUAL_HEAD)

    @staticmethod
    def _wanted(*more):
        words = (ALC_FREQUENCY, SAMPLE_RATE, ALC_FORMAT_CHANNELS, ALC_STEREO, ALC_FORMAT_TYPE, ALC_FLOAT,
                 ALC_HRTF, 1, ALC_OUTPUT_LIMITER, 0, *more, 0, 0)
        return (c_int * len(words))(*words)

    def wear(self, head):
        """Hear everything from now on through another head: one of heads()."""
        if head == self.head:
            return
        if head not in self._ids:
            raise OpenALError(f"The head {head} could not be loaded.")
        al, status = self.al, c_int(0)
        if not al.alcResetDeviceSOFT(self.device, self._wanted(ALC_HRTF_ID, self._ids[head])):
            raise OpenALError(f"The head {head} could not be used.")
        al.alcGetIntegerv(self.device, ALC_HRTF, 1, byref(status))
        if status.value != 1:
            raise OpenALError("OpenAL's headphone sound is not available.")
        if head not in self._measured:
            self.delay, self.level = 0, 1.0
            self._calibrate()
            self._measured[head] = self.delay, self.level
        self.head = head
        self.delay, self.level = self._measured[head]

    def __exit__(self, *_):
        with _lock:
            try:
                if self.context:
                    self.al.alcSetThreadContext(None)
                    self.al.alcDestroyContext(self.context)
                if self.device:
                    self.al.alcCloseDevice(self.device)
            finally:
                self.device = self.context = None

    def _calibrate(self):
        """Find OpenAL's small delay, and the volume that makes straight ahead as loud as it was."""
        click = np.zeros(4096, dtype=np.float32)
        click[0] = 0.5
        ahead = self.draw(click, np.zeros(1), np.zeros(1))
        if not np.abs(ahead).max() > 1e-4:
            raise OpenALError("OpenAL made no sound.")
        self.delay = int(np.abs(ahead).sum(axis=1).argmax())
        # Where voices are strongest, so that voices keep their level.
        rng = np.random.default_rng(3)
        noise = effects._filter(rng.normal(0, 0.1, (SAMPLE_RATE, 2)), "bandpass", [200, 3000], order=2)[:, 0]
        heard = self.draw(noise, np.zeros(1), np.zeros(1))
        self.level = float(noise.std() / np.sqrt((heard ** 2).mean()))

    def draw(self, mono, angle, up, away=None, size=0.0, room=None):
        """mono sound in, stereo out, the same length. angle and up hold one value for every
        10 ms, or one value for a sound that keeps still. away is how fast it is leaving, in metres
        a second, which bends its pitch (the Doppler effect). size is how many degrees of the
        space around the listener it fills. With a room (REVERB_SETTINGS names and values),
        only the sound of the room answering is drawn, and not the sound itself."""
        al, n = self.al, len(mono)
        if n == 0:
            return np.zeros((0, 2), dtype=np.float32)
        mono = np.ascontiguousarray(mono, dtype=np.float32)
        total = n + self.delay + TAIL
        out = np.zeros((total, 2), dtype=np.float32)
        a, e = np.radians(angle), np.radians(up)
        x, y, z = np.sin(a) * np.cos(e), np.sin(e) * np.ones_like(a), -np.cos(a) * np.cos(e)
        still = away is None and len(a) == 1 or away is None and (np.ptp(x) < 1e-4 and np.ptp(y) < 1e-4 and np.ptp(z) < 1e-4)
        al.alcSetThreadContext(self.context)   # other Ears may have been used on this thread since
        al.alGetError()
        buffer, source = c_uint(0), c_uint(0)
        al.alGenBuffers(1, byref(buffer))
        al.alGenSources(1, byref(source))
        undo = []
        try:
            if room:
                undo = self._in_room(source.value, room)
            al.alBufferData(buffer, AL_FORMAT_MONO_FLOAT32, mono.ctypes.data, n * 4, SAMPLE_RATE)
            al.alSourcei(source, AL_BUFFER, buffer.value)
            al.alSource3f(source, AL_POSITION, x[0], y[0], z[0])
            if size:  # OpenAL works the angle back out from a radius, seen from 1 away
                radius = np.sin(np.radians(size / 2)) if size <= 180 else 180 / max(360 - size, 0.5)
                al.alSourcef(source, AL_RADIUS, float(radius))
            al.alSourcePlay(source)
            if al.alGetError():
                raise OpenALError("OpenAL refused a sound.")
            step = 65536 if still else BLOCK
            for i, at in enumerate(range(0, total, step)):
                if not still and i < len(a):
                    al.alSource3f(source, AL_POSITION, x[i], y[i], z[i])
                    if away is not None:
                        al.alSource3f(source, AL_VELOCITY, x[i] * away[i], y[i] * away[i], z[i] * away[i])
                al.alcRenderSamplesSOFT(self.device, out[at:].ctypes.data, min(step, total - at))
        finally:
            al.alDeleteSources(1, byref(source))
            for delete, thing in undo:
                delete(1, byref(thing))
            al.alDeleteBuffers(1, byref(buffer))
        if al.alGetError() or not np.isfinite(out).all():
            raise OpenALError("OpenAL had a problem while making a sound.")
        return out[self.delay:self.delay + n] * self.level


    def _in_room(self, source, room):
        """Send a source to a reverb of its own and silence the source itself. Returns what to delete afterwards."""
        al = self.al
        effect, slot, silence = c_uint(0), c_uint(0), c_uint(0)
        al.alGenEffects(1, byref(effect))
        al.alGenAuxiliaryEffectSlots(1, byref(slot))
        al.alGenFilters(1, byref(silence))
        al.alEffecti(effect, AL_EFFECT_TYPE, AL_EFFECT_EAXREVERB)
        for name, value in room.items():
            al.alEffectf(effect, REVERB_SETTINGS[name], value)
        al.alAuxiliaryEffectSloti(slot, AL_EFFECTSLOT_EFFECT, effect.value)
        al.alFilteri(silence, AL_FILTER_TYPE, AL_FILTER_LOWPASS)
        al.alFilterf(silence, AL_LOWPASS_GAIN, 0.0)
        al.alSourcei(source, AL_DIRECT_FILTER, silence.value)
        al.alSource3i(source, AL_AUXILIARY_SEND_FILTER, slot.value, 0, 0)
        return [(al.alDeleteAuxiliaryEffectSlots, slot), (al.alDeleteEffects, effect), (al.alDeleteFilters, silence)]

    def room(self, mono, angle, up, room):
        """The sound of a room answering, in stereo, with its tail. room is a reverb.Room. At amount 100 it holds
        as much sound as the voice itself does at distance 1."""
        tail = int(room.tail * SAMPLE_RATE)
        settings = room.settings()
        key = self.head, tuple(settings.items())
        if key not in self._reverb_levels:
            rng = np.random.default_rng(7)
            burst = effects._filter(rng.normal(0, 0.1, (SAMPLE_RATE // 2, 2)), "bandpass", [200, 3000], order=2)[:, 0]
            heard = self.draw(np.pad(burst, (0, tail)), np.zeros(1), np.zeros(1), room=settings)
            if not (heard ** 2).sum() > 0:
                raise OpenALError("OpenAL made no reverb.")
            self._reverb_levels[key] = float(np.sqrt((burst ** 2).sum() / ((heard ** 2).sum() / 2)))
        out = self.draw(np.pad(mono, (0, tail)), angle, up, room=settings)
        return out * (self._reverb_levels[key] * room.amount / 100)


class Placer:
    """Places sounds around the listener in 3D: position() for a fixed spot or simple movement,
    place() for something on the stage, and put() for a sound that says where it is in its options."""

    def __init__(self, ears):
        self.ears = ears

    def wear(self, head):
        self.ears.wear(head)

    def together(self, jobs):
        """Do pieces of work that don't depend on each other, several at once. Each is job(placer), and is given a placer
        that nothing else is using. Returns what they return, in the order of jobs."""
        if min(AT_ONCE, len(jobs)) < 2:
            return [job(self) for job in jobs]
        results, waiting, stop = [None] * len(jobs), iter(list(enumerate(jobs))), threading.Event()
        taking = threading.Lock()

        def work():
            try:
                with Ears() as ears:
                    placer = Placer(ears)
                    while not stop.is_set():
                        with taking:
                            i, job = next(waiting, (None, None))
                        if job is None:
                            return
                        results[i] = job(placer)
            except BaseException:
                stop.set()   # the others needn't finish what will be thrown away
                raise

        with ThreadPoolExecutor(min(AT_ONCE, len(jobs))) as team:
            for worker in [team.submit(work) for _ in range(min(AT_ONCE, len(jobs)))]:
                worker.result()
        return results

    def room(self, mono, angle, up, room):
        """How a room answers a sound made in it, with its tail, or None where there is no reverb."""
        up = np.full(len(angle), float(up or 0.0)) if np.ndim(up) == 0 else np.asarray(up, dtype=float)
        angle = np.asarray(angle, dtype=float)
        return pieces.keep(pieces.fingerprint("room", self.ears.head, mono, angle, up, room),
                           lambda: self.ears.room(mono, angle, up, room))

    def reflections(self, mono, found, gain):
        """The first reflections of a sound, each from its own direction. found is an acoustics.Reflections."""
        return pieces.keep(pieces.fingerprint("reflections", self.ears.head, mono, gain, found.delay, found.gain, found.high,
                                              found.angle, found.up), lambda: self._draw_reflections(mono, found, gain))

    def _draw_reflections(self, mono, found, gain):
        n = len(mono)
        total = n + int(found.delay.max() * SAMPLE_RATE) + 2
        low = effects._filter(np.stack([mono, mono], axis=1), "lowpass", 2000, order=2)[:, 0]
        out = np.zeros((total, 2), dtype=np.float32)
        for delay, loud, high, angle, up in zip(found.delay, found.gain, found.high, found.angle, found.up):
            if len(delay) == 1:
                shift = int(round(delay[0] * SAMPLE_RATE))
                bounce = np.zeros(total, dtype=np.float32)
                bounce[shift:shift + n] = (low + (mono - low) * high[0]) * loud[0]
            else:
                samples = np.arange(total)
                at = np.minimum(samples / BLOCK, len(delay) - 1)
                follow = [np.interp(at, np.arange(len(delay)), values) for values in (delay, loud, high)]
                heard = samples - follow[0] * SAMPLE_RATE
                deep, whole = (np.interp(heard, np.arange(n), clip, left=0, right=0) for clip in (low, mono))
                bounce = ((deep + (whole - deep) * follow[2]) * follow[1]).astype(np.float32)
            out += self.ears.draw(bounce, angle, up)
        return out * gain

    def position(self, audio, angle=None, distance=None, movement=None, up=None):
        if angle is None and distance is None and movement is None and up is None:
            return audio
        count = max(2, len(audio) // BLOCK + 1)
        angles = np.full(count, float(angle or 0.0))
        if movement in effects.SWEEPS:
            angles = np.linspace(*effects.SWEEPS[movement], count)
        out = self._around(audio, angles, np.full(count, float(distance if distance is not None else 1.0)), up)
        return effects.approach(out, movement)

    def place(self, audio, angle, distance, wall, level=None, up=None, size=None):
        return effects.place_sound(audio, angle, distance, wall, level,
                                   placed=lambda clip: self._around(clip, angle, distance, up, size))

    def put(self, audio, opts):
        if opts.movement in effects.JOURNEYS:
            angle, distance, up, away = effects.journey(opts, len(audio))
            return self._around(audio, angle, distance, up, opts.size, away)
        if opts.size:
            count = max(2, len(audio) // BLOCK + 1)
            angles = np.full(count, float(opts.angle or 0.0))
            if opts.movement in effects.SWEEPS:
                angles = np.linspace(*effects.SWEEPS[opts.movement], count)
            distance = np.full(count, float(opts.distance if opts.distance is not None else 1.0))
            return effects.approach(self._around(audio, angles, distance, opts.up, opts.size), opts.movement)
        return self.position(audio, opts.angle, opts.distance, opts.movement, opts.up)

    def _around(self, audio, angle, distance, up, size=None, away=None):
        if away is not None and np.any(away):
            # Bending the pitch plays the recording a little early or late, so loudness and distance
            # have to be put on afterwards, or the loudest moment would miss the closest one.
            near = np.full(len(angle), 1.0)
            out = self._draw_sized(audio, angle, near, up, size, away)
            ears = [effects.from_afar(out[:, [ear, ear]], angle, distance, behind=BEHIND) for ear in (0, 1)]
            return np.stack(ears, axis=1)
        return self._draw_sized(audio, angle, distance, up, size)

    @staticmethod
    def _mono(audio, angle, distance, away):
        if away is not None:
            return audio.mean(axis=1)
        return effects.from_afar(audio, angle, distance, behind=BEHIND)

    def _draw_sized(self, audio, angle, distance, up, size=None, away=None):
        """Draw a sound, or find it already drawn. A long one, such as a fridge through a whole scene, is done in
        stretches, so changing one moment of a film doesn't mean drawing all of it again."""
        angle, distance = np.asarray(angle, dtype=float), np.asarray(distance, dtype=float)
        up = np.full(len(angle), float(up or 0.0)) if np.ndim(up) == 0 else np.asarray(up, dtype=float)

        def drawn(*parts):
            return pieces.keep(pieces.fingerprint("drawn", self.ears.head, size, away, *parts),
                               lambda: self._draw_piece(*parts, size, away))

        n = len(audio)
        if away is not None or n < 2 * STRETCH * BLOCK:
            return drawn(audio, angle, distance, up)
        blocks = -(-n // BLOCK)
        times, given = np.arange(blocks + 1) * BLOCK, np.linspace(0, n, len(angle))
        angle, distance, up = (np.interp(times, given, values) for values in (angle, distance, up))
        out = np.empty((n, 2), dtype=np.float32)
        for first in range(0, blocks, STRETCH):
            begin, last = max(0, first - RUN_UP), min(blocks, first + STRETCH)
            end = min(blocks, last + 2)
            piece = drawn(audio[begin * BLOCK:end * BLOCK], *(v[begin:end + 1] for v in (angle, distance, up)))
            here = slice(first * BLOCK, min(n, last * BLOCK))
            out[here] = piece[(first - begin) * BLOCK:][:here.stop - here.start]
        return out

    def _draw_piece(self, audio, angle, distance, up, size=None, away=None):
        if size:
            # A big sound keeps its two channels apart, each filling its own half of the space.
            halves = [self.ears.draw(self._mono(audio[:, [ear, ear]], angle, distance, away),
                                     np.asarray(angle, dtype=float) + side * size / 4, up, away, size / 2)
                      for ear, side in ((0, -1), (1, 1))]
            return ((halves[0] + halves[1]) / 2).astype(np.float32)
        mono = self._mono(audio, angle, distance, away)
        turned = np.abs((np.asarray(angle) + 180) % 360 - 180)
        if away is not None and np.any(away):
            return self.ears.draw(mono, np.asarray(angle, dtype=float), up, away)  # its pitch is changing throughout
        share = np.clip((np.maximum(turned, np.abs(up)) - CLEAN_ANGLE) / (FULL_ANGLE - CLEAN_ANGLE), 0, 1)
        clean = np.stack([mono, mono], axis=1)
        if not share.any():
            return clean
        drawn = self.ears.draw(mono, np.asarray(angle, dtype=float), up)
        if share.all() and share.min() == 1:
            return drawn
        share = effects.envelope(share, len(mono))
        return (clean * (1 - share) + drawn * share).astype(np.float32)


def self_test():
    """Draw a few sounds and check they come out right. Raises OpenALError if not."""
    rng = np.random.default_rng(5)
    noise = rng.normal(0, 0.1, SAMPLE_RATE // 2).astype(np.float32)

    def loudness(ears, angle, up=0.0):
        out = ears.draw(noise, np.full(51, float(angle)), np.full(51, float(up)))
        return np.sqrt((out ** 2).mean(axis=0))

    for _ in range(2):  # twice, because some computers only manage it once
        with Ears() as ears:
            left, right, ahead, behind = (loudness(ears, a) for a in (-90, 90, 0, 180))
            if not (left[0] > 1.5 * left[1] and right[1] > 1.5 * right[0]):
                raise OpenALError("OpenAL mixed up left and right.")
            if abs(ahead[0] / ahead[1] - 1) > 0.15 or abs(behind[0] / behind[1] - 1) > 0.15:
                raise OpenALError("OpenAL put the middle in the wrong place.")
            moving = ears.draw(noise, np.linspace(-180, 180, 51), np.zeros(51))
            if not 0 < np.abs(moving).max() < 5:
                raise OpenALError("OpenAL had a problem with a moving sound.")


_verdict = None


def works_here():
    """"" if 3D sound works on this computer, or why it doesn't. The test runs in another process,
    so even a crash or a freeze inside OpenAL can't hurt the film maker."""
    global _verdict
    if _verdict is None:
        start = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "filmengine"]
        try:
            result = subprocess.run(start + ["sound-check", "--inside"], cwd=str(ROOT), capture_output=True, text=True,
                                    timeout=TEST_SECONDS, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
            if result.returncode == 0:
                _verdict = ""
            else:
                lines = (result.stdout or "").strip().splitlines()
                _verdict = lines[-1] if lines and result.returncode == 1 else "OpenAL crashed when it was tried out."
        except subprocess.TimeoutExpired:
            _verdict = "OpenAL froze when it was tried out."
        except OSError as e:
            _verdict = f"OpenAL could not be tried out. ({e})"
    return _verdict
