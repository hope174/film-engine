"""Turns a parsed Script into finished audio files."""

import dataclasses
import difflib
import math
import json
import random
import re
import zlib
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfiltfilt

from . import rules as house_rules
from . import acoustics, audio, builtin_sounds, effects, local_voices, loudness, mixcheck, openal3d, pieces, stage, timing, tts, voices
from .audio import SAMPLE_RATE
from .errors import FilmError, ScriptErrors, ScriptProblem
from .paths import GAINS_FILE, SHARED_SOUNDS_DIR, SOUND_FOLDERS_FILE
from .script import (Cue, Line, Options, Pause, Scene, SideEnd, SideStart, Sound, StartChannel, Stop, Walk,
                     source_problem)
from .people import ITEM_SOUNDS
from .stage import StageError, World

DEFAULT_STOP_FADE = 1.0
# Music under speech drops to this share of its volume. The part of it where words are drops further, so
# words are clear and the music still sounds full. Overall it is about 9 dB.
DUCK_LEVEL, DUCK_WORDS = 0.45, 0.22
WORDS = (300, 4000)  # Hz
RECORDING_FOLDERS = ("voice", "recordings")
NOT_IN_THE_ROOM = {"dry", "thought", "dream"}   # effects for what isn't really said in the place, so it gets no reverb
ASLEEP_TOO = {"thought", "dream"}               # what can be heard from someone who is asleep
WALK_STEPS = 6       # footsteps in a walk when the script doesn't say
WALK_PACE = 0.55     # seconds between footsteps
MAX_TALKING_PACE = 0.75   # the slowest pace for a walk that lasts as long as the talking; after that it takes more steps
MAX_TALKING_STEPS = 150
RINGS_OUT = 3.0      # [stop all] lets a sound that plays once finish by itself if it is over this soon
QUIET_SPOT = 1.5     # music told when to end may end this much sooner or later, so that it starts at a quiet spot
PART_TAIL = 1.0      # when only a part of a film is made, sounds may ring on this long after it


@dataclass
class Part:
    """Which piece of a film to make: a scene by its name or number, the scene a line is in, or some lines."""
    scene: str | None = None
    at_line: int | None = None
    lines: tuple | None = None   # (first, last)


@dataclass
class Placed:
    start: float
    audio: np.ndarray
    kind: str = "sound"   # "speech", "sound", "step" or "room" (a place answering another sound)
    label: str = ""
    scene: str = ""
    source: object = None   # where it is on the stage, worked out once the whole film is laid out
    options: object = None
    dry: object = None      # the sound before it was given a side, kept when a reverb may need it


@dataclass
class Running:
    channel: str
    name: str
    start: float
    audio: np.ndarray
    options: object
    end: float | None = None
    fade_out: float = DEFAULT_STOP_FADE
    source: object = None
    fills: str | None = None   # the place this sound fills, for an emitter with no spot


def _fmt_time(seconds):
    minutes, secs = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{secs:04.1f}"


def extra_sound_folders():
    """Folders listed in sound-folders.txt, one per line, such as a music library."""
    if not SOUND_FOLDERS_FILE.exists():
        return []
    folders = []
    for line in SOUND_FOLDERS_FILE.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip().strip('"')
        if line and not line.startswith("#"):
            folders.append(Path(line).expanduser())
    return folders


class SoundFinder:
    """Finds sound files by name: first in the film's own folder, then the shared
    sounds folder, then any folders listed in sound-folders.txt."""

    def __init__(self, film_dir):
        self.folders = [film_dir / "sounds", film_dir, SHARED_SOUNDS_DIR] + extra_sound_folders()
        self.loaded = {}
        self._index = None
        self.groups = {}    # recordings that take turns, see Script.groups
        self._turns = {}

    def index(self):
        if self._index is None:
            self._index = {}
            for folder in self.folders:
                if not folder.is_dir():
                    continue
                for f in sorted(folder.rglob("*")):
                    if (f.suffix.lower() in audio.AUDIO_EXTENSIONS and "output" not in f.parts
                            and not any(r in f.parts for r in RECORDING_FOLDERS)):
                        self._index.setdefault(f.stem.lower(), f)
        return self._index

    def path_for(self, name):
        wanted = Path(name)
        has_ext = wanted.suffix.lower() in audio.AUDIO_EXTENSIONS
        for folder in self.folders:
            if has_ext and (folder / wanted).is_file():
                return folder / wanted
            if not has_ext and len(wanted.parts) > 1:  # "ondrosik/Whispered"
                for ext in audio.AUDIO_EXTENSIONS:
                    if (folder / f"{name}{ext}").is_file():
                        return folder / f"{name}{ext}"
        return self.index().get((wanted.stem if has_ext else wanted.name).lower())

    def steps(self, name):
        """The step files of a walk: Foot_Wood_ShoesWalk finds Foot_Wood_ShoesWalk01, 02 and so on."""
        prefix = Path(name).name.lower()
        return sorted(key for key in self.index()
                      if key.startswith(prefix) and key[len(prefix):].isdigit())

    def members(self, name):
        """The sounds a name stands for: the recordings of a group, or just itself."""
        return [member for member, _ in self.groups.get(name.lower(), [(name, 1.0)])]

    def pick(self, name):
        """(the sound to play now, how much louder to make it). Each time, the next recording of a group. One with no
        volume of its own is made as loud as the first."""
        group = self.groups.get(name.lower())
        if not group:
            return name, 1.0
        turn = self._turns.get(name.lower(), 0)
        self._turns[name.lower()] = turn + 1
        member, volume = group[turn % len(group)]
        if volume is None:
            first, first_volume = group[0]
            volume = (first_volume or 1.0) * 10 ** ((mixcheck.level(self.find(first)) - mixcheck.level(self.find(member))) / 20)
            volume = min(8.0, max(0.05, volume))
        return member, volume

    def find(self, name):
        """Returns audio, or raises FilmError with suggestions. For a group, its first recording."""
        name = self.members(name)[0]
        key = name.lower()
        if key not in self.loaded:
            found = self.path_for(name)
            if found is not None:
                clip = audio.load(found)
            else:
                clip = builtin_sounds.get(Path(name).stem)
                if clip is None:
                    raise FilmError(self._missing_message(name))
            self.loaded[key] = clip
        return self.loaded[key]

    def _missing_message(self, name):
        known = sorted(set(self.index()) | set(builtin_sounds.BUILTIN))
        close = difflib.get_close_matches(Path(name).stem.lower(), known, n=3, cutoff=0.5)
        message = (f'I can\'t find a sound called "{name}". Put the sound file in the film\'s sounds folder '
                   f"or in the shared sounds folder.")
        if close:
            message += " Did you mean " + " or ".join(close) + "?"
        return message


def line_ids(script):
    """Every spoken line gets an id: L001, L002... in the order they appear."""
    ids = {}
    for event in script.events:
        if isinstance(event, Line):
            ids[id(event)] = f"L{len(ids) + 1:03d}"
    return ids


def recording_for(film_dir, line_id):
    """A recorded take that replaces a generated line, such as voice/L012.wav."""
    for folder in RECORDING_FOLDERS:
        for ext in audio.AUDIO_EXTENSIONS:
            path = film_dir / folder / f"{line_id}{ext}"
            if path.is_file():
                return path
    return None


def write_lines_file(script, ids):
    rows = [f"{ids[id(e)]}  {script.cast[e.speaker].name}: {e.text}" for e in script.events if isinstance(e, Line)]
    (script.path.parent / "lines.txt").write_text(
        "Every line in the film. To replace one with a recording, save it in the voice folder named by its id, "
        "for example voice/L012.wav, then make the film again.\n"
        "The ids follow the order of the lines, so adding a line earlier in the script changes the ids after it.\n\n"
        + "\n".join(rows) + "\n", encoding="utf-8")


BUILT_IN = "built-in sounds"   # [avoid: built-in sounds] makes a sound name with no file a mistake


