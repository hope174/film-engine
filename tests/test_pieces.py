"""Tests for saved pieces, making part of a film, and chapters. Nothing is played."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from filmengine import audio, effects, openal3d, pieces, render
from filmengine.errors import FilmError
from test_stage import ScriptCase, WholeFilm

REASON = openal3d.works_here()
SR = 44100


class Store(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patch = mock.patch.object(pieces, "FOLDER", self.folder / "pieces")
        patch.start()
        self.addCleanup(patch.stop)

    def test_kept_found_and_mended(self):
        made = []
        make = lambda: made.append(1) or np.arange(5.0)
        key = pieces.fingerprint("a", np.ones(3), None)
        for _ in range(2):
            np.testing.assert_array_equal(pieces.keep(key, make), np.arange(5.0))
        self.assertEqual(len(made), 1)
        pieces._path(key).write_bytes(b"broken")
        np.testing.assert_array_equal(pieces.keep(key, make), np.arange(5.0))
        self.assertEqual(len(made), 2)

    def test_fingerprints_differ(self):
        one = np.ones(4, dtype=np.float32)
        keys = {pieces.fingerprint(*p) for p in ((one,), (one, one), (one * 2,), (one.reshape(2, 2),), (one.astype(float),), (1,), ("1",))}
        self.assertEqual(len(keys), 7)

    def test_a_full_or_missing_disk_does_no_harm(self):
        (self.folder / "pieces").write_text("a file is in the way")
        np.testing.assert_array_equal(pieces.keep("ab12", lambda: np.ones(3)), np.ones(3))
        pieces.tidy()

    def test_oldest_go_first(self):
        import os
        for i, key in enumerate(("aa", "bb", "cc")):
            pieces.save(key, np.zeros(1000))
            os.utime(pieces._path(key), (1000 + i, 1000 + i))
        pieces.find("aa")  # used just now
        with mock.patch.object(pieces, "MOST_BYTES", 17000):
            pieces.tidy()
        self.assertEqual([pieces.find(k) is not None for k in ("aa", "bb", "cc")], [True, False, True])

    def test_slow_file_is_opened_once(self):
        path = self.folder / "slow.wav"
        audio.save(np.full((SR, 2), 0.1, dtype=np.float32), path)
        with mock.patch.object(audio, "SLOW_SECONDS", -1), mock.patch.object(audio, "_open", side_effect=audio._open) as opened:
            first, second = audio.load(path), audio.load(path)
            np.testing.assert_array_equal(first, second)
            self.assertEqual(opened.call_count, 1)
            audio.save(np.full((SR // 2, 2), 0.2, dtype=np.float32), path)  # the file was changed
            self.assertEqual(len(audio.load(path)), SR // 2)

    @unittest.skipIf(REASON, REASON)
    def test_drawing_in_stretches_changes_nothing_you_can_hear(self):
        n = SR * 47   # exactly on the 10 ms steps, so both ways put the moving sound in the same places
        sound = effects._filter(np.random.default_rng(1).normal(0, 0.1, (n, 2)), "bandpass", [100, 9000], order=2)
        count = n // 441 + 1
        angle = np.interp(np.arange(count), [0, 1500, 2600, count], [60, 60, -120, -120])
        distance = np.interp(np.arange(count), [0, 1500, 2600, count], [1, 1, 4, 4])
        with openal3d.Ears() as ears:
            placer = openal3d.Placer(ears)
            for size in (None, 60):
                with mock.patch.object(openal3d, "STRETCH", 10 ** 6):
                    whole = placer._around(sound, angle, distance, 10.0, size)
                parts = placer._around(sound, angle, distance, 10.0, size)
                self.assertEqual(parts.shape, whole.shape)
                self.assertLess(20 * np.log10(np.abs(parts - whole).max() / np.abs(whole).max()), -45)
                with mock.patch.object(ears, "draw", side_effect=AssertionError("drawn again")):
                    np.testing.assert_array_equal(parts, placer._around(sound, angle, distance, 10.0, size))


class Chapters(unittest.TestCase):
    def test_times(self):
        self.assertEqual(render._chapters([]), [])
        self.assertEqual(render._chapters([(0.4, "One", 1), (9, "Two", 2), (9, "Three", 3)]), [(0.0, "One"), (9, "Three")])
        self.assertEqual(render._chapters([(5, "One", 1)]), [(0.0, "Start"), (5, "One")])

    def test_in_the_file(self):
        ffmpeg = audio.find_ffmpeg()
        probe = Path(ffmpeg).resolve().with_name("ffprobe.exe") if ffmpeg else None
        if not probe or not probe.exists():
            self.skipTest("ffmpeg is not here")
        names = ["The Kitchen; part = one", "Café #2 \\ end"]
        with tempfile.TemporaryDirectory() as folder:
            for kind in ("ogg", "mp3"):
                path = audio.save(np.full((SR * 6, 2), 0.1, np.float32), Path(folder) / f"film.{kind}", "My = Film",
                                  [(0.0, names[0]), (2.5, names[1])])
                told = json.loads(subprocess.run([str(probe), "-v", "error", "-show_chapters", "-show_format", "-show_streams", "-of", "json",
                                                  str(path)], capture_output=True, encoding="utf-8").stdout)
                self.assertEqual([c["tags"]["title"] for c in told["chapters"]], names, kind)
                self.assertAlmostEqual(float(told["chapters"][1]["start_time"]), 2.5, 2)
                self.assertIn("My = Film", json.dumps(told))


class Parts(ScriptCase):
    make = WholeFilm.make
    FILM = """[ambience: wind]
