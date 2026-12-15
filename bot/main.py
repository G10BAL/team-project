"""Resonance Discord bot entry point."""

import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

from bot.music import register_music_commands
from bot.sqlite_repository import create_repository

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("DISCORD_GUILD_ID")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing from .env")
if not GUILD_ID or not GUILD_ID.isdecimal():
    raise RuntimeError("DISCORD_GUILD_ID must contain the numeric server ID")


class ResonanceBot(commands.Bot):
    async def setup_hook(self) -> None:
        repository = getattr(self, "repository", None)
        if repository is not None:
            await repository.open()
        guild = discord.Object(id=int(GUILD_ID))
        # Replace the test-guild definitions instead of retaining obsolete commands.
        self.tree.clear_commands(guild=guild)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        print(f"[BOT] Synchronized {len(synced)} slash commands")


    async def close(self) -> None:
        try:
            shutdown = getattr(self, "shutdown_music", None)
            if shutdown is not None:
                await shutdown()
        finally:
            try:
                await super().close()
            finally:
                repository = getattr(self, "repository", None)
                if repository is not None:
                    await repository.close()


bot = ResonanceBot(command_prefix="!", intents=discord.Intents.default())


@bot.event
async def on_ready() -> None:
    print(f"[BOT] Logged in as {bot.user}")


@bot.tree.command(name="ping", description="Check if the bot is online")
async def ping(interaction: discord.Interaction) -> None:
    await interaction.response.send_message("Pong!")


if __name__ == "__main__":
    bot.repository = create_repository()
    bot.shutdown_music = register_music_commands(bot, repository=bot.repository)
    bot.run(TOKEN)
