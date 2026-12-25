"""Reads a film script (plain text) into a list of events.

The script format is described for writers in "Script guide.txt". In short:

    Title: The Lighthouse
    Narrator = Ryan
    Mara = en-US-AriaNeural, rate -10%

    [ambience: rain, loop, volume 30]
    Narrator: It was a dark night.
    Mara (whisper, echo): Is anyone there?
    [sound: knock]
    [pause 2]
    [stop ambience, fade out 3]

Lines such as [place: kitchen] and [move: Mara to sink] become Cue events, which stage.py
carries out. Lines such as [do: ...] and [repeat 3] are worked out first, by expand.py.
"""

import difflib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .effects import EFFECTS
from .errors import ScriptErrors, ScriptProblem
from . import reverb
from .expand import Expander
from .openal3d import heads
from .people import ITEM_SOUNDS

# Words that change how a voice speaks. Each maps to adjustments that are
# added together: rate (percent), pitch (Hz), gain (multiplier), effects.
SPEECH_STYLES = {
    "slow": {"rate": -20},
    "very slow": {"rate": -40},
    "fast": {"rate": 20},
    "very fast": {"rate": 40},
    "high": {"pitch": 20},
    "very high": {"pitch": 40},
    "low": {"pitch": -20},
    "deep": {"pitch": -20},
    "very low": {"pitch": -35},
    "very deep": {"pitch": -35},
    "quiet": {"gain": 0.5},
    "very quiet": {"gain": 0.25},
    "soft": {"gain": 0.6},
    "loud": {"gain": 1.5},
    "very loud": {"gain": 2.0},
    "whisper": {"rate": -10, "gain": 0.6, "effects": ["whisper"]},
    "shout": {"rate": 5, "pitch": 5, "gain": 1.4, "effects": ["drive"]},
    "monster": {"rate": -15, "pitch": -45, "effects": ["monster"]},
    "child": {"pitch": 35, "rate": 5},
    "old": {"pitch": -10, "rate": -15},
    "thinking": {"gain": 0.8, "effects": ["thought"]},
    "sad": {"rate": -15, "pitch": -8, "gain": 0.8},
    "excited": {"rate": 15, "pitch": 10, "gain": 1.2},
    "nervous": {"rate": 10, "pitch": 6},
    "congested": {"rate": -5, "pitch": -4, "effects": ["congested"]},
    # Feelings are acted by local voices only. Other voices ignore them.
    "tender": {"feeling": "tender"},
    "cold": {"feeling": "cold"},
    "angry": {"feeling": "angry"},
    "furious": {"feeling": "furious"},
}

SYNONYMS = {
    "whispering": "whisper", "whispers": "whisper", "whispered": "whisper",
    "shouting": "shout", "shouts": "shout", "yell": "shout", "yelling": "shout",
    "scream": "shout", "screaming": "shout",
    "echoing": "echo", "echoes": "echo",
    "slowly": "slow", "quickly": "fast", "quick": "fast",
    "quietly": "quiet", "loudly": "loud", "softly": "soft",
    "thought": "thinking", "thinks": "thinking", "inner voice": "thinking",
    "on the phone": "telephone", "phone": "telephone",
    "on the radio": "radio",
    "phone screen reader": "phone speaker", "through the phone speaker": "phone speaker",
    "mobile speaker": "phone speaker", "from the phone": "phone speaker",
    "computer speaker": "laptop speaker", "computer speakers": "laptop speaker",
    "laptop speakers": "laptop speaker", "from the laptop": "laptop speaker",
    "distant": "far", "far away": "far", "in the distance": "far",
    "behind door": "muffled",
    "stuffy": "congested", "blocked nose": "congested", "with a cold": "congested",
    "flashback": "dream", "memory": "dream", "dreaming": "dream",
    "robotic": "robot", "ghostly": "ghost", "cavern": "cave",
    "middle": "center", "centre": "center",
    "don't wait": "nowait", "dont wait": "nowait", "no wait": "nowait",
    "with next": "nowait", "keep going": "nowait",
    "at the same time": "overlap", "together": "overlap", "same time": "overlap",
    "looping": "loop", "repeat": "loop", "loops": "loop", "play once": "once", "no loop": "once",
    "backwards": "reverse", "reversed": "reverse",
    "ducking": "duck",
    "discord": "voice chat", "on discord": "voice chat", "on teamtalk": "voice chat", "voicechat": "voice chat",
    "pa": "announcer", "stadium": "announcer", "loudspeaker": "announcer", "tannoy": "announcer",
    "through a wall": "muffled", "through the wall": "muffled",
    "through a window": "through window", "through the window": "through window",
    "under a blanket": "under blanket", "under the blanket": "under blanket", "under the covers": "under blanket",
    "facing away": "turned away", "tv": "television", "on tv": "television", "on the television": "television",
    "from the car radio": "car radio", "on the car radio": "car radio",
    "behind the door": "muffled", "behind a door": "muffled", "door": "muffled",
}

FLAGS = {"loop", "once", "nowait", "overlap", "duck", "reverse"}

# Where a sound is heard from, as an angle around the listener:
# 0 is straight ahead, 90 is the right ear, -90 the left ear, 180 behind.
POSITION_WORDS = {
    "center": 0, "ahead": 0, "front": 0, "in front": 0,
    "left": -60, "far left": -90, "right": 60, "far right": 90,
    "front left": -35, "front right": 35, "ahead left": -35, "ahead right": 35,
    "behind": 180, "behind left": -135, "behind right": 135,
    "back left": -135, "back right": 135,
}
SIZE_WORDS = {"wide": 120, "all around": 360}   # how much of the space around you a sound fills
HEIGHT_WORDS = {"above": 60, "overhead": 80, "below": -40}   # only heard in 3D
DISTANCE_WORDS = {"close": 0.6, "near": 0.6, "very close": 0.35, "nearby": 0.8}
MOVEMENTS = {
    "move left to right": "left to right", "left to right": "left to right",
    "move right to left": "right to left", "right to left": "right to left",
    "from the left": "from left", "from left": "from left",
    "from the right": "from right", "from right": "from right",
    "coming closer": "closer", "approaching": "closer", "getting closer": "closer",
    "past left to right": "past left to right", "past right to left": "past right to left",
    "past front to back": "past front to back", "past back to front": "past back to front",
    "circling": "circling", "circling around": "circling",
    "rising": "rising", "going up": "rising", "sinking": "sinking", "coming down": "sinking",
    "going away": "away", "moving away": "away", "leaving": "away", "getting further": "away",
}

