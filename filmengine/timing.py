"""Timing checks that would otherwise mean reading the whole timeline by hand. Each returns notes for the
Mix check, as (time, words):

- walk_notes: someone stops in a doorway and then walks on, or a walk told to last as long as the talking
  couldn't be made long enough.
- mention_notes: a sound that repeats (an alarm, knocking) stops, but a line soon after still talks about it.
- count_notes: a line counts something out loud, such as three eggs, and the sound for it plays a different
  number of times around then.
- carried_notes: someone walks off while a sound they were making goes on, so it goes along with them.
- jump_notes: someone is suddenly somewhere else without walking, or the place we listen from changes while someone
  is speaking.

The film maker keeps a record of every move, line and sound as it lays out the film, and passes it here.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass

DOORWAY_STOP = (0.4, 10.0)   # seconds standing still in a doorway, between one walk and the next, worth a note
RUN_GAP = 3.0                # sounds of the same name this close together are one run, such as beeps
RUN_LEAST = 3                # how many make a run
MENTION_WINDOW = 30.0        # seconds after a run stops in which a line about it is worth a note
COUNT_BEFORE, COUNT_AFTER = 10.0, 60.0   # where to look for the sounds a line counts
NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
           "eighteen": 18, "nineteen": 19, "twenty": 20, "a dozen": 12, "one dozen": 12, "two dozen": 24}
LONG_WALK, STRETCHED = 12.0, 2.5   # a while talking walk this many seconds long, made this many times longer, drags
CARRIED = 1.0                # seconds a sound may go on after the one who makes it walks away
LEAP = 0.8                   # how far someone can get in half a second by walking or running, in film distance
PLAIN = {"edited", "loop", "sound", "sounds", "sfx", "effect", "the", "and", "with", "into", "from"}
COUNTED = re.compile(r"\b(two dozen|a dozen|one dozen|" + "|".join(n for n in NUMBERS if " " not in n)
                     + r"|\d+)\s+((?:[a-z'-]+\s+){0,2}[a-z'-]+)")


@dataclass
class Moved:
    """One move, as laid out in the film."""
    name: str            # who walked, as written
    begin: float
    end: float
    target: str          # where to
    to_a_door: bool      # the target is a door or doorway
    short: float = 0.0   # seconds a "while talking" walk ends before the talking does
    stretch: float = 1.0 # how many times longer than usual the talking made it


@dataclass
class Said:
    start: float
    end: float
    label: str           # such as "L012 Mara"
    text: str
    scene: str


@dataclass
class Heard:
    """A sound that was played, or a run of it."""
    start: float
    end: float
    name: str
    scene: str | None    # None: any scene


def _time(seconds):
    minutes, secs = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{secs:04.1f}"


def walk_notes(moves):
    notes = []
    by_person = {}
    for move in sorted(moves, key=lambda m: m.begin):
        by_person.setdefault(move.name, []).append(move)
    for name, walks in by_person.items():
        for first, then in zip(walks, walks[1:]):
            still = then.begin - first.end
            if first.to_a_door and DOORWAY_STOP[0] < still < DOORWAY_STOP[1]:
                notes.append((first.end, f"{name} stands still at {first.target} for {still:.1f} seconds, then walks on. "
                                         "Walk all the way in one move, or add while talking."))
    for move in moves:
        if move.short > 0.5:
            notes.append((move.end, f"{move.name}'s walk to {move.target} ends {move.short:.1f} seconds before the talking "
                                    "during it does, even at its slowest. Give it more steps, or fewer lines."))
        seconds = move.end - move.begin
        if seconds > LONG_WALK and move.stretch > STRETCHED:
            notes.append((move.begin, f"{move.name}'s walk to {move.target} is drawn out to {seconds:.0f} seconds, to last as "
                                      "long as the lines after it. If they arrive sooner, put them there where the walk ends."))
    return notes


def carried_notes(made, moves):
    """made: [(start, when it can no longer be heard, sound, who makes it)]."""
    notes = []
    for start, end, sound, name in made:
        leaves = [m.begin for m in moves if m.name == name and start < m.begin < end - CARRIED]
        if leaves:
            notes.append((min(leaves), f"{sound} is still going for {end - min(leaves):.1f} seconds when {name} walks away, "
                                       "so it goes along with them. Give it a length, or wait."))
    return notes


def jump_notes(where, moves, lines, cuts, scenes):
    """where: {name: [(x, y) every half second]}. cuts: when the place we listen from changes. scenes: when each begins.
    lines: Said, whose label ends with the name of who speaks."""
    notes = []
    for name, spots in where.items():
        heard = [line for line in lines if line.label.split(" ", 1)[-1] == name]
        for i in range(1, len(spots)):
            at = i * 0.5
            if math.dist(spots[i - 1], spots[i]) <= LEAP or any(m.begin - 0.5 <= at <= m.end + 0.5 for m in moves):
                continue
            since = max([s for s in scenes if s <= at + 0.5], default=0.0)
            until = min([s for s in scenes if s > at + 0.5], default=float("inf"))
            if any(since <= line.start < at for line in heard) and any(at <= line.start < until for line in heard):
                notes.append((at, f"{name} is suddenly somewhere else, without walking there."))
    for cut in cuts:
        if any(abs(cut - scene) < 1.0 for scene in scenes):
            continue
        for line in lines:
            if line.start + 0.1 < cut < line.end - 0.1:
                notes.append((cut, f"The place we listen from changes while {line.label} is speaking."))
    return notes


def _words(name):
    return [w for w in re.findall(r"[a-z]+", name.lower()) if len(w) >= 3 and w not in PLAIN]


def _mentions(text, words):
    said = re.findall(r"[a-z]+", text.lower())
    return bool(words) and all(any(w.startswith(word) for w in said) for word in words)


def runs(sounds, loops=()):
    """Sounds of the same name played again and again become one Heard from the first to the last, as do loops
    that repeat with gaps."""
    out = list(loops)
    by_name = {}
    for sound in sorted(sounds, key=lambda s: s.start):
        by_name.setdefault(sound.name, []).append(sound)
    for name, played in by_name.items():
        group = [played[0]]
        for sound in played[1:] + [None]:
            if sound is not None and sound.start - group[-1].start <= RUN_GAP and sound.scene == group[-1].scene:
                group.append(sound)
                continue
            if len(group) >= RUN_LEAST:
                out.append(Heard(group[0].start, max(s.end for s in group), name, group[0].scene))
            group = [sound]
    return out


def mention_notes(repeated, lines):
    notes = []
    for run in repeated:
        words = _words(run.name)
        for line in sorted(lines, key=lambda l: l.start):
            if run.end < line.start <= run.end + MENTION_WINDOW and run.scene in (None, line.scene) \
                    and _mentions(line.text, words):
                notes.append((run.end, f"{run.name} stops at {_time(run.end)}, but {line.label} at {_time(line.start)} "
                                       "still talks about it. Check it should have stopped already."))
                break
    return notes


def _stems(word):
    word = word.strip("'-")
    return list(dict.fromkeys(w for w in (word, word[:-1] if word.endswith("s") else "",
                                           word[:-2] if word.endswith("es") else "") if len(w) >= 3))


def count_notes(lines, sounds):
    notes, told = [], set()
    for line in lines:
        for match in COUNTED.finditer(line.text.lower()):
            number = NUMBERS[match.group(1)] if match.group(1) in NUMBERS else int(match.group(1))
            if not 2 <= number <= 60:
                continue
            near = [s for s in sounds if line.start - COUNT_BEFORE <= s.start <= line.start + COUNT_AFTER and s.scene == line.scene]
            for word in match.group(2).split():
                counts = Counter(s.name for s in near
                                 if any(stem in re.sub(r"[^a-z]", "", s.name.lower()) for stem in _stems(word)))
                if not counts:
                    continue
                if not any(c == number or c * 12 == number for c in counts.values()):
                    name, count = counts.most_common(1)[0]
                    if (name, count, word) not in told:
                        told.add((name, count, word))
                        notes.append((line.start, f"{line.label} says {match.group(1)} {word}, but {name} plays "
                                                   f"{count} time{'s' if count != 1 else ''} around then."))
                break
    return notes
