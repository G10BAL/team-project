"""Offline train-only evaluation of the four raw recommenders."""

import argparse
import csv
from itertools import combinations
from math import sqrt
from pathlib import Path
from time import perf_counter

from . import (
    CollaborativeRecommender,
    ContentBasedRecommender,
    HybridRecommender,
    PopularityRecommender,
)
from .dataset import load_dataset, split_dataset
from .training import TrainingSnapshot, positive_id


FIELDS = (
    "algorithm", "scenario", "seed", "k", "users", "precision_at_k",
    "recall_at_k", "diversity", "execution_time_ms", "fit_time_ms",
    "fallback_users", "empty_users",
)


def metrics(
    ranked: list[int], relevant: set[int], genres: dict[int, str], k: int,
) -> tuple[float, float, float]:
    """Precision/recall at k and binary-genre mean pairwise cosine distance."""
    if type(k) is not int or k <= 0:
        raise ValueError("k must be a positive integer")
    if not isinstance(ranked, list) or any(not positive_id(tid) for tid in ranked):
        raise ValueError("ranked must be a list of positive track ids")
    if len(set(ranked)) != len(ranked):
        raise ValueError("ranked track ids must be unique")
    if not isinstance(relevant, set) or any(not positive_id(tid) for tid in relevant):
        raise ValueError("relevant must be a set of positive track ids")
    if not isinstance(genres, dict):
        raise ValueError("genres must be a dictionary of track ids to genre strings")

    top = ranked[:k]
    hits = len(set(top) & relevant)
    genre_sets = []
    for tid in top:
        genre = genres.get(tid)
        if genre is None:
            continue
        if not isinstance(genre, str):
            raise ValueError("genre must be a string or None")
        tokens = {part.strip().casefold() for part in genre.split("|") if part.strip()}
        if tokens:
            genre_sets.append(tokens)
    distances = [
        max(0.0, 1 - len(left & right) / sqrt(len(left) * len(right)))
        for left, right in combinations(genre_sets, 2)
    ]
    return (
        hits / k,
        hits / len(relevant) if relevant else 0.0,
        sum(distances) / len(distances) if distances else 0.0,
    )


def evaluate(
    tracks: list[dict], interactions: list[dict], seed: int = 42,
    ks: tuple[int, ...] = (3, 5, 10),
) -> list[dict]:
    """Macro-average over test users with held-out ratings of 4 or 5.

    All catalogue metadata is available, including for cold items. Only feedback
    is held out. Timing covers one max-k request per user, not fit or metrics;
    its mean and actual fallback/empty counts are shared across that user's ks.
    """
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if (
        not isinstance(ks, tuple) or not ks
        or any(type(k) is not int or k <= 0 for k in ks)
        or len(set(ks)) != len(ks)
    ):
        raise ValueError("ks must be a nonempty tuple of unique positive integers")
    snapshot = TrainingSnapshot(tracks, interactions)
    genres = {}
    for track in tracks:
        genre = track.get("genre")
        if genre is not None and not isinstance(genre, str):
            raise ValueError("genre must be a string or None")
        if genre is not None:
            genres[track["id"]] = genre
    if any(row["track_id"] not in snapshot.tracks for row in interactions):
        raise ValueError("interaction track_id must reference a supplied track")

    rows = []
    max_k = max(ks)
    for scenario in ("normal", "cold_user", "cold_item"):
        train, test = split_dataset(interactions, scenario, seed)
        seen: dict[int, set[int]] = {}
        relevant: dict[int, set[int]] = {}
        for row in train:
            seen.setdefault(row["user_id"], set()).add(row["track_id"])
        for row in test:
            if row["score"] in (4, 5):
                relevant.setdefault(row["user_id"], set()).add(row["track_id"])
        users = len(relevant)
        for model_class in (
            PopularityRecommender, ContentBasedRecommender,
            CollaborativeRecommender, HybridRecommender,
        ):
            model = model_class()
            started = perf_counter()
            model.fit(tracks, train)
            fit_time_ms = (perf_counter() - started) * 1000
            totals = {k: [0.0, 0.0, 0.0] for k in ks}
            elapsed = 0.0
            fallback_users = empty_users = 0
            for user_id in sorted(relevant):
                excluded = seen.get(user_id, set())
                started = perf_counter()
                results = model.recommend(
                    user_id, k=max_k, exclude_track_ids=excluded,
                )
                elapsed += (perf_counter() - started) * 1000
                empty_users += not results
                fallback_users += any(r.algorithm_used != model.name for r in results)
                ranked = [result.track_id for result in results]
                for k in ks:
                    values = metrics(ranked, relevant[user_id], genres, k)
                    for index, value in enumerate(values):
                        totals[k][index] += value
            for k in ks:
                precision, recall, diversity = (
                    value / users if users else 0.0 for value in totals[k]
                )
                rows.append(dict(zip(FIELDS, (
                    model.name, scenario, seed, k, users,
                    precision, recall, diversity,
                    elapsed / users if users else 0.0, fit_time_ms,
                    fallback_users, empty_users,
                ))))
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    """Write the fixed report schema, including a header for an empty report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("experiments/synthetic.csv"))
    parser.add_argument(
        "--output", type=Path, default=Path("experiments/experiments_report.csv"),
    )
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    try:
        if args.output.exists() and args.dataset.samefile(args.output):
            parser.error("output must be different from the input dataset")
        tracks, interactions = load_dataset(args.dataset)
        write_csv(evaluate(tracks, interactions, seed=args.seed), args.output)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
