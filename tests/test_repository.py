"""Temporary storage identity, validation, feedback and snapshot isolation."""

import asyncio
import unittest
from pathlib import Path

from bot.player import PlaybackOutcome
from bot.queue import Track
from bot.repository import InMemoryRepository


class RepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.repo = InMemoryRepository()
        self.a = Track("nested/a.mp3", Path("/music/nested/a.mp3"), "a")
        self.b = Track("b.mp3", Path("/music/b.mp3"), "b")

    async def test_stable_internal_ids_and_availability_without_discarding_history(self):
        discord_id = 900000000000000001
        uid = await self.repo.get_or_create_user(discord_id)
        self.assertEqual(await self.repo.get_or_create_user(discord_id), uid)
        self.assertNotEqual(uid, discord_id)
        await self.repo.sync_catalogue([self.a, self.b])
        before = await self.repo.snapshot()
        ids = {e.track.track_id: e.internal_id for e in before.tracks}
        await self.repo.save_rating(discord_id, self.a, 5)
        await self.repo.sync_catalogue([self.b])
        missing = await self.repo.snapshot()
        self.assertFalse(next(e for e in missing.tracks if e.track == self.a).is_available)
        await self.repo.sync_catalogue([self.b, self.a])
        restored = await self.repo.snapshot()
        self.assertEqual({e.track.track_id: e.internal_id for e in restored.tracks}, ids)
        self.assertTrue(all(e.is_available for e in restored.tracks))
        self.assertEqual(restored.interactions[0].track_id, ids[self.a.track_id])
        self.assertEqual(restored.interactions[0].score, 5)
        self.assertEqual(before.interactions, ())
        self.assertTrue(all(e.track.database_id is None for e in restored.tracks))

    async def test_rating_updates_preserve_skip_counts_and_user_isolation(self):
        await self.repo.record_outcome(PlaybackOutcome(111, self.a, "skipped", 1))
        await self.repo.save_rating(111, self.a, 1)
        original = await self.repo.snapshot()
        await self.repo.save_rating(111, self.a, 5)
        await self.repo.save_rating(222, self.a, 2)
        snapshot = await self.repo.snapshot()
        one, two = await self.repo.get_or_create_user(111), await self.repo.get_or_create_user(222)
        rows = {row.user_id: row for row in snapshot.interactions}
        self.assertEqual((rows[one].score, rows[one].skip_count), (5, 1))
        self.assertEqual((rows[two].score, rows[two].skip_count), (2, 0))
        self.assertEqual(original.interactions[0].score, 1)
        self.assertEqual(len(snapshot.interactions), 2)

    async def test_invalid_ratings_and_discord_ids_do_not_create_feedback(self):
        for score in (0, 6, True, 1.2, "5", None):
            with self.subTest(score=score), self.assertRaises(ValueError):
                await self.repo.save_rating(111, self.a, score)
        for uid in (0, -1, True, "111"):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                await self.repo.get_or_create_user(uid)
        self.assertEqual((await self.repo.snapshot()).interactions, ())
        self.assertEqual((await self.repo.snapshot()).tracks, ())

    async def test_only_skipped_counts_and_events_are_idempotent_per_occurrence(self):
        for status in ("finished", "stopped", "error"):
            await self.repo.record_outcome(PlaybackOutcome(111, self.a, status, 1))
        self.assertEqual((await self.repo.snapshot()).interactions, ())
        first = PlaybackOutcome(111, self.a, "skipped", 1)
        second = PlaybackOutcome(111, self.a, "skipped", 1)
        self.assertNotEqual(first.event_id, second.event_id)
        await self.repo.record_outcome(first)
        await self.repo.record_outcome(first)
        await self.repo.record_outcome(second)
        self.assertEqual((await self.repo.snapshot()).interactions[0].skip_count, 2)
        self.assertEqual(len(await self.repo.outcomes()), 5)

    async def test_concurrent_updates_remain_one_aggregated_row(self):
        events = [PlaybackOutcome(111, self.a, "skipped", 0) for _ in range(20)]
        await asyncio.gather(*(self.repo.record_outcome(event) for event in events),
                             *(self.repo.save_rating(111, self.a, score) for score in range(1, 6)))
        rows = (await self.repo.snapshot()).interactions
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].skip_count, 20)
        self.assertEqual(rows[0].score, 5)
        self.assertEqual(len(await self.repo.outcomes()), 20)

    async def test_restart_has_no_seeded_data(self):
        await self.repo.save_rating(111, self.a, 4)
        fresh = InMemoryRepository()
        self.assertEqual((await fresh.snapshot()).tracks, ())
        self.assertEqual((await fresh.snapshot()).interactions, ())
        self.assertEqual(await fresh.outcomes(), ())