# "fade in 2", "delay 1.5 seconds", "volume 40%", "volume -6 db", "gain -6",
# "rate -10%", "pitch +5hz", "pan -50", "angle 120", "distance 2",
# and for walking: "from angle 40", "from distance 2.5", "steps 6", "pace 0.55"
NUMBER_SETTINGS = re.compile(
    r"^(fade in|fade out|from angle|from distance|delay|skip|length|volume|gain|rate|speed|pitch|pan|angle|distance|steps|pace|up|size|mph|every|times|after|cut in|crossfade)\s*:?\s*"
    r"([+-]?\d+(?:\.\d+)?)\s*(%|hz|db|s|sec|secs|second|seconds)?$"
)

AUDIO_CHANNELS = {"music": "music", "ambience": "ambience", "ambient": "ambience",
                  "background": "background", "atmosphere": "ambience"}
END_AFTER = re.compile(r"^ends?\s+(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?\s+after\s+(?:the\s+)?last\s+words?$")
AT = re.compile(r"^(?:at|beside|next to)\s+(?:the\s+)?(.+)$")
SOUND_WORDS = {"sound", "sfx", "effect sound", "sound effect", "play"}
SETTINGS = {"title", "gap", "ending", "format", "cast", "scene", "note", "notes", "author", "by", "3d sound", "ears", "reverb"}


def all_option_words():
    return sorted(set(SPEECH_STYLES) | set(SYNONYMS) | FLAGS | set(POSITION_WORDS) | set(DISTANCE_WORDS) | set(HEIGHT_WORDS) | set(SIZE_WORDS)
                  | set(MOVEMENTS) | set(EFFECTS) | {"no duck"})


@dataclass
class Options:
    effects: list = field(default_factory=list)
    gain: float = 1.0
    rate: int = 0
    pitch: int = 0
    angle: float | None = None
    up: float | None = None
    size: float | None = None    # degrees of the space around the listener that it fills
    mph: float | None = None     # how fast something goes past
    every: float | None = None   # seconds for each time round, when circling; or between the starts of a repeated sound
    times: int | None = None     # how many times a sound plays, one after another
    distance: float | None = None
    movement: str | None = None
    loop: bool = False
    once: bool = False
    nowait: bool = False
    overlap: bool = False
    duck: bool | None = None
    reverse: bool = False
    fade_in: float = 0.0
    fade_out: float | None = None
    delay: float = 0.0
    after: float | None = None   # a line: seconds of quiet between the words before it and its own; below 0 cuts in
    crossfade: float | None = None   # new ambience, background or music: seconds it plays along with the old, which fades away
    end_after: float | None = None   # music: how long after the last words of the film it reaches its own end
    skip: float = 0.0
    length: float | None = None
    feeling: str | None = None
    from_angle: float | None = None
    from_distance: float | None = None
    steps: int | None = None
    pace: float | None = None
    at: str | None = None    # the name of a spot, door or character on the stage
    words: list = field(default_factory=list)   # the plain words used, so [avoid: ...] can find them

    def combined_with(self, other):
        """Cast options plus line options: numbers add up, effects stack."""
        merged = Options(**{k: getattr(other, k) for k in self.__dataclass_fields__})
        merged.effects = self.effects + other.effects
        merged.words = self.words + other.words
        merged.gain = self.gain * other.gain
        merged.rate = self.rate + other.rate
        merged.pitch = self.pitch + other.pitch
        for name in ("angle", "up", "size", "mph", "every", "distance", "movement", "feeling"):
            if getattr(other, name) is None:
                setattr(merged, name, getattr(self, name))
        if other.at is None and not other.says_where():
            merged.at = self.at
        return merged

    def played_with(self, given):
        """Like combined_with, for something that has a sound of its own: its trimming and fades are kept too,
        unless others are given."""
        merged = self.combined_with(given)
        for word in ("length", "skip", "fade_in", "fade_out"):
            if not getattr(merged, word):
                setattr(merged, word, getattr(self, word))
        return merged

    def says_where(self):
        return self.angle is not None or self.distance is not None or self.movement is not None


class OptionError(Exception):
    pass


def _apply_word(opts, word):
    word = SYNONYMS.get(word, word)
    opts.words.append(word)
    if word in SPEECH_STYLES:
        style = SPEECH_STYLES[word]
        opts.rate += style.get("rate", 0)
        opts.pitch += style.get("pitch", 0)
        opts.gain *= style.get("gain", 1.0)
        opts.effects += style.get("effects", [])
        opts.feeling = style.get("feeling", opts.feeling)
    elif word in EFFECTS:
        opts.effects.append(word)
    elif word in POSITION_WORDS:
        opts.angle = POSITION_WORDS[word]
    elif word in DISTANCE_WORDS:
        opts.distance = DISTANCE_WORDS[word]
    elif word in HEIGHT_WORDS:
        opts.up = HEIGHT_WORDS[word]
    elif word in SIZE_WORDS:
        opts.size = SIZE_WORDS[word]
    elif word in MOVEMENTS:
        opts.movement = MOVEMENTS[word]
    elif word in FLAGS:
        setattr(opts, word, True)
    elif word in ("no duck", "don't duck", "dont duck"):
        opts.duck = False
    elif word in ("normal", "none", ""):
        pass
    else:
        opts.words.pop()
        return False
    return True


