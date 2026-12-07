"""Resonance Discord bot entry point."""

import os

import discord
from discord.ext import commands
from dotenv import load_dotenv

from bot.music import register_music_commands

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("DISCORD_GUILD_ID")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing from .env")
if not GUILD_ID or not GUILD_ID.isdecimal():
    raise RuntimeError("DISCORD_GUILD_ID must contain the numeric server ID")


class ResonanceBot(commands.Bot):
    async def setup_hook(self) -> None:
        guild = discord.Object(id=int(GUILD_ID))
        # Replace the test-guild definitions instead of retaining obsolete commands.
        self.tree.clear_commands(guild=guild)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        print(f"[BOT] Synchronized {len(synced)} slash commands")


bot = ResonanceBot(command_prefix="!", intents=discord.Intents.default())


@bot.event
async def on_ready() -> None:
    print(f"[BOT] Logged in as {bot.user}")


@bot.tree.command(name="ping", description="Check if the bot is online")
async def ping(interaction: discord.Interaction) -> None:
    await interaction.response.send_message("Pong!")


register_music_commands(bot)

if __name__ == "__main__":
    bot.run(TOKEN)