def _check(script, finder):
    problems = []
    resolved = {}
    finder.groups = script.groups
    for key, member in script.cast.items():
        try:
            resolved[key] = voices.resolve(member.voice)
        except FilmError as e:
            problems.append(ScriptProblem(member.line_number, "", f"The voice for {member.name}: {e}"))

    def missing_steps(name):
        return (f'I can\'t find any footstep files starting with "{name}" and ending in a number, '
                f"such as {name}01. A walk needs a set of single steps.")

    told = set()
    builtins_noted = []
    for event, source in zip(script.events, script.sources):
        wanted, step_sets = [], []
        if isinstance(event, (Sound, StartChannel)):
            wanted = [event.name]
        elif isinstance(event, Walk):
            step_sets = [event.name]
        elif isinstance(event, Cue):
            wanted = [event.words[w] for w in ("sound", "opens", "closes", *ITEM_SOUNDS) if w in event.words]
            step_sets = [event.words[w] for w in ("floor", "set") if w in event.words]
            if event.action == "move" and "with" in event.words:
                step_sets.append(event.words["with"])
        messages = [missing_steps(name) for name in step_sets if not finder.steps(name)]
        for name in [member for w in wanted for member in finder.members(w)]:
            try:
                finder.find(name)
            except FilmError as e:
                messages.append(str(e))
                continue
            if finder.path_for(name) is None:   # no file, so the built-in sound of that name would play
                words = (f'There is no sound file called "{name}", so the built-in sound {Path(name).stem} would play.')
                if BUILT_IN in script.avoid:
                    messages.append(words + " The script says to avoid built-in sounds. Use a sound file instead.")
                elif (source.called_from, words) not in builtins_noted:
                    builtins_noted.append((source.called_from, words))
        for message in messages:
            if (source.number, source.file_line, message) not in told:
                told.add((source.number, source.file_line, message))
                problems.append(source_problem(source, message))
    world, stage_problems = rehearse(script)
    script.worth_checking = builtins_noted + world.noticed + house_rules.broken(script, house_rules.load(script.path))
    problems += stage_problems
    if problems:
        raise ScriptErrors(sorted(problems, key=lambda p: p.line_number))
    return resolved


def _where(event, world, t=0.0):
    """The stage position of a line or sound, or None to use its own angle and distance."""
    opts = event.options
    if isinstance(event, Line):
        character = event.speaker
        world.speaks(character, t, bool(ASLEEP_TOO & set(opts.effects)))
        if opts.at is None and not opts.says_where() and world.is_placed(character):
            world.check_heard(character)
            return stage.Source(character=character)
    if opts.at is None:
        return None
    if opts.says_where():
        raise StageError(f"Give either  at {opts.at}  or an angle and distance, not both.")
    source = world.find(opts.at)
    if source.character:
        world.check_heard(source.character)
    return source


def rehearse(script, last_line=None):
    """Go through the script's stage directions without making any sound, pretending each event
    takes a second. Returns (the World, problems). last_line stops after that line of the script."""
    world, problems, t = World(), [], 0.0
    world.playing = {}
    world.noticed = []      # [(line number, words)], what the stage noted, for the check to pass on
    told = set()
    for event, source in zip(script.events, script.sources):
        if last_line is not None and source.called_from > last_line:
            break
        t += 1.0
        before = len(world.notes)
        try:
            if isinstance(event, Cue):
                _apply_cue(event, world, t, world.playing)
            elif isinstance(event, (Line, Sound, StartChannel)):
                _where(event, world)
                if isinstance(event, StartChannel):
                    world.playing[event.channel] = event.name
            elif isinstance(event, Walk) and event.options.at:
                raise StageError("A walk takes angles and distances. To walk to a spot, write  [move: Name to spot]")
            elif isinstance(event, Stop):
                _note_stop(event, world)
                for key in list(world.playing):
                    if event.target in ("all", key, Path(world.playing[key]).stem.lower()):
                        del world.playing[key]
        except StageError as e:
            key = (source.number, source.file_line, str(e))
            if key not in told:
                told.add(key)
                problems.append(source_problem(source, str(e)))
        for _, words in world.notes[before:]:
            if (source.called_from, words) not in world.noticed:
                world.noticed.append((source.called_from, words))
    world.time = t + 60.0  # long enough for everyone to have arrived
    return world, problems


def _note_stop(event, world):
    world.silenced |= set(world.emitters) if event.target == "all" else {event.target} & set(world.emitters)


def _apply_cue(cue, world, t, playing=()):
    """Carry out a stage direction. Returns (what happened, details) for the film to act on:
    ("start", emitter names), ("walk", Walked), ("door", Door) or ("", None)."""
    words, opts, name = cue.words, cue.options, cue.name
    if cue.action == "place":
        key = world.add_place(name, opts.angle, opts.distance, words.get("from"), words.get("floor"))
        if not cue.defining:
            world.enter(key, t)
    elif cue.action == "spot":
        world.add_spot(name, opts.angle, opts.distance, opts.up, cue.sizes.get("height"))
    elif cue.action == "walls":
        world.add_walls(*(cue.sizes[side] for side in ("left", "right", "ahead", "back")))
    elif cue.action == "object":
        world.add_thing(name, opts.angle, opts.distance, words.get("kind", "solid"),
                        *(cue.sizes.get(size) for size in ("width", "depth", "height", "turned")))
    elif cue.action == "area":
        world.add_area(name, opts.angle, opts.distance, words.get("floor"), *(cue.sizes.get(size) for size in ("width", "depth", "turned")))
    elif cue.action == "reverb":
        world.set_reverb(words["room"], t)
    elif cue.action == "pose":
        world.pose(name, words["pose"], t)
    elif cue.action == "face":
        world.face(name, words.get("to"), opts.angle, t)
    elif cue.action == "door":
        world.add_door(name, words.get("to"), words.get("opens"), words.get("closes"), opts, words.get("state") == "open",
                       cue.sizes.get("width"))
    elif cue.action == "emitter":
        world.add_emitter(name, words.get("sound"), words.get("at"), opts, "always" in words)
    elif cue.action == "item":
        world.add_item(name, words, opts)
    elif cue.action == "act":
        return "act", world.act(name, words, t)
    elif cue.action == "feet":
        world.feet[name.lower()] = words["set"]
    elif cue.action == "put":
        world.put(name, words.get("to"), opts.angle, opts.distance, t)
    elif cue.action == "move":
        return "walk", world.move(name, words.get("to"), opts, words.get("with"), t, words.get("company"))
    elif cue.action == "listener":
        world.listen_from(name, t)
    elif cue.action == "follow":
        world.follow(name, t, "closely" in words)
    elif cue.action in ("open", "close"):
        world.uses_door(name, t, words.get("by"))
        return "door", world.set_door(name, cue.action == "open", t + (0.2 if cue.action == "open" else 0.4))
    elif cue.action == "start":
        key = world.emitter(name)
        world.silenced.discard(key)
        if world.emitters[key].place is None and not world.here:
            raise StageError("Start with a place, such as  [place: Kitchen]")
        _start(world, [key], playing)
        return "start", [key]
    begin = [k for k in world.starting_here() if k not in playing] if world.here and not cue.defining else []
    _start(world, begin, playing)
    return ("start", begin) if begin else ("", None)


def _start(world, keys, playing):
    for key in keys:
        if isinstance(playing, dict) and key not in playing and getattr(world, "playing", None) is playing:
            playing[key] = world.emitters[key].sound


def check(script):
    """Look for problems that need the voice list and sound files. Raises ScriptErrors."""
    _check(script, SoundFinder(script.path.parent))


def placed_in_3d(work, warn):
    """Do some work that needs a placer, work(placer), in 3D. If OpenAL fails, warn(why) is called and
    the work is done again from the start with the old, deprecated panning."""
    problem = openal3d.works_here()
    if not problem:
        try:
            with openal3d.Ears() as ears:
                return work(openal3d.Placer(ears))
        except openal3d.OpenALError as e:
            problem = str(e)
    warn(problem)
    return work(effects.OldPlacer())


