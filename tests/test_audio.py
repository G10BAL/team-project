"""Local FFmpeg smoke test; no Discord connection or real token is used."""

import shutil
import tempfile
import unittest
import wave
from pathlib import Path

from bot.player import CountingOpusAudio


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
class AudioTests(unittest.TestCase):
    def test_real_ffmpeg_produces_counted_opus_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "silence.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(2)
                audio.setsampwidth(2)
                audio.setframerate(48000)
                audio.writeframes(b"\0\0" * 4800 * 2)
            source = CountingOpusAudio(path)
            stdout = source._process.stdout
            try:
                frames = []
                while frame := source.read():
                    frames.append(frame)
                self.assertTrue(source.is_opus())
                self.assertGreater(len(frames), 0)
                self.assertEqual(source.frames_read, len(frames))
            finally:
                source.cleanup()
                source.cleanup()
            self.assertTrue(stdout.closed)
