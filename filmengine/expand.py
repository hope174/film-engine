"""The parts of the script language that work on whole lines, before anything else is read.

    [use: house]                     bring in the lines of house.txt
    [map: house]                     bring in the rooms of a map, see maps.py
    [set: far away = distance 3.5]   name a value, used later as {far away}
    [repeat 3] ... [end]             do some lines several times
    [action: serve, what] ... [end]  name some lines, with words to fill in
    [do: serve, what = plate, 2 times, nowait]

expand() turns a script into a flat list of Source lines. Each remembers where it was
written, so a mistake is reported on the right line.
"""

import difflib
import re
from dataclasses import dataclass, replace
from pathlib import Path

from .maps import compile_map
from .paths import FILMS_DIR

MOST_LINES = 20000
MOST_DEPTH = 20
COMMAND = re.compile(r"^\[\s*(use|map|set|repeat|action|do|end)\b\s*:?\s*(.*?)\s*\]$", re.IGNORECASE)
TIMES = re.compile(r"^(?:repeat\s+)?(\d+)(?:\s*(?:times|time|x))?$")
DELAY = re.compile(r"^delay\s*:?\s*(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?$")
HOLE = re.compile(r"\{([^{}]*)\}")


@dataclass
class Source:
    text: str
    number: int             # the line in the script this is written on, or the [use: ...] line
    called_from: int        # the line in the script that made this happen
    file: str = ""          # the shared file it is in, or "" for the script itself
    file_line: int = 0
    marker: str = ""        # "side start" and "side end" go around actions that run by themselves
    delay: float = 0.0
    turn: int = 0           # which repeat this is, so footsteps differ each time


@dataclass
class Action:
    name: str
    holes: list
    body: list


def use_folders(script_path):
    """Where shared files are looked for: beside the film, beside its series, then the films folder."""
    film = Path(script_path).resolve().parent
    return [film, film.parent, FILMS_DIR / "film notes", FILMS_DIR]


def find_shared(name, script_path):
    if re.search(r'[<>:"|?*]|\.\.', name) or Path(name).is_absolute():
        return None
    for folder in use_folders(script_path):
        for path in (folder / name, folder / f"{name}.txt"):
            if path.is_file():
                return path
    return None


def _plain(text):
    return " ".join(text.lower().split())


