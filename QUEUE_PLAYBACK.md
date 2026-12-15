# Per-guild queue and provider integration

The December 15 MVP uses local music, four original recommendation models and a
shared SQLCipher repository. Each guild has one `MusicPlayer`, one in-memory
`MusicQueue`, its own provider and command lock. Catalogue data, ratings, skip
counts and completed outcomes survive a normal restart with the same database/key;
active queues and playback sessions do not. Commands are synced only to
`DISCORD_GUILD_ID`.

## Commands and ownership

| Command | Behavior |
| --- | --- |
| `/ping` | Check connectivity |
| `/play <track>` | Add/promote a local track to the manual FIFO; start a manual session if idle |
| `/search <query>` | List up to 10 available local matches without joining voice |
| `/playrandom` | Start/re-enable independent local random playback |
| `/playrecommended [algorithm]` | Start/re-enable the selected recommendation provider |
| `/rate <score>` | Owner rates current track 1–5 in encrypted persistent storage |
| `/recommend [algorithm]` | Show up to 3 personal results, requested/actual algorithm and fallback explanation without changing the queue |
| `/queue [page]` | Show sources, global positions, owner, counts and autoplay; 10 entries per page |
| `/remove <position>` | Remove an upcoming entry using its current global position |
| `/clearqueue` | Clear upcoming tracks and disable autoplay; keep the current track |
| `/skip` | Skip the current track, including a paused track |
| `/pause`, `/resume` | Pause or resume the current track |
| `/stop` | Stop playback, clear the queue and release ownership; stay in voice |
| `/leave` | Stop playback and disconnect |
| `/nowplaying` | Show the current track |
| `/audiostatus` | Show connection, frame count, queue and error diagnostics |
| `/scan` | Refresh the persistent catalogue |
| `/profile` | Private rating, skip and favourite counts |
| `/history` | Private recent completed playback outcomes |
| `/fav [action] [track]` | Add/remove/list personal favourites |

Only the session owner in the bot's voice channel can change an active session.
Other users can inspect it. Once the session ends, another user in that channel
can start a new one. Owner departure or a bot move/disconnect stops the session
and clears its queue. Other listeners' departures do not affect playback.
Voice events check current state under the guild lock so delayed events cannot
stop a replacement session. No history is attributed to other listeners.

## Manual selection and search

`/play` accepts an autocomplete selection, a full relative POSIX path, an exact
case-insensitive title/filename, or an unambiguous substring. An exact relative
path takes precedence; duplicate titles and other ambiguous input show candidate
paths and require the user to select one. Paths outside the discovered library
cannot be opened through a query. Missing/unreadable tracks are rejected.

Search and autocomplete restrict results to exact case-insensitive title, filename
or relative-path matches when any exist. Otherwise they use partial titles/relative
stems or an explicit extension. A digit inside an extension is not a partial title:
with 1.mp3 through 4.mp3, `3` and `3.mp3` return only 3.mp3, `mp3` returns all four,
and `nonexistent` returns no matches. Equal titles in different folders retain
separate relative paths.

Autocomplete returns at most 25 choices with a two-second response budget and a
shared five-second discovery cache. Discovery runs off the event loop. `/search`
and `/play` refresh that catalogue; `/play` also checks the file after voice
connection, before enqueueing. Very long paths use a stable hashed autocomplete
selector to fit Discord's 100-character value limit; the actual queue track ID
remains the complete relative path. Long displayed paths are abbreviated with `…`.

An idle `/play` starts a manual-only session with autoplay off. In an existing
session it preserves the current autoplay setting and never interrupts current
audio. A new manual session has random mode configured and autoplay off;
`/playrandom` can enable that mode. Switching between active random and recommendation
modes or changing the selected recommendation model requires `/stop`, including
when autoplay is disabled. A manual addition
preserves the current mode and provider. A track
already waiting as random/recommendation is promoted to the end of the manual
FIFO, retaining its database/recommendation metadata. Every later manual request
creates a separate occurrence, including requests for currently playing or already
queued tracks. Repetitions retain their own FIFO positions and each counts toward
the 25-entry manual limit. Current audio is never interrupted by adding a repeat.

## Queue lifecycle

