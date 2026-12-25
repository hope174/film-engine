"""A private list of rules that check goes through, so nobody has to remember them: "Rules to check.txt".

    # Lines starting with # are notes.
    Never say: gosh, darn*
    Never play: door-slam*, *creak*
    Never use: echo, whisper
    Never cast: Narrator
    Always cast: Mara = Jenny, soft
    Not twice within 20 seconds: mug-down*, cloth*

A star means any ending, or any beginning. It is looked for beside the film, beside its series, and in the film notes.
Whatever breaks a rule is listed as worth checking, not as a mistake, since a film may do it on purpose.
"""

import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from .expand import use_folders
from .paths import FILMS_DIR
from .people import ITEM_SOUNDS
from .script import CAST_LINE, SYNONYMS, Cue, Line, OptionError, Sound, StartChannel, Walk, parse_options, read_text

FILE = "Rules to check.txt"
TWICE = re.compile(r"^not twice within (\d+(?:\.\d+)?) seconds?$")
SOUND_ENDINGS = (".wav", ".mp3", ".ogg", ".flac", ".m4a")


@dataclass
class Rules:
    say: list = field(default_factory=list)
    play: list = field(default_factory=list)
    use: list = field(default_factory=list)
    cast: list = field(default_factory=list)
    voices: list = field(default_factory=list)   # [(name, voice, option words, the line as written)]
    twice: list = field(default_factory=list)    # [(seconds, pattern)]
    unclear: list = field(default_factory=list)  # lines of the file that make no sense


def stem(name):
    name = Path(name)
    return (name.stem if name.suffix.lower() in SOUND_ENDINGS else name.name).lower()


def load(script_path):
    """The rules for a film. Films outside the films folder, such as the examples, only have the ones beside them."""
    folders = use_folders(script_path)
    if FILMS_DIR.resolve() not in Path(script_path).resolve().parents:
        folders = folders[:1]
    rules = Rules()
    for path in dict.fromkeys(folder / FILE for folder in folders):
        if path.is_file():
            for number, text in enumerate(read_text(path).splitlines(), 1):
                _read(rules, text.strip(), f"{path.name}, line {number}")
    return rules


def _read(rules, text, where):
    if not text or text.startswith("#"):
        return
    head, colon, rest = text.partition(":")
    head, rest = " ".join(head.lower().split()), rest.strip()
    items = [" ".join(i.lower().split()) for i in rest.split(",") if i.strip()]
    twice = TWICE.match(head)
    if colon and items:
        if twice:
            rules.twice += [(float(twice.group(1)), i) for i in items]
            return
        if head in ("never say", "never play", "never use", "never cast"):
            getattr(rules, head.split()[1]).extend(items)
            return
        cast = CAST_LINE.match(rest) if head == "always cast" else None
        if cast:
            voice, _, options = cast.group(2).partition(",")
            try:
                rules.voices.append((cast.group(1).strip(), voice.strip(), parse_options(options), rest))
                return
            except OptionError:
                pass
    rules.unclear.append(f'I don\'t understand this in {where}: "{text}"')


def _said(pattern, text):
    words = re.escape(pattern).replace(r"\*", r"\w*").replace(r"\ ", r"\s+")
    return re.search(rf"(?<![\w']){words}(?![\w'])", text.replace("\u2019", "'"), re.IGNORECASE)


def sounds_of(event, groups):
    """The names of all the sounds an event may play."""
    names = [event.name] if isinstance(event, (Sound, StartChannel, Walk)) else []
    if isinstance(event, Cue):
        names = [event.words[w] for w in ("sound", "opens", "closes", "floor", "with", "set", *ITEM_SOUNDS)
                 if isinstance(event.words.get(w), str) and not (event.action == "act" and w == "with")]
    return [member for name in names for member in ([m for m, _ in groups[name.lower()]] if name.lower() in groups else [name])]


def broken(script, rules):
    """[(line number, words)] for everything in the script that goes against the rules."""
    out = [(0, words) for words in rules.unclear]
    for key, member in script.cast.items():
        if key in rules.cast and any(isinstance(e, Line) and e.speaker == key for e in script.events):
            out.append((member.line_number, f"Your rules say never to have {member.name} in the cast."))
        for name, voice, options, written in rules.voices:
            if name.lower() == key and (member.voice.lower() != voice.lower() or _settings(member.options) != _settings(options)):
                out.append((member.line_number, f"Your rules say this voice should be  {written}"))
        out += [(member.line_number, f'Your rules say never to use "{word}".') for word in _banned_words(member.options, rules)]
    for event, source in zip(script.events, script.sources):
        if isinstance(event, Cue) and event.defining:
            continue
        for name in dict.fromkeys(sounds_of(event, script.groups)):
            if any(fnmatchcase(stem(name), pattern) for pattern in rules.play):
                out.append((source.called_from, f"Your rules say never to play {name}."))
        out += [(source.called_from, f'Your rules say never to use "{word}".')
                for word in _banned_words(getattr(event, "options", None), rules)]
        if isinstance(event, Line):
            for pattern in rules.say:
                found = _said(pattern, event.text)
                if found:
                    out.append((source.called_from, f'{script.cast[event.speaker].name} says "{found.group(0)}", which your rules say never to say.'))
    return sorted(dict.fromkeys(out), key=lambda note: note[0])


def _settings(options):
    return sorted(options.words), options.rate, options.pitch, round(options.gain, 4)


def _banned_words(options, rules):
    banned = {SYNONYMS.get(word, word) for word in rules.use}
    return [word for word in dict.fromkeys(options.words if options else []) if word in banned]


def repeats(sounds, rules):
    """sounds: timing.Heard. Notes about the same recording heard twice close together, as (time, words)."""
    notes, last = [], {}
    for sound in sorted(sounds, key=lambda s: s.start):
        key = stem(sound.name)
        gaps = [seconds for seconds, pattern in rules.twice if fnmatchcase(key, pattern)]
        if gaps and key in last and sound.start - last[key] < max(gaps):
            notes.append((sound.start, f"The recording {sound.name} was heard only {sound.start - last[key]:.0f} seconds before. "
                          "Use another one from its group."))
        last[key] = sound.start
    return notes
