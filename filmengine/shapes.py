"""Shapes for the stage: furniture, walls and people seen from above, with a height.

stage.py uses this to walk people around things, and to know when something stands between
a sound and the listener. It is plain geometry, with no physics engine, because films only
need to know where things are. Lengths are in the same units as the script word "distance",
and a person standing up is about 1.7 tall.
"""

import heapq
import math
from dataclasses import dataclass

import numpy as np

from . import steam
from .acoustics import METRES

BODY = 0.2              # how far a person reaches from their middle
CLEARANCE = 0.15        # how far people keep from things when they walk past
REACH = 0.25            # how far from a thing someone stands to use it
EARS = {"standing": 1.5, "sitting": 1.1, "lying": 0.5}    # how high ears and mouths are
TOPS = {"standing": 1.7, "sitting": 1.3, "lying": 0.7}
FLOOR = 0.05
THING_SHADE, PERSON_SHADE, MOST_SHADE = 0.5, 0.25, 0.7   # how much is muffled by what is in the way
USUAL = {"solid": (0.6, 0.45, 0.9), "seat": (0.35, 0.35, 0.45), "bed": (1.2, 1.3, 0.45)}   # width, depth, height


@dataclass
class Thing:
    """A box standing on the floor. width goes left to right, and depth goes front to back,
    unless it has been turned. Nobody can walk through it. People sit on seats and lie on beds."""
    name: str
    x: float
    y: float
    width: float
    depth: float
    height: float
    turned: float = 0.0     # degrees, clockwise seen from above
    kind: str = "solid"

    def local(self, x, y):
        """A point as seen by the thing, with its own middle at 0, 0."""
        a = math.radians(self.turned)
        dx, dy = x - self.x, y - self.y
        return dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)

    def corners(self, extra=0.0):
        a = math.radians(self.turned)
        w, d = self.width / 2 + extra, self.depth / 2 + extra
        return [(self.x + u * math.cos(a) + v * math.sin(a), self.y - u * math.sin(a) + v * math.cos(a))
                for u, v in ((-w, -d), (w, -d), (w, d), (-w, d))]

    def holds(self, point, extra=0.0):
        u, v = self.local(*point)
        return abs(u) <= self.width / 2 + extra and abs(v) <= self.depth / 2 + extra


def person(x, y):
    """The room a person takes up, for others walking past."""
    return Thing("", x, y, 2 * BODY, 2 * BODY, TOPS["standing"], kind="person")


def _chord(thing, ax, ay, bx, by, extra=0.0):
    """(where the line from a to b enters the thing, where it leaves), as shares of the line. Works on
    numbers or arrays. The line misses when the first is not smaller than the second."""
    au, av = thing.local(ax, ay)
    bu, bv = thing.local(bx, by)
    first, last = np.zeros(np.shape(au)), np.ones(np.shape(au))
    for a, b, half in ((au, bu, thing.width / 2 + extra), (av, bv, thing.depth / 2 + extra)):
        step = b - a
        still = np.abs(step) < 1e-9
        step = np.where(still, 1.0, step)
        p, q = (-half - a) / step, (half - a) / step
        outside = np.abs(a) > half
        first = np.maximum(first, np.where(still, np.where(outside, 2.0, 0.0), np.minimum(p, q)))
        last = np.minimum(last, np.where(still, 1.0, np.maximum(p, q)))
    return first, last


def crosses(thing, a, b, extra=0.0):
    first, last = _chord(thing, *a, *b, extra)
    return bool(last - first > 1e-6)


def inside_walls(point, walls, margin=0.0):
    if walls is None:
        return True
    left, right, back, front = walls
    return left + margin <= point[0] <= right - margin and back + margin <= point[1] <= front - margin


def way_around(start, goal, things, walls=None):
    """The shortest way to walk from start to goal without going through anything, as a list of
    points, or None if there isn't one."""
    def clear(a, b):
        for thing in things:
            # Someone who starts or ends up against a thing has to be able to leave it.
            if (a == start and thing.holds(start, CLEARANCE)) or (b == goal and thing.holds(goal, CLEARANCE)):
                if not crosses(thing, a, b, -0.02) or thing.holds(start) or thing.holds(goal):
                    continue
            if crosses(thing, a, b, CLEARANCE):
                return False
        return True

    if clear(start, goal):
        return [start, goal]
    points = [start, goal] + [c for t in things for c in t.corners(CLEARANCE + 0.01)
                              if inside_walls(c, walls, 0.02) and not any(o.holds(c, CLEARANCE) for o in things)]
    best, queue, done = {0: (0.0, None)}, [(math.dist(start, goal), 0)], set()
    while queue:
        _, i = heapq.heappop(queue)
        if i == 1:
            path = []
            while i is not None:
                path.append(points[i])
                i = best[i][1]
            return path[::-1]
        if i in done:
            continue
        done.add(i)
        for j, point in enumerate(points):
            if j in done:
                continue
            far = best[i][0] + math.dist(points[i], point)
            if far < best.get(j, (math.inf,))[0] and clear(points[i], point):
                best[j] = (far, i)
                heapq.heappush(queue, (far + math.dist(point, goal), j))
    return None


def standing_place(thing, wanted, start, things, people, walls=None):
    """Where to stand to use a thing: close to the part that is wanted, on a side with room.
    Returns a point, or None if there is nowhere."""
    ring = thing.corners(REACH)
    spots = []
    for a, b in zip(ring, ring[1:] + ring[:1]):
        count = max(2, int(math.dist(a, b) / 0.1))
        spots += [(a[0] + (b[0] - a[0]) * i / count, a[1] + (b[1] - a[1]) * i / count) for i in range(count)]
    return _best(spots, lambda p: math.dist(p, wanted) + 0.35 * math.dist(p, start), things, people, walls)


