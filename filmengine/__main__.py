"""Command line for the film engine. The .bat files in the films folder call this.

    python -m filmengine make <film>        make the audio file for a film
    python -m filmengine make <film> --scene kitchen    make only one scene, by name or number
    python -m filmengine make <film> --lines 40 60      make only some lines of the script
    python -m filmengine check <film>       look for mistakes without making the film, then start fetching its voices
    python -m filmengine where <film> [line]  say where everyone is after a line of the script
    python -m filmengine where <film> --at 1:20  say where everyone is heard at a moment of the finished film
    python -m filmengine map <map>          describe a map in words, and look for mistakes in it
    python -m filmengine map <map> --from stove           what is around something
    python -m filmengine map <map> --from bed --to stove  the way from one thing to another
    python -m filmengine sound-check        see if 3D sound works on this computer
    python -m filmengine ears [name]        list the heads films can be heard through, or choose one
    python -m filmengine new <name>         start a new film from the template
    python -m filmengine voices [words]     list voices, e.g. "british female"
    python -m filmengine try <voice> [text] [--style "whisper, echo"]
    python -m filmengine voices-off         close the local voice software
    python -m filmengine sounds             list built-in and shared sounds
    python -m filmengine index-sounds       scan the shared sounds, so they can be found by description
    python -m filmengine find-sound <words>  find sounds by what they sound like
    python -m filmengine words              list every style, effect and option word
"""

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

from .errors import FilmError
from .films import check_film, create_film, find_script, list_films, make_film
from .paths import CACHE_DIR, ROOT, SHARED_SOUNDS_DIR

ACCENTS = {"american": "en-US", "us": "en-US", "british": "en-GB", "english": "en-GB", "uk": "en-GB",
           "australian": "en-AU", "irish": "en-IE", "canadian": "en-CA", "indian": "en-IN",
           "scottish": "en-GB", "new zealand": "en-NZ", "kiwi": "en-NZ", "south african": "en-ZA"}


def cmd_make(args):
    path = find_script(args.film)
    print(f"Reading {path.parent.name}/{path.name}")
    started = time.time()
    part = None
    if args.scene or args.lines:
        from .render import Part
        part = Part(scene=args.scene, lines=tuple(args.lines) if args.lines else None)
    written, length = make_film(path, wav=args.wav, part=part)
    minutes, seconds = divmod(int(round(length)), 60)
    print()
    print(f"Done. {'This part' if part else 'The film'} is {minutes} minutes {seconds} seconds long.")
    for file in written:
        print(f"Saved as: {file}")
    if part:
        print("The finished film was left as it was.")
    else:
        print(f"A list of what happens when is in: output/{written[0].stem} - timeline.txt")
        print("Every line with its id is in lines.txt, next to the script.")
    print(f"(That took {time.time() - started:.0f} seconds.)")
    if args.play:
        os.startfile(written[0])
    elif args.ask_play:
        try:
            answer = input("\nDo you want to listen to it now? Type y and press Enter, or just press Enter to skip: ")
        except EOFError:
            answer = ""
        if answer.strip().lower().startswith("y"):
            os.startfile(written[0])


def cmd_speak_early(args):
    from .render import speak_early
    from .script import parse_script

    speak_early(parse_script(Path(args.script)))


def cmd_check(args):
    from . import tts
    from .script import Line

    path = find_script(args.film)
    script = check_film(path)
    tts.start_early(path)
    lines = sum(isinstance(e, Line) for e in script.events)
    print(f'"{script.title}" looks good. {len(script.cast)} characters and {lines} spoken lines. No problems found.')
    if script.worth_checking:
        print("\nWorth checking, in case it isn't what you meant:")
        for line, words in script.worth_checking:
            print(f"Line {line}: {words}")
    if script.foreseen:
        print("\nLikely in the finished film, at about these times:")
        for at, words in script.foreseen:
            print(f"{int(at // 60)}:{int(at % 60):02d}  {words}")


def cmd_where(args):
    from .films import describe_moment, describe_stage

    if args.at:
        print(describe_moment(find_script(args.film), args.at))
    else:
        print(describe_stage(find_script(args.film), args.line))


def cmd_map(args):
    from .films import describe_map

    print(describe_map(args.map, args.start, args.end))


