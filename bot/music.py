"""Discord slash commands for local shuffle playback."""

import asyncio
import logging
import shutil

import discord
from discord import app_commands
from discord.ext import commands

from bot.library import find_tracks, music_directory
from bot.player import ShufflePlayer

LOG = logging.getLogger(__name__)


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


def register_music_commands(bot: commands.Bot) -> None:
    players: dict[int, ShufflePlayer] = {}
    locks: dict[int, asyncio.Lock] = {}

    async def same_channel_voice(
        interaction: discord.Interaction,
    ) -> discord.VoiceClient | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return None
        voice = interaction.guild.voice_client
        channel = interaction.user.voice.channel if interaction.user.voice else None
        if not voice or not voice.is_connected() or channel != voice.channel:
            await interaction.response.send_message(
                "Join the bot's voice channel first.", ephemeral=True)
            return None
        return voice

    @bot.tree.command(name="playrandom", description="Play local music in shuffle order")
    @app_commands.guild_only()
    async def playrandom(interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        user_channel = interaction.user.voice.channel if interaction.user.voice else None
        if not isinstance(user_channel, (discord.VoiceChannel, discord.StageChannel)):
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return
        member = interaction.guild.me
        if member is None:
            await interaction.response.send_message("Could not check bot permissions.", ephemeral=True)
            return
        permissions = user_channel.permissions_for(member)
        if not permissions.connect or not permissions.speak:
            await interaction.response.send_message(
                "The bot needs Connect and Speak permissions.", ephemeral=True)
            return
        if not shutil.which("ffmpeg"):
            await interaction.response.send_message("FFmpeg is missing on the bot host.", ephemeral=True)
            return
        tracks = find_tracks()
        if not tracks:
            await interaction.response.send_message(
                f"No audio files found in `{music_directory()}`.", ephemeral=True)
            return

        await interaction.response.defer()
        guild_id = interaction.guild.id
        async with locks.setdefault(guild_id, asyncio.Lock()):
            voice = interaction.guild.voice_client
            if voice and voice.is_connected():
                if voice.channel != user_channel:
                    await interaction.followup.send(
                        "Bot is already in another voice channel.", ephemeral=True)
                    return
            else:
                try:
                    voice = await user_channel.connect(
                        timeout=20, reconnect=True, self_mute=False, self_deaf=False)
                except (discord.ClientException, OSError, asyncio.TimeoutError):
                    LOG.exception("Could not connect to voice")
                    await interaction.followup.send("Voice connection failed.", ephemeral=True)
                    return
            issue = voice_issue(voice)
            if issue:
                await interaction.followup.send(f"⚠️ {issue}", ephemeral=True)
                return
            previous = players.get(guild_id)
            if previous and (previous.active or (previous.task and not previous.task.done())):
                await interaction.followup.send("Music is already playing.", ephemeral=True)
                return
            player = ShufflePlayer(voice, interaction.channel)
            players[guild_id] = player
            player.start()
        await interaction.followup.send(
            f"▶️ Shuffle playback started. **{len(tracks)}** local tracks available.")

    @bot.tree.command(name="skip", description="Skip to the next random track")
    @app_commands.guild_only()
    async def skip(interaction: discord.Interaction) -> None:
        voice = await same_channel_voice(interaction)
        if voice is None:
            return
        player = players.get(interaction.guild.id)
        if not player or not player.skip():
            await interaction.response.send_message("Nothing to skip.", ephemeral=True)
            return
        await interaction.response.send_message("⏭️ Skipped.")

    @bot.tree.command(name="pause", description="Pause playback")
    @app_commands.guild_only()
    async def pause(interaction: discord.Interaction) -> None:
        voice = await same_channel_voice(interaction)
        if voice is None:
            return
        player = players.get(interaction.guild.id)
        if not player or not player.pause():
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)
            return
        await interaction.response.send_message("⏸️ Paused.")

    @bot.tree.command(name="resume", description="Resume a paused track")
    @app_commands.guild_only()
    async def resume(interaction: discord.Interaction) -> None:
        voice = await same_channel_voice(interaction)
        if voice is None:
            return
        player = players.get(interaction.guild.id)
        if not player or not player.resume():
            await interaction.response.send_message("Playback is not paused.", ephemeral=True)
            return
        await interaction.response.send_message("▶️ Resumed.")

    @bot.tree.command(name="stop", description="Stop playback, stay in voice")
    @app_commands.guild_only()
    async def stop(interaction: discord.Interaction) -> None:
        voice = await same_channel_voice(interaction)
        if voice is None:
            return
        await interaction.response.defer()
        async with locks.setdefault(interaction.guild.id, asyncio.Lock()):
            player = players.pop(interaction.guild.id, None)
            if player:
                await player.stop()
        await interaction.followup.send("⏹️ Playback stopped.")

    @bot.tree.command(name="leave", description="Stop playback and disconnect")
    @app_commands.guild_only()
    async def leave(interaction: discord.Interaction) -> None:
        voice = await same_channel_voice(interaction)
        if voice is None:
            return
        await interaction.response.defer()
        async with locks.setdefault(interaction.guild.id, asyncio.Lock()):
            player = players.pop(interaction.guild.id, None)
            if player:
                await player.stop()
            await voice.disconnect(force=True)
        await interaction.followup.send("👋 Disconnected from voice.")

    @bot.tree.command(name="nowplaying", description="Show the current local track")
    @app_commands.guild_only()
    async def nowplaying(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        player = players.get(interaction.guild.id)
        if player and player.active and player.current:
            name = discord.utils.escape_markdown(player.current.stem)
            await interaction.response.send_message(f"🎵 Now playing: **{name}**")
        else:
            await interaction.response.send_message("Nothing is playing.")

    @bot.tree.command(name="audiostatus", description="Show playback diagnostics")
    @app_commands.guild_only()
    async def audiostatus(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        voice = interaction.guild.voice_client
        player = players.get(interaction.guild.id)
        lines = [
            f"discord.py: {discord.__version__}",
            f"FFmpeg available: {shutil.which('ffmpeg') is not None}",
            f"Library tracks: {len(find_tracks())}",
            f"Voice connected: {bool(voice and voice.is_connected())}",
        ]
        if voice:
            lines.extend([
                f"Channel: {voice.channel}",
                f"Playing: {voice.is_playing()}, paused: {voice.is_paused()}",
                f"Voice issue: {voice_issue(voice) or 'none detected'}",
            ])
        if player:
            if player.source is not None:
                lines.append(f"Opus frames read: {player.source.frames_read}")
            if player.last_error:
                lines.append(f"Last playback error: {player.last_error}")
        lines.append("Reading Opus frames does not prove delivery to Discord listeners.")
        await interaction.response.send_message(
            "\n".join(lines)[:1900], ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
