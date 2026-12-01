# Resonance

A Discord music bot built with Python, designed for local music playback and personalized recommendations.

## Current Features

- Discord bot initialization
- Slash command registration
- `/ping` command
- Local music playback with `/playrandom`, `/skip`, `/stop`, and `/leave`
- Voice playback diagnostics with `/audiostatus`
- Environment-based configuration

## Requirements

- Python 3.10+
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

Create a local environment file:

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
| `/playrandom` | Join your voice channel and play files from the local library |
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

## Development

The project is developed using feature branches and Pull Requests.
