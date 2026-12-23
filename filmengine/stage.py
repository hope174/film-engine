"""The stage: where everything in a film is, so the script doesn't have to say it on every line.

A World holds places (rooms), each with named spots and doors, the characters standing in
them, emitters (things that keep making a sound) and the listener. Script cues change it as
the film goes along. Afterwards it can say, for any stretch of time, at what angle and
distance a source is heard and whether a closed door is in the way.

Positions are flat coordinates: x to the right, y straight ahead, in the same units as the
script word "distance" (1 is about as far as someone you are talking to). Standing at the
middle of a place, a spot is heard at exactly the angle and distance it was given.

A place with walls or objects in it is "built": people walk around the furniture and go through
doorways, sounds from other rooms come through the doors, and whatever stands in the way dulls them.
A place without any is just points. shapes.py has the geometry.
"""

import difflib
import heapq
import math
from dataclasses import dataclass, field, replace

import numpy as np

from . import acoustics, reverb, shapes
from .errors import FilmError
from .people import Company, StageError

RATE = 100             # positions are worked out this many times a second
STEPS_PER_UNIT = 3.7   # footsteps in a walk of distance 1
STEP_PACE = 0.55       # seconds between footsteps
CUT_SECONDS = 1.0      # one place fades into the next over this long, ending at the cut
DOOR_SECONDS = 0.25
CLOSE_LISTENER = 0.8   # when the listener is right with someone, nothing is nearer than this
ROOM_LISTENER = 0.7    # the same, when the listener stands in the middle of the room
THROUGH_DOOR = 0.8     # seconds to get from the middle of a room to its door, when going along with someone
BESIDE = 0.5           # walking to a person stops this far from them
TURN_SECONDS = 0.5      # turning your head
POSE_SECONDS = 0.6      # sitting down or standing up
RESERVED = {"music", "ambience", "background", "all"}


@dataclass
class Place:
    name: str
    origin: tuple = (0.0, 0.0)
    group: int = 0          # places in different groups can't hear each other
    floor: str | None = None
    spots: dict = field(default_factory=dict)   # lower case name -> (x, y) from the origin
    heights: dict = field(default_factory=dict)   # spots that are above or below, in degrees
    high: dict = field(default_factory=dict)      # how far spots are from the floor
    walls: tuple | None = None                    # (left, right, back, front) from the origin
    things: dict = field(default_factory=dict)    # lower case name -> shapes.Thing, placed from the origin
    reverbs: list = field(default_factory=list)   # [(time, reverb.Room or None)], how the place answers sounds
    areas: dict = field(default_factory=dict)     # lower case name -> (shapes.Thing, floor), such as a rug


@dataclass
class Door:
    name: str
    place: str              # the place it was defined in
    to: str
    offset: tuple           # from the origin of its place
    opens: str | None
    closes: str | None
    options: object
    changes: list           # [(time, is open)]
    width: float = 0.4


@dataclass
class Emitter:
    name: str
    sound: str
    place: str | None       # None is everywhere, such as a hum through the whole house
    target: str | None      # what it is at; None fills its whole place
    options: object
    always: bool = False


@dataclass
class Source:
    """Where a sound comes from: a fixed point in a place, or a character who may move."""
    character: str | None = None
    position: tuple | None = None
    place: str | None = None
    up: float | None = None     # degrees above the listener
    high: float | None = None   # how far it is from the floor; None is level with the listener


@dataclass
class Walked:
    """What a move cue did, for laying out the footsteps."""
    character: str
    steps: int
    pace: float
    sound: str | None
    target: str
    floors: list | None = None      # the footsteps of each step, when the floor changes on the way
    others: list = field(default_factory=list)   # people walking along with them: [(character, delay, their own steps or None)]


def polar(angle, distance):
    a = math.radians(angle)
    return distance * math.sin(a), distance * math.cos(a)


def _ease(values, changes, length):
    """Turn sudden jumps into slides that finish exactly at the change."""
    values = values.astype(float)
    last = 0
    for i in sorted(set(changes)):
        if 0 < i < len(values):
            start = max(last, i - length)
            if i > start:
                values[start:i] = np.linspace(values[start], values[i], i - start, endpoint=False)
        last = max(last, i)
    return values


def _turn_shortest(values, changes, length, before=False):
    """Like _ease, for angles in degrees: go the short way round. It turns after each change, or before it."""
    out = np.unwrap(values.astype(float), period=360)
    for i in sorted(set(changes)):
        if 0 < i < len(out):
            jump = (out[i] - out[i - 1] + 180) % 360 - 180
            out[i:] += out[i - 1] + jump - out[i]
            if before:
                start = max(0, i - length)
                out[start:i] += jump * np.linspace(0, 1, i - start, endpoint=False)
            else:
                end = min(len(out), i + length)
                out[i:end] -= jump * np.linspace(1, 0, end - i, endpoint=False)
    return out


def _steps_at(changes, grid, first):
    """The value in force at each time, from [(time, value)]."""
    times = np.array([c[0] for c in changes]) if changes else np.zeros(0)
    index = np.searchsorted(times, grid + 1e-9, side="right") - 1
    values = [c[1] for c in changes]
    return [values[i] if i >= 0 else first for i in index]


