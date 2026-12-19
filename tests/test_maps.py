"""Tests for maps: buildings described in plain words. They play nothing."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from filmengine import maps, stage
from filmengine.errors import ScriptErrors
from test_stage import ScriptCase

HOUSE = """Map: Test house
Scale: 5 feet
Room: Kitchen
Size: 20 feet wide, 10 feet deep
Floor: Wood
Stove: front wall, middle, 3 feet wide, 2 feet deep
Counter: right of the stove, 4 feet wide, 2 feet deep
Dresser: left wall, 1 foot from the back wall, 4 feet wide, 1 foot deep
Spot: hook, 2 feet from the left wall, 1 foot from the front wall, 6 feet up
Door: kitchen door, right wall, 3 feet from the front wall, to Hallway, 1 foot from its front wall
Room: Hallway
Size: 10 feet wide, 5 feet deep
Doorway: study doorway, front wall, middle, to Study
Room: Study
Size: 10 feet wide, 10 feet deep
"""


def read(text):
    problems = []
    plan = maps.read_map(text.splitlines(), lambda number, message: problems.append((number, message)))
    return plan, problems


class Reading(unittest.TestCase):
    def plan(self, text=HOUSE):
        plan, problems = read(text)
        self.assertEqual(problems, [])
        return plan

    def assertNear(self, a, b):
        for x, y in zip(a, b):
            self.assertAlmostEqual(x, y, places=6)

    def test_things_stand_against_their_walls(self):
        kitchen = self.plan().rooms["kitchen"]
        stove, counter, dresser = (kitchen.things[k] for k in ("stove", "counter", "dresser"))
        self.assertNear((stove.x, stove.y, stove.width, stove.depth), (0, 0.8, 0.6, 0.4))
        self.assertNear((counter.x, counter.y), (0.7, 0.8))
        self.assertEqual(counter.wall, "front")
        # Width runs along a side wall.
        self.assertNear((dresser.x, dresser.y, dresser.width, dresser.depth), (-1.9, -0.4, 0.2, 0.8))

    def test_heights_are_metres(self):
        self.assertAlmostEqual(self.plan().rooms["kitchen"].spots["hook"][3], 6 * 0.3048)

    def test_rooms_are_joined_by_their_doors(self):
        plan = self.plan()
        self.assertNear(plan.rooms["hallway"].origin, (3.0, 0.1))
        self.assertNear(plan.rooms["study"].origin, (3.0, 1.6))

    def test_listening_from_somewhere_moves_the_middle(self):
        plan = self.plan(HOUSE.replace("Floor: Wood", "Listen from: 5 feet from the left wall"))
        self.assertNear((plan.rooms["kitchen"].things["stove"].x,), (1.0,))
        self.assertNear(plan.rooms["hallway"].origin, (4.0, 0.1))

    def test_things_people_use_get_a_place_to_stand(self):
        kitchen = self.plan().rooms["kitchen"]
        _, x, y, _, _ = kitchen.spots["front of the stove"]
        self.assertNear((x, y), (0, 0.6 - maps.STAND))
        self.assertGreater(kitchen.spots["front of the dresser"][1], -1.8)

    def test_ways_of_saying_how_far(self):
        for words, metres in (("3 feet", 0.9144), ("three feet", 0.9144), ("2 and a half feet", 0.762), ("5 feet 6 inches", 1.6764),
                              ("1.5 metres", 1.5), ("half a foot", 0.1524), ("a foot", 0.3048)):
            self.assertAlmostEqual(maps._metres(words), metres, msg=words)

    def test_mistakes_are_explained(self):
        for line, words in (("Fridge: front wal", "don't understand"), ("Fridge: right of the stve", "stove"),
                            ("Fridge: front wall, 30 feet from the left wall", "through the right wall"),
                            ("Fridge: front wall, back wall", "two different things"), ("Stove: left wall", "two things"),
                            ("Doorway: gap, right wall", "where"), ("Doorway: gap, to Study", "which wall"),
                            ("Rug: mat, in the middle", "footsteps")):
            _, problems = read(HOUSE.replace("Spot: hook", line + "\nSpot: hook"))
            self.assertTrue(problems and words in problems[0][1], (line, problems))
            self.assertEqual(problems[0][0], 9)

    def test_rooms_need_a_size_and_a_door(self):
        self.assertIn("how big", read("Room: Attic\nStove: middle")[1][0][1])
        self.assertIn("No door joins Attic", read(HOUSE + "Room: Attic\nSize: 5 feet wide, 5 feet deep")[1][0][1])

    def test_survey(self):
        self.assertEqual(maps.survey(self.plan()), [])
        for line, words in (("Table: 8 feet from the left wall, 1 foot from the front wall", "overlaps Stove"),
                            ("Fridge: right wall, 1 foot from the front wall", "in front of kitchen door")):
            notes = maps.survey(self.plan(HOUSE.replace("Spot: hook", line + "\nSpot: hook")))
            self.assertTrue(any(words in n[1] for n in notes), notes)
        loop = HOUSE.replace("Spot: hook", "Doorway: gap, back wall, to Study\nSpot: hook")
        self.assertTrue(any("line up" in n[1] for n in maps.survey(self.plan(loop))))

    def test_in_words(self):
        plan = self.plan()
        self.assertIn("Front wall, from left to right: Stove; Counter.", maps.tour(plan))
        view = maps.view(plan, "stove")
        self.assertTrue(any(line.startswith("Counter: ahead and to the right") for line in view), view)
        self.assertIn("kitchen door into Hallway, then go through study doorway into Study", maps.way(plan, "stove", "Study")[0])


class InAScript(ScriptCase):
    def test_a_map_makes_the_stage(self):
        house = HOUSE.replace("Floor: Wood\n", "")
        world = self.world("[map: cabin]\n[place: Kitchen]\n[put: Mara at front of the stove]\n[move: Mara to Study]", **{"cabin map": house})
        self.assertEqual(world.place_of("mara"), "study")
        self.assertTrue(world.built("kitchen"))

    def test_a_shared_file_can_bring_one_in(self):
        house = HOUSE.replace("Floor: Wood\n", "")
        world = self.world("[use: cabin]\n[place: Kitchen]", **{"cabin": "[map: cabin]", "cabin map": house})
        self.assertIn("stove", world.places["kitchen"].things)

    def test_mistakes_say_which_line_of_the_map(self):
        with self.assertRaises(ScriptErrors) as caught:
            self.read("[map: cabin]", cabin="Room: Den\nSize: tiny")
        self.assertIn("In cabin.txt, line 2", str(caught.exception))

    def test_footsteps_change_on_a_rug_and_between_rooms(self):
        world = stage.World()
        world.add_place("Den", floor="Wood")
        world.add_place("Porch", 90, 2.0, near="Den", floor="Stone")
        world.enter("den", 0)
        world.add_door("gate", "Porch", None, None, type("O", (), {"angle": 90, "distance": 1.0})(), True)
        world.add_area("rug", 0, 0, "Carpet", 0.6, 0.6)
        world.put("Mara", None, -90, 1.0, 0)
        options = type("O", (), {"angle": None, "distance": None, "steps": None, "pace": None})()
        walked = world.move("Mara", "Porch", options, None, 1)
        self.assertEqual(list(dict.fromkeys(walked.floors)), ["Wood", "Carpet", "Stone"])
        world.feet["mara"] = "Boots"
        self.assertIsNone(world.move("Mara", "Den", options, None, 20).floors)


if __name__ == "__main__":
    unittest.main()
