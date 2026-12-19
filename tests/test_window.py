"""Tests for the stage dialogs in Film Maker. The window is never shown, so it takes no focus.

    python -m unittest discover tests
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import wx
except ImportError:
    wx = None

SCRIPT = """Title: Test
Mara = Microsoft Zira
Keeper = Microsoft David
[place: Kitchen]
[spot: sink, angle -30, distance 0.9]
[door: front door, to porch, angle 35, distance 3]
[emitter: fire, sound fire, at sink]
[action: tap, what]
[sound: {what}]
[end]
Mara: Hello.
[put: Mara at sink]"""


@unittest.skipIf(wx is None, "wxPython is not installed")
class Dialogs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from filmengine import app
        cls.module = app
        cls.app = wx.App()

    def setUp(self):
        from filmengine import films
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.script = Path(folder.name) / "test" / "script.txt"
        self.script.parent.mkdir()
        self.script.write_text(SCRIPT, encoding="utf-8")
        for name, value in (("list_films", lambda: ["test"]), ("find_script", lambda n: self.script)):
            patch = mock.patch.object(films, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.frame = self.module.FilmMaker()
        self.addCleanup(self.frame.Destroy)
        self.frame.editor.SetInsertionPointEnd()

    def insert(self, dialog_class, change=lambda d: None, needs=(), message=""):
        """Press OK in a dialog after changing it, and return the line it adds."""
        def show(dialog):
            change(dialog)
            self.assertTrue(dialog.good())
            return wx.ID_OK
        before = self.frame.editor.GetValue()
        with mock.patch.object(dialog_class, "ShowModal", show):
            self.frame.insert_cue(dialog_class, needs, message)
        after = self.frame.editor.GetValue()
        self.assertTrue(after.startswith(before))
        return after[len(before):].strip()

    def test_every_dialog_makes_a_line_that_works(self):
        a = self.module

        def new_spot(d):
            d.name.SetValue("table")
            d.angle.SetValue(40)

        def new_door(d):
            d.name.SetValue("office door")
            d.to.SetValue("Office")
            d.opens.SetValue("click")

        def new_emitter(d):
            d.name.SetValue("hum")
            d.sound.SetValue("wind")
            d.at.SetValue("table")
            d.always.SetValue(True)

        def new_place(d):
            d.name.SetValue("Garden")
            d.near.SetValue("Kitchen")

        def action(d):
            d.fill.SetValue("what = click")
            d.times.SetValue(3)
            d.nowait.SetValue(True)

        def walk(d):
            d.to.SetValue("front door")

        for dialog, change, expected in [
            (a.SpotDialog, new_spot, "[spot: table, angle 40, distance 1]"),
            (a.DoorDialog, new_door, "[door: office door, to Office, angle 0, distance 3, opens click]"),
            (a.EmitterDialog, new_emitter, "[emitter: hum, sound wind, at table, always on]"),
            (a.MoveDialog, walk, "[move: Mara to front door]"),
            (a.SwitchDialog, lambda d: None, "[start: fire]"),
            (a.ListenerDialog, lambda d: d.choice.SetSelection(1), "[follow: Mara]"),
            (a.DoDialog, action, "[do: tap, what = click, 3 times, nowait]"),
            (a.PlaceDialog, new_place, "[place: Garden, from Kitchen, angle 0, distance 2.5]"),
        ]:
            with self.subTest(expected):
                self.assertEqual(self.insert(dialog, change), expected)
        from filmengine import render
        from filmengine.script import parse_script
        self.script.write_text(self.frame.editor.GetValue() + "\nKeeper: Done.\n", encoding="utf-8")
        self.assertEqual(render.rehearse(parse_script(self.script))[1], [])

    def test_where_reads_out_and_leaves_no_file(self):
        with mock.patch.object(self.frame, "report") as report:
            self.frame.on_where(None)
        self.assertIn("Mara: ahead and to the left, close", report.call_args[0][1])
        self.assertEqual([p.name for p in self.script.parent.iterdir()], ["script.txt"])

    def test_3d_switch(self):
        with mock.patch.object(self.frame, "tell"):
            self.frame.on_3d_sound(None)
            self.assertEqual(self.frame.editor.GetLineText(1), "3D sound: on")
            self.frame.on_3d_sound(None)
        self.assertEqual(self.frame.editor.GetLineText(1), "3D sound: off")

    def test_missing_things_are_explained(self):
        self.frame.editor.ChangeValue("Title: Empty")
        with mock.patch.object(self.frame, "tell") as tell:
            self.frame.insert_cue(self.module.DoDialog, "actions", "No actions yet.")
        tell.assert_called_once_with("No actions yet.")

    def test_bad_number_is_turned_down(self):
        dialog = self.module.SpotDialog(self.frame, self.frame.stage_names())
        self.addCleanup(dialog.Destroy)
        dialog.name.SetValue("table")
        dialog.distance.SetValue("near")
        with mock.patch.object(wx, "MessageBox") as box:
            self.assertFalse(dialog.good())
        self.assertIn("digits", box.call_args[0][0])

    def test_shortcuts_are_not_used_twice(self):
        bar, seen = self.frame.GetMenuBar(), {}
        for menu, _ in bar.GetMenus():
            for item in menu.GetMenuItems():
                keys = item.GetItemLabel().partition("\t")[2]
                if keys:
                    self.assertNotIn(keys, seen, f"{item.GetItemLabelText()} and {seen.get(keys)}")
                    seen[keys] = item.GetItemLabelText()


if __name__ == "__main__":
    unittest.main()
