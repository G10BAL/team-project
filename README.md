# Resonance

A Discord music bot built with Python, designed for local music playback and personalized recommendations.

## Current Features

- Discord bot initialization
- Slash command registration
- `/ping` command
- Per-guild queues with manual FIFO priority, local shuffle selection and autoplay
- Local `/play` autocomplete and `/search`; repeated manual requests and positional removal
- Session ownership, `/queue`, `/clearqueue`, skip, pause/resume and recovery
- Injectable `TrackProvider` interface for future recommendation integration
- Voice playback diagnostics with `/audiostatus`
- Environment-based configuration

## Requirements

- Python 3.12
- Discord bot token
- FFmpeg installed and available on `PATH`

## Installation

Clone the repository:

```bash
git clone https://github.com/G10BAL/team-project.git
cd team-project
```

Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

## Configuration

Create a local environment file only if `.env` does not already exist:

```bash
cp .env.example .env
```

Set the following variables:

- `DISCORD_TOKEN` — Discord bot token
- `DISCORD_GUILD_ID` — Test Discord server ID

Never commit your `.env` file.

## Running

```bash
python -m bot.main
```

## Commands

| Command | Description |
|---|---|
| `/ping` | Check if the bot is online |
| `/play <track>` | Find/add a local track; start manual playback if idle |
| `/search <query>` | Search the local library |
| `/playrandom` | Start a local shuffle session or re-enable autoplay |
| `/queue [page]` | Show owner, track sources, positions, counts and autoplay |
| `/remove <position>` | Remove an upcoming track |
| `/clearqueue` | Clear upcoming tracks and disable autoplay |
| `/skip` | Skip the current track |
| `/pause` | Pause playback |
| `/resume` | Resume playback |
| `/stop` | Stop playback |
| `/leave` | Disconnect the bot from voice |
| `/nowplaying` | Show the current track |
| `/audiostatus` | Show voice issues, audio packet counts, and the last playback error |

Place audio files in `music/`, or set `BOT_MUSIC_DIRECTORY` to your library path.
The bot needs **Connect** and **Speak** permissions in the voice channel.
In Stage channels, invite the bot to speak before starting playback.

If the bot reports playback but you hear nothing, run `/audiostatus`.
Check for server mute, Stage audience status, and missing Speak permission.
If Opus packet counts increase and no voice issue is detected, check the bot's
user volume and local mute, your Discord output device, and outbound UDP on the
machine running the bot. Encoded packets alone do not confirm audio delivery.

Only the session owner in the bot's voice channel controls active playback.
Other users can inspect it and search the library. Owner departure releases the session.
Manual entries play before automatic entries; limits are 25 pending manual tracks
and 3 automatic tracks. Every manual occurrence counts toward the limit, including
repeated requests for a queued or currently playing track. The first manual request
for an automatic entry promotes it; later requests create separate entries.
`/remove` deletes only the selected position. `/play` starts with autoplay off;
`/playrandom` enables it.
Use an exact relative path or autocomplete to distinguish matching titles.
Queues and playback outcomes are in memory; database and ML integration are pending.
See [QUEUE_PLAYBACK.md](QUEUE_PLAYBACK.md) for the provider contract, lifecycle,
automated verification commands and the manual Discord checklist.

## Development

The project is developed using feature branches and Pull Requests.
