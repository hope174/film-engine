# Film Engine

Turns plain-text scripts into audio films: Edge TTS neural voices (or Windows SAPI voices) for the
characters, plus sound effects, looping music and ambience, voice effects and positional audio.

The person making films should start with `Read me first.txt`, `Syntax.txt` and `Script guide.txt`,
and use `Film Maker.bat` (the window) or the other `.bat` files. AI agents making films follow `AGENTS.md` (`CLAUDE.md` imports it).
This file is for whoever maintains the engine.

## Setup

`Setup.bat` installs Python 3.12 (via winget, if missing), the packages in `requirements.txt`,
and ffmpeg. ffmpeg is optional: without it, MP3 and OGG output are written by libsndfile (through
soundfile), and only wav/mp3/flac/ogg can be read (via miniaudio).

## Film Maker (the window)

`filmengine/app.py` is a wxPython window: a film list, a script editor, a messages box, and menus
for inserting characters, lines, sounds, pauses, stops and scenes, plus make, check and play.
It is built for screen reader users. It only uses native controls (ListBox, TextCtrl, Choice and the
standard dialogs), puts a mnemonic label before every control, gives every action a menu item and
a shortcut, and reports results in dialogs. Making a film runs on a worker thread, and its
progress goes to the messages box through `wx.CallAfter`. When a check fails, the cursor moves to
the first problem line. Launch it with `Film Maker.pyw`, which opens through the pyw launcher, or `Film Maker.bat`,
which finds Python itself. The speed, pitch and volume sliders write `rate`, `pitch` and `volume`
options, and `split_settings` reads them back so a cast line can be edited.

`filmengine/films.py` has the operations the app and the command line share: find, create,
check and make a film, and make a voice sample.

## Command line

All `.bat` files call `filmengine\run.bat`, which finds Python and runs `python -m filmengine`:

    python -m filmengine make <film> [--wav] [--play] [--ask-play]
    python -m filmengine check <film>
    python -m filmengine where <film> [line]
    python -m filmengine sound-check
    python -m filmengine new <name> [--open]
    python -m filmengine voices [british female | en-AU | all] [--refresh]
    python -m filmengine try <voice> [text...] [--style "whisper, echo"]
    python -m filmengine films
    python -m filmengine sounds
    python -m filmengine words
    python -m filmengine.check_syntax_file
    python -m unittest discover tests

`<film>` is a folder name under `films/`, a folder path, or a script path. Exit codes: 0 OK,
1 a problem the user can fix (script, missing film, network), 2 an engine bug.

`words` prints every accepted option word straight from the parser's tables. `check_syntax_file`
runs every labelled example in `Syntax.txt` through the parser and `render.check`, and fails if any
example doesn't behave as labelled. Run it after any change to the script format.

## How it works

1. `script.py` parses the script in two passes (cast lines first, so reserved words such as
   `Title:` can still be character names) into events: `Line`, `Sound`, `Walk`, `StartChannel`,
   `Stop`, `Pause`, `Scene`. All problems are collected and reported together with line numbers.
   `expand.py` runs first. It works out `[use:]`, `[set:]`, `[repeat]`, `[action:]` and `[do:]`, and returns a
   flat list of `Source` lines that remember where they were written, for problem messages. `[do: ..., nowait]`
   is wrapped in `SideStart` and `SideEnd`, which give it its own time cursor.
   `[map:]` is handled there too: `maps.py` reads a building described in plain words and compiles it into ordinary
   `[place:]`, `[walls:]`, `[object:]`, `[spot:]`, `[door:]` and `[area:]` lines, so the stage knows nothing about maps.
   Rooms are positioned through their doors, starting from the first room. `survey`, `tour`, `view` and `way` serve the `map` command.
   Stage lines such as `[place:]` and `[move:]` become `Cue` events.
