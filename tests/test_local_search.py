"""Local search uses discovered paths only and distinguishes ambiguous titles."""

import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.local_search import AmbiguousTrack, LocalTrackSearch, selection_value
from playback_fakes import eventually


class LocalSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.search = LocalTrackSearch()

    def create(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    async def test_relative_path_disambiguates_identical_titles_and_case(self):
        self.create("rock/Song.mp3")
        self.create("jazz/Song.flac")
        with self.assertRaises(AmbiguousTrack) as caught:
            await self.search.resolve("song")
        self.assertEqual(len(caught.exception.matches), 2)
        exact = await self.search.resolve("rock/Song.mp3")
        self.assertEqual(exact.track_id, "rock/Song.mp3")
        self.assertEqual(exact.source, "manual")
        self.assertEqual(await self.search.resolve("ROCK/SONG.MP3"), exact)
        self.create("rock/song.mp3")
        with self.assertRaises(AmbiguousTrack):
            await self.search.resolve("ROCK/SONG.MP3")
        self.assertEqual((await self.search.resolve("rock/song.mp3")).track_id, "rock/song.mp3")

    async def test_search_ranks_exact_names_limits_and_supports_unicode(self):
        self.create("z/song.mp3")
        self.create("a/song remix.mp3")
        self.create("a/another song.mp3")
        self.create("Кино/Звезда.flac")
        self.create("ignored.txt")
        matches = await self.search.search("song", limit=2)
        self.assertEqual([t.track_id for t in matches], ["z/song.mp3"])
        self.assertEqual(len(await self.search.search("mp3")), 3)
        self.assertEqual((await self.search.resolve("звезда")).track_id, "Кино/Звезда.flac")
        self.assertEqual(await self.search.search("unknown"), [])
        self.assertEqual(await self.search.search("song", 0), [])
        self.assertEqual(len(await self.search.search("")), 4)

    async def test_missing_empty_and_outside_paths_never_resolve(self):
        self.create("song.mp3")
        for query in ("", "   ", "missing", "../song.mp3", "/etc/passwd"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                await self.search.resolve(query)

    async def test_play_refreshes_autocomplete_cache_after_deletion_or_addition(self):
        path = self.create("old.mp3")
        self.assertEqual(len(await self.search.search("")), 1)
        path.unlink()
        with self.assertRaises(ValueError):
            await self.search.resolve("old.mp3")
        self.create("new.mp3")
        self.assertEqual((await self.search.resolve("new")).track_id, "new.mp3")
        self.assertEqual([t.track_id for t in await self.search.search("", fresh=True)], ["new.mp3"])

    async def test_long_paths_have_bounded_stable_selectors_without_changing_track_ids(self):
        name = f"{'a' * 70}/{'b' * 70}/very long song.mp3"
        self.create(name)
        track = await self.search.resolve(name)
        value = selection_value(track)
        self.assertLessEqual(len(value), 100)
        self.assertNotEqual(value, track.track_id)
        self.assertEqual(await self.search.resolve(value), track)
        self.assertEqual(selection_value(track), value)

    async def test_concurrent_autocomplete_discovery_is_shared_and_off_loop(self):
        path = self.create("song.mp3")
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def discover():
            entered.set()
            release.wait(3)
            return [path]

        with patch("bot.local_search.find_tracks", side_effect=discover) as scan:
            tasks = [asyncio.create_task(self.search.search("song")) for _ in range(5)]
            try:
                await eventually(entered.is_set)
                self.assertFalse(any(task.done() for task in tasks))
            finally:
                release.set()
            results = await asyncio.gather(*tasks)
        scan.assert_called_once()
        self.assertTrue(all(result[0].track_id == "song.mp3" for result in results))

    async def test_unreadable_files_and_discovery_errors(self):
        self.create("song.mp3")
        with patch("bot.local_search.readable_file", return_value=False):
            self.assertEqual(await self.search.search("", fresh=True), [])
        with patch("bot.local_search.find_tracks", side_effect=PermissionError("unavailable")):
            with self.assertRaises(PermissionError):
                await self.search.search("", fresh=True)

    async def test_numeric_exact_match_does_not_match_every_mp3_suffix(self):
        for i in range(1, 5):
            self.create(f"{i}.mp3")
        for query in ("3", "3.mp3", "3.MP3", " 3 "):
            with self.subTest(query=query):
                self.assertEqual([t.track_id for t in await self.search.search(query)], ["3.mp3"])
        self.assertEqual(len(await self.search.search("mp3")), 4)
        self.assertEqual(await self.search.search("nonexistent"), [])

    async def test_exact_titles_in_multiple_folders_exclude_partial_titles(self):
        for name in ("rock/Song.mp3", "jazz/song.FLAC", "Song remix.mp3"):
            self.create(name)
        result = await self.search.search("SONG")
        self.assertEqual({t.track_id for t in result}, {"rock/Song.mp3", "jazz/song.FLAC"})
        self.assertEqual([t.track_id for t in await self.search.search("ROCK/SONG.MP3")], ["rock/Song.mp3"])
        with self.assertRaises(AmbiguousTrack):
            await self.search.resolve("song")
        self.assertEqual(len(await self.search.search("ong")), 3)

    async def test_partial_numeric_search_ignores_extension_fragments_without_exact_match(self):
        for name in ("1.mp3", "13.mp3", "4.mp3"):
            self.create(name)
        self.assertEqual([t.track_id for t in await self.search.search("3")], ["13.mp3"])
        self.assertEqual(len(await self.search.search("mp3")), 3)