def render(script, output_base, formats, say=print, part=None):
    """Make the film, or a Part of it. output_base is the file path without an ending. Returns (paths, seconds)."""
    for notice in script.notices:
        say(notice)
    warnings = []

    def warn(problem):
        warnings.append("Warning: OpenAL did not work, so this film was made with the old left and right sound instead "
                        f"of 3D. {problem}")
        say(warnings[0])

    made = placed_in_3d(lambda placer: _render(script, output_base, formats, say, placer, "".join(warnings)
                                               or "3D sound, for headphones. Ears: "
                                               f"{script.ears or openal3d.chosen_head()}", part), warn)
    pieces.tidy()
    if warnings:
        say(warnings[0])  # again at the end, where it won't be missed
    return made


# Edge voices, measured: how long a line takes, and how loud it is before it is placed. Only for foreseeing a film.
SPOKEN_START, SPOKEN_LETTER, SPOKEN_STOP = 0.8, 0.04, 0.21   # seconds: for the line, each letter, and each , . ? or !
SPOKEN_LEVEL = -14.0                                         # dB, as mixcheck.level measures it


def foresee(script):
    """Lay out the film without speaking a word or saving anything, to find problems before it is made. Lines not
    spoken yet get a stand-in of about the right length. Returns [(about when, words)]. Raises ScriptErrors, as check does."""
    return placed_in_3d(lambda placer: _render(script, None, (), lambda message: None, placer, "", plan=True), lambda why: None)


def _stand_in(seconds):
    """Noise as loud as a voice, for a line that hasn't been spoken."""
    noise = np.random.default_rng(1).normal(0, 10 ** (SPOKEN_LEVEL / 20), int(seconds * SAMPLE_RATE))
    return np.repeat(noise[:, None], 2, axis=1).astype(np.float32)


def _goes_quiet(clip):
    """Seconds into a clip after which it is too quiet to notice."""
    levels = mixcheck._block_levels(clip)
    loud = np.nonzero(levels > levels.max() - 30)[0]
    return (loud[-1] + 1) / 20 if len(loud) else 0.0


def _which_part(part, script, marks, scenes, total):
    """(begin, end, a name for the file) of a Part. marks is [(line number, time)], scenes [(time, name, line number)]."""
    if part.lines:
        first, last = part.lines
        starts = [t for number, t in marks if first <= number <= last]
        if not starts or first > last:
            raise FilmError(f"Nothing happens between lines {first} and {last} of the script.")
        return min(starts), next((t for number, t in marks if number > last), total), f"lines {first} to {last}"
    if not scenes:
        raise FilmError("This film has no scenes yet. Put a line such as  Scene: The Kitchen  where each one starts.")
    if part.at_line is not None:
        before = [i for i, s in enumerate(scenes) if s[2] <= part.at_line]
        if not before:
            return 0.0, scenes[0][0], "the start"
        index = before[-1]
    else:
        wanted, names = part.scene.strip().lower(), [name.lower() for _, name, _ in scenes]
        found = [i for i, name in enumerate(names) if name == wanted] or \
            ([int(wanted) - 1] if wanted.isdigit() and 0 < int(wanted) <= len(names) else []) or \
            [i for i, name in enumerate(names) if wanted and wanted in name]
        if not found:
            raise FilmError(f'There is no scene called "{part.scene}". The scenes are: '
                            + ", ".join(f"{i + 1}, {name}" for i, (_, name, _) in enumerate(scenes)) + ".")
        index = found[0]
    end = scenes[index + 1][0] if index + 1 < len(scenes) else total
    return scenes[index][0], end, f"scene {index + 1} {scenes[index][1]}"


