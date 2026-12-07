"""Real filesystem discovery with temporary local catalogues."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.track_provider import RandomTrackProvider


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.provider = RandomTrackProvider()

    def create(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    async def test_relative_ids_exclusions_limit_and_metadata(self):
        self.create("a.mp3")
        nested = self.create("nested/a.FLAC")
        self.create("ignored.txt")
        excluded = {"a.mp3"}
        tracks = await self.provider.get_tracks(123, 3, excluded)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].track_id, "nested/a.FLAC")
        self.assertEqual(tracks[0].path, nested)
        self.assertEqual(tracks[0].algorithm, "random")
        self.assertIsNone(tracks[0].database_id)
        self.assertEqual(excluded, {"a.mp3"})
        self.assertEqual(await self.provider.get_tracks(123, 0, set()), [])
        self.assertEqual(await self.provider.get_tracks(123, -1, set()), [])

    async def test_cycles_and_unique_batch(self):
        for i in range(5):
            self.create(f"{i}.mp3")
        first = [await self.provider.get_tracks(1, 1, set()) for _ in range(5)]
        second = [await self.provider.get_tracks(1, 1, set()) for _ in range(5)]
        self.assertEqual(len({batch[0].track_id for batch in first}), 5)
        self.assertEqual(len({batch[0].track_id for batch in second}), 5)
        self.assertNotEqual(first[-1][0].track_id, second[0][0].track_id)
        batch = await self.provider.get_tracks(1, 99, set())
        self.assertEqual(len(batch), 5)
        self.assertEqual(len({t.track_id for t in batch}), 5)

    async def test_deleted_empty_and_one_track_catalogues(self):
        self.assertEqual(await self.provider.get_tracks(1, 3, set()), [])
        path = self.create("one.opus")
        one = await self.provider.get_tracks(1, 3, set())
        self.assertEqual(len(one), 1)
        self.assertEqual(await self.provider.get_tracks(1, 3, {"one.opus"}), [])
        self.assertEqual(await self.provider.get_tracks(1, 3, set()), one)
        path.unlink()
        self.assertEqual(await self.provider.get_tracks(1, 3, set()), [])

    async def test_concurrent_requests_share_one_shuffle_cycle(self):
        for i in range(6):
            self.create(f"{i}.mp3")
        batches = await asyncio.gather(*(self.provider.get_tracks(1, 1, set()) for _ in range(6)))
        self.assertEqual(len({batch[0].track_id for batch in batches}), 6)
