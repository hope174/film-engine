"""Tests for walls, furniture, doorways, poses and facing. They need no internet and play nothing."""

import math
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import shapes, stage
from tests.test_stage import ScriptCase, WholeFilm

ROOM = """[place: Kitchen]
[walls: left 2, right 2, ahead 1.5, back 1.5]
[object: table, width 1.2, depth 0.5, height 0.75]
[object: wardrobe, left 1.2, ahead 1, width 0.6, depth 0.5, height 1.9]
[object: chair, right 1.5, back 1, seat]
[object: couch bed, left 1.2, back 1, width 0.8, depth 0.6, bed]
[door: hall door, to Hall, right 2, opens click, closes thud]
[place: Hall, from Kitchen, right 3]
[walls: left 1, right 3, ahead 0.4, back 0.4]
[spot: far end, right 2]
[place: Kitchen]
"""


class Geometry(unittest.TestCase):
    def test_turned_corners(self):
        thing = shapes.Thing("", 1, 2, 2, 1, 1, turned=90)
        xs, ys = zip(*thing.corners())
        self.assertAlmostEqual(max(xs) - min(xs), 1)
        self.assertAlmostEqual(max(ys) - min(ys), 2)
        self.assertTrue(thing.holds((1, 2.9)))
        self.assertFalse(thing.holds((1.9, 2)))

    def test_way_around_never_cuts_through(self):
        rng = np.random.default_rng(4)
        found = 0
        for _ in range(60):
            things = [shapes.Thing("", *rng.uniform(-2, 2, 2).tolist(), *rng.uniform(0.2, 1, 2).tolist(), 1,
                                   float(rng.uniform(0, 180))) for _ in range(5)]
            start, goal = tuple(rng.uniform(-3, 3, 2).tolist()), tuple(rng.uniform(-3, 3, 2).tolist())
            if any(t.holds(p, shapes.CLEARANCE) for t in things for p in (start, goal)):
                continue
            path = shapes.way_around(start, goal, things)
            if path:
                found += 1
                self.assertEqual((path[0], path[-1]), (start, goal))
                for a, b in zip(path, path[1:]):
                    self.assertFalse(any(shapes.crosses(t, a, b, 0.1) for t in things))
        self.assertGreater(found, 20)

    def test_no_way(self):
        wall = shapes.Thing("", 0, 0, 4, 0.2, 1)
        self.assertIsNone(shapes.way_around((0, 1), (0, -1), [wall], (-2, 2, -2, 2)))

    def test_a_straight_doorway_changes_nothing(self):
        n = np.ones(3)
        dx, dy, far = shapes.through_doors((0 * n, 0 * n), (3 * n, 0 * n), [(1.5, 0.1)])
        np.testing.assert_allclose(dx / np.hypot(dx, dy), 1)
        np.testing.assert_allclose(far, 3)