def cmd_sound_check(args):
    from . import openal3d

    if args.inside:  # the process that may crash; works_here() is waiting for its answer
        try:
            openal3d.self_test()
        except openal3d.OpenALError as e:
            raise FilmError(str(e))
        return
    problem = openal3d.works_here()
    if problem:
        raise FilmError(f"Warning: OpenAL does not work on this computer, so films will use the old left and right sound instead of 3D. {problem}")
    print("3D sound works on this computer.")
    from . import steam

    print("Steam Audio works on this computer." if steam.ready() else
          "Steam Audio isn't installed, so furniture in the way is worked out more simply. To add it, run:  filmengine\\run.bat steam-audio")


def cmd_steam_audio(args):
    from . import steam

    if args.inside:  # the process that may crash; steam.install() is waiting for its answer
        try:
            steam.self_test()
        except steam.SteamError as e:
            raise FilmError(str(e))
        return
    steam.install()


def cmd_ears(args):
    from . import openal3d
    from .paths import EARS_FILE

    known = openal3d.heads()
    if args.name:
        name = args.name.strip().lower()
        if name not in known:
            raise FilmError(f'I don\'t know the ears "{args.name}". You can use: ' + ", ".join(known) + ".")
        EARS_FILE.write_text(name + "\n", encoding="utf-8")
        print(f"Films made from now on are heard through the {name} ears, unless their script names others.")
        return
    print("Ears you can use: " + ", ".join(known))
    print(f"Chosen now: {openal3d.chosen_head()}")
    print("To choose, add a name, such as:  filmengine\\run.bat ears studio")


def cmd_new(args):
    script = create_film(" ".join(args.name))
    folder_name = script.parent.name
    print(f"Made a new film folder: films/{folder_name}")
    print(f"Open films/{folder_name}/script.txt to write the script.")
    if args.open:
        os.startfile(script)


def cmd_voices(args):
    from . import local_voices, piper_voices, voices

    words = " ".join(args.words).lower()
    if piper_voices.names():
        print("Piper voices on this computer: " + ", ".join(f"Piper {n}" for n in piper_voices.names()) + "\n")
    if local_voices.names():
        print("Local voices on this computer: " + ", ".join(f"Local {n}" for n in local_voices.names()) + "\n")
    all_v = voices.all_voices(refresh=args.refresh)
    chosen = all_v
    if "all" not in words.split():
        locales = {loc for word, loc in ACCENTS.items() if word in words}
        codes = {w for w in words.split() if "-" in w}
        if codes:
            chosen = [v for v in chosen if any(v["locale"].lower().startswith(c.lower()) for c in codes)]
        elif locales:
            chosen = [v for v in chosen if v["locale"] in locales]
        else:
            chosen = [v for v in chosen if v["locale"].startswith("en-")]
        if "female" in words or "woman" in words:
            chosen = [v for v in chosen if v["gender"].lower() == "female"]
        elif "male" in words or "man" in words:
            chosen = [v for v in chosen if v["gender"].lower() == "male"]
    chosen = sorted(chosen, key=lambda v: (v["locale"], v["name"]))
    print(f"{len(chosen)} voices. In a script you can use the full name or the short name.")
    print('Try one with:  Try a voice.bat  then type the short name.\n')
    for v in chosen:
        print(voices.describe(v))


def cmd_try(args):
    from .films import voice_sample

    written = voice_sample(args.voice, " ".join(args.text), args.style)
    print(f"Playing {args.voice}.")
    os.startfile(written)


def cmd_voices_off(args):
    from . import local_voices

    if local_voices.stop():
        print("The voice software is closed and its memory is free.")
    else:
        print("The voice software was not running.")


def cmd_sounds(args):
    from . import audio, builtin_sounds

    print("Built-in sounds (you can use these without any files):")
    for name, (_, description) in builtin_sounds.BUILTIN.items():
        print(f"  {name}: {description}")
    files = sorted(f for f in SHARED_SOUNDS_DIR.rglob("*") if f.suffix.lower() in audio.AUDIO_EXTENSIONS) \
        if SHARED_SOUNDS_DIR.exists() else []
    print(f"\nSound files in the shared sounds folder: {len(files)}")
    for f in files:
        print(f"  {f.stem}   ({f.relative_to(SHARED_SOUNDS_DIR)})")


