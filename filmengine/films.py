"""Finding, creating and making films. Shared by the command line and the app."""

import difflib
from pathlib import Path

from . import audio
from .errors import FilmError, ScriptErrors, ScriptProblem
from .paths import FILMS_DIR, TEMPLATE


def list_films():
    if not FILMS_DIR.exists():
        return []
    return sorted(f.name for f in FILMS_DIR.iterdir() if f.is_dir())


def find_script(name):
    """A film's script from its folder name, a folder path or a script path."""
    if not name:
        raise FilmError("Tell me which film. For example:  Make a film.bat  the-lighthouse")
    given = Path(name.strip().strip('"'))
    if given.is_file():
        return given.resolve()
    if given.is_dir():
        return script_in(given)
    for folder_name in list_films():
        if folder_name.lower() == name.strip().lower():
            return script_in(FILMS_DIR / folder_name)
    names = list_films()
    close = difflib.get_close_matches(name.lower(), [n.lower() for n in names], n=1, cutoff=0.5)
    message = f'There is no film called "{name}" in the films folder.'
    if close:
        message += f" Did you mean {close[0]}?"
    elif names:
        message += " The films are: " + ", ".join(names) + "."
    raise FilmError(message)


def script_in(folder):
    folder = Path(folder).resolve()
    if (folder / "script.txt").exists():
        return folder / "script.txt"
    texts = [f for f in folder.glob("*.txt") if "timeline" not in f.name.lower() and f.name.lower() != "lines.txt"]
    if len(texts) == 1:
        return texts[0]
    raise FilmError(f"The folder {folder.name} needs a file called script.txt with the film's script in it.")


def create_film(name):
    """Make a new film folder with a starter script. Returns the script's path."""
    name = name.strip()
    if not name:
        raise FilmError("Give the new film a name, for example: the haunted house")
    folder_name = "-".join(name.lower().split())
    if any(c in folder_name for c in '<>:"/\\|?*'):
        raise FilmError('A film name can\'t have any of these in it:  < > : " / \\ | ? *')
    folder = FILMS_DIR / folder_name
    if folder.exists():
        raise FilmError(f"There is already a film called {folder_name}. Pick another name.")
    (folder / "sounds").mkdir(parents=True)
    (folder / "sounds" / "put this film's sound files here.txt").write_text(
        "Put sound files for this film in this folder (wav, mp3, ogg or flac).\n"
        "In the script, use the file name without the ending, for example [sound: door-slam]\n",
        encoding="utf-8")
    template = TEMPLATE.read_text(encoding="utf-8").replace("{title}", name.title())
    script = folder / "script.txt"
    script.write_text(template, encoding="utf-8")
    return script


def make_film(script_path, say=print, wav=False, part=None):
    """Read and make a film. Returns (written files, length in seconds). part is a render.Part, to make only
    some of it. That goes in output/parts and leaves the finished film alone."""
    from . import render
    from .script import parse_script

    script = parse_script(script_path)
    formats = ["wav"] if wav else script.formats
    base = Path(script_path).parent / "output" / render.safe_filename(script.title)
    return render.render(script, base, formats, say=say, part=part)


def check_film(script_path):
    """Look for problems. Returns the parsed script, with what is worth checking in worth_checking, as (line number,
    words), and in foreseen, as (about when in the film, words). Raises ScriptErrors."""
    from . import render
    from .script import parse_script

    script = parse_script(script_path)
    script.foreseen = render.foresee(script)
    return script


def describe_stage(script_path, line_number=None):
    """Where everyone and everything is after a line of the script, in plain sentences."""
    from . import render
    from .script import parse_script

    world, problems = render.rehearse(parse_script(script_path), line_number)
    if problems:
        raise ScriptErrors(problems)
    return "\n".join(world.describe(world.time, sorted(world.playing.values())))


