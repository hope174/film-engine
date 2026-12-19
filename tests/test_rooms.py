"""Tests for reverb and for hearing films through different heads. Nothing is played."""

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from filmengine import openal3d, render, reverb
from test_stage import HOME, ScriptCase, WholeFilm

REASON = openal3d.works_here()
SR = 44100


@unittest.skipIf(REASON, REASON)
class Drawing(unittest.TestCase):
    def setUp(self):
        self.ears = openal3d.Ears()
        self.ears.__enter__()
        self.addCleanup(self.ears.__exit__)
        self.noise = np.random.default_rng(1).normal(0, 0.1, SR).astype(np.float32)

    def draw(self, angle, up=0.0):
        return self.ears.draw(self.noise, np.array([float(angle)]), np.array([float(up)]))

    def test_every_head(self):
        self.assertEqual(openal3d.heads()[0], "average")
        self.assertGreater(len(openal3d.heads()), 3)
        usual, sides = self.draw(90), []
        for head in openal3d.heads():
            self.ears.wear(head)
            right, left, ahead = self.draw(90).std(axis=0), self.draw(-90).std(axis=0), self.draw(0).std(axis=0)
            self.assertGreater(right[1], 2 * right[0], head)
            self.assertGreater(left[0], 2 * left[1], head)
            self.assertAlmostEqual(ahead[0] / ahead[1], 1, 1, head)
            sides.append(tuple(np.round(right, 5)))
        self.assertEqual(len(set(sides)), len(sides), "two heads sound the same")
        self.ears.wear("average")
        np.testing.assert_array_equal(usual, self.draw(90))

    def room(self, room):
        click = np.zeros(SR // 2, dtype=np.float32)
        click[300] = 1
        return self.ears.room(click, np.zeros(1), np.zeros(1), room)

    def test_every_room_dies_away_as_asked(self):
        for name, room in reverb.ROOMS.items():
            out = self.room(room)
            self.assertTrue(np.isfinite(out).all())
            self.assertLess(np.abs(out[:300 + 60]).max(), 1e-3, f"{name} puts the sound itself in")
            left = np.cumsum((out ** 2).sum(axis=1)[::-1])[::-1]
            level = 10 * np.log10(left / left[0] + 1e-15)
            seconds = 3 * (np.argmax(level < -25) - np.argmax(level < -5)) / SR
            self.assertAlmostEqual(seconds / room.decay, 1, delta=0.25, msg=name)
            self.assertLess(np.abs(out[-400:]).max(), np.abs(out).max() / 300, f"{name} is cut off")

    def test_amount_and_brightness(self):
        hall = reverb.ROOMS["hallway"]
        power = [(self.room(hall.changed(amount=a)) ** 2).sum() for a in (20, 40)]
        self.assertAlmostEqual(power[1] / power[0], 4, 2)

        def high(room):
            spectrum = np.abs(np.fft.rfft(self.room(room).sum(axis=1))) ** 2
            return spectrum[len(spectrum) // 4:].sum() / spectrum.sum()
        self.assertGreater(high(hall.changed(brightness=90)), 3 * high(hall.changed(brightness=10)))

    def test_nothing_is_left_over_in_the_next_sound(self):
        before = self.draw(40)
        self.room(reverb.ROOMS["church"])
        np.testing.assert_allclose(before, self.draw(40), atol=1e-5)  # 100 dB down


class Words(ScriptCase):
    def test_reverb_words(self):
        usual, heavy = reverb.ROOMS["hallway"], reverb.describe("hallway", ["heavy"])
        self.assertGreater(heavy.amount, usual.amount)
        self.assertEqual(reverb.describe("hallway", ["heavy"], {"amount": 12}).amount, 12)
        world = self.world(HOME + "[reverb: hallway, dull, amount 25, decay 0.5 seconds]")
        room = world.reverb_of("kitchen", world.time)
        self.assertEqual((room.amount, room.decay, room.brightness), (25, 0.5, 10))
        self.assertIn("Reverb in Kitchen: amount 25", "\n".join(world.describe(world.time)))
        self.assertIsNone(self.world(HOME + "[reverb: cave]\n[reverb: off]").reverb_of("kitchen", 99))

    def test_shared_file(self):
        world = self.world("[use: house]\n[place: Hall]", house="[place: Hall]\n[reverb: hallway]\n")
        self.assertIsNotNone(world.reverb_of("hall", world.time))

    def test_mistakes(self):
        self.assertIn("Start with a place", self.problem("[reverb: hallway]"))
        self.assertIn("Did you mean hallway", self.problem(HOME + "[reverb: hallways]"))
        self.assertIn("I don't understand", self.problem(HOME + "[reverb: hallway, amount lots]"))
        self.assertIn("I don't know the ears", self.problem("[ears: elephant]"))
        self.assertIn("I don't know the ears", self.problem("Ears: elephant"))
        self.assertIn("Reverb can be", self.problem("Reverb: sometimes"))

    def test_chosen_ears(self):
        with mock.patch.object(openal3d, "EARS_FILE", self.folder / "ears.txt"):
            self.assertEqual(openal3d.chosen_head(), "average")
            for text, expected in (("Studio\n", "studio"), ("elephant", "average")):
                (self.folder / "ears.txt").write_text(text)
                self.assertEqual(openal3d.chosen_head(), expected)


@unittest.skipIf(REASON, REASON)
class Films(ScriptCase):
    make = WholeFilm.make
    TWO_ROOMS = """[place: Kitchen]
[walls: left 1.5, right 1.5, ahead 1.2, back 1.5]
[door: doorway, to Hall, right 1.5, width 0.5, {door}]
[place: Hall, from Kitchen, right 2.5]
[walls: left 0.9, right 2, ahead 0.6, back 0.6]
{reverb}
[place: Kitchen]
[put: Keeper at Hall]
Keeper: Hello.
[pause 3]
"""

    def answers(self, text):
        """The loudness of each reverb, and the film."""
        found, real = [], render._answers
        with mock.patch.object(render, "_answers", lambda *a: found.append(real(*a)) or found[-1]):
            mix = self.make(text)
        return [float(np.sqrt((a.audio ** 2).sum())) for group in found for a in group], mix

    def test_only_what_is_in_the_place_gets_reverb(self):
        where = "[place: Church]\n[reverb: church]\n"
        self.assertEqual(self.answers(where + "Mara: I am only telling the story.")[0], [])
        self.assertEqual(self.answers(where + "Mara (left, thinking): Nobody hears this.")[0], [])
        self.assertEqual(self.answers(where + "[sound: click, left, dry]")[0], [])
        self.assertEqual(len(self.answers(where + "Mara (left): Hello.")[0]), 1)
        self.assertEqual(len(self.answers(where + "[put: Mara, distance 1]")[0]), 1)

    def test_no_reverb_means_the_same_film(self):
        film = "{}[place: Kitchen]\n{}[put: Mara, angle 50, distance 2]\nMara: Hello."
        plain = self.make(film.format("", ""))
        np.testing.assert_array_equal(plain, self.make(film.format("Reverb: off\n", "[reverb: cave]\n")))
        self.assertGreater(np.abs(plain - self.make(film.format("", "[reverb: cave]\n"))).max(), 0.001)

    def test_share_for_the_whole_film(self):
        film = "Reverb: {}\n[place: Kitchen]\n[reverb: hallway]\n[put: Mara, distance 1]"
        full, half = (self.answers(film.format(n))[0][0] for n in (100, 50))
        self.assertAlmostEqual(full / half, 2, 1)

    def test_a_hallway_is_heard_through_its_doorway(self):
        heard, _ = self.answers(self.TWO_ROOMS.format(door="open", reverb="[reverb: hallway]"))
        shut, _ = self.answers(self.TWO_ROOMS.format(door="closed", reverb="[reverb: hallway]"))
        self.assertEqual((len(heard), len(shut)), (1, 1))
        self.assertGreater(heard[0], 1.3 * shut[0])
        # Reverb in the kitchen, where we are, answers what comes in from the hall.
        kitchen = "[place: Kitchen]\n[reverb: kitchen]"
        self.assertEqual(len(self.answers(self.TWO_ROOMS.format(door="open", reverb=kitchen))[0]), 1)

    def test_walking_from_room_to_room(self):
        self.make(self.TWO_ROOMS.format(door="open", reverb="[reverb: cave]")
                  + "[follow: Keeper]\n[move: Keeper to Kitchen, nowait]\nKeeper: I am coming in.\n[pause 2]")

    def test_changing_ears(self):
        film = "[place: Kitchen]\n{}[put: Mara, angle 90, distance 1]\nMara: One.\n{}Mara: Two."
        usual = self.make(film.format("", ""))
        changed = self.make(film.format("", "[ears: studio]\n"))
        self.assertGreater(np.abs(usual - changed).max(), 0.001)
        self.assertIn("now heard through the studio ears", self.timeline)
        self.make("Ears: small\n" + film.format("", ""))
        self.assertIn("Ears: small", self.timeline)

    def test_old_sound_has_no_reverb(self):
        with mock.patch.object(openal3d, "works_here", lambda: "It crashed."):
            self.assertEqual(self.answers("Ears: studio\n[place: Cave]\n[reverb: cave]\n[put: Mara, distance 1]")[0], [])


del WholeFilm  # so its own tests aren't run twice

if __name__ == "__main__":
    unittest.main()