- One deque with a manual prefix and automatic suffix. Separate guilds share no
  queues/providers. Additions preserve FIFO within each group. Manual occurrences
  may share a relative POSIX track ID; automatic track IDs remain unique and cannot
  duplicate any current or pending track.
- A deque position identifies an upcoming occurrence. `Track.track_id` identifies
  the composition, not the queue entry. `MusicQueue.ids()` is a set only for
  automatic membership exclusions, while length/counts/removal use occurrences.
  Playback creates a separate source, completion Future and outcome per occurrence.
- Independent limits: **25 upcoming manual tracks** and **3 upcoming automatic
  tracks** (random and recommendation combined). The current track is excluded
  from these limits, so the pending queue can contain 28 entries.
- Refill based only on the automatic count when it falls to one or fewer, including
  after removal. A manual backlog does not consume automatic capacity. The initial
  automatic batch also supplies the first current track, leaving two automatic
  entries when at least three files exist. A refill appends to the automatic suffix.
- `/remove` uses 1-based positions across all upcoming entries and all pages,
  excluding current audio. Only the selected occurrence is removed; other repeats
  and their order remain intact. Invalid positions leave the queue unchanged.
  Positions refer to the current queue when the command executes under the guild
  lock; natural completion and earlier commands may have advanced them.
- Explicitly removed IDs are excluded from automatic selection for the rest of
  that session, including late fills. A later explicit `/play` can restore one.
  This exclusion is in memory only; it is not a rating, skip or ML preference.
- Exclude current and queued IDs both when requesting and when committing a batch.
  A generation check rejects results from cancelled/obsolete fills, even if a
  provider ignores cancellation and returns late.
- `/clearqueue` invalidates an in-flight fill. Immediate `/playrandom` can request a
  fresh fill without starting a second playback worker. Both manual and automatic
  pending tracks are cleared. A pending manual search is also invalidated by
  clear/stop/leave or owner/bot departure, so it cannot later recreate that queue.
- An empty catalogue ends playback; a small catalogue yields a shorter queue.
  A single file may repeat after completion; the player does not poll an empty
  provider in a busy loop while that file plays.
- Discovery and source creation run in worker threads. A cancelled source creation
  has a cleanup callback; successful `voice.play` transfers cleanup to discord.py.
  Cleanup also closes FFmpeg stdout, which discord.py 2.7.1 can leave open after EOF.
- A provider exception or cooperative 15-second timeout disables autoplay and
  reports the failure. Already queued tracks drain; `/playrandom` retries.
- A deleted/unreadable file or FFmpeg/audio failure is an `error`, then playback
  tries the next track. Three consecutive playback errors end the session.
- The audio callback uses `loop.call_soon_threadsafe` and a separate Future for
  each track. Late callbacks cannot complete a later track. Disconnect is also
  checked during audio playback and while waiting for selection.
- A manual insertion wakes a worker awaiting a slow provider and can play without
  waiting for that automatic batch. A finishing worker is joined before a new
  session starts, including when a terminal announcement is still awaiting HTTP.

## Provider contract

`Track` and `MusicQueue` are in `bot/queue.py`. The provider method is unchanged; `source` is appended with a backward-compatible default:

```python
@dataclass(frozen=True)
class Track:
    track_id: str
    path: Path
    title: str
    database_id: int | None = None
    algorithm: str | None = None
    recommendation_list_id: int | None = None
    source: Literal["manual", "random", "recommendation"] = "random"
    requested_algorithm: str | None = None
    fallback_reason: str | None = None

class TrackProvider(Protocol):
    async def get_tracks(self, discord_user_id: int, limit: int,
                         exclude_track_ids: set[str]) -> list[Track]: ...
```

Inject with `MusicPlayer(voice, text_channel, owner_id, provider=adapter)`.
Return at most `limit` unique, non-excluded tracks; preserve the supplied exclusions.
Use `track_id='rock/song.mp3'` for queue identity and an integer `database_id` only
for storage identity. Map the Discord owner ID to an internal user ID inside the
repository. Run blocking DB/model work off the asyncio loop, cooperate with
cancellation and keep requests bounded. Cancelling an await does not kill its
underlying disk/model thread; obsolete results must have no playback side effects.
`source` describes how a track entered playback, independently of `algorithm`.
The local provider sets `source='random', algorithm='random'`, with DB fields unset.
`RecommendationTrackProvider` sets `source='recommendation'` and the model's actual
`algorithm` for ranked results, or honest random labels on cold start. Its optional
`requested_algorithm` and `fallback_reason` fields preserve the user's selection
and the reason for any fallback, separately from the actual result. Future providers must
also preserve the actual algorithm; all automatic sources share the three-track quota.
Automatic provider batches cannot inject manual entries. Manual promotion changes
only `source`, preserving integer IDs and algorithm/list metadata. None of these
labels or queue edits write to SQLite or alter recommendation scoring.

