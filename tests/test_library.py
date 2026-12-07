"""Offline tests: python -m unittest discover -s tests -v"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.library import ShuffleLibrary, find_tracks


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def create(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_discovers_nested_audio_only(self):
        a = self.create("one.mp3")
        b = self.create("nested/two.FLAC")
        self.create("notes.txt")
        self.assertEqual(find_tracks(), sorted([a, b], key=str))

    def test_no_tracks(self):
        self.assertIsNone(ShuffleLibrary().next_track())

    def test_shuffle_no_repeat_within_cycle(self):
        tracks = [self.create(f"song{i}.mp3") for i in range(5)]
        library = ShuffleLibrary()
        first = [library.next_track() for _ in tracks]
        second = [library.next_track() for _ in tracks]
        self.assertEqual(set(first), set(tracks))
        self.assertEqual(set(second), set(tracks))
        self.assertNotEqual(first[-1], second[0])

    def test_deleted_track_not_selected(self):
        a = self.create("a.mp3")
        b = self.create("b.mp3")
        lib = ShuffleLibrary()
        first = lib.next_track()
        deleted = b if first == a else a
        deleted.unlink()
        self.assertEqual(lib.next_track(), first)


if __name__ == "__main__":
    unittest.main()