2. `render.py` resolves voices (`voices.py`) and sounds (`SoundFinder`), synthesises every line
   (`tts.py`, cached in `.cache/speech/` by voice, text, rate and pitch), then walks the events
   with a time cursor. Lines and sounds advance the cursor; `nowait` and `overlap` do not.
   Music, ambience and background are named channels that loop until stopped or the end.
   A `Walk` expands into single steps from a numbered file set (`_walk`), seeded by line number.
   `stage.py` holds the `World`: places, spots, doors, emitters, characters' paths and the listener, in flat
   coordinates. Cues change it during layout. Once the film is laid out, `World.heard` gives the angle,
   distance and wall (closed door) of each placed sound, 100 times a second, and `effects.place_sound`
   applies them. A sound that keeps still goes through `effects.position`, so it is exactly what the same
   angle and distance give when written by hand. `rehearse` runs the cues with no sound, for `check`,
   `where` and F2 in the window.
   `[follow: X]` keeps the listener in the middle of X's room (`"with"`); `closely` puts them at X's ears (`"follow"`).
   `World.check_walks` notes walks that can't be told by ear, since left and right are heard far better than front and back.
   A move sets the walker's facing to `"path"`, so `World._path_heading` turns them along each stretch of the route.
   Companions in `[move: X to Y, Z on the left]` are kept in `World.company`: `World._track` puts them at `_formation`,
   a fixed angle and distance from the leader's heading, and `render` lays out their own steps from `Walked.others`.
   `while talking` makes `render` re-run the move with `_long_enough` steps and pace to cover `talk_after` the move.
   `[put: Z at X, angle .., distance ..]` is measured from X's facing (`World._target`).
   `[avoid: built-in sounds]` makes `render._check` refuse a sound name that has no file.
   `timing.py` adds to the Mix check: doorway stops (`walk_notes`), repeated sounds that stop before a line about them
   (`runs`, `mention_notes`) and counted sounds (`count_notes`), from the moves, lines and sounds `_render` records.
   `carried_notes` finds a sound that goes along with someone who walks off, and `jump_notes` someone who is somewhere new
   without walking, or a change of listener during a line.
   `render.foresee` is `_render` with `plan=True`: it lays out the film without speaking, mixing or saving, with `_stand_in`
   noise of about the right length and loudness for lines not spoken yet. `check` passes on what it finds as `Script.foreseen`.
   A whole-film make saves `<Title> - positions.json` (`_save_positions`), which `where <film> --at 1:20` reads.
   `people.py` holds `Company`, the half of `World` that knows what people carry and whether they are awake. `[Mara: pick up mug]`
   is parsed by `script._parse_person`: walking, turning, sitting and doors become the ordinary cues, and the rest an `act` cue
   for `Company.act`, which raises `StageError` for what can't happen and adds to `World.notes` for what is only odd.
   `rehearse` collects those notes with their lines in `World.noticed`, and `check` passes them on as `Script.worth_checking`.
   `shapes.py` is the geometry for places with `[walls:]` or `[object:]` lines (`World.built`): a visibility-graph
   path around furniture (`way_around`), how much is in the way of a sound (`shade`), and sound coming by way of doors
   (`through_doors`). It is plain numpy with no physics engine and no reflections. `World.heard` folds shade into the
   wall value, `World.height` gives elevation, and `World.back_turned` dulls a voice facing away. Places without
   shapes skip all of it.
   Everything goes through `openal3d.Placer`, which uses OpenAL Soft's HRTF through a loopback device, so it
   needs no sound card and plays nothing. OpenAL does direction only; loudness, distance and doors come from
   `effects.py`. `openal3d.works_here` first tests it in a child process (`sound-check --inside`), and any
   failure falls back to the deprecated stereo panning in `effects.OldPlacer`, with a warning
   (`render.placed_in_3d`). Nothing else may use `OldPlacer`. The DLL, its licence and fixed settings are in `filmengine/openal/`.
3. The mix is summed in float32 at 44.1 kHz stereo. `loudness.py` sets the voices to -18 LUFS (BS.1770, gated), so
   every film is equally loud, and a limiter holds true peaks at -1 dB. `render._dip` ducks music under speech,
   most in 300 to 4,000 Hz where words are. `audio.save` writes the result.

Each render also writes `output/<title> - timeline.txt`, ending with a mix check from `mixcheck.py`
(levels compared with the voices, what the limiter turned down, dead silence), and `lines.txt` (line ids). A file at
`films/<film>/voice/L012.wav` replaces generated line L012, the convention from the earlier
"bat film" project.

Effects are in `effects.py` (`EFFECTS` maps script words to functions; `position` handles angle,
distance and movement). Speaking styles and synonyms are tables at the top of `script.py`.
Built-in procedural sounds are in `builtin_sounds.py`.

`mixcheck.covered_notes` finds words that something covers: `clearness` compares each line with everything else in the mix, in six
bands weighted as in the Speech Intelligibility Index, every 50 ms. Below `CLEAR_ENOUGH` for about a word, the line is listed. This
needs the finished mix, so only a whole-film make does it, not `check`.
`rules.py` reads private rules from `Rules to check.txt`. `[group:]` is kept in `Script.groups`, and `SoundFinder.pick` takes the turns.
`_end_after_words` chooses where music told to `end 12 after last words` begins, once the film is laid out.

### Heads and reverb

`Ears.wear(head)` switches the HRTF by resetting the loopback device, and each head is calibrated once. `average` is
OpenAL's built-in head, and the others are `filmengine/openal/heads/*.mhr`, whose README says how they were made. A film uses its
`Ears:` line, then `ears.txt` (written by the `ears` command, not in git), then `average`. `[ears:]` changes it partway.

