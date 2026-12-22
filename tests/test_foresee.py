"""Tests for finding problems before a film is made, and for facing the front again after following someone closely.

    python -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import render
from filmengine.stage import Source
from filmengine.timing import Moved, Said, carried_notes, jump_notes, walk_notes
from test_stage import HOME, ScriptCase


class FacingTheFrontAgain(ScriptCase):
    def heard_after(self, listening):
        world = self.world(HOME + "[put: Mara, ahead 0.5]\n[put: Keeper at stove]\n[follow: Mara, closely]\n"
                           "[face: Mara, angle 180]\n" + listening)
        world.finish(20)
        return float(world.heard(Source(position=(1.0, 0.0), place="kitchen"), 15, 0.02)[0][0])

    def test_the_room_does_not_turn_with_someone_we_no_longer_hear_through(self):
        for listening in ("[follow: Mara]\n[face: Mara, angle 90]", "[listener: middle]\n[face: Mara, angle 180]"):
            self.assertAlmostEqual(self.heard_after(listening), 90, delta=1)

    def test_following_closely_still_turns(self):
        self.assertAlmostEqual(abs(self.heard_after("")), 63.4, delta=1)


class Foreseeing(ScriptCase):
    def foreseen(self, text):
        script = self.read(text)
        with mock.patch.object(render.tts, "synthesize", side_effect=AssertionError("nothing should be spoken")):
            return " ".join(words for _, words in render.foresee(script))

    def test_a_good_script(self):
        self.assertEqual(self.foreseen(HOME + "[put: Mara at stove]\nMara: Hello, all of you."), "")
        self.assertEqual([p.name for p in self.folder.iterdir()], ["script.txt"])

    def test_a_quiet_line_is_quoted(self):
        lines = "Mara: Hello, all of you.\n" * 3
        said = self.foreseen(lines + "Keeper (volume 10): Nobody can hear me.")
        self.assertIn("quieter than the other lines", said)
        self.assertIn('says "Nobody can hear me."', said)

    def test_a_quiet_sound(self):
        self.assertIn("too quiet to hear", self.foreseen("Mara: Hello, all of you.\n[sound: beep, volume 1]"))


class Notes(unittest.TestCase):
    lines = [Said(0, 2, "L001 Mara", "Hello.", "Hall"), Said(10, 12, "L002 Mara", "Hello again.", "Hall")]

    def test_a_drawn_out_walk(self):
        self.assertEqual(walk_notes([Moved("Mara", 0, 11, "couch", False, stretch=4)]), [])
        self.assertEqual(walk_notes([Moved("Mara", 0, 20, "couch", False)]), [])
        self.assertIn("drawn out to 20 seconds", walk_notes([Moved("Mara", 0, 20, "couch", False, stretch=4)])[0][1])

    def test_a_sound_carried_along(self):
        moves = [Moved("Mara", 5, 8, "couch", False)]
        self.assertIn("still going for 4.0 seconds", carried_notes([(1, 9, "stir", "Mara")], moves)[0][1])
        self.assertEqual(carried_notes([(1, 5.5, "stir", "Mara"), (1, 9, "stir", "Keeper"), (5, 9, "steps", "Mara")], moves), [])

    def test_a_jump(self):
        where = {"Mara": [(0.0, 0.0)] * 10 + [(2.0, 0.0)] * 20}
        self.assertEqual(jump_notes(where, [], self.lines, [], [0.0])[0][0], 5.0)
        self.assertEqual(jump_notes(where, [Moved("Mara", 4.5, 5, "couch", False)], self.lines, [], [0.0]), [])
        self.assertEqual(jump_notes(where, [], self.lines, [], [0.0, 5.0]), [])   # a new scene

    def test_listening_from_somewhere_else_during_a_line(self):
        self.assertIn("L002 Mara", jump_notes({}, [], self.lines, [11], [0.0])[0][1])
        self.assertEqual(jump_notes({}, [], self.lines, [6], [0.0]), [])


if __name__ == "__main__":
    unittest.main()
