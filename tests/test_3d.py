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
from filmengine.script import parse_options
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

    def put(self, clip, words):
        return self.placer.put(clip, parse_options(words))

    def test_pitch_drops_as_something_goes_past(self):
        t = np.arange(44100 * 6) / 44100
        tone = np.repeat((0.3 * np.sin(2 * np.pi * 1000 * t))[:, None], 2, axis=1).astype(np.float32)
        out = self.put(tone, "past left to right, mph 60")

        def pitch(at):
            part = out[int(at * 44100):][:22050].sum(axis=1) * np.hanning(22050)
            return np.abs(np.fft.rfft(part, 44100 * 4)).argmax() / 4
        shift = 60 * 0.447 / 343.3
        self.assertAlmostEqual(pitch(0.5), 1000 / (1 - shift), delta=6)
        self.assertAlmostEqual(pitch(5.0), 1000 / (1 + shift), delta=6)
        self.assertLess(np.abs(np.diff(out, axis=0)).max(), 0.3)

    def test_loudest_as_it_passes(self):
        clip = effects._filter(noise(16), "bandpass", [200, 3000], order=2)
        for words in ("past left to right, distance 4, mph 60", "past front to back, up 80, distance 5, mph 90"):
            full = self.put(clip, words)
            flat = effects.OldPlacer().put(clip, parse_options(words))
            blocks = np.sqrt((full[:16 * 44100].reshape(-1, 4410, 2) ** 2).mean(axis=(1, 2)))
            self.assertAlmostEqual(blocks.argmax() / 10, 8, delta=0.35)
            middle = slice(int(7.8 * 44100), int(8.2 * 44100))
            self.assertLess(abs(20 * np.log10(full[middle].std() / flat[middle].std())), 6, words)

    def test_circling_goes_round(self):
        out = self.put(noise(4), "circling, every 4")
        ears = [out[int(44100 * s):][:4410].std(axis=0) for s in (0.95, 2.95)]
        self.assertGreater(ears[0][1], 1.5 * ears[0][0])
        self.assertGreater(ears[1][0], 1.5 * ears[1][1])

    def test_all_around_is_even_and_keeps_two_channels(self):
        rain = np.random.default_rng(2).normal(0, 0.1, (44100, 2)).astype(np.float32)
        out = self.put(rain, "all around, left")
        self.assertAlmostEqual(out[:, 0].std() / out[:, 1].std(), 1, delta=0.25)
        self.assertLess(np.corrcoef(out.T)[0, 1], 0.9)

    def test_every_journey_stays_in_bounds(self):
        for words in effects.JOURNEYS:
            for extra in ("", ", up 80, distance 5, mph 300", ", behind, wide"):
                out = self.put(noise(2), words + extra)
                self.assertEqual(out.shape, (88200, 2))
                self.assertTrue(np.isfinite(out).all() and 0 < np.abs(out).max() < 3, words + extra)

    def test_tiny_and_empty_sounds(self):
        for n in (0, 1, 5):
            self.assertEqual(len(self.placer.position(np.zeros((n, 2), dtype=np.float32), 90, 1)), n)


class Films(ScriptCase):
    make = WholeFilm.make
    SCRIPT = HOME + "[put: Mara at sink]\nMara: Hi.\n[move: Mara to stove]\n[sound: beep, overhead]"

    @unittest.skipIf(REASON, REASON)
    def test_a_film_in_3d(self):
        self.make(self.SCRIPT)
        self.assertIn("3D sound, for headphones", self.timeline)

    def test_falls_back_when_it_does_not_work(self):
        said = []
        with mock.patch.object(openal3d, "works_here", lambda: "It crashed."):
            self.make(self.SCRIPT, said=said)
        self.assertIn("Warning: OpenAL did not work", self.timeline)
        self.assertEqual(sum(s.startswith("Warning:") for s in said), 2)  # when it happens, and at the end
        self.assertTrue(said[-1].startswith("Warning:"))

    @unittest.skipIf(REASON, REASON)
    def test_falls_back_when_it_fails_half_way(self):
        with mock.patch.object(openal3d, "works_here", lambda: "It crashed."):
            ordinary = self.make(self.SCRIPT)
        with mock.patch.object(openal3d.Ears, "draw", side_effect=openal3d.OpenALError("Broken.")):
            np.testing.assert_array_equal(self.make(self.SCRIPT), ordinary)
        with mock.patch.object(openal3d.Placer, "place", side_effect=openal3d.OpenALError("Broken.")):
            np.testing.assert_array_equal(self.make(self.SCRIPT), ordinary)
        self.make(self.SCRIPT)  # and it still works afterwards
        self.assertIn("3D sound, for headphones", self.timeline)

    @unittest.skipIf(REASON, REASON)
    def test_old_sound_cannot_be_chosen(self):
        said = []
        self.make("3D sound: off\n" + self.SCRIPT, said=said)
        self.assertIn("3D sound, for headphones", self.timeline)
        self.assertIn("has been retired", said[0])
        self.assertIn("always on", self.problem("3D sound: loud"))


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
