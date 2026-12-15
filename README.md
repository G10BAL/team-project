# Resonance

A Discord music bot with per-guild local playback and recommendations from
G10BAL's original models. Python 3.12, discord.py and FFmpeg.

Start with [setup](#local-setup-and-launch), then follow the
[two-user live demo checklist](docs/demo.md). For offline model comparison, see
[experiments and dataset instructions](experiments/README.md).

## MVP — 15 December 2026

The MVP integrates Discord playback, all four original recommendation models,
SQLCipher persistence and the offline evaluation. See [verification](#verification-status)
for the distinction between completed checks and remaining live acceptance tests.

## Working functionality

- One independent player and queue per guild, controlled by the session owner.
- Local search and autocomplete, manual priority FIFO, repeated manual requests,
  positional removal, pause/resume, skip, stop and voice diagnostics.
- Independent limits of 25 pending manual occurrences and 3 automatic tracks.
  Automatic selection excludes current, queued and session-removed track IDs.
- Popularity, Content-Based, Collaborative Filtering and Hybrid recommendations
  using the unmodified [original implementations](recommender/).
- Persistent user/track IDs, ratings, skip feedback, completed playback outcomes,
  favourites and recommendation lists in SQLCipher. Player/queue state remains in memory.
- `/scan`, `/profile`, `/history` and `/fav` (private profile/history/favourite responses).
- Full catalogue scans read real title, artist, album, genre, tags and duration with
  Mutagen and calculate SHA-256 when possible. Missing metadata is not invented.
- A non-root Docker image containing the bot, recommendation package, FFmpeg and
  Opus; Compose mounts music read-only at `/music`.

Commands are currently synced only to `DISCORD_GUILD_ID`. Offline guild-isolation
checks do not establish live multi-server command deployment.

## Initial implementations included

- [Initial database schema](database/initial_structure.sql) and
  [schema diagram](database/schema.png), imported unchanged with their original
  Git history, followed by migrations
  [002](database/migrations/002_runtime_persistence.sql) (real algorithm identifiers,
  `playback_events`, onboarding, availability, revision counter) and
  [003](database/migrations/003_catalogue_fields.sql) (album and SHA-256 file hash).
  `bot/main.py` opens the encrypted repository at startup, shares it across guilds,
  and drains players before closing it on normal shutdown.
- [Original UML sources and rendered diagrams](docs/README.md) are retained as
  historical baseline diagrams, not an up-to-date MVP architecture specification.
- [Compose configuration](compose.yaml) mounts a persistent `resonance-data` volume
  at `/app/data`.

## Remaining work / limitations

- Onboarding UI and its model preference integration, and dimension reduction are deferred.
- Completed outcomes are recorded, not a full start/end session lifecycle; hard crashes
  and failed feedback deliveries may lose an in-flight outcome. Durable retry is not implemented.
- Manual search uses file stems/relative paths; tagged titles are stored by full catalogue scans.
- Global command deployment, updated UML, CI and full two-account live verification remain open.
- A Docker image test run passed; live Compose startup and restart on a persistent volume
  still need confirmation. See the [demo checklist](docs/demo.md).

## Local setup and launch

On a clean second PC, obtain the same project revision and your own local audio
library; neither `.env` nor music is included in the repository. Stop the bot on
the first PC before using the same token on the second. Use either this native
setup or [Docker](#docker), not both at once.

Install Python 3.12, FFmpeg and Opus (`ffmpeg` and `libopus0` on Ubuntu). From the
repository root, create a virtual environment if needed and install dependencies:

```bash
python3.12 -m venv .venv && \
source .venv/bin/activate && \
python -m pip install -r requirements.txt
```

Create `.env` from `.env.example` **only if it does not already exist**. Set
`DISCORD_TOKEN`, numeric `DISCORD_GUILD_ID` and a private `RESONANCE_DB_KEY`.
For a new database, generate a strong random key (e.g. `openssl rand -hex 32`)
locally and store it in `.env`; do not share it. Never regenerate the key for an
existing database. Keep a secure backup of the key; never commit `.env`.
Optional `RESONANCE_DB_PATH` overrides the repository-local `data/resonance.db`.
Create a Discord application/bot in the Developer Portal, obtain its bot token,
and install it into your test server with the `bot` and `applications.commands`
scopes. Enable Developer Mode in Discord to copy the server ID. Allow View Channel,
Send Messages, Connect and Speak in the demo channels; users must be allowed to
use application commands. No privileged intent is enabled by the application.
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
RESONANCE_REQUIRE_SQLCIPHER=1 python -m unittest discover -s tests -v && \
git diff --check && \
python -m bot.main
```

The final command starts the real bot; Ctrl+C stops it. The bot needs Connect and
Speak permissions. In a Stage channel, invite it to speak. `/audiostatus` reports
voice state and generated Opus frames; neither a frame count nor `is_playing()`
proves audible Discord delivery. Check client volume/mute and outbound UDP too.
Confirm the startup log reports slash-command synchronization and login, then run
`/ping` in the configured server. Missing commands: check the server ID, bot
installation/scopes and startup errors; commands are not globally synced.

## Persistence

`bot/database.py` resolves `RESONANCE_DB_PATH` (Docker: `/app/data/resonance.db`;
local default: `./data/resonance.db`, anchored to the repository rather than the
working directory), opens the connection with `foreign_keys=ON`, a busy timeout and WAL
where supported, and applies forward-only migrations, each in one transaction, recorded
in `schema_migrations`. A database newer than the application is refused.

`SQLiteRepository` runs one serialised connection in a worker thread. Every operation is
a single transaction that rolls back on failure, SQL is parameterized, and Discord IDs
are stored only in `users.discord_id` (TEXT; `int` in Python); all other tables and the
recommender use the internal `users.id`/`tracks.id`. `Track.track_id` stays the relative
path, while `Track.database_id` and `CatalogueTrack.internal_id` are the numeric
`tracks.id`. `event_id` makes outcome delivery idempotent; statuses are `finished`,
`skipped`, `stopped`, `error` and only `skipped` increases the skip count. Algorithm
names are `popularity`, `content_based`, `collaborative`, `hybrid` and `random`.

### Encryption (SQLCipher, issue #17)

`create_repository()` in `bot/sqlite_repository.py` returns a `SQLiteRepository` configured
from `RESONANCE_DB_PATH` and `RESONANCE_DB_KEY`, using the `sqlcipher3` driver through the
existing `connect`/`key_setup` parameters of `open_connection()`. It opens nothing itself;
`await repository.open()` and `close()` work as before.

Startup fails with an error and **never falls back to plain SQLite** when:
- `RESONANCE_DB_KEY` is missing or blank (`DatabaseConfigurationError`, raised by `create_repository()`);
- the `sqlcipher3` driver is not installed, or the driver is not SQLCipher (`DatabaseConfigurationError`);
- the key is wrong, or the file is a plaintext SQLite database (`DatabaseKeyError`, raised by `open()`).

The key is never logged or included in error messages. Keep it only in the local `.env`
(ignored by Git) and back it up; a lost key cannot be recovered. A pre-existing plaintext
database is refused, not converted. `SQLiteRepository(path)` without a key still exists for
tests; production wiring in `bot/main.py` uses `create_repository()`.

`sqlcipher3-binary==0.6.0` in `requirements.txt` supplies the `sqlcipher3` module
for the verified Linux/Python 3.12 environment. The required-driver test flag is
`RESONANCE_REQUIRE_SQLCIPHER=1`.

## Restart and backup limits

Ratings, catalogue IDs, completed outcomes, favourites and recommendation lists
are stored in the encrypted database. A normal restart retains them when the same
file and key are used; the active queue and playback session start empty.
Before a planned restart, run `/stop` and wait for confirmation, then stop the
process. To back up data, stop all writers and securely copy the database directory
(or the Docker data volume), including any remaining SQLite sidecars; keep the
key securely and separately. No automated backup/restore procedure is provided.
Do not use `docker compose down -v` if the data must be retained. Verify persistence
with the [restart checklist](docs/demo.md#restart-check).

## Commands

| Command | Behavior |
| --- | --- |
| `/ping` | Check connectivity |
| `/play <track>` | Search/add a local track; start a manual session if idle |
| `/search <query>` | List available local matches |
| `/playrandom` | Start/re-enable independent local shuffle playback |
| `/playrecommended [algorithm]` | Start/re-enable the selected recommendation model |
| `/recommend [algorithm]` | Preview up to 3 results without changing the queue |
| `/rate <score>` | Session owner rates the current track 1–5; persistent storage |
| `/scan` | Refresh the persistent catalogue and report changes |
| `/profile` | Private summary of your ratings, skips and favourites |
| `/history` | Your latest 10 completed playback outcomes |
| `/fav [action] [track]` | Add/remove a local track or list up to 10 of your favourites |
| `/queue [page]` | Show sources, positions, owner, counts and algorithm labels |
| `/remove <position>` | Remove only the selected upcoming occurrence |
| `/clearqueue` | Clear upcoming tracks and disable autoplay |
| `/skip` | Skip the current track |
| `/pause`, `/resume` | Pause/resume playback |
| `/stop` | Stop, clear and release ownership; remain in voice |
| `/leave` | Stop and disconnect |
| `/nowplaying` | Show the current track |
| `/audiostatus` | Show playback/voice diagnostics and errors |

Only the owner in the bot's voice channel controls an active session, rates tracks
or previews recommendations. Other users can search and inspect the queue/current
track. Use `/stop` before another user starts their session. Owner departure ends
the session. Manual requests play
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

## Offline model comparison

From the repository root with dependencies installed:

```bash
python -m recommender.evaluate --dataset experiments/synthetic.csv --output experiments/experiments_report.csv --seed 42
```

See [experiments/README.md](experiments/README.md) for dataset format, split,
metrics and limitations. This is an offline comparison, not a live Discord test
or an export of live bot feedback.

## Docker

Requires Docker Engine and the Compose V2 plugin. Configure an existing `.env`
from the example (including `RESONANCE_DB_KEY`) and create the music directory before starting. `MUSIC_DIRECTORY`
is the host mount path (default `./music`); the container sees `/music`. The app
user needs read/traverse permission on the mounted library. No host audio device
or published port is required.

```bash
mkdir -p music && \
docker compose up --build -d && \
docker compose logs -f bot
```

`docker compose stop` stops playback; `docker compose down` retains the named
volume. Do not remove the data volume if persistent data must be retained.
For Docker, leave `RESONANCE_DB_PATH` unset in `.env` or use `/app/data/resonance.db`;
never point it at a transient container directory.
The image copies application code, so source/dependency changes require rebuilding.
`.dockerignore` excludes environment files, local music, database data and caches.

The integration image and offline tests can also be checked without Compose and
without supplying a token:

```bash
docker build -t resonance-integration:review . && \
docker run --rm -e RESONANCE_REQUIRE_SQLCIPHER=1 \
  -v "$PWD/tests:/app/tests:ro" resonance-integration:review \
  python -m unittest discover -s tests -v
```

## Verification status

Maintainer-reported checks on integration commit `04c64a4` (15 December 2026):

| Check | Result |
| --- | --- |
| Local full test suite, real SQLCipher required | 255 passed, 11.515 s |
| Docker image full test suite, real SQLCipher required | 255 passed, 15.260 s |
| Live single-account Discord smoke test | Playback controls, catalogue scan/search, rating, profile, history, favourite add/list, Popularity, Hybrid autoplay and honest fallbacks observed |
| Repository close/reopen and real encryption | Automated tests passed |
| Live process restart and persistence | Not independently confirmed |
| Live Compose startup/volume restart | Pending |
| Two-account live model demo with actual content/CF/hybrid evidence | Pending |

Automated command/voice tests use fake Discord interactions and transport. Real
FFmpeg/Opus encoding and encrypted repository tests do not establish audible live
voice delivery. Documentation-only updates do not alter the tested code.