class Expander:
    def __init__(self, script_path, read_text, problem):
        self.script_path = script_path
        self.read_text = read_text
        self.problem = problem      # problem(source, message)
        self.actions = {}
        self.out = []
        self.used = set()
        self.plans = []             # the maps.Plan of every map that was brought in
        self.full = False

    def run(self, lines):
        sources = [Source(text, i, i) for i, text in enumerate(lines, 1)]
        self._lines(sources, {}, 0)
        return self.out

    def _emit(self, source):
        if len(self.out) >= MOST_LINES:
            if not self.full:
                self.full = True
                self.problem(source, "This makes the script far too long. Check the repeats and actions around it.")
            return
        self.out.append(source)

    def _lines(self, sources, values, depth):
        i = 0
        while i < len(sources) and not self.full:
            source = sources[i]
            i += 1
            text = source.text.strip()
            match = COMMAND.match(text)
            if not match:
                self._emit(replace(source, text=self._fill(source, values)))
                continue
            command, rest = match.group(1).lower(), match.group(2)
            if command in ("action", "repeat"):
                body, i = self._block(sources, i, source, command)
                if body is None:
                    return
                if command == "action":
                    self._define(source, rest, body)
                    continue
                count = TIMES.match(_plain(self._fill(replace(source, text=rest), values)))
                if not count:
                    self.problem(source, "Say how many times in digits, like  [repeat 3]")
                    continue
                for turn in range(int(count.group(1))):
                    if self.full:
                        return
                    self._lines([replace(s, turn=s.turn * 100 + turn) for s in body], values, depth)
            elif command == "end":
                self.problem(source, "There is no [action: ...] or [repeat ...] above for this [end] to finish.")
            elif command == "set":
                name, equals, value = rest.partition("=")
                if not equals or not name.strip() or not value.strip():
                    self.problem(source, "Give a name and a value, like  [set: far away = distance 3.5]")
                else:
                    values[_plain(name)] = self._fill(replace(source, text=value.strip()), values)
            elif command == "use":
                self._use(source, rest, values, depth)
            elif command == "map":
                self._map(source, self._fill(replace(source, text=rest), values), values, depth)
            elif command == "do":
                self._do(source, self._fill(replace(source, text=rest), values), values, depth)

    def _block(self, sources, i, opening, command):
        depth, start = 1, i
        while i < len(sources):
            match = COMMAND.match(sources[i].text.strip())
            word = match.group(1).lower() if match else ""
            if word in ("action", "repeat"):
                depth += 1
            elif word == "end":
                depth -= 1
                if depth == 0:
                    return sources[start:i], i + 1
            i += 1
        self.problem(opening, f"This {command} never finishes. Put  [end]  on its own line after its last line.")
        return None, i

    def _fill(self, source, values):
        """Put values in for {names}. In spoken words, braces that aren't a known name are left alone."""
        in_brackets = source.text.strip().startswith("[") or not source.text.strip()

        def value(match):
            name = _plain(match.group(1))
            if name in values:
                return values[name]
            if in_brackets:
                close = difflib.get_close_matches(name, list(values), n=1, cutoff=0.5)
                self.problem(source, f"Nothing called {match.group(0)} has been set."
                             + (f" Did you mean {{{close[0]}}}?" if close else ""))
            return match.group(0)

        if source.text.strip().startswith(("#", "//")):
            return source.text
        return HOLE.sub(value, source.text)

    def _define(self, source, rest, body):
        parts = [p.strip() for p in rest.split(",")]
        if not parts[0]:
            self.problem(source, "Give the action a name, like  [action: crack egg]")
            return
        if any(not p or "=" in p for p in parts[1:]):
            self.problem(source, "After the action's name, list just the words to fill in, like  [action: serve, what, where]")
            return
        if _plain(parts[0]) in self.actions:
            self.problem(source, f"There is already an action called {parts[0]}.")
            return
        self.actions[_plain(parts[0])] = Action(parts[0], [_plain(p) for p in parts[1:]], body)

    def _use(self, source, name, values, depth):
        path = find_shared(name.strip(), self.script_path) if name.strip() else None
        if path is None:
            self.problem(source, f'I can\'t find a file called "{name}". Put {name or "it"}.txt beside the script, '
                         "or in the films folder.")
            return
        if path in self.used:
            return
        if path.resolve() == Path(self.script_path).resolve():
            self.problem(source, "A script can't use itself.")
            return
        self.used.add(path)
        lines = self.read_text(path).splitlines()
        self._lines([Source(text, source.number, source.called_from, path.name, i)
                     for i, text in enumerate(lines, 1)], values, depth + 1)
        self._emit(Source("", source.number, source.called_from))  # nothing runs on from the file's last line

    def _map(self, source, name, values, depth):
        name = name.strip()
        path = (find_shared(f"{name} map", self.script_path) or find_shared(name, self.script_path)) if name else None
        if path is None:
            self.problem(source, f'I can\'t find a map called "{name}". Put {name or "it"}.txt beside the script, '
                         "or in the films folder.")
            return
        if path in self.used:
            return
        self.used.add(path)

        def written(number, text):
            return Source(text, source.number, source.called_from, path.name, number)

        lines, plan = compile_map(self.read_text(path).splitlines(),
                                  lambda number, message: self.problem(written(number, ""), message))
        self.plans.append(plan)
        self._lines([written(number, text) for number, text in lines], values, depth + 1)

    def _do(self, source, rest, values, depth):
        parts = [p.strip() for p in rest.split(",")]
        action = self.actions.get(_plain(parts[0]))
        if action is None:
            close = difflib.get_close_matches(_plain(parts[0]), list(self.actions), n=1, cutoff=0.5)
            message = f'There is no action called "{parts[0]}" above this line.'
            if close:
                message += f" Did you mean {self.actions[close[0]].name}?"
            self.problem(source, message)
            return
        if depth >= MOST_DEPTH:
            self.problem(source, f"The action {action.name} keeps starting itself.")
            return
        given, times, nowait, delay = {}, 1, False, 0.0
        for part in parts[1:]:
            name, equals, value = part.partition("=")
            plain = _plain(part)
            if equals:
                if _plain(name) not in action.holes:
                    self.problem(source, f'The action {action.name} has nothing called "{name.strip()}" to fill in.')
                    return
                given[_plain(name)] = value.strip()
            elif TIMES.match(plain):
                times = int(TIMES.match(plain).group(1))
            elif plain in ("nowait", "no wait", "don't wait"):
                nowait = True
            elif DELAY.match(plain):
                delay = float(DELAY.match(plain).group(1))
            else:
                self.problem(source, f'I don\'t understand "{part}" here. After an action you can put  6 times,  nowait,  '
                             "delay 2,  or a word to fill in, like  what = plate")
                return
        missing = [h for h in action.holes if h not in given]
        if missing:
            self.problem(source, f"The action {action.name} also needs: " + ", ".join(missing)
                         + f". For example  [do: {action.name}, {missing[0]} = ...]")
            return
        if nowait:
            self._emit(replace(source, text="", marker="side start", delay=delay))
        elif delay:
            self._emit(replace(source, text=f"[pause {delay}]"))
        for turn in range(times):
            if self.full:
                return
            body = [replace(s, called_from=source.called_from, turn=source.turn * 100 + turn) for s in action.body]
            self._lines(body, {**values, **given}, depth + 1)
            self._emit(replace(source, text=""))
        if nowait:
            self._emit(replace(source, text="", marker="side end"))
