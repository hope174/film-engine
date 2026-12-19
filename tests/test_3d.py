"""Tests for 3D sound. Nothing is played. Skipped where OpenAL doesn't work."""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from filmengine import effects, openal3d, render
from test_stage import HOME, ScriptCase, WholeFilm

REASON = openal3d.works_here()


def noise(seconds=1.0):
    rng = np.random.default_rng(1)
    return np.repeat(rng.normal(0, 0.1, (int(44100 * seconds), 1)), 2, axis=1).astype(np.float32)


@unittest.skipIf(REASON, REASON)
class Direction(unittest.TestCase):
    def setUp(self):
        ears = openal3d.Ears()
        self.placer = openal3d.Placer(ears.__enter__())
        self.addCleanup(ears.__exit__)

    def test_straight_ahead_is_untouched(self):
        np.testing.assert_allclose(self.placer.position(noise(), 0, 1), noise(), atol=1e-6)

    def test_sides(self):
        left = self.placer.position(noise(), -60, 1).std(axis=0)
        right = self.placer.position(noise(), 60, 1).std(axis=0)
        self.assertGreater(left[0], 1.5 * left[1])
        np.testing.assert_allclose(left, right[::-1], rtol=0.05)

    def test_above_differs_from_ahead_but_stays_in_the_middle(self):
        above = self.placer.position(noise(), 0, 1, up=60)
        self.assertGreater(np.abs(above - noise()).max(), 0.01)
        self.assertAlmostEqual(above[:, 0].std() / above[:, 1].std(), 1, 1)

    def test_same_every_time_and_nothing_left_over(self):
        first = self.placer.position(noise(), 90, 1)
        self.placer.position(noise(0.2) * 5, -90, 1)
        np.testing.assert_array_equal(first, self.placer.position(noise(), 90, 1))

    def test_moving_has_no_clicks(self):
        t = np.arange(44100 * 2) / 44100
        tone = np.repeat((0.3 * np.sin(2 * np.pi * 200 * t))[:, None], 2, axis=1).astype(np.float32)
        angle = np.linspace(-180, 180, 201)
        moved = self.placer.place(tone, angle, np.ones(201), np.zeros(201))
        self.assertLess(np.abs(np.diff(moved, axis=0)).max(), 3 * np.abs(np.diff(tone, axis=0)).max())

    def test_loudness_stays_close_to_ordinary_sound(self):
        voice = effects._filter(noise(), "bandpass", [200, 3000], order=2)
        for angle in (0, -30, 60, 120, 180):
            flat = np.sqrt((effects.position(voice, angle, 1) ** 2).mean())
            full = np.sqrt((self.placer.position(voice, angle, 1) ** 2).mean())
            self.assertLess(abs(20 * np.log10(full / flat)), 4, angle)

    def test_tiny_and_empty_sounds(self):
        for n in (0, 1, 5):
            self.assertEqual(len(self.placer.position(np.zeros((n, 2), dtype=np.float32), 90, 1)), n)


class Films(ScriptCase):
    make = WholeFilm.make
    SCRIPT = "3D sound: on\n" + HOME + "[put: Mara at sink]\nMara: Hi.\n[move: Mara to stove]\n[sound: beep, overhead]"

    @unittest.skipIf(REASON, REASON)
    def test_a_film_in_3d(self):
        self.make(self.SCRIPT)
        self.assertIn("3D sound, for headphones", self.timeline)

    def test_falls_back_when_it_does_not_work(self):
        ordinary = self.make(self.SCRIPT.replace("on\n", "off\n", 1))
        with mock.patch.object(openal3d, "works_here", lambda: "It crashed."):
            np.testing.assert_array_equal(self.make(self.SCRIPT), ordinary)
        self.assertIn("did not work on this computer", self.timeline)

    @unittest.skipIf(REASON, REASON)
    def test_falls_back_when_it_fails_half_way(self):
        ordinary = self.make(self.SCRIPT.replace("on\n", "off\n", 1))
        with mock.patch.object(openal3d.Ears, "draw", side_effect=openal3d.OpenALError("Broken.")):
            np.testing.assert_array_equal(self.make(self.SCRIPT), ordinary)
        with mock.patch.object(openal3d.Placer, "place", side_effect=openal3d.OpenALError("Broken.")):
            np.testing.assert_array_equal(self.make(self.SCRIPT), ordinary)
        self.make(self.SCRIPT)  # and it still works afterwards
        self.assertIn("3D sound, for headphones", self.timeline)

    def test_bad_setting(self):
        self.assertIn("on or off", self.problem("3D sound: loud"))


class Trying(unittest.TestCase):
    """The test in a separate process has to survive anything OpenAL does."""

    def verdict(self, **run):
        with mock.patch.object(openal3d, "_verdict", None), mock.patch.object(openal3d.subprocess, "run", **run):
            return openal3d.works_here()

    def test_crash_freeze_and_failure(self):
        crash = subprocess.CompletedProcess([], 0xC0000005, "", "")
        self.assertIn("crashed", self.verdict(return_value=crash))
        self.assertIn("froze", self.verdict(side_effect=subprocess.TimeoutExpired("x", 30)))
        self.assertIn("could not be tried", self.verdict(side_effect=OSError("no")))
        told = subprocess.CompletedProcess([], 1, "\nOpenAL made no sound.\n", "")
        self.assertEqual(self.verdict(return_value=told), "OpenAL made no sound.")

    def test_missing_library(self):
        with mock.patch.object(openal3d, "_library", None), \
                mock.patch.object(openal3d, "LIBRARY", Path("nowhere.dll")):
            with self.assertRaises(openal3d.OpenALError):
                openal3d.Ears()


del WholeFilm  # so its own tests aren't run twice

if __name__ == "__main__":
    unittest.main()
