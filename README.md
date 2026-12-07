# Resonance

A Discord music bot with per-guild local playback and recommendations from
G10BAL's original models. Python 3.12, discord.py and FFmpeg.

## Working functionality

- One independent player and queue per guild, controlled by the session owner.
- Local search and autocomplete, manual priority FIFO, repeated manual requests,
  positional removal, pause/resume, skip, stop and voice diagnostics.
- Independent limits of 25 pending manual occurrences and 3 automatic tracks.
  Automatic selection excludes current, queued and session-removed track IDs.
- Popularity, Content-Based, Collaborative Filtering and Hybrid recommendations
  using the unmodified [original implementations](recommender/).
- Explicit ratings, skip feedback, outcome history, catalogue metadata, favourites,
  onboarding state and generated recommendation lists are **persisted** in SQLite
  (`bot/sqlite_repository.py`) and survive restarts. Queue and player state remain in
  memory. No users, ratings or metadata are fabricated at startup.
- Real embedded artist, genre and tags read with Mutagen when available.
- A non-root Docker image containing the bot, recommendation package, FFmpeg and
  Opus; Compose mounts music read-only at `/music`.

Commands are currently synced only to `DISCORD_GUILD_ID`. Offline guild-isolation
checks do not establish live multi-server command deployment.

## Initial implementations included

- [Initial database schema](database/initial_structure.sql) and
  [schema diagram](database/schema.png), imported unchanged with their original
  Git history, followed by
  [migration 002](database/migrations/002_runtime_persistence.sql) (real algorithm
  identifiers, `playback_events`, onboarding, availability, revision counter).
- [Original UML sources and rendered diagrams](docs/README.md), preserved as a
  baseline. Their dated implementation descriptions precede this integration;
  the team lead remains responsible for updating the diagrams.
- [Compose configuration](compose.yaml); the database lives at
  `/app/data/resonance.db` on the `resonance-data` volume.

## Planned work

