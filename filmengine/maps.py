"""Maps: a building described in plain words, such as

    Map: The Cottage
    Scale: 5 feet

    Room: Kitchen
    Size: 14 feet wide, 12 feet deep
    Stove: front wall, middle
    Fridge: front wall, left corner
    Doorway: kitchen doorway, right wall, to Hallway

compile_map() turns one into the stage lines the engine already knows ([place:], [walls:], [object:],
[spot:], [door:], [area:]), so a map sounds exactly like the same lines written by hand. expand.py puts
them where the script says [map: cottage]. survey() looks for things worth checking, and tour(), view() and
way() say in words what is where, for someone who can't look at a plan.

Every room is seen from above by someone facing its front wall, so ahead is towards the front wall.
Across the floor, a map is in real measurements and Scale says how many of them make a film distance of 1.
Heights are always real, because the stage measures them in metres.
"""

import difflib
import math
import re
from dataclasses import dataclass, field

from . import shapes

FEET = 0.3048
UNITS = {"feet": FEET, "foot": FEET, "ft": FEET, "inches": FEET / 12, "inch": FEET / 12, "in": FEET / 12,
         "metres": 1.0, "metre": 1.0, "meters": 1.0, "meter": 1.0, "m": 1.0, "cm": 0.01,
         "centimetres": 0.01, "centimeters": 0.01, "yards": 3 * FEET, "yard": 3 * FEET}
WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
USUAL_SCALE = 5 * FEET      # what a film distance of 1 stands for
CEILING = 2.6               # metres, for the part of a square that isn't in an L-shaped room
STAND = 0.18                # how far from a thing its standing place is, in film distance
SIDES = ("front", "back", "left", "right")
OPPOSITE = {"front": "back", "back": "front", "left": "right", "right": "left"}
WAYS = {"front": (0, 1), "back": (0, -1), "left": (-1, 0), "right": (1, 0)}

# The usual size of things, in feet: width, depth, height. Width runs along the wall a thing stands against.
USUAL = {
    "stove": (2.5, 2.2, 3), "oven": (2.5, 2.2, 3), "sink": (2.5, 2, 3), "fridge": (3, 2.5, 6), "refrigerator": (3, 2.5, 6),
    "dishwasher": (2, 2, 3), "counter": (4, 2, 3), "island": (5, 2.5, 3), "table": (5, 3, 2.5), "desk": (4, 2, 2.5),
    "chair": (1.5, 1.5, 1.5), "stool": (1.2, 1.2, 2), "armchair": (2.8, 2.8, 1.5), "recliner": (2.8, 3, 1.5),
    "couch": (6.5, 3, 1.5), "sofa": (6.5, 3, 1.5), "bench": (4, 1.5, 1.5), "bed": (5, 6.5, 1.8), "nightstand": (1.6, 1.4, 2),
    "dresser": (4, 1.6, 3), "wardrobe": (4, 2, 6.5), "bookcase": (3, 1, 6), "cabinet": (3, 1.5, 3), "shelf": (3, 1, 5),
    "toilet": (1.6, 2.3, 1.5), "bathtub": (5, 2.5, 1.8), "shower": (3, 3, 6.5), "washer": (2.3, 2.3, 3), "dryer": (2.3, 2.3, 3),
    "television": (4, 1, 3), "piano": (5, 2, 4),
}
SEATS = {"chair", "armchair", "stool", "recliner", "couch", "sofa", "bench", "toilet"}
BEDS = {"bed"}
ROOM_WORDS = ("size", "floor", "reverb", "listen from", "door", "doorway", "spot", "rug", "cut out")

NUMBER = r"(?:\d+(?:\.\d+)?|" + "|".join(WORDS) + r"|an?|half an?)(?:\s+and\s+a\s+half)?"
LENGTH = rf"{NUMBER}\s*(?:{'|'.join(sorted(UNITS, key=len, reverse=True))})\b(?:\s*(?:and\s+)?{NUMBER}\s*(?:inches|inch|in|cm)\b)?"
ONE_LENGTH = re.compile(rf"({NUMBER})\s*({'|'.join(sorted(UNITS, key=len, reverse=True))})\b")
SIZE = re.compile(rf"^({LENGTH})\s+(wide|across|long|deep|high|tall|up|off the floor)$")
FROM_SIDE = re.compile(rf"^({LENGTH})\s+from\s+(?:the\s+|its\s+)?(front|back|left|right)(?:\s+(?:wall|side|corner))?$")
FROM_MIDDLE = re.compile(rf"^({LENGTH})\s+(left|right|ahead|behind|back)\s+(?:of|from)\s+(?:the\s+|its\s+)?(?:middle|centre|center)$")
BY_THING = re.compile(rf"^(?:({LENGTH})\s+)?(?:to\s+the\s+)?(left|right|ahead|behind)(?:\s+of)?\s+(?:the\s+)?(.+)$")
ON_THING = re.compile(r"^(?:on|at|under)\s+(?:top\s+of\s+)?(?:the\s+)?(.+)$")
WALL = re.compile(r"^(?:(?:on|in|against|along)\s+)?(?:the\s+|its\s+)?(front|back|left|right)\s+wall$")
CORNER = re.compile(r"^(?:(?:in|at)\s+)?(?:the\s+)?((?:front|back|left|right)(?:\s+(?:front|back|left|right))?)\s+(?:corner|end)$")
MIDDLE = re.compile(r"^(?:in\s+)?(?:the\s+|its\s+)?(?:middle|centre|center)$")
PART = re.compile(r"^(?:the\s+|its\s+)?(front|back|left|right)\s+side$")
ITS = re.compile(r"\bits\b")