def beside(point, start, distance, things, people, walls=None):
    """Somewhere free a certain distance from a person."""
    spots = [(point[0] + distance * math.sin(a), point[1] + distance * math.cos(a))
             for a in np.radians(np.arange(0, 360, 10)).tolist()]
    return _best(spots, lambda p: math.dist(p, start), things, people, walls)


def _best(spots, cost, things, people, walls):
    free = [p for p in spots if inside_walls(p, walls, 0.05) and not any(t.holds(p, 0.1) for t in things)
            and all(math.dist(p, q) >= 0.35 for q in people)]
    return min(free, key=cost) if free else None


def _hidden_by_steam(thing, sx, sy, source_height, lx, ly, listener_height, far):
    """How much of a source a thing hides, from 0 to 1 for every moment, or None without Steam Audio."""
    if not steam.ready():
        return None
    out = np.zeros(len(sx))
    # Only ask about the moments when it could be in the way. Each place someone stands is asked about once.
    first, last = _chord(thing, lx, ly, sx, sy, 1.1 * steam.HEAD / METRES)
    lowest = np.minimum(source_height, listener_height) - steam.HEAD
    near = (last - first > 1e-6) & (lowest < thing.height) & (far > steam.HEAD / METRES)
    if not near.any():
        return out
    places = []
    for x, y, high in ((sx, sy, source_height), (lx, ly, listener_height)):
        u, v = thing.local(x, y)
        places += [u * METRES, np.broadcast_to(high, np.shape(sx)), v * METRES]
    rows, which = np.unique(np.stack(places, axis=1)[near].round(3), axis=0, return_inverse=True)
    seen = steam.seen(thing.width * METRES, thing.height, thing.depth * METRES, rows[:, :3], rows[:, 3:])
    if seen is None:
        return None
    out[near] = 1 - seen[which.reshape(-1)]
    return out


def shade(source, source_height, listener, listener_height, things, people):
    """How much of a sound is lost because something is in the way, from 0 to 1.

    source and listener are (x, y), each an array with one value for every moment, and the
    heights are the same. people is a list of (x, y, top) arrays. Going behind something
    takes a little while to have its full effect, so nothing jumps."""
    sx, sy = source
    lx, ly = listener
    far = np.hypot(sx - lx, sy - ly)
    through = np.ones(len(sx))
    for thing in things:
        for x, y in ((sx, sy), (lx, ly)):
            u, v = thing.local(x, y)
            if ((np.abs(u) <= thing.width / 2) & (np.abs(v) <= thing.depth / 2)).any():
                break  # a sound on the thing, or someone sitting on it, isn't behind it
        else:
            hidden = _hidden_by_steam(thing, sx, sy, source_height, lx, ly, listener_height, far)
            if hidden is None:      # Steam Audio isn't on this computer
                first, last = _chord(thing, lx, ly, sx, sy)
                passes = np.clip(last - first, 0, 1) * far
                at = np.clip((first + last) / 2, 0, 1)
                line = listener_height + (source_height - listener_height) * at
                hidden = np.clip(passes / 0.25, 0, 1) * np.clip((thing.height - line) / 0.2, 0, 1)
            through *= 1 - THING_SHADE * hidden
    for px, py, top in people:
        along = np.clip(((px - lx) * (sx - lx) + (py - ly) * (sy - ly)) / np.maximum(far, 1e-6) ** 2, 0, 1)
        miss = np.hypot(lx + (sx - lx) * along - px, ly + (sy - ly) * along - py)
        ends = np.minimum(np.hypot(px - lx, py - ly), np.hypot(px - sx, py - sy))
        line = listener_height + (source_height - listener_height) * along
        through *= 1 - (PERSON_SHADE * np.clip(1.5 * (1 - miss / BODY), 0, 1) * np.clip((ends - BODY) / 0.2, 0, 1)
                        * np.clip((top - line) / 0.2, 0, 1))
    return np.minimum(1 - through, MOST_SHADE)


def through_doors(listener, source, doors, width=0.4):
    """Sound from another room comes through the doorways. doors is a list of (x, y), nearest the
    listener first. Returns (dx, dy, distance): which way it comes from, and how far it has come."""
    lx, ly = listener
    sx, sy = source
    path = [(lx, ly)]
    for i, (x, y) in enumerate(doors):
        ax, ay = path[-1]
        bx, by = doors[i + 1] if i + 1 < len(doors) else (sx, sy)
        # It cuts across the doorway as near to a straight line as the opening allows.
        vx, vy = bx - ax, by - ay
        along = np.clip(((x - ax) * vx + (y - ay) * vy) / np.maximum(vx ** 2 + vy ** 2, 1e-9), 0, 1)
        ox, oy = ax + along * vx - x, ay + along * vy - y
        share = np.minimum(1, width / 2 / np.maximum(np.hypot(ox, oy), 1e-9))
        path.append((x + ox * share, y + oy * share))
    path.append((sx, sy))
    legs = [np.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(path, path[1:])]
    total = sum(legs)
    # Look a little way along the path, so the direction stays steady while walking through a door.
    left = np.minimum(0.5, total)
    x, y = lx * np.ones_like(total), ly * np.ones_like(total)
    for (ax, ay), (bx, by), leg in zip(path, path[1:], legs):
        share = np.clip(left / np.maximum(leg, 1e-9), 0, 1)
        x, y = x + (bx - ax) * share, y + (by - ay) * share
        left = np.maximum(left - leg, 0)
    return x - lx, y - ly, total
