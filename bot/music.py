"""Slash commands and session ownership for per-guild music playback."""

import asyncio
import logging
import shutil

import discord
from discord import app_commands
from discord.ext import commands

from bot.catalogue import CatalogueScanner
from bot.library import find_tracks, music_directory
from bot.local_search import AmbiguousTrack, LocalTrackSearch, readable_file, selection_value
from bot.player import MusicPlayer
from bot.queue import Track
from bot.recommendation_provider import ALGORITHM_LABELS, RecommendationTrackProvider
from bot.repository import DataRepository, InMemoryRepository

LOG = logging.getLogger(__name__)
ALGORITHM_CHOICES = [app_commands.Choice(name=label, value=key) for key, label in ALGORITHM_LABELS.items()]


def track_label(track: Track, limit: int = 120) -> str:
    label = discord.utils.escape_markdown(track.track_id.replace("\n", " ").replace("\r", " "))
    return label if len(label) <= limit else label[:limit - 1] + "…"


def voice_issue(voice: discord.VoiceClient) -> str | None:
    if not voice.is_connected():
        return "The bot is not connected to voice."
    member = voice.guild.me
    if member is None or member.voice is None:
        return "Voice state is not available yet. Try reconnecting."
    if not voice.channel.permissions_for(member).speak:
        return "The bot needs Speak permission in the voice channel."
    state = member.voice
    if state.mute or state.self_mute:
        return "The bot is muted; unmute it before playing music."
    if state.suppress:
        return "The bot cannot speak while suppressed on a Stage channel."
    return None


