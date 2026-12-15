# Resonance — local playback

Local playback now uses the per-guild FIFO queue and injectable provider described
in [QUEUE_PLAYBACK.md](QUEUE_PLAYBACK.md). The MVP integrates all four original
recommendation models and an encrypted SQLCipher repository for ratings, skips,
completed outcomes and favourites. Active playback state remains transient.

## Requirements

- Python 3.12
- FFmpeg on PATH
- `pip install -r requirements.txt`
- `.env` with `DISCORD_TOKEN`, `DISCORD_GUILD_ID` and `RESONANCE_DB_KEY`
- Audio files placed in `music/`, or set `BOT_MUSIC_DIRECTORY` or `MUSIC_DIR`.
  The existing Docker volume mount exposes host music at `/music`.

IMPORTANT: tested audible voice playback uses `discord.py==2.7.1` and
`davey==0.1.7`. With `davey==0.2.0`, the bot previously appeared to
play but the user heard silence. Do not silently upgrade these dependencies.

## Commands

- `/ping`: test bot connectivity.
- `/play <track>`: enqueue a local file with manual priority; queued/current tracks can be repeated.
- `/search <query>`: list matching local paths.
- `/remove <position>`: remove only that upcoming occurrence, preserving other repetitions.
- `/playrecommended [algorithm]`: start/re-enable a selected model with explicit fallback reporting.
- `/recommend [algorithm]`: preview requested/actual models and up to three results without changing the queue.
- `/rate <score>`: owner rates the current track 1–5; data is stored in SQLCipher.
- `/playrandom`: join the requester's voice channel and start local shuffle playback.
- `/queue [page]`: inspect sources, global positions, counts, owner and autoplay.
- `/clearqueue`: clear upcoming tracks and disable autoplay.
- `/skip`: play the next queued track.
- `/pause`: pause the current track.
- `/resume`: resume the paused track.
- `/stop`: stop playback without disconnecting.
- `/leave`: stop playback and leave voice.
- `/nowplaying`: show the current file name.
- `/audiostatus`: diagnose connection and decoded Opus frame count.
- `/scan`: refresh the persistent catalogue.
- `/profile`, `/history`, `/fav`: private profile, recent outcomes and favourites.

A successful `is_playing()` status or Opus frame count does not itself prove audible
transmission to listeners. Verify audio using a real Discord client.

## Local verification

Use the single verification/startup block and manual server checklist in
[QUEUE_PLAYBACK.md](QUEUE_PLAYBACK.md). Automated voice tests use fake voice/audio;
a separate smoke test reads Opus frames from real FFmpeg. Neither proves audible
Discord delivery. Only the session owner in the bot's voice channel controls an
active session; owner departure releases it. The 25-entry manual limit counts every
occurrence; the 3-entry automatic limit is independent. Automatic selection excludes
current and all queued track IDs even when manual IDs repeat.

## Current limitations

- Full start/end session tracking and crash recovery are not implemented.
- Active random/recommendation mode or selected-model changes require `/stop`.
- Manual search titles are file stems; full scans store embedded titles when available.
  Queue IDs remain relative POSIX paths.
- Queue/player state is in memory and does not survive process restart.
- Slash commands are synced to the configured test guild only.
- The maintainer reported successful manual Discord testing on 2026-12-07.
  The final disconnect outcome correction is covered by an offline regression test;
  automated tests do not establish audible delivery or live multi-server behavior.
- On December 15 the maintainer reported successful single-account live checks of
  Popularity, Hybrid autoplay and fallbacks. Actual content/CF/hybrid model routes
  with two accounts, full live restart and Compose verification remain pending.

Both recommendation commands offer Popularity (default), Content-Based,
Collaborative Filtering and Hybrid. Content metadata is read from real embedded
audio tags through Mutagen. Missing evidence falls back explicitly; feedback is
stored in the encrypted repository. See the fallback rules in README.md and QUEUE_PLAYBACK.md.

Search/autocomplete return only exact title/filename/relative-path matches when
available, otherwise relevant partial matches. `3` and `3.mp3` select 3.mp3; `mp3`
lists MP3 files. Identical titles in different folders require a precise `/play`
selection. A fragment of a file extension does not create unrelated title matches.
