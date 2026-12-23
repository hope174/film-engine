"""Tests for real rooms (Pyroomacoustics) and Steam Audio. They need no internet and play nothing."""

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import acoustics, openal3d, render, reverb, shapes, steam
from tests.test_stage import ScriptCase, WholeFilm

WALLS = (-1.5, 1.5, -1.8, 1.8)
DEN = "[place: Den]\n[walls: left 1.5, right 1.5, ahead 1.8, back 1.8]\n"


class RealRooms(ScriptCase):
    def test_what_a_room_is_made_of(self):
        def decay(*args):
            return acoustics.measure(acoustics.shape(*args))[1]
        plain = decay(WALLS, "Foot_Wood")
        couch = shapes.Thing("couch", 0, 1, 1.2, 0.6, 0.8, kind="seat")
        self.assertLess(decay(WALLS, "Foot_Carpet"), plain)
        self.assertLess(decay(WALLS, "Foot_Wood", [couch]), plain)
        self.assertGreater(decay((-6, 6, -6, 6), "Foot_Wood"), plain)
        self.assertGreater(decay(WALLS, "Foot_Wood", (), (), ("bright",)), plain)

    def test_never_too_much(self):
        for size in (0.3, 1, 3, 10, 40):
            for words in ((), ("bright",), ("dull",)):
                amount, decay, brightness, _ = acoustics.measure(acoustics.shape((-size, size, -size, size), "tile", words=words))
                self.assertTrue(0 < amount <= acoustics.MOST_AMOUNT and 0 < decay <= 4 and 0 < brightness <= 70)

    def test_reflections_come_from_the_walls(self):
        room = acoustics.shape(WALLS)
        wide, deep, _ = room.size
        ears = np.array([[wide / 2, deep / 2, 1.2]])
        found = acoustics.reflections(room, np.array([[wide - 0.3, deep / 2, 1.2]]), ears)
        self.assertEqual(found.gain.shape, (6, 1))
        loudest = found.gain[:, 0].argmax()
        self.assertAlmostEqual(abs(found.up[:, 0]).max(), 45, delta=30)
        self.assertAlmostEqual(found.angle[loudest, 0], 90, delta=1)     # the wall right beside the source
        self.assertAlmostEqual(found.delay[loudest, 0], 0.6 / 343, places=4)
        self.assertTrue((found.delay > 0).all())

    def test_words(self):
        world = self.world(DEN + "[reverb: real, amount 12]")
        room = world.reverb_of("den", world.time)
        self.assertEqual(room.amount, 12)
        self.assertIsNotNone(room.shape)
        self.assertIn("has none", self.problem("[place: Den]\n[reverb: real]"))
        self.assertIsNone(self.world(DEN + "[reverb: hallway]").reverb_of("den", 99).shape)

    def test_without_the_library(self):
        with mock.patch.dict(sys.modules, {"pyroomacoustics": None}):
            self.assertIn("Setup.bat", self.problem(DEN + "[reverb: real]"))
            self.world(DEN + "[reverb: hallway]")


@unittest.skipIf(openal3d.works_here(), openal3d.works_here())
class Films(ScriptCase):
    make = WholeFilm.make

    def strength(self, reverbs, text="[put: Mara, angle 40, distance 1]\nMara: Hello."):
        """How strong the reverb of a film is, and the film."""
        found, real = [], render._answers
        with mock.patch.object(render, "_answers", lambda *a: found.append(real(*a)) or found[-1]):
            mix = self.make(DEN + reverbs + "\n" + text)
        return float(np.sqrt(sum((a.audio ** 2).sum() for group in found for a in group))), mix

    def test_about_as_strong_as_a_hallway(self):
        hallway, real = self.strength("[reverb: hallway]")[0], self.strength("[reverb: real]")[0]
        self.assertTrue(0.6 < real / hallway < 1.6, real / hallway)
        self.assertLess(self.strength("[reverb: real, dull]")[0], real)

    def test_moving_and_leaving(self):
        _, mix = self.strength("[reverb: real]", "[door: gap, to Hall, right 1.5, open]\n[place: Hall, from Den, right 2.5]\n[place: Den]\n"
                               "[put: Mara, left 1]\n[follow: Mara, closely]\n[move: Mara to Hall, nowait]\nMara: I am going out.\n[pause 2]")
        self.assertTrue(np.isfinite(mix).all())

    def test_other_reverbs_do_not_use_it(self):
        with mock.patch.object(acoustics, "reflections", side_effect=AssertionError), \
                mock.patch.object(acoustics, "measure", side_effect=AssertionError):
            self.strength("[reverb: hallway]")


class Steam(unittest.TestCase):
    N = 400
    WARDROBE = shapes.Thing("wardrobe", 0, 1, 0.6, 0.5, 1.9)

    def shade(self, thing, ready=True):
        x, one = np.linspace(-2, 2, self.N), np.ones(self.N)
        with mock.patch.object(steam, "ready", steam.ready if ready else lambda: False):
            return shapes.shade((x, 2 * one), 1.5 * one, (0 * one, 0 * one), 1.5 * one, [thing], [])

    @unittest.skipUnless(steam.ready(), "Steam Audio isn't installed")
    def test_agrees_with_the_simple_way(self):
        with_it, without = self.shade(self.WARDROBE), self.shade(self.WARDROBE, False)
        self.assertAlmostEqual(with_it.max(), without.max(), 2)
        self.assertLess(np.abs(with_it - without).mean(), 0.06)
        self.assertLess(np.abs(np.diff(with_it)).max(), 0.06)          # nothing jumps
        self.assertEqual((with_it[0], with_it[-1]), (0, 0))
        self.assertEqual(self.shade(shapes.Thing("table", 0, 1, 1.2, 0.4, 0.75)).max(), 0)
        steam.self_test()

    def test_trouble_means_the_simple_way(self):
        simple = self.shade(self.WARDROBE, False)
        with mock.patch.object(steam, "ready", lambda: True), mock.patch.object(steam, "_steam", None), \
                mock.patch.object(steam, "Steam", side_effect=steam.SteamError("no")):
            x, one = np.linspace(-2, 2, self.N), np.ones(self.N)
            out = shapes.shade((x, 2 * one), 1.5 * one, (0 * one, 0 * one), 1.5 * one, [self.WARDROBE], [])
        np.testing.assert_array_equal(out, simple)


class Reverbs(unittest.TestCase):
    def test_ordinary_ones_have_no_shape(self):
        self.assertTrue(all(room.shape is None for room in reverb.ROOMS.values()))


del WholeFilm  # so its own tests aren't run twice

if __name__ == "__main__":
    unittest.main()