def register_music_commands(bot: commands.Bot, repository: DataRepository | None = None):
    repository = repository if repository is not None else InMemoryRepository()
    players: dict[int, MusicPlayer] = {}
    locks: dict[int, asyncio.Lock] = {}
    local_search = LocalTrackSearch()
    queue_epochs: dict[int, int] = {}
    scanner = CatalogueScanner(repository)
    closing = False

    async def record_outcome(outcome):
        await repository.record_outcome(outcome)
        if outcome.status == "error" and not await asyncio.to_thread(readable_file, outcome.track.path):
            await scanner.scan()

    def guild_lock(guild_id: int) -> asyncio.Lock:
        return locks.setdefault(guild_id, asyncio.Lock())

    async def same_channel_voice(
        interaction: discord.Interaction,
    ) -> discord.VoiceClient | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return None
        voice = interaction.guild.voice_client
        channel = interaction.user.voice.channel if interaction.user.voice else None
        if not voice or not voice.is_connected() or channel != voice.channel:
            await interaction.followup.send("Join the bot's voice channel first.", ephemeral=True)
            return None
        return voice

    async def can_control(interaction: discord.Interaction, player: MusicPlayer | None) -> bool:
        if player and player.running and player.owner_id != interaction.user.id:
            await interaction.followup.send(
                "Only the session owner can control playback. Use /queue to inspect it.",
                ephemeral=True,
            )
            return False
        return True

    async def start_or_enqueue(interaction: discord.Interaction,
                               requested: Track | None = None,
                               expected_epoch: int | None = None,
                               requested_mode: str = "random",
                               requested_algorithm: str = "popularity") -> None:
        async with guild_lock(interaction.guild.id):
            if closing:
                await interaction.followup.send("The bot is shutting down.", ephemeral=True)
                return
            if requested_mode == "recommendation" and requested_algorithm not in ALGORITHM_LABELS:
                await interaction.followup.send("Unknown recommendation algorithm.", ephemeral=True)
                return
            if expected_epoch is not None and expected_epoch != queue_epochs.get(interaction.guild.id, 0):
                await interaction.followup.send(
                    "The session was cleared or stopped during search. Use /play again.", ephemeral=True)
                return
            user_channel = interaction.user.voice.channel if interaction.user.voice else None
            if not isinstance(user_channel, (discord.VoiceChannel, discord.StageChannel)):
                await interaction.followup.send("Join a voice channel first.", ephemeral=True)
                return
            member = interaction.guild.me
            if member is None:
                await interaction.followup.send("Could not check bot permissions.", ephemeral=True)
                return
            permissions = user_channel.permissions_for(member)
            if not permissions.connect or not permissions.speak:
                await interaction.followup.send("The bot needs Connect and Speak permissions.", ephemeral=True)
                return
            voice = interaction.guild.voice_client
            previous = players.get(interaction.guild.id)
            if previous and previous.running and (
                not previous.active or previous.voice is not voice or not previous.voice.is_connected()
                or previous.voice.channel != previous.voice_channel
            ):
                await previous.stop()
            if not await can_control(interaction, previous):
                return
            if voice and voice.is_connected() and voice.channel != user_channel:
                await interaction.followup.send("Bot is already in another voice channel.", ephemeral=True)
                return
            if not shutil.which("ffmpeg"):
                await interaction.followup.send("FFmpeg is missing on the bot host.", ephemeral=True)
                return
            if requested is None and previous and previous.running:
                if previous.mode != requested_mode or (
                    requested_mode == "recommendation"
                    and getattr(previous.provider, "algorithm", "popularity") != requested_algorithm
                ):
                    await interaction.followup.send(
                        f"Current mode: {previous.mode}. Use /stop before changing playback mode.", ephemeral=True)
                    return
                issue = voice_issue(voice)
                if issue:
                    await interaction.followup.send(f"⚠️ {issue}", ephemeral=True)
                    return
                previous.enable_autoplay()
                await interaction.followup.send("▶️ Autoplay enabled.")
                return
            if requested is None:
                tracks = await asyncio.to_thread(find_tracks)
                if not tracks:
                    await interaction.followup.send(
                        f"No audio files found in `{music_directory()}`.", ephemeral=True)
                    return
            if not interaction.user.voice or interaction.user.voice.channel != user_channel:
                await interaction.followup.send("Join a voice channel first.", ephemeral=True)
                return
            if not voice or not voice.is_connected():
                try:
                    voice = await user_channel.connect(
                        timeout=20, reconnect=True, self_mute=False, self_deaf=False)
                except (discord.ClientException, OSError, asyncio.TimeoutError):
                    LOG.exception("Could not connect to voice")
                    await interaction.followup.send("Voice connection failed.", ephemeral=True)
                    return
            # The file or session may change during discovery/connection/file checks.
            if requested is not None and not await asyncio.to_thread(readable_file, requested.path):
                await interaction.followup.send("That audio file is no longer available.", ephemeral=True)
                return
            if previous and previous.running and not previous.active:
                await previous.stop()
            if not interaction.user.voice or interaction.user.voice.channel != voice.channel:
                await interaction.followup.send("Join the bot's voice channel first.", ephemeral=True)
                return
            issue = voice_issue(voice)
            if issue:
                await interaction.followup.send(f"⚠️ {issue}", ephemeral=True)
                return
            player = previous if previous and previous.running else None
            new_session = player is None
            if new_session:
                provider = (RecommendationTrackProvider(repository, algorithm=requested_algorithm)
                            if requested_mode == "recommendation" else None)
                player = MusicPlayer(voice, interaction.channel, interaction.user.id, provider,
                                     on_outcome=record_outcome, mode=requested_mode)
            if requested is not None:
                try:
                    position = player.enqueue_manual(requested)
                except ValueError as exc:
                    await interaction.followup.send(str(exc), ephemeral=True)
                    return
            if new_session:
                players[interaction.guild.id] = player
                player.start(autoplay=requested is None)
            if requested is not None:
                await interaction.followup.send(
                    f"Added [manual] {track_label(requested)} at position {position}."
                    + (" Playback started; autoplay is off." if new_session else ""),
                    allowed_mentions=discord.AllowedMentions.none())
            else:
                await interaction.followup.send(
                    f"▶️ {requested_mode.capitalize()} playback started. **{len(tracks)}** local tracks available."
                    + (f" Requested algorithm: {ALGORITHM_LABELS[requested_algorithm]}; "
                       "actual algorithm and fallback are reported with each track."
                       if requested_mode == "recommendation" else ""))

    @bot.tree.command(name="playrandom", description="Start local shuffle playback or re-enable autoplay")
    @app_commands.guild_only()
    async def playrandom(interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        await interaction.response.defer()
        await start_or_enqueue(interaction)

    @bot.tree.command(name="playrecommended", description="Play recommendations with a selected algorithm")
    @app_commands.choices(algorithm=ALGORITHM_CHOICES)
    @app_commands.guild_only()
    async def playrecommended(interaction: discord.Interaction, algorithm: str = "popularity") -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        await interaction.response.defer()
        await start_or_enqueue(interaction, requested_mode="recommendation", requested_algorithm=algorithm)

    @bot.tree.command(name="rate", description="Rate the current track from 1 to 5")
    @app_commands.guild_only()
    async def rate(interaction: discord.Interaction, score: app_commands.Range[int, 1, 5]) -> None:
        await interaction.response.defer(ephemeral=True)
        if interaction.guild is None:
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return
        async with guild_lock(interaction.guild.id):
            if await same_channel_voice(interaction) is None:
                return
            player = players.get(interaction.guild.id)
            if not await can_control(interaction, player):
                return
            if player is None or not player.active or player.current is None:
                await interaction.followup.send("Nothing is playing.", ephemeral=True)
                return
            if type(score) is not int or not 1 <= score <= 5:
                await interaction.followup.send("Score must be an integer from 1 to 5.", ephemeral=True)
                return
            track = player.current
            try:
                await repository.save_rating(interaction.user.id, track, score)
            except Exception:
                LOG.exception("Unable to save rating")
                await interaction.followup.send("Rating could not be saved. Try again later.", ephemeral=True)
                return
        await interaction.followup.send(
            f"Rated {track_label(track)}: {score}/5. "
            + ("Saved." if getattr(repository, "persistent", False)
               else "Ratings are lost when the bot restarts."),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="recommend", description="Preview up to three recommendations without changing the queue")
    @app_commands.choices(algorithm=ALGORITHM_CHOICES)
    @app_commands.guild_only()
    async def recommend(interaction: discord.Interaction, algorithm: str = "popularity") -> None:
        await interaction.response.defer(ephemeral=True)
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return
        async with guild_lock(interaction.guild.id):
            channel = interaction.user.voice.channel if interaction.user.voice else None
            voice = interaction.guild.voice_client
            if channel is None or (voice and voice.is_connected() and channel != voice.channel):
                await interaction.followup.send("Join the bot's voice channel, or join voice before starting a session.",
                                                ephemeral=True)
                return
            player = players.get(interaction.guild.id)
            if not await can_control(interaction, player):
                return
            exclusions = player.excluded_track_ids if player else set()
        try:
            if algorithm not in ALGORITHM_LABELS:
                await interaction.followup.send("Unknown recommendation algorithm.", ephemeral=True)
                return
            results = await RecommendationTrackProvider(repository, algorithm=algorithm).get_recommendations(
                interaction.user.id, 3, exclusions)
        except Exception:
            LOG.exception("Recommendation lookup failed")
            await interaction.followup.send("Recommendation lookup failed. Try again later.", ephemeral=True)
            return
        # Preview never mutates the queue, even if playback advanced during model work.
        async with guild_lock(interaction.guild.id):
            current = players.get(interaction.guild.id)
            blocked = current.excluded_track_ids if current else set()
            results = [result for result in results if result.track.track_id not in blocked]
        lines = ["Recommendations (queue unchanged):", f"Requested algorithm: {ALGORITHM_LABELS[algorithm]}"]
        lines.extend(f"{i}. [{result.track.algorithm}] {track_label(result.track)} — {result.explanation[:180]}"
                     for i, result in enumerate(results, 1))
        if not results:
            lines.append("No eligible tracks are available after exclusions. Actual algorithm: none.")
        await interaction.followup.send(
            "\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="play", description="Find a local track and add it to the manual queue")
    @app_commands.describe(track="Select a local track, or enter its title or exact relative path")
    @app_commands.guild_only()
    async def play(interaction: discord.Interaction, track: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        await interaction.response.defer()
        epoch = queue_epochs.get(interaction.guild.id, 0)
        try:
            requested = await local_search.resolve(track)
        except AmbiguousTrack as exc:
            options = "\n".join(f"- {track_label(t)}" for t in exc.matches[:5])
            await interaction.followup.send(
                f"{exc}\n{options}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        except OSError:
            LOG.exception("Local library search failed")
            await interaction.followup.send("The local library could not be read. Try again later.", ephemeral=True)
            return
        await start_or_enqueue(interaction, requested, epoch)

    @play.autocomplete("track")
    async def track_autocomplete(interaction: discord.Interaction,
                                 current: str) -> list[app_commands.Choice[str]]:
        try:
            tracks = await asyncio.wait_for(local_search.search(current), timeout=2.0)
        except (TimeoutError, OSError):
            LOG.warning("Local track autocomplete unavailable", exc_info=True)
            return []
        return [app_commands.Choice(
            name=(t.track_id if len(t.track_id) <= 100 else
                  f"{t.title[:30]} — …{t.track_id[-45:]} [{selection_value(t)[6:14]}]")
                 .replace("\n", " ").replace("\r", " ")[:100],
            value=selection_value(t),
        ) for t in tracks]

    @bot.tree.command(name="search", description="Search available local tracks by title or relative path")
    @app_commands.guild_only()
    async def search(interaction: discord.Interaction, query: str) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        if not query.strip():
            await interaction.followup.send("Enter a title or part of a relative path.", ephemeral=True)
            return
        try:
            tracks = await local_search.search(query, limit=10, fresh=True)
        except OSError:
            LOG.exception("Local library search failed")
            await interaction.followup.send("The local library could not be read. Try again later.", ephemeral=True)
            return
        message = ("Local matches (up to 10). Use /play with autocomplete or the exact relative path:\n"
                   + "\n".join(f"- {track_label(t)}" for t in tracks)) if tracks else "No available tracks match."
        await interaction.followup.send(
            message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="scan", description="Refresh the local music catalogue")
    @app_commands.guild_only()
    async def scan(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            result = await scanner.scan()
            await interaction.followup.send(
                f"Catalogue updated: {result.available} available, {result.new} new, "
                f"{result.updated} updated, {result.unavailable} unavailable.", ephemeral=True)
        except Exception:
            LOG.exception("Catalogue scan failed")
            await interaction.followup.send("Catalogue scan failed. Check the music directory.", ephemeral=True)

    @bot.tree.command(name="profile", description="Show your own listening profile")
    @app_commands.guild_only()
    async def profile(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            uid = await repository.get_or_create_user(interaction.user.id)
            snapshot = await repository.snapshot()
            rows = [row for row in snapshot.interactions if row.user_id == uid]
            favourites = await repository.favourites(interaction.user.id)
            text = (f"Your profile: {sum(row.score is not None for row in rows)} rated tracks, "
                    f"{sum(row.skip_count for row in rows)} skips, {len(favourites)} favourites.")
            await interaction.followup.send(text, ephemeral=True)
        except Exception:
            LOG.exception("Profile lookup failed")
            await interaction.followup.send("Profile unavailable.", ephemeral=True)

    @bot.tree.command(name="history", description="Show your latest playback outcomes")
    @app_commands.guild_only()
    async def history(interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            entries = await repository.history(interaction.user.id, limit=10)
            lines = [f"{discord.utils.escape_markdown(e.track_id)[:100]} — {e.status}, "
                     f"{e.listened_seconds:.1f}s" for e in entries]
            await interaction.followup.send(
                ("Your recent playback:\n" + "\n".join(lines)) if lines else "No listening history yet.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            LOG.exception("History lookup failed")
            await interaction.followup.send("History unavailable.", ephemeral=True)

    @bot.tree.command(name="fav", description="Add, remove or list your favourites")
    @app_commands.choices(action=[app_commands.Choice(name=x.capitalize(), value=x)
                                 for x in ("add", "remove", "list")])
    @app_commands.guild_only()
    async def fav(interaction: discord.Interaction, action: str = "list", track: str = "") -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            uid = interaction.user.id
            if action == "list":
                names = await repository.favourites(uid)
                message = ("Your favourites:\n" + "\n".join(
                    discord.utils.escape_markdown(name)[:120] for name in names[:10])
                    if names else "No favourites yet.")
            elif action in ("add", "remove"):
                if not track.strip():
                    await interaction.followup.send("Specify a track from /search.", ephemeral=True)
                    return
                if action == "remove" and track in await repository.favourites(uid):
                    # An unavailable favourite must still be removable by its relative ID.
                    entry = next((e.track for e in (await repository.snapshot()).tracks
                                  if e.track.track_id == track), None)
                    if entry is None:
                        raise ValueError("Favourite not found.")
                else:
                    entry = await local_search.resolve(track)
                if action == "add":
                    await repository.add_favourite(uid, entry)
                else:
                    await repository.remove_favourite(uid, entry)
                message = f"Favourite {action}: {track_label(entry)}."
            else:
                raise ValueError("Unknown action.")
            await interaction.followup.send(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        except Exception:
            LOG.exception("Favourite operation failed")
            await interaction.followup.send("Favourite operation failed.", ephemeral=True)

    async def control(interaction: discord.Interaction, action: str,
                      success: str, failure: str) -> None:
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return
        async with guild_lock(interaction.guild.id):
            if await same_channel_voice(interaction) is None:
                return
            player = players.get(interaction.guild.id)
            if not await can_control(interaction, player):
                return
            changed = player is not None and getattr(player, action)()
            await interaction.followup.send(success if changed else failure, ephemeral=not changed)

    @bot.tree.command(name="skip", description="Skip to the next queued track")
    @app_commands.guild_only()
    async def skip(interaction: discord.Interaction) -> None:
        await control(interaction, "skip", "⏭️ Skipped.", "Nothing to skip.")

    @bot.tree.command(name="pause", description="Pause playback")
    @app_commands.guild_only()
    async def pause(interaction: discord.Interaction) -> None:
        await control(interaction, "pause", "⏸️ Paused.", "Nothing is playing.")

    @bot.tree.command(name="resume", description="Resume a paused track")
    @app_commands.guild_only()
    async def resume(interaction: discord.Interaction) -> None:
        await control(interaction, "resume", "▶️ Resumed.", "Playback is not paused.")

    async def end_session(interaction: discord.Interaction, disconnect: bool) -> None:
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return
        async with guild_lock(interaction.guild.id):
            voice = await same_channel_voice(interaction)
            if voice is None:
                return
            player = players.get(interaction.guild.id)
            if not await can_control(interaction, player):
                return
            queue_epochs[interaction.guild.id] = queue_epochs.get(interaction.guild.id, 0) + 1
            if player:
                await player.stop()
                players.pop(interaction.guild.id, None)
            if disconnect:
                await voice.disconnect(force=True)
        await interaction.followup.send("👋 Disconnected from voice." if disconnect else "⏹️ Playback stopped.")

    @bot.tree.command(name="stop", description="Stop playback, clear the queue and stay in voice")
    @app_commands.guild_only()
    async def stop(interaction: discord.Interaction) -> None:
        await end_session(interaction, False)

    @bot.tree.command(name="leave", description="Stop playback and disconnect")
    @app_commands.guild_only()
    async def leave(interaction: discord.Interaction) -> None:
        await end_session(interaction, True)

    @bot.tree.command(name="clearqueue", description="Clear upcoming tracks and disable autoplay")
    @app_commands.guild_only()
    async def clearqueue(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return
        async with guild_lock(interaction.guild.id):
            if await same_channel_voice(interaction) is None:
                return
            player = players.get(interaction.guild.id)
            if not await can_control(interaction, player):
                return
            queue_epochs[interaction.guild.id] = queue_epochs.get(interaction.guild.id, 0) + 1
            count = player.clear_queue() if player else 0
            await interaction.followup.send(
                f"Cleared {count} upcoming tracks. Autoplay disabled; the current track continues.")

    @bot.tree.command(name="remove", description="Remove an upcoming entry by its queue position")
    @app_commands.guild_only()
    async def remove(interaction: discord.Interaction, position: int) -> None:
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Use this command in a server.", ephemeral=True)
            return
        async with guild_lock(interaction.guild.id):
            if await same_channel_voice(interaction) is None:
                return
            player = players.get(interaction.guild.id)
            if not await can_control(interaction, player):
                return
            if player is None:
                await interaction.followup.send("Queue is empty.", ephemeral=True)
                return
            removed = player.remove(position)
            if removed is not None:
                message = f"Removed [{removed.source}] {track_label(removed)}."
            else:
                message = (f"Invalid position. Use /queue for current upcoming positions (1–{len(player.queue)})."
                           if player.queue else "Queue is empty.")
            await interaction.followup.send(
                message, ephemeral=removed is None, allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="queue", description="Show current and upcoming tracks and autoplay status")
    @app_commands.guild_only()
    async def queue(interaction: discord.Interaction, page: int = 1) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        player = players.get(interaction.guild.id)
        if player is None:
            await interaction.response.send_message("Queue is empty. Autoplay: off.")
            return
        upcoming = player.queue.snapshot()
        page_size = 10
        pages = max(1, (len(upcoming) + page_size - 1) // page_size)
        if not 1 <= page <= pages:
            await interaction.response.send_message(f"Invalid page. Choose 1–{pages}.", ephemeral=True)
            return
        lines = [f"Autoplay: {'on' if player.autoplay else 'off'}", f"Mode: {player.mode}",
                 f"Session owner: <@{player.owner_id}>",
                 f"Upcoming: {player.queue.manual_count}/{player.queue.MANUAL_LIMIT} manual, "
                 f"{player.queue.automatic_count}/{player.queue.AUTOMATIC_LIMIT} automatic",
                 f"Page {page}/{pages} (10 tracks per page)"]
        requested_algorithm = getattr(player.provider, "algorithm", None)
        if requested_algorithm in ALGORITHM_LABELS:
            lines.append(f"Requested algorithm: {ALGORITHM_LABELS[requested_algorithm]}")
        if player.current:
            actual = f" (actual: {player.current.algorithm})" if player.current.algorithm else ""
            lines.append(f"Now playing [{player.current.source}]: {track_label(player.current)}{actual}")
        offset = (page - 1) * page_size
        lines.extend(f"{i}. [{track.source}] {track_label(track, 100)}"
                     + (f" (actual: {track.algorithm})" if track.algorithm else "")
                     for i, track in enumerate(upcoming[offset:offset + page_size], offset + 1))
        if not upcoming:
            lines.append("No upcoming tracks.")
        await interaction.response.send_message(
            "\n".join(lines), allowed_mentions=discord.AllowedMentions.none())

    @bot.tree.command(name="nowplaying", description="Show the current local track")
    @app_commands.guild_only()
    async def nowplaying(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        player = players.get(interaction.guild.id)
        if player and player.active and player.current:
            name = discord.utils.escape_markdown(player.current.title)[:200]
            await interaction.response.send_message(
                f"🎵 Now playing: **{name}**", allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.response.send_message("Nothing is playing.")

    @bot.tree.command(name="audiostatus", description="Show playback diagnostics")
    @app_commands.guild_only()
    async def audiostatus(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        tracks = await asyncio.to_thread(find_tracks)
        voice = interaction.guild.voice_client
        player = players.get(interaction.guild.id)
        lines = [
            f"discord.py: {discord.__version__}",
            f"FFmpeg available: {shutil.which('ffmpeg') is not None}",
            f"Library tracks: {len(tracks)}",
            f"Voice connected: {bool(voice and voice.is_connected())}",
        ]
        if voice:
            lines.extend([
                f"Channel: {voice.channel}",
                f"Playing: {voice.is_playing()}, paused: {voice.is_paused()}",
                f"Voice issue: {voice_issue(voice) or 'none detected'}",
            ])
        if player:
            lines.append(f"Queued: {len(player.queue)}, autoplay: {player.autoplay}")
            if player.source is not None:
                lines.append(f"Opus frames read: {player.source.frames_read}")
            if player.last_error:
                lines.append(f"Last playback error: {player.last_error}")
        lines.append("Reading Opus frames does not prove delivery to Discord listeners.")
        await interaction.followup.send(
            "\n".join(lines)[:1900], ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def on_voice_state_update(member: discord.Member, before: discord.VoiceState,
                                    after: discord.VoiceState) -> None:
        if before.channel == after.channel:
            return
        async with guild_lock(member.guild.id):
            player = players.get(member.guild.id)
            if player is None:
                return
            # Events may have waited for a command holding the guild lock.
            # Inspect current state so an old disconnect cannot stop a new session.
            voice = member.guild.voice_client
            bot_moved = (bot.user is not None and member.id == bot.user.id and (
                voice is not player.voice or not voice.is_connected()
                or voice.channel != player.voice_channel
            ))
            owner_left = member.id == player.owner_id and (
                member.voice is None or member.voice.channel != player.voice_channel
            )
            if bot_moved or owner_left:
                queue_epochs[member.guild.id] = queue_epochs.get(member.guild.id, 0) + 1
                await player.stop()
                players.pop(member.guild.id, None)

    bot.add_listener(on_voice_state_update, "on_voice_state_update")

    async def shutdown_music() -> None:
        nonlocal closing
        closing = True
        async def shutdown_guild(guild_id: int) -> None:
            async with guild_lock(guild_id):
                player = players.pop(guild_id, None)
                if player is not None:
                    await player.stop()
        await asyncio.gather(*(shutdown_guild(guild_id) for guild_id in tuple(locks)))

    return shutdown_music