def _apply_number(opts, match):
    name, value, unit = match.group(1), float(match.group(2)), match.group(3)
    if name == "gain" or unit == "db":
        opts.gain *= 10 ** (value / 20.0)  # decibels: -6 is about half as loud
    elif name == "volume":
        opts.gain *= max(value, 0) / 100.0
    elif name in ("rate", "speed"):
        opts.rate += int(value)
    elif name == "pitch":
        opts.pitch += int(value)
    elif name == "pan":
        opts.angle = math.degrees(math.asin(max(-1.0, min(1.0, value / 100.0))))
    elif name == "angle":
        opts.angle = value
    elif name == "distance":
        opts.distance = max(0.1, value)
    elif name == "size":
        opts.size = max(0.0, min(360.0, value))
    elif name == "mph":
        opts.mph = max(1.0, min(600.0, value))
    elif name == "every":
        opts.every = max(0.2, value)
    elif name == "times":
        opts.times = max(1, min(500, int(value)))
    elif name == "up":
        opts.up = max(-90.0, min(90.0, value))
    elif name == "from angle":
        opts.from_angle = value
    elif name == "from distance":
        opts.from_distance = max(0.1, value)
    elif name == "steps":
        opts.steps = max(1, min(60, int(value)))
    elif name == "pace":
        opts.pace = max(0.2, min(2.0, value))
    elif name == "fade in":
        opts.fade_in = value
    elif name == "fade out":
        opts.fade_out = value
    elif name == "delay":
        opts.delay = value
    elif name == "after":
        opts.after = max(0.0, value)
    elif name == "cut in":
        opts.after = -max(0.0, value)
    elif name == "crossfade":
        opts.crossfade = max(0.1, value)
    elif name == "skip":
        opts.skip = value
    elif name == "length":
        opts.length = value


def parse_options(text, spoken=False):
    """Parse 'whisper, echo, volume 50' into Options. Raises OptionError. spoken: they are for a line someone says."""
    opts = Options()
    pieces = re.split(r",|;|\band\b", text.lower())
    for piece in pieces:
        piece = " ".join(piece.replace("â€™", "'").split())
        if not piece:
            continue
        match = NUMBER_SETTINGS.match(piece)
        if match:
            _apply_number(opts, match)
            continue
        match = re.match(r"^(\d+)\s+times?$", piece)   # "3 times" as well as "times 3"
        if match:
            opts.times = max(1, min(500, int(match.group(1))))
            continue
        match = END_AFTER.match(piece)
        if match:
            opts.end_after = float(match.group(1))
            continue
        if _apply_word(opts, piece):
            continue
        # Allow several plain words in one piece, such as "slow whisper".
        words = piece.split()
        trial = Options()
        if len(words) > 1 and all(_apply_word(trial, w) for w in words):
            for w in words:
                _apply_word(opts, w)
            continue
        match = AT.match(piece)
        if match:
            opts.at = match.group(1)
            continue
        raise OptionError(_unknown_word_message(piece))
    if spoken and (opts.crossfade or opts.end_after is not None):
        raise OptionError('"crossfade" and "end 12 after last words" are not for a line someone says.')
    if opts.after is not None and not spoken:
        raise OptionError('"after" and "cut in" are only for a line someone says, like  Mara (after 0.3): Yes.')
    return opts


def _unknown_word_message(piece):
    setting = re.match(r"^(fade in|fade out|from angle|from distance|delay|skip|length|volume|gain|rate|speed|pitch|pan|angle|distance|steps|pace|up|size|mph|every|times|after|cut in|crossfade)\b", piece)
    if setting:
        return f'"{piece}" needs a number written in digits, like  {setting.group(1)} 2'
    words = difflib.get_close_matches(piece, all_option_words(), n=6, cutoff=0.6)
    close = list(dict.fromkeys(SYNONYMS.get(w, w) for w in words))[:3]
    message = f'I don\'t understand "{piece}".'
    if close:
        message += " Did you mean " + " or ".join(f'"{c}"' for c in close) + "?"
    else:
        message += " Script guide.txt lists all the words you can use."
    return message


# ---------------------------------------------------------------- events

@dataclass
class CastMember:
    name: str
    voice: str
    options: Options
    line_number: int


@dataclass
class Line:
    speaker: str        # the cast key (lower case)
    text: str
    options: Options
    line_number: int


@dataclass
class Sound:
    name: str
    options: Options
    line_number: int


@dataclass
class Walk:
    """Footsteps from one place to another: the name is the start of a set of step files,
    such as Foot_Wood_ShoesWalk for Foot_Wood_ShoesWalk01 to Foot_Wood_ShoesWalk25."""
    name: str
    options: Options
    line_number: int


@dataclass
class StartChannel:
    channel: str
    name: str
    options: Options
    line_number: int


@dataclass
class Stop:
    target: str          # channel name, sound name or "all"
    fade_out: float | None
    line_number: int


@dataclass
class Pause:
    seconds: float
    line_number: int


@dataclass
class Scene:
    name: str
    line_number: int


@dataclass
class Cue:
    """Something that changes the stage, such as [move: Mara to sink]. action is the word before
    the colon. words holds the named parts, such as {"to": "sink", "sound": "rain"}."""
    action: str
    name: str
    options: Options
    line_number: int
    words: dict = field(default_factory=dict)
    defining: bool = False   # in a shared file, places are only described, not entered
    sizes: dict = field(default_factory=dict)   # measurements, such as {"width": 0.9, "depth": 0.5}


@dataclass
class SideStart:
    """An action told not to wait: what follows, up to SideEnd, runs on its own clock."""
    delay: float
    line_number: int


@dataclass
class SideEnd:
    line_number: int


