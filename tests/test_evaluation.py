import csv
from collections import Counter
from contextlib import redirect_stderr
from io import StringIO
from copy import deepcopy
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import recommender.dataset as dataset
import recommender.evaluate as evaluation
from recommender import (
    CollaborativeRecommender, ContentBasedRecommender, HybridRecommender,
    PopularityRecommender,
)


MODELS = (
    PopularityRecommender, ContentBasedRecommender,
    CollaborativeRecommender, HybridRecommender,
)
SCENARIOS = ("normal", "cold_user", "cold_item")
CSV_FIELDS = [
    "algorithm", "scenario", "seed", "k", "users", "precision_at_k",
    "recall_at_k", "diversity", "execution_time_ms", "fit_time_ms",
    "fallback_users", "empty_users",
]


def rating(user, track, score, skips=0):
    return dict(user_id=user, track_id=track, score=score, skip_count=skips)


class MetricTests(unittest.TestCase):
    def test_precision_uses_requested_k_and_recall_uses_all_relevant(self):
        precision, recall, diversity = evaluation.metrics(
            [1, 2, 3, 4], {1, 3, 9}, {}, 3,
        )
        self.assertAlmostEqual(precision, 2 / 3)
        self.assertAlmostEqual(recall, 2 / 3)
        self.assertEqual(diversity, 0)
        self.assertEqual(evaluation.metrics([1], {1, 2}, {}, 5), (.2, .5, 0))

    def test_diversity_is_mean_binary_genre_cosine_distance_not_jaccard(self):
        genres = {1: " Rock | POP |rock ", 2: "pop", 3: "Jazz", 4: "rock|pop"}
        # Distances: 1-1/sqrt(2), 1, 1. The fourth item is outside top K.
        _, _, diversity = evaluation.metrics([1, 2, 3, 4], set(), genres, 3)
        self.assertAlmostEqual(diversity, (3 - 1 / sqrt(2)) / 3)
        self.assertAlmostEqual(evaluation.metrics([1, 4], set(), genres, 2)[2], 0)
        self.assertAlmostEqual(
            evaluation.metrics([1, 2], set(), {1: "STRAßE", 2: "strasse"}, 2)[2],
            0,
        )

    def test_missing_genres_do_not_dilute_valid_pairs(self):
        genres = {1: "rock", 2: "jazz", 3: "", 4: " | "}
        self.assertEqual(
            evaluation.metrics([1, 2, 3, 4, 5], set(), genres, 5),
            (0, 0, 1),
        )
        for ranked in ([], [1], [1, 3, 4, 5]):
            with self.subTest(ranked=ranked):
                self.assertEqual(evaluation.metrics(ranked, set(), genres, 5), (0, 0, 0))


class DatasetSplitTests(unittest.TestCase):
    def test_splits_are_reproducible_lossless_and_do_not_mutate_input(self):
        interactions = [
            dict(rating(user, track, 1 + track % 5), source=f"{user}:{track}")
            for user in range(1, 6) for track in range(1, 11)
        ]
        original = deepcopy(interactions)
        all_rows = Counter(tuple(sorted(row.items())) for row in original)
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario):
                train, test = dataset.split_dataset(interactions, scenario, 42)
                self.assertEqual(
                    (train, test), dataset.split_dataset(interactions, scenario, 42),
                )
                self.assertEqual(interactions, original)
                self.assertTrue(train)
                self.assertTrue(test)
                self.assertEqual(
                    Counter(tuple(sorted(row.items())) for row in train + test),
                    all_rows,
                )
                if scenario == "normal":
                    self.assertEqual(Counter(row["user_id"] for row in train),
                                     dict.fromkeys(range(1, 6), 8))
                    self.assertEqual(Counter(row["user_id"] for row in test),
                                     dict.fromkeys(range(1, 6), 2))
                else:
                    key = "user_id" if scenario == "cold_user" else "track_id"
                    self.assertTrue(
                        {row[key] for row in train}.isdisjoint(row[key] for row in test),
                    )

    def test_empty_split_is_safe(self):
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario):
                self.assertEqual(dataset.split_dataset([], scenario, 42), ([], []))


