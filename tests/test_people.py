"""Tests for what people do and carry, and for the checks that keep a story believable. They play nothing."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from filmengine import render
from filmengine.errors import ScriptErrors
from test_stage import ScriptCase, WholeFilm

ROOMS = """[place: Kitchen]
[walls: left 1.5, right 1.5, ahead 1.2, back 1.5]
[object: counter, ahead 1, width 2, depth 0.4]
[object: table, left 0.5, back 0.8, width 0.8, depth 0.5]
[object: couch, right 1, back 1, seat]
[spot: far end, left 0.9, ahead 1]
[door: side door, to Yard, right 1.5]
[item: mug, at counter, lift click, set down thud, sip beep, holds coffee]
[put: Mara, ahead 0.6]
[put: Keeper, left 0.4, ahead 0.6]
"""


class Doing(ScriptCase):
    def mistake(self, text):
        _, problems = render.rehearse(self.read(ROOMS + text))
        self.assertEqual(len(problems), 1, [str(p) for p in problems])
        return problems[0].message

    def noticed(self, text):
        world = self.world(ROOMS + text)
        return [words for _, words in world.noticed]

    def test_an_item_goes_where_its_holder_goes(self):
        world = self.world(ROOMS + "[Mara: pick up the mug]\n[Mara: walk to couch]")
        self.assertEqual(world.find("mug").character, "mara")
        self.assertEqual(world.poses["mara"][-1][1], "sitting")
        self.assertIn("holding mug", "\n".join(world.describe(world.time)))

    def test_passing_something_on(self):
        world = self.world(ROOMS + "[Mara: pick up mug]\n[Mara: give mug to Keeper]\n[Keeper: finish mug]\n[Keeper: put mug on counter]")
        self.assertEqual((world.items["mug"].holder, world.items["mug"].contents), (None, ""))
        self.assertEqual(world.people["keeper"].holding + world.people["mara"].holding, [])
        self.assertEqual(world.find("mug").position, world.find("counter").position)

    def test_what_cannot_happen(self):
        for text, words in (("[Mara: drink from mug]", "isn't holding mug"),
                            ("[Keeper: pick up mug]\n[Mara: pick up mug]", "Keeper has mug"),
                            ("[Keeper: pick up mug]\n[Mara: put down mug]", "Keeper has it"),
                            ("[Mara: walk to couch]\n[Mara: pick up mug]", "too far away"),
                            ("[Mara: walk to Yard]\n[Mara: pick up mug]", "another room"),
                            ("[Mara: pick up mug]\n[Mara: empty mug]\n[Mara: sip mug]", "is empty"),
                            ("[Mara: pick up jug]", "an item called"),
                            ("[Mara: fall asleep]\n[Mara: walk to couch]", "asleep"),
                            ("[Mara: fall asleep]\n[Mara: pick up mug]", "asleep"),
                            ("[Keeper: pick up mug]\n[Mara: fall asleep]\n[Keeper: give mug to Mara]", "asleep"),
                            ("[Mara: wake up]", "isn't asleep"),
                            ("[Mara: walk to couch]\n[Mara: use far end]", "too far away"),
                            ("[Keeper: open side door]", "too far away"),
                            ("[item: cup]", "Say where cup is")):
            self.assertIn(words, self.mistake(text), text)

    def test_unknown_deeds_are_explained(self):
        with self.assertRaises(ScriptErrors) as caught:
            self.read(ROOMS + "[Mara: juggle mug]")
        self.assertIn("don't know how Mara can", str(caught.exception))

    def test_odd_things_are_only_noted(self):
        self.assertIn("talks while asleep", self.noticed("[Mara: lie down]\n[Mara: fall asleep]\nMara: Hello.\nMara: Again.")[0])
        self.assertEqual(self.noticed("[Mara: lie down]\n[Mara: fall asleep]\nMara (dream): Hello.\n[Mara: wake up]\nMara: Hi."), [])
        self.assertIn("standing up", self.noticed("[Mara: fall asleep]\n[Mara: wake up]")[0])
        self.assertIn("still holding mug", self.noticed("[Mara: pick up mug]\n[Mara: sit]\n[Mara: go to sleep]\n[Mara: wake up]")[0])
        self.assertIn("nobody is near", self.noticed("[open: side door]")[0])
        self.assertEqual(self.noticed("[Mara: walk to side door]\n[open: side door]\n[Mara: close side door]"), [])
        three = "".join(f"[item: cup {i}, at counter]\n[Mara: take cup {i}]\n" for i in (1, 2, 3))
        self.assertIn("carrying 3 things", self.noticed(three)[0])

    def test_one_item_can_be_like_another(self):
        world = self.world(ROOMS + "[item: big mug, like mug, at table, set down knock]")
        big = world.items["big mug"]
        self.assertEqual(big.sounds, {"lift": "click", "set down": "knock", "sip": "beep"})
        self.assertEqual(big.contents, "coffee")

    def test_someone_called_waiter_can_do_things(self):
        script = self.read("Waiter = Microsoft David\n" + ROOMS + "[put: Waiter, ahead 0.6]\n[Waiter: take mug, sound knock, volume 50]")
        cue = script.events[-2]
        self.assertEqual((cue.action, cue.name, cue.words["sound"], cue.options.gain), ("act", "Waiter", "knock", 0.5))

    def test_walking_running_and_turning_are_ordinary_cues(self):
        events = self.read(ROOMS + "[Mara: run to couch, nowait]\n[Mara: look at the table]\n[Mara: face ahead]").events
        self.assertEqual([e.action for e in events[-4:-1]], ["move", "face", "face"])
        self.assertEqual((events[-4].options.pace, events[-4].options.nowait), (0.3, True))


class Heard(WholeFilm):
    def test_the_sounds_of_an_item_come_from_where_it_is(self):
        mix = self.make(ROOMS + "[Mara: pick up mug]\n[Mara: drink from mug, nowait]\n[Mara: put down mug, sound knock]")
        self.assertGreater(float(np.abs(mix).max()), 0.1)
        for words in ("[Mara: pick up mug]", "[Mara: drink from mug]", "[Mara: put down mug]"):
            self.assertIn(words, self.timeline)


if __name__ == "__main__":
    unittest.main()
