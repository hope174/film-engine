# Instructions for AI agents

This folder makes audio-only films from plain-text scripts. If you are asked to make, write or
change a film, follow this file. You should not need to read or change the engine code.

The person who uses this folder is not a programmer. When you report back, use plain words:
say what the film is called, how long it is, and where the file is. Don't paste code or tracebacks.

## Make a film in five steps

Run every command from this folder (the one holding this file). In PowerShell, start the command
with `& .\filmengine\run.bat`. In cmd, use `filmengine\run.bat`. From a POSIX shell, use
`cmd //c "filmengine\run.bat <command>"`. run.bat finds Python on its own; Python is not on PATH.

1. Create the folder: `filmengine\run.bat new <film name>`. This makes `films/<film-name>/` with
   a starter `script.txt` and a `sounds/` folder. Never pass `--open`. It opens Notepad on the
   user's screen. You can also create `films/<film-name>/script.txt` yourself.
   The folder name must always be the film's real title in lowercase with hyphens (the
   `Title:` "Let Him Sleep" lives in `films/let-him-sleep/`). Decide the title first and use it
   as the film name. If the title changes later, rename the folder to match.
2. Write `script.txt`. `Syntax.txt` shows every kind of line with right and wrong examples;
   read it first. `Script guide.txt` explains each option in more detail.
