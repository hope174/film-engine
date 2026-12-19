"""Tests for the stage and the script language. They need no internet and play nothing.

    python -m unittest discover tests
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import audio, effects, pieces, render, stage
from filmengine.errors import ScriptErrors
from filmengine.script import Cue, Line, Sound, parse_script

# Nothing the tests make is kept on this computer.
_kept = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
pieces.FOLDER = Path(_kept.name) / "pieces"
render.GAINS_FILE = Path(_kept.name) / "gains.json"

CAST = "Mara = Microsoft Zira\nKeeper = Microsoft David\n"
HOME = """[place: Kitchen]
[spot: stove, distance 0.9]
[spot: sink, angle -30, distance 0.9]
[door: front door, to porch, angle 35, distance 3.2]
"""


class ScriptCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "film"
        self.folder.mkdir()

    def read(self, text, **files):
        for name, content in files.items():
            (self.folder / f"{name}.txt").write_text(content, encoding="utf-8")
        path = self.folder / "script.txt"
        path.write_text(CAST + text + "\nMara: The end.\n", encoding="utf-8")
        return parse_script(path)

    def world(self, text, **files):
        world, problems = render.rehearse(self.read(text, **files))
        self.assertEqual([str(p) for p in problems], [])
        return world

    def problem(self, text, **files):
        """The message for a script that should be turned down."""
        try:
            script = self.read(text, **files)
        except ScriptErrors as e:
            return str(e)
        _, problems = render.rehearse(script)
        self.assertTrue(problems, "no problem was found")
        return "\n".join(str(p) for p in problems)

    def heard(self, world, name, t=None):
        t = world.time if t is None else t
        world.finish(world.time + 1)
        return [float(v[0]) for v in world.heard(world.find(name), t, 0.05)]


class Language(ScriptCase):
    def sounds(self, script):
        return [e.name for e in script.events if isinstance(e, Sound)]

    def test_repeat_is_exact(self):
        self.assertEqual(self.sounds(self.read("[repeat 6]\n[sound: click]\n[end]")), ["click"] * 6)

    def test_action_fills_in_words(self):
        script = self.read("[action: serve, what]\n[sound: {what}]\n[end]\n[do: serve, what = thud, 3 times]")
        self.assertEqual(self.sounds(script), ["thud"] * 3)

    def test_nested(self):
        script = self.read("[action: two]\n[repeat 2]\n[sound: click]\n[end]\n[end]\n[repeat 3]\n[do: two]\n[end]")
        self.assertEqual(len(self.sounds(script)), 6)

    def test_set_value(self):
        script = self.read("[set: hush = volume 50]\nMara ({hush}): Hello {friend}.")
        line = next(e for e in script.events if isinstance(e, Line))
        self.assertEqual((line.options.gain, line.text), (0.5, "Hello {friend}."))

    def test_mistakes(self):
        for text, expected in [
            ("[repeat 2]\n[sound: click]", "never finishes"),
            ("[end]", "no [action"),
            ("[do: dance]", "no action called"),
            ("[action: a]\n[do: a]\n[end]\n[do: a]", "keeps starting itself"),
            ("[action: a, what]\n[end]\n[do: a]", "also needs: what"),
            ("[sound: {nope}]", "Nothing called"),
            ("[use: nowhere]", "can't find a file"),
            ("[use: ../secret]", "can't find a file"),
            ("[repeat 99999]\n[sound: click]\n[end]", "far too long"),
            ("[avoid: gunshot, use thud instead]\n[sound: gunshot]", "Use thud instead"),
            ("[avoid: echo]\nMara (echo): Hi.", 'avoid "echo"'),
        ]:
            with self.subTest(text):
                self.assertIn(expected, self.problem(text))

    def test_problem_line_numbers(self):
        self.assertIn("Line 4:", self.problem("[sound: click]\n[sound click]"))

    def test_shared_file(self):
        script = self.read("[use: house]\n[place: Kitchen]", house=HOME)
        self.assertEqual(sum(isinstance(e, Cue) for e in script.events), 5)
        self.assertIn("house.txt, line 2", self.problem("[use: house]", house="\n[sound: click]"))

    def test_shared_file_does_not_move_the_listener(self):
        self.assertIsNone(self.world("[use: house]", house=HOME).here)


class Positions(ScriptCase):
    def test_spot_is_where_it_says(self):
        angle, distance, wall, level = self.heard(self.world(HOME), "sink")
        self.assertAlmostEqual(angle, -30, 3)
        self.assertAlmostEqual(distance, 0.9, 3)
        self.assertEqual((wall, level), (0, 1))

    def test_move_ends_at_the_spot_and_takes_steps(self):
        world = self.world(HOME + "[put: Mara at stove]\n[move: Mara to front door]")
        angle, distance, *_ = self.heard(world, "Mara")
        self.assertAlmostEqual(angle, 35, 2)
        self.assertAlmostEqual(distance, 3.2, 2)

    def test_closed_door_muffles_until_opened(self):
        shut = self.world(HOME + "[put: Mara at stove]\n[put: Keeper at porch]")
        self.assertEqual(self.heard(shut, "Keeper")[2], 1)
        opened = self.world(HOME + "[put: Keeper at porch]\n[open: front door]")
        self.assertEqual(self.heard(opened, "Keeper")[2], 0)

    def test_coming_in_goes_through_the_door(self):
        world = self.world(HOME + "[put: Keeper at porch]\n[open: front door]\n[move: Keeper to sink]")
        self.assertEqual(world.place_of("keeper"), "kitchen")

    def test_follow_keeps_them_in_the_middle(self):
        world = self.world(HOME + "[put: Mara at stove]\n[follow: Mara, closely]\n[move: Mara to front door]")
        world.finish(world.time + 1)
        angle, distance, *_ = world.heard(world.find("Mara"), 6.5, world.time - 6.5)
        self.assertLess(np.abs(angle).max(), 1e-6)
        self.assertTrue((distance == stage.CLOSE_LISTENER).all())
        self.assertGreater(self.heard(world, "stove")[1], 2)

    WIDE = HOME + "[spot: table, angle 75, distance 1.3]\n"

    def test_voices_go_with_people_when_we_follow_someone(self):
        world = self.world(self.WIDE + "[put: Mara at table]\n[put: Keeper at table]\n[follow: Mara]\n"
                           "[move: Mara to sink]\n[move: Keeper to sink]")
        for name in ("Mara", "Keeper"):
            angle, distance, *_ = self.heard(world, name)
            self.assertAlmostEqual(angle, -30, 2)
        world.finish(world.time + 1)
        world.check_walks()
        self.assertEqual(world.notes, [])

    def test_going_along_to_another_room(self):
        world = self.world(HOME + "[open: front door]\n[put: Mara at stove]\n[follow: Mara]\n[move: Mara to porch]")
        self.assertEqual(world.here, "porch")
        world.finish(world.time + 10)
        begin = world.listening[-1][0] + 0.1
        angle, distance, wall, level = world.heard(world.find("stove"), begin, world.time + 8 - begin)
        self.assertAlmostEqual(distance[0], 0.9, 2)
        self.assertGreater(distance[-1], 2.5)
        self.assertLess(np.abs(np.diff(distance)).max(), 0.06)

    def test_a_walk_nobody_can_hear_is_noted(self):
        def notes(text):
            world = self.world(self.WIDE + text)
            world.finish(world.time + 1)
            world.check_walks()
            return " ".join(words for _, words in world.notes)
        together = "[put: Mara, distance 0.1]\n[put: Keeper, right 0.8]\n[follow: Mara, closely]\n" \
                   "[move: Mara, left 1, nowait]\n[move: Keeper, left 0.2]"
        self.assertIn("through someone who walked too", notes(together))
        self.assertIn("still heard on the right", notes("[put: Keeper, angle 130, distance 1.2]\n"
                                                        "[move: Keeper, angle 50, distance 1]"))
        self.assertEqual(notes("[put: Keeper at table]\n[move: Keeper to sink]"), "")

    def test_walking_to_a_person_stops_beside_them(self):
        world = self.world(HOME + "[put: Mara at stove]\n[put: Keeper at front door]\n[move: Mara to Keeper]")
        a, b = (world.position_of(k, world.time) for k in ("mara", "keeper"))
        self.assertAlmostEqual(np.hypot(a[0] - b[0], a[1] - b[1]), stage.BESIDE, 3)

    def test_mistakes(self):
        for text, expected in [
            ("[spot: sink]", "Start with a place"),
            (HOME + "[move: Mara to sink]", "isn't anywhere yet"),
            (HOME + "[put: Mara at snk]", "Did you mean sink"),
            (HOME + "[open: front door]\n[open: front door]", "already open"),
            (HOME + "[put: Mara at sink]\n[place: Park]\nMara: Hello?", "still in Kitchen"),
            (HOME + "[put: Mara at sink]\n[place: Park]\n[move: Mara to Park]\n", "isn't connected"),
            (HOME + "[sound: click, at sink, angle 20]", "not both"),
            ("[place: A]\n[place: B]\n[place: C, angle 10, distance 2]", "measured from"),
        ]:
            with self.subTest(expected):
                self.assertIn(expected, self.problem(text))

    def test_describe(self):
        world = self.world(HOME + "[put: Mara at sink]")
        text = "\n".join(world.describe(world.time))
        self.assertIn("Mara: ahead and to the left, close", text)
        self.assertIn("front door, between Kitchen and porch: closed.", text)


class Sound3(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(1)
        self.clip = np.repeat(rng.normal(0, 0.1, (44100, 1)), 2, axis=1).astype(np.float32)

    def test_still_sound_matches_plain_position(self):
        n = 101
        for angle, distance in [(0, 1), (-30, 0.9), (120, 2), (35, 3.2)]:
            staged = effects.place_sound(self.clip, np.full(n, angle), np.full(n, distance), np.zeros(n))
            np.testing.assert_array_equal(staged, effects.position(self.clip, angle, distance))

    def test_moving_sound_is_smooth_and_agrees_at_the_ends(self):
        n = 101
        moved = effects.place_sound(self.clip, np.linspace(-60, 60, n), np.linspace(1, 3, n), np.zeros(n))
        self.assertTrue(np.isfinite(moved).all())
        self.assertEqual(moved.shape, self.clip.shape)
        still = effects.position(self.clip, 60, 3)
        self.assertAlmostEqual(moved[-2000:].std() / still[-2000:].std(), 1, 1)


class WholeFilm(ScriptCase):
    """Makes a short film with stand-in speech, so no voices are needed."""

    def make(self, text, said=None, part=None, **files):
        script = self.read(text, **files)
        speech = self.folder / "speech.wav"
        audio.save(effects.tremolo(np.full((44100, 2), 0.2, dtype=np.float32)), speech)
        mixes, self.saved = [], []
        with mock.patch.multiple(
                render.tts, synthesize=lambda requests, **k: {r: speech for r in requests},
                cache_path=lambda *a: speech), \
                mock.patch.object(render.voices, "resolve", lambda v: v), \
                mock.patch.object(render.audio, "save", lambda mix, path, title=None, chapters=(): mixes.append(mix.copy())
                                  or self.saved.append((path, list(chapters))) or path):
            self.length = render.render(script, self.folder / "out", ["wav"], say=(said if said is not None else []).append,
                                        part=part)[1]
        if not part:
            self.timeline = (self.folder / "out - timeline.txt").read_text(encoding="utf-8")
        self.assertTrue(np.isfinite(mixes[0]).all())
        return mixes[0]

    def test_a_film_that_uses_everything(self):
        mix = self.make(HOME + """[emitter: hum, sound wind, always on, volume 20]