@dataclass
class Script:
    path: Path
    title: str
    cast: dict
    events: list
    gap: float = 0.5
    ending: float = 3.0
    formats: list = field(default_factory=lambda: ["ogg"])
    notices: list = field(default_factory=list)   # things to tell the writer that aren't mistakes
    sources: list = field(default_factory=list)   # the expand.Source of each event
    ears: str | None = None    # the head to hear the film through, or None for the one chosen on this computer
    reverb: float = 1.0        # how much of every place's reverb is used
    worth_checking: list = field(default_factory=list)   # [(line number, words)], odd things the check noticed
    avoid: dict = field(default_factory=dict)     # what not to use -> what to use instead, or ""
    groups: dict = field(default_factory=dict)    # recordings that take turns: name -> [(sound, volume or None)]


CAST_LINE = re.compile(r"^([^:=\[\]()]{1,40}?)\s*=\s*(.+)$")
DIALOGUE_LINE = re.compile(r"^([^:=\[\]()]{1,40}?)\s*(?:\(([^)]*)\))?\s*:\s*(.*)$")
SECONDS = re.compile(r"^:?\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds)?$")


def read_text(path):
    raw = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_script(path):
    path = Path(path)
    lines = read_text(path).splitlines()
    problems = []
    cast = {}

    def problem(source, message):
        problems.append(source_problem(source, message, lines))

    sources = Expander(path, read_text, problem).run(lines)

    # First pass: the cast, so we know which names are characters.
    for source in sources:
        number, text = source.number, _strip_note(source.text)
        match = CAST_LINE.match(text)
        if not match or text.startswith("["):
            continue
        name = match.group(1).strip()
        parts = match.group(2).split(",", 1)
        voice = parts[0].strip()
        try:
            options = parse_options(parts[1]) if len(parts) > 1 else Options()
        except OptionError as e:
            problem(source, f"In the voice for {name}: {e}")
            options = Options()
        if name.lower() in cast:
            problem(source, f"{name} is in the cast twice. Keep only one line for them.")
        cast[name.lower()] = CastMember(name, voice, options, number)

    script = Script(path=path, title=path.parent.name, cast=cast, events=[])

    # Second pass: everything else.
    last_line = None
    sides = 0
    for source in sources:
        number, text = source.number, _strip_note(source.text)
        while len(script.sources) < len(script.events):
            script.sources.append(previous)
        previous = source
        if source.marker:
            last_line = None
            sides += 1 if source.marker == "side start" else -1
            script.events.append(SideStart(source.delay, number) if source.marker == "side start" else SideEnd(number))
            continue
        if not text:
            last_line = None
            continue
        if CAST_LINE.match(text) and not text.startswith("["):
            last_line = None
            continue
        try:
            if text.startswith("["):
                if not text.endswith("]"):
                    raise OptionError("This line starts with [ but does not end with ]. Add a ] at the end.")
                inner = text[1:-1].strip()
                event = _parse_person(inner, number, cast) or _parse_bracket(inner, number)
                if source.file and source.called_from == number and not sides:
                    event = _only_describes(event, source)
                if isinstance(event, Cue) and event.action == "avoid":
                    script.avoid[event.name.lower()] = event.words.get("use", "")
                elif isinstance(event, Cue) and event.action == "group":
                    script.groups[event.name.lower()] = event.words["members"]
                else:
                    script.events.append(event)
                last_line = None
                continue

            match = DIALOGUE_LINE.match(text)
            if match:
                name, mods, words = match.group(1).strip(), match.group(2), match.group(3).strip()
                key = name.lower()
                if key not in cast and key in SETTINGS and not mods:
                    _apply_setting(script, key, words, number)
                    last_line = None
                    continue
                if key not in cast:
                    raise OptionError(_unknown_speaker_message(name, cast))
                if not words:
                    raise OptionError(f"{name} has nothing to say on this line. Put the words after the colon.")
                if source.file and source.called_from == number:
                    raise OptionError("A shared file can't have spoken lines, except inside an  [action: ...]")
                options = parse_options(mods, spoken=True) if mods else Options()
                last_line = Line(key, words, options, number)
                script.events.append(last_line)
                continue

            if last_line is not None:
                # A line straight after dialogue continues what was being said.
                last_line.text += " " + text
                continue
            raise OptionError(
                "I don't know who says this. Start the line with a character's name and a colon, "
                "like  Narrator: Once upon a time.  Sounds and music go in square brackets, like  [sound: knock]."
            )
        except OptionError as e:
            problem(source, str(e))

    while len(script.sources) < len(script.events):
        script.sources.append(previous)
    for event, source in zip(script.events, script.sources):
        _check_avoided(script, event, source, problem)

    if not cast:
        problems.append(ScriptProblem(0, "", "The script has no cast. Add a line such as  Narrator = Ryan  to choose a voice."))
    elif not any(isinstance(e, Line) for e in script.events) and not problems:
        problems.append(ScriptProblem(0, "", "Nobody says anything yet. Add a line such as  Narrator: Hello."))

    if problems:
        raise ScriptErrors(sorted(problems, key=lambda p: p.line_number))
    return script


def source_problem(source, message, lines=None):
    """A ScriptProblem that says which file it is in, when it isn't the script itself."""
    if source.file:
        return ScriptProblem(source.number, source.text, f"In {source.file}, line {source.file_line}: {message}")
    text = lines[source.number - 1] if lines else ""
    return ScriptProblem(source.number, text, message)


def _only_describes(event, source):
    """A shared file sets things up. It can't make anything happen except inside its actions."""
    if isinstance(event, Cue) and event.action in ("place", "walls", "object", "area", "spot", "door", "emitter", "item", "feet", "avoid",
                                                  "reverb", "group"):
        event.defining = True
        return event
    raise OptionError("A shared file can only describe things: the cast, places, walls, objects, spots, doors, emitters, items, feet, reverb, groups, "
                      "values, avoid and actions. Put this inside an  [action: ...]  or in the script.")


