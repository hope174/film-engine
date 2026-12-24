"""Asking the voice service again when it sends back silence."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from filmengine import tts


class Silence(unittest.TestCase):
    def speak(self, text, silent_times):
        asked = []

        class Service:
            def __init__(self, *args, **settings):
                pass

            async def save(self, path):
                asked.append(path)
                if len(asked) <= silent_times:
                    raise tts.edge_tts.exceptions.NoAudioReceived("nothing")
                Path(path).write_bytes(b"sound")

        async def run():
            return await tts._speak(text, "en-GB-RyanNeural", 0, 0, self.path, asyncio.Semaphore(1))

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(tts.edge_tts, "Communicate", Service), \
                mock.patch.object(tts.asyncio, "sleep", mock.AsyncMock()):
            self.path = Path(folder) / "line.mp3"
            error = asyncio.run(run())
            return error, len(asked), self.path.exists()

    def test_asks_again_until_it_speaks(self):
        self.assertEqual(self.speak("The lights go out.", 4), (None, 5, True))

    def test_gives_up_in_the_end(self):
        error, asked, made = self.speak("The lights go out.", 999)
        self.assertIn("made no sound", error)
        self.assertEqual((asked, made), (tts.SILENT_RETRIES, False))

    def test_a_line_with_no_words_is_not_asked_again(self):
        self.assertEqual(self.speak("...", 999)[1], 1)


class Early(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(tts, "TTS_CACHE_DIR", Path(folder.name))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_film_waits_for_lines_being_fetched(self):
        lock = tts.wait_for_early(0)
        self.assertIsNotNone(lock)
        self.assertIsNone(tts.wait_for_early(0.3))
        lock.close()
        again = tts.wait_for_early(0)
        self.assertIsNotNone(again)
        again.close()

    def test_only_the_voice_service_is_asked_early(self):
        lines = [("Hello.", voice, 0, 0, None) for voice in
                 ("en-GB-RyanNeural", tts.SAPI_PREFIX + "David", tts.local_voices.PREFIX + "x", tts.piper_voices.PREFIX + "x")]
        with mock.patch.object(tts, "synthesize", side_effect=tts.FilmError("no internet")) as asked:
            tts.speak_early(lines)
        asked.assert_called_once_with(lines[:1])


if __name__ == "__main__":
    unittest.main()
