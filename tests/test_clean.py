"""Tests for the word check, private rules, groups of recordings, crossfades, stopping single sounds and music that ends on time.

    python -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from scipy.io import wavfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine import audio, mixcheck, render, rules
from filmengine.audio import SAMPLE_RATE
from filmengine.timing import Heard
from test_stage import ScriptCase


def tone(seconds, level=0.1, seed=1):
    noise = np.random.default_rng(seed).normal(0, level, int(seconds * SAMPLE_RATE)).astype(np.float32)
    return np.repeat(noise[:, None], 2, axis=1)


class CoveredWords(unittest.TestCase):
    def notes(self, level, own_room=False):
        voice, other = tone(3), tone(1.5, level, 2)
        voices = np.zeros((5 * SAMPLE_RATE, 2), dtype=np.float32)
        render._add(voices, voice, 1.0)
        mix = voices.copy()
        render._add(mix, other, 2.0)
        return mixcheck.covered_notes([(1.0, voice, "L001 Mara", "Hello.")], [(2.0, other, "pan")], mix, voices,
                                      [(2.0, other)] if own_room else [])

    def test_a_loud_sound_covers_words(self):
        (at, words), = self.notes(0.3)
        self.assertAlmostEqual(at, 2.0, delta=0.2)
        self.assertIn("under pan", words)
        self.assertIn("Hello.", words)

    def test_a_quiet_one_does_not(self):
        self.assertEqual(self.notes(0.03), [])

    def test_the_reverb_of_a_voice_covers_nothing(self):
        self.assertEqual(self.notes(0.3, own_room=True), [])


class PrivateRules(ScriptCase):
    def broken(self, text, wanted):
        script = self.read(text, **{"Rules to check": wanted})
        return " ".join(words for _, words in rules.broken(script, rules.load(script.path)))

    def test_words(self):
        self.assertIn('says "Darned"', self.broken("Mara: Darned thing.", "Never say: darn*"))
        self.assertEqual(self.broken("Mara: Hello, he'll be in his shell.", "Never say: hell"), "")

    def test_sounds_and_styles(self):
        self.assertIn("never to play beep", self.broken("[sound: beep]", "Never play: b*p"))
        self.assertIn('never to use "whisper"', self.broken("Mara (whispering): Hello.", "Never use: whisper"))

    def test_group_members_are_checked(self):
        self.assertIn("never to play beep", self.broken("[group: bells, chime, beep]\n[sound: bells]", "Never play: beep"))

    def test_the_cast(self):
        self.assertIn("never to have Mara", self.broken("", "Never cast: Mara"))
        self.assertEqual(self.broken("", "Always cast: Mara = Microsoft Zira"), "")
        self.assertIn("should be", self.broken("", "Always cast: Mara = Microsoft Zira, soft"))

    def test_a_line_that_makes_no_sense(self):
        self.assertIn("don't understand", self.broken("", "Do not shout"))

    def test_repeats(self):
        wanted = rules.Rules(twice=[(20.0, "mug*")])
        sounds = [Heard(0, 1, "mug1", ""), Heard(10, 11, "mug1", ""), Heard(12, 13, "mug2", ""), Heard(40, 41, "mug1", ""),
                  Heard(41, 42, "egg", ""), Heard(42, 43, "egg", "")]
        self.assertEqual([at for at, _ in rules.repeats(sounds, wanted)], [10])


class Laid(ScriptCase):
    """Lays out a film, and keeps what would be mixed."""
    def lay(self, text):
        kept = {}

        def foreseen(placed, world, total, placer, wear_at, notes, moves, said, finished, scenes, twice):
            kept.update(placed=placed, total=total, notes=" ".join(w for _, w in notes), said=said, beds=finished)
            return []

        with mock.patch.object(render, "_foreseen", foreseen):
            render.foresee(self.read(text))
        return kept

    def sounds(self, kept):
        return [p for p in kept["placed"] if p.kind == "sound"]

    def test_a_group_takes_turns(self):
        sounds = self.sounds(self.lay("[group: bells, chime, beep, click volume 50]\n" + "[sound: bells]\n" * 4))
        self.assertEqual([p.label for p in sounds], ["chime", "beep", "click", "chime"])
        self.assertAlmostEqual(mixcheck.level(sounds[0].audio), mixcheck.level(sounds[1].audio), delta=1.5)

    def test_a_group_with_a_missing_sound(self):
        script = self.read("[group: bells, chime, nothing-here]\n[sound: bells]")
        with self.assertRaisesRegex(Exception, "nothing-here"):
            render.check(script)

    def test_stop_ends_a_sound_that_plays_once(self):
        for stop in ("[stop rain]", "[stop all]"):
            rain, = self.sounds(self.lay(f"[sound: rain, nowait, length 6]\n[pause 2]\n{stop}\n[pause 6]"))
            self.assertAlmostEqual(audio.seconds(rain.audio), 2, delta=0.01)

    def test_stop_all_lets_a_short_sound_finish(self):
        chime, = self.sounds(self.lay("[sound: rain, nowait, length 4]\n[pause 2]\n[stop all]"))
        self.assertAlmostEqual(audio.seconds(chime.audio), 4, delta=0.01)

    def test_a_crossfade_overlaps(self):
        old, new = sorted(self.lay("[ambience: rain]\n[pause 5]\n[ambience: wind, crossfade 4]\n[pause 9]")["beds"],
                          key=lambda b: b.start)
        self.assertAlmostEqual(old.end, 9)
        self.assertEqual((new.start, new.options.fade_in, old.fade_out), (5, 4, 4))

    def test_music_ends_after_the_last_words(self):
        (self.folder / "sounds").mkdir()
        wavfile.write(self.folder / "sounds" / "long-piece.wav", SAMPLE_RATE, tone(30))
        kept = self.lay("[music: long-piece, end 2 after last words, fade in 1]\n[pause 1]")
        piece, = kept["beds"]
        end = kept["said"][-1].end
        self.assertAlmostEqual(piece.end - end, 2, delta=render.QUIET_SPOT + 0.8)
        self.assertGreaterEqual(kept["total"], piece.end)

    def test_where_the_new_words_do_not_belong(self):
        for line in ("[sound: rain, crossfade 3]", "[ambience: rain, end 3 after last words]",
                     "[music: drone, end 3 after last words, skip 2]", "Mara (crossfade 2): Hello.", "[group: bells, chime]"):
            self.assertTrue(self.problem(line))


if __name__ == "__main__":
    unittest.main()