class MapError(Exception):
    """Something in a map that can't be understood. Read by whoever wrote the map."""


@dataclass
class Box:
    """Something in a room. x and y are its middle, from where the room is listened from, in film distance."""
    name: str
    x: float
    y: float
    width: float            # across the room, left to right
    depth: float            # front to back
    height: float = 0.0     # metres
    kind: str = "solid"
    turned: float = 0.0
    wall: str | None = None
    line: int = 0

    def edges(self):
        a = math.radians(self.turned)
        half_w = (abs(self.width * math.cos(a)) + abs(self.depth * math.sin(a))) / 2
        half_d = (abs(self.width * math.sin(a)) + abs(self.depth * math.cos(a))) / 2
        return {"left": self.x - half_w, "right": self.x + half_w, "back": self.y - half_d, "front": self.y + half_d}

    def thing(self):
        return shapes.Thing(self.name, self.x, self.y, self.width, self.depth, self.height, self.turned, self.kind)


@dataclass
class Doorway:
    name: str
    room: str
    wall: str
    x: float
    y: float
    to: str
    meets: list             # where it is in the other room, in words still to be worked out
    extras: list            # whatever the [door:] line should say as well
    width: float
    line: int


@dataclass
class Room:
    name: str
    line: int
    edges: dict = field(default_factory=dict)       # side -> how far that wall is, left and back being negative
    floor: str = ""
    reverb: str = ""
    listen: list = field(default_factory=list)
    listen_line: int = 0
    size: tuple | None = None
    entries: list = field(default_factory=list)     # (line, word, rest) still to be worked out
    things: dict = field(default_factory=dict)
    spots: dict = field(default_factory=dict)       # name -> (x, y, height or None, line)
    rugs: list = field(default_factory=list)        # (Box, floor)
    origin: tuple | None = None


@dataclass
class Plan:
    """A map that has been read."""
    name: str = ""
    scale: float = USUAL_SCALE      # metres in a film distance of 1
    metric: bool = False            # whether the map is written in metres
    thick: float = 0.0              # walls, in film distance
    rooms: dict = field(default_factory=dict)
    doors: list = field(default_factory=list)
    extra: list = field(default_factory=list)       # (line, text), stage lines written in the map itself

    def far(self, distance):
        """A film distance in the words a person would use."""
        feet = distance * self.scale / FEET
        if self.metric:
            return f"{distance * self.scale:.1f} metres"
        whole = max(1, round(feet)) if feet > 0.5 else 0
        return "less than a foot" if not whole else "1 foot" if whole == 1 else f"{whole} feet"


def _plain(text):
    return " ".join(text.lower().split())


def _metres(text):
    total = 0.0
    for number, unit in ONE_LENGTH.findall(text):
        half = number.endswith("and a half")
        number = re.sub(r"\s+and\s+a\s+half$", "", number)
        value = 0.5 if number.startswith("half") else 1 if number in ("a", "an") else WORDS[number] if number in WORDS else float(number)
        total += (value + (0.5 if half else 0)) * UNITS[unit]
    return total


def _key(name):
    """Names are the same with or without "the"."""
    return re.sub(r"^the\s+", "", _plain(name))