[emitter: fire, sound fire, at stove]
[place: Office, from Kitchen, angle 60, distance 2.5]
[place: Kitchen]
[put: Mara at stove]
[put: Keeper at porch]
[start: fire]
[action: tap, what]
[sound: {what}, at sink]
[end]
[do: tap, what = click, 4 times, nowait]
Keeper: Let me in.
[open: front door]
[move: Keeper to sink, nowait]
Keeper: Coming.
[follow: Mara, closely]
[move: Mara to Office]
[stop: fire]
[listener: middle]
[place: Park]
[put: Mara, distance 0.8]
""")
        self.assertLess(float(np.abs(mix).max()), 0.9)
        self.assertGreater(float(np.abs(mix).max()), 0.1)
        self.assertEqual(self.timeline.count("[sound: click]\n"), 4)
        self.assertIn("Keeper walks to sink", self.timeline)

    def test_side_action_does_not_hold_up_the_film(self):
        self.make("[action: long]\n[repeat 4]\n[pause 1]\n[end]\n[end]\n[do: long, nowait]")
        self.assertLess(self.length, 5)

    def test_emitter_never_pauses(self):
        mix = self.make("[place: Kitchen]\n[emitter: fire, sound fire, distance 1]\n[start: fire]\n[pause 20]\n[stop all]")
        blocks = np.abs(mix[44100:15 * 44100]).reshape(-1, 4410 * 2).max(axis=1)
        self.assertGreater(blocks.min(), 0.001)

    def test_jump_is_noticed(self):
        self.make("Mara (left): One.\nMara (right): Two.")
        self.assertIn("suddenly heard from somewhere else", self.timeline)


if __name__ == "__main__":
    unittest.main()