`[reverb:]` gives a place a `reverb.Room`, which `reverb.py` turns into settings for OpenAL's EAX reverb. `Ears.room` draws
only the wet sound, with the source silenced by a filter, and scales it so that amount 100 is as much energy as the voice at
distance 1. `render._answers` adds it as extra `Placed` sounds of kind `room`, so the dry sound is never touched and a
film with no reverb is the same as before. A place's reverb surrounds a listener who is in it, and is folded to
mono and placed at the doorway for one who isn't. Beds (music, ambience, emitters) get none.

### Saved pieces, parts and chapters

`pieces.py` keeps finished pieces in `%LOCALAPPDATA%\FilmEngine\pieces` (not in `.cache`, which OneDrive may copy), under a hash of
their inputs and of the code that made them, so nothing needs clearing by hand. The least recently used go after 5 GB. Kept are
drawn sounds, reverbs, and sound files that are slow to open. `Placer._draw_sized` draws long sounds in stretches of 10 seconds,
with a short run-up, so an edit only redraws the stretches where something moved.

`make --scene` and `make --lines` (a `render.Part`) lay out the whole film, then place and mix only what is heard in that stretch. It uses
the gain of the last whole film (`.cache/film-gains.json`), so it is as loud as it will be there. Scenes become chapters through ffmpeg.

### Several things at once

`Placer.together` places up to eight sounds at the same time, each thread with an `Ears` of its own (OpenAL's thread contexts), so a job must
only change what belongs to it. The result is the same as one at a time. `World` is only read once it is finished.

When `check` finds no mistakes it starts `speak-early`, a hidden command in a program of its own, which fetches the lines from the voice
service. `make` waits for it (`tts.wait_for_early`, a lock on `.cache/speech/early.lock`) and then fetches only what is missing.

### Finding sounds by description

`index-sounds` describes every shared sound with the CLAP model (`laion/clap-htsat-unfused`, Apache 2.0, a 615 MB download the first time) and
measures its length, loudness and how long it rings on. `find-sound` describes the words the same way and lists the closest sounds. Both need
the Python environment of the local voices. Everything stays on the computer.

`sound_index.py` watches over `sound_index_worker.py`, which does the part that can crash. The index is
`%LOCALAPPDATA%\FilmEngine\sound-index.db`. Each batch is saved as it is finished, and files are marked before they are opened, so after a
crash, a freeze or a power cut, run `index-sounds` again and it carries on. Files that were open in a crash are tried alone, and are left out after
three. Only new and changed files are done again, and a second copy of the library is skipped.

### Real rooms and Steam Audio

`[reverb: real]` is a `reverb.RealRoom`, which `World.reverb_of` measures into a `Room` with a `shape` (`acoustics.Shape`). `acoustics.py` uses
Pyroomacoustics for how long the room rings and for the first reflection from each of its six sides. `World.reflections` follows the
source and the listener, `Placer.reflections` draws each one from its own direction, and OpenAL draws the rest as for any room.
`EARLY`, `SOFTER` and the amounts keep it about as strong as `[reverb: hallway]`. Other reverbs never touch any of this.

`steam.py` calls Valve's Steam Audio (Apache 2.0) through ctypes for one thing: how much of a source a piece of furniture hides, in `shapes.shade`.
Each box is a scene of its own, so things dull a sound smoothly and by the same most (`THING_SHADE`) as the simpler sums used without it.
People in the way, closed doors and direction don't use it. The library isn't in git: `steam-audio` downloads Valve's release, checks its SHA-256,
tries it out in a child process, and keeps it in `%LOCALAPPDATA%\FilmEngine\steam-audio`. The structures in `steam.py` match version 4.8.1 only.

## Git

`films/` is ignored: the repository is public and the films are private, so they stay on this
computer and in OneDrive. `examples/the-lighthouse` is a tracked example film. `.cache/`, every
`output/` folder and every `lines.txt` are ignored, since they can be made again. `Save my work.bat` runs `git add -A` and a dated commit.
The remote is https://github.com/hope174/film-engine (public).

## Releases

`build/make_release.py <version>` builds `Film Maker.exe` with PyInstaller (one folder, no console)
and zips it with `build/Read me first.txt` (the read-me for downloaders), `Syntax.txt`,
`Script guide.txt`, `sound-folders.txt`, the example script and empty `films` and `sounds` folders.
Run it with a Python that has `requirements.txt` and `pyinstaller` installed, ideally a venv.
The output goes to `%TEMP%\film-maker-build`, because OneDrive locks files in the build folders.
Upload the zip with `gh release create v<version> <zip>`.

When frozen, `paths.py` puts `ROOT` next to the exe and reads `template_script.txt` from the bundle.
`Film Maker.exe <command>` (and `Film Maker.pyw <command>`) runs the same commands as `run.bat`
without the window. With no console, the output goes to `.cache/last-run.txt`.
