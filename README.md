# Resonance

A Discord music bot with local playback and a temporary, in-memory popularity recommendation demo.
Ratings, skip counts and listening history are lost when the application restarts.
SQLite/SQLCipher persistence is not integrated yet.

## Current Features

- Discord bot initialization
- Slash command registration
- `/ping` command
- Per-guild queues with manual FIFO priority, local shuffle selection and autoplay
- Local `/play` autocomplete and `/search`; repeated manual requests and positional removal
- Session ownership, `/queue`, `/clearqueue`, skip, pause/resume and recovery
- Popularity recommendations using the existing `PopularityRecommender`, with truthful random cold-start fallback
- Shared in-memory catalogue/feedback repository behind an async storage interface
- `/rate`, `/recommend` previews and explicit `/playrecommended` playback mode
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
| `/playrandom` | Start/re-enable independent local random playback |
| `/playrecommended` | Start/re-enable popularity recommendations with filtered cold-start fallback |
| `/rate <score>` | Rate the current track 1–5 as the session owner; temporary storage |
| `/recommend` | Preview up to 3 recommendations, algorithm and explanation; queue unchanged |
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
Changing an active automatic mode requires `/stop` first. Manual requests preserve
the session's configured mode; a manual-only `/play` session starts with random
mode configured and autoplay off. `/recommend` requires voice membership and the
session owner during active playback; it can also preview before a session starts.

Popularity counts distinct users rating 4/5. If no eligible candidate has positive
ratings, fallback samples randomly from the same filtered candidate pool and is
labelled `random`. Recommendation requests exclude current/queued/removed IDs,
unreadable/missing files, the requesting user's ratings 1/2 and tracks they skipped
at least twice. `/playrandom` retains its independent local shuffle behavior.
Only explicit accepted skips count; stopped/error outcomes are not negative ratings.
Feedback is shared across guilds for the same owner, while players/providers/queues
remain independent. The demo starts empty and never invents users, ratings or tags.

**All ratings, skip counts and event history are temporary and reset on restart.**
The adapter fits and ranks off the asyncio loop using the existing ML implementation.
The async `DataRepository` interface and snapshot/ID requirements for a future
SQLite/SQLCipher backend are documented in QUEUE_PLAYBACK.md.
See [QUEUE_PLAYBACK.md](QUEUE_PLAYBACK.md) for the provider contract, lifecycle,
automated verification commands and the manual Discord checklist.

## Development

The project is developed using feature branches and Pull Requests.

## Recommendation demo

Use at least two readable local audio files. In the configured test guild, join
voice and run `/recommend` before adding ratings: results should identify `random`.
Play a real file with `/play`, rate it with `/rate 5`, stop, then run `/recommend`
and `/playrecommended` to see actual popularity ordering. Update its rating to 1
and verify that it is excluded for that user. Two accepted skips of another track
also exclude it from later recommendation requests. `/stop` is required before
switching to `/playrandom`. Restart the process to demonstrate the feedback reset.

Automated tests cover all bot and ML modules with fake voice/HTTP plus local FFmpeg
encoding. Live testing reported for the earlier queue build does not verify these
new recommendation commands; run the expanded manual checklist before the demo.
