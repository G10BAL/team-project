"""Player state and concurrency using real discord.py imports and fake audio I/O."""

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import discord

from bot.player import MusicPlayer
from bot.queue import Track
from playback_fakes import FakeSource, FakeVoice, eventually


class CatalogueProvider:
    def __init__(self, tracks):
        self.tracks = tracks
        self.calls = []

    async def get_tracks(self, discord_user_id, limit, exclude_track_ids):
        self.calls.append((discord_user_id, limit, set(exclude_track_ids)))
        return [t for t in self.tracks if t.track_id not in exclude_track_ids][:limit]


class GateProvider(CatalogueProvider):
    """The first request deliberately returns a stale batch even after cancellation."""

    def __init__(self, tracks):
        super().__init__(tracks)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.returned = asyncio.Event()

    async def get_tracks(self, discord_user_id, limit, exclude_track_ids):
        if not self.entered.is_set():
            self.entered.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                await self.release.wait()
            self.returned.set()
            return [self.tracks[-1]]
        return await super().get_tracks(discord_user_id, limit, exclude_track_ids)


class PlayerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tracks = []
        for i in range(6):
            path = self.root / f"{i}.mp3"
            path.touch()
            self.tracks.append(Track(path.name, path, f"Track {i}"))
        source_patch = patch("bot.player.CountingOpusAudio", FakeSource)
        source_patch.start()
        self.addCleanup(source_patch.stop)
        self.players = []

    def player(self, tracks=None, provider=None, owner=42):
        voice = FakeVoice()
        provider = provider if provider is not None else CatalogueProvider(
            self.tracks if tracks is None else tracks)
        player = MusicPlayer(voice, AsyncMock(), owner, provider)
        player.CONNECTION_POLL = 0.005
        self.players.append(player)
        return player

    async def asyncTearDown(self):
        for player in self.players:
            await player.stop()

    async def start_playing(self, player):
        player.start()
        await eventually(player.voice.is_playing)

    async def test_fifo_refill_exclusions_owner_and_single_worker(self):
        player = self.player()
        await self.start_playing(player)
        self.assertEqual(player.current, self.tracks[0])
        self.assertEqual(player.queue.snapshot(), tuple(self.tracks[1:3]))
        with self.assertRaises(RuntimeError):
            player.start()
        player.voice.finish(threaded=True)
        await eventually(lambda: len(player.voice.played) == 2 and len(player.queue) == 3)
        self.assertEqual(player.current, self.tracks[1])
        self.assertEqual(player.queue.snapshot(), (self.tracks[2], self.tracks[0], self.tracks[3]))
        self.assertEqual(player.provider.calls[1], (42, 2, {"1.mp3", "2.mp3"}))
        self.assertEqual(player.last_outcome.status, "finished")
        self.assertEqual(player.last_outcome.listened_seconds, 1.0)
        self.assertEqual(player.last_outcome.discord_user_id, 42)
        player.clear_queue()
        player.voice.finish()
        await player.task
        self.assertFalse(player.active)

    async def test_pause_resume_and_repeated_skip(self):
        player = self.player()
        await self.start_playing(player)
        self.assertTrue(player.pause())
        self.assertFalse(player.pause())
        self.assertTrue(player.resume())
        self.assertFalse(player.resume())
        player.source.frames_read = 0
        self.assertTrue(player.skip())
        self.assertFalse(player.skip())
        await eventually(lambda: len(player.voice.played) == 2)
        self.assertEqual(player.last_outcome.status, "skipped")
        self.assertEqual(player.last_outcome.listened_seconds, 0.0)
        self.assertIsNone(player.last_error)

    async def test_clear_preserves_current_reenable_and_stop(self):
        player = self.player()
        await self.start_playing(player)
        first = player.current
        self.assertEqual(player.clear_queue(), 2)
        self.assertFalse(player.autoplay)
        self.assertTrue(player.voice.is_playing())
        self.assertEqual(player.current, first)
        task = player.task
        player.enable_autoplay()
        player.enable_autoplay()
        await eventually(lambda: len(player.queue) == 3)
        self.assertIs(player.task, task)
        await player.stop()
        self.assertEqual(player.last_outcome.status, "stopped")
        self.assertEqual(len(player.queue), 0)
        self.assertFalse(player.running)
        self.assertFalse(player.autoplay)

    async def test_clear_then_reenable_rejects_stale_fill(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        player.start()
        await provider.entered.wait()
        player.clear_queue()
        player.enable_autoplay()
        await eventually(player.voice.is_playing)
        self.assertEqual(player.current, self.tracks[0])
        self.assertEqual(player.queue.snapshot(), tuple(self.tracks[1:3]))
        provider.release.set()
        await provider.returned.wait()
        await asyncio.sleep(0)
        self.assertNotIn(self.tracks[-1].track_id, player.queue.ids())
        self.assertEqual(len(player.voice.played), 1)

    async def test_clear_or_stop_during_fill_never_starts_audio(self):
        for action in ("clear", "stop"):
            with self.subTest(action=action):
                provider = GateProvider(self.tracks)
                self.addCleanup(provider.release.set)
                player = self.player(provider=provider)
                player.start()
                await provider.entered.wait()
                if action == "clear":
                    player.clear_queue()
                    await player.task
                else:
                    await asyncio.wait_for(player.stop(), 1)
                provider.release.set()
                await provider.returned.wait()
                await asyncio.sleep(0)
                self.assertEqual(player.voice.played, [])
                self.assertEqual(len(player.queue), 0)

    async def test_completion_during_fill_keeps_fifo_and_avoids_current_duplicate(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        for track in self.tracks[:2]:
            player.queue.add(track)
        await self.start_playing(player)
        await provider.entered.wait()
        player.voice.finish()
        await eventually(lambda: player.current == self.tracks[1] and player.voice.is_playing())
        provider.tracks = [self.tracks[1]]
        provider.release.set()
        await provider.returned.wait()
        await eventually(lambda: player._fill_task is None)
        self.assertEqual(len(player.queue), 0)
        self.assertEqual(player.voice.played, [t.path for t in self.tracks[:2]])

    async def test_small_catalogue_repeats_after_completion_without_busy_fill(self):
        player = self.player(tracks=self.tracks[:1])
        await self.start_playing(player)
        await eventually(lambda: player._fill_task is None)
        calls = len(player.provider.calls)
        await asyncio.sleep(0.02)
        self.assertEqual(len(player.provider.calls), calls)
        self.assertEqual(len(player.queue), 0)
        player.voice.finish()
        await eventually(lambda: len(player.voice.played) == 2)
        self.assertEqual(player.voice.played, [self.tracks[0].path] * 2)

    async def test_empty_provider_stops_without_busy_loop(self):
        player = self.player(tracks=[])
        player.start()
        await asyncio.wait_for(player.task, 1)
        self.assertEqual(len(player.provider.calls), 1)
        self.assertFalse(player.active)
        self.assertEqual(player.voice.played, [])

    async def test_provider_error_and_timeout_disable_autoplay(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout):
                async def fail(*args):
                    if timeout:
                        await asyncio.Event().wait()
                    raise RuntimeError("selection failed")
                provider = type("Provider", (), {"get_tracks": staticmethod(fail)})()
                player = self.player(provider=provider)
                player.PROVIDER_TIMEOUT = 0.01
                with self.assertLogs("bot.player", level="ERROR"):
                    player.start()
                    await asyncio.wait_for(player.task, 1)
                self.assertFalse(player.autoplay)
                self.assertIn("Track provider failed", player.last_error)
                self.assertIsNone(player.last_outcome)

    async def test_bad_provider_batch_cannot_duplicate_or_overfill(self):
        provider = AsyncMock()
        provider.get_tracks.return_value = [self.tracks[0]] * 10 + self.tracks
        player = self.player(provider=provider)
        await self.start_playing(player)
        await eventually(lambda: player._fill_task is None)
        self.assertNotIn(player.current.track_id, player.queue.ids())
        self.assertLessEqual(len(player.queue), 3)
        self.assertEqual(len(player.queue.ids()), len(player.queue))

    async def test_missing_files_and_source_startup_failure_are_errors(self):
        self.tracks[0].path.unlink()
        player = self.player(tracks=self.tracks[:1])
        with self.assertLogs("bot.player", level="ERROR"):
            player.start()
            await asyncio.wait_for(player.task, 2)
        self.assertEqual(player.last_outcome.status, "error")
        self.assertEqual(player.last_outcome.listened_seconds, 0)
        self.assertEqual(player.voice.played, [])
        self.assertTrue(any("3 consecutive errors" in call.args[0]
                            for call in player.text_channel.send.await_args_list))
        player = self.player(tracks=self.tracks[1:2])
        with patch("bot.player.CountingOpusAudio", side_effect=OSError("FFmpeg missing")):
            with self.assertLogs("bot.player", level="ERROR"):
                player.start()
                await asyncio.wait_for(player.task, 2)
        self.assertEqual(player.last_outcome.status, "error")
        self.assertIn("FFmpeg missing", player.last_error)

    async def test_zero_frames_and_audio_callback_error_are_not_skips(self):
        for error in (None, RuntimeError("decode failed")):
            with self.subTest(error=error):
                player = self.player()
                await self.start_playing(player)
                player.clear_queue()
                player.source.frames_read = 0
                with self.assertLogs("bot.player", level="ERROR"):
                    player.voice.finish(error, threaded=True)
                    await player.task
                self.assertEqual(player.last_outcome.status, "error")
                self.assertIn("decode failed" if error else "no Opus frames", player.last_error)

    async def test_disconnect_and_task_cancellation_record_stopped(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                player = self.player()
                await self.start_playing(player)
                if cancel:
                    player.task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await player.task
                else:
                    player.voice.connected = False
                    await asyncio.wait_for(player.task, 1)
                self.assertEqual(player.last_outcome.status, "stopped")
                self.assertFalse(player.voice.is_playing())
                self.assertFalse(player.active)
                self.assertEqual(len(player.queue), 0)

    async def test_stop_during_source_creation_cleans_late_source(self):
        entered, release = threading.Event(), threading.Event()
        created = []

        def create(path):
            entered.set()
            release.wait(3)
            source = FakeSource(path)
            created.append(source)
            return source

        player = self.player()
        with patch("bot.player.CountingOpusAudio", side_effect=create):
            player.start()
            await eventually(entered.is_set)
            try:
                await asyncio.wait_for(player.stop(), 1)
                self.assertEqual(player.last_outcome.status, "stopped")
                self.assertEqual(player.voice.played, [])
            finally:
                release.set()
            await eventually(lambda: created and created[0].cleaned == 1)

    async def test_voice_play_failure_cleans_unowned_source(self):
        player = self.player(tracks=self.tracks[:1])
        sources = []

        def create(path):
            source = FakeSource(path)
            sources.append(source)
            return source

        def fail(*args, **kwargs):
            raise discord.ClientException("play failed")

        player.voice.play = fail
        with patch("bot.player.CountingOpusAudio", side_effect=create):
            with self.assertLogs("bot.player", level="ERROR"):
                player.start()
                await asyncio.wait_for(player.task, 2)
        self.assertEqual(len(sources), 3)
        self.assertTrue(all(source.cleaned == 1 for source in sources))
        self.assertEqual(player.last_outcome.status, "error")

    async def test_late_callback_cannot_finish_next_track(self):
        player = self.player()
        await self.start_playing(player)
        old_callback = player.voice.after
        self.assertTrue(player.skip())
        await eventually(lambda: len(player.voice.played) == 2)
        old_callback(RuntimeError("late"))
        await asyncio.sleep(0)
        self.assertEqual(len(player.voice.played), 2)
        self.assertTrue(player.voice.is_playing())
        self.assertEqual(player.last_outcome.status, "skipped")

    async def test_players_do_not_share_queues_providers_or_owners(self):
        a, b = self.player(owner=11), self.player(owner=22)
        await self.start_playing(a)
        await self.start_playing(b)
        a.clear_queue()
        self.assertEqual(len(b.queue), 2)
        await a.stop()
        self.assertTrue(b.active)
        self.assertEqual(a.last_outcome.discord_user_id, 11)
        self.assertIsNot(a.provider, b.provider)

    async def test_disconnect_during_fill_stops_without_voice_listener(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        player.start()
        await provider.entered.wait()
        player.voice.connected = False
        await asyncio.wait_for(player.task, 1)
        self.assertFalse(player.active)
        self.assertEqual(player.voice.played, [])
        self.assertIsNone(player.last_outcome)
        provider.release.set()
        await provider.returned.wait()
        await asyncio.sleep(0)
        self.assertEqual(len(player.queue), 0)

    async def test_unexpected_announcement_failure_cannot_overlap_audio(self):
        player = self.player(tracks=self.tracks[:1])
        player.text_channel.send.side_effect = ValueError("bad channel")
        with self.assertLogs("bot.player", level="ERROR"):
            player.start()
            await asyncio.wait_for(player.task, 2)
        self.assertFalse(player.voice.is_playing())
        self.assertEqual(player.last_outcome.status, "error")
        self.assertIn("bad channel", player.last_error)

    async def test_stop_while_paused_is_stopped_and_does_not_add_frames(self):
        player = self.player()
        await self.start_playing(player)
        player.source.frames_read = 25
        self.assertTrue(player.pause())
        await asyncio.sleep(0.01)
        await player.stop()
        self.assertEqual(player.last_outcome.status, "stopped")
        self.assertEqual(player.last_outcome.listened_seconds, 0.5)

    async def test_missing_queued_file_is_skipped_before_following_valid_track(self):
        player = self.player()
        await self.start_playing(player)
        self.tracks[1].path.unlink()
        with self.assertLogs("bot.player", level="ERROR"):
            player.voice.finish()
            await eventually(lambda: len(player.voice.played) == 2)
        self.assertEqual(player.current, self.tracks[2])
        self.assertEqual(player.last_outcome.track, self.tracks[1])
        self.assertEqual(player.last_outcome.status, "error")

    async def test_http_announcement_failure_does_not_interrupt_audio(self):
        player = self.player()
        response = type("Response", (), {"status": 403, "reason": "Forbidden"})()
        player.text_channel.send.side_effect = discord.Forbidden(response, "no send permission")
        with self.assertLogs("bot.player", level="WARNING"):
            await self.start_playing(player)
        self.assertTrue(player.voice.is_playing())
        player.clear_queue()
        player.voice.finish()
        await player.task
        self.assertEqual(player.last_outcome.status, "finished")

    async def test_manual_only_session_is_fifo_and_does_not_call_provider(self):
        player = self.player()
        self.assertEqual(player.enqueue_manual(self.tracks[0]), 1)
        self.assertEqual(player.enqueue_manual(self.tracks[1]), 2)
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        self.assertEqual(player.current.source, "manual")
        self.assertFalse(player.autoplay)
        player.voice.finish()
        await eventually(lambda: len(player.voice.played) == 2)
        self.assertEqual(player.last_outcome.track.source, "manual")
        player.voice.finish()
        await player.task
        self.assertEqual(player.provider.calls, [])
        self.assertEqual(player.voice.played, [t.path for t in self.tracks[:2]])

    async def test_manual_insertion_wakes_player_waiting_on_automatic_fill(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        player.start()
        worker = player.task
        await provider.entered.wait()
        player.enqueue_manual(self.tracks[0])
        await eventually(player.voice.is_playing)
        self.assertEqual(player.current.track_id, self.tracks[0].track_id)
        self.assertEqual(player.current.source, "manual")
        self.assertIs(player.task, worker)
        provider.tracks = [self.tracks[0]]
        provider.release.set()
        await provider.returned.wait()
        await eventually(lambda: player._fill_task is None)
        self.assertEqual(len(player.queue), 0)

    async def test_automatic_quota_ignores_many_manual_entries(self):
        player = self.player()
        for i in range(10):
            path = self.root / f"manual-{i}.mp3"
            path.touch()
            player.enqueue_manual(Track(path.name, path, path.stem))
        await self.start_playing(player)
        await eventually(lambda: player.queue.automatic_count == 3)
        self.assertEqual(player.queue.manual_count, 9)
        self.assertEqual(len(player.queue), 12)
        self.assertEqual(player.provider.calls[0][1], 3)
        self.assertEqual(player.queue.snapshot()[-3:], tuple(self.tracks[:3]))
        self.assertTrue(all(t.source == "manual" for t in player.queue.snapshot()[:9]))

    async def test_promoted_recommendation_preserves_metadata_and_manual_fifo(self):
        player = self.player()
        rec = Track("r", self.tracks[0].path, "Recommended", 17, "hybrid", 31, source="recommendation")
        player.queue.add(rec)
        player.enqueue_manual(self.tracks[1])
        self.assertEqual(player.enqueue_manual(rec), 2)
        self.assertEqual(player.queue.automatic_count, 0)
        manual = player.queue.snapshot()[1]
        self.assertEqual(manual.source, "manual")
        self.assertEqual((manual.database_id, manual.algorithm, manual.recommendation_list_id), (17, "hybrid", 31))
        self.assertEqual(player.enqueue_manual(rec), 3)
        repeated = player.queue.snapshot()[2]
        self.assertEqual(repeated, manual)
        self.assertIsNot(repeated, manual)

    async def test_manual_repetitions_count_toward_limit_without_eviction(self):
        player = self.player()
        await self.start_playing(player)
        for i in range(25):
            self.assertEqual(player.enqueue_manual(player.current), i + 1)
        before = player.queue.snapshot()
        self.assertEqual(player.queue.manual_count, 25)
        self.assertEqual({track.track_id for track in before[:25]}, {player.current.track_id})
        self.assertEqual(len({id(track) for track in before[:25]}), 25)
        with self.assertRaisesRegex(ValueError, "full"):
            player.enqueue_manual(player.current)
        self.assertEqual(player.queue.snapshot(), before)
        self.assertEqual(player.queue.automatic_count, 2)

    async def test_removal_blocks_stale_refill_but_explicit_manual_request_can_restore(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        player.queue.add(self.tracks[0])
        player.queue.add(self.tracks[-1])
        await self.start_playing(player)
        await provider.entered.wait()
        removed = player.remove(1)
        self.assertEqual(removed, self.tracks[-1])
        provider.release.set()
        await provider.returned.wait()
        await eventually(lambda: player._fill_task is None)
        self.assertEqual(len(player.queue), 0)
        self.assertIn(removed.track_id, player._excluded())
        self.assertIsNone(player.remove(0))
        self.assertEqual(player.enqueue_manual(removed), 1)
        self.assertEqual(player.queue.snapshot()[0].source, "manual")

    async def test_repeated_manual_insertion_during_fill_preserves_fifo_and_exclusions(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        player.start()
        await provider.entered.wait()
        player.enqueue_manual(self.tracks[0])
        await eventually(player.voice.is_playing)
        player.enqueue_manual(self.tracks[1])
        player.enqueue_manual(self.tracks[1])
        player.enqueue_manual(self.tracks[2])
        provider.tracks = [self.tracks[1]]
        provider.release.set()
        await provider.returned.wait()
        await eventually(lambda: player._fill_task is None)
        self.assertEqual([t.track_id for t in player.queue.snapshot()],
                         [self.tracks[1].track_id, self.tracks[1].track_id, self.tracks[2].track_id])
        self.assertEqual(player.queue.automatic_count, 0)

    async def test_recommendation_source_reaches_outcome_and_provider_cannot_add_manual(self):
        rec = Track("rec", self.tracks[0].path, "Rec", 15, "popularity", 3, source="recommendation")
        manual = Track("bad", self.tracks[1].path, "Bad", source="manual")
        player = self.player(tracks=[rec, manual])
        await self.start_playing(player)
        self.assertEqual(player.current, rec)
        await eventually(lambda: player._fill_task is None)
        self.assertNotIn("bad", player.queue.ids())
        player.clear_queue()
        player.voice.finish()
        await player.task
        self.assertEqual(player.last_outcome.track.source, "recommendation")
        self.assertEqual(player.last_outcome.track.database_id, 15)

    async def test_clear_then_manual_request_during_fill_starts_without_autoplay(self):
        provider = GateProvider(self.tracks)
        self.addCleanup(provider.release.set)
        player = self.player(provider=provider)
        player.start()
        await provider.entered.wait()
        player.clear_queue()
        player.enqueue_manual(self.tracks[0])
        await eventually(player.voice.is_playing)
        self.assertFalse(player.autoplay)
        provider.release.set()
        await provider.returned.wait()
        player.voice.finish()
        await player.task
        self.assertEqual(len(player.voice.played), 1)
        self.assertEqual(player.last_outcome.track.source, "manual")

    async def test_terminal_announcement_cannot_accept_and_lose_manual_request(self):
        player = self.player(tracks=[])
        entered, release = asyncio.Event(), asyncio.Event()
        self.addCleanup(release.set)

        async def announce(*args, **kwargs):
            entered.set()
            await release.wait()

        player.text_channel.send.side_effect = announce
        player.start()
        await entered.wait()
        self.assertFalse(player.active)
        with self.assertRaisesRegex(ValueError, "ending"):
            player.enqueue_manual(self.tracks[0])
        self.assertEqual(len(player.queue), 0)
        await player.stop()

    async def test_removing_automatic_track_triggers_refill_with_session_exclusion(self):
        player = self.player()
        await self.start_playing(player)
        removed = player.remove(1)
        await eventually(lambda: player.queue.automatic_count == 3)
        self.assertNotIn(removed.track_id, player.queue.ids())
        self.assertIn(removed.track_id, player.provider.calls[-1][2])
        self.assertEqual(player.current, self.tracks[0])

    async def test_current_track_can_be_enqueued_and_repeated_occurrences_play_separately(self):
        player = self.player()
        player.enqueue_manual(self.tracks[0])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        original = player.current
        self.assertEqual(player.enqueue_manual(original), 1)
        self.assertEqual(player.enqueue_manual(self.tracks[1]), 2)
        self.assertEqual(player.enqueue_manual(original), 3)
        first_repeat, between, last_repeat = player.queue.snapshot()
        self.assertIsNot(first_repeat, original)
        self.assertIsNot(last_repeat, first_repeat)
        for expected in (first_repeat, between, last_repeat):
            previous = player.current
            player.voice.finish(threaded=True)
            await eventually(lambda: player.current is expected and player.voice.is_playing())
            self.assertIs(player.last_outcome.track, previous)
            self.assertEqual(player.last_outcome.status, "finished")
        player.voice.finish()
        await player.task
        self.assertEqual(player.voice.played, [t.path for t in (
            self.tracks[0], self.tracks[0], self.tracks[1], self.tracks[0])])
        self.assertEqual(player.provider.calls, [])

    async def test_removing_one_manual_repeat_keeps_others_and_excludes_all_queued_tracks(self):
        player = self.player()
        player.enqueue_manual(self.tracks[0])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        for track in (self.tracks[1], self.tracks[1], self.tracks[2]):
            player.enqueue_manual(track)
        before = player.queue.snapshot()
        self.assertIs(player.remove(2), before[1])
        self.assertIs(player.queue.snapshot()[0], before[0])
        self.assertEqual([t.track_id for t in player.queue.snapshot()], ["1.mp3", "2.mp3"])
        player.enable_autoplay()
        await eventually(lambda: player.queue.automatic_count == 3)
        self.assertEqual(player.provider.calls[-1][2], {"0.mp3", "1.mp3", "2.mp3"})
        self.assertEqual([t.track_id for t in player.queue.snapshot()[2:]], ["3.mp3", "4.mp3", "5.mp3"])
        self.assertEqual(player.queue.manual_count, 2)

    async def test_automatic_provider_excludes_current_and_all_manual_repetitions(self):
        player = self.player()
        player.enqueue_manual(self.tracks[0])
        player.start(autoplay=False)
        await eventually(player.voice.is_playing)
        for track in (player.current, self.tracks[1], self.tracks[1], player.current):
            player.enqueue_manual(track)
        player.enable_autoplay()
        await eventually(lambda: player.queue.automatic_count == 3)
        self.assertEqual(player.provider.calls[-1][2], {"0.mp3", "1.mp3"})
        self.assertEqual([t.track_id for t in player.queue.snapshot()],
                         ["0.mp3", "1.mp3", "1.mp3", "0.mp3", "2.mp3", "3.mp3", "4.mp3"])
        self.assertEqual(player.queue.manual_count, 4)

    async def test_disconnect_after_audio_callback_is_stopped_before_finalization(self):
        player = self.player()
        announced, release = asyncio.Event(), asyncio.Event()
        self.addCleanup(release.set)

        async def hold_announcement(*args, **kwargs):
            announced.set()
            await release.wait()

        player.text_channel.send.side_effect = hold_announcement
        player.start()
        await announced.wait()
        player.voice.connected = False
        player.voice.finish(threaded=True)
        await eventually(lambda: player._finished.done())
        release.set()
        await asyncio.wait_for(player.task, 1)
        self.assertEqual(player.last_outcome.status, "stopped")
        self.assertFalse(player.active)
        self.assertEqual(len(player.queue), 0)
