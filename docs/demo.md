# Two-user live demo

Use the [root setup guide](../README.md#local-setup-and-launch) on the demo PC.
This checklist is a rehearsal procedure, not evidence that live tests have passed.
The MVP uses an encrypted SQLCipher repository. Use a separate, fresh demo database
and keep its key unchanged throughout this checklist; never delete existing user data.

## Prepare

- [ ] Use two real Discord accounts, Alice and Bob, in the configured test guild
  and the same ordinary voice channel. Run only one bot process.
- [ ] Confirm `/ping`, audible playback and channel permissions on this PC.
  Keep `/audiostatus` and process logs available. Generated frames do not prove
  that listeners hear audio.
- [ ] Use a small, isolated library of six valid, reasonably long audio files.
  The names below are placeholders: substitute exact relative paths from
  `/search` or autocomplete. Keep names unique.

| File | Embedded genre | Alice's rating | Bob's rating |
| --- | --- | --- | --- |
| `01-rock.mp3` | Rock | 5 | 4 |
| `02-rock.mp3` | Rock | 4 | 5 |
| `03-rock.mp3` | Rock | unrated | 5 |
| `04-jazz.mp3` | Jazz | 1 | 4 |
| `05-skip.mp3` | Rock | unrated; skip twice later | unrated |
| `06-untagged.mp3` | none | unrated | unrated |

Set real embedded genre tags with an audio tag editor; filenames and folders
do not supply genre. Leave artist/tags empty or use distinct artists so shared
genre is the intended content evidence. Untagged audio supplies no content
evidence. Full catalogue scans read embedded metadata; manual search still uses file stems
and relative paths.

Run `/scan` before seeding. `/stop` retains persistent feedback. The owner alone can rate the current track;
two listeners cannot both rate it in one owner's session.

## 1. Cold start and playback

- [ ] Start with a new demo database and no ratings. Alice joins voice and runs
  `/recommend` for each choice: Popularity, Content-Based, Collaborative Filtering,
  Hybrid. Save each response: requested choice, actual algorithm and explanation.
  With this nonempty unrated library, expect actual `random` after exclusions;
  Content-Based/Collaborative/Hybrid also explain their missing evidence.
  Random order is not reproducible and is not personalized evidence.
- [ ] Alice runs `/play 01-rock.mp3`, confirms audible output, then `/pause`,
  `/resume`, `/nowplaying`. Add `02-rock.mp3`; inspect `/queue` and `/skip`.
  Bob checks `/queue`, then tries `/rate 5` and `/skip`: both must be denied
  while Alice owns the session. Alice runs `/stop`.

## 2. Seed two real profiles

For each rating below, the named user runs `/play <file>`, waits for
`/nowplaying` to show that file, runs `/rate <score>` and saves the confirmation,
then `/stop`. Do not use `/skip` to move between these seed tracks.

1. Alice: `01-rock.mp3` → 5; `02-rock.mp3` → 4; `04-jazz.mp3` → 1.
2. Bob: `01-rock.mp3` → 4; `02-rock.mp3` → 5; `03-rock.mp3` → 5;
   `04-jazz.mp3` → 4.

This gives kNN two common Rock scores and a third Rock track (`03-rock.mp3`)
rated only by Bob. Similarity stays positive even with their shared Jazz
disagreement (Alice 1, Bob 4); using Bob 5 there would cancel the positive dot
product and remove this neighbour. One common track, or two neutral 3/5 scores,
is not sufficient evidence for this implementation.

## 3. Compare all four models

With playback stopped and no queued exclusions, Alice runs `/recommend` once
per model. Bob repeats only after Alice has stopped any playback session.
Previews are ephemeral: capture them from each account.

| Choice | Evidence to inspect |
| --- | --- |
| Popularity | Actual `popularity`; counts distinct users' 4/5 ratings. Alice's personal 1/5 excludes jazz. |
| Content-Based | Actual `content_based`; positive Rock ratings and embedded metadata support Rock matches. Untagged file must not create content evidence. |
| Collaborative Filtering | Actual `collaborative`; Alice can receive Bob's `03-rock.mp3` using the two shared ratings, not merely a popularity fallback. |
| Hybrid | Actual `hybrid` when both content and collaborative candidates exist; inspect the equal-weight explanation. Missing component evidence must be labeled as a fallback instead. |

- [ ] Record differences between Alice and Bob, especially Alice's jazz exclusion.
  Positive ratings are not automatically hidden; familiar tracks may appear again.
  Do not promise completely different lists or a fixed ordering for every model.
- [ ] For each model, Alice runs `/playrecommended` with that choice, checks
  audible playback, the announcement's requested/actual algorithm and `/queue`
  source/algorithm labels, then `/stop` before the next model.
  A preview does not enqueue its results. Active mode/model changes require
  `/stop`; `/clearqueue` alone does not permit a different model.
- [ ] Capture fallback explanations rather than describing every requested choice
  as the algorithm that actually ran. An empty eligible pool can return no tracks.

## 4. Exclusions and feedback

- [ ] Alice manually plays `05-skip.mp3`, waits until current, then `/skip`.
  Wait for completion, `/stop`, then repeat in a fresh session. These must be two
  distinct accepted skips, not two rapid requests for one occurrence.
- [ ] After `/stop`, repeat all four previews as Alice. `05-skip.mp3` (two skips)
  and `04-jazz.mp3` (1/5) must be absent. Manual `/play` remains allowed for a
  personally rejected track; this does not remove its automatic exclusion.
- [ ] Start recommended playback. Confirm current and queued tracks are absent
  from a preview. Remove one upcoming entry with `/remove <position>` and confirm
  it does not return through autoplay in that session. `/clearqueue` keeps the
  current audio but disables autoplay; `/stop` ends the session.

Existing automatic entries are not reranked after new feedback. Judge personal
exclusions on a new preview/refill after feedback completes, not an old queue.
Stops and playback errors do not count as skips.

## Restart check

1. Save screenshots of both accounts' ratings, exclusions, recommendation labels,
   `/profile`, `/history`, `/fav action:list` and queue. Record the revision and runtime;
   never capture the token or encryption key.
2. Run `/stop` and wait for confirmation. Stop the Python process with Ctrl+C and
   restart with `python -m bot.main`, or use `docker compose stop` followed by
   `docker compose up -d` for the container. Use the same DB path and key.
3. Repeat `/profile`, `/history`, `/fav action:list`, `/scan` and `/recommend`.
   Verify the stored data and exclusions remain and the queue starts empty.
   A repeated scan of unchanged files should report zero changes.
4. Check private responses from both accounts and record pass/fail/not run. The
   Docker volume restart is a separate check from the local process restart.

Real-driver automated tests cover encrypted storage, wrong/missing keys and repository
close/reopen. They do not replace this live restart procedure. Full start/end session
recovery and durable crash retry are not part of this implementation.

## Evidence and limits

- [ ] Mark every check pass/fail/not run; retain each account's private responses,
  audible playback observations, fallback labels and relevant sanitized logs.
- [ ] Run the [offline comparison](../experiments/README.md) separately. Its CSV
  measures offline models on the supplied dataset, not live audio, durable storage
  or generalization from this tiny hand-seeded demo.
- [ ] Report live checks still not run. Automated tests use mocked Discord
  interactions/transport; they do not prove audible delivery, global command
  deployment, second-PC success or multi-server voice behavior.