class _Reader:
    def __init__(self, lines, problem):
        self.plan = Plan()
        self.problem = problem      # problem(line number, message)
        self.lines = lines

    def read(self):
        room, plan, scaled = None, self.plan, False
        for number, raw in enumerate(self.lines, 1):
            text = raw.strip()
            if not text or text.startswith(("#", "//")):
                continue
            if text.startswith("["):
                plan.extra.append((number, text))
                continue
            word, colon, rest = text.partition(":")
            word, rest = " ".join(word.split()), rest.strip().rstrip(".")
            key = _plain(word)
            try:
                if not colon or not rest:
                    raise MapError("Each line of a map is a name, a colon and some words, like  Stove: front wall, middle")
                if key in ("map", "title"):
                    plan.name = rest
                elif key == "scale":
                    if scaled or plan.rooms:
                        raise MapError("Write Scale once, above the first room.")
                    if not re.fullmatch(LENGTH, _plain(rest)) or not _metres(_plain(rest)):
                        raise MapError("Say how far a film distance of 1 is, like  Scale: 5 feet")
                    plan.scale, scaled = _metres(_plain(rest)), True
                    plan.metric = bool(re.search(r"\b(m|cm|metres?|meters?|centimet(er|re)s)$", _plain(rest)))
                elif key == "walls" and not plan.rooms:
                    match = re.match(rf"^({LENGTH})(?:\s+thick)?$", _plain(rest))
                    if not match:
                        raise MapError("Say how thick the walls are, like  Walls: 3 inches thick")
                    plan.thick = _metres(match.group(1)) / plan.scale
                elif key == "room":
                    self._check_name(rest)
                    if _key(rest) in plan.rooms:
                        raise MapError(f"There are two rooms called {rest}.")
                    room = plan.rooms[_key(rest)] = Room(rest, number)
                elif room is None:
                    raise MapError("Start with a room, like  Room: Kitchen")
                elif key == "size":
                    room.size = self._size_of_room(rest)
                elif key == "floor":
                    room.floor = rest
                elif key == "reverb":
                    room.reverb = "" if _plain(rest) in ("none", "off", "no") else rest
                elif key == "listen from":
                    room.listen, room.listen_line = self._parts(rest), number
                else:
                    room.entries.append((number, word, rest))
            except MapError as e:
                self.problem(number, str(e))
        for room in plan.rooms.values():
            self._furnish(room)
        self._join()
        return plan

    # ---------- small pieces of wording

    @staticmethod
    def _parts(rest):
        return [p.strip() for p in rest.split(",") if p.strip()]

    @staticmethod
    def _check_name(name):
        if re.search(r"[{}=:()\[\]]|\band\b", name, re.IGNORECASE):
            raise MapError(f'"{name}" can\'t be used as a name. Leave out the word "and" and any symbols.')

    def _across(self, text):
        return _metres(text) / self.plan.scale

    def _size_of_room(self, rest):
        found = {}
        for part in self._parts(rest):
            match = SIZE.match(_plain(part))
            if match:
                found["deep" if match.group(2) in ("deep", "long") else match.group(2)] = self._across(match.group(1))
        if not found.get("wide") or not found.get("deep"):
            raise MapError("Say how wide and how deep the room is, like  Size: 14 feet wide, 12 feet deep")
        return found["wide"], found["deep"]

    # ---------- what is in a room

    def _furnish(self, room):
        if room.size is None:
            self.problem(room.line, f"Say how big {room.name} is, like  Size: 14 feet wide, 12 feet deep")
            return
        wide, deep = room.size
        room.edges = {"left": 0.0, "right": wide, "back": 0.0, "front": deep}
        x, y = wide / 2, deep / 2
        if room.listen:
            try:
                x, y, _, left = self._locate(room, room.listen, 0.0, 0.0)
                if left:
                    raise MapError(f'I don\'t understand "{left[0]}". Write something like  Listen from: 5 feet from the front wall')
            except MapError as e:
                self.problem(room.listen_line, str(e))
        room.edges = {"left": -x, "right": wide - x, "back": -y, "front": deep - y}
        if min(-room.edges["left"], room.edges["right"], -room.edges["back"], room.edges["front"]) <= 0:
            self.problem(room.listen_line, f"The place to listen from is outside {room.name}.")
            return
        for number, word, rest in room.entries:
            try:
                self._entry(room, number, _plain(word), word, rest)
            except MapError as e:
                self.problem(number, str(e))
        self._standing_places(room)

    def _entry(self, room, number, key, word, rest):
        parts = self._parts(rest)
        if key in ("door", "doorway"):
            self._door(room, number, key, parts)
        elif key == "spot":
            name, parts = parts[0], parts[1:]
            self._new_name(room, name)
            up, parts = self._measures(parts)
            x, y, _, left = self._locate(room, parts, 0.0, 0.0)
            self._nothing_left(left)
            self._inside(room, name, {"left": x, "right": x, "back": y, "front": y})
            room.spots[_key(name)] = (name, x, y, up.get("high"), number)
        elif key == "rug":
            name = parts[0]
            self._check_name(name)
            sizes, parts = self._measures(parts[1:])
            floor = [p for p in parts if _plain(p).startswith("floor ")]
            if not floor:
                raise MapError(f"Say what footsteps sound like on {name}, like  floor Foot_Carpet_ShoesWalk")
            wide, deep = self._across_sizes(sizes, (6, 4))
            x, y, _, left = self._locate(room, [p for p in parts if p not in floor], wide, deep)
            self._nothing_left(left)
            box = Box(name, x, y, wide, deep, line=number)
            self._inside(room, name, box.edges())
            room.rugs.append((box, floor[0][6:].strip()))
        elif key == "cut out":
            sizes, parts = self._measures(parts)
            if "wide" not in sizes or "deep" not in sizes:
                raise MapError("Say how big the missing corner is, like  Cut out: front right corner, 5 feet wide, 4 feet deep")
            wide, deep = self._across_sizes(sizes, (1, 1))
            x, y, _, left = self._locate(room, parts, wide, deep)
            self._nothing_left(left)
            count = sum(t.kind == "cut" for t in room.things.values())
            name = f"missing corner of {room.name}" + (f" {count + 1}" if count else "")
            box = Box(name, x, y, wide, deep, CEILING, "cut", line=number)
            self._inside(room, "The missing corner", box.edges())
            room.things[_key(name)] = box
        else:
            self._object(room, number, word, parts)

    def _object(self, room, number, name, parts):
        self._new_name(room, name)
        last = _plain(name).split()[-1]
        kind = "seat" if last in SEATS else "bed" if last in BEDS else "solid"
        sizes, parts = self._measures(parts)
        others = []
        for part in parts:
            plain = re.sub(r"^an?\s+", "", _plain(part))
            turned = re.match(r"^turned\s+(-?\d+(?:\.\d+)?)(?:\s+degrees)?$", plain)
            if plain in ("seat", "bed", "solid"):
                kind = plain
            elif turned:
                sizes["turned"] = float(turned.group(1))
            else:
                others.append(part)
        usual = USUAL.get(last) or {"seat": USUAL["chair"], "bed": USUAL["bed"]}.get(kind, (2.5, 2, 3))
        wide, deep = self._across_sizes(sizes, usual)
        # Against a side wall, width still runs along the wall.
        walls = [WALL.match(_plain(p)) for p in others]
        if any(w and w.group(1) in ("left", "right") for w in walls) and "turned" not in sizes:
            wide, deep = deep, wide
        shape = Box(name, 0, 0, wide, deep, turned=sizes.get("turned", 0.0)).edges()
        x, y, wall, left = self._locate(room, others, shape["right"] - shape["left"], shape["front"] - shape["back"])
        self._nothing_left(left)
        box = Box(name, x, y, wide, deep, sizes.get("high", usual[2] * FEET), kind, sizes.get("turned", 0.0), wall, number)
        self._inside(room, name, box.edges())
        room.things[_key(name)] = box

    def _door(self, room, number, key, parts):
        name, parts = parts[0], parts[1:]
        self._check_name(name)
        if any(_key(d.name) == _key(name) for d in self.plan.doors):
            raise MapError(f"There are two doors called {name}.")
        to, meets, here, extras = None, [], [], []
        sizes, parts = self._measures(parts)
        for part in parts:
            plain = _plain(part)
            if re.match(r"^to\s+(?!the\s+(?:left|right)\b)", plain):
                to = re.sub(r"^to\s+(?:the\s+)?", "", " ".join(part.split()), flags=re.IGNORECASE)
            elif ITS.search(plain):
                meets.append(part)
            elif WALL.match(plain) or CORNER.match(plain) or MIDDLE.match(plain) or FROM_SIDE.match(plain) \
                    or FROM_MIDDLE.match(plain) or BY_THING.match(plain):
                here.append(part)
            else:
                extras.append(part)
        if not to:
            raise MapError(f"Say where {name} leads, like  Door: {name}, right wall, to Hallway")
        wall = next((WALL.match(_plain(p)).group(1) for p in here if WALL.match(_plain(p))), None)
        if not wall:
            raise MapError(f"Say which wall {name} is in, like  Door: {name}, right wall, to {to}")
        x, y, _, _ = self._locate(room, here, 0.0, 0.0)
        self._inside(room, name, {"left": x, "right": x, "back": y, "front": y})
        if key == "doorway" and not any(_plain(p) in ("open", "closed") for p in extras):
            extras.append("open")
        width = self._across_sizes(sizes, (2.5, 1))[0]
        self.plan.doors.append(Doorway(name, _key(room.name), wall, x, y, to, meets, extras, width, number))

    def _new_name(self, room, name):
        self._check_name(name)
        if _key(name) in room.things or _key(name) in room.spots:
            raise MapError(f"There are two things called {name} in {room.name}.")

    @staticmethod
    def _nothing_left(left):
        if left:
            raise MapError(f'I don\'t understand "{left[0]}". You can use words such as  front wall,  middle,  left corner,  '
                           "3 feet from the left wall,  right of the stove,  or  4 feet wide")

    def _measures(self, parts):
        """The sizes in some parts, in metres, and the parts that were something else."""
        sizes, others = {}, []
        for part in parts:
            match = SIZE.match(_plain(part))
            if match:
                word = {"across": "wide", "long": "deep", "tall": "high", "up": "high", "off the floor": "high"}.get(
                    match.group(2), match.group(2))
                sizes[word] = _metres(match.group(1))
            else:
                others.append(part)
        return sizes, others

    def _across_sizes(self, sizes, usual):
        """Width and depth in film distance, from what was given or the usual size in feet."""
        both = [sizes.get(word, feet * FEET) / self.plan.scale for word, feet in zip(("wide", "deep"), usual)]
        if min(both) <= 0:
            raise MapError("A size has to be more than zero.")
        return both

    def _inside(self, room, name, edges):
        for side in SIDES:
            over = (edges[side] - room.edges[side]) * (1 if side in ("front", "right") else -1)
            if over > 1e-6:
                raise MapError(f"{name} goes through the {side} wall of {room.name}, by {self.plan.far(over)}. "
                               "Move it, or make it or the room a different size.")

    def _locate(self, room, parts, wide, deep):
        """Where something goes: x, y, the wall it is against, and the parts that weren't about that.
        Distances are measured to its nearest edge."""
        at, wall, left = {}, None, []
        edges = room.edges
        half = {"x": wide / 2, "y": deep / 2}
        middle = {"x": (edges["left"] + edges["right"]) / 2, "y": (edges["back"] + edges["front"]) / 2}
        loose = {}      # used only where nothing firmer was said

        def against(side, gap=0.0):
            axis, sign = ("y", 1) if side == "front" else ("y", -1) if side == "back" else ("x", 1) if side == "right" else ("x", -1)
            if axis in at:
                raise MapError("This says two different things about where it is" + (" from left to right." if axis == "x" else " from front to back."))
            at[axis] = edges[side] - sign * (gap + half[axis])

        for part in parts:
            plain = _plain(part)
            match = WALL.match(plain)
            if match:
                wall = match.group(1)
                against(wall)
                continue
            match = FROM_SIDE.match(plain)
            if match:
                against(match.group(2), self._across(match.group(1)))
                continue
            match = CORNER.match(plain)
            if match:
                for side in match.group(1).split():
                    if side != wall:
                        against(side)
                continue
            if MIDDLE.match(plain):
                loose.update({axis: middle[axis] for axis in "xy" if axis not in loose})
                continue
            match = FROM_MIDDLE.match(plain)
            if match:
                axis = "x" if match.group(2) in ("left", "right") else "y"
                sign = 1 if match.group(2) in ("right", "ahead") else -1
                if axis in at:
                    raise MapError("This says two different things about where it is.")
                at[axis] = middle[axis] + sign * self._across(match.group(1))
                continue
            match = PART.match(plain)
            if match and loose.get("on"):
                thing, side = loose["on"], match.group(1)
                axis, size = ("x", thing.width) if side in ("left", "right") else ("y", thing.depth)
                loose[axis] += size / 4 * (1 if side in ("right", "front") else -1)
                continue
            match = BY_THING.match(plain)
            if match:
                thing = self._thing(room, match.group(3))
                side = {"ahead": "front", "behind": "back"}.get(match.group(2), match.group(2))
                axis, sign = ("x", 1 if side == "right" else -1) if side in ("left", "right") else ("y", 1 if side == "front" else -1)
                gap = self._across(match.group(1)) if match.group(1) else 0.0
                if axis in at:
                    raise MapError("This says two different things about where it is.")
                at[axis] = thing.edges()[side] + sign * (gap + half[axis])
                other = "y" if axis == "x" else "x"
                if other == "y" and thing.wall in ("front", "back") and deep:     # in a row along the same wall
                    sign = 1 if thing.wall == "front" else -1
                    loose["y"], wall = edges[thing.wall] - sign * half["y"], wall or thing.wall
                elif other == "x" and thing.wall in ("left", "right") and wide:
                    sign = 1 if thing.wall == "right" else -1
                    loose["x"], wall = edges[thing.wall] - sign * half["x"], wall or thing.wall
                else:
                    loose.setdefault(other, thing.x if other == "x" else thing.y)
                continue
            match = ON_THING.match(plain)
            if match:
                thing = self._thing(room, match.group(1))
                loose.update(x=thing.x, y=thing.y, on=thing)
                continue
            left.append(part)
        if not at and "x" not in loose and not left:
            raise MapError("Say where it is, like  front wall, middle  or  3 feet from the left wall")
        x, y = (at.get(axis, loose.get(axis, middle[axis])) for axis in "xy")
        return x, y, wall, left

    @staticmethod
    def _thing(room, name):
        key = _key(name)
        if key in room.things:
            return room.things[key]
        if key in room.spots:
            spot = room.spots[key]
            return Box(spot[0], spot[1], spot[2], 0.0, 0.0)
        close = difflib.get_close_matches(key, list(room.things) + list(room.spots), n=1, cutoff=0.55)
        raise MapError(f'There is nothing called "{name}" above this line in {room.name}.'
                       + (f" Did you mean {close[0]}?" if close else ""))

    def _standing_places(self, room):
        """Give everything people use a spot to stand at, called front of the stove, unless the map has its own."""
        for box in list(room.things.values()):
            if box.kind != "solid":
                continue
            name = f"front of {'' if chr(39) in box.name else 'the '}{box.name[0].lower() + box.name[1:] if chr(39) not in box.name else box.name}"
            if _key(name) in room.spots or _key(name) in room.things:
                continue
            edges = box.edges()
            places = {side: (edges[side] + WAYS[side][0] * STAND, box.y) if WAYS[side][0] else
                      (box.x, edges[side] + WAYS[side][1] * STAND) for side in SIDES}
            order = sorted(SIDES, key=lambda side: math.hypot(*places[side]))
            if box.wall:
                order.insert(0, OPPOSITE[box.wall])
            walls = room.edges["left"], room.edges["right"], room.edges["back"], room.edges["front"]
            for side in order:
                point = places[side]
                if shapes.inside_walls(point, walls, 0.05) and not any(t.thing().holds(point, 0.05) for t in room.things.values()):
                    room.spots[_key(name)] = (name, *point, None, box.line)
                    break

    # ---------- putting the rooms together

    def _join(self):
        """Work out where every room is, by going through the doors from the first room."""
        rooms = {k: r for k, r in self.plan.rooms.items() if r.edges}
        if not rooms:
            if not self.plan.rooms:
                self.problem(1, "This map has no rooms yet. Start one with  Room: Kitchen")
            return
        next(iter(rooms.values())).origin = (0.0, 0.0)
        waiting = True
        while waiting:
            waiting = False
            for door in self.plan.doors:
                here, there = rooms.get(door.room), rooms.get(_key(door.to))
                if not here or not there or (here.origin is None) == (there.origin is None):
                    continue
                try:
                    x, y, _ = self.other_side(door)
                except MapError as e:
                    self.problem(door.line, str(e))
                    door.meets = []
                    x, y, _ = self.other_side(door)
                dx, dy = WAYS[door.wall]
                away = door.x + dx * self.plan.thick - x, door.y + dy * self.plan.thick - y
                if there.origin is None:
                    there.origin = here.origin[0] + away[0], here.origin[1] + away[1]
                else:
                    here.origin = there.origin[0] - away[0], there.origin[1] - away[1]
                waiting = True
        for room in rooms.values():
            if room.origin is None:
                self.problem(room.line, f"No door joins {room.name} to the rest of the map. Add one, like  "
                             f"Door: {room.name} door, right wall, to {next(iter(rooms.values())).name}")

    def other_side(self, door):
        """Where a door is in the room it leads to: x, y and whether the map says so itself."""
        there = self.plan.rooms[_key(door.to)]
        facing = OPPOSITE[door.wall]
        x, y, wall, left = self._locate(there, [p for p in door.meets if not (WALL.match(_plain(p)) and
                                                WALL.match(_plain(p)).group(1) == facing)] + [f"{facing} wall"], 0.0, 0.0)
        self._nothing_left(left)
        self._inside(there, door.name, {"left": x, "right": x, "back": y, "front": y})
        return x, y, bool(door.meets)