[place: Kitchen]
[emitter: hum, sound drone, angle 40, distance 1.2, always on]
Scene: The Kitchen
Mara (left): One.
[sound: click]
Scene: The Hall
[put: Mara, angle 60, distance 2]
Mara: Two.
[move: Mara, angle -60, distance 1]
Keeper (right): Three.
Scene: The Garden
Mara: Four.
[stop all, fade out 1]"""

    # The limiter works in its own 1 ms steps, which needn't fall in the same places.
    @mock.patch.object(render.loudness, "limit", lambda mix: (mix, np.ones(len(mix) // 44)))
    def test_a_part_is_the_same_stretch_of_the_film(self):
        whole = self.make(self.FILM)
        chapters = self.saved[0][1]
        self.assertEqual([name for _, name in chapters], ["The Kitchen", "The Hall", "The Garden"])
        for i, wanted in enumerate(("1", "hall", "The Garden")):
            before = self.timeline
            part = self.make(self.FILM, part=render.Part(scene=wanted))
            begin = int(chapters[i][0] * 100) * 441  # parts begin on a 10 ms step
            middle = slice(SR // 2, len(part) - SR - 900)  # up to where the next scene comes in
            expected = whole[begin:begin + len(part)][middle]
            self.assertLess(np.abs(part[middle] - expected).max(), 0.002 * np.abs(whole).max(), wanted)
            self.assertEqual(self.saved[0][0].parent.name, "parts")
            self.assertEqual(before, self.timeline)

    def test_lines_and_the_scene_of_a_line(self):
        whole = self.make(self.FILM)
        text = (self.folder / "script.txt").read_text().splitlines()
        line = next(i for i, l in enumerate(text, 1) if "Two." in l)
        self.assertLess(len(self.make(self.FILM, part=render.Part(lines=(line, line)))), len(whole) / 2)
        self.make(self.FILM, part=render.Part(at_line=line))
        self.assertIn("scene 2 The Hall", self.saved[0][0].name)

    def test_mistakes_are_explained(self):
        with self.assertRaisesRegex(FilmError, "1, The Kitchen"):
            self.make(self.FILM, part=render.Part(scene="cellar"))
        with self.assertRaisesRegex(FilmError, "Nothing happens"):
            self.make(self.FILM, part=render.Part(lines=(900, 950)))
        with self.assertRaisesRegex(FilmError, "no scenes yet"):
            self.make("Mara: Hello.", part=render.Part(at_line=1))


@unittest.skipIf(REASON, REASON)
class Together(unittest.TestCase):
    def test_the_same_as_one_at_a_time(self):
        noise = np.random.default_rng(1).normal(0, 0.1, SR // 2).astype(np.float32)
        moving = np.linspace(0, 120, 51)
        jobs = [lambda placer, a=a: placer.ears.draw(noise, moving + a, np.zeros(51)) for a in range(0, 200, 10)]
        with openal3d.Ears() as ears:
            placer = openal3d.Placer(ears)
            alone, many = [job(placer) for job in jobs], placer.together(jobs)
            for one, other in zip(alone, many):
                np.testing.assert_allclose(one, other, atol=1e-5)
            np.testing.assert_allclose(jobs[3](placer), alone[3], atol=1e-5)   # these ears still work afterwards

    def test_trouble_in_one_is_told(self):
        def broken(placer):
            raise openal3d.OpenALError("broken")
        with openal3d.Ears() as ears, self.assertRaisesRegex(openal3d.OpenALError, "broken"):
            openal3d.Placer(ears).together([broken] + [lambda placer: 1] * 20)


del WholeFilm  # so its own tests aren't run twice

if __name__ == "__main__":
    unittest.main()