## Playback outcomes and integration boundary

`PlaybackOutcome(discord_user_id, track, status, listened_seconds, event_id=...)` is recorded as
`MusicPlayer.last_outcome` and logged for each selected track:

| Status | Meaning |
| --- | --- |
| `finished` | Natural completion with generated Opus frames |
| `skipped` | Accepted explicit skip, including before the first frame |
| `stopped` | Stop, leave, task cancellation, owner departure or disconnect |
| `error` | Missing file, source/play startup failure, audio callback error or zero frames |

Provider failures before a track is selected have no track playback outcome.
Repeated skip requests for the same pending completion are rejected. Only the
owner's Discord ID is recorded. `listened_seconds = frames_read * 0.02` estimates
host-generated audio, excludes paused time, and does not prove listener receipt.
Interruption takes precedence over zero-frame detection. On cancellation the frame
count is a snapshot while the audio thread is stopping.

`last_outcome` is not a persistence/event API and cannot recover all prior events.
The optional async `on_outcome` callback receives each occurrence directly; no
polling is used. Each event has a fresh `event_id`, and the repository deduplicates
retries by that ID while counting distinct repetitions separately. Callback work
is shielded during worker cancellation, and `/stop` drains in-flight feedback.
Delivery failures/timeouts (five seconds) are logged without rewriting the playback
status; durable retry remains unimplemented. Natural
completion waits for feedback before continuing, so the next refill sees new skips.
Full start/end session persistence and crash recovery remain deferred.

## Verification and manual server test

Local automated tests import the installed discord.py. Voice and command tests
use fake voice/audio and mocked interactions; the FFmpeg smoke test encodes a
temporary WAV into real Opus frames without a Discord connection. Automated startup tests do not require a real Discord token. The maintainer reported successful
manual Discord testing on 2026-12-07; individual checklist results were not recorded
separately. Automated voice/HTTP tests remain distinct from that manual report.
Final review added a disconnect-finalization regression: a completed audio callback
cannot mark a track finished if voice disconnected before its outcome was recorded.
On December 15 the maintainer reported 255 passing tests locally and in Docker,
plus a single-account live command smoke test. The complete two-account model demo
and live Compose restart remain pending.
Current automated tests cover both the existing bot and the merged ML test suite. The startup sync
regression compiles only the actual client/ping definitions from `main.py` (without
executing its environment-loading code) and intercepts the HTTP bulk replacement.
It checks that obsolete local guild definitions are absent from the sync payload,
which contains the current 21 commands, while other guild definitions are preserved.
At startup, `setup_hook` clears local definitions for `DISCORD_GUILD_ID`, copies the
current global definitions there and bulk-syncs that authoritative set. Obsolete
remote guild commands are removed by this sync; only the configured guild is synced.

Run the following yourself from the repository root with the existing `.env`
and local audio files in place. The final command starts the real bot; Ctrl+C
stops it. No configuration is overwritten.

```bash
source .venv/bin/activate && \
python -m pip check && \
python -m compileall -q bot recommender tests && \
RESONANCE_REQUIRE_SQLCIPHER=1 python -m unittest discover -s tests -v && \
python -m bot.main
```

1. In the configured test guild, check that all 21 slash commands appear. Run
   `/ping`, join voice, `/playrandom`, and verify audible output with a real client.
2. Run `/search` and select `/play` autocomplete results. Verify a fresh manual
   session plays only those requests. Duplicate titles must require a precise
   choice/path; missing tracks must be rejected. Add the same track repeatedly,
   including the current one, and verify separate numbered occurrences. Delete one
   repetition and verify the others remain and play in FIFO order.
   During random playback, add two manual tracks and check they follow the current
   audio before automatic entries, in request order. Promote an automatic entry
   using `/play` and verify its first request promotes it without an extra copy;
   subsequent requests must append independent `[manual]` occurrences.