def cmd_index_sounds(args):
    from . import sound_index

    if args.status:
        done, bad, left = sound_index.status()
        print(f"{done} sounds are done, {left} are still to do, and {bad} were left out.")
        for path, why in sound_index.left_out()[:args.left_out]:
            print(f"  {path}: {why}")
        return
    started = time.time()
    done, bad = sound_index.scan(say=lambda text: print(text, flush=True), again=args.again)
    print(f"Done. {done} sounds can be found by description, and {bad} were left out. That took {(time.time() - started) / 60:.0f} minutes.")


def cmd_find_sound(args):
    from . import sound_index
    from .render import SoundFinder

    folders = sound_index._folders()
    found = sound_index.find(" ".join(args.words), args.count, args.longest, args.shortest, args.dry, args.folder)
    if not found:
        print("No sounds fit that.")
    finder = SoundFinder(SHARED_SOUNDS_DIR)
    for i, sound in enumerate(found, 1):
        name = sound_index.script_name(sound["path"], finder, folders)
        rings = f", rings on for {sound['ring']:.1f} seconds" if sound["ring"] > 0.3 else ", dry"
        print(f"{i}. {name or sound['path'].stem + ' (its name has a comma, so rename it before using it)'}")
        print(f"   {sound['seconds']:.1f} seconds, loudness {sound['loudness'] or -70:.0f}{rings}, match {sound['match'] * 100:.0f}. "
              f"In {sound['path'].parent.name}.")


def cmd_words(args):
    from . import builtin_sounds
    from . import reverb
    from .effects import EFFECTS
    from .openal3d import heads
    from .script import CUE_EXAMPLES, DEED_EXAMPLES, DISTANCE_WORDS, FLAGS, HEIGHT_WORDS, MOVEMENTS, POSITION_WORDS, SIZE_WORDS, SPEECH_STYLES, SYNONYMS

    groups = [
        ("Speaking styles (voices only)", SPEECH_STYLES),
        # Some effects are reached through a speaking style of the same idea, so list them once.
        ("Effects (voices and sounds)", [e for e in EFFECTS if e not in SPEECH_STYLES and e not in SYNONYMS
                                         and e != "drive"]),
        ("Positions", POSITION_WORDS),
        ("Distances", DISTANCE_WORDS),
        ("Heights", list(HEIGHT_WORDS) + ["up 30"]),
        ("Sizes", list(SIZE_WORDS) + ["size 90"]),
        ("Journey settings", ["mph 40 (past ...)", "every 6 (circling)"]),
        ("Movements", MOVEMENTS),
        ("Sound and music options", sorted(FLAGS | {"no duck"})),
        ("Settings with a number", ["crossfade 4", "end 12 after last words", "fade in 2", "fade out 2", "delay 1.5", "after 0.3", "cut in 0.3", "skip 2", "length 3",
                                    "volume 50", "volume -6 db", "gain -6", "rate -10%", "pitch +5hz",
                                    "pan -50", "angle 120", "distance 3"]),
        ("Walk settings (only in [walk: ...])", ["from angle 40", "from distance 2.5", "steps 6", "pace 0.55"]),
        ("Stage lines (Syntax.txt shows how to write each one)", list(CUE_EXAMPLES.values())),
        ("What people can do, after their name, such as [Mara: pick up mug]", DEED_EXAMPLES),
        ("Measurements for objects, spots, doors and walls", ["left 0.5", "right 0.5", "ahead 0.8", "back 0.8",
                                                             "width 0.9", "depth 0.5", "height 0.75", "turned 45"]),
        ("Reverbs for a place, in [reverb: ...]", list(reverb.ROOMS) + [reverb.REAL, "off"]),
        ("Words that change a reverb", list(reverb.WORDS) + ["amount 30", "decay 0.7", "brightness 50", "size 5"]),
        ("Ears, in [ears: ...] or Ears:", heads()),
        ("Kinds of object", ["seat", "bed"]),
        ("Poses", ["standing", "sitting", "lying"]),
        ("Script tools", ["[use: house]", "[map: house]", "[set: name = value]", "[repeat 3]", "[action: name, word]",
                          "[do: name, word = value, 3 times, nowait]", "[end]",
                          "[group: mugs, mug-1, mug-2 volume 60]"]),
        ("Built-in sounds", builtin_sounds.BUILTIN),
    ]
    for title, words in groups:
        print(f"{title}:")
        print("  " + ", ".join(words))
        print()
    print("Other words that mean the same as one above:")
    for word, meaning in sorted(SYNONYMS.items()):
        print(f"  {word} means {meaning}")