class World(Company):
    _source = Source

    def __init__(self):
        super().__init__()
        self.places = {}
        self.doors = {}
        self.emitters = {}
        self.feet = {}
        self.tracks = {}        # character -> [(time, x, y)]
        self.whereabouts = {}   # character -> [(time, place)]
        self.names = {}         # lower case name -> as written, for messages
        self.listening = []     # [(time, "fixed", "with" or "follow", (x, y) or character, floor, place)]
        self.here = None        # the place the listener is in
        self.defining = None    # the place that spots and doors are being added to
        self.poses = {}         # character -> [(time, "standing", "sitting" or "lying")]
        self.facing = {}        # character -> [(time, how, value)], see face()
        self.walks = []         # (character, when it starts, when it ends, where to), within one place
        self.notes = []         # [(time, words)], things worth telling the writer
        self.silenced = set()   # emitters the script has stopped by name
        self.company = {}       # character -> [(from, until, leader, angle, distance)], walking along with someone
        self._groups = 0
        self._grid = None

    # ---------- looking things up

    def _named(self, name, what):
        key = " ".join(name.lower().split())
        if not key:
            raise StageError(f"Give the {what} a name.")
        if key in RESERVED:
            raise StageError(f'"{name}" already means something else. Pick another name for the {what}.')
        self.names.setdefault(key, " ".join(name.split()))
        return key

    def spoken(self, key):
        return self.names.get(key, key)

    def _unknown(self, name, known, what):
        close = difflib.get_close_matches(name.lower(), list(known), n=1, cutoff=0.55)
        message = f'I don\'t know {what} called "{name}".'
        if close:
            return StageError(message + f" Did you mean {self.spoken(close[0])}?")
        if known:
            return StageError(message + " I know: " + ", ".join(sorted(self.spoken(k) for k in known)) + ".")
        return StageError(message)

    def _point(self, place, offset):
        ox, oy = self.places[place].origin
        return ox + offset[0], oy + offset[1]

    def door_point(self, key):
        door = self.doors[key]
        return self._point(door.place, door.offset)

    def is_placed(self, character):
        return character in self.tracks

    def position_of(self, character, t):
        keys = self.tracks[character]
        times = [k[0] for k in keys]
        return (float(np.interp(t, times, [k[1] for k in keys])), float(np.interp(t, times, [k[2] for k in keys])))

    def place_of(self, character, t=None):
        changes = self.whereabouts[character]
        if t is None:
            return changes[-1][1]
        return _steps_at(changes, np.array([t]), changes[0][1])[0]

    def find(self, name):
        """What a name means: returns a Source. Looks here first, then in other places."""
        key = " ".join(name.lower().split())
        if key in self.tracks:
            return Source(character=key)
        if key in self.items:
            return self.item_source(self.items[key])
        here = [self.here] if self.here else []
        for place in here + [p for p in self.places if p != self.here]:
            if key in self.places[place].spots:
                spot = self.places[place].spots[key]
                return Source(position=self._point(place, spot), place=place, up=self.places[place].heights.get(key),
                              high=self._height_of(place, key, spot))
        if key in self.doors:
            door = self.doors[key]
            side = door.to if self.here == door.to else door.place
            return Source(position=self.door_point(key), place=side, high=1.1 if self.built(side) else None)
        if key in self.emitters and self.emitters[key].target:
            return self.find(self.emitters[key].target)
        if key in self.places:
            return Source(position=self.places[key].origin, place=key)
        known = set(self.tracks) | set(self.doors) | set(self.places) | set(self.items)
        for place in self.places.values():
            known |= set(place.spots)
        raise self._unknown(name, known, "a spot, door, place, item or placed character")

    def built(self, place):
        """True if a place has walls or objects, so its shapes count."""
        return self.places[place].walls is not None or bool(self.places[place].things)

    def _height_of(self, place, key, spot):
        """How far a spot is from the floor: as it was given, or the top of whatever it is on."""
        place = self.places[place]
        if key in place.high:
            return place.high[key]
        return max((t.height for t in place.things.values() if t.holds(spot)), default=None)

    def set_reverb(self, room, t):
        place = self.places[self._need_place("reverb")]
        if isinstance(room, reverb.RealRoom) and place.walls is None:
            raise StageError(f"A real reverb is worked out from the walls, and {place.name} has none. Put a line such as  "
                             "[walls: left 1.5, right 1.5, ahead 1.2, back 1.5]  before it, or name a kind of room, such as  [reverb: kitchen]")
        if isinstance(room, reverb.RealRoom):
            try:
                acoustics.library()
            except FilmError as e:
                raise StageError(str(e))
        place.reverbs = [r for r in place.reverbs if r[0] < t] + [(t, room)]

    def reverb_of(self, place, t):
        """The reverb.Room of a place at a time, or None if it has no reverb."""
        room = _steps_at(self.places[place].reverbs, np.array([t]), None)[0]
        if isinstance(room, reverb.RealRoom):
            p = self.places[place]
            room = room.measured(p.walls, p.floor, p.things.values(), p.areas.values())
        return room

    def reflections(self, place, shape, source, start, seconds):
        """The first reflections of a source in a real room, as acoustics.Reflections with a value every 10 ms, or one value
        when nothing moves. None if the source and the listener are never in the place together."""
        times, index = self._stretch(start, seconds)
        if source.character:
            (x, y), theirs = self._track(source.character, times), self._place_ids(source.character, times)
            high = self._pose_heights(source.character, times, shapes.EARS)
        else:
            (x, y), theirs = source.position, np.full(len(times), self._ids[source.place])
            high = self._ears[index] if source.high is None else source.high
        if not ((theirs == self._ids[place]) & (self._place[index] == self._ids[place])).any():
            return None
        left, _, back, _ = self._walls(place)

        def metres(x, y, high):
            return np.stack([np.broadcast_to(v, len(times)) for v in
                             ((x - left) * acoustics.METRES, (y - back) * acoustics.METRES, high)], axis=1)
        there, here = metres(x, y, high), metres(self._x[index], self._y[index], self._ears[index])
        turned = self._turned[index]
        if max(np.ptp(there, axis=0).max(), np.ptp(here, axis=0).max(), np.ptp(turned) / 100) < 1e-3:
            found = acoustics.reflections(shape, there[:1], here[:1])
            found.angle = found.angle - turned[:1]
            return found
        # Ten times a second is enough to follow someone walking. In between, it glides.
        some = np.unique(np.append(np.arange(0, len(times), 10), len(times) - 1))
        found = acoustics.reflections(shape, there[some], here[some])
        for name in ("delay", "gain", "high", "angle", "up"):
            setattr(found, name, np.array([np.interp(np.arange(len(times)), some, row) for row in getattr(found, name)]))
        found.angle = found.angle - turned
        return found

    def _walls(self, place):
        """The walls of a place as (left, right, back, front) on the whole stage, or None."""
        p = self.places[place]
        if p.walls is None:
            return None
        (x, y), (left, right, back, front) = p.origin, p.walls
        return x + left, x + right, y + back, y + front

    def _things(self, place):
        p = self.places[place]
        return [replace(t, x=t.x + p.origin[0], y=t.y + p.origin[1]) for t in p.things.values()]

    def _people(self, place, t, but=()):
        """Where everyone else in a place is."""
        return [self.position_of(k, t) for k in self.tracks if k not in but and self.place_of(k, t) == place]

    # ---------- describing the set

    def add_place(self, name, angle=None, distance=None, near=None, floor=None):
        key = self._named(name, "place")
        moved = angle is not None or distance is not None
        if near is not None and near.lower() not in self.places:
            raise self._unknown(near, self.places, "a place")
        if moved and near is None:
            raise StageError(f"Say which place {name} is measured from, such as  "
                             f"[place: {name}, from kitchen, angle 60, distance 2.5]")
        if key not in self.places:
            self._groups += 1
            self.places[key] = Place(self.spoken(key), group=self._groups)
        place = self.places[key]
        if near is not None:
            base = self.places[near.lower()]
            dx, dy = polar(angle or 0.0, distance if distance is not None else 2.0)
            self._join(key, (base.origin[0] + dx, base.origin[1] + dy), base.group)
        if floor:
            place.floor = floor
        self.defining = key
        return key

    def _join(self, key, origin, group):
        """Put a place, and everything connected to it, at a position in another group."""
        place = self.places[key]
        dx, dy = origin[0] - place.origin[0], origin[1] - place.origin[1]
        if place.group == group and abs(dx) + abs(dy) < 1e-6:
            return
        moving = [k for k, p in self.places.items() if p.group == place.group] if place.group != group else [key]
        if any(spot[1] in moving for c in self.whereabouts.values() for spot in c):
            raise StageError(f"Someone is already in {place.name}. Say where it is before anyone goes there.")
        for k in moving:
            p = self.places[k]
            p.origin = (p.origin[0] + dx, p.origin[1] + dy)
            p.group = group

    def _need_place(self, what):
        if self.defining is None:
            raise StageError(f"Start with a place, such as  [place: Kitchen]  and then add the {what}.")
        return self.defining

    def add_walls(self, left, right, front, back):
        place = self._need_place("walls")
        if min(left, right, front, back) <= 0:
            raise StageError("Give each wall how far it is from the middle of the place, such as  "
                             "[walls: left 1.5, right 1.5, ahead 1.2, back 1.5]")
        self.places[place].walls = (-left, right, -back, front)
        for thing in self.places[place].things.values():
            self._check_fits(place, thing.name, (thing.x, thing.y))

    def _check_fits(self, place, name, offset):
        if not shapes.inside_walls(offset, self.places[place].walls, -0.01):
            raise StageError(f"{name} would be outside the walls of {self.places[place].name}. "
                             "Move it nearer, or move the walls out.")

    def add_thing(self, name, angle, distance, kind, width=None, depth=None, height=None, turned=None):
        place = self._need_place("object")
        key = self._named(name, "object")
        size = [given if given is not None else usual for given, usual in zip((width, depth, height), shapes.USUAL[kind])]
        if min(size) <= 0:
            raise StageError("An object needs a width, depth and height above zero.")
        # With nothing said about where it is, it stands in the middle.
        x, y = (0.0, 0.0) if angle is None and distance is None else polar(angle or 0.0, 1.0 if distance is None else distance)
        self._check_fits(place, name, (x, y))
        p = self.places[place]
        p.things[key] = shapes.Thing(self.spoken(key), x, y, *size, turned or 0.0, kind)
        p.spots[key] = (x, y)
        p.heights.pop(key, None)
        p.high.pop(key, None)

    def add_area(self, name, angle, distance, floor, width=None, depth=None, turned=None):
        """Part of a floor that sounds different to walk on, such as a rug."""
        place = self._need_place("area")
        key = self._named(name, "area")
        if not floor:
            raise StageError(f"Say what footsteps sound like there, such as  [area: {name}, width 1, depth 0.6, floor Foot_Carpet_ShoesWalk]")
        if (width or 1) <= 0 or (depth or 1) <= 0:
            raise StageError("An area needs a width and depth above zero.")
        x, y = (0.0, 0.0) if angle is None and distance is None else polar(angle or 0.0, 1.0 if distance is None else distance)
        self._check_fits(place, name, (x, y))
        rug = shapes.Thing(self.spoken(key), x, y, width or 1.2, depth or 0.8, 0.0, turned or 0.0, "area")
        self.places[place].areas[key] = (rug, floor)
        self.places[place].spots.setdefault(key, (x, y))

    def floor_at(self, place, point):
        """What footsteps sound like at a point on the stage."""
        p = self.places[place]
        inside = point[0] - p.origin[0], point[1] - p.origin[1]
        return next((floor for rug, floor in reversed(list(p.areas.values())) if rug.holds(inside)), p.floor)

    def add_spot(self, name, angle, distance, up=None, high=None):
        place = self._need_place("spot")
        key = self._named(name, "spot")
        self.places[place].spots[key] = polar(angle or 0.0, distance if distance is not None else 1.0)
        self._check_fits(place, name, self.places[place].spots[key])
        for given, where in ((up, self.places[place].heights), (high, self.places[place].high)):
            where.pop(key, None)
            if given is not None:
                where[key] = given

    def add_door(self, name, to, opens, closes, options, is_open, width=None):
        place = self._need_place("door")
        key = self._named(name, "door")
        if key in self.doors:
            raise StageError(f"There is already a door called {name}.")
        if not to:
            raise StageError(f"Say where the door leads, such as  [door: {name}, to porch, angle 35, distance 3]")
        offset = polar(options.angle or 0.0, options.distance if options.distance is not None else 2.0)
        walls = self.places[place].walls
        if walls:
            gap = min(abs(offset[0] - walls[0]), abs(offset[0] - walls[1]), abs(offset[1] - walls[2]),
                      abs(offset[1] - walls[3]))
            if gap > 0.15 or not shapes.inside_walls(offset, walls, -0.15):
                raise StageError(f"The door {name} isn't in one of the walls of {self.places[place].name}. "
                                 "Put it exactly as far away as the wall is.")
        there = self._named(to, "place")
        if there == place:
            raise StageError(f"The door {name} leads back to the same place.")
        x, y = self._point(place, offset)
        length = math.hypot(*offset) or 1.0
        beyond = (x + 0.3 * offset[0] / length, y + 0.3 * offset[1] / length)
        if there not in self.places:
            self.places[there] = Place(self.spoken(there), beyond, self.places[place].group)
        elif self.places[there].group != self.places[place].group:
            self._join(there, beyond, self.places[place].group)
        self.doors[key] = Door(self.spoken(key), place, there, offset, opens, closes, options,
                               [(-1.0, is_open)], width or 0.4)

    def add_emitter(self, name, sound, at, options, always):
        key = self._named(name, "emitter")
        if not sound:
            raise StageError(f"Say which sound it makes, such as  [emitter: {name}, sound rain, at window]")
        target = at
        if options.angle is not None or options.distance is not None:
            if at:
                raise StageError(f"Give {name} either a spot or an angle and distance, not both.")
            self.add_spot(name, options.angle, options.distance, options.up)
            target = name
        elif at:
            self.find(at)
        self.emitters[key] = Emitter(self.spoken(key), sound, self.defining, target, options, always)
        return key

    def emitter(self, name):
        key = " ".join(name.lower().split())
        if key not in self.emitters:
            raise self._unknown(name, self.emitters, "an emitter")
        return key

    def starting_here(self):
        """Emitters that should be heard from now on, because their place has been reached."""
        return [k for k, e in self.emitters.items()
                if e.always and k not in self.silenced and (e.place is None or e.place == self.here)]

    # ---------- the film going along

    def enter(self, place, t):
        self.here = self.defining = place
        self._listen(t, "fixed", self.places[place].origin, 0.0, place)

    def _listen(self, t, mode, value, floor, place):
        self.listening = [x for x in self.listening if x[0] < t] + [(t, mode, value, floor, place)]

    def follow(self, character, t, closely=False):
        """Go wherever someone goes. Usually the listener stands in the middle of the room they are in, so
        their voice and everyone else's move as they walk about. closely is hearing through their
        own ears: they stay in the middle, and the whole room moves around them instead."""
        key = character.lower()
        if key not in self.tracks:
            raise StageError(f"{character} isn't anywhere yet. Put them somewhere first, such as  "
                             f"[put: {character} at door]")
        self._listen(t, "follow" if closely else "with", key, CLOSE_LISTENER if closely else ROOM_LISTENER, None)
        self.here = self.defining = self.place_of(key)

    def listen_from(self, name, t):
        if name.lower() in ("middle", "center", "centre"):
            if not self.here:
                raise StageError("Start with a place, such as  [place: Kitchen]")
            return self.enter(self.here, t)
        source = self.find(name)
        if source.character:
            return self.follow(source.character, t, closely=True)
        self._listen(t, "fixed", source.position, CLOSE_LISTENER, source.place)
        self.here = self.defining = source.place

    def _goal(self, character, to, angle, distance, t):
        """(x, y), place, a name for where someone is going, and how they will be there (their pose)."""
        position, place, name = self._target(character, to, angle, distance)
        if not self.built(place):
            return position, place, name, "standing"
        walls, things = self._walls(place), self._things(place)
        if " ".join(name.lower().split()) in self.doors:
            return position, place, name, "standing"
        if not shapes.inside_walls(position, walls, -0.01):
            raise StageError(f"That is outside the walls of {self.places[place].name}.")
        # A chair pushed under a table: the thing to sit or lie on comes first.
        under = sorted((thing for thing in things if thing.holds(position)), key=lambda thing: thing.kind == "solid")
        if under and under[0].kind != "solid":
            return position, place, name, "lying" if under[0].kind == "bed" else "sitting"
        start = self.position_of(character, t) if character in self.tracks else self.places[place].origin
        people = self._people(place, t, but=(character,))
        person = self.find(to).character if to and not name.startswith("beside ") else None
        if person and any(thing.holds(position, 0.1) for thing in things):
            position = shapes.beside(self.tracks[person][-1][1:], start, BESIDE, things, people, walls)
        elif under:
            position = shapes.standing_place(under[0], position, start, things, people, walls)
        if position is None:
            raise StageError(f"There is no room for {self.spoken(character)} to stand at {name}. Something is in the way.")
        return position, place, name, "standing"

    def _target(self, character, to, angle, distance):
        if to and (angle is not None or distance is not None):
            # Beside someone or something: the angle is measured from the way that person faces.
            source = self.find(to)
            if source.character == character:
                raise StageError(f"{self.spoken(character)} can't be put beside themselves.")
            if source.character:
                x, y = self.tracks[source.character][-1][1:]
                changes = self.facing.get(source.character)
                turned = changes[-1][2] if changes and changes[-1][1] == "angle" else 0.0
                place = self.place_of(source.character)
            else:
                (x, y), turned, place = source.position, 0.0, source.place
            dx, dy = polar((angle or 0.0) + turned, distance if distance is not None else BESIDE)
            return (x + dx, y + dy), place, f"beside {to}"
        if to:
            source = self.find(to)
            if source.character is None:
                return source.position, source.place, to
            if source.character == character:
                raise StageError(f"{self.spoken(character)} can't walk to themselves.")
            x, y = self.tracks[source.character][-1][1:]
            place = self.place_of(source.character)
            if character in self.tracks:
                fx, fy = self.tracks[character][-1][1:]
                far = math.hypot(x - fx, y - fy)
                if far <= BESIDE:
                    return (fx, fy), place, to
                return (x + (fx - x) * BESIDE / far, y + (fy - y) * BESIDE / far), place, to
            return (x + BESIDE, y), place, to
        if angle is None and distance is None:
            raise StageError(f"Say where {self.spoken(character)} goes, such as  [move: {self.spoken(character)} to sink]")
        if not self.here:
            raise StageError("Start with a place, such as  [place: Kitchen]")
        return self._point(self.here, polar(angle or 0.0, distance if distance is not None else 1.0)), self.here, \
            self.places[self.here].name

    def put(self, character, to, angle, distance, t):
        key = " ".join(character.lower().split())
        position, place, _, pose = self._goal(key, to, angle, distance, t)
        self.names.setdefault(key, character)
        track = [k for k in self.tracks.get(key, []) if k[0] < t]
        if track:
            track.append((t - 1e-3,) + self.position_of(key, t))
        self.tracks[key] = track + [(t, *position)]
        self._at_place(key, place, t)
        self._set_pose(key, pose, t)
        if key in self.facing:
            self._set_facing(key, "front", None, t)
        return key

    def _someone(self, character):
        key = " ".join(character.lower().split())
        if key not in self.tracks:
            raise StageError(f"{character} isn't anywhere yet. Put them somewhere first, such as  "
                             f"[put: {character} at door]")
        return key

    def pose(self, character, pose, t):
        key = self._someone(character)
        if pose == "standing":
            self._awake(key)
        self._set_pose(key, pose, t)

    def _set_pose(self, key, pose, t):
        self.poses[key] = [p for p in self.poses.get(key, []) if p[0] < t] + [(t, pose)]

    def face(self, character, to, angle, t):
        """Turn someone. It is remembered as "angle", with degrees, or "at", with a Source they keep
        looking at. Walking off, or being put somewhere, makes it "front" again, as at the start: they
        hear the room the usual way round, and their voice is never turned away."""
        key = self._someone(character)
        if not to:
            return self._set_facing(key, "angle", angle or 0.0, t)
        source = self.find(to)
        if source.character == key:
            raise StageError(f"{self.spoken(key)} can't face themselves.")
        door = self.doors.get(" ".join(to.lower().split()))
        if door and source.character is None and source.position == self.door_point(door.name.lower()):
            source = replace(source, position=self._beyond(door, self.place_of(key, t)))
        self._set_facing(key, "at", source, t)

    def _beyond(self, door, inside):
        """A point just outside a door, so that someone standing in the doorway looks out through it."""
        (dx, dy), walls = door.offset, self.places[door.place].walls
        if walls:
            gaps = {(-1, 0): abs(dx - walls[0]), (1, 0): abs(dx - walls[1]), (0, -1): abs(dy - walls[2]), (0, 1): abs(dy - walls[3])}
            out = min(gaps, key=gaps.get)
        else:
            far = math.hypot(dx, dy) or 1.0
            out = dx / far, dy / far
        way = -0.5 if inside == door.to else 0.5
        x, y = self._point(door.place, door.offset)
        return x + way * out[0], y + way * out[1]

    def _set_facing(self, key, how, value, t):
        self.facing[key] = [f for f in self.facing.get(key, []) if f[0] < t] + [(t, how, value)]

    def _at_place(self, key, place, t):
        self.whereabouts[key] = [c for c in self.whereabouts.get(key, []) if c[0] < t] + [(t, place)]
        if self.listening and self.listening[-1][1] != "fixed" and self.listening[-1][2] == key:
            self.here = self.defining = place

    def move(self, character, to, options, sound, t, company=None):
        """Walk someone somewhere. Returns a Walked; the time it takes is (steps - 1) * pace. company is
        [(name, angle, distance)], people who walk along with them, keeping that place beside them."""
        key = " ".join(character.lower().split())
        if key not in self.tracks:
            raise StageError(f"{character} isn't anywhere yet. Put them somewhere first, such as  "
                             f"[put: {character} at door]")
        self._awake(key)
        start_place = self.place_of(key, t)
        position, place, name, pose = self._goal(key, to, options.angle, options.distance, t)
        if self.places[start_place].group != self.places[place].group:
            raise StageError(f"{self.places[place].name} isn't connected to {self.places[start_place].name}, so "
                             f"{self.spoken(key)} can't walk there. Use put instead of move.")
        start = self.position_of(key, t)
        points, places = [start], {}     # places: which point leads into which place
        route = self._route(start_place, place, start, position)
        inside = start_place
        for door_key, next_place in route:
            if not self.doors[door_key].changes[-1][1] and (self.built(inside) or self.built(next_place)):
                self.notes.append((t, f"{self.spoken(key)} walks through {self.doors[door_key].name} while it is closed."))
            points += self._walk_to(key, inside, points[-1], self.door_point(door_key), t)
            places[len(points) - 1] = inside = next_place
        points += self._walk_to(key, inside, points[-1], position, t)
        lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
        total = sum(lengths)
        steps = options.steps or max(2, min(40, round(total * STEPS_PER_UNIT)))
        pace = options.pace or STEP_PACE
        seconds = max((steps - 1) * pace, 0.1)

        track = [k for k in self.tracks[key] if k[0] < t] + [(t, *start)]
        walked = 0.0
        self.whereabouts[key] = [c for c in self.whereabouts[key] if c[0] <= t]
        for i, length in enumerate(lengths):
            walked += length
            when = t + seconds * (walked / total if total else 1.0)
            track.append((when, *points[i + 1]))
            if i + 1 in places:
                self._at_place(key, places[i + 1], when)
        if place == start_place and total > 0.5:
            self.walks.append((key, t, t + seconds, name))
        if not route and place != start_place:
            self._at_place(key, place, t + seconds / 2)
        self.tracks[key] = track
        self._set_pose(key, "standing", t)
        if pose != "standing":
            self._set_pose(key, pose, t + seconds)
        # They face the way they walk, so whoever hears through their ears turns with them at every corner.
        self._set_facing(key, "path", t, t)
        floor = self.places[start_place].floor or self.places[place].floor
        floors = None
        if not sound and key not in self.feet:
            when = [t + i * pace for i in range(steps)]
            floors = [self.floor_at(self.place_of(key, w), self.position_of(key, w)) or floor for w in when]
            if len(set(floors)) == 1:
                floor, floors = floors[0], None
        others = self._companions(key, company, t, t + seconds) if company else []
        return Walked(key, steps, pace, sound or self.feet.get(key) or floor, name, floors, others)

    def _companions(self, leader, company, start, end):
        """Everyone walking along with leader keeps their own place beside them, from start to end."""
        others = []
        for i, (name, angle, distance) in enumerate(company):
            key = self._someone(name)
            if key == leader:
                raise StageError(f"{self.spoken(key)} can't walk beside themselves.")
            if key in [o[0] for o in others]:
                raise StageError(f"{self.spoken(key)} is named twice in this walk.")
            self._awake(key)
            self.company[key] = [c for c in self.company.get(key, []) if c[1] < start] + [(start, end, leader, angle, distance)]
            was = self.position_of(key, start)
            fx, fy = self._formation(leader, np.array([end]), angle, distance)
            self.tracks[key] = [k for k in self.tracks[key] if k[0] < start] + [(start, *was), (end, float(fx[0]), float(fy[0]))]
            self.whereabouts[key] = [c for c in self.whereabouts[key] if c[0] <= start]
            for when, place in [c for c in self.whereabouts[leader] if start < c[0] <= end]:
                self._at_place(key, place, when)
            if self.place_of(key, start) != self.place_of(leader, start) and not any(start < c[0] <= end for c in self.whereabouts[leader]):
                self._at_place(key, self.place_of(leader, start), start)
            self._set_pose(key, "standing", start)
            self._set_facing(key, "with", leader, start)
            others.append((key, 0.25 + 0.1 * i, self.feet.get(key)))
        return others

    def _formation(self, leader, times, angle, distance):
        """Where someone walking beside leader is: at angle and distance from the way leader faces. Walls don't push
        them out of their place, so they are heard on the same side the whole way, even in a narrow hallway."""
        lx, ly = self._track(leader, times)
        turned = np.radians(self._heading(leader, times) + angle)
        return lx + distance * np.sin(turned), ly + distance * np.cos(turned)

    def _walk_to(self, key, place, start, goal, t):
        """The points to walk through inside one place, without the first."""
        if not self.built(place):
            return [goal]
        people = [shapes.person(*p) for p in self._people(place, t, but=(key,)) if math.dist(p, goal) > shapes.BODY * 2]
        things, walls = self._things(place), self._walls(place)
        path = shapes.way_around(start, goal, things + people, walls) or shapes.way_around(start, goal, things, walls)
        if path is None:
            self.notes.append((t, f"{self.spoken(key)} has no clear way through {self.places[place].name}, so they "
                               "walk straight through the furniture."))
            return [goal]
        return path[1:]

    def _route(self, start, end, leaving=None, going=None, usable=None):
        """The doors to go through, as [(door, place beyond)], or [] if there are none. It is the
        shortest way between two points, if they are given. usable limits it to some doors."""
        turn, queue = 0, [(0.0, 0, start, leaving, [])]
        while queue:
            far, _, at, point, path = heapq.heappop(queue)
            if at is None or (at == end and (going is None or point is None)):
                return path
            if at == end:
                turn += 1
                heapq.heappush(queue, (far + math.dist(point, going), turn, None, None, path))
                continue
            for key, door in self.doors.items():
                if at not in (door.place, door.to) or (usable is not None and key not in usable):
                    continue
                other = door.to if at == door.place else door.place
                if other == start or any(other == place for _, place in path):
                    continue
                through = self.door_point(key)
                turn += 1
                heapq.heappush(queue, (far + (math.dist(point, through) if point else 1.0), turn, other, through,
                                       path + [(key, other)]))
        return []

    def set_door(self, name, is_open, t):
        key = " ".join(name.lower().split())
        if key not in self.doors:
            raise self._unknown(name, self.doors, "a door")
        door = self.doors[key]
        was = door.changes[-1][1]
        if was == is_open:
            raise StageError(f"{door.name} is already {'open' if is_open else 'closed'}.")
        door.changes = [c for c in door.changes if c[0] < t] + [(t, is_open)]
        return door

    def check_heard(self, character):
        """Someone left behind in an unconnected place can't be heard at all, which is a mistake."""
        if self.here and self.places[self.place_of(character)].group != self.places[self.here].group:
            name = self.spoken(character)
            raise StageError(f"{name} is still in {self.places[self.place_of(character)].name}, which isn't connected to "
                             f"{self.places[self.here].name}. Bring them here first, such as  [put: {name}, distance 0.8]")

    # ---------- what is heard

    def finish(self, seconds):
        """Work out the listener for the whole film. Call it once every cue has been applied."""
        n = int(seconds * RATE) + 2
        grid = np.arange(n) / RATE
        x, y, floor = np.zeros(n), np.zeros(n), np.zeros(n)
        place = np.full(n, -1)
        turned, ears = np.zeros(n), np.full(n, shapes.EARS["standing"])
        self._ids = {name: i for i, name in enumerate(self.places)}
        cuts = []
        for i, (t, mode, value, close, where) in enumerate(self.listening):
            begin = 0 if i == 0 else min(n, int(round(t * RATE)))
            if i:
                cuts.append(begin)
            part = slice(begin, n)
            # Standing in a room we face its front, whoever's ears we heard through before.
            turned[part], ears[part] = 0.0, shapes.EARS["standing"]
            if mode == "fixed":
                x[part], y[part] = value
                place[part] = self._ids[where]
            elif mode == "with":
                x[part], y[part] = self._alongside(value, t, grid[part])
                place[part] = self._place_ids(value, grid[part])
            else:
                px, py = self._track(value, grid[part])
                x[part], y[part] = px, py
                place[part] = self._place_ids(value, grid[part])
                turned[part] = self._heading(value, grid)[part]
                ears[part] = self._pose_heights(value, grid[part], shapes.EARS)
            floor[part] = close
        blend = int(CUT_SECONDS * RATE / 2)
        self._grid = grid
        self._x, self._y = _ease(x, cuts, blend), _ease(y, cuts, blend)
        self._floor, self._place = floor, place
        self._turned = _turn_shortest(turned, cuts, blend, before=True)
        self._ears = _ease(ears, cuts, blend)
        self._hearer = [(t, value if mode == "follow" else None) for t, mode, value, _, _ in self.listening]

    def _alongside(self, character, t, times):
        """Where the listener is while going along with someone: the middle of each room they are in, passing
        through each door together with them."""
        changes = [c for c in self.whereabouts[character] if c[0] > t]
        here = self.places[self.place_of(character, t)].origin
        keys = [(t, here)]
        for when, name in changes:
            there = self.places[name].origin
            before, after = self.position_of(character, when - 0.02), self.position_of(character, when)
            away = CUT_SECONDS / 2 if math.dist(before, after) > 0.3 else THROUGH_DOOR   # put there, or walking
            if len(keys) > 1 and keys[-1][0] > when - away:
                keys.pop()  # only passing through this room, so go straight from door to door
            else:
                keys.append((max(t, when - away), here))
            keys += [(when, there)] if away != THROUGH_DOOR else [(when, after), (when + away, there)]
            here = there
        at = [k[0] for k in keys]
        return tuple(np.interp(times, at, [k[1][axis] for k in keys]) for axis in (0, 1))

    def check_walks(self):
        """Note every walk that can't be heard, because the voice ends up sounding as it did before. Left to
        right is what ears tell best, so ahead on one side and behind on the same side are too alike."""
        for key, begin, end, name in self.walks:
            (a, near, _, was), (b, far, _, now) = (
                [float(v[0]) for v in self.heard(Source(character=key), t, 0.02)] for t in (begin + 0.02, end + 0.1))
            mode = _steps_at([(t, (m, v)) for t, m, v, _, _ in self.listening], np.array([begin]), ("fixed", None))[0]
            if mode == ("follow", key) or not was or not now:
                continue
            if abs(math.sin(math.radians(a)) - math.sin(math.radians(b))) < 0.3 and max(near, far) / min(near, far) < 2:
                side = "in the middle" if abs(math.sin(math.radians(b))) < 0.2 else \
                    "on the left" if math.sin(math.radians(b)) < 0 else "on the right"
                self.notes.append((end, f"{self.spoken(key)} walks to {name}, but is still heard {side}, so it is hard to "
                                   "tell that they moved. " + (
                                       "We hear this through someone who walked too, so try listening from the middle."
                                       if mode[0] == "follow" else "Try moving one of the spots further left or right.")))

    def _pose_heights(self, character, times, heights):
        """How high someone's mouth or the top of their head is, easing as they sit down or get up."""
        at, values = [], []
        for t, pose in self.poses.get(character) or [(0.0, "standing")]:
            if values:
                at.append(t)
                values.append(values[-1])
            at.append(t + (POSE_SECONDS if values else 0))
            values.append(heights[pose])
        return np.interp(times, np.maximum.accumulate(at), values)

    def _heading(self, character, times):
        """Which way someone faces, in degrees from straight ahead."""
        out = np.zeros(len(times))
        changes = self.facing.get(character, [])
        starts = [int(np.searchsorted(times, t - 1e-9)) for t, _, _ in changes] + [len(times)]
        for i, (_, how, value) in enumerate(changes):
            part = slice(starts[i], starts[i + 1])
            if part.start >= part.stop or how == "front":
                continue
            before = out[part.start - 1] if part.start else 0.0
            if how == "angle":
                out[part] = value
            elif how == "path":
                out[part] = self._path_heading(character, times[part], value, before)
            elif how == "with":
                out[part] = self._heading(value, times[part])
            else:
                tx, ty = self._track(value.character, times[part]) if value.character else value.position
                x, y = self._track(character, times[part])
                dx, dy = tx - x, ty - y
                # Right on top of something, there is no telling which way it is, so keep looking the same way.
                good = np.nonzero(np.hypot(dx, dy) >= 0.1)[0]
                last = np.searchsorted(good, np.arange(len(dx)), side="right") - 1
                angles = np.append(np.degrees(np.arctan2(dx, dy))[good], before)
                out[part] = np.where(last >= 0, angles[last], before)
        return _turn_shortest(out, starts[:-1], int(TURN_SECONDS * RATE))

    def _path_heading(self, character, times, since, before):
        """The way someone faces while walking from since: along each stretch of the way, turning at the corners."""
        keys = [k for k in self.tracks[character] if k[0] >= since - 1e-6]
        at, vx, vy = [], [], []
        for (a, x1, y1), (b, x2, y2) in zip(keys, keys[1:]):
            far = math.hypot(x2 - x1, y2 - y1)
            if far < 1e-6 or b <= a:
                continue
            edge = min(0.3, (b - a) / 2)
            for when in (a + edge, b - edge):
                if not at or when > at[-1]:
                    at.append(when)
                    vx.append((x2 - x1) / far)
                    vy.append((y2 - y1) / far)
        if not at:
            return np.full(len(times), before)
        return np.degrees(np.arctan2(np.interp(times, at, vx), np.interp(times, at, vy)))

    def back_turned(self, character, start, seconds):
        """How much someone is speaking away from the listener, from 0 to 1, for a stretch of time.
        It is 0 unless the script has said which way they face."""
        key = character.lower()
        times, index = self._stretch(start, seconds)
        changes = self.facing.get(key)
        if not changes:
            return np.zeros(len(times))
        told = _steps_at([(t, float(how in ("angle", "at"))) for t, how, _ in changes], times, 0.0)
        told = np.array(told)
        x, y = self._track(key, times)
        dx, dy = self._x[index] - x, self._y[index] - y
        away = np.abs((self._heading(key, self._grid)[index] - np.degrees(np.arctan2(dx, dy)) + 180) % 360 - 180)
        return (np.clip((away - 70) / 90, 0, 1) * np.clip(np.hypot(dx, dy) / 0.3, 0, 1)
                * _ease(told, list(np.nonzero(np.diff(told))[0] + 1), int(TURN_SECONDS * RATE)))

    def _stretch(self, start, seconds):
        """(times, their places in the grid) for a stretch of the film."""
        first = max(0, int(start * RATE))
        last = max(first + 2, int(math.ceil((start + seconds) * RATE)) + 1)
        return np.arange(first, last) / RATE, np.minimum(np.arange(first, last), len(self._grid) - 1)

    def _track(self, character, times):
        keys = self.tracks[character]
        at = [k[0] for k in keys]
        x, y = np.interp(times, at, [k[1] for k in keys]), np.interp(times, at, [k[2] for k in keys])
        for start, end, leader, angle, distance in self.company.get(character, ()):
            times = np.asarray(times, dtype=float)
            during = (times >= start) & (times <= end)
            if not during.any():
                continue
            fx, fy = self._formation(leader, times[during], angle, distance)
            joined = np.clip((times[during] - start) / 0.6, 0, 1)   # falling in beside them
            x, y = np.array(x, dtype=float), np.array(y, dtype=float)
            x[during] = x[during] * (1 - joined) + fx * joined
            y[during] = y[during] * (1 - joined) + fy * joined
        return x, y

    def _place_ids(self, character, times):
        changes = self.whereabouts[character]
        return np.array([self._ids[p] for p in _steps_at(changes, times, changes[0][1])], dtype=int)

    def heard(self, source, start, seconds):
        """(angle, distance, wall, level) arrays, RATE a second, for a source over a stretch of time.

        wall is 0 for clear and 1 for through a closed door. level is 0 when the source
        is somewhere that can't be heard at all from where the listener is."""
        times, index = self._stretch(start, seconds)
        if source.character:
            sx, sy = self._track(source.character, times)
            places = self._place_ids(source.character, times)
        else:
            sx, sy = np.full(len(times), source.position[0]), np.full(len(times), source.position[1])
            places = np.full(len(times), self._ids[source.place])
        dx, dy = sx - self._x[index], sy - self._y[index]
        away = np.hypot(dx, dy)
        wall, level = self._barriers(places, self._place[index], times)
        if any(self.built(p) for p in self.places):
            dx, dy, away = self._around_corners((sx, sy), places, index, times, dx, dy, away)
            if (wall < 1).any():
                wall = np.maximum(wall, self._in_the_way(source, (sx, sy), places, index, times))
        # Right at the listener's own position a direction means nothing, so it becomes straight ahead.
        angle = np.degrees(np.unwrap(np.arctan2(dx, dy)))
        if self._turned[index].any():
            angle = angle - self._turned[index]
            angle = angle - 360 * np.round(angle[0] / 360)
        angle = angle * np.clip(away / 0.3, 0, 1)
        distance = np.maximum(away, np.maximum(self._floor[index], 0.1))
        return angle, distance, wall, level

    def height(self, source, start, seconds, on_floor=False):
        """How far up or down a source is heard, in degrees, for a stretch of time. None means level.
        Only places with shapes have heights. on_floor is for footsteps."""
        times, index = self._stretch(start, seconds)
        if source.up is not None:
            return np.full(len(times), float(source.up))
        place = self.place_of(source.character, start) if source.character else source.place
        if place is None or not self.built(place):
            return None
        if source.character:
            x, y = self._track(source.character, times)
            high = shapes.FLOOR if on_floor else self._pose_heights(source.character, times, shapes.EARS)
        elif source.high is None:
            return None
        else:
            (x, y), high = source.position, source.high
        away = np.maximum(np.hypot(x - self._x[index], y - self._y[index]), np.maximum(self._floor[index], 0.4))
        return np.degrees(np.arctan2(high - self._ears[index], away))

    def width_heard(self, name, start):
        """How many degrees across an object sounds from where the listener is, or None for a small one."""
        source = self.find(name)
        key = " ".join(name.lower().split())
        if source.character or key not in self.places[source.place].things:
            return None
        thing = self.places[source.place].things[key]
        away = float(self.heard(source, start, 0.02)[1][0])
        size = 2 * math.degrees(math.atan2(max(thing.width, thing.depth) / 2, away))
        return min(size, 60.0) if size >= 15 else None

    def _around_corners(self, at, places, index, times, dx, dy, away):
        """Between rooms with walls, sound comes by way of the doors."""
        dx, dy, away = dx.copy(), dy.copy(), away.copy()
        names = list(self.places)
        ours_x, ours_y = self._x[index], self._y[index]
        for begin, end, a, b, is_open in self._stretches(places, self._place[index], times):
            if a == b or a < 0 or b < 0 or not (self.built(names[a]) or self.built(names[b])):
                continue
            here, there = (float(ours_x[begin]), float(ours_y[begin])), (float(at[0][begin]), float(at[1][begin]))
            route = self._route(names[b], names[a], here, there, is_open) or self._route(names[b], names[a], here, there)
            if route:
                part = slice(begin, end)
                dx[part], dy[part], away[part] = shapes.through_doors(
                    (ours_x[part], ours_y[part]), (at[0][part], at[1][part]),
                    [self.door_point(k) for k, _ in route], min(self.doors[k].width for k, _ in route))
        return dx, dy, away

    def _stretches(self, theirs, ours, times):
        """(begin, end, their place, our place, the doors that are open) for each stretch with no change."""
        states = [np.array(_steps_at(d.changes, times, d.changes[0][1])) for d in self.doors.values()]
        rows = np.column_stack([theirs, ours] + states).astype(int)
        changes = list(np.nonzero((np.diff(rows, axis=0) != 0).any(axis=1))[0] + 1)
        for begin, end in zip([0] + changes, changes + [len(times)]):
            a, b, *doors = rows[begin]
            yield begin, end, a, b, {key for key, is_open in zip(self.doors, doors) if is_open}

    def _in_the_way(self, source, at, places, index, times):
        """How much furniture and people dull a sound in the same room, from 0 to 1."""
        out = np.zeros(len(times))
        names = list(self.places)
        ours = self._place[index]
        hearer = set(_steps_at(self._hearer, times, None))
        for p in set(places[places == ours].tolist()):
            if p < 0 or not self.built(names[p]):
                continue
            part = (places == p) & (ours == p)
            t, where = times[part], index[part]
            ears = self._ears[where]
            if source.character:
                high = self._pose_heights(source.character, t, shapes.EARS)
            else:
                high = ears if source.high is None else np.full(len(t), float(source.high))
            people = []
            for key in self.tracks:
                here = self._place_ids(key, t) == p
                if key != source.character and key not in hearer and here.any():
                    x, y = self._track(key, t)
                    people.append((np.where(here, x, 1e6), y, self._pose_heights(key, t, shapes.TOPS)))
            out[part] = shapes.shade((at[0][part], at[1][part]), high, (self._x[where], self._y[where]), ears,
                                     self._things(names[p]), people)
        return out

    def inside(self, place, start, seconds):
        """1 while the listener is in a place, 0 while they aren't, easing between the two."""
        _, index = self._stretch(start, seconds)
        values = (self._place[index] == self._ids[place]).astype(float)
        return _ease(values, list(np.nonzero(np.diff(values))[0] + 1), int(CUT_SECONDS * RATE))

    def whose_places(self, source, start, seconds):
        """(place, how much the source is in it, how much the listener is in it) for each place with either of them
        in it. Both are values from 0 to 1, RATE a second. With no source, the sound is wherever the listener is."""
        times, index = self._stretch(start, seconds)
        ours = self._place[index]
        theirs = ours if source is None else self._place_ids(source.character, times) if source.character else \
            np.full(len(times), self._ids[source.place])

        def share(where, i):
            here = (where == i).astype(float)
            return _ease(here, list(np.nonzero(np.diff(here))[0] + 1), int(DOOR_SECONDS * RATE))
        names = list(self.places)
        return [(names[i], share(theirs, i), share(ours, i)) for i in sorted(set(theirs.tolist()) | set(ours.tolist())) if i >= 0]

    def _barriers(self, theirs, ours, times):
        n = len(times)
        wall, level = np.zeros(n), np.ones(n)
        if (theirs == ours).all():
            return wall, level
        changes = []
        names = list(self.places)
        for begin, end, a, b, open_doors in self._stretches(theirs, ours, times):
            if begin:
                changes.append(begin)
            if a == b or a < 0 or b < 0:
                continue
            if self.places[names[a]].group != self.places[names[b]].group:
                level[begin:end] = 0.0
            elif not self._open_way(names[a], names[b], open_doors):
                wall[begin:end] = 1.0
        return (_ease(wall, changes, int(DOOR_SECONDS * RATE)), _ease(level, changes, int(CUT_SECONDS * RATE)))

    def _open_way(self, a, b, open_doors):
        """True if sound gets from a to b without a closed door. With no doors between them at all,
        it does unless one of them has walls."""
        if not self._route(a, b):
            return self.places[a].walls is None and self.places[b].walls is None
        return bool(self._route(a, b, usable=open_doors))

    # ---------- in words

    def describe(self, t, playing=()):
        """Where everything is, in plain sentences, for someone who can't see a map."""
        if not self.here:
            return ["No place has been set yet. Start one with  [place: Kitchen]"]
        self.finish(t + 1)
        out = []
        mode = self.listening[-1]
        if mode[1] == "with":
            out.append(f"The listener is in the middle of {self.places[self.here].name}, and goes to other places with "
                       f"{self.spoken(mode[2])}.")
        elif mode[1] == "follow":
            out.append(f"The listener is following {self.spoken(mode[2])} closely, in {self.places[self.here].name}.")
        else:
            out.append(f"The listener is in {self.places[self.here].name}.")

        def where(source):
            angle, distance, wall, level = (v[0] for v in self.heard(source, t, 0.02))
            if level < 0.5:
                return "too far away to be heard"
            text = f"{in_words(angle, distance)} (angle {angle:.0f}, distance {distance:.1f})"
            return text + (", behind a closed door" if wall > 0.5 else "")

        if self.tracks:
            out.append("")
            for key in self.tracks:
                pose = _steps_at(self.poses.get(key) or [(0.0, "standing")], np.array([t]), "standing")[0]
                how, value = self.facing[key][-1][1:] if key in self.facing else ("front", None)
                looking = f", turned to angle {value:.0f}" if how == "angle" and value else ", facing " + (
                    self.spoken(value.character) if value.character else self._called(value.position)) if how == "at" else ""
                out.append(f"{self.spoken(key)}: {where(Source(character=key))}, in "
                           f"{self.places[self.place_of(key, t)].name}" + ("" if pose == "standing" else f", {pose}")
                           + self.carried(key) + looking + ".")
        else:
            out.append("Nobody has been put anywhere yet.")
        if playing:
            out.append("")
            out.append("Playing now: " + ", ".join(playing) + ".")
        spots = self.places[self.here].spots
        things = self.places[self.here].things
        if things:
            out += ["", f"Objects in {self.places[self.here].name}:"]
            kinds = {"solid": "", "seat": ", to sit on", "bed": ", to lie on"}
            out += [f"{thing.name}: {where(Source(position=self._point(self.here, (thing.x, thing.y)), place=self.here))}, "
                    f"{thing.width:g} wide, {thing.depth:g} deep, {thing.height:g} high{kinds[thing.kind]}."
                    for thing in things.values()]
        items = self.items_in(self.here)
        if items:
            out += ["", f"Items in {self.places[self.here].name}:"] + [f"{name}: {where(source)}." for name, source in items]
        if self.places[self.here].walls:
            left, right, back, front = self.places[self.here].walls
            out += ["", f"Walls of {self.places[self.here].name}, from its middle: {-left:g} to the left, {right:g} to the "
                    f"right, {front:g} ahead, {-back:g} behind."]
        room = self.reverb_of(self.here, t)
        if room:
            out += ["", f"Reverb in {self.places[self.here].name}: {room.in_words()}."]
        spots = {k: v for k, v in spots.items() if k not in things}
        if spots:
            out.append("")
            out.append(f"Spots in {self.places[self.here].name}:")
            out += [f"{self.spoken(k)}: {where(Source(position=self._point(self.here, v), place=self.here))}."
                    for k, v in spots.items()]
        if self.doors:
            out.append("")
            out.append("Doors:")
            for key, door in self.doors.items():
                state = "open" if door.changes[-1][1] else "closed"
                out.append(f"{door.name}, between {self.places[door.place].name} and {self.places[door.to].name}: {state}.")
        return out

    def _called(self, position):
        """The name of the spot or door at a position."""
        for place in self.places:
            for key, spot in self.places[place].spots.items():
                if math.dist(self._point(place, spot), position) < 1e-6:
                    return self.spoken(key)
        return next((d.name for k, d in self.doors.items() if math.dist(self.door_point(k), position) < 0.51), "something")


def in_words(angle, distance):
    angle = (angle + 180) % 360 - 180
    side = "left" if angle < 0 else "right"
    a = abs(angle)
    if a < 8:
        direction = "straight ahead"
    elif a < 25:
        direction = f"slightly {side}"
    elif a < 70:
        direction = f"ahead and to the {side}"
    elif a < 110:
        direction = f"to the {side}"
    elif a < 165:
        direction = f"behind and to the {side}"
    else:
        direction = "behind"
    for limit, words in ((0.5, "very close"), (1.0, "close"), (1.6, "across the room"), (2.7, "a room away")):
        if distance <= limit:
            return f"{direction}, {words}"
    return f"{direction}, far away"