3. Run `/queue`; verify sources, counts, pagination and natural/skip advance.
   Try `/remove` with valid and invalid positions, including repeated track IDs.
   Verify a removed track does not return through autoplay in that session. Fill
   the manual queue to 25 using repeated requests and confirm automatic capacity
   remains independently 3, with no automatic duplicates of current/pending tracks.
   Try a quick repeated skip, `/pause`, and `/resume`.
4. Run `/clearqueue`: current audio continues, queue stays empty, autoplay is off.
   Immediately run `/playrandom`: autoplay resumes with a single playback worker.
   Repeat clear and let the current track end; playback must then stop.
5. From another account in the same channel, inspect `/queue` and `/nowplaying`;
   control commands must be denied. The owner outside that channel cannot control.
6. Have the owner leave or change voice channels: playback must stop. A remaining listener in the bot's
   channel can start a new session. Another listener leaving must not stop music.
7. Run `/stop`, `/playrandom`, `/leave`, then reconnect. Disconnect the bot or change its voice channel
   during playback and verify that a fresh session can start without stale audio.
8. Check empty, one-file and two-file catalogues, a queued file removed before its
   turn, and an invalid audio file using a disposable test music directory.
   Use `/audiostatus` for failures; three consecutive audio errors must stop playback.

Automated guild separation tests do not imply global command deployment. Test
multi-server voice behavior separately when multi-server registration is added.

## Recommendation provider and persistent storage

`RecommendationTrackProvider` in `bot/recommendation_provider.py` implements the
unchanged TrackProvider method. It refreshes the real file catalogue, maps Discord
IDs to internal numeric users and relative queue IDs to internal numeric tracks,
and fits/recommends using G10BAL's unmodified `PopularityRecommender`,
`ContentBasedRecommender`, `CollaborativeRecommender` or `HybridRecommender`.
`algorithm` is optional in `/recommend` and `/playrecommended`; Discord choices are
Popularity (default), Content-Based, Collaborative Filtering and Hybrid.

Manual search titles remain file stems; full scans store embedded titles when available.
Artist, genre, album and tags come only from real
embedded metadata read by Mutagen, with no inference from paths or fabricated
values. Reads are off-loop, cached by file size/mtime and protected against
overlapping late disk workers. Missing/corrupt tags supply no content evidence. Missing/unreadable tracks remain in the repository as unavailable
so their IDs and prior feedback are retained if the files return.

All scanning, file checks, fitting and ranking run off the event loop. Repository
snapshots are immutable and revisioned. If data changes while fitting, the provider
recomputes before returning; a whole request has a 15-second deadline. Per-request
model instances isolate cancelled late computations. Current, pending and explicitly
removed IDs are converted to model IDs before selection and rechecked by the player
when a refill commits. Existing queued tracks are not retroactively reranked after
a rating; the next refill uses current feedback. Manual requests remain explicit
user choices even when automatic selection would reject that track.

All models filter unavailable tracks, personal ratings 1/2 and personal
skip_count >= 2. Popularity counts distinct users rating 4/5. Empty Content-Based
or Collaborative results fall back to the original Popularity model. Hybrid keeps
its own original routing (combined, content-only, CF-only or popularity). A supported
zero-valued CF prediction is still a CF result. Only a final popularity pool with
no positive counts triggers random selection from the **entire** eligible pool,
never only the first three IDs. This uses `algorithm='random', source='random'`;
other results retain the model's actual algorithm and `source='recommendation'`.
Previews and now-playing announcements show requested/actual algorithms and the
fallback reason; `/queue` shows requested and per-track actual labels. Model
errors are reported as errors rather than disguised as cold start. A small/empty
pool yields fewer/zero results. `/recommend` never adds/reorders/removes queue entries.

The persistent repository supplies stable integer database IDs and saves generated
recommendation lists when possible. The in-memory test adapter has no durable IDs.

### Async repository contract