def _avoided(name, rules):
    name = Path(name).stem.lower() if Path(name).suffix.lower() in (".wav", ".mp3", ".ogg", ".flac") else Path(name).name.lower()
    for rule in rules:
        if name == rule or (rule.endswith("*") and name.startswith(rule[:-1])):
            return rule
    return None


def _check_avoided(script, event, source, problem):
    if not script.avoid:
        return
    used = []
    if isinstance(event, (Sound, StartChannel, Walk)):
        used.append(event.name)
    if isinstance(event, Cue):
        used += [event.words[w] for w in ("sound", "opens", "closes", "floor", *ITEM_SOUNDS) if w in event.words]
        if event.action == "move":
            used.append(event.words.get("with", ""))
        if event.action == "feet":
            used.append(event.words.get("set", ""))
    used = [member for name in used for member in [name] + [m for m, _ in script.groups.get(name.lower(), [])]]
    options = getattr(event, "options", None)
    used += options.words if options else []
    if isinstance(event, Line):
        used += script.cast[event.speaker].options.words
    for name in dict.fromkeys(used):
        rule = _avoided(name, script.avoid)
        if rule:
            instead = script.avoid[rule]
            problem(source, f'The script says to avoid "{name}".' + (f" Use {instead} instead." if instead else ""))


def _strip_note(raw):
    text = raw.strip()
    if text.startswith("#") or text.startswith("//"):
        return ""
    return text


def _unknown_speaker_message(name, cast):
    names = [c.name for c in cast.values()]
    close = difflib.get_close_matches(name.lower(), list(cast), n=1, cutoff=0.6)
    message = f'"{name}" is not in the cast.'
    if close:
        return message + f" Did you mean {cast[close[0]].name}?"
    if names:
        message += " The cast is: " + ", ".join(names) + "."
    return message + f" To add them, write a line such as  {name} = Jenny"


def _apply_setting(script, key, value, number):
    if key == "title":
        script.title = value or script.title
    elif key in ("gap", "ending"):
        match = SECONDS.match(value)
        if not match:
            raise OptionError(f"{key.title()} should be a number of seconds, like  {key.title()}: 0.5")
        setattr(script, key, float(match.group(1)))
    elif key == "3d sound":
        if value.lower() not in ("on", "yes", "off", "no"):
            raise OptionError("3D sound is always on now, so this line isn't needed. You can take it out.")
        if value.lower() in ("off", "no"):  # older scripts may still have this line
            script.notices.append("This script says 3D sound: off, but the old sound has been retired, so the film is made in "
                                  "3D. You can take that line out.")
    elif key == "ears":
        script.ears = _known_head(value)
    elif key == "reverb":
        match = re.match(r"^(\d+(?:\.\d+)?)\s*%?$", value)
        if value.lower() in ("off", "no", "none"):
            script.reverb = 0.0
        elif match:
            script.reverb = min(300.0, float(match.group(1))) / 100
        elif value.lower() not in ("on", "yes"):
            raise OptionError("Reverb can be on, off, or a number, like  Reverb: 50  for half as much in every place. To give "
                              "a place reverb, write a line such as  [reverb: hallway]  after the place.")
    elif key == "format":
        words = re.split(r"[\s,]+|\band\b", value.lower().replace(".", " "))
        formats = [w for w in words if w]
        if "all" in formats:
            formats = ["mp3", "ogg", "wav"]
        if not formats or any(f not in ("mp3", "ogg", "wav") for f in formats):
            raise OptionError("Format can be mp3, ogg, wav, or all. You can list more than one, like  Format: mp3, ogg")
        script.formats = list(dict.fromkeys(formats))
    elif key == "scene":
        script.events.append(Scene(value, number))
    # cast, note, author: headings or information only.


def _known_head(name):
    head = name.strip().lower()
    if head not in heads():
        raise OptionError(f'I don\'t know the ears "{name.strip()}". You can use: ' + ", ".join(heads()) + ".")
    return head


def _parse_reverb(parts, number):
    """[reverb: hallway, heavy, amount 40]"""
    name = re.sub(r"^(?:a|an|the)\s+", "", parts[0].lower())
    if name in ("off", "none", "no"):
        return Cue("reverb", "off", Options(), number, {"room": None})
    if name not in reverb.ROOMS and name != reverb.REAL:
        close = difflib.get_close_matches(name, list(reverb.ROOMS) + [reverb.REAL], n=1, cutoff=0.6)
        raise OptionError(f'I don\'t know the reverb "{parts[0]}". ' + (f"Did you mean {close[0]}? " if close else "")
                          + "You can use: " + ", ".join(reverb.ROOMS) + ", real, or off.")
    words, numbers = [], {}
    for part in parts[1:]:
        match = re.match(r"^(amount|decay|brightness|size)\s+(\d+(?:\.\d+)?)\s*(?:%|seconds?|metres?|meters?)?$", part.lower())
        if match:
            numbers[match.group(1)] = float(match.group(2))
        elif part.lower() in reverb.WORDS:
            words.append(part.lower())
        elif part:
            raise OptionError(f'I don\'t understand "{part}" for a reverb. You can use light, heavy, dull or bright, and '
                              "amount, decay, brightness or size with a number, like  [reverb: hallway, amount 30, decay 0.7]")
    return Cue("reverb", name, Options(), number, {"room": reverb.describe(name, words, numbers)})