class EvaluationTests(unittest.TestCase):
    def test_cli_cannot_overwrite_its_input(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ratings.csv"
            original = "user_id,track_id,score,genre,artist,tags\n1,1,5,rock,,\n"
            path.write_text(original, encoding="utf-8")
            args = ["evaluate", "--dataset", str(path), "--output", str(path)]
            with patch("sys.argv", args), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                evaluation.main()
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_fixed_split_training_only_seen_exclusions_and_macro_average(self):
        tracks = [
            dict(id=tid, is_available=True, genre="rock", artist="Artist",
                 tags="guitar", title=f"Track {tid}")
            for tid in range(1, 9)
        ]
        train = [
            rating(1, 1, 5), rating(1, 2, 3), rating(2, 1, 5),
            *[rating(99, tid, 5) for tid in (3, 4, 5, 6)],
        ]
        test = [
            rating(1, 3, 1, 9), rating(1, 4, 4), rating(1, 5, 5),
            rating(2, 4, 3), rating(2, 5, 4), rating(2, 6, 5),
            rating(3, 7, 3),  # No relevant held-out item: not an evaluated user.
        ]
        interactions = train + test
        original = deepcopy((tracks, interactions))
        with patch.object(evaluation, "split_dataset", return_value=(train, test)):
            rows = evaluation.evaluate(tracks, interactions, seed=17, ks=(1, 3))

        self.assertEqual((tracks, interactions), original)
        self.assertEqual(len(rows), 24)
        self.assertEqual(
            {(row["algorithm"], row["scenario"], row["k"]) for row in rows},
            {(model.name, scenario, k)
             for model in MODELS for scenario in SCENARIOS for k in (1, 3)},
        )
        for row in rows:
            self.assertEqual(set(row), set(CSV_FIELDS))
            self.assertEqual(row["users"], 2)
            self.assertEqual(row["seed"], 17)
            self.assertGreaterEqual(row["execution_time_ms"], 0)
            self.assertGreaterEqual(row["fit_time_ms"], 0)
            if row["algorithm"] == "popularity":
                # Both users start with held-out dislike 3, which must stay eligible.
                # At K=3 their hits are respectively 2/2 and 1/2 relevant items.
                self.assertAlmostEqual(row["precision_at_k"], .5 if row["k"] == 3 else 0)
                self.assertAlmostEqual(row["recall_at_k"], .75 if row["k"] == 3 else 0)
                self.assertEqual(row["fallback_users"], 0)
                self.assertEqual(row["empty_users"], 0)
            if row["algorithm"] == "collaborative":
                self.assertEqual(row["precision_at_k"], 0)
                self.assertEqual(row["recall_at_k"], 0)
                self.assertEqual(row["empty_users"], 2)  # No adapter popularity backfill.
            if row["algorithm"] == "hybrid":
                self.assertEqual(row["fallback_users"], 2)

    def test_empty_evaluation_still_reports_all_36_combinations(self):
        rows = evaluation.evaluate([], [])
        self.assertEqual(len(rows), 36)
        self.assertEqual(
            {(row["algorithm"], row["scenario"], row["k"]) for row in rows},
            {(model.name, scenario, k)
             for model in MODELS for scenario in SCENARIOS for k in (3, 5, 10)},
        )
        for row in rows:
            self.assertEqual(set(row), set(CSV_FIELDS))
            self.assertEqual(row["seed"], 42)
            for key in ("users", "precision_at_k", "recall_at_k", "diversity",
                        "fallback_users", "empty_users"):
                self.assertEqual(row[key], 0)
            for key in ("execution_time_ms", "fit_time_ms"):
                self.assertGreaterEqual(row[key], 0)

    def test_csv_has_exact_header_and_round_trips_all_rows(self):
        rows = evaluation.evaluate([], [])
        original = deepcopy(rows)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "experiments_report.csv"
            evaluation.write_csv(rows, path)
            with path.open(newline="", encoding="utf-8") as stream:
                reader = csv.DictReader(stream)
                self.assertEqual(reader.fieldnames, CSV_FIELDS)
                self.assertEqual(list(reader), [
                    {key: str(row[key]) for key in CSV_FIELDS} for row in rows
                ])
            evaluation.write_csv([], path)
            with path.open(newline="", encoding="utf-8") as stream:
                self.assertEqual(list(csv.reader(stream)), [CSV_FIELDS])
        self.assertEqual(rows, original)