`register_music_commands(bot, repository=...)` accepts a shared `DataRepository`
implementation. Production `bot/main.py` supplies the encrypted repository via
`create_repository()`; omitting it creates an in-memory adapter for tests.
Each guild receives a separate provider sharing the repository.
The storage protocol is in `bot/repository.py`:

| Method | Required behavior for SQLite/SQLCipher |
| --- | --- |
| `sync_catalogue(tracks, *, metadata=None)` | Upsert relative IDs/paths/titles and optional real AudioMetadata by relative ID; keep stable IDs and mark absent files unavailable without deleting history |
| `get_or_create_user(discord_user_id)` | Map real Discord snowflake to a stable positive internal ID; store the snowflake losslessly (e.g. TEXT) |
| `snapshot()` | Consistent `RepositorySnapshot(revision, tracks, interactions)` with immutable catalogue entries and one aggregate per internal user/track |
| `revision()` | Monotonic version updated atomically with catalogue/feedback changes, so stale model results can be detected |
| `save_rating(discord_user_id, track, score)` | Validate integer 1–5 and upsert the explicit score, preserving skip counts; do not generate default ratings |
| `record_outcome(outcome)` | Idempotent transaction keyed by event_id; record every occurrence, count only skipped, preserve finished/stopped/error separately |
| `save_recommendation_list(...)` | Persist requested/actual algorithm and ranked tracks |

Catalogue entries carry `internal_id`, a Track, `is_available` and immutable
`AudioMetadata(artist, genre, tags)` with optional strings. Omitted metadata preserves
existing values; an explicit scan with empty tags clears obsolete content evidence. Interaction rows
carry internal `user_id`, internal `track_id`, nullable `score` and nonnegative
`skip_count`. Unrated skipped tracks must be included. Database operations must not
block asyncio; use parameterized SQL, transactions and foreign keys with agreed
migrations. Persist outcome UUIDs for idempotency, explicitly handle stopped/error
statuses and interrupted sessions, and keep encryption keys outside repository data.
The initial schema and migrations 002/003 are applied by the SQLCipher repository.
The original schema diagram remains a historical baseline. The production database
uses `RESONANCE_DB_PATH` and `RESONANCE_DB_KEY`, without plaintext fallback.
`InMemoryRepository.outcomes()` is a test/debug history accessor, not a polling API.

### Manual recommendation checks

1. With a fresh demo database and no feedback, `/recommend` should show up to three `random`
   results with a cold-start explanation. No playback/connection/queue changes occur.
2. `/play` a known file A, `/rate 5`, `/stop`, `/recommend`: A should lead popularity
   ranking (when it is eligible), with an actual positive-rater explanation.
   `/playrecommended` should start it using the recommendation provider.
3. While recommendation playback is active, `/playrandom` must request `/stop`.
   Repeating `/playrecommended` or using it after `/clearqueue` re-enables the same
   provider/worker. Manual repetitions and 25 manual + 3 automatic caps must remain.
4. Play A manually and change its score to 1 or 2. After stopping, recommendations
   must omit A for that user; another real user can have different exclusions.
5. Queue file B twice manually and a different file next. Skip B once, wait for the
   next occurrence to start, then skip B again. Future recommended fills must omit
   B for that user. Stopping/leaving or an FFmpeg error must not count as a skip.
6. Use another real account to provide an actual positive rating and verify shared
   popularity with separate personal exclusions. Only the controlling owner can
   rate/control an active session, in the same voice channel. Test a second guild
   separately if command deployment is expanded beyond the configured test guild.
7. Rename/remove a local file and verify fresh recommendations exclude it. Empty,
   one-file and fully filtered pools must show fewer/no results without fake data.
8. Restart the application with the same database and key: ratings, skips and
   history should remain, while active queue state resets.

9. Repeat `/recommend` with all four algorithm choices. Untagged files and sparse
   feedback should show explicit fallbacks rather than invented metadata. With
   tagged similar tracks and a positive owner rating, Content-Based should use real
   content evidence. Collaborative needs overlapping ratings from real accounts;
   Hybrid should report its actual model or fallback route. Do not seed fake users.
10. Start `/playrecommended` with each algorithm after `/stop`; confirm the requested
    label and per-track actual/fallback announcements. During an active session,
    changing the algorithm must request `/stop`. Manual repeats, ownership,
    exclusions and clear/re-enable behavior must remain intact.