def _gains(path, gain=None):
    """How much the whole film was last turned up, so a part of it is as loud as it will be there. Or save that."""
    try:
        known = json.loads(GAINS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    if gain is None:
        return known.get(str(path.resolve()))
    known = {film: value for film, value in known.items() if Path(film).exists()}
    known[str(path.resolve())] = gain
    try:
        GAINS_FILE.parent.mkdir(exist_ok=True)
        GAINS_FILE.write_text(json.dumps(known), encoding="utf-8")
    except OSError:
        pass


def _to_speak(script, cast_voices, ids):
    """What the voices are asked to say, and the recorded takes used instead: ({id of a Line: request}, {id: path})."""
    requests, recorded = {}, {}
    for event in script.events:
        if isinstance(event, Line):
            take = recording_for(script.path.parent, ids[id(event)])
            if take:
                recorded[id(event)] = take
                continue
            opts = script.cast[event.speaker].options.combined_with(event.options)
            voice = cast_voices[event.speaker]
            feeling = opts.feeling if voice.startswith(local_voices.PREFIX) else None
            requests[id(event)] = (event.text, voice, opts.rate, opts.pitch, feeling)
    return requests, recorded


def speak_early(script):
    """Fetch the lines of a film from the voice service before it is made. Other kinds of voices wait for the make."""
    cast_voices = {key: voices.resolve(member.voice) for key, member in script.cast.items()}
    tts.speak_early(list(_to_speak(script, cast_voices, line_ids(script))[0].values()))


def _render(script, output_base, formats, say, placer, kind, part=None, plan=False):
    film_dir = script.path.parent
    finder = SoundFinder(film_dir)
    cast_voices = _check(script, finder)
    ids = line_ids(script)
    if not plan:
        write_lines_file(script, ids)

    # 1. Speak every line (cached lines are reused, recorded takes replace generated ones).
    if not plan:
        tts.wait_for_early()
    requests, recorded = _to_speak(script, cast_voices, ids)
    if recorded:
        say(f"Using {len(recorded)} recorded lines from the voice folder.")
    unique = set(requests.values())
    saved = {r: path for r in unique if (path := tts.cache_path(r[1], r[0], *r[2:])).exists()}
    if plan:
        speech = saved
    else:
        say(f"Getting voices for {len(unique) - len(saved)} new lines. {len(saved)} lines are saved from last time.")
        speech = tts.synthesize(list(requests.values()), progress=lambda done, total: say(
            f"  spoken {done} of {total}") if done % 5 == 0 or done == total else None, warn=say)

    def spoken(line):
        path = recorded.get(id(line)) or speech.get(requests[id(line)])
        if path:
            return audio.load(path)
        text, _, rate, _, _ = requests[id(line)]
        stops = sum(text.count(mark) for mark in ",.?!")
        return _stand_in((SPOKEN_START + SPOKEN_LETTER * len(text) + SPOKEN_STOP * stops) / max(0.3, 1 + rate / 100))

    # 2. Lay everything out on a timeline.
    placed = []
    running = {}
    finished = []
    speech_spans = []
    log = []
    t = 0.0
    last_line_start = 0.0
    last_was_line = False
    last_words = (0.0, 0.0)   # when the words of the last line ended, and what t was after it
    scene = ""
    world = World()
    clocks = []       # the times to go back to when an action that runs by itself ends
    heard_at = {}     # where each character last spoke, to notice someone jumping across the room
    notes = []        # (time, words) for the mix check

    worn = [(float("-inf"), script.ears or openal3d.chosen_head())]   # the head the film is heard through, and since when
    placer.wear(worn[0][1])
    reverbs = script.reverb > 0 and any(isinstance(e, Cue) and e.action == "reverb" for e in script.events)
    side_ends = 0.0
    source_of = {id(e): s for e, s in zip(script.events, script.sources)}

    def wear_at(when, placer=placer):
        placer.wear([head for since, head in worn if since <= when][-1])

    def stop_channel(key, at, fade):
        item = running.pop(key)
        item.end = at
        if fade is not None:
            item.fade_out = fade
        finished.append(item)

    def play(sound, opts, source, begin):
        """Add the sound something makes, from where it is. Returns how long it is."""
        sound, louder = finder.pick(sound)
        dry = _raw(audio.trim(finder.find(sound), opts.skip, opts.length), opts) * np.float32(louder)
        clip = _side(dry, opts, placer, source)
        placed.append(Placed(begin, clip, "sound", sound, scene, source, opts, dry if reverbs else None))
        return audio.seconds(clip)

    lengths = {}

    def spoken_seconds(line):
        if id(line) not in lengths:
            lengths[id(line)] = audio.seconds(spoken(line))
        return lengths[id(line)]

    def talk_after(index):
        """How long the lines after a move go on for, up to the next thing that moves someone or changes the scene."""
        total = quiet = 0.0   # quiet: how long after the last words the next line would normally begin
        for later in script.events[index + 1:]:
            if isinstance(later, Line):
                opts = script.cast[later.speaker].options.combined_with(later.options)
                if not opts.overlap:
                    total += opts.delay + spoken_seconds(later) + script.gap
                    if opts.after is not None:
                        total += opts.after - audio.words_in(spoken(later))[0] - quiet
                    quiet = spoken_seconds(later) - audio.words_in(spoken(later))[1] + script.gap
            elif isinstance(later, Pause):
                total += later.seconds
                quiet = 0.0
            elif isinstance(later, Sound):
                if not later.options.nowait:
                    total += audio.seconds(audio.trim(finder.find(later.name), later.options.skip, later.options.length))
            elif isinstance(later, Cue):
                if later.action not in ("face", "follow", "listener", "pose", "feet", "reverb", "ears", "spot", "item"):
                    break
            elif isinstance(later, (Scene, SideStart)):
                break
        return max(0.0, total - script.gap)

    moves, said = [], []     # for the timing checks: timing.Moved and timing.Said
    marks, scenes = [], []   # [(line number, time)] and [(time, name, line number)]
    for index, event in enumerate(script.events):
        marks.append((source_of[id(event)].called_from, t))
        if isinstance(event, Line):
            member = script.cast[event.speaker]
            opts = member.options.combined_with(event.options)
            clip = spoken(event)
            spoken_length = audio.seconds(clip)
            if opts.after is None:
                start = (last_line_start if opts.overlap else t) + opts.delay
            else:
                # From the words before it, or from whatever came between, such as a pause.
                since = last_words[0] if t == last_words[1] else t
                start = max(last_line_start, since + opts.after - audio.words_in(clip)[0]) + opts.delay
            source = _where(event, world, start)
            dry = _raw(clip, opts)
            clip = _side(dry, opts, placer, source)
            placed.append(Placed(start, clip, "speech", f"{ids[id(event)]} {member.name}", scene, source, opts, dry if reverbs else None))
            _notice_jump(heard_at, notes, event.speaker, member.name, opts, source, start, scene)
            speech_spans.append((start, start + spoken_length))
            log.append(f"{_fmt_time(start)}  {ids[id(event)]}  {member.name}: {event.text}")
            said.append(timing.Said(start, start + spoken_length, f"{ids[id(event)]} {member.name}", event.text, scene))
            last_line_start = start
            end = start + spoken_length + script.gap
            t = max(t, end) if opts.overlap or opts.nowait or opts.after is not None else end
            last_words = (max(last_words[0], start + audio.words_in(clip)[1]), t)
            last_was_line = True
        elif isinstance(event, Sound):
            opts = event.options
            source = _where(event, world)
            name, louder = finder.pick(event.name)
            clip = audio.trim(finder.find(name), opts.skip, opts.length)
            wanted = int((opts.length or 0) * SAMPLE_RATE)
            if opts.movement in effects.JOURNEYS and wanted > len(clip):
                clip = audio.seamless_loop(clip, wanted)  # a short engine sound can make a long journey
            dry = _raw(clip, opts) * np.float32(louder)
            clip = _side(dry, opts, placer, source)
            start = t + opts.delay
            if last_was_line and not opts.nowait:
                start = max(0.0, start - script.gap / 2)  # a sound needs less gap than speech
            times = opts.times or 1
            every = opts.every if opts.every and opts.movement != "circling" else audio.seconds(clip)
            for i in range(times):
                placed.append(Placed(start + i * every, clip, "sound", name, scene, source, opts, dry if reverbs else None))
            ends = start + (times - 1) * every + audio.seconds(clip)
            log.append(f"{_fmt_time(start)}  [sound: {event.name}" + (f", {name}" if name != event.name else "") + (
                f", {times} times, every {every:g} seconds, until {_fmt_time(ends)}]" if times > 1 else "]"))
            if not opts.nowait:
                t = ends
            last_was_line = False
        elif isinstance(event, Walk):
            opts = event.options
            start = t + opts.delay
            if last_was_line and not opts.nowait:
                start = max(0.0, start - script.gap / 2)
            steps = _walk(event, finder, start, placer)
            heard_at.clear()  # someone has walked, so a new position is no surprise
            for when, clip, dry, step_opts in steps:
                placed.append(Placed(when, clip, "step", event.name, scene, None, step_opts, dry if reverbs else None))
            end = steps[-1][0] + audio.seconds(steps[-1][1])
            log.append(f"{_fmt_time(start)}  [walk: {event.name}, {len(steps)} steps, until {_fmt_time(end)}]")
            if not opts.nowait:
                t = end
            last_was_line = False
        elif isinstance(event, StartChannel):
            opts = event.options
            if opts.crossfade:
                opts = dataclasses.replace(opts, fade_in=opts.fade_in or opts.crossfade)
            if event.channel in running:
                if opts.crossfade:   # the old one goes on under the new one, and fades away
                    stop_channel(event.channel, t + opts.delay + opts.crossfade, opts.crossfade)
                else:
                    stop_channel(event.channel, t, max(opts.fade_in, 0.5))
            clip = audio.trim(finder.find(event.name), opts.skip, opts.length)
            if opts.reverse:
                clip = clip[::-1]
            clip = effects.apply(clip, opts.effects)
            if _gapped(opts) and audio.seconds(clip) < opts.every:   # [sound: beep, loop, every 1.5]: a beep each 1.5 seconds
                clip = np.concatenate([clip, audio.silence(opts.every - audio.seconds(clip))])
            source = _where(event, world)
            if opts.movement is None and source is None:
                clip = placer.put(clip, opts)
            running[event.channel] = Running(event.channel, event.name, t + opts.delay, clip, opts, source=source,
                                             fade_out=opts.fade_out if opts.fade_out is not None else DEFAULT_STOP_FADE)
            log.append(f"{_fmt_time(t)}  [{event.channel} starts: {event.name}]")
            last_was_line = False
        elif isinstance(event, Cue):
            if event.defining:
                _apply_cue(event, world, t, running)
                continue
            begin = t + event.options.delay
            if event.action in ("reverb", "ears"):  # in time for a sound that starts a little early, see below
                log.append(f"{_fmt_time(begin)}  [{_cue_words(event)}]")
                since = max(0.0, begin - script.gap / 2 - 0.01)
                if event.action == "ears":
                    worn.append((since, event.name))
                    placer.wear(event.name)
                else:
                    _apply_cue(event, world, since, running)
                continue
            result, details = _apply_cue(event, world, begin, running)
            short, stretch = 0.0, 1.0
            if result == "walk" and "talking" in event.words:
                needed = talk_after(index)
                steps, pace = _long_enough(details.steps, details.pace, needed)
                if steps != details.steps or pace != details.pace:
                    stretch = (steps - 1) * pace / max(0.1, (details.steps - 1) * details.pace)
                    longer = dataclasses.replace(event, options=dataclasses.replace(event.options, steps=steps, pace=pace))
                    result, details = _apply_cue(longer, world, begin, running)
                short = max(0.0, needed - (details.steps - 1) * details.pace)
            if event.action in ("place", "put", "listener", "follow", "pose", "face"):
                log.append(f"{_fmt_time(begin)}  [{_cue_words(event)}]")
                heard_at.clear()
            if result == "start":
                for key in details:
                    if key in running:
                        stop_channel(key, begin, 0.5)
                    running[key] = _emitter_running(world, key, event, finder, begin)
                    log.append(f"{_fmt_time(running[key].start)}  [{key} starts: {running[key].name}]")
            elif result == "walk":
                heard_at.clear()
                clips = _move_steps(event, details, finder, begin, turn=source_of[id(event)].turn)
                for when, clip in clips:
                    placed.append(Placed(when, clip, "step", details.sound, scene,
                                         stage.Source(character=details.character), event.options, clip if reverbs else None))
                for i, (other, delay, own) in enumerate(details.others):
                    along = stage.Walked(other, details.steps, details.pace, own or details.sound, details.target,
                                         None if own else details.floors)
                    for when, clip in _move_steps(event, along, finder, begin + delay, turn=f"{source_of[id(event)].turn}:{i}"):
                        placed.append(Placed(when, clip, "step", along.sound, scene, stage.Source(character=other),
                                             event.options, clip if reverbs else None))
                end = begin + (details.steps - 1) * details.pace
                name = world.spoken(details.character)
                along = "".join(f", with {world.spoken(o[0])}" for o in details.others)
                moves.append(timing.Moved(name, begin, end, details.target,
                                          " ".join(details.target.lower().split()) in world.doors, short, stretch))
                log.append(f"{_fmt_time(begin)}  [{name} walks to {details.target}{along}, {details.steps} steps, "
                           f"until {_fmt_time(end)}]" + ("" if clips else "  (no footsteps: no floor or feet set)"))
                if not event.options.nowait:
                    t = end + 0.2
            elif result == "door":
                log.append(f"{_fmt_time(begin)}  [{details.name} {'opens' if event.action == 'open' else 'closes'}]")
                sound = details.opens if event.action == "open" else details.closes
                if sound:
                    source = world.find(details.name)
                    if world.here in (details.place, details.to):
                        source.place = world.here
                    seconds = play(sound, details.options.played_with(event.options), source, begin)
                    if not event.options.nowait:
                        t = begin + seconds
            elif result == "act":
                log.append(f"{_fmt_time(begin)}  [{event.name}: {event.words['deed']}]")
                if details.sound:
                    seconds = play(details.sound, (details.options or Options()).played_with(event.options), details.source, begin)
                    last_was_line = False
                    if not event.options.nowait:
                        t = begin + seconds
            if event.action in ("move", "open", "close"):
                last_was_line = False
        elif isinstance(event, SideStart):
            clocks.append((t, last_line_start, last_was_line))
            t += event.delay
            last_was_line = False
        elif isinstance(event, SideEnd):
            side_ends = max(side_ends, t)
            t, last_line_start, last_was_line = clocks.pop()
        elif isinstance(event, Stop):
            _note_stop(event, world)
            targets = list(running) if event.target == "all" else [
                key for key, item in running.items()
                if event.target in (key, Path(item.name).stem.lower(), item.name.lower())]
            cut = _stop_once(placed, event, t, finder)
            log += [f"{_fmt_time(t)}  [{name} stops]" for name in cut]
            if not targets and not cut:
                log.append(f"{_fmt_time(t)}  [stop {event.target}: nothing was playing]")
            for key in targets:
                stop_channel(key, t, event.fade_out)
                log.append(f"{_fmt_time(t)}  [{key} stops]")
            last_was_line = False
        elif isinstance(event, Pause):
            t += event.seconds
            last_was_line = False
        elif isinstance(event, Scene):
            scene = event.name
            scenes.append((t, scene, source_of[id(event)].called_from))
            log.append(f"{_fmt_time(t)}  Scene: {event.name}")

    if last_was_line:
        t -= script.gap
    total = t + script.ending
    for key in list(running):
        stop_channel(key, total, max(DEFAULT_STOP_FADE, min(script.ending, 3.0)))
    for item in finished:
        if item.options.end_after is not None:
            _end_after_words(item, last_words[0], t, notes, log)
    total = max([total] + [p.start + audio.seconds(p.audio) for p in placed]
                + [item.end for item in finished if item.options.end_after is not None])
    if side_ends > t + script.ending:
        notes.append((t, "An action that was told not to wait is still going when the film ends."))

    # 3. Mix. Times in the mix are counted from begin, which is 0 for a whole film.
    begin, end = 0.0, total
    if part:
        begin, until, name = _which_part(part, script, marks, scenes, total)
        begin = int(max(0.0, begin) * 100) / 100   # on an exact step of the stage, so it is just like the whole film
        end = min(total, until + PART_TAIL)
        placed = [p for p in placed if p.start < until and p.start + audio.seconds(p.audio) > begin]
        say(f"Making only {name}.")
    twice = house_rules.load(script.path)
    if plan:
        return _foreseen(placed, world, total, placer, wear_at, notes, moves, said, finished, scenes, twice)
    say("Mixing...")
    duck = _duck_envelope(speech_spans, int(np.ceil(total * SAMPLE_RATE)) + 1)

    def lay_bed(item, placer):
        """(when it starts, its clip, its clip dipped under the words, its length before any cutting), or None if it isn't heard."""
        start = max(item.start, 0.0)
        wear_at(start, placer)
        length = int((item.end - start) * SAMPLE_RATE)
        if length <= 0 or start >= end or item.end <= begin:
            return None
        opts = item.options
        if not opts.loop:
            clip = item.audio[:length]
        elif item.channel == "music" or _gapped(opts):
            clip = audio.loop_to(item.audio, length)  # blending would break the beat, or the gap between repeats
        else:
            clip = audio.seamless_loop(item.audio, length)
        if part:  # fade it and cut it down to what is heard before placing it, as placing is the slow part
            if opts.movement is not None and not item.source and not item.fills:
                clip = placer.put(clip, opts)
            clip = audio.fade(clip, opts.fade_in, min(item.fade_out, audio.seconds(clip)))
            skipped = max(0.0, begin - start)
            start += skipped
            clip = clip[int(round(skipped * SAMPLE_RATE)):int(round((end - start + skipped) * SAMPLE_RATE))]
            if not len(clip):
                return None
        if item.source:
            size, emitter = opts.size, world.emitters.get(item.channel)
            if size is None and emitter:
                size = world.width_heard(emitter.target, start)  # a big thing sounds big when you are close to it
            clip = placer.place(clip, *world.heard(item.source, start, audio.seconds(clip)),
                                up=_up(opts, item.source, world, start, clip), size=size)
        elif item.fills:
            clip = _fill_place(clip, item.fills, world, start, placer)
        elif opts.movement is not None and not part:  # moves across the whole time it plays
            clip = placer.put(clip, opts)
        if not part:
            clip = audio.fade(clip, opts.fade_in, min(item.fade_out, audio.seconds(clip)))
        clip = clip * (opts.gain * _default_level(item.channel))
        i = int(start * SAMPLE_RATE)
        return start, clip, _dip(clip, duck[i:i + len(clip)]) if _ducked(item) else clip, length

    # The long beds go first, so that none is left to finish alone at the end.
    work, laid = [partial(lay_bed, item) for item in finished], None
    if world.here:
        world.finish(total + 1)
        notes += _stage_notes(world, total, placed, moves, said, scenes)

        def put_on_stage(p, placer):
            wear_at(p.start, placer)
            if p.source:
                p.audio = _on_stage(p.audio, p.source, world, p.start, p.options, placer, p.kind)
            return _answers(p, world, placer, script.reverb) if p.dry is not None else []

        done = placer.together(work + [partial(put_on_stage, p) for p in placed])
        laid = done[:len(work)]
        for answers in done[len(work):]:
            placed += answers
        if not part:
            world.check_walks()
            _save_positions(world, total, said, f"{output_base} - positions.json")
        notes += world.notes
    if laid is None:
        laid = placer.together(work)
    notes += _timing_notes(placed, finished, moves, said, twice)
    n = int(np.ceil((end - begin) * SAMPLE_RATE)) + 1
    mix = np.zeros((n, 2), dtype=np.float32)
    for p in placed:
        if p.kind == "speech":
            _add(mix, p.audio, p.start - begin)
    voices_only = mix.copy()
    for p in placed:
        if p.kind != "speech":
            _add(mix, p.audio, p.start - begin)
    beds, heard_beds = [], []
    for item, bed in zip(finished, laid):
        if bed is None:
            continue
        start, clip, dipped, length = bed
        if item.channel == "music" and item.end < total - 0.1 and len(item.audio) > 60 * SAMPLE_RATE \
                and length < len(item.audio) - SAMPLE_RATE:
            notes.append((item.end, f"The song {item.name} is cut off {_fmt_time((len(item.audio) - length) / SAMPLE_RATE)} "
                          "before its end."))
        beds.append((start, clip, item.name, "sound" if item.channel not in _CHANNEL_NAMES else item.channel, _ducked(item)))
        _add(mix, dipped, start - begin)
        heard_beds.append((start, dipped, item.name))

    if not part:
        texts = {s.label: s.text for s in said}
        answers = [p for p in placed if p.kind == "room"]
        notes += mixcheck.covered_notes(
            [(p.start, p.audio, p.label, texts.get(p.label, "")) for p in placed if p.kind == "speech"],
            [(p.start, p.audio, p.label) for p in placed if p.kind in ("sound", "step")] + heard_beds,
            mix, voices_only, [(p.start, p.audio) for p in answers if p.label in texts])
    scale = part and _gains(script.path) or loudness.film_gain(voices_only, mix)
    mix *= scale
    mix, held_down = loudness.limit(mix)
    if part:
        mix = audio.fade(mix, 0.05 if begin else 0.0, PART_TAIL / 2 if end < total else 0.0)
        base = Path(output_base).parent / "parts" / f"{Path(output_base).name} - {safe_filename(name)}"
        written = [audio.save(mix, Path(f"{base}.{fmt}"), title=f"{script.title}, {name}") for fmt in formats]
        return list(dict.fromkeys(written)), end - begin
    _gains(script.path, scale)
    check_lines = mixcheck.report(
        [(p.start, p.audio, p.label, p.scene) for p in placed if p.kind == "speech"],
        [(p.start, p.audio, p.label, p.scene) for p in placed if p.kind == "sound"],
        beds, mix, held_down, total, script.ending, notes)

    written = [audio.save(mix, Path(f"{output_base}.{fmt}"), title=script.title,
                          chapters=_chapters(scenes)) for fmt in formats]
    timeline_path = Path(f"{output_base} - timeline.txt")
    timeline_path.write_text(
        f"{script.title}\nLength {_fmt_time(total)}\n" + f"{kind}\n" + "\n" + "\n".join(log + check_lines) + "\n", encoding="utf-8")
    return list(dict.fromkeys(written)), total


def _stop_once(placed, event, at, finder):
    """Stop sounds that play once and are still going at a [stop]. Returns their names."""
    names = {event.target, *(m.lower() for m in finder.members(event.target))}
    stopped = []
    for p in list(placed):
        left = p.start + audio.seconds(p.audio) - at
        if p.kind != "sound" or left <= 0 or (event.target != "all" and not names & {p.label.lower(), Path(p.label).stem.lower()}):
            continue
        if event.target == "all" and (left <= RINGS_OUT or p.start >= at):
            continue
        stopped.append(p.label)
        keep = int((at - p.start) * SAMPLE_RATE)
        if keep <= 0:
            placed.remove(p)
            continue
        fade = min(DEFAULT_STOP_FADE if event.fade_out is None else event.fade_out, keep / SAMPLE_RATE)
        p.audio = p.audio[:keep]
        p.dry = None if p.dry is None else p.dry[:keep]
        p.options = dataclasses.replace(p.options, fade_out=fade)
        if p.source is None:   # one with a source is faded when it is put on the stage
            p.audio = audio.fade(p.audio, 0.0, fade)
    return list(dict.fromkeys(stopped))


def _end_after_words(item, last_words, others_stop, notes, log):
    """Choose where in a piece of music to begin, so that its own last notes come the wanted time after the last words."""
    full = audio.seconds(item.audio)
    levels = mixcheck._block_levels(item.audio)
    full = min(full, (np.nonzero(levels > levels.max() - 50)[0][-1] + 1) / 20)   # leaving out silence at its end
    needed = last_words + item.options.end_after - item.start
    if item.end < last_words:
        notes.append((item.end, f"The music {item.name} was told to end after the last words, but something stops it before them."))
        return
    if needed <= 0:
        notes.append((item.start, f"The music {item.name} starts too late to end {item.options.end_after:g} seconds after the last words."))
        needed = min(full, item.options.end_after or full)
    if needed > full:
        notes.append((item.start, f"The music {item.name} is only {full:.0f} seconds long, so it ends {needed - full:.0f} seconds sooner "
                      "than you asked. Start it later, or choose a longer piece."))
    skip = max(0.0, full - needed)
    if skip:
        around = np.arange(max(0, int((skip - QUIET_SPOT) * 20)), min(len(levels) - 6, int((skip + QUIET_SPOT) * 20)) + 1)
        if len(around):
            loud = [np.mean(10 ** (levels[i:i + 6] / 10)) for i in around]
            skip = float(around[int(np.argmin(loud))]) / 20
    item.audio = item.audio[int(skip * SAMPLE_RATE):int(full * SAMPLE_RATE)]
    item.end, item.fade_out = item.start + audio.seconds(item.audio), 0.05
    log.append(f"{_fmt_time(item.end)}  [{item.name} reaches its end, {item.end - last_words:.0f} seconds after the last words. "
               f"It began {skip:.1f} seconds into the piece]")
    if item.end > others_stop + 1:
        notes.append((others_stop, f"The other sounds are over {item.end - others_stop:.0f} seconds before the music ends. "
                      "Make the last pause longer if they should go on under it."))


def _timing_notes(placed, finished, moves, said, twice):
    sounds = [timing.Heard(p.start, p.start + audio.seconds(p.audio), p.label, p.scene) for p in placed if p.kind == "sound"]
    loops = [timing.Heard(item.start, item.end, item.name, None) for item in finished if _gapped(item.options)]
    return timing.walk_notes(moves) + timing.mention_notes(timing.runs(sounds, loops), said) + timing.count_notes(said, sounds) \
        + house_rules.repeats(sounds, twice)


def _stage_notes(world, total, placed, moves, said, scenes):
    """Problems with where people are. The world has to be finished first."""
    made = [(p.start, p.start + _goes_quiet(p.audio), p.label, world.spoken(p.source.character))
            for p in placed if p.kind == "sound" and p.source and p.source.character]
    times = np.arange(0.0, total, POSITION_STEP)
    where = {world.spoken(key): list(zip(*world._track(key, times))) for key in world.tracks}
    cuts = [entry[0] for entry in world.listening[1:]]
    return timing.carried_notes(made, moves) + timing.jump_notes(where, moves, said, cuts, [t for t, _, _ in scenes])


def _foreseen(placed, world, total, placer, wear_at, notes, moves, said, finished, scenes, twice):
    """What the Mix check would say about the walks, the timing and the loudness of each line and sound."""
    if world.here:
        world.finish(total + 1)
        notes = notes + _stage_notes(world, total, placed, moves, said, scenes)
    notes = notes + _timing_notes(placed, finished, moves, said, twice)
    levels = {"speech": [], "sound": []}
    for p in placed:
        if p.kind not in levels:
            continue
        clip = p.audio[:SAMPLE_RATE] if p.kind == "speech" else p.audio   # a second of a voice is enough to know its level
        if world.here and p.source:
            wear_at(p.start)
            clip = _on_stage(clip, p.source, world, p.start, p.options, placer, p.kind)
        levels[p.kind].append((p.start, mixcheck.level(clip), p.label))
    if levels["speech"]:
        voice = float(np.median([lv for _, lv, _ in levels["speech"]]))
        notes = notes + mixcheck.loudness_notes(levels["speech"], levels["sound"], voice)
    words = {s.label: s.text for s in said}
    return sorted((at, " ".join([text] + [f'({label} says "{words[label]}")' for label in words if f"{label} is" in text]))
                  for at, text in notes + world.notes)


POSITION_STEP = 0.5   # seconds between the positions saved for  where <film> --at


def _save_positions(world, total, said, path):
    """Where everyone is heard from, every half second, so  where <film> --at 1:20  can say it without making the film."""
    times = np.arange(0.0, total + POSITION_STEP, POSITION_STEP)
    people = {}
    for key in world.tracks:
        angle, distance, wall, level = world.heard(stage.Source(character=key), 0.0, total + POSITION_STEP)
        index = np.minimum((times * stage.RATE).astype(int), len(angle) - 1)
        poses = stage._steps_at(world.poses.get(key) or [(0.0, "standing")], times, "standing")
        people[world.spoken(key)] = [
            [round((float(angle[i]) + 180) % 360 - 180, 1), round(float(distance[i]), 2), round(float(wall[i]), 2), round(float(level[i]), 2),
             world.places[world.place_of(key, float(t))].name, pose] for i, t, pose in zip(index, times, poses)]
    listening = [[t, mode, world.spoken(value) if mode != "fixed" else None, world.places[place].name if place else None]
                 for t, mode, value, _, place in world.listening]
    Path(path).parent.mkdir(parents=True, exist_ok=True)   # a new film has no output folder yet
    Path(path).write_text(json.dumps({"step": POSITION_STEP, "people": people, "listening": listening,
                                      "said": [[s.start, s.end, s.label, s.text] for s in said]}), encoding="utf-8")


def _ducked(item):
    """Music dips under speech unless told "no duck"; other sounds only if told "duck"."""
    return item.options.duck if item.options.duck is not None else item.channel == "music"


def _gapped(opts):
    """A loop that repeats every so many seconds, with quiet between, rather than going round with no gap."""
    return bool(opts.loop and opts.every and opts.movement is None)


def _chapters(scenes):
    """A chapter for each scene, as [(when it starts, name)]. Anything before the first scene is a chapter too."""
    out = {round(max(0.0, t), 3): name or "Scene" for t, name, _ in scenes}   # two at the same moment: the last one counts
    if not out:
        return []
    if min(out) > 1:
        out[0.0] = "Start"
    chapters = sorted(out.items())
    return [(0.0, chapters[0][1])] + chapters[1:]


def _cue_words(cue):
    if cue.action == "ears":
        return f"now heard through the {cue.name} ears"
    if cue.action == "reverb":
        return f"reverb: {cue.name}" + (f", {cue.words['room'].in_words()}" if cue.words["room"] else "")
    if cue.action == "pose":
        return f"{cue.name} is {cue.words['pose']}"
    if cue.action == "face":
        return f"{cue.name} turns to {cue.words.get('to') or f'angle {cue.options.angle:.0f}'}"
    to = cue.words.get("to")
    where = f" at {to}" if to else "" if cue.options.angle is None and cue.options.distance is None else \
        f" at angle {cue.options.angle or 0:.0f}, distance {cue.options.distance or 1:g}"
    return f"{cue.action}: {cue.name}{where}"


def _notice_jump(heard_at, notes, key, name, opts, source, start, scene):
    """Note it when someone is suddenly heard from somewhere else without walking there."""
    if source or opts.movement:
        heard_at.pop(key, None)
        return
    angle, distance = opts.angle or 0.0, opts.distance or 1.0
    before = heard_at.get(key)
    heard_at[key] = (scene, angle, distance)
    if before and before[0] == scene:
        turn = abs((angle - before[1] + 180) % 360 - 180)
        if turn > 60 or max(distance, before[2]) / min(distance, before[2]) > 2:
            notes.append((start, f"{name} is suddenly heard from somewhere else, with no footsteps. "
                          "Add a walk or a move if they went there."))


def _emitter_running(world, key, cue, finder, t):
    """Start an emitter: a loop with no gaps, from its spot or filling its place."""
    emitter = world.emitters[key]
    opts = emitter.options
    if cue.action == "start":
        opts = opts.combined_with(cue.options)
        opts.fade_in = cue.options.fade_in or emitter.options.fade_in
        opts.skip, opts.length = emitter.options.skip, emitter.options.length
        opts.fade_out = emitter.options.fade_out
    else:  # it was already going before we got here, so let it arrive with the place
        opts = opts.combined_with(Options())
        opts.skip, opts.length, opts.fade_out = (getattr(emitter.options, k) for k in ("skip", "length", "fade_out"))
        opts.fade_in = emitter.options.fade_in or 1.0
        t = max(0.0, t - 0.5)
    opts.loop = not emitter.options.once
    clip = effects.apply(audio.trim(finder.find(emitter.sound), opts.skip, opts.length), opts.effects)
    return Running(key, emitter.sound, t, clip, opts,
                   fade_out=opts.fade_out if opts.fade_out is not None else DEFAULT_STOP_FADE,
                   source=world.find(emitter.target) if emitter.target else None,
                   fills=emitter.place if not emitter.target else None)


def _fill_place(clip, place, world, start, placer):
    """A sound all around the listener while they are in its place, heard from there when they aren't."""
    inside = world.inside(place, start, audio.seconds(clip))
    if inside.all():
        return clip
    middle = stage.Source(position=world.places[place].origin, place=place)
    outside = placer.place(clip, *world.heard(middle, start, audio.seconds(clip)))
    share = effects.envelope(inside, len(clip))
    return clip * share + outside * (1 - share)


def _up(opts, source, world, start, clip, on_floor=False):
    """How high something is heard: what the script says, or what the shapes of the place make it."""
    return opts.up if opts.up is not None else world.height(source, start, audio.seconds(clip), on_floor)


def _on_stage(clip, source, world, start, opts, placer, kind):
    if kind == "speech" and source.character:
        turned = world.back_turned(source.character, start, audio.seconds(clip))
        if turned.any():
            share = effects.envelope(turned, len(clip))
            clip = clip * (1 - share) + effects.turned_away(clip) * share
    clip = placer.place(clip, *world.heard(source, start, audio.seconds(clip)),
                        up=_up(opts, source, world, start, clip, kind == "step"), size=opts.size)
    return audio.fade(clip, opts.fade_in, opts.fade_out or 0.0)


def _raw(clip, opts):
    """Everything a clip's options ask for, except where it is heard from."""
    if opts.reverse:
        clip = clip[::-1]
    return (effects.apply(clip, opts.effects) * opts.gain).astype(np.float32)


def _side(clip, opts, placer, source=None):
    """Put a clip where its options say. A clip with a source is positioned later, on the stage."""
    if source is None:
        clip = placer.put(clip, opts)
        clip = audio.fade(clip, opts.fade_in, opts.fade_out or 0.0)
    return clip


def _answers(p, world, placer, share):
    """The reverb of a sound, as more Placed sounds. The place it is made in answers it, which we hear all around
    if we are there too, or coming through the doorway if we aren't. Then our own place answers
    whatever comes in from outside. Anyone with no place or direction, such as a narrator, gets none."""
    opts = p.options
    if NOT_IN_THE_ROOM & set(opts.effects) or not (p.source or opts.says_where() or opts.up is not None):
        return []
    seconds, out = audio.seconds(p.audio), []
    dry = audio.fade(p.dry, opts.fade_in, opts.fade_out or 0.0).mean(axis=1)
    if p.source:
        angle = world.heard(p.source, p.start, seconds)[0]
        up = _up(opts, p.source, world, p.start, p.audio, p.kind == "step")
    else:
        angle, up = np.full(2, float(opts.angle or 0.0)), opts.up
    for place, theirs, ours in world.whose_places(p.source, p.start, seconds):
        room = world.reverb_of(place, p.start)
        if room is None or room.amount * share <= 0:
            continue
        room = room.changed(amount=room.amount * share)
        if theirs.any():
            said = dry * effects.envelope(theirs, len(dry))[:, 0]
            first = _first_reflections(p, world, placer, place, room, said)
            wet = placer.room(said, angle, up, room if first is None else room.changed(amount=room.amount * (1 - acoustics.EARLY) ** 0.5))
            if wet is None:
                return []
            if first is not None:
                wet = wet.copy()
                wet[:len(first)] += first[:len(wet)]
            here = effects.envelope(world.inside(place, p.start, audio.seconds(wet)), len(wet))
            sound = wet * here
            if here.min() < 1 and p.source:
                # 1.2 makes up for what is lost by folding the two ears into one.
                beyond = np.repeat(wet.mean(axis=1, keepdims=True) * 1.2, 2, axis=1) * (1 - here)
                sound = sound + placer.place(beyond, *world.heard(p.source, p.start, audio.seconds(wet)))
            out.append(Placed(p.start, sound.astype(np.float32), "room", p.label, p.scene))
        coming_in = ours * (1 - theirs)
        if p.source and coming_in.any():
            wet = placer.room(p.audio.mean(axis=1) * effects.envelope(coming_in, len(p.audio))[:, 0], angle, up, room)
            if wet is None:
                return []
            out.append(Placed(p.start, wet, "room", p.label, p.scene))
    return out


def _first_reflections(p, world, placer, place, room, said):
    """What comes straight back from the walls, floor and ceiling of a real room, or None if there is none to hear. Together with
    the rest of the reverb it is about as strong as the ordinary reverb of a hallway, so a real room is never too much."""
    if room.shape is None or p.source is None or not hasattr(placer, "reflections"):
        return None
    found = world.reflections(place, room.shape, p.source, p.start, audio.seconds(p.audio))
    if found is None:
        return None
    usual = acoustics.usual_gain(room.shape)
    together = np.sqrt((found.gain ** 2).sum(axis=0))
    found.gain = found.gain * np.minimum(1, 1.4 * usual / together)      # right beside a wall
    return placer.reflections(said, found, room.amount / 100 * acoustics.EARLY ** 0.5 * acoustics.SOFTER / usual)


_CHANNEL_NAMES = ("music", "ambience", "background")


def _long_enough(steps, pace, needed):
    """Steps and pace for a walk that lasts about needed seconds: a slower pace first, then more steps."""
    if steps < 2 or needed <= (steps - 1) * pace + 0.1:
        return steps, pace
    slower = min(MAX_TALKING_PACE, needed / (steps - 1))
    return min(MAX_TALKING_STEPS, max(steps, math.ceil(needed / slower) + 1)), round(slower, 3)


def _move_steps(event, walked, finder, start, turn):
    """The footsteps of a move. Like _walk, but the stage says where each one is heard from."""
    if not walked.sound and not walked.floors:
        return []
    opts = event.options
    rng = random.Random(zlib.crc32(f"{walked.sound}:{event.line_number}:{turn}".encode()))
    clips = []
    if walked.floors:   # each step sounds like what it lands on
        orders = {floor: iter(_step_order(finder.steps(floor), walked.steps, rng)) for floor in dict.fromkeys(walked.floors) if floor}
        order = [next(orders[floor]) if floor else None for floor in walked.floors]
    else:
        order = _step_order(finder.steps(walked.sound), walked.steps, rng)
    for i, name in enumerate(order):
        if name is None:
            continue
        clip = audio.trim(finder.find(name), opts.skip, opts.length)
        clip = effects.apply(clip, opts.effects) * opts.gain * rng.uniform(0.85, 1.1)
        when = start + i * walked.pace + (rng.uniform(-0.04, 0.04) * walked.pace if i else 0.0)
        clips.append((when, clip.astype(np.float32)))
    return clips


def _step_order(names, count, rng):
    """count step files in a shuffled order, with no file twice in a row."""
    order = []
    while len(order) < count:
        batch = names[:]
        rng.shuffle(batch)
        if order and len(batch) > 1 and batch[0] == order[-1]:
            batch.append(batch.pop(0))
        order += batch
    return order[:count]


def _walk(event, finder, start, placer):
    """Lay out the footsteps of a walk. Returns [(start, clip, the clip before it was given a side, its options)].

    The steps go from the from angle and distance to the angle and distance, using the
    step files in a shuffled order with no file twice in a row. Timing and loudness vary
    a little, like real walking, and the last steps slow down as the walker arrives.
    The same script line always gives the same steps."""
    opts = event.options
    names = finder.steps(event.name)
    rng = random.Random(zlib.crc32(f"{event.name}:{event.line_number}".encode()))
    count = opts.steps or WALK_STEPS
    pace = opts.pace or WALK_PACE
    end_angle = opts.angle if opts.angle is not None else 0.0
    end_distance = opts.distance if opts.distance is not None else 1.0
    from_angle = opts.from_angle if opts.from_angle is not None else end_angle
    from_distance = opts.from_distance if opts.from_distance is not None else end_distance

    order = _step_order(names, count, rng)
    steps = []
    when = start
    for i in range(count):
        share = i / (count - 1) if count > 1 else 1.0
        step_opts = type(opts)(**{k: getattr(opts, k) for k in opts.__dataclass_fields__})
        step_opts.angle = from_angle + (end_angle - from_angle) * share
        step_opts.distance = from_distance + (end_distance - from_distance) * share
        step_opts.movement = None
        step_opts.gain = opts.gain * rng.uniform(0.85, 1.1)
        dry = _raw(audio.trim(finder.find(order[i]), opts.skip, opts.length), step_opts)
        steps.append((when, _side(dry, step_opts, placer), dry, step_opts))
        gap = pace * rng.uniform(0.92, 1.08)
        if i >= count - 3:  # slowing down to stop
            gap *= 1.12 if i == count - 3 else 1.25
        when += gap
    return steps


def _default_level(channel):
    # Background sounds sit under the voices unless the script sets a volume.
    return {"music": 0.5, "ambience": 0.45, "background": 0.45}.get(channel, 1.0)


def _add(mix, clip, start):
    i = int(round(start * SAMPLE_RATE))
    if i < 0:
        clip, i = clip[-i:], 0
    piece = clip[: max(0, len(mix) - i)]
    mix[i:i + len(piece)] += piece


def _duck_envelope(spans, n):
    """0 when nobody speaks, 1 while someone speaks, with smooth changes."""
    block = SAMPLE_RATE // 100  # 10 ms steps
    blocks = n // block + 2
    speaking = np.zeros(blocks)
    for start, end in spans:
        speaking[int(start * 100):int(end * 100) + 1] = 1.0
    kernel = np.ones(30) / 30  # changes take about 0.3 seconds
    smooth = np.clip(np.convolve(speaking, kernel, mode="same") * 2, 0, 1)
    return np.repeat(smooth, block)[:n].astype(np.float32)


def _dip(clip, speaking):
    """Music made to leave room for speech: quieter, most of all where words are."""
    if not speaking.any() or len(clip) < 100:
        return clip
    words = sosfiltfilt(butter(2, WORDS, btype="bandpass", fs=SAMPLE_RATE, output="sos"), clip, axis=0).astype(np.float32)
    speaking = speaking[:, None]
    return clip * (1 - (1 - DUCK_LEVEL) * speaking) - words * ((DUCK_LEVEL - DUCK_WORDS) * speaking)


def safe_filename(title):
    cleaned = re.sub(r'[<>:"/\\|?*]', "", title).strip(" .")
    return cleaned or "film"
