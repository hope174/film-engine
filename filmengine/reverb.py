"""The sound of rooms, for the script line [reverb: hallway, amount 30].

A Room is described the way a person would: how big it is, how long its sound lasts, how bright it is and how
much of it is heard. settings() turns that into the numbers OpenAL's reverb wants. openal3d.py draws it.
"""

from dataclasses import dataclass, replace

from . import acoustics

SPEED_OF_SOUND = 343.0
MOST = {"amount": 200, "decay": 10, "brightness": 100, "size": 60}
LEAST = {"amount": 0, "decay": 0.1, "brightness": 0, "size": 1}


@dataclass(frozen=True)
class Room:
    amount: float       # 100 is as much reverb as voice, for someone at distance 1
    decay: float        # seconds for it to die away
    brightness: float   # 0 is dull, like carpet and curtains; 100 is hard, like tiles
    size: float         # metres across, which sets how soon the first reflections come
    shape: object = None   # an acoustics.Shape, for a real room, whose first reflections come from its own walls

    def changed(self, **values):
        return replace(self, **{k: float(min(MOST[k], max(LEAST[k], v))) for k, v in values.items()})

    @property
    def tail(self):
        """Seconds to keep listening for after a sound ends."""
        return self.decay * 1.1 + 0.15

    def in_words(self):
        return (f"amount {self.amount:g}, decay {self.decay:g}, brightness {self.brightness:g}, size {self.size:g}")

    def settings(self):
        bright = self.brightness / 100
        first = min(0.3, self.size / 2 / SPEED_OF_SOUND)   # to the nearest wall and back, from the middle
        return {
            "density": min(1.0, 0.35 + self.size / 15), "diffusion": 1.0, "gain": 0.32,
            "gain_high": 0.03 + 0.97 * bright ** 1.5, "decay": self.decay, "decay_high": 0.25 + 0.75 * bright,
            # A short-lived room is mostly its first reflections; a long one is mostly tail.
            "first_gain": 0.5 / (1 + self.decay), "first_delay": first,
            "late_gain": 1.0, "late_delay": min(0.1, 0.004 + first / 2),
        }


@dataclass(frozen=True)
class RealRoom:
    """[reverb: real], which is worked out from the walls, floor and furniture of the place it belongs to."""
    words: tuple = ()
    numbers: tuple = ()     # exact numbers from the script, which win

    def in_words(self):
        return "worked out from the walls, floor and furniture"

    def measured(self, walls, floor, things, rugs):
        shape = acoustics.shape(walls, floor, things, rugs, self.words)
        return _changed(Room(*acoustics.measure(shape), shape=shape), [w for w in self.words if w in ("light", "heavy")],
                        dict(self.numbers))


# Ordinary rooms are kept gentle, as a real room with furniture is.
ROOMS = {
    "bedroom": Room(12, 0.3, 25, 4),
    "living room": Room(15, 0.4, 30, 6),
    "small room": Room(18, 0.35, 45, 3),
    "kitchen": Room(20, 0.45, 60, 4),
    "bathroom": Room(40, 0.8, 85, 2.5),
    "hallway": Room(30, 0.7, 55, 5),
    "stairwell": Room(45, 1.6, 65, 6),
    "garage": Room(35, 1.0, 50, 7),
    "basement": Room(35, 0.9, 35, 8),
    "large hall": Room(45, 2.0, 55, 22),
    "church": Room(45, 3.8, 45, 35),
    "cave": Room(50, 2.8, 40, 20),
    "tunnel": Room(50, 2.2, 60, 12),
}
REAL = "real"
WORDS = ("light", "heavy", "dull", "bright")


def describe(name, words=(), numbers=None):
    """A Room from the name of one, plain words that change it, and exact numbers, which win."""
    if name == REAL:
        return RealRoom(tuple(words), tuple((numbers or {}).items()))
    return _changed(ROOMS[name], words, numbers)


def _changed(room, words, numbers):
    if "dull" in words:
        room = room.changed(brightness=10, decay=room.decay * 0.8)
    if "bright" in words:
        room = room.changed(brightness=90)
    if "light" in words:
        room = room.changed(amount=room.amount * 0.5)
    if "heavy" in words:
        room = room.changed(amount=room.amount * 2, decay=room.decay * 1.3)
    return room.changed(**(numbers or {}))
