# Resonance: offline comparison

**At K=5 on the Last.fm artist sample, TF-IDF had the highest precision
(7.01%), while Hybrid had slightly higher recall (5.70% versus 5.62%) and
more varied recommendations.** With no ratings for a new artist, TF-IDF was
much better at finding it. With no history for a new user, Hybrid fell back
to Popularity for all 28 evaluated users. This is one seeded experiment, not
proof that any model wins on the team's local music library.

## Reproduce from the project root

Use the [Python setup](../README.md#local-setup-and-launch). No Discord login,
database or music directory is required. The commands below use a fresh temporary
directory so that the published measurements are not overwritten.

```bash
run=$(mktemp -d)
python -m recommender.evaluate --dataset experiments/synthetic.csv --output "$run/synthetic.csv" --seed 42
curl -fLSs https://files.grouplens.org/datasets/hetrec2011/hetrec2011-lastfm-2k.zip -o "$run/lastfm.zip"
python -m recommender.prepare_lastfm "$run/lastfm.zip" "$run/ratings.csv"
python -m recommender.evaluate --dataset "$run/ratings.csv" --output "$run/lastfm_report.csv" --seed 42
```

`prepare_lastfm` checks the archive SHA-256 and creates a new file, never
replacing one. The evaluator writes or replaces its report. In the non-root
container use `python -m recommender.evaluate --output /tmp/report.csv`.
For graphs only, run `python scripts/plot_evaluation.py` with Matplotlib
installed; it renders the two CSVs in this directory. No plotting library
is needed by the bot or evaluator.

Reference run: Python 3.12.13, scikit-learn 1.9.1, NumPy 2.5.5, SciPy 1.18.1.
All 72 result rows reproduced on a second run except the two timing fields.

## Inputs and provenance

- [Synthetic tracks](synthetic.csv): hand-built, 12 users, 15 tracks, 72 ratings.
  Useful for checking behavior, not an estimate of audience preferences.
  SHA-256 `b7ce95c4c42fd0741246945a991925360fa14305c748c5b4623f7d78eadb7373`.
- [Last.fm](https://www.last.fm/) via [HetRec 2011](https://grouplens.org/datasets/hetrec-2011/),
  `hetrec2011-lastfm-2k` v1.0, May 2011, **non-commercial use** per the archive
  readme. Credit: Cantador, Brusilovsky and Kuflik, HetRec 2011, RecSys.
  The original data and individual histories are not redistributed here.
  Prepared CSV SHA-256 `059f1d18b3b9dcce944d489981a6134d3031c7f83804193aca24879630e781d7`.

Last.fm records **artist listens, not explicit track ratings**. We sample 150
users from sorted user IDs with `Random(42)`, reindex them, and retain all
7,235 observed user–artist pairs across 3,361 artists. One artist is one item.
The fixed proxy is 3 for fewer than 100 plays, 4 for 100–499 and 5 for 500+.
These thresholds were not fitted to the test set. Low counts do not imply
dislike; the proxy supplies no negative ratings, which limits kNN's ability
to distinguish opposite tastes. Absolute counts also favor heavy listeners.

As a genre proxy we take up to three most frequent community tags per artist
(ties by tag ID), **excluding every sampled user's tag assignments**.
2,794 artists have tags. Artist and free-text fields stay blank. Community
tags need not be literal genres. There are no reliable item exposure times:
this is a random holdout, not chronological forecasting.

For your own data use UTF-8 `user_id,track_id,score,genre,artist,tags`, one
row per pair, positive pseudonymous integer IDs, 1–5 scores and consistent
metadata per item. Separate genres with `|`. All supplied items are available.
Never use Discord IDs; evaluate team and participant cohorts separately if
collected. Neither benchmark includes onboarding or skip histories.

## Protocol

| Scenario | Held out | Synthetic train/test | Last.fm train/test |
|---|---|---:|---:|
| Normal | Items per user | 60 / 12 | 5,789 / 1,446 |
| Cold user | All interactions of sampled users | 60 / 12 | 5,763 / 1,472 |
| Cold item | All interactions of sampled items | 56 / 16 | 5,703 / 1,532 |

Sample from sorted IDs with seed 42, without inspecting scores. Hold out
`floor(n/5)` entities, at least one for groups of two or more; singletons stay
in training. Cold scenarios split entities, so row proportions vary. All models
see the same full catalog metadata, including cold items, and **only training
feedback**. Rank the full catalog minus each user's training-seen items.
Test dislikes never filter candidates. Test positives are scores 4–5.

Compare these [offline implementations](../recommender/) directly:

1. **Popularity:** distinct positive raters per item. Simple reference without
   a personal profile; ties break by ascending item ID.
2. **Content:** cosine against the mean TF-IDF vector of liked items, using
   field-prefixed genre, artist and tag tokens. Can score unseen tagged items.
3. **User kNN:** up to five positive cosine neighbors on ratings centered at
   3, requiring two common items. Normalize the similarity-weighted predicted
   rating with `(rating - 1) / 4`. No evidence means no prediction.
4. **Hybrid:** `0.5 × kNN + 0.5 × content` across the full candidate union,
   missing scores zero. Use the supported component alone if the other has
   no results, or Popularity when neither has results. No tuning on test data.

Macro-average over users with at least one held-out positive. For K = 3, 5, 10:
precision = hits / K (even for short lists); recall = hits / held-out positives.
Diversity is the mean pairwise cosine distance of binary genre sets, normalized
for case and whitespace. Ignore pairs missing genre information. No valid pairs,
empty results or no evaluable users yield zero; check `users` and `empty_users`
before interpreting zeros. Unknown preferences are not confirmed negatives.

`execution_time_ms` is the mean wall time of one top-10 request per evaluated
user; K=3 and 5 reuse its prefix. `fit_time_ms` is measured separately once per
model and scenario. These are local observations excluding I/O, metric calculation
and Discord. `fallback_users` counts users served by another algorithm.
The Discord adapter's extra popularity/random routing is deliberately excluded.

## Results

[Last.fm CSV, all K](lastfm_report.csv) · Normal scenario, 134 eligible users:

| Model | Precision@5 | Recall@5 | Diversity@5 | Request ms | Fallback / empty |
|---|---:|---:|---:|---:|---:|
| Popularity | 0.0612 | 0.0438 | 0.6973 | 0.135 | 0 / 0 |
| TF-IDF | **0.0701** | 0.0562 | 0.2191 | 6.685 | 0 / 0 |
| User kNN | 0.0239 | 0.0169 | **0.7736** | 0.653 | 0 / 3 |
| Hybrid | 0.0672 | **0.0570** | 0.4094 | 11.441 | 3 / 0 |

![Last.fm: metrics and request time by model and scenario](lastfm_report.png)

**Cold items (135 users):** TF-IDF precision@5 was 0.0904, Hybrid 0.0015,
Popularity and kNN zero. With no ratings for new items, the hybrid gives them
only half of their content score while familiar candidates can score in both
components. Investigate this weighting on a separate validation split before
changing it. **Cold users (28 users):** TF-IDF and kNN returned empty lists;
Hybrid matched Popularity (0.1786 precision@5). Do not compare this value
directly with normal precision: whole profiles are held out, not just 20%.

[Synthetic CSV, all K](experiments_report.csv) · On the tiny normal split
(11 users), TF-IDF and Hybrid each retrieved 8 of 11 held-out positives at
K=5, versus 6 for kNN and 2 for Popularity. Only two new users and eight
cold-item profiles were evaluable. The synthetic and artist samples should
not be pooled or presented as a live user trial.

![Synthetic tracks: metrics and request time by model and scenario](experiments_report.png)