SQLCipher encryption and key handling (issue #17), start/end listening-session rows,
retrying undelivered feedback after a crash, and user-facing commands for favourites
and onboarding remain open. The repository already provides `add_favourite`,
`complete_onboarding` and `history`; only the Discord commands are missing.

## Persistence

`bot/database.py` resolves `RESONANCE_DB_PATH` (Docker: `/app/data/resonance.db`;
local default: `./data/resonance.db`, anchored to the repository rather than the
working directory), opens the connection with `foreign_keys=ON`, a busy timeout and WAL
where supported, and applies forward-only migrations, each in one transaction, recorded
in `schema_migrations`. A database newer than the application is refused.

`SQLiteRepository` runs one serialised connection in a worker thread. Every operation is
a single transaction that rolls back on failure, SQL is parameterized, and Discord IDs
are stored only in `users.discord_id`; all other tables and the recommender use the
internal `users.id`/`tracks.id`. The bot opens it in `setup_hook` and closes it in
`close()`.

**SQLCipher seam:** `open_connection(path, connect=..., key_setup=...)` takes a DB-API
`connect` (for example `sqlcipher3.dbapi2.connect`) and a `key_setup` hook that runs
before any other statement. Key policy belongs to issue #17.

Live verification of the new recommendation choices, global command deployment,
persistent experiment/evaluation data and UML updates are still pending. The
existing user-reported live queue test is separate from automated integration tests.

## Local setup and launch

Install Python 3.12, FFmpeg and Opus (`ffmpeg` and `libopus0` on Ubuntu). From the
repository root, create a virtual environment if needed and install dependencies:

```bash
python3.12 -m venv .venv && \
source .venv/bin/activate && \
python -m pip install -r requirements.txt
```

Create `.env` from `.env.example` **only if it does not already exist**. Set
`DISCORD_TOKEN` and numeric `DISCORD_GUILD_ID`; never commit the file or token.
Place audio in `music/`, or set `BOT_MUSIC_DIRECTORY` (alternatively `MUSIC_DIR`).
Discovery uses the configured path, otherwise `/music` if present, otherwise the
repository's `music/`. Supported extensions: mp3, flac, wav, ogg, m4a and opus.

The verified voice pins are `discord.py[voice]==2.7.1` and `davey==0.1.7`.
Do not silently upgrade them: a prior davey upgrade caused inaudible playback.

Run checks and then launch manually with your test server configured:

```bash
source .venv/bin/activate && \
python -m pip check && \
python -m compileall -q bot recommender tests && \
python -m unittest discover -s tests -v && \
git diff --check && \
python -m bot.main
```

The final command starts the real bot; Ctrl+C stops it. The bot needs Connect and
Speak permissions. In a Stage channel, invite it to speak. `/audiostatus` reports
voice state and generated Opus frames; neither a frame count nor `is_playing()`
proves audible Discord delivery. Check client volume/mute and outbound UDP too.

## Commands

| Command | Behavior |
| --- | --- |
| `/ping` | Check connectivity |
| `/play <track>` | Search/add a local track; start a manual session if idle |
| `/search <query>` | List available local matches |
| `/playrandom` | Start/re-enable independent local shuffle playback |
| `/playrecommended [algorithm]` | Start/re-enable the selected recommendation model |
| `/recommend [algorithm]` | Preview up to 3 results without changing the queue |
| `/rate <score>` | Session owner rates the current track 1–5; temporary storage |
| `/queue [page]` | Show sources, positions, owner, counts and algorithm labels |
| `/remove <position>` | Remove only the selected upcoming occurrence |
| `/clearqueue` | Clear upcoming tracks and disable autoplay |
| `/skip` | Skip the current track |
| `/pause`, `/resume` | Pause/resume playback |
| `/stop` | Stop, clear and release ownership; remain in voice |
| `/leave` | Stop and disconnect |
| `/nowplaying` | Show the current track |
| `/audiostatus` | Show playback/voice diagnostics and errors |

Only the owner in the bot's voice channel controls an active session. Other users
can search and inspect it. Owner departure ends the session. Manual requests play
before automatic entries, in request order. Repeats of queued/current tracks are
independent occurrences. The first request for a queued automatic track promotes
it; later requests create new occurrences. Each counts toward the manual limit.

Search is case-insensitive. Exact title, filename or relative-path matches exclude
partial matches. Otherwise search uses partial titles/relative stems or an explicit
extension, avoiding irrelevant matches against a fragment of `.mp3`:
`3` and `3.mp3` select `3.mp3`; `mp3` lists MP3 files; `nonexistent` has no matches.
Matching titles in different folders retain distinct paths. Use autocomplete or an
exact relative path to disambiguate `/play`.

`/play` starts with autoplay off. `/playrandom` enables random mode. Changing an
active random/recommendation mode **or selected recommendation model** requires
`/stop`, including after `/clearqueue`. Manual requests preserve that choice.

## Recommendation selection and fallbacks

Both recommendation commands offer Discord choices **Popularity** (default),
**Content-Based**, **Collaborative Filtering** and **Hybrid**. Previews and playback
announcements identify the requested algorithm, actual algorithm and fallback
reason. Queue entries retain their actual algorithm separately from their source.

- Popularity counts distinct users rating 4/5.
- Content-Based uses actual embedded artist/genre/tags and positive user evidence.
  Untagged or unsupported metadata stays empty; filenames do not create genre tags.
- Collaborative Filtering uses overlapping ratings from real users. Supported
  zero-valued predictions remain collaborative results.
- Hybrid preserves the original model's content/CF union and its own evidence-based
  routing to content, collaborative or popularity results.
- Empty Content-Based/Collaborative results fall back to Popularity. When the
  final popularity pool has no positive counts, the adapter samples randomly from
  the **entire filtered pool** and reports `random` with the reason. Model errors
  are reported as failures rather than disguised as insufficient data.

All models retain personal exclusions for ratings 1/2 and at least two accepted
skips, file availability and current/queued/removed IDs. Stops/errors do not count
as skips. Feedback is shared for the same owner across guilds; players, queues and
providers are independent. Existing queued entries are not reranked after a rating.
File scanning, metadata reading and fitting run off the event loop; revision checks
and queue generations reject stale work.

See [QUEUE_PLAYBACK.md](QUEUE_PLAYBACK.md) for storage/TrackProvider contracts,
lifecycle details and manual recommendation checks, and
[LOCAL_PLAYBACK.md](LOCAL_PLAYBACK.md) for playback notes.

## Docker

Requires Docker Engine and the Compose V2 plugin. Configure an existing `.env`
from the example and create the music directory before starting. `MUSIC_DIRECTORY`
is the host mount path (default `./music`); the container sees `/music`. The app
user needs read/traverse permission on the mounted library. No host audio device
or published port is required.

```bash
mkdir -p music && \
docker compose up --build -d && \
docker compose logs -f bot
```

`docker compose stop` stops playback; `docker compose down` retains the named
volume. Do not remove the data volume if future persistent data must be retained.
The image copies application code, so source/dependency changes require rebuilding.
`.dockerignore` excludes environment files, local music, database data and caches.

The integration image and offline tests can also be checked without Compose and
without supplying a token:

```bash
docker build -t resonance-integration:review . && \
docker run --rm -v "$PWD/tests:/app/tests:ro" resonance-integration:review \
  python -m unittest discover -s tests -v
```

Automated command/voice tests use fake Discord interactions and transport. Audio
fixtures and FFmpeg/Opus encoding are real local checks; no test proves live voice
delivery. The initial SQL test uses a disposable in-memory SQLite connection,
not an application database backend.
