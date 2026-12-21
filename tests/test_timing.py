"""Tests for the timing checks: doorway stops, sounds that stop too soon, and counted sounds.

    python -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from filmengine.timing import Heard, Moved, Said, count_notes, mention_notes, runs, walk_notes


class Walks(unittest.TestCase):
    def test_standing_in_a_doorway(self):
        notes = walk_notes([Moved("Mara", 0, 5, "office door", True), Moved("Mara", 8, 12, "couch", False)])
        self.assertEqual(len(notes), 1)
        self.assertIn("stands still at office door for 3.0 seconds", notes[0][1])

    def test_no_note_for_a_spot_or_a_long_stay(self):
        self.assertEqual(walk_notes([Moved("Mara", 0, 5, "sink", False), Moved("Mara", 8, 12, "couch", False)]), [])
        self.assertEqual(walk_notes([Moved("Mara", 0, 5, "office door", True), Moved("Mara", 30, 32, "couch", False)]), [])

    def test_talking_too_long(self):
        notes = walk_notes([Moved("Mara", 0, 5, "couch", False, short=4.0)])
        self.assertIn("ends 4.0 seconds before the talking", notes[0][1])


class Mentions(unittest.TestCase):
    def beeps(self, last):
        return [Heard(t, t + 1.1, "smoke alarm", "Kitchen") for t in range(0, last + 1, 2)]

    def test_alarm_stops_before_a_line_about_it(self):
        lines = [Said(12, 14, "L085 Describer", "Keeper waves a dish towel under the smoke alarm.", "Kitchen")]
        notes = mention_notes(runs(self.beeps(10)), lines)
        self.assertEqual(len(notes), 1)
        self.assertIn("L085 Describer", notes[0][1])

    def test_alarm_still_going(self):
        lines = [Said(12, 14, "L085 Describer", "Keeper waves a dish towel under the smoke alarm.", "Kitchen")]
        self.assertEqual(mention_notes(runs(self.beeps(16)), lines), [])

    def test_two_sounds_are_not_a_run(self):
        self.assertEqual(runs(self.beeps(2)), [])


class Counts(unittest.TestCase):
    def eggs(self, cracks):
        return [Heard(i * 3.45, i * 3.45 + 1, "cracking_egg_edited", "Kitchen") for i in range(cracks)] + [
            Heard(20, 22, "egg_pour_into_pan_edited", "Kitchen")]

    def test_right_count(self):
        lines = [Said(0, 3, "L010 Describer", "Mara cracks three eggs into the bowl.", "Kitchen")]
        self.assertEqual(count_notes(lines, self.eggs(3)), [])

    def test_wrong_count(self):
        lines = [Said(0, 3, "L010 Describer", "Mara cracks three eggs into the bowl.", "Kitchen")]
        notes = count_notes(lines, self.eggs(2))
        self.assertEqual(len(notes), 1)
        self.assertIn("plays 2 times", notes[0][1])

    def test_a_dozen_from_one_sound(self):
        lines = [Said(0, 3, "L010 Keeper", "Twelve shrimp, all peeled.", "Kitchen")]
        self.assertEqual(count_notes(lines, [Heard(1, 30, "peeling_shrimp", "Kitchen")]), [])

    def test_nothing_to_count(self):
        lines = [Said(0, 3, "L010 Keeper", "Thirty minutes, at three hundred and fifty degrees.", "Kitchen")]
        self.assertEqual(count_notes(lines, self.eggs(2)), [])


if __name__ == "__main__":
    unittest.main()