def read_map(lines, problem):
    return _Reader(lines, problem).read()


def _aside(x, y):
    out = []
    for value, plus, minus in ((x, "right", "left"), (y, "ahead", "back")):
        if abs(value) >= 5e-5:
            out.append(f"{plus if value > 0 else minus} {abs(value):.4f}".rstrip("0").rstrip("."))
    return ", ".join(out) or "right 0"


def _number(value):
    return f"{value:.4f}".rstrip("0").rstrip(".")


def compile_map(lines, problem):
    """The stage lines for a map, as [(line of the map, text)], and the Plan."""
    wrong = []

    def tell(number, message):
        wrong.append(number)
        problem(number, message)

    plan = read_map(lines, tell)
    if wrong:
        return [], plan
    out = []
    first = next(iter(plan.rooms.values()))
    for room in plan.rooms.values():
        floor = f", floor {room.floor}" if room.floor else ""
        where = "" if room is first else f", from {first.name}, {_aside(*room.origin)}"
        out.append((room.line, f"[place: {room.name}{where}{floor}]"))
    for key, room in plan.rooms.items():
        out.append((room.line, f"[place: {room.name}]"))
        e = room.edges
        out.append((room.line, f"[walls: left {_number(-e['left'])}, right {_number(e['right'])}, ahead {_number(e['front'])}, back {_number(-e['back'])}]"))
        if room.reverb:
            out.append((room.line, f"[reverb: {room.reverb}]"))
        for box in room.things.values():
            kind = f", {box.kind}" if box.kind in ("seat", "bed") else ""
            turned = f", turned {_number(box.turned)}" if box.turned else ""
            out.append((box.line, f"[object: {box.name}, {_aside(box.x, box.y)}, width {_number(box.width)}, depth {_number(box.depth)}, "
                        f"height {_number(box.height)}{turned}{kind}]"))
        for box, floor in room.rugs:
            out.append((box.line, f"[area: {box.name}, {_aside(box.x, box.y)}, width {_number(box.width)}, depth {_number(box.depth)}, floor {floor}]"))
        for name, x, y, high, line in room.spots.values():
            out.append((line, f"[spot: {name}, {_aside(x, y)}" + (f", height {_number(high)}" if high is not None else "") + "]"))
        for door in plan.doors:
            if door.room == key:
                extras = "".join(f", {p}" for p in door.extras)
                out.append((door.line, f"[door: {door.name}, to {door.to}, {_aside(door.x, door.y)}, width {_number(door.width)}{extras}]"))
    return out + plan.extra, plan