class Rooms(ScriptCase):
    def wall(self, text, name):
        return self.heard(self.world(ROOM + text), name)[2]

    def test_walks_around_the_table(self):
        world = self.world(ROOM + "[put: Mara, ahead 1]\n[move: Mara, back 1]")
        table = world._things("kitchen")[0]
        self.assertFalse(any(table.holds(world.position_of("mara", t), 0.1) for t in np.arange(0, world.time, 0.02)))
        self.assertAlmostEqual(self.heard(world, "Mara")[1], 1, 3)

    def test_stands_beside_things_and_sits_on_seats(self):
        world = self.world(ROOM + "[put: Mara at table]\n[move: Keeper to chair]".replace("[move: K", "[put: K"))
        self.assertFalse(world._things("kitchen")[0].holds(world.position_of("mara", world.time), 0.2))
        text = "\n".join(world.describe(world.time))
        self.assertRegex(text, "Keeper: .*in Kitchen, sitting")
        self.assertRegex(text, r"Mara: .*in Kitchen\.")
        world = self.world(ROOM + "[put: Mara at chair]\n[move: Mara to couch bed]")
        self.assertIn("in Kitchen, lying", "\n".join(world.describe(world.time + 5)))

    def test_two_people_can_use_one_thing(self):
        world = self.world(ROOM + "[put: Mara at table]\n[put: Keeper at table]")
        self.assertGreater(math.dist(world.position_of("mara", 99), world.position_of("keeper", 99)), 0.3)

    def test_something_tall_in_the_way(self):
        behind = "[put: Mara, left 1.9, ahead 1.4]\n[put: Keeper, left 0.4, ahead 0.4]\n[listener: at Keeper]"
        self.assertGreater(self.wall(behind, "Mara"), 0.2)
        # Voices go over a table, but not the voice of someone lying behind it.
        over = "[put: Mara, back 0.5]\n[put: Keeper, ahead 0.5]\n[follow: Keeper, closely]"
        self.assertEqual(self.wall(over, "Mara"), 0)
        self.assertGreater(self.wall(over + "\n[pose: Mara, lying]\n[pose: Keeper, lying]\n[pause 1]", "Mara"), 0.2)

    def test_someone_in_the_way(self):
        self.assertGreater(self.wall("[put: Mara, ahead 1.4]\n[put: Keeper, ahead 0.8]", "Mara"), 0.1)
        self.assertEqual(self.wall("[put: Mara, ahead 1.4]\n[put: Keeper, right 1]", "Mara"), 0)

    def test_sound_comes_through_the_doorway(self):
        shut = self.heard(self.world(ROOM + "[put: Mara at Hall]\n[move: Mara to far end]"), "Mara")
        self.assertEqual(shut[2], 1)
        world = self.world(ROOM + "[open: hall door]\n[put: Mara at Hall]\n[put: Keeper, left 1, back 1.2]\n[follow: Keeper, closely]")
        angle, distance, wall, _ = self.heard(world, "Mara")
        self.assertEqual(wall, 0)
        # The doorway is at about 68 degrees. The sound cuts across it, on the near side.
        self.assertTrue(65 < angle < 75)
        self.assertAlmostEqual(distance, math.hypot(3, 1.2) + 1, delta=0.1)

    def test_nothing_jumps_while_walking_between_rooms(self):
        start = ROOM + "[open: hall door]\n[put: Mara, left 1, ahead 0.6]\n[put: Keeper at Hall]\n"
        for script, name in ((start + "[follow: Keeper, closely]\n[move: Mara to far end]", "Mara"),
                             (start + "[follow: Mara, closely]\n[move: Mara to far end]", "wardrobe")):
            world = self.world(script)
            begin = world.listening[-1][0] + 0.2
            world.finish(begin + 12)
            angle, distance, wall, level = world.heard(world.find(name), begin, 10)
            self.assertGreater(np.ptp(distance), 1)
            self.assertLess(np.abs(np.diff(distance)).max(), 0.05, name)
            self.assertLess(np.abs(np.diff(wall)).max(), 0.15, name)
            self.assertTrue(np.isfinite(angle).all() and (level == 1).all())

    def test_heights(self):
        world = self.world(ROOM + "[put: Mara, right 1]")
        world.finish(world.time + 1)
        at = world.time
        self.assertAlmostEqual(world.height(world.find("Mara"), at, 0.1)[0], 0, 5)
        self.assertLess(world.height(world.find("Mara"), at, 0.1, on_floor=True)[0], -40)
        self.assertLess(world.height(world.find("table"), at, 0.1)[0], 0)
        self.assertGreater(world.height(world.find("wardrobe"), at, 0.1)[0], 0)
        self.assertIsNone(self.flat().height(self.flat().find("sink"), 1, 0.1))

    def flat(self):
        world = self.world("[place: Yard]\n[spot: sink, distance 1]")
        world.finish(5)
        return world

    def test_turning_the_head(self):
        world = self.world(ROOM + "[put: Mara]\n[put: Keeper, right 1]\n[follow: Mara, closely]\n[face: Mara to Keeper]".replace(
            "[put: Mara]", "[put: Mara, ahead 0.5]").replace("[put: Keeper, right 1]", "[put: Keeper, right 1, ahead 0.5]"))
        world.finish(world.time + 2)
        angle = world.heard(world.find("Keeper"), world.facing["mara"][-1][0] - 0.2, 2)[0]
        self.assertAlmostEqual(angle[0], 90, 1)
        self.assertAlmostEqual(angle[-1], 0, 1)
        self.assertLess(np.abs(np.diff(angle)).max(), 3)

    def test_facing_a_door_while_standing_in_it(self):
        world = self.world(ROOM + "[put: Mara at hall door]\n[put: Keeper at Hall]\n[follow: Mara, closely]\n"
                           "[face: Mara to hall door]\n[pause 1]")
        self.assertAlmostEqual(self.heard(world, "Keeper")[0], 0, 3)
        self.assertIn("facing hall door", "\n".join(world.describe(world.time)))

    def test_speaking_away(self):
        def turned(facing):
            world = self.world(ROOM + f"[put: Mara, ahead 1]\n{facing}\n[pause 1]")
            world.finish(world.time + 1)
            return world.back_turned("Mara", world.time, 0.5)[0]
        self.assertEqual(turned(""), 0)
        self.assertEqual(turned("[face: Mara, angle 180]"), 0)
        self.assertEqual(turned("[face: Mara, ahead]"), 1)
        self.assertEqual(turned("[face: Mara, ahead]\n[move: Mara, right 1]"), 0)

    def test_big_things_sound_big_from_close_by(self):
        world = self.world(ROOM)
        world.finish(5)
        self.assertGreater(world.width_heard("table", 1), 30)
        self.assertIsNone(world.width_heard("hall door", 1))

    def test_notes(self):
        world = self.world(ROOM + "[put: Mara at Hall]\n[move: Mara to table]")
        self.assertIn("while it is closed", world.notes[0][1])

    def test_mistakes(self):
        for text, expected in [
            ("[walls: left 1, right 1, ahead 1, back 1]", "Start with a place"),
            ("[place: A]\n[walls: left 1, right 1]", "all four walls"),
            ("[place: A]\n[walls: left 1, right 1, ahead 1, back 0]", "how far it is"),
            (ROOM + "[object: shed, right 4]", "outside the walls"),
            (ROOM + "[put: Mara, right 2.5]", "outside the walls"),
            (ROOM + "[spot: moon, ahead 9]", "outside the walls"),
            (ROOM + "[door: side door, to Yard, right 1]", "isn't in one of the walls"),
            (ROOM + "[object: box, width 0, right 1]", "above zero"),
            (ROOM + "[object: box, right 1, angle 20]", "Not both"),
            (ROOM + "[pose: Mara, dancing]", "standing, sitting or lying"),
            (ROOM + "[face: Mara]", "Say what they face"),
            (ROOM + "[face: Mara to table]", "isn't anywhere yet"),
            (ROOM + "[put: Mara at chair]\n[face: Mara to Mara]", "can't face themselves"),
        ]:
            with self.subTest(expected):
                self.assertIn(expected, self.problem(text))

    def test_where_tells_about_the_room(self):
        world = self.world(ROOM + "[put: Mara at chair]\n[face: Mara to table]")
        text = "\n".join(world.describe(world.time))
        for expected in ("sitting, facing table.", "Objects in Kitchen:", "chair: ", "to sit on", "Walls of Kitchen"):
            self.assertIn(expected, text)

    def test_shared_file(self):
        self.world("[use: house]\n[place: Kitchen]\n[put: Mara at table]", house=ROOM)


class Film(ScriptCase):
    make = WholeFilm.make

    def test_a_film_with_shapes(self):
        mix = self.make(ROOM + """[emitter: purr, sound wind, at table, volume 20]
[start: purr]
[put: Mara at table]
[put: Keeper at Hall]
[follow: Mara, closely]
[face: Mara to hall door]
Keeper: Let me in.
[open: hall door]
[move: Keeper to chair, nowait]
Keeper: Coming.
[face: Keeper, angle 90]
Keeper: There.
[move: Mara to couch bed]
[sound: click, at wardrobe]
""")
        self.assertAlmostEqual(float(np.abs(mix).max()), 0.89, 2)
        self.assertIn("Mara turns to hall door", self.timeline)


del WholeFilm  # so its own tests aren't run twice

if __name__ == "__main__":
    unittest.main()
