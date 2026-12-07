"""Async event delivery and real recommendation refill with fake voice I/O."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot.player import MusicPlayer
from bot.queue import Track
from bot.recommendation_provider import RecommendationTrackProvider
from bot.repository import InMemoryRepository
from playback_fakes import FakeSource, FakeVoice, eventually


class FeedbackPlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        source = patch("bot.player.CountingOpusAudio", FakeSource)
        source.start()
        self.addCleanup(source.stop)
        self.repo = InMemoryRepository()
        self.tracks = []
        for i in range(6):
            path = self.root / f"{i}.mp3"
            path.touch()
            self.tracks.append(Track(path.name, path, path.stem))
        self.players = []

    def player(self):
        player = MusicPlayer(FakeVoice(), AsyncMock(), 42, RecommendationTrackProvider(self.repo),
                             on_outcome=self.repo.record_outcome, mode="recommendation")
        self.players.append(player)
        return player

    async def asyncTearDown(self):
        for player in self.players:
            await player.stop()

    async def test_repeated_playback_emits_all_events_and_only_accepted_skips_count(self):
        player = self.player()
        for _ in range(3):
            player.enqueue_manual(self.tracks[0])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        self.assertTrue(player.skip())
        self.assertFalse(player.skip())
        await eventually(lambda: len(player.voice.played) == 2)
        self.assertTrue(player.skip())
        await eventually(lambda: len(player.voice.played) == 3)
        await player.stop()
        events = await self.repo.outcomes()
        self.assertEqual([event.status for event in events], ["skipped", "skipped", "stopped"])
        self.assertEqual(len({event.event_id for event in events}), 3)
        self.assertTrue(all(event.discord_user_id == 42 for event in events))
        self.assertEqual((await self.repo.snapshot()).interactions[0].skip_count, 2)

    async def test_next_automatic_refill_uses_ratings_and_two_skips(self):
        await self.repo.save_rating(42, self.tracks[0], 1)
        await self.repo.save_rating(99, self.tracks[1], 5)
        await self.repo.save_rating(99, self.tracks[3], 5)
        player = self.player()
        for track in (self.tracks[1], self.tracks[1], self.tracks[2]):
            player.enqueue_manual(track)
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        player.skip()
        await eventually(lambda: len(player.voice.played) == 2)
        player.skip()
        await eventually(lambda: len(player.voice.played) == 3)
        self.assertEqual((await self.repo.snapshot()).interactions[-1].skip_count, 2)
        player.enable_autoplay()
        await eventually(lambda: player.queue.automatic_count == 3)
        self.assertEqual([t.track_id for t in player.queue.snapshot()], ["3.mp3", "4.mp3", "5.mp3"])
        self.assertTrue(all(t.algorithm == "popularity" and t.source == "recommendation"
                            and t.database_id is None for t in player.queue.snapshot()))
        self.assertEqual(player.mode, "recommendation")

    async def test_natural_completion_and_audio_error_do_not_add_negative_feedback(self):
        player = self.player()
        player.enqueue_manual(self.tracks[0])
        player.enqueue_manual(self.tracks[1])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        player.voice.finish()
        await eventually(lambda: len(player.voice.played) == 2)
        player.source.frames_read = 0
        with self.assertLogs("bot.player", level="ERROR"):
            player.voice.finish()
            await player.task
        self.assertEqual([event.status for event in await self.repo.outcomes()], ["finished", "error"])
        self.assertEqual((await self.repo.snapshot()).interactions, ())

    async def test_stop_waits_for_inflight_feedback_without_duplicate_delivery(self):
        player = self.player()
        entered, release = asyncio.Event(), asyncio.Event()
        self.addCleanup(release.set)

        async def deliver(outcome):
            entered.set()
            await release.wait()
            await self.repo.record_outcome(outcome)

        player.on_outcome = deliver
        player.enqueue_manual(self.tracks[0])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        player.voice.finish()
        await entered.wait()
        stopped = asyncio.create_task(player.stop())
        try:
            await asyncio.sleep(0.01)
            self.assertFalse(stopped.done())
        finally:
            release.set()
        await asyncio.wait_for(stopped, 1)
        self.assertEqual(len(await self.repo.outcomes()), 1)
        self.assertEqual((await self.repo.outcomes())[0].status, "finished")
        self.assertFalse(player.running)

    async def test_feedback_failure_is_logged_without_changing_playback_outcome(self):
        player = self.player()
        player.on_outcome = AsyncMock(side_effect=RuntimeError("repository failed"))
        player.enqueue_manual(self.tracks[0])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        with self.assertLogs("bot.player", level="ERROR"):
            player.voice.finish()
            await player.task
        self.assertEqual(player.last_outcome.status, "finished")
        player.on_outcome.assert_awaited_once()
        self.assertFalse(player.voice.is_playing())