# ---------------------------------------------------------------- looking it over

def survey(plan):
    """Things worth checking in a map that can be used, as [(line, words)]."""
    notes = []
    rooms = {k: r for k, r in plan.rooms.items() if r.origin is not None}
    reader = _Reader([], lambda *_: None)
    reader.plan = plan
    for key, room in rooms.items():
        things = list(room.things.values())
        walls = room.edges["left"], room.edges["right"], room.edges["back"], room.edges["front"]
        for i, a in enumerate(things):
            for b in things[i + 1:]:
                if (a.kind in ("solid", "cut") and b.kind in ("solid", "cut")) or a.kind == b.kind:
                    over = _overlap(a.edges(), b.edges())
                    if over > 0.02:
                        notes.append((b.line, f"In {room.name}, {b.name} overlaps {a.name} by {plan.far(over)}."))
        solid = [t.thing() for t in things]
        for door in plan.doors:
            if door.room == key:
                point = door.x, door.y
            elif _key(door.to) == key:
                try:
                    point = reader.other_side(door)[:2]
                except MapError:
                    continue
            else:
                continue
            if any(t.holds(point, 0.02) for t in solid):
                blocker = next(t.name for t in solid if t.holds(point, 0.02))
                notes.append((door.line, f"In {room.name}, {blocker} is in front of {door.name}."))
            elif shapes.way_around((0.0, 0.0), point, solid, walls) is None:
                notes.append((door.line, f"In {room.name}, there is no clear way to walk to {door.name}."))
        for box in things:
            if box.kind == "solid" and not any(_key(n[0]).startswith("front of") and _key(n[0]).endswith(_key(box.name)) for n in room.spots.values()):
                notes.append((box.line, f"In {room.name}, there is no room to stand at {box.name}."))
    for door in plan.doors:
        here, there = rooms.get(door.room), rooms.get(_key(door.to))
        if here and there:
            x, y, said = reader.other_side(door)
            dx, dy = WAYS[door.wall]
            off = math.hypot(here.origin[0] + door.x + dx * plan.thick - there.origin[0] - x,
                             here.origin[1] + door.y + dy * plan.thick - there.origin[1] - y)
            edge = {s: there.edges[s] + there.origin["xy".index("x" if s in ("left", "right") else "y")] for s in SIDES}
            px, py = here.origin[0] + door.x, here.origin[1] + door.y
            touches = edge["left"] - 0.15 <= px <= edge["right"] + 0.15 and edge["back"] - 0.15 <= py <= edge["front"] + 0.15
            if (said and off > 0.1) or not touches:
                notes.append((door.line, f"{door.name} doesn't line up with {there.name}. It is {plan.far(off)} out. Another door "
                              "already says where that room is."))
    placed = list(rooms.values())
    for i, a in enumerate(placed):
        for b in placed[i + 1:]:
            over = _overlap(*({s: r.edges[s] + r.origin[0 if s in ("left", "right") else 1] for s in SIDES} for r in (a, b)))
            if over > 0.06:
                notes.append((b.line, f"{b.name} and {a.name} overlap by {plan.far(over)}."))
    return sorted(notes)


