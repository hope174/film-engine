"""Tests for loudness, the limiter and how music dips under speech. Nothing is played."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import loudness, mixcheck, render

SR = 44100


def tone(freq, seconds=3.0, level=1.0):
    t = np.arange(int(SR * seconds)) / SR
    return np.repeat((level * np.sin(2 * np.pi * freq * t))[:, None], 2, axis=1).astype(np.float32)


class Loudness(unittest.TestCase):
    def test_meter_matches_the_standard(self):
        one_ear = tone(997)
        one_ear[:, 1] = 0
        self.assertAlmostEqual(loudness.loudness(one_ear), -3.01, 1)

    def test_silence_is_left_out(self):
        talk = tone(997, level=0.1)
        gaps = np.concatenate([talk, np.zeros((SR * 10, 2), np.float32), talk])
        self.assertAlmostEqual(loudness.loudness(gaps), loudness.loudness(talk), delta=0.5)
        self.assertIsNone(loudness.loudness(np.zeros((SR, 2), np.float32)))

    def test_a_loud_bang_does_not_turn_the_voices_down(self):
        talk = tone(997, 6, 0.05)
        bang = talk.copy()
        bang[SR * 3:SR * 3 + 2000] += 3
        self.assertAlmostEqual(loudness.film_gain(talk, talk), loudness.film_gain(talk, bang))
        self.assertAlmostEqual(loudness.loudness(talk * loudness.film_gain(talk, bang)), loudness.VOICE_LOUDNESS, 1)

    def test_limiter(self):
        clip = tone(997, 40, 0.5)
        clip[SR * 35:SR * 35 + 4000] *= 6
        clip[5:9] = 4  # right at the start too
        out, gain = loudness.limit(clip)
        self.assertLessEqual(loudness._peaks(out).max(), loudness.CEILING * 1.01)
        np.testing.assert_array_equal(out[SR * 5:SR * 34], clip[SR * 5:SR * 34])
        moments = mixcheck._held_moments(gain)
        self.assertEqual([round(at) for at, _ in moments], [0, 35])
        for tiny in (0, 1, 50):
            self.assertEqual(len(loudness.limit(clip[:tiny])[0]), tiny)

    def test_music_dips_most_where_words_are(self):
        def left(freq):
            clip = tone(freq)
            return render._dip(clip, np.ones(len(clip), np.float32))[SR:2 * SR].std() / clip[SR:2 * SR].std()

        self.assertAlmostEqual(left(1100), render.DUCK_WORDS, 1)
        self.assertAlmostEqual(left(60), render.DUCK_LEVEL, 1)
        self.assertAlmostEqual(left(12000), render.DUCK_LEVEL, 1)
        clip = tone(1000)
        np.testing.assert_array_equal(render._dip(clip, np.zeros(len(clip), np.float32)), clip)


if __name__ == "__main__":
    unittest.main()
