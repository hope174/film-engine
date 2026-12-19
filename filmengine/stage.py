"""The stage: where everything in a film is, so the script doesn't have to say it on every line.

A World holds places (rooms), each with named spots and doors, the characters standing in
them, emitters (things that keep making a sound) and the listener. Script cues change it as
the film goes along. Afterwards it can say, for any stretch of time, at what angle and
distance a source is heard and whether a closed door is in the way.

Positions are flat coordinates: x to the right, y straight ahead, in the same units as the
script word "distance" (1 is about as far as someone you are talking to). Standing at the
middle of a place, a spot is heard at exactly the angle and distance it was given.
"""

import difflib
import math
from dataclasses import dataclass, field

import numpy as np

from .errors import FilmError

RATE = 100             # positions are worked out this many times a second
STEPS_PER_UNIT = 3.7   # footsteps in a walk of distance 1
STEP_PACE = 0.55       # seconds between footsteps
CUT_SECONDS = 1.0      # one place fades into the next over this long, ending at the cut
DOOR_SECONDS = 0.25
CLOSE_LISTENER = 0.8   # when the listener is right with someone, nothing is nearer than this
BESIDE = 0.5           # walking to a person stops this far from them
RESERVED = {"music", "ambience", "background", "all"}


class StageError(FilmError):
    """A cue that can't be carried out. The message is for the writer of the script."""


@dataclass
class Place:
    name: str
    origin: tuple = (0.0, 0.0)
    group: int = 0          # places in different groups can't hear each other
    floor: str | None = None
    spots: dict = field(default_factory=dict)   # lower case name -> (x, y) from the origin
    heights: dict = field(default_factory=dict)   # spots that are above or below, in degrees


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


@dataclass
class Walked:
    """What a move cue did, for laying out the footsteps."""
    character: str
    steps: int
    pace: float
    sound: str | None
    target: str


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


def _steps_at(changes, grid, first):
    """The value in force at each time, from [(time, value)]."""
    times = np.array([c[0] for c in changes]) if changes else np.zeros(0)
    index = np.searchsorted(times, grid + 1e-9, side="right") - 1
    values = [c[1] for c in changes]
    return [values[i] if i >= 0 else first for i in index]


