"""Tests for how quickly a line follows the one before it: after 0.3 and cut in 0.3.

    python -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import audio
from filmengine.script import OptionError, parse_options


class Answers(unittest.TestCase):
    def test_options(self):
        self.assertEqual(parse_options("after 0.3", spoken=True).after, 0.3)
        self.assertEqual(parse_options("loud, cut in 0.4", spoken=True).after, -0.4)
        self.assertIsNone(parse_options("loud", spoken=True).after)

    def test_only_for_lines(self):
        with self.assertRaises(OptionError):
            parse_options("after 0.3")

    def test_words_in(self):
        clip = np.concatenate([audio.silence(0.25), audio.silence(1.0) + 0.5, audio.silence(0.4)])
        first, last = audio.words_in(clip)
        self.assertAlmostEqual(first, 0.25, places=3)
        self.assertAlmostEqual(last, 1.25, places=3)
        self.assertEqual(audio.words_in(audio.silence(2))[1], 2.0)


if __name__ == "__main__":
    unittest.main()