def _parse_bracket(inner, number):
    lower = inner.lower()

    # [pause 2]  [pause: 2 seconds]  [silence 1]  [wait 3]
    for word in ("pause", "silence", "wait"):
        if lower.startswith(word):
            rest = lower[len(word):].strip()
            match = SECONDS.match(rest)
            if not rest:
                return Pause(1.0, number)
            if not match:
                raise OptionError(f"Write the pause as a number of seconds, like  [{word} 2]")
            return Pause(float(match.group(1)), number)

    # [stop music]  [stop all, fade out 3]  [stop rain]
    if lower.startswith("stop"):
        parts = [p.strip() for p in lower[4:].lstrip(" :").split(",")]
        target = parts[0] or "all"
        if target in ("everything", "all sounds", "all music"):
            target = "all"
        target = AUDIO_CHANNELS.get(target, target)
        fade = None
        if len(parts) > 1:
            opts = parse_options(",".join(parts[1:]))
            fade = opts.fade_out
        return Stop(target, fade, number)

    # [scene: The Cave]
    if lower.startswith("scene"):
        return Scene(inner[5:].lstrip(" :"), number)

    match = CUE.match(inner)
    if match:
        return _parse_cue(match.group(1).lower(), match.group(2), number)

    if ":" not in inner:
        raise OptionError(
            "I don't understand this. Square brackets can hold  [sound: name],  [music: name],  "
            "[ambience: name],  [walk: name],  [pause 2],  [stop music],  or a stage line such as  "
            "[place: kitchen]  or  [move: Mara to sink]."
        )
    kind, rest = inner.split(":", 1)
    kind = kind.strip().lower()
    parts = rest.split(",", 1)
    name = parts[0].strip()
    if not name:
        raise OptionError(f"Put the name of a sound after  {kind}:")
    options = parse_options(parts[1]) if len(parts) > 1 else Options()
    if options.end_after is not None:
        if AUDIO_CHANNELS.get(kind) != "music":
            raise OptionError("Only music can end after the last words, like  [music: name, end 12 after last words]")
        if options.skip or options.length or options.loop or options.reverse:
            raise OptionError("Music that ends after the last words works out for itself where to start, so leave out skip, length, loop and reverse.")
        options.once = True
    if options.crossfade and kind not in AUDIO_CHANNELS:
        raise OptionError("Only ambience, background and music can crossfade, like  [ambience: rain, crossfade 4]")

    if kind in ("walk", "walking", "steps", "footsteps"):
        if options.loop:
            raise OptionError("A walk can't loop. Use steps to say how many footsteps, like  steps 8")
        return Walk(name, options, number)
    if kind in SOUND_WORDS:
        if options.loop:
            # A looping sound keeps going like music, until [stop name].
            return StartChannel(Path(name).stem.lower(), name, options, number)
        return Sound(name, options, number)
    if kind in AUDIO_CHANNELS:
        # Music and ambience repeat until stopped, unless the script says "once".
        options.loop = not options.once
        return StartChannel(AUDIO_CHANNELS[kind], name, options, number)
    raise OptionError(
        f'I don\'t know "{kind}". Use sound, walk, music, ambience or background before the colon.'
    )


# ---------------------------------------------------------------- the stage

CUE = re.compile(r"^(place|walls|object|area|pose|face|spot|door|emitter|item|feet|put|move|start|listener|follow|open|close|avoid|reverb|ears|group)\b\s*:?\s*(.*)$",
                 re.IGNORECASE)
CLAUSE = re.compile(r"^(to|at|from|near|sound|floor|opens|closes|with|use|lift|set down|give|sip|pour|like|holds)\s+(?:the\s+)?(.+)$", re.IGNORECASE)
GROUP_MEMBER = re.compile(r"^(.+?)(?:\s+volume\s+(\d+(?:\.\d+)?)\s*%?)?$", re.IGNORECASE)
# Which named parts each cue takes.
CUE_WORDS = {
    "place": {"from", "near", "floor"}, "spot": set(), "door": {"to", "opens", "closes"},
    "emitter": {"sound", "at"}, "item": {"at", "with", "like", "holds", *ITEM_SOUNDS},
    "feet": set(), "put": {"at", "to"}, "move": {"to", "at", "with"},
    "walls": set(), "object": set(), "area": {"floor"}, "pose": set(), "face": {"to", "at"},
    "start": set(), "listener": set(), "follow": set(), "open": set(), "close": set(), "avoid": {"use"},
}
# Measurements that go with each cue. ahead, back, left and right say how far from the middle of the place.
ASIDE = ("left", "right", "ahead", "front", "back")
MEASURE = re.compile(r"^(width|depth|height|turned|left|right|ahead|front|back)\s+([+-]?\d+(?:\.\d+)?)$")
CUE_SIZES = {
    "place": ASIDE, "spot": ASIDE + ("height",), "door": ASIDE + ("width",), "walls": ASIDE, "put": ASIDE, "move": ASIDE,
    "object": ASIDE + ("width", "depth", "height", "turned"), "emitter": ASIDE, "area": ASIDE + ("width", "depth", "turned"),
}
# Walking together: [move: Mara to sofa, Keeper on the left]. Each companion keeps this angle and distance from
# the one who leads, measured from the way the leader is facing.
FORMATION = re.compile(r"^(?P<who>[^,]+?)\s+(?P<where>beside left|beside right|on (?:the|her|his|their) left|"
                       r"on (?:the|her|his|their) right|behind left|behind right|behind|following|in front|ahead)$", re.IGNORECASE)
FORMATIONS = {"left": (-40.0, 0.75), "right": (40.0, 0.75), "behind left": (-150.0, 1.2), "behind right": (150.0, 1.2),
              "behind": (180.0, 1.2), "following": (180.0, 1.2), "in front": (0.0, 1.2), "ahead": (0.0, 1.2)}
TALKING = ("while talking", "talking", "while they talk")
POSES = {"stand":"standing", "standing": "standing", "sit": "sitting", "sitting": "sitting", "lie": "lying",
         "lying": "lying", "lying down": "lying"}
