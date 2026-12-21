"""Tests for walking together, facing the way you walk, putting someone beside another, and repeated sounds.

    python -m unittest discover tests
"""

import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import render
from filmengine.script import parse_options
from filmengine.stage import Source
from test_stage import ScriptCase

HOUSE = """[place: Office]
[walls: left 1, right 1, ahead 1, back 1]
[spot: desk, ahead 0.6]
[door: office door, to Hall, back 1]
[place: Hall, from Office, angle 180, distance 2]
[walls: left 1.5, right 1.5, ahead 0.4, back 0.4]
[spot: end of the hall, right 1.2]
"""


class WalkingTogether(ScriptCase):
    def setUp(self):
        super().setUp()
        # The office door has to be open to walk through it.
        self.house = HOUSE.replace("back 1]\n[place: Hall", "back 1, open]\n[place: Hall")

    def walked(self, extra=""):
        world = self.world(self.house + """[place: Office]
[put: Mara at desk]
[put: Keeper, left 0.3, ahead 0.6]
[follow: Mara, closely]
[move: Mara to end of the hall, Keeper on the left]
""" + extra)
        start, end, leader, angle, distance = world.company["keeper"][-1]
        world.finish(end + 5)
        return world, start, end

    def test_formation_is_read(self):
        script = self.read(self.house + "[place: Office]\n[put: Mara at desk]\n[put: Keeper, left 0.3]\n"
                           "[move: Mara to end of the hall, Keeper on the left, while talking]\n")
        move = [e for e in script.events if getattr(e, "action", "") == "move"][0]
        self.assertEqual(move.words["company"], [("Keeper", -40.0, 0.75)])
        self.assertEqual(move.words["talking"], "yes")
        self.assertTrue(move.options.nowait)

    def test_companion_keeps_their_side_through_the_door(self):
        world, start, end = self.walked()
        self.assertEqual(world.place_of("keeper", end), "hall")
        for t in np.linspace(start + 0.7, end, 8):
            angle, distance, _, _ = world.heard(Source(character="keeper"), t, 0.02)
            self.assertAlmostEqual(float(angle[0]), -40.0, delta=3)

    def test_leader_faces_the_way_they_walk(self):
        world, start, end = self.walked()
        # Going out of the office door, which is behind, then along the hall to the right.
        self.assertGreater(abs(world._heading("mara", np.array([start + 0.5]))[0]), 120)
        self.assertGreater(math.sin(math.radians(world._heading("mara", np.array([end]))[0])), 0.5)   # to the right

    def test_a_face_line_after_the_move_still_wins(self):
        world = self.world(self.house + "[place: Office]\n[put: Mara at desk]\n[follow: Mara, closely]\n"
                           "[move: Mara to office door, nowait]\n[face: Mara, angle 30]\n")
        self.assertEqual(world.facing["mara"][-1][1:], ("angle", 30.0))

    def test_unknown_companion(self):
        self.assertIn("Nobody", self.problem(self.house + "[place: Office]\n[put: Mara at desk]\n"
                                             "[move: Mara to end of the hall, Nobody on the left]\n").replace("nobody", "Nobody"))

    def test_put_beside_someone(self):
        world = self.world(self.house + "[place: Office]\n[put: Mara at desk]\n[face: Mara, angle 90]\n"
                           "[put: Keeper at Mara, angle -90, distance 0.3]\n")
        (mx, my), (kx, ky) = world.position_of("mara", 99), world.position_of("keeper", 99)
        # Mara faces right, so on her left is straight ahead of the room.
        self.assertAlmostEqual(kx - mx, 0.0, delta=0.01)
        self.assertAlmostEqual(ky - my, 0.3, delta=0.01)


class LongEnough(unittest.TestCase):
    def test_slower_then_more_steps(self):
        self.assertEqual(render._long_enough(6, 0.55, 2.0), (6, 0.55))
        steps, pace = render._long_enough(6, 0.55, 3.5)
        self.assertEqual(steps, 6)
        self.assertAlmostEqual(pace * (steps - 1), 3.5, delta=0.01)
        steps, pace = render._long_enough(6, 0.55, 12.0)
        self.assertEqual(pace, render.MAX_TALKING_PACE)
        self.assertGreaterEqual((steps - 1) * pace, 12.0)


class Repeats(unittest.TestCase):
    def test_times_both_ways(self):
        self.assertEqual(parse_options("times 3, every 1.5").times, 3)
        self.assertEqual(parse_options("3 times").times, 3)
        self.assertEqual(parse_options("every 1.5").every, 1.5)

    def test_gapped_loop(self):
        self.assertTrue(render._gapped(parse_options("loop, every 1.5")))
        self.assertFalse(render._gapped(parse_options("loop, circling, every 3")))
        self.assertFalse(render._gapped(parse_options("every 1.5")))


if __name__ == "__main__":
    unittest.main()