class World:
    def __init__(self):
        self.places = {}
        self.doors = {}
        self.emitters = {}
        self.feet = {}
        self.tracks = {}        # character -> [(time, x, y)]
        self.whereabouts = {}   # character -> [(time, place)]
        self.names = {}         # lower case name -> as written, for messages
        self.listening = []     # [(time, "fixed" or "follow", (x, y) or character, floor, place)]
        self.here = None        # the place the listener is in
        self.defining = None    # the place that spots and doors are being added to
        self.silenced = set()   # emitters the script has stopped by name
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
        here = [self.here] if self.here else []
        for place in here + [p for p in self.places if p != self.here]:
            if key in self.places[place].spots:
                return Source(position=self._point(place, self.places[place].spots[key]), place=place,
                              up=self.places[place].heights.get(key))
        if key in self.doors:
            door = self.doors[key]
            side = door.to if self.here == door.to else door.place
            return Source(position=self.door_point(key), place=side)
        if key in self.emitters and self.emitters[key].target:
            return self.find(self.emitters[key].target)
        if key in self.places:
            return Source(position=self.places[key].origin, place=key)
        known = set(self.tracks) | set(self.doors) | set(self.places)
        for place in self.places.values():
            known |= set(place.spots)
        raise self._unknown(name, known, "a spot, door, place or placed character")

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

    def add_spot(self, name, angle, distance, up=None):
        place = self._need_place("spot")
        key = self._named(name, "spot")
        self.places[place].spots[key] = polar(angle or 0.0, distance if distance is not None else 1.0)
        if up is not None:
            self.places[place].heights[key] = up

    def add_door(self, name, to, opens, closes, options, is_open):
        place = self._need_place("door")
        key = self._named(name, "door")
        if key in self.doors:
            raise StageError(f"There is already a door called {name}.")
        if not to:
            raise StageError(f"Say where the door leads, such as  [door: {name}, to porch, angle 35, distance 3]")
        offset = polar(options.angle or 0.0, options.distance if options.distance is not None else 2.0)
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
        self.doors[key] = Door(self.spoken(key), place, there, offset, opens, closes, options, [(-1.0, is_open)])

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

    def follow(self, character, t):
        key = character.lower()
        if key not in self.tracks:
            raise StageError(f"{character} isn't anywhere yet. Put them somewhere first, such as  "
                             f"[put: {character} at door]")
        self._listen(t, "follow", key, CLOSE_LISTENER, None)
        self.here = self.defining = self.place_of(key)

    def listen_from(self, name, t):
        if name.lower() in ("middle", "center", "centre"):
            if not self.here:
                raise StageError("Start with a place, such as  [place: Kitchen]")
            return self.enter(self.here, t)
        source = self.find(name)
        if source.character:
            return self.follow(source.character, t)
        self._listen(t, "fixed", source.position, CLOSE_LISTENER, source.place)
        self.here = self.defining = source.place

    def _goal(self, character, to, angle, distance):
        """(x, y), place and a name for where someone is going."""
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
        position, place, _ = self._goal(key, to, angle, distance)
        self.names.setdefault(key, character)
        track = [k for k in self.tracks.get(key, []) if k[0] < t]
        if track:
            track.append((t - 1e-3,) + self.position_of(key, t))
        self.tracks[key] = track + [(t, *position)]
        self._at_place(key, place, t)
        return key

    def _at_place(self, key, place, t):
        self.whereabouts[key] = [c for c in self.whereabouts.get(key, []) if c[0] < t] + [(t, place)]
        if self.listening and self.listening[-1][1:3] == ("follow", key):
            self.here = self.defining = place

    def move(self, character, to, options, sound, t):
        """Walk someone somewhere. Returns a Walked; the time it takes is (steps - 1) * pace."""
        key = " ".join(character.lower().split())
        if key not in self.tracks:
            raise StageError(f"{character} isn't anywhere yet. Put them somewhere first, such as  "
                             f"[put: {character} at door]")
        start_place = self.place_of(key, t)
        position, place, name = self._goal(key, to, options.angle, options.distance)
        if self.places[start_place].group != self.places[place].group:
            raise StageError(f"{self.places[place].name} isn't connected to {self.places[start_place].name}, so "
                             f"{self.spoken(key)} can't walk there. Use put instead of move.")
        start = self.position_of(key, t)
        points, places = [start], []
        route = self._route(start_place, place)
        for door_key, next_place in route:
            points.append(self.door_point(door_key))
            places.append(next_place)
        points.append(position)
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
            if i < len(places):
                self._at_place(key, places[i], when)
        if not route and place != start_place:
            self._at_place(key, place, t + seconds / 2)
        self.tracks[key] = track
        floor = self.places[start_place].floor or self.places[place].floor
        return Walked(key, steps, pace, sound or self.feet.get(key) or floor, name)

    def _route(self, start, end):
        """The doors to go through, as [(door, place beyond)], or [] if there are none."""
        seen, queue = {start}, [(start, [])]
        while queue:
            at, path = queue.pop(0)
            if at == end:
                return path
            for key, door in self.doors.items():
                if at in (door.place, door.to):
                    other = door.to if at == door.place else door.place
                    if other not in seen:
                        seen.add(other)
                        queue.append((other, path + [(key, other)]))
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
        self._ids = {name: i for i, name in enumerate(self.places)}
        cuts = []
        for i, (t, mode, value, close, where) in enumerate(self.listening):
            begin = 0 if i == 0 else min(n, int(round(t * RATE)))
            if i:
                cuts.append(begin)
            part = slice(begin, n)
            if mode == "fixed":
                x[part], y[part] = value
                place[part] = self._ids[where]
            else:
                px, py = self._track(value, grid[part])
                x[part], y[part] = px, py
                place[part] = self._place_ids(value, grid[part])
            floor[part] = close
        blend = int(CUT_SECONDS * RATE / 2)
        self._grid = grid
        self._x, self._y = _ease(x, cuts, blend), _ease(y, cuts, blend)
        self._floor, self._place = floor, place

    def _track(self, character, times):
        keys = self.tracks[character]
        at = [k[0] for k in keys]
        return np.interp(times, at, [k[1] for k in keys]), np.interp(times, at, [k[2] for k in keys])

    def _place_ids(self, character, times):
        changes = self.whereabouts[character]
        return np.array([self._ids[p] for p in _steps_at(changes, times, changes[0][1])], dtype=int)

    def heard(self, source, start, seconds):
        """(angle, distance, wall, level) arrays, RATE a second, for a source over a stretch of time.

        wall is 0 for clear and 1 for through a closed door. level is 0 when the source
        is somewhere that can't be heard at all from where the listener is."""
        first = max(0, int(start * RATE))
        last = max(first + 2, int(math.ceil((start + seconds) * RATE)) + 1)
        index = np.minimum(np.arange(first, last), len(self._grid) - 1)
        times = np.arange(first, last) / RATE
        if source.character:
            sx, sy = self._track(source.character, times)
            places = self._place_ids(source.character, times)
        else:
            sx, sy = np.full(len(times), source.position[0]), np.full(len(times), source.position[1])
            places = np.full(len(times), self._ids[source.place])
        dx, dy = sx - self._x[index], sy - self._y[index]
        away = np.hypot(dx, dy)
        # Right at the listener's own position a direction means nothing, so it becomes straight ahead.
        angle = np.degrees(np.unwrap(np.arctan2(dx, dy))) * np.clip(away / 0.3, 0, 1)
        distance = np.maximum(away, np.maximum(self._floor[index], 0.1))
        wall, level = self._barriers(places, self._place[index], times)
        return angle, distance, wall, level

    def inside(self, place, start, seconds):
        """1 while the listener is in a place, 0 while they aren't, easing between the two."""
        first = max(0, int(start * RATE))
        last = max(first + 2, int(math.ceil((start + seconds) * RATE)) + 1)
        index = np.minimum(np.arange(first, last), len(self._grid) - 1)
        values = (self._place[index] == self._ids[place]).astype(float)
        return _ease(values, list(np.nonzero(np.diff(values))[0] + 1), int(CUT_SECONDS * RATE))

    def _barriers(self, theirs, ours, times):
        n = len(times)
        wall, level = np.zeros(n), np.ones(n)
        if (theirs == ours).all():
            return wall, level
        states = [np.array(_steps_at(d.changes, times, d.changes[0][1])) for d in self.doors.values()]
        rows = np.column_stack([theirs, ours] + states).astype(int)
        changes = list(np.nonzero((np.diff(rows, axis=0) != 0).any(axis=1))[0] + 1)
        names = list(self.places)
        for begin, end in zip([0] + changes, changes + [n]):
            a, b, *open_doors = rows[begin]
            if a == b or a < 0 or b < 0:
                continue
            if self.places[names[a]].group != self.places[names[b]].group:
                level[begin:end] = 0.0
            elif not self._open_way(names[a], names[b], open_doors):
                wall[begin:end] = 1.0
        return (_ease(wall, changes, int(DOOR_SECONDS * RATE)), _ease(level, changes, int(CUT_SECONDS * RATE)))

    def _open_way(self, a, b, open_doors):
        """True if sound gets from a to b without a closed door, or no doors join them at all."""
        if not self._route(a, b):
            return True
        seen, queue = {a}, [a]
        while queue:
            at = queue.pop()
            if at == b:
                return True
            for door, is_open in zip(self.doors.values(), open_doors):
                if is_open and at in (door.place, door.to):
                    other = door.to if at == door.place else door.place
                    if other not in seen:
                        seen.add(other)
                        queue.append(other)
        return False

    # ---------- in words

    def describe(self, t, playing=()):
        """Where everything is, in plain sentences, for someone who can't see a map."""
        if not self.here:
            return ["No place has been set yet. Start one with  [place: Kitchen]"]
        self.finish(t + 1)
        out = []
        mode = self.listening[-1]
        if mode[1] == "follow":
            out.append(f"The listener is following {self.spoken(mode[2])}, in {self.places[self.here].name}.")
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
                out.append(f"{self.spoken(key)}: {where(Source(character=key))}, in "
                           f"{self.places[self.place_of(key, t)].name}.")
        else:
            out.append("Nobody has been put anywhere yet.")
        if playing:
            out.append("")
            out.append("Playing now: " + ", ".join(playing) + ".")
        spots = self.places[self.here].spots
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