def _overlap(a, b):
    """How far two boxes are into each other, or 0."""
    return max(0.0, min(min(a["right"], b["right"]) - max(a["left"], b["left"]), min(a["front"], b["front"]) - max(a["back"], b["back"])))


def _listed(words):
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def tour(plan):
    """The whole map in sentences."""
    reader = _Reader([], lambda *_: None)
    reader.plan = plan
    count = len(plan.rooms)
    out = [f"{plan.name or 'This map'} has {count} room{'' if count == 1 else 's'}: {_listed([r.name for r in plan.rooms.values()])}."]
    for key, room in plan.rooms.items():
        out += ["", f"{room.name}. It is {plan.far(room.size[0])} wide and {plan.far(room.size[1])} deep."]
        for side in SIDES:
            along = "x" if side in ("front", "back") else "y"
            here = [(getattr(t, along), t.name) for t in room.things.values() if t.wall == side]
            here += [(getattr(d, along), f"{d.name}, to {d.to}") for d in plan.doors if d.room == key and d.wall == side]
            for d in plan.doors:
                if _key(d.to) == key and OPPOSITE[d.wall] == side:
                    there = reader.other_side(d)
                    here.append((there[0 if along == "x" else 1], f"{d.name}, to {plan.rooms[d.room].name}"))
            if here:
                names = [n for _, n in sorted(here, reverse=side in ("left", "right"))]
                way = "from left to right" if along == "x" else "from front to back"
                out.append(f"{side.capitalize()} wall{', ' + way if len(names) > 1 else ''}: {'; '.join(names)}.")
        middle = [t.name for t in room.things.values() if t.wall is None and t.kind != "cut"]
        if middle:
            out.append(f"Away from the walls: {', '.join(middle)}.")
        if any(t.kind == "cut" for t in room.things.values()):
            out.append("One corner is cut out, so the room is L-shaped.")
        if room.rugs:
            out.append("Rugs: " + ", ".join(box.name for box, _ in room.rugs) + ".")
    return out