KINDS = {"seat": "seat", "chair": "seat", "bed": "bed", "solid": "solid"}
# What a person can do, in [Mara: pick up mug]. Each is a pattern and what it means, tried in this order.
THE = r"(?:(?:the|their|his|her|a)\s+)?"
DEEDS = [(re.compile(rf"^{pattern}$", re.IGNORECASE), meaning) for pattern, meaning in (
    (r"(?:fall|go)(?:\s+back)?(?:\s+to)?\s+(?:asleep|sleep)", "sleep"),
    (r"wake(?:\s+up)?", "wake"),
    (rf"(?:walk|go|move)(?:\s+over|\s+back)?\s+(?:to|into)\s+{THE}(?P<to>.+)", "walk"),
    (rf"run(?:\s+over|\s+back)?\s+(?:to|into)\s+{THE}(?P<to>.+)", "run"),
    (rf"(?:sit|lie)(?:\s+down)?\s+(?:on|in|at)\s+{THE}(?P<to>.+)", "walk"),
    (r"(?P<pose>sit|stand|lie)(?:\s+(?:down|up))?", "pose"),
    (rf"(?:face|turn\s+to|look\s+at)\s+{THE}(?P<to>.+)", "face"),
    (rf"(?P<door>open|close)\s+{THE}(?P<what>.+)", "door"),
    (rf"(?:pick\s+up|take|grab)\s+{THE}(?P<what>.+)", "pick up"),
    (rf"(?:put|set)\s+(?:down\s+)?{THE}(?P<what>.+?)(?:\s+down)?\s+(?:on|in|at)\s+{THE}(?P<to>.+)", "put down"),
    (rf"(?:put|set)\s+down\s+{THE}(?P<what>.+)", "put down"),
    (rf"(?:put|set)\s+{THE}(?P<what>.+?)\s+down", "put down"),
    (rf"(?:give|hand)\s+{THE}(?P<what>.+?)\s+to\s+(?P<to>.+)", "give"),
    (rf"(?:finish|drink\s+up)\s+{THE}(?P<what>.+)", "finish"),
    (rf"(?:drink|sip)(?:\s+from)?\s+{THE}(?P<what>.+)", "drink"),
    (rf"fill\s+{THE}(?P<what>.+?)\s+with\s+(?P<with>.+)", "fill"),
    (rf"empty\s+{THE}(?P<what>.+)", "empty"),
    (rf"use\s+{THE}(?P<what>.+)", "use"),
)]
DEED_EXAMPLES = ["walk to sink", "run to front door", "sit on couch", "lie on bed", "sit", "stand", "lie down", "face window",
                 "open front door", "close front door", "pick up mug", "put mug on table", "put down mug", "give mug to Keeper",
                 "fill mug with coffee", "drink from mug", "finish mug", "empty mug", "use stove", "fall asleep", "wake up"]
CUE_EXAMPLES = {
    "place": "[place: Kitchen]", "walls": "[walls: left 1.5, right 1.5, ahead 1.2, back 1.5]",
    "object": "[object: table, right 0.5, back 0.8, width 0.9, depth 0.5, height 0.75]",
    "area": "[area: rug, ahead 0.5, width 1.2, depth 0.8, floor Foot_Carpet_ShoesWalk]",
    "pose": "[pose: Mara, sitting]", "face": "[face: Mara to Keeper]", "spot": "[spot: sink, angle -30, distance 0.9]",
    "door": "[door: front door, to porch, angle 35, distance 3]",
    "emitter": "[emitter: fridge, sound fridge-hum, angle -50, distance 1.4]", "feet": "[feet: Mara, Foot_Wood_BareWalk]",
    "item": "[item: mug, at table, lift cup-lift, set down cup-down, sip cup-sip, holds coffee]",
    "put": "[put: Mara at sink]", "move": "[move: Mara to sink]", "start": "[start: fridge]",
    "listener": "[listener: at sink]", "follow": "[follow: Mara] or [follow: Mara, closely]", "open": "[open: front door]",
    "close": "[close: front door]", "avoid": "[avoid: door-slam, use door-close]",
    "reverb": "[reverb: hallway, amount 30, decay 0.7, brightness 50, size 5]", "ears": "[ears: studio]",
    "group": "[group: mugs, mug-down-1, mug-down-2 volume 60]",
}


def _parse_person(inner, number, cast):
    """[Mara: pick up mug], or None if the line doesn't start with someone in the cast."""
    name, colon, rest = inner.partition(":")
    key = " ".join(name.lower().split())
    if not colon or key not in cast or key in SOUND_WORDS or key in AUDIO_CHANNELS or CUE.match(key):
        return None
    name, (deed, _, more) = cast[key].name, rest.strip().partition(",")
    deed, more = " ".join(deed.split()), more.strip()
    match, verb = next(((p.match(deed), meaning) for p, meaning in DEEDS if p.match(deed)), (None, None))
    if not match:
        close = difflib.get_close_matches(deed.lower(), DEED_EXAMPLES, n=1, cutoff=0.6)
        raise OptionError(f'I don\'t know how {name} can "{deed}". ' + (f"Did you mean something like  {close[0]}?  " if close else "")
                          + "People can: " + ", ".join(DEED_EXAMPLES) + f". If {name} says it, leave out the brackets.")
    found = {k: v for k, v in match.groupdict().items() if v}
    tail = f", {more}" if more else ""
    if verb in ("walk", "run"):
        hurry = ", pace 0.3" if verb == "run" and "pace" not in more else ""
        return _parse_cue("move", f"{name} to {found['to']}{tail}{hurry}", number)
    if verb == "face":
        return _parse_cue("face", f"{name}, ahead" if found["to"].lower() == "ahead" else f"{name} to {found['to']}{tail}", number)
    if verb == "pose":
        return _parse_cue("pose", f"{name}, {found['pose']}{tail}", number)
    if verb == "door":
        cue = _parse_cue(found["door"].lower(), f"{found['what']}{tail}", number)
        cue.words["by"] = name
        return cue
    parts = [p.strip() for p in more.split(",") if p.strip()]
    sounds = [p for p in parts if re.match(r"^sound\s+\S", p, re.IGNORECASE)]
    options = parse_options(",".join(p for p in parts if p not in sounds))
    if options.loop or options.at or options.says_where():
        raise OptionError(f"This can't loop or have a place of its own. It should look like  [{name}: {deed}]")
    if sounds:
        found["sound"] = sounds[0][5:].strip()
    return Cue("act", name, options, number, {"verb": verb, "deed": deed, **found})