def describe_moment(script_path, when):
    """Where everyone is heard from at a moment of the finished film, such as "1:20", from what the last make saved."""
    import json
    import re

    from .render import safe_filename
    from .script import parse_script
    from .stage import in_words

    match = re.fullmatch(r"\s*(?:(\d+):)?(\d+(?:\.\d+)?)\s*", when or "")
    if not match:
        raise FilmError(f'Give the time as minutes and seconds, such as 1:20, or as seconds, such as 80. "{when}" is not a time.')
    t = int(match.group(1) or 0) * 60 + float(match.group(2))
    script = parse_script(script_path)
    saved = script_path.parent / "output" / f"{safe_filename(script.title)} - positions.json"
    if not saved.is_file():
        raise FilmError("Make the whole film first. Where everyone is at each moment is saved when it is made.")
    data = json.loads(saved.read_text(encoding="utf-8"))
    first = next(iter(data["people"].values()), [])
    if t > len(first) * data["step"]:
        raise FilmError(f"The film is only {len(first) * data['step'] / 60:.0f} minutes long.")
    i = min(int(round(t / data["step"])), len(first) - 1)
    minutes, seconds = divmod(t, 60)
    out = [f"At {int(minutes)}:{seconds:04.1f}:"]
    heard = [x for x in data["listening"] if x[0] <= t + 1e-6]
    if heard:
        _, mode, who, place = heard[-1]
        out.append({"follow": f"We hear through {who}'s ears.", "with": f"We are in the middle of the room {who} is in."}.get(
            mode, f"We listen from a fixed place in {place}."))
    for line in data["said"]:
        if line[0] <= t <= line[1]:
            out.append(f"Being said: {line[2]}: {line[3]}")
    for name, track in data["people"].items():
        angle, distance, wall, level, place, pose = track[i]
        where = "too far away to be heard" if level <= 0 else (
            f"{in_words(angle, distance)} (angle {angle:.0f}, distance {distance:.1f})" + (", behind a closed door" if wall > 0.5 else ""))
        out.append(f"{name}: {where}, in {place}" + ("" if pose == "standing" else f", {pose}") + ".")
    return "\n".join(out)


def describe_map(name, start=None, end=None):
    """A map in words: its rooms, what is around one thing in it, or the way from one thing to another."""
    from . import maps
    from .expand import find_shared
    from .script import read_text

    given = Path(name.strip().strip('"'))
    path = given if given.is_file() else find_shared(f"{name} map", FILMS_DIR / "map" / "script.txt") or find_shared(
        name, FILMS_DIR / "map" / "script.txt")
    if path is None:
        raise FilmError(f'I can\'t find a map called "{name}". Maps are text files in the films folder or in film notes.')
    lines = read_text(path).splitlines()
    problems = []
    plan = maps.read_map(lines, lambda number, message: problems.append(ScriptProblem(number, lines[number - 1], message)))
    if problems:
        raise ScriptErrors(sorted(problems, key=lambda p: p.line_number))
    try:
        if start and end:
            return "\n".join(maps.way(plan, start, end))
        if start or end:
            return "\n".join(maps.view(plan, start or end))
    except maps.MapError as e:
        raise FilmError(str(e))
    out = maps.tour(plan)
    notes = maps.survey(plan)
    out += ["", "Worth checking:"] + [f"Line {number}: {words}" for number, words in notes] if notes else ["", "No problems found in the map."]
    return "\n".join(out)


def stage_names(text, script_path, line_number=None):
    """What the window can offer in its lists: the names set up in a script that may still have
    mistakes in it. Returns {"characters", "places", "spots", "doors", "emitters", "actions"}."""
    from .expand import Expander
    from .script import CAST_LINE, CUE, read_text

    found = {k: [] for k in ("characters", "places", "spots", "doors", "emitters", "actions")}
    lines = text.splitlines()
    expander = Expander(script_path, read_text, lambda source, message: None)
    kinds = {"place": "places", "object": "spots", "spot": "spots", "door": "doors", "emitter": "emitters", "item": "spots"}
    for source in expander.run(lines):
        line = source.text.strip()
        if line.startswith("["):
            match = CUE.match(line.strip("[]").strip())
            if match and match.group(1).lower() in kinds:
                found[kinds[match.group(1).lower()]].append(match.group(2).split(",")[0].strip())
        elif CAST_LINE.match(line) and not line.startswith(("#", "//")):
            found["characters"].append(CAST_LINE.match(line).group(1).strip())
    found["actions"] = [(a.name, list(a.holes)) for a in expander.actions.values()]
    for key in set(kinds.values()):
        found[key] = list({name.lower(): name for name in reversed(found[key])}.values())[::-1]
    return found


def voice_sample(voice, text="", style=""):
    """Make a short sample of a voice, with optional styles. Returns the file's path."""
    from . import effects, render, tts, voices
    from .paths import CACHE_DIR
    from .script import OptionError, parse_options

    full = voices.resolve(voice)
    text = text.strip() or f"Hello. My name is {voices.short_name(full)}. This is how I sound."
    try:
        opts = parse_options(style)
    except OptionError as e:
        raise FilmError(str(e))
    request = (text, full, opts.rate, opts.pitch, opts.feeling)
    clip = effects.apply(audio.load(tts.synthesize([request])[request]), opts.effects)
    clip = render.placed_in_3d(lambda placer: placer.put(clip, opts), 
                               lambda problem: print(f"Warning: OpenAL did not work, so this uses the old sound. {problem}")) * opts.gain
    return audio.save(clip, CACHE_DIR / "try-a-voice.mp3")


def finished_files(folder):
    """The film's finished audio files, newest first."""
    output = Path(folder) / "output"
    if not output.is_dir():
        return []
    files = [f for f in output.iterdir() if f.suffix.lower() in audio.AUDIO_EXTENSIONS]
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)