3. Check it: `filmengine\run.bat check <film-name>`. Repeat until it reports no problems. Exit code 0
   means OK, 1 means problems in the script (the output gives line numbers and suggestions),
   2 means an engine bug (details in `.cache/last-error.txt`; report it, don't work around it).
   It also lays out the whole film silently and lists what is likely to be wrong in it, such as a sound too quiet to hear
   or someone who jumps. Fix those before making it, unless they are on purpose.
4. Make it: `filmengine\run.bat make <film-name>`. Never pass `--play` or `--ask-play`. They play
   audio on the user's speakers or wait for keyboard input. The film is written to
   `films/<film-name>/output/<Title>.ogg`. Films are always OGG: never add a `Format:` line.
   To try a change in a long film, `filmengine\run.bat make <film-name> --scene <name or number>` makes just that scene in
   `output/parts`. Always make the whole film before reporting back, because only that has a Mix check.
   Give every scene a `Scene:` line with a short, clear name: they become the chapters of the film.
5. Verify: you can't listen to the film, so read `output/<Title> - timeline.txt`. It lists the
   time of every line and sound. Check the order and the gaps, and that the total length is
   sensible. It ends with a Mix check that lists sounds much louder or quieter than the
   voices, beds that may cover them, words that are hard to make out, and dead silence. Fix what it lists unless it is on purpose.
   Don't commit films: `films/` is ignored on purpose, because the repository is public and the films are private. They are kept on this computer and in OneDrive.

When the film is finished and you are about to report back, run
`filmengine\run.bat voices-off`. The local voice software stays loaded between makes so that
fixes are quick, and this frees its memory. (It also closes itself after 5 quiet minutes.)

## Look things up rather than guessing

- `filmengine\run.bat words` prints every style, effect, position and option word the parser
  accepts, plus the built-in sound names. Words outside this list are errors.
- `filmengine\run.bat voices [british female | american male | en-AU | all]` lists voices.
- Voices written `Local <name>` run on this computer. They use regular Chatterbox, which acts the
  feeling words `tender`, `cold`, `angry` and `furious` (Chatterbox Turbo ignores them).
  Read `Local voices.txt`. `voices` lists the ones installed.
- `filmengine\run.bat find-sound <what it sounds like>` finds sounds by description, such as `find-sound heavy wooden door closing`.
  Add `--longest 3`, `--shortest 10`, `--dry` (no echo after it) or `--folder kitchen` to narrow it. The results are guesses: say
  which ones you picked so someone can listen. Sounds the user has already chosen always come first. `index-sounds` adds new files.
- `filmengine\run.bat sounds` lists built-in sounds and the files in the shared `sounds/` folder.
- **Never synthesize sounds for a film.** Sound effects and ambiences must be files from the
  shared `sounds/` folder. Never use a built-in sound, generate audio with code, or build new
  effect files. If no file there fits, leave the sound out and tell the user which moment needs
  one, so they can find it. If a name has no matching file, the engine silently plays a built-in
  sound of that name and `check` still passes, so confirm every name matches a real file.
- Don't use `try`. It plays audio aloud.
- Don't open `Film Maker.bat` or `filmengine.app`. That is the window for people, and it takes
  keyboard focus from the user. Use the commands above instead.

If `films/film notes/Voices.md` exists, read it before casting. It lists the voices the user has chosen for
their regular characters; use those cast lines exactly, and update the file if a voice changes.

These English voices are known to exist and sound distinct. Use the short name in the cast:
- American men: Andrew, Brian, Guy, Christopher, Eric, Roger, Steffan.
- American women: Ava, Emma, Jenny, Aria, Michelle. Ana sounds like a child.
- British: Oliver (a man) and Hollie (a woman). Ryan and Thomas are now the same voice as Oliver, and Sonia, Libby and
  Maisie are the same as Hollie, so never use two of them for different people.
- English with an accent: VivienneMultilingual and RemyMultilingual (French), SeraphinaMultilingual and FlorianMultilingual
  (German), GiuseppeMultilingual (Italian) and HyunsuMultilingual (Korean). Give them short, simple lines that don't start with
  a foreign name, or they may stop speaking English. ThalitaMultilingual (Brazilian) is hard to understand in English.
- Kenya: Asilia, Chilemba. Nigeria: Ezinne, Abeo. Tanzania: Imani, Elimu. South Africa: Leah, Luke. India: Neerja, Prabhat.
  Philippines: Rosa, James. Singapore: Luna, Wayne. Hong Kong: Yan, Sam. New Zealand: Molly, Mitchell.
- Other accents: Connor and Emily (Irish), Natasha (Australian), Liam and Clara (Canadian).
- Windows voices, which work offline and sound like a screen reader: Microsoft David, Microsoft Zira.

## Writing a good audio film

- Nothing can be seen, so a Narrator or Describer character carries anything visual: who is in the
  room, what they are doing, where they are. Keep these lines short and put them just before the
  moment they describe.
- Give every character a clearly different voice: mix men and women, accents, and pitch
  (`low`, `high`). Two similar voices talking to each other are hard to follow.
- Short spoken lines sound more natural than long ones. Split long speeches into several lines.
- Start each scene with `Scene: <name>` and an `[ambience: ...]` that sets the place. Stop or replace
  the ambience when the place changes.
- Whenever a screen reader or text to speech voice reads something aloud from a device, make it sound
  like it comes out of that device's speaker: add `phone speaker` for a phone and `laptop speaker`
  for a laptop or computer. For a character who always speaks this way, put it in the cast line,
  such as `Sam = Brian, phone speaker`. This is not the `telephone` effect, which is for
  a phone call. It applies to every film.
- Keep music quiet: about `volume 40` for music under speech. Music ducks under speech by itself.
- Use `nowait` on a sound that should happen while someone is talking, such as thunder under a
  line. Leave it out when the story should wait for the sound, such as a knock before someone answers.
- Keep each character in one position (`left`, `behind`, and so on) for a whole scene, so the
  listener can tell where everyone is.
- For footsteps, use `[walk: <step set>, from angle .., from distance .., angle .., distance .., steps N]`
  rather than one sound line per step. See the WALKING section of `Syntax.txt`.
- For scenes with people moving about, prefer the stage: `[place:]`, `[spot:]`, `[put:]`, `[move:]`,
  `[door:]`, `[emitter:]` and `at`. Then lines need no angle or distance. See `Syntax.txt`, from PLACES AND
  SPOTS on. `filmengine\run.bat where <film-name> <line>` says where everyone is after that line. Use
  Follow with `[follow: X]`, so every voice moves as people walk. Use `[follow: X, closely]` only while X keeps still, and put
  the spots people walk between on different sides, since front right and behind right sound alike. `[walls:]` and `[object:]` give a place real shapes, `[face:]` turns someone and `[pose:]` sits them down. Use
  `[action:]` and `[do: ..., 6 times]` for anything that happens an exact number of times.
- A whole building is easiest as a map: a text file in plain words, with sizes in feet, brought in with `[map: name]`.
  See MAPS OF WHOLE BUILDINGS in `Script guide.txt`. `filmengine\run.bat map <name>` describes it and checks it, and
  `--from stove` or `--from bed --to stove` says what is around something or how to walk there. Run it after changing a map.
- Let people do things with `[Mara: pick up mug]`, `[Mara: sit on couch]` or `[Mara: fall asleep]`, and give what they carry an
  `[item: ...]`. Then `check` catches what couldn't happen, such as using a stove from across the room. It also lists things
  worth checking, which aren't mistakes. Read them, and fix the ones that aren't meant. See PEOPLE WHO DO THINGS in `Syntax.txt`.
- Every film is made in 3D for headphones. If `make` prints a line starting `Warning: OpenAL`, the old
  stereo sound was used instead, so tell the user.
- Give a place `[reverb: ...]` when the real place would have it, such as a hallway, bathroom, stairwell or church. Use the
  ordinary `[reverb: hallway]` in hallways unless told otherwise, and none in furnished rooms or for distance. Never use the `echo`,
  `hall`, `church` or `cave` styles for a place. See REVERB in `Syntax.txt`.
  `[reverb: real]` works the reverb out from a room's walls, floor and furniture. It is gentle, but use it only where a reverb
  would be used anyway, or when asked, and don't swap it in for a reverb the user has already approved.
- Don't add an `Ears:` line unless asked. The head is chosen for the whole computer with `filmengine\run.bat ears`.
- Use `[pause 1]` to `[pause 3]` between scenes, and end with `[stop all, fade out 4]`.
- Spoken text is read literally. Write numbers, abbreviations and symbols the way they should be
  said, such as "Doctor Hale" rather than "Dr. Hale". Never put styles after the colon.

## Template for a new script

```
# <one line about the film>
Title: <Title>

Narrator = Ryan
<Character> = <Voice>[, styles]

Scene: <Place>
[ambience: <sound>, fade in 2]
Narrator: <What the listener needs to picture.>
<Character>: <Line.>
[sound: <sound>]
<Character> (<style>): <Line.>

[pause 2]
[stop all, fade out 4]
```

## If you change the engine

Only change the engine if you are asked to. Engine code is in `filmengine/`, and `README.md` explains how it works.
After changing the script format, `Syntax.txt` or `Script guide.txt`, run
`python -m filmengine.check_syntax_file` through the same Python. Every example in `Syntax.txt` must
behave as labelled. Then make `examples/the-lighthouse` to check that nothing broke (`make` takes
a folder path). Its output folder is ignored by git.
