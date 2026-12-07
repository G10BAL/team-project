# Per-guild queue and provider integration

The December 8 demonstration uses local music without SQLite or ML. Each guild has
one `MusicPlayer`, one in-memory `MusicQueue`, its own default `RandomTrackProvider`
and a command lock. `library.py`, the entry point's test-guild deployment and
dependency pins are preserved. Slash commands are still synced only to `DISCORD_GUILD_ID` by `main.py`.

## Commands and ownership

| Command | Behavior |
| --- | --- |
| `/ping` | Check connectivity |
| `/play <track>` | Add/promote a local track to the manual FIFO; start a manual session if idle |
| `/search <query>` | List up to 10 available local matches without joining voice |
| `/playrandom` | Start a session or re-enable autoplay for its owner |
| `/queue [page]` | Show sources, global positions, owner, counts and autoplay; 10 entries per page |
| `/remove <position>` | Remove an upcoming entry using its current global position |
| `/clearqueue` | Clear upcoming tracks and disable autoplay; keep the current track |
| `/skip` | Skip the current track, including a paused track |
| `/pause`, `/resume` | Pause or resume the current track |
| `/stop` | Stop playback, clear the queue and release ownership; stay in voice |
| `/leave` | Stop playback and disconnect |
| `/nowplaying` | Show the current track |
| `/audiostatus` | Show connection, frame count, queue and error diagnostics |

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

Autocomplete returns at most 25 choices with a two-second response budget and a
shared five-second discovery cache. Discovery runs off the event loop. `/search`
and `/play` refresh that catalogue; `/play` also checks the file after voice
connection, before enqueueing. Very long paths use a stable hashed autocomplete
selector to fit Discord's 100-character value limit; the actual queue track ID
remains the complete relative path. Long displayed paths are abbreviated with `…`.

An idle `/play` starts a manual-only session with autoplay off. In an existing
session it preserves the current autoplay setting and never interrupts current
audio. `/playrandom` can enable automatic selection in a manual session. A track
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

class TrackProvider(Protocol):
    async def get_tracks(self, discord_user_id: int, limit: int,
                         exclude_track_ids: set[str]) -> list[Track]: ...
```

Inject with `MusicPlayer(voice, text_channel, owner_id, provider=adapter)`.
Return at most `limit` unique, non-excluded tracks; preserve the supplied exclusions.
Use `track_id='rock/song.mp3'` for queue identity and an integer `database_id` only
for storage identity. Map the Discord owner ID to an internal user ID inside the
future adapter. Run blocking DB/model work off the asyncio loop, cooperate with
cancellation and keep requests bounded. Cancelling an await does not kill its
underlying disk/model thread; obsolete results must have no playback side effects.
`source` describes how a track entered playback, independently of `algorithm`.
The local provider sets `source='random', algorithm='random'`, with DB fields unset.
A future ML provider must set `source='recommendation'` and keep its actual algorithm
in `algorithm`; it shares the three-track automatic quota with random selection.
Automatic provider batches cannot inject manual entries. Manual promotion changes
only `source`, preserving integer IDs and algorithm/list metadata. None of these
labels or queue edits write to SQLite or alter recommendation scoring.

## Playback outcomes and integration boundary

`PlaybackOutcome(discord_user_id, track, status, listened_seconds)` is recorded as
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
For the December 14 MVP, add explicit session start/end hooks and a DB adapter;
do not poll this field or count `stopped`/`error` as skips. No SQLite/ML code,
feedback commands, catalogue DB synchronization or scoring changes are included.

## Verification and manual server test

Local automated tests import the installed discord.py. Voice and command tests
use fake voice/audio and mocked interactions; the FFmpeg smoke test encodes a
temporary WAV into real Opus frames without a Discord connection. No test imports
`bot.main`, reads `.env`, or uses the real token. The maintainer reported successful
manual Discord testing on 2026-12-07; individual checklist results were not recorded
separately. Automated voice/HTTP tests remain distinct from that manual report.
Final review added a disconnect-finalization regression: a completed audio callback
cannot mark a track finished if voice disconnected before its outcome was recorded.
This final status-only correction was verified offline. The startup sync
regression compiles only the actual client/ping definitions from `main.py` (without
executing its environment-loading code) and intercepts the HTTP bulk replacement.
It checks that obsolete local guild definitions are absent from the sync payload,
which contains the current 14 commands, while other guild definitions are preserved.
At startup, `setup_hook` clears local definitions for `DISCORD_GUILD_ID`, copies the
current global definitions there and bulk-syncs that authoritative set. Obsolete
remote guild commands are removed by this sync; only the configured guild is synced.

Run the following yourself from the repository root with the existing `.env`
and local audio files in place. The final command starts the real bot; Ctrl+C
stops it. No configuration is overwritten.

```bash
source .venv/bin/activate && \
python -m pip check && \
python -m compileall -q bot tests && \
python -m unittest discover -s tests -v && \
python -m bot.main
```

1. In the configured test guild, check that all 14 slash commands appear. Run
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
