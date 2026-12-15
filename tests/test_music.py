"""Offline slash command registration and session lifecycle with real discord.py."""

import ast
import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from bot.music import register_music_commands
from bot.player import MusicPlayer
from bot.queue import Track
from bot.repository import InMemoryRepository
from playback_fakes import FakeSource, FakeVoice, eventually


class MusicCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for i in range(5):
            (self.root / f"song{i}.mp3").touch()
        env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        source = patch("bot.player.CountingOpusAudio", FakeSource)
        source.start()
        self.addCleanup(source.stop)
        ffmpeg = patch("bot.music.shutil.which", return_value="/usr/bin/ffmpeg")
        ffmpeg.start()
        self.addCleanup(ffmpeg.stop)
        self.created = []

        def create(*args, **kwargs):
            player = MusicPlayer(*args, **kwargs)
            self.created.append(player)
            return player

        factory = patch("bot.music.MusicPlayer", side_effect=create)
        factory.start()
        self.addCleanup(factory.stop)
        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
        self.bot._connection.user = SimpleNamespace(id=999)
        self.repository = InMemoryRepository()
        register_music_commands(self.bot, self.repository)
        self.listener = self.bot.extra_events["on_voice_state_update"][0]
        self.guild, self.channel = self.make_guild(1)
        self.owner = self.member(42, self.guild, self.channel)
        self.other = self.member(43, self.guild, self.channel)

    async def asyncTearDown(self):
        for player in self.created:
            await player.stop()
        await self.bot.close()

    def make_guild(self, guild_id):
        channel = MagicMock(spec=discord.VoiceChannel)
        channel.permissions_for.return_value = SimpleNamespace(connect=True, speak=True)
        guild = SimpleNamespace(id=guild_id, voice_client=None, me=SimpleNamespace(
            voice=SimpleNamespace(mute=False, self_mute=False, suppress=False)))

        async def connect(**kwargs):
            guild.voice_client = FakeVoice(channel)
            guild.voice_client.guild = guild
            return guild.voice_client

        channel.connect = AsyncMock(side_effect=connect)
        return guild, channel

    def member(self, user_id, guild, channel):
        member = MagicMock(spec=discord.Member)
        member.id = user_id
        member.guild = guild
        member.voice = SimpleNamespace(channel=channel) if channel else None
        return member

    def interaction(self, user=None, guild=None):
        return SimpleNamespace(
            user=user if user is not None else self.owner,
            guild=guild if guild is not None else self.guild,
            channel=AsyncMock(), response=AsyncMock(), followup=AsyncMock(),
        )

    async def command(self, name, user=None, guild=None, **kwargs):
        interaction = self.interaction(user, guild)
        await self.bot.tree.get_command(name).callback(interaction, **kwargs)
        return interaction

    async def start(self):
        await self.command("playrandom")
        await eventually(lambda: self.created and self.created[-1].voice.is_playing())
        return self.created[-1]

    def test_existing_and_new_commands_registered_with_real_discord(self):
        self.assertEqual({cmd.name for cmd in self.bot.tree.get_commands()}, {
            "playrandom", "skip", "pause", "resume", "stop", "leave", "nowplaying",
            "audiostatus", "queue", "clearqueue", "play", "search", "remove", "rate", "recommend", "playrecommended",
            "scan", "profile", "history", "fav",
        })
        self.assertTrue(self.bot.intents.voice_states)

    async def test_concurrent_playrandom_creates_one_worker(self):
        await asyncio.gather(self.command("playrandom"), self.command("playrandom"))
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.channel.connect.await_count, 1)
        await eventually(self.created[0].voice.is_playing)
        self.assertEqual(self.created[0].owner_id, self.owner.id)

    async def test_non_owner_cannot_mutate_but_can_inspect(self):
        player = await self.start()
        for name in ("playrandom", "skip", "pause", "resume", "stop", "leave", "clearqueue"):
            with self.subTest(command=name):
                interaction = await self.command(name, self.other)
                self.assertIn("Only the session owner", interaction.followup.send.call_args.args[0])
                self.assertTrue(player.active)
        for name in ("queue", "nowplaying"):
            interaction = await self.command(name, self.other)
            self.assertTrue(interaction.response.send_message.await_count)
        player.voice.disconnect.assert_not_awaited()
        self.assertTrue(player.autoplay)

    async def test_controls_require_same_channel_even_for_owner(self):
        player = await self.start()
        self.owner.voice = None
        interaction = await self.command("clearqueue")
        self.assertIn("Join the bot's voice channel", interaction.followup.send.call_args.args[0])
        self.assertTrue(player.autoplay)

    async def test_clear_queue_reenable_stop_and_leave(self):
        player = await self.start()
        await self.command("clearqueue")
        self.assertFalse(player.autoplay)
        self.assertEqual(len(player.queue), 0)
        self.assertTrue(player.voice.is_playing())
        await self.command("playrandom")
        await eventually(lambda: len(player.queue) == 3)
        self.assertEqual(len(self.created), 1)
        await self.command("pause")
        self.assertTrue(player.voice.is_paused())
        await self.command("resume")
        self.assertTrue(player.voice.is_playing())
        await self.command("stop")
        self.assertEqual(player.last_outcome.status, "stopped")
        self.assertTrue(player.voice.is_connected())
        await self.command("playrandom", self.other)
        await eventually(lambda: len(self.created) == 2 and self.created[1].voice.is_playing())
        self.assertEqual(self.created[1].owner_id, self.other.id)
        await self.command("leave", self.other)
        self.assertFalse(player.voice.is_connected())
        self.assertEqual(self.created[1].last_outcome.status, "stopped")

    async def test_owner_departure_stops_and_allows_new_owner(self):
        player = await self.start()
        self.owner.voice = None
        await self.listener(self.owner, SimpleNamespace(channel=self.channel),
                            SimpleNamespace(channel=None))
        self.assertFalse(player.running)
        self.assertEqual(player.last_outcome.status, "stopped")
        await self.command("playrandom", self.other)
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.created[1].owner_id, self.other.id)

    async def test_other_listener_departure_does_not_stop_session(self):
        player = await self.start()
        await self.listener(self.other, SimpleNamespace(channel=self.channel),
                            SimpleNamespace(channel=None))
        self.assertTrue(player.active)
        self.assertEqual(player.owner_id, self.owner.id)

    async def test_bot_disconnect_or_move_stops_session_but_initial_join_does_not(self):
        player = await self.start()
        bot_member = self.member(self.bot.user.id, self.guild, self.channel)
        await self.listener(bot_member, SimpleNamespace(channel=None),
                            SimpleNamespace(channel=self.channel))
        self.assertTrue(player.running)
        player.voice.connected = False
        await self.listener(bot_member, SimpleNamespace(channel=self.channel),
                            SimpleNamespace(channel=None))
        self.assertFalse(player.running)
        self.assertEqual(player.last_outcome.status, "stopped")
        self.guild.voice_client = None
        player = await self.start()
        moved_channel = object()
        player.voice.channel = moved_channel
        await self.listener(bot_member, SimpleNamespace(channel=self.channel),
                            SimpleNamespace(channel=moved_channel))
        self.assertFalse(player.running)

    async def test_guilds_have_independent_players_and_queues(self):
        a = await self.start()
        guild, channel = self.make_guild(2)
        owner = self.member(77, guild, channel)
        await self.command("playrandom", owner, guild)
        b = self.created[-1]
        await eventually(b.voice.is_playing)
        await self.command("clearqueue")
        self.assertEqual(len(a.queue), 0)
        self.assertGreater(len(b.queue), 0)
        await self.command("stop")
        self.assertTrue(b.active)
        self.assertEqual(b.owner_id, 77)

    async def test_inactive_session_can_be_started_by_another_user(self):
        player = await self.start()
        await self.command("clearqueue")
        player.voice.finish()
        await player.task
        await self.command("playrandom", self.other)
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.created[1].owner_id, self.other.id)

    async def test_connection_failure_missing_ffmpeg_and_empty_library(self):
        with patch("bot.music.shutil.which", return_value=None):
            interaction = await self.command("playrandom")
        self.assertIn("FFmpeg is missing", interaction.followup.send.call_args.args[0])
        with patch("bot.music.find_tracks", return_value=[]):
            interaction = await self.command("playrandom")
        self.assertIn("No audio files", interaction.followup.send.call_args.args[0])
        self.channel.connect.side_effect = discord.ClientException("connection failed")
        with self.assertLogs("bot.music", level="ERROR"):
            interaction = await self.command("playrandom")
        self.assertIn("Voice connection failed", interaction.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])

    async def test_audiostatus_and_queue_suppress_mentions(self):
        await self.start()
        interaction = await self.command("queue", self.other)
        text = interaction.response.send_message.call_args.args[0]
        self.assertIn("Session owner: <@42>", text)
        self.assertIn("Autoplay: on", text)
        mentions = interaction.response.send_message.call_args.kwargs["allowed_mentions"]
        self.assertFalse(mentions.everyone)
        self.assertFalse(mentions.users)
        interaction = await self.command("audiostatus")
        self.assertIn("discord.py: 2.7.1", interaction.followup.send.call_args.args[0])
        self.assertIn("does not prove delivery", interaction.followup.send.call_args.args[0])

    async def test_stale_disconnect_and_departure_events_preserve_current_session(self):
        player = await self.start()
        bot_member = self.member(self.bot.user.id, self.guild, self.channel)
        await self.listener(bot_member, SimpleNamespace(channel=self.channel),
                            SimpleNamespace(channel=None))
        await self.listener(self.owner, SimpleNamespace(channel=self.channel),
                            SimpleNamespace(channel=None))
        self.assertTrue(player.running)
        self.assertIsNone(player.last_outcome)

    async def test_departure_during_discovery_cannot_start_orphaned_session(self):
        def discover():
            self.owner.voice = None
            return [self.root / "song0.mp3"]

        with patch("bot.music.find_tracks", side_effect=discover):
            interaction = await self.command("playrandom")
        self.assertIn("Join a voice channel", interaction.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])
        self.channel.connect.assert_not_awaited()

    async def test_play_starts_manual_session_and_appends_fifo_without_enabling_autoplay(self):
        interaction = await self.command("play", track="song0")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        self.assertIn("Playback started; autoplay is off", interaction.followup.send.call_args.args[0])
        self.assertEqual(player.current.source, "manual")
        self.assertEqual(player.current.track_id, "song0.mp3")
        await self.command("play", track="song1.mp3")
        await self.command("play", track="song2")
        self.assertFalse(player.autoplay)
        self.assertEqual([t.track_id for t in player.queue.snapshot()], ["song1.mp3", "song2.mp3"])
        self.assertEqual(len(self.created), 1)
        await self.command("playrandom")
        self.assertTrue(player.autoplay)
        self.assertEqual(len(self.created), 1)
        await eventually(lambda: player.queue.automatic_count > 0)
        self.assertEqual(player.queue.manual_count, 2)

    async def test_play_promotes_first_automatic_occurrence_then_accepts_repetitions(self):
        player = await self.start()
        selected = player.queue.snapshot()[0]
        interaction = await self.command("play", track=selected.track_id)
        self.assertIn("[manual]", interaction.followup.send.call_args.args[0])
        self.assertEqual(player.queue.snapshot()[0].source, "manual")
        self.assertEqual(player.queue.snapshot()[0].track_id, selected.track_id)
        self.assertEqual(len(player.queue.ids()), len(player.queue))
        again = await self.command("play", track=selected.track_id)
        self.assertIn("Added [manual]", again.followup.send.call_args.args[0])
        current = await self.command("play", track=player.current.track_id)
        self.assertIn("Added [manual]", current.followup.send.call_args.args[0])
        self.assertEqual(player.queue.manual_count, 3)
        self.assertEqual([t.track_id for t in player.queue.snapshot()[:3]],
                         [selected.track_id, selected.track_id, player.current.track_id])

    async def test_new_mutations_require_owner_and_same_voice_channel(self):
        player = await self.start()
        for name, args in (("play", {"track": "song4"}), ("remove", {"position": 1})):
            with self.subTest(command=name):
                interaction = await self.command(name, self.other, **args)
                self.assertIn("Only the session owner", interaction.followup.send.call_args.args[0])
        before = player.queue.snapshot()
        self.owner.voice = None
        for name, args in (("play", {"track": "song4"}), ("remove", {"position": 1})):
            interaction = await self.command(name, **args)
            self.assertIn("Join", interaction.followup.send.call_args.args[0])
        self.assertEqual(player.queue.snapshot(), before)

    async def test_ambiguous_names_list_paths_and_do_not_create_session(self):
        for folder in ("rock", "jazz"):
            (self.root / folder).mkdir()
            (self.root / folder / "same.mp3").touch()
        interaction = await self.command("play", track="same")
        text = interaction.followup.send.call_args.args[0]
        self.assertIn("Multiple tracks match", text)
        self.assertIn("rock/same.mp3", text)
        self.assertIn("jazz/same.mp3", text)
        self.assertEqual(self.created, [])
        await self.command("play", track="jazz/same.mp3")
        await eventually(self.created[-1].voice.is_playing)
        self.assertEqual(self.created[-1].current.track_id, "jazz/same.mp3")

    async def test_search_is_available_without_voice_and_handles_empty_or_missing_query(self):
        self.other.voice = None
        interaction = await self.command("search", self.other, query="song")
        self.assertIn("song0.mp3", interaction.followup.send.call_args.args[0])
        for query, text in (("", "Enter a title"), ("does-not-exist", "No available tracks")):
            interaction = await self.command("search", self.other, query=query)
            self.assertIn(text, interaction.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])

    async def test_autocomplete_is_registered_bounded_and_resolves_long_paths(self):
        autocomplete = self.bot.tree.get_command("play")._params["track"].autocomplete
        for i in range(35):
            (self.root / f"match{i}.mp3").touch()
        choices = await autocomplete(self.interaction(), "match")
        self.assertEqual(len(choices), 25)
        self.assertEqual(len({choice.value for choice in choices}), 25)
        name = f"{'a' * 70}/{'b' * 70}/long song.mp3"
        path = self.root / name
        path.parent.mkdir(parents=True)
        path.touch()
        # /play always refreshes, even if the cached suggestions were discovered earlier.
        await self.command("search", query="long song")
        choices = await autocomplete(self.interaction(), "long song")
        self.assertEqual(len(choices), 1)
        self.assertLessEqual(len(choices[0].name), 100)
        self.assertLessEqual(len(choices[0].value), 100)
        await self.command("play", track=choices[0].value)
        await eventually(self.created[-1].voice.is_playing)
        self.assertEqual(self.created[-1].current.track_id, name)

    async def test_cached_autocomplete_entry_deleted_before_play_is_rejected(self):
        autocomplete = self.bot.tree.get_command("play")._params["track"].autocomplete
        choices = await autocomplete(self.interaction(), "song0")
        self.assertEqual(len(choices), 1)
        (self.root / "song0.mp3").unlink()
        interaction = await self.command("play", track=choices[0].value)
        self.assertIn("No available track", interaction.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])

    async def test_file_disappearing_during_connection_cannot_start_player(self):
        connect = self.channel.connect.side_effect

        async def delete_while_connecting(**kwargs):
            voice = await connect(**kwargs)
            (self.root / "song0.mp3").unlink()
            return voice

        self.channel.connect.side_effect = delete_while_connecting
        interaction = await self.command("play", track="song0")
        self.assertIn("no longer available", interaction.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])

    async def test_concurrent_repeated_play_requests_create_one_worker_and_separate_entries(self):
        results = await asyncio.gather(*(self.command("play", track="song0") for _ in range(3)))
        self.assertEqual(len(self.created), 1)
        player = self.created[0]
        await eventually(player.voice.is_playing)
        self.assertEqual(player.queue.manual_count, 2)
        self.assertEqual(player.queue.ids(), {"song0.mp3"})
        self.assertEqual(player.current.track_id, "song0.mp3")
        self.assertEqual(len({id(t) for t in (player.current, *player.queue.snapshot())}), 3)
        self.assertEqual(self.channel.connect.await_count, 1)
        messages = [i.followup.send.call_args.args[0] for i in results]
        self.assertTrue(all("Added [manual]" in message for message in messages))

    async def test_clear_or_stop_during_slow_play_search_invalidates_request(self):
        player = await self.start()
        for action in ("clearqueue", "stop"):
            entered, release = asyncio.Event(), asyncio.Event()
            self.addCleanup(release.set)

            async def resolve(_search, _query):
                entered.set()
                await release.wait()
                path = self.root / "song4.mp3"
                return Track(path.name, path, path.stem, source="manual")

            with patch("bot.music.LocalTrackSearch.resolve", resolve):
                pending = asyncio.create_task(self.command("play", track="song4"))
                await entered.wait()
                await self.command(action)
                release.set()
                interaction = await pending
            self.assertIn("cleared or stopped during search", interaction.followup.send.call_args.args[0])
            self.assertEqual(len(self.created), 1)
            self.assertEqual(len(player.queue), 0)

    async def test_remove_positions_select_one_occurrence_and_preserve_fifo(self):
        await self.command("play", track="song0")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        for track in ("song1", "song2", "song1"):
            await self.command("play", track=track)
        before = player.queue.snapshot()
        for position in (0, -1, 99):
            interaction = await self.command("remove", position=position)
            self.assertIn("Invalid position", interaction.followup.send.call_args.args[0])
            self.assertEqual(player.queue.snapshot(), before)
        removed = await self.command("remove", position=3)
        self.assertIn("song1.mp3", removed.followup.send.call_args.args[0])
        self.assertEqual(player.queue.snapshot(), before[:2])
        self.assertIs(player.queue.snapshot()[0], before[0])
        await self.command("remove", position=1)
        self.assertEqual([t.track_id for t in player.queue.snapshot()], ["song2.mp3"])
        self.assertEqual(player.current.track_id, "song0.mp3")

    async def test_concurrent_removals_apply_to_current_queue_without_double_removal(self):
        player = await self.start()
        player.clear_queue()
        selected = next(path for path in self.root.glob("*.mp3") if path != player.current.path)
        player.enqueue_manual(Track(selected.name, selected, selected.stem))
        results = await asyncio.gather(self.command("remove", position=1), self.command("remove", position=1))
        messages = [i.followup.send.call_args.args[0] for i in results]
        self.assertEqual(sum(message.startswith("Removed") for message in messages), 1)
        self.assertEqual(sum("Queue is empty" in message for message in messages), 1)
        self.assertEqual(len(player.queue), 0)

    async def test_manual_limit_and_source_pagination_keep_every_position_visible(self):
        player = await self.start()
        player.clear_queue()
        for i in range(25):
            player.enqueue_manual(Track(f"manual-{i}.mp3", self.root / "song0.mp3", str(i)))
        for i, source in enumerate(("random", "recommendation", "recommendation")):
            player.queue.add(Track(f"automatic-{i}", self.root / "song0.mp3", str(i), source=source))
        free = next(path for path in self.root.glob("*.mp3") if path != player.current.path)
        interaction = await self.command("play", track=free.name)
        self.assertIn("Manual queue is full", interaction.followup.send.call_args.args[0])
        self.assertEqual(len(player.queue), 28)
        for page, first, last in ((1, 1, 10), (2, 11, 20), (3, 21, 28)):
            interaction = await self.command("queue", page=page)
            text = interaction.response.send_message.call_args.args[0]
            self.assertIn(f"{first}. [", text)
            self.assertIn(f"{last}. [", text)
            self.assertLessEqual(len(text), 2000)
        self.assertIn("[recommendation]", text)
        self.assertIn("[random]", text)
        self.assertIn("[manual]", text)
        invalid = await self.command("queue", page=4)
        self.assertIn("Invalid page", invalid.response.send_message.call_args.args[0])

    async def test_search_errors_and_autocomplete_timeout_are_reported_without_connecting(self):
        with patch("bot.music.LocalTrackSearch.search", side_effect=PermissionError("unavailable")):
            with self.assertLogs("bot.music", level="ERROR"):
                result = await self.command("search", query="song")
            self.assertIn("could not be read", result.followup.send.call_args.args[0])
        with patch("bot.music.LocalTrackSearch.resolve", side_effect=PermissionError("unavailable")):
            with self.assertLogs("bot.music", level="ERROR"):
                result = await self.command("play", track="song")
            self.assertIn("could not be read", result.followup.send.call_args.args[0])
        autocomplete = self.bot.tree.get_command("play")._params["track"].autocomplete

        async def slow(*args, **kwargs):
            await asyncio.Event().wait()

        with patch("bot.music.LocalTrackSearch.search", side_effect=slow):
            with self.assertLogs("bot.music", level="WARNING"):
                choices = await autocomplete(self.interaction(), "song")
        self.assertEqual(choices, [])
        self.channel.connect.assert_not_awaited()

    async def test_player_ending_during_file_check_is_joined_before_manual_restart(self):
        player = await self.start()
        path = next(p for p in self.root.glob("*.mp3") if p != player.current.path)
        entered, release = threading.Event(), threading.Event()
        terminal = asyncio.Event()
        self.addCleanup(release.set)

        def file_check(_path):
            entered.set()
            release.wait(3)
            return True

        async def terminal_announcement(*args, **kwargs):
            terminal.set()
            await asyncio.Event().wait()

        player.text_channel.send.side_effect = terminal_announcement
        player.queue.clear()
        player.provider = AsyncMock()
        player.provider.get_tracks.return_value = []
        with patch("bot.music.readable_file", side_effect=file_check):
            request = asyncio.create_task(self.command("play", track=path.name))
            try:
                await eventually(entered.is_set)
                player.voice.finish()
                await asyncio.wait_for(terminal.wait(), 1)
                self.assertFalse(player.active)
            finally:
                release.set()
            await request
        self.assertTrue(player.task.done())
        self.assertEqual(len(self.created), 2)
        await eventually(self.created[-1].voice.is_playing)
        self.assertEqual(self.created[-1].current.track_id, path.name)
        self.assertFalse(self.created[-1].autoplay)

    async def test_owner_departure_during_manual_file_check_cannot_start_session(self):
        def file_check(_path):
            self.owner.voice = None
            return True

        with patch("bot.music.readable_file", side_effect=file_check):
            interaction = await self.command("play", track="song0")
        self.assertIn("Join the bot's voice channel", interaction.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])

    async def test_concurrent_repeated_requests_respect_remaining_manual_capacity(self):
        await self.command("play", track="song0")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        for _ in range(24):
            player.enqueue_manual(player.current)
        results = await asyncio.gather(*(self.command("play", track="song0") for _ in range(3)))
        messages = [i.followup.send.call_args.args[0] for i in results]
        self.assertEqual(sum("Added [manual]" in message for message in messages), 1)
        self.assertEqual(sum("Manual queue is full" in message for message in messages), 2)
        self.assertEqual(player.queue.manual_count, 25)
        self.assertEqual(player.queue.ids(), {"song0.mp3"})
        self.assertEqual(len(self.created), 1)
        self.assertEqual(len(player.voice.played), 1)

    async def test_concurrent_removals_of_repeated_tracks_preserve_remaining_occurrence(self):
        await self.command("play", track="song0")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        for _ in range(3):
            await self.command("play", track="song1")
        survivor = player.queue.snapshot()[2]
        results = await asyncio.gather(self.command("remove", position=1), self.command("remove", position=1))
        self.assertTrue(all(i.followup.send.call_args.args[0].startswith("Removed") for i in results))
        self.assertEqual(len(player.queue), 1)
        self.assertIs(player.queue.snapshot()[0], survivor)
        self.assertEqual(player.queue.ids(), {"song1.mp3"})
        self.assertEqual(player.current.track_id, "song0.mp3")

    async def test_startup_sync_replaces_obsolete_guild_commands(self):
        # Compile only definitions to exercise the actual setup hook without .env/token side effects.
        source = Path(__file__).resolve().parents[1] / "bot" / "main.py"
        tree = ast.parse(source.read_text())
        definitions = [node for node in tree.body
                       if (isinstance(node, ast.ClassDef) and node.name == "ResonanceBot")
                       or (isinstance(node, ast.AsyncFunctionDef) and node.name == "ping")]
        namespace = {"commands": commands, "discord": discord, "bot": self.bot,
                     "GUILD_ID": str(self.guild.id)}
        exec(compile(ast.Module(body=definitions, type_ignores=[]), str(source), "exec"), namespace)
        guild = discord.Object(id=self.guild.id)
        other_guild = discord.Object(id=2)

        @self.bot.tree.command(name="move", guild=guild)
        async def obsolete(interaction):
            pass

        @self.bot.tree.command(name="custom", guild=other_guild)
        async def unrelated(interaction):
            pass

        self.bot._connection.application_id = 1234
        remote_names = {"move"}

        async def bulk_replace(application_id, guild_id, *, payload):
            self.assertEqual((application_id, guild_id), (1234, self.guild.id))
            remote_names.clear()
            remote_names.update(command["name"] for command in payload)
            return []

        with patch.object(self.bot.tree._http, "bulk_upsert_guild_commands", new=AsyncMock(side_effect=bulk_replace)) as sync:
            with patch("builtins.print"):
                await namespace["ResonanceBot"].setup_hook(self.bot)
        sync.assert_awaited_once()
        self.assertEqual(len(remote_names), 21)
        self.assertNotIn("move", remote_names)
        self.assertEqual(remote_names, {command.name for command in self.bot.tree.get_commands()})
        self.assertIsNone(self.bot.tree.get_command("move", guild=guild))
        self.assertIsNotNone(self.bot.tree.get_command("custom", guild=other_guild))

    async def test_rate_updates_current_owner_feedback_and_validates_score(self):
        player = await self.start()
        for score in (5, 2):
            result = await self.command("rate", score=score)
            self.assertIn(f"{score}/5", result.followup.send.call_args.args[0])
            self.assertIn("lost when the bot restarts", result.followup.send.call_args.args[0])
        before = await self.repository.snapshot()
        self.assertEqual(len(before.interactions), 1)
        self.assertEqual(before.interactions[0].score, 2)
        self.assertEqual(before.interactions[0].skip_count, 0)
        for score in (0, 6, True, 2.5):
            response = await self.command("rate", score=score)
            self.assertIn("Score must", response.followup.send.call_args.args[0])
        self.assertEqual((await self.repository.snapshot()).interactions, before.interactions)
        self.assertEqual(player.current.track_id,
                         next(entry.track.track_id for entry in before.tracks
                              if entry.internal_id == before.interactions[0].track_id))

    async def test_new_recommendation_commands_enforce_owner_and_channel(self):
        player = await self.start()
        for name, args in (("rate", {"score": 5}), ("recommend", {}), ("playrecommended", {})):
            result = await self.command(name, self.other, **args)
            self.assertIn("Only the session owner", result.followup.send.call_args.args[0])
        self.owner.voice = None
        for name, args in (("rate", {"score": 5}), ("recommend", {}), ("playrecommended", {})):
            result = await self.command(name, **args)
            self.assertIn("Join", result.followup.send.call_args.args[0])
        self.assertEqual((await self.repository.snapshot()).interactions, ())
        self.assertTrue(player.active)

    async def test_recommend_preview_is_personal_and_does_not_create_or_modify_queue(self):
        path = self.root / "song4.mp3"
        await self.repository.save_rating(500, Track(path.name, path, path.stem), 5)
        preview = await self.command("recommend")
        text = preview.followup.send.call_args.args[0]
        self.assertIn("[popularity] song4.mp3", text)
        self.assertIn("1 distinct users", text)
        self.assertEqual(self.created, [])
        self.channel.connect.assert_not_awaited()
        player = await self.start()
        before = player.queue.snapshot()
        provider = player.provider
        preview = await self.command("recommend")
        text = preview.followup.send.call_args.args[0]
        self.assertIn("queue unchanged", text)
        for track_id in player.excluded_track_ids:
            self.assertNotIn(track_id, text)
        self.assertEqual(player.queue.snapshot(), before)
        self.assertIs(player.provider, provider)

    async def test_recommend_cold_start_and_empty_results_report_actual_algorithm(self):
        preview = await self.command("recommend")
        text = preview.followup.send.call_args.args[0]
        self.assertIn("[random]", text)
        self.assertIn("No positive ratings", text)
        for path in self.root.glob("*.mp3"):
            path.unlink()
        preview = await self.command("recommend")
        self.assertIn("No eligible tracks", preview.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])

    async def test_playrecommended_uses_real_provider_and_preserves_manual_requests(self):
        path = self.root / "song3.mp3"
        await self.repository.save_rating(500, Track(path.name, path, path.stem), 5)
        await self.command("playrecommended")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        self.assertEqual(player.mode, "recommendation")
        self.assertIs(player.provider.repository, self.repository)
        self.assertEqual(player.current.track_id, path.name)
        self.assertEqual(player.current.algorithm, "popularity")
        self.assertEqual(player.current.source, "recommendation")
        self.assertIsNone(player.current.database_id)
        await self.command("play", track=player.current.track_id)
        await self.command("play", track=player.current.track_id)
        self.assertEqual(player.queue.manual_count, 2)
        self.assertEqual(player.queue.snapshot()[0].source, "manual")
        self.assertEqual(player.queue.snapshot()[1].source, "manual")
        self.assertEqual(player.mode, "recommendation")

    async def test_mode_switch_requires_stop_and_same_mode_reenable_preserves_worker(self):
        player = await self.start()
        task, provider, before = player.task, player.provider, player.queue.snapshot()
        rejected = await self.command("playrecommended")
        self.assertIn("Use /stop", rejected.followup.send.call_args.args[0])
        self.assertIs(player.task, task)
        self.assertIs(player.provider, provider)
        self.assertEqual(player.queue.snapshot(), before)
        await self.command("stop")
        await self.command("playrecommended")
        recommended = self.created[-1]
        await eventually(recommended.voice.is_playing)
        rejected = await self.command("playrandom")
        self.assertIn("Use /stop", rejected.followup.send.call_args.args[0])
        task, provider = recommended.task, recommended.provider
        await self.command("clearqueue")
        await self.command("playrecommended")
        self.assertIs(recommended.task, task)
        self.assertIs(recommended.provider, provider)
        self.assertTrue(recommended.autoplay)

    async def test_recommendation_guilds_share_repository_but_not_players_or_providers(self):
        await self.command("playrecommended")
        a = self.created[-1]
        await eventually(a.voice.is_playing)
        guild, channel = self.make_guild(2)
        owner = self.member(77, guild, channel)
        await self.command("playrecommended", owner, guild)
        b = self.created[-1]
        await eventually(b.voice.is_playing)
        self.assertIsNot(a.provider, b.provider)
        self.assertIs(a.provider.repository, b.provider.repository)
        self.assertIsNot(a.queue, b.queue)
        await self.command("rate", score=1)
        await self.command("rate", owner, guild, score=5)
        snapshot = await self.repository.snapshot()
        uid_a = await self.repository.get_or_create_user(42)
        uid_b = await self.repository.get_or_create_user(77)
        scores = {row.user_id: row.score for row in snapshot.interactions}
        self.assertEqual(scores[uid_a], 1)
        self.assertEqual(scores[uid_b], 5)
        await self.command("stop")
        self.assertTrue(b.active)

    async def test_command_skip_feedback_is_recorded_before_next_track_and_stop_is_not_a_skip(self):
        await self.command("play", track="song0")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        await self.command("play", track="song0")
        await self.command("play", track="song1")
        await self.command("skip")
        await eventually(lambda: len(player.voice.played) == 2)
        await self.command("skip")
        await eventually(lambda: len(player.voice.played) == 3)
        await self.command("stop")
        events = await self.repository.outcomes()
        self.assertEqual([event.status for event in events], ["skipped", "skipped", "stopped"])
        self.assertEqual((await self.repository.snapshot()).interactions[0].skip_count, 2)

    async def test_recommend_and_playrecommended_provider_errors_are_reported(self):
        with patch("bot.music.RecommendationTrackProvider.get_recommendations", side_effect=RuntimeError("model failed")):
            with self.assertLogs("bot.music", level="ERROR"):
                result = await self.command("recommend")
            self.assertIn("lookup failed", result.followup.send.call_args.args[0])
        with patch("bot.music.RecommendationTrackProvider.get_tracks", side_effect=RuntimeError("selection failed")):
            with self.assertLogs("bot.player", level="ERROR"):
                await self.command("playrecommended")
                await self.created[-1].task
        player = self.created[-1]
        self.assertFalse(player.active)
        self.assertFalse(player.autoplay)
        self.assertIn("Track provider failed", player.last_error)
        self.assertIsNone(player.last_outcome)

    async def test_rate_handles_no_current_track_and_repository_failure(self):
        player = await self.start()
        with patch.object(self.repository, "save_rating", side_effect=RuntimeError("repository failed")):
            with self.assertLogs("bot.music", level="ERROR"):
                result = await self.command("rate", score=4)
        self.assertIn("could not be saved", result.followup.send.call_args.args[0])
        await self.command("stop")
        result = await self.command("rate", score=4)
        self.assertIn("Nothing is playing", result.followup.send.call_args.args[0])
        self.assertEqual((await self.repository.snapshot()).interactions, ())
        self.assertFalse(player.active)

    async def test_numeric_search_exact_match_and_autocomplete_regression(self):
        for i in range(1, 5):
            (self.root / f"{i}.mp3").touch()
        for query in ("3", "3.mp3", "3.MP3"):
            response = await self.command("search", query=query)
            text = response.followup.send.call_args.args[0]
            self.assertIn("- 3.mp3", text)
            self.assertNotIn("- 1.mp3", text)
            self.assertNotIn("- song", text)
        response = await self.command("search", query="mp3")
        self.assertIn("- 1.mp3", response.followup.send.call_args.args[0])
        self.assertIn("- song0.mp3", response.followup.send.call_args.args[0])
        response = await self.command("search", query="nonexistent")
        self.assertEqual(response.followup.send.call_args.args[0], "No available tracks match.")
        autocomplete = self.bot.tree.get_command("play")._params["track"].autocomplete
        self.assertEqual([choice.value for choice in await autocomplete(self.interaction(), "3")], ["3.mp3"])

    def test_algorithm_choices_are_optional_and_default_to_popularity(self):
        expected = {"popularity": "Popularity", "content_based": "Content-Based",
                    "collaborative": "Collaborative Filtering", "hybrid": "Hybrid"}
        for name in ("recommend", "playrecommended"):
            parameter = next(p for p in self.bot.tree.get_command(name).parameters if p.name == "algorithm")
            self.assertFalse(parameter.required)
            self.assertEqual(parameter.default, "popularity")
            self.assertEqual({choice.value: choice.name for choice in parameter.choices}, expected)

    async def test_all_algorithm_previews_show_requested_actual_and_fallback(self):
        from bot.recommendation_provider import ALGORITHM_LABELS
        path = self.root / "song4.mp3"
        await self.repository.save_rating(500, Track(path.name, path, path.stem), 5)
        for algorithm, label in ALGORITHM_LABELS.items():
            result = await self.command("recommend", algorithm=algorithm)
            text = result.followup.send.call_args.args[0]
            self.assertIn(f"Requested algorithm: {label}", text)
            self.assertIn("[popularity] song4.mp3", text)
            if algorithm != "popularity":
                self.assertIn("evidence" if algorithm in ("collaborative", "hybrid") else "metadata", text)
        self.assertEqual(self.created, [])

    async def test_selected_algorithm_is_session_configuration_and_cold_start_is_truthful(self):
        for algorithm in ("popularity", "content_based", "collaborative", "hybrid"):
            await self.command("playrecommended", algorithm=algorithm)
            player = self.created[-1]
            await eventually(player.voice.is_playing)
            self.assertEqual(player.provider.algorithm, algorithm)
            self.assertEqual(player.current.requested_algorithm, algorithm)
            self.assertEqual(player.current.algorithm, "random")
            self.assertTrue(player.current.fallback_reason)
            sent = player.text_channel.send.call_args.args[0]
            self.assertIn(f"Requested: {algorithm}; actual: random", sent)
            self.assertIn("Fallback:", sent)
            await self.command("stop")

    async def test_active_algorithm_change_requires_stop_and_manual_queue_preserves_choice(self):
        await self.command("playrecommended", algorithm="content_based")
        player = self.created[-1]
        await eventually(player.voice.is_playing)
        task, provider, before = player.task, player.provider, player.queue.snapshot()
        response = await self.command("playrecommended", algorithm="hybrid")
        self.assertIn("Use /stop", response.followup.send.call_args.args[0])
        self.assertIs(player.task, task)
        self.assertIs(player.provider, provider)
        self.assertEqual(player.queue.snapshot(), before)
        await self.command("play", track=player.current.track_id)
        self.assertEqual(player.provider.algorithm, "content_based")
        response = await self.command("queue")
        self.assertIn("Requested algorithm: Content-Based", response.response.send_message.call_args.args[0])
        await self.command("clearqueue")
        await self.command("playrecommended", algorithm="content_based")
        self.assertIs(player.provider, provider)
        self.assertIs(player.task, task)

    async def test_invalid_algorithm_is_rejected_without_state_changes(self):
        for name in ("recommend", "playrecommended"):
            response = await self.command(name, algorithm="unknown")
            self.assertIn("Unknown recommendation algorithm", response.followup.send.call_args.args[0])
        self.assertEqual(self.created, [])
