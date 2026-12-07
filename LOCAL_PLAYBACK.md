# Resonance — local shuffle playback (prototype)

This implementation plays local files in shuffled order; it is **not** a persistent library,
track-ID API, FIFO queue, listening history service, or recommendation integration.
Those planned components are owned by issues #10, #11, #13, and #28.

## Requirements

- Python 3.12
- FFmpeg on PATH
- `pip install -r requirements.txt`
- `.env` with `DISCORD_TOKEN` and `DISCORD_GUILD_ID`
- Audio files placed in `music/`, or set `BOT_MUSIC_DIRECTORY` or `MUSIC_DIR`.
  The existing Docker volume mount exposes host music at `/music`.

IMPORTANT: tested audible voice playback uses `discord.py==2.7.1` and
`davey==0.1.7`. With `davey==0.2.0`, the bot previously appeared to
play but the user heard silence. Do not silently upgrade these dependencies.

## Commands

- `/ping`: test bot connectivity.
- `/playrandom`: join the requester's voice channel and start local shuffle playback.
- `/skip`: play the next random track.
- `/pause`: pause the current track.
- `/resume`: resume the paused track.
- `/stop`: stop playback without disconnecting.
- `/leave`: stop playback and leave voice.
- `/nowplaying`: show the current file name.
- `/audiostatus`: diagnose connection and decoded Opus frame count.

A successful `is_playing()` status or Opus frame count does not itself prove audible
transmission to listeners. Verify audio using a real Discord client.

## Local verification

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m py_compile bot/*.py
python -m bot.main
```

Manual smoke test: `/ping`, `/playrandom`, audible output, `/pause`, `/resume`,
`/skip`, `/nowplaying`, `/stop`, `/playrandom`, `/leave`.

## Current limitations

- No database or recommendation integration.
- No catalogue metadata: display names are derived from file stems.
- No FIFO queue or `/play <track_id>`; these belong to existing issues.
- No listening event persistence or elapsed time attribution.
- Automated tests cover library selection but not live voice I/O.