def _parse_cue(action, rest, number):
    example = CUE_EXAMPLES[action]
    parts = [p.strip() for p in rest.split(",")]
    if action == "walls":
        parts.insert(0, "walls")
    name, words, others, always, sizes = parts[0], {}, [], False, {}
    if action in ("put", "move", "face", "listener", "start", "follow"):
        # "Mara to the sink" or "at sink"
        match = re.match(r"^(.*?)\s*\b(?:to|at)\s+(?:the\s+)?(.+)$", name, re.IGNORECASE)
        if action in ("put", "move", "face") and match and match.group(1):
            name, words["to"] = match.group(1), match.group(2)
        elif action == "listener" and match and not match.group(1):
            name = match.group(2)
    if not name:
        raise OptionError(f"There is something missing here. It should look like  {example}")
    if action == "ears":
        return Cue(action, _known_head(rest), Options(), number)
    if action == "reverb":
        return _parse_reverb(parts, number)
    if action == "group":
        members = [GROUP_MEMBER.match(part) for part in parts[1:] if part]
        if len(members) < 2:
            raise OptionError(f"Give the group a name and at least two sounds, like  {example}")
        return Cue(action, name, Options(), number, {"members": [
            (m.group(1), float(m.group(2)) / 100 if m.group(2) else None) for m in members]})
    if action in ("place", "object", "area", "spot", "door", "emitter", "item") and (re.search(r"[{}=:()]|\band\b", name, re.IGNORECASE)):
        raise OptionError(f'"{name}" can\'t be used as a name. Leave out the word "and" and any symbols.')
    if action == "feet":
        if len(parts) != 2 or not parts[1]:
            raise OptionError(f"Give the character and their set of footsteps, like  {example}")
        return Cue(action, name, Options(), number, {"set": parts[1]})
    if action == "pose":
        if len(parts) != 2 or parts[1].lower() not in POSES:
            raise OptionError(f"Say whether they are standing, sitting or lying, like  {example}")
        return Cue(action, name, Options(), number, {"pose": POSES[parts[1].lower()]})
    for part in parts[1:]:
        measure = MEASURE.match(part.lower())
        if measure and measure.group(1) in CUE_SIZES.get(action, ()):
            sizes[measure.group(1)] = float(measure.group(2))
            continue
        if action == "object" and part.lower() in KINDS:
            words["kind"] = KINDS[part.lower()]
            continue
        if action == "follow" and part.lower() in ("closely", "close", "through their ears"):
            words["closely"] = "yes"
            continue
        if action == "move" and " ".join(part.lower().split()) in TALKING:
            words["talking"] = "yes"
            continue
        formation = FORMATION.match(" ".join(part.split())) if action == "move" else None
        if formation and not NUMBER_SETTINGS.match(part.lower()):
            where = re.sub(r"^(?:beside|on (?:the|her|his|their)) ", "", formation.group("where").lower())
            words.setdefault("company", []).append((formation.group("who"), *FORMATIONS[where]))
            continue
        if action == "face" and part.lower() in ("ahead", "forward", "straight ahead"):
            part = "angle 0"
        if action == "avoid":
            part = re.sub(r"\s+instead$", "", part, flags=re.IGNORECASE)
        match = CLAUSE.match(part)
        if part.lower() in ("always on", "always") and action == "emitter":
            always = True
        elif part.lower() == "empty" and action == "item":
            words["holds"] = ""
        elif part.lower() in ("open", "closed") and action == "door":
            words["state"] = part.lower()
        elif match and not NUMBER_SETTINGS.match(part.lower()) and match.group(1).lower() in CUE_WORDS[action]:
            words[match.group(1).lower()] = match.group(2)
        elif part:
            others.append(part)
    if "at" in words and action in ("put", "move", "face"):
        words["to"] = words.pop("at")
    options = parse_options(",".join(others)) if others else Options()
    if options.at:
        raise OptionError(f'"at {options.at}" doesn\'t belong here. It should look like  {example}')
    if options.loop and action != "emitter":
        raise OptionError(f"This can't loop. It should look like  {example}")
    if "near" in words:
        words["from"] = words.pop("near")
    if action == "walls":
        sizes["ahead"] = sizes.get("ahead", sizes.pop("front", None))
        if others or any(sizes.get(side) is None for side in ("left", "right", "ahead", "back")):
            raise OptionError(f"Say how far away all four walls are, like  {example}")
    elif any(side in sizes for side in ASIDE):
        if options.angle is not None or options.distance is not None:
            raise OptionError("Give either an angle and distance, or how far left, right, ahead and back. Not both.")
        x = sizes.get("right", 0) - sizes.get("left", 0)
        y = sizes.get("ahead", 0) + sizes.get("front", 0) - sizes.get("back", 0)
        options.angle, options.distance = math.degrees(math.atan2(x, y)), math.hypot(x, y)
    if action == "face" and "to" not in words and options.angle is None:
        raise OptionError(f"Say what they face, like  {example}  or  [face: {name}, angle 90]  or  [face: {name}, ahead]")
    if action == "move" and "to" in words and (options.angle is not None or options.distance is not None):
        raise OptionError("Give either a spot or an angle and distance, not both.")
    if action == "move" and "talking" in words:
        options.nowait = True   # the talking goes on while they walk
    if always:
        words["always"] = "yes"
    return Cue(action, name, options, number, words, sizes=sizes)
