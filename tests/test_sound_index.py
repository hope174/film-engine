"""Finding sounds by description: the scan must survive crashes and never do work twice."""

import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile

from filmengine import sound_index, sound_index_worker
from filmengine.errors import FilmError

ROOT = Path(__file__).resolve().parent.parent

# Stands in for the real worker: the same scan, but a pretend model and some files that misbehave.
WORKER = textwrap.dedent("""
    import os, sys, threading, time
    sys.path.insert(0, sys.argv[1])
    import numpy as np
    from filmengine import sound_index_worker as w
    index, log, broken = sys.argv[2], sys.argv[3], sys.argv[4]
    if broken == "always":
        os._exit(3)
    one_at_a_time = threading.Lock()
    def opened(path):
        with one_at_a_time, open(log, "a") as f:
            f.write(os.path.basename(path) + "\\n")
        if "crash" in path:
            os._exit(5)
        if "freeze" in path:
            time.sleep(600)
        return w.read(path)
    print("ready", flush=True)
    w.scan(index, lambda windows: np.ones((len(windows), 512)) / 512 ** 0.5, opened, batch=4, readers=2)
""")


class Sounds(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.sounds = self.home / "sounds"
        self.sounds.mkdir()
        self.log = self.home / "opened.txt"
        worker = self.home / "worker.py"
        worker.write_text(WORKER, encoding="utf-8")
        self.command = [sys.executable, str(worker), str(ROOT), str(self.home / "index.db"), str(self.log), "no"]
        for name, value in (("INDEX", self.home / "index.db"), ("FROZEN_SECONDS", 4)):
            patch = mock.patch.object(sound_index, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def sound(self, name, seconds=0.5):
        noise = np.random.default_rng(len(name)).normal(0, 0.1, (int(seconds * 22050), 1))
        soundfile.write(self.sounds / name, noise, 22050)

    def rows(self, query):
        index = sound_index_worker.connect(sound_index.INDEX)
        try:
            return index.execute(query).fetchall()
        finally:
            index.close()

    def scan(self, **more):
        return sound_index.scan(say=lambda text: None, folders=more.pop("folders", [self.sounds]), command=more.pop("command", self.command), **more)


class Scan(Sounds):
    def test_crashes_and_freezes_lose_only_the_files_to_blame(self):
        for i in range(12):
            self.sound(f"good {i:02d}.wav")
        self.sound("good 03 crash.wav")
        self.sound("good 07 freeze.wav")
        (self.sounds / "damaged.wav").write_bytes(b"not a sound")
        self.assertEqual(self.scan(), (12, 3))
        bad = {Path(p).name for p, _ in sound_index.left_out()}
        self.assertEqual(bad, {"good 03 crash.wav", "good 07 freeze.wav", "damaged.wav"})

    def test_only_new_and_changed_sounds_are_done_again(self):
        for i in range(6):
            self.sound(f"good {i}.wav")
        self.scan()
        self.log.unlink()
        self.sound("good 2.wav", 0.8)
        self.sound("extra.wav")
        (self.sounds / "good 4.wav").unlink()
        self.assertEqual(self.scan(), (6, 0))
        self.assertEqual(sorted(self.log.read_text().split("\n"))[1:], ["extra.wav", "good 2.wav"])

    def test_carrying_on_after_being_stopped_part_way(self):
        for i in range(10):
            self.sound(f"good {i}.wav")
        with mock.patch.object(sound_index, "_watch", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.scan()
        index = sound_index_worker.connect(sound_index.INDEX)
        with index:  # as a power cut leaves it: some were open
            index.execute("UPDATE sounds SET state = 'trying' WHERE path LIKE '%good 1%' OR path LIKE '%good 2%'")
        index.close()
        self.assertEqual(self.scan(), (10, 0))

    def test_a_second_copy_of_the_library_is_not_done_again(self):
        for i in range(4):
            self.sound(f"good {i}.wav")
        copy = self.home / "copy"
        shutil.copytree(self.sounds, copy)
        self.assertEqual(self.scan(folders=[copy, self.sounds]), (4, 0))
        self.assertTrue(all(str(self.sounds) in str(p) for p, in self.rows("SELECT path FROM sounds")))

    def test_gives_up_when_nothing_works(self):
        self.sound("good.wav")
        with mock.patch.object(sound_index, "MOST_TRIES", 99), self.assertRaises(FilmError):
            self.scan(command=self.command[:-1] + ["always"])

    def test_one_scan_at_a_time(self):
        with sound_index._OnlyOne(), self.assertRaises(FilmError):
            self.scan()


class Find(Sounds):
    def test_closest_first(self):
        for name in ("door.wav", "rain.wav", "bell.wav"):
            self.sound(name)
        self.scan()
        index = sound_index_worker.connect(sound_index.INDEX)
        with index:
            for i, name in enumerate(("door", "rain", "bell")):
                numbers = np.zeros(512, dtype=np.float16)
                numbers[i] = 1
                index.execute("UPDATE sounds SET numbers = ? WHERE path LIKE ?", (numbers.tobytes(), f"%{name}.wav"))
        index.close()
        wanted = np.zeros(512, dtype=np.float32)
        wanted[:3] = 0.1, 0.9, 0.3
        with mock.patch.object(sound_index, "_describe_words", lambda index, words: wanted):
            self.assertEqual([s["path"].stem for s in sound_index.find("rain")], ["rain", "bell", "door"])
            self.assertEqual(sound_index.find("rain", longest=0.1), [])


if __name__ == "__main__":
    unittest.main()