def _find(plan, name):
    """(room, x, y, the Box or None) for a thing, spot or room."""
    key = _key(name)
    for room in plan.rooms.values():
        if key in room.things:
            box = room.things[key]
            return room, box.x, box.y, box
        if key in room.spots:
            return room, room.spots[key][1], room.spots[key][2], None
    if key in plan.rooms:
        return plan.rooms[key], 0.0, 0.0, None
    known = list(plan.rooms) + [k for r in plan.rooms.values() for k in list(r.things) + list(r.spots)]
    close = difflib.get_close_matches(key, known, n=1, cutoff=0.5)
    raise MapError(f'There is nothing called "{name}" in this map.' + (f" Did you mean {close[0]}?" if close else ""))


def view(plan, name):
    """What is around someone who is using a thing, facing it."""
    from .stage import in_words

    room, x, y, box = _find(plan, name)
    facing, how = 0.0, f"facing the front wall of {room.name}"
    if box and box.kind == "solid":
        spot = next((s for k, s in room.spots.items() if k.startswith("front of") and k.endswith(_key(box.name))), None)
        if spot:
            facing, how = math.degrees(math.atan2(box.x - spot[1], box.y - spot[2])), "facing it"
            x, y = spot[1:3]
    out = [f"From {box.name if box else name}, {how}:"]
    others = [(t.x, t.y, t.name) for t in room.things.values() if t is not box and t.kind != "cut"]
    others += [(d.x, d.y, d.name) for d in plan.doors if plan.rooms[d.room] is room]
    reader = _Reader([], lambda *_: None)
    reader.plan = plan
    others += [(*reader.other_side(d)[:2], d.name) for d in plan.doors if plan.rooms.get(_key(d.to)) is room]
    for tx, ty, what in sorted(others, key=lambda o: math.hypot(o[0] - x, o[1] - y)):
        far = math.hypot(tx - x, ty - y)
        words = in_words(math.degrees(math.atan2(tx - x, ty - y)) - facing, 1.0).rsplit(", ", 1)[0]
        out.append(f"{what}: {words}, {plan.far(far)} away.")
    return out


