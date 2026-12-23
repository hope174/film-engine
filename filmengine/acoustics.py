"""Real rooms: how a place with walls answers a sound, for the script line [reverb: real].

Pyroomacoustics works out how long the room rings from its size, floor and furniture, and where the first
reflection from each wall, the floor and the ceiling comes from (the image source method). The later, blurred part is
drawn by OpenAL like every other reverb. Everything is kept gentle on purpose: a real empty room has far more
reverb than is pleasant to listen to in a film.

Across the floor, lengths come in as film distance, and heights in metres, as in shapes.py.
"""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from .errors import FilmError

METRES = 1.524           # what a film distance of 1 stands for: five feet, as in maps.py
CEILING = 2.5
SPEED = 343.0
BANDS = [125, 250, 500, 1000, 2000, 4000]
MIDDLE, HIGH = 3, 5      # the bands used for a reflection's loudness and for how dull it is
EARLY = 0.5              # how much of a real room's reverb is its first reflections, as energy
LEAST_AMOUNT, PER_SECOND, MOST_AMOUNT = 6, 24, 40   # keeps it gentle
SOFTER = 0.4             # the first reflections are sharper than a blurred tail, so this much is as strong to the ear
NEAREST = 0.1            # metres everything stays from the walls

# How much of a sound each surface soaks up, in each band.
WALLS = [0.15, 0.12, 0.10, 0.10, 0.11, 0.12]        # plaster, with some pictures and shelves
OVERHEAD = [0.12, 0.10, 0.08, 0.07, 0.07, 0.07]
WOOD = [0.15, 0.12, 0.10, 0.08, 0.07, 0.07]
FLOORS = [(("carpet", "rug"), [0.05, 0.10, 0.25, 0.40, 0.50, 0.60]),
          (("tile", "marble", "stone", "concrete", "ceramic", "cement"), [0.01, 0.01, 0.02, 0.02, 0.02, 0.03])]
SOFT = [0.25, 0.40, 0.55, 0.65, 0.65, 0.60]         # couches, chairs and beds
SOLID = [0.10] * 6


@dataclass(frozen=True)
class Shape:
    """A room as Pyroomacoustics wants it: width, depth and height in metres, and what the sides, floor and ceiling soak up."""
    size: tuple
    sides: tuple
    floor: tuple
    ceiling: tuple


def library():
    try:
        import pyroomacoustics
    except ImportError as e:
        raise FilmError("[reverb: real] needs Pyroomacoustics, which isn't installed. Double-click Setup.bat to add it, or "
                        f"name a kind of room instead, such as [reverb: hallway]. ({e})")
    return pyroomacoustics


def _floor(name):
    name = (name or "").lower()
    return next((soaks for words, soaks in FLOORS if any(w in name for w in words)), WOOD)


def shape(walls, floor=None, things=(), rugs=(), words=()):
    """The Shape of a place. walls is (left, right, back, front), things are shapes.Thing, rugs are (Thing, floor)."""
    left, right, back, front = walls
    wide, deep = max(1.0, (right - left) * METRES), max(1.0, (front - back) * METRES)
    surface = 2 * (wide * deep + wide * CEILING + deep * CEILING)
    extra = np.zeros(len(BANDS))      # what the furniture soaks up, shared out over the whole room
    for thing in things:
        w, d = thing.width * METRES, thing.depth * METRES
        extra += (w * d + 2 * (w + d) * thing.height) * np.array(SOLID if thing.kind == "solid" else SOFT)
    for rug, kind in rugs:
        extra += rug.width * rug.depth * METRES ** 2 * np.clip(np.subtract(_floor(kind), _floor(floor)), 0, 1)
    more = 1.6 if "dull" in words else 0.5 if "bright" in words else 1.0

    def soaks(values):
        return tuple(np.clip((np.array(values) + extra / surface) * more, 0.01, 0.9).round(4).tolist())
    return Shape((round(wide, 3), round(deep, 3), CEILING), soaks(WALLS), soaks(_floor(floor)), soaks(OVERHEAD))


def _room(shape):
    pra = library()

    def material(soaks):
        return pra.Material({"description": "surface", "coeffs": list(soaks), "center_freqs": BANDS})
    sides, floor, ceiling = (material(s) for s in (shape.sides, shape.floor, shape.ceiling))
    return pra.ShoeBox(list(shape.size), fs=44100, max_order=1, air_absorption=False,
                       materials={"west": sides, "east": sides, "south": sides, "north": sides, "floor": floor, "ceiling": ceiling})


@lru_cache(maxsize=64)
def measure(shape):
    """(amount, decay, brightness, size) of a room, as reverb.Room has them."""
    decay = float(np.clip(_room(shape).rt60_theory(formula="eyring"), 0.2, 4.0))
    w, d, h = shape.size
    soaked = [2 * h * (w + d) * s + w * d * (f + c) for s, f, c in zip(shape.sides, shape.floor, shape.ceiling)]
    rings = soaked[MIDDLE] / soaked[HIGH]       # how long high sounds last, compared with voices
    return (round(min(MOST_AMOUNT, LEAST_AMOUNT + PER_SECOND * decay), 1), round(decay, 2),
            round(float(np.clip(0.7 * (rings - 0.25) / 0.75, 0.1, 0.7)) * 100), round((w * d) ** 0.5, 1))


@dataclass
class Reflections:
    """The first reflection from each of the six sides of a room. Each array is (sides, moments)."""
    delay: np.ndarray       # seconds after the sound itself
    gain: np.ndarray        # as loud as the sound is at distance 1 is 1
    high: np.ndarray        # how much is left of its high part, compared with the rest
    angle: np.ndarray       # which way it comes from, with no turning of the head
    up: np.ndarray


def _bounces(room, source, ears):
    """(place of the image, middle gain, high gain) for each side, always in the same order."""
    room.sources, room.mic_array = [], None
    room.add_source(source)
    room.add_microphone(ears)
    room.image_source_model()
    made = room.sources[0]
    which = sorted((tuple(xyz), i) for i, xyz in enumerate(made.orders_xyz.T.tolist()) if made.orders[i] == 1)
    index = [i for _, i in which]
    return made.images[:, index].T, made.damping[MIDDLE, index], made.damping[HIGH, index]


def reflections(shape, source, ears):
    """source and ears are (moments, 3) arrays in metres, from the back left corner of the floor."""
    room, most = _room(shape), np.array(shape.size) - NEAREST
    source, ears = np.clip(source, NEAREST, most), np.clip(ears, NEAREST, most)
    images, middle, high = (np.array(v) for v in zip(*(_bounces(room, s, e) for s, e in zip(source, ears))))
    way = images - ears[:, None, :]
    far = np.linalg.norm(way, axis=2)
    straight = np.linalg.norm(source - ears, axis=1)[:, None]
    return Reflections(((far - straight) / SPEED).T, (middle * METRES / far).T, (high / middle).T,
                       np.degrees(np.unwrap(np.arctan2(way[..., 0], way[..., 1]), axis=0)).T,
                       np.degrees(np.arcsin(way[..., 2] / far)).T)


@lru_cache(maxsize=64)
def usual_gain(shape):
    """How loud all the first reflections are together for someone in the middle, speaking at distance 1."""
    w, d, _ = shape.size
    here = np.array([[w / 2, d / 2, 1.5]])
    return float(np.sqrt((reflections(shape, here + [[0, min(METRES, d / 2 - NEAREST), 0]], here).gain ** 2).sum()))