def main(argv=None):
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    parser = argparse.ArgumentParser(prog="filmengine", description="Make audio films from scripts.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("make", help="make the audio file for a film")
    p.add_argument("film", nargs="?")
    p.add_argument("--wav", action="store_true", help="save as WAV instead of MP3")
    p.add_argument("--scene", help="make only this scene: its name, or its number")
    p.add_argument("--lines", nargs=2, type=int, metavar=("FIRST", "LAST"), help="make only these lines of the script")
    p.add_argument("--play", action="store_true", help="play it when done")
    p.add_argument("--ask-play", action="store_true", help="ask whether to play it when done")
    p.set_defaults(func=cmd_make)

    p = sub.add_parser("check", help="look for mistakes in a script")
    p.add_argument("film", nargs="?")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("speak-early")   # started by check, by itself
    p.add_argument("script")
    p.set_defaults(func=cmd_speak_early)

    p = sub.add_parser("where", help="say where everyone is after a line of the script")
    p.add_argument("film")
    p.add_argument("line", nargs="?", type=int, help="the line number; leave it out for the end of the film")
    p.add_argument("--at", help="a time in the finished film, such as 1:20, instead of a line")
    p.set_defaults(func=cmd_where)

    p = sub.add_parser("map", help="describe a map in words, and look for mistakes in it")
    p.add_argument("map", help="the name of the map, such as  house map")
    p.add_argument("--from", dest="start", help="say what is around this, or where to walk from")
    p.add_argument("--to", dest="end", help="where to walk to")
    p.set_defaults(func=cmd_map)

    p = sub.add_parser("sound-check", help="see if 3D sound works on this computer (silent)")
    p.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_sound_check)

    p = sub.add_parser("steam-audio", help="download Steam Audio, which works out how furniture hides sounds (silent)")
    p.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_steam_audio)

    p = sub.add_parser("ears", help="list or choose whose ears films are heard through")
    p.add_argument("name", nargs="?")
    p.set_defaults(func=cmd_ears)

    p = sub.add_parser("new", help="start a new film")
    p.add_argument("name", nargs="*")
    p.add_argument("--open", action="store_true", help="open the new script in Notepad")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("voices", help="list voices")
    p.add_argument("words", nargs="*")
    p.add_argument("--refresh", action="store_true", help="download the voice list again")
    p.set_defaults(func=cmd_voices)

    p = sub.add_parser("voices-off", help="close the local voice software and free its memory")
    p.set_defaults(func=cmd_voices_off)

    p = sub.add_parser("try", help="hear a voice")
    p.add_argument("voice")
    p.add_argument("text", nargs="*")
    p.add_argument("--style", default="", help='for example "whisper, echo"')
    p.set_defaults(func=cmd_try)

    p = sub.add_parser("films", help="list the films")
    p.set_defaults(func=lambda a: print("\n".join(list_films()) or "There are no films yet."))

    p = sub.add_parser("sounds", help="list sounds")
    p.set_defaults(func=cmd_sounds)

    p = sub.add_parser("index-sounds", help="scan the shared sounds, so find-sound can search them")
    p.add_argument("--status", action="store_true", help="say how far the scan is")
    p.add_argument("--left-out", type=int, default=0, metavar="N", help="with --status, list this many sounds that couldn't be used")
    p.add_argument("--again", action="store_true", help="try the sounds that were left out once more")
    p.set_defaults(func=cmd_index_sounds)

    p = sub.add_parser("find-sound", help="find sounds by what they sound like")
    p.add_argument("words", nargs="+")
    p.add_argument("--count", type=int, default=10)
    p.add_argument("--longest", type=float, metavar="SECONDS")
    p.add_argument("--shortest", type=float, metavar="SECONDS")
    p.add_argument("--dry", action="store_true", help="only sounds with no echo or ringing after them")
    p.add_argument("--folder", help="only in folders with this in their name")
    p.set_defaults(func=cmd_find_sound)

    p = sub.add_parser("words", help="list every word a script can use in brackets")
    p.set_defaults(func=cmd_words)

    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except FilmError as e:
        print()
        print(e)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 1
    except Exception:
        CACHE_DIR.mkdir(exist_ok=True)
        details = CACHE_DIR / "last-error.txt"
        details.write_text(traceback.format_exc(), encoding="utf-8")
        print("\nSomething went wrong inside the engine. This is not a mistake in your script.")
        print(f"Please send the file {details.relative_to(ROOT)} to the person who looks after the engine.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