def way(plan, start, end):
    """How to walk from one thing or room to another."""
    a, b = _find(plan, start), _find(plan, end)
    begin, finish = next(k for k, r in plan.rooms.items() if r is a[0]), next(k for k, r in plan.rooms.items() if r is b[0])
    queue, seen, path = [(begin, [])], {begin}, None
    while queue:
        at, doors = queue.pop(0)
        if at == finish:
            path = doors
            break
        for door in plan.doors:
            other = _key(door.to) if door.room == at else door.room if _key(door.to) == at else None
            if other in plan.rooms and other not in seen:
                seen.add(other)
                queue.append((other, doors + [(door, other)]))
    if path is None:
        raise MapError(f"There is no way to walk from {start} to {end}.")
    points = [(a[0].origin[0] + a[1], a[0].origin[1] + a[2])]
    points += [(plan.rooms[d.room].origin[0] + d.x, plan.rooms[d.room].origin[1] + d.y) for d, _ in path]
    points.append((b[0].origin[0] + b[1], b[0].origin[1] + b[2]))
    far = sum(math.dist(p, q) for p, q in zip(points, points[1:]))
    steps = [f"go through {d.name} into {plan.rooms[other].name}" for d, other in path]
    return [f"From {start} to {end}: " + (", then ".join(steps) if steps else f"both are in {a[0].name}") + f". It is about {plan.far(far)}."]
