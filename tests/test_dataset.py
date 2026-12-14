import csv
import io
from pathlib import Path
import random
import unittest
from unittest.mock import patch

from recommender.dataset import load_dataset, split_dataset


HEADER = "user_id,track_id,score,genre,artist,tags\n"


class DatasetTests(unittest.TestCase):
    def load_text(self, text):
        with patch.object(Path, "open", return_value=io.StringIO(text)):
            return load_dataset(Path("dataset.csv"))

    def test_load_returns_sorted_model_rows_and_full_metadata(self):
        tracks, rows = self.load_text(
            HEADER + '2,9,4,джаз,Artist,"calm, acoustic"\n'
            + "1,3,5,,,\n2,3,2,,,\n"
        )
        self.assertEqual(tracks, [
            {"id": 3, "is_available": True, "genre": "", "artist": "", "tags": ""},
            {"id": 9, "is_available": True, "genre": "джаз",
             "artist": "Artist", "tags": "calm, acoustic"},
        ])
        self.assertEqual(rows, [
            {"user_id": 1, "track_id": 3, "score": 5},
            {"user_id": 2, "track_id": 3, "score": 2},
            {"user_id": 2, "track_id": 9, "score": 4},
        ])

    def test_empty_header_only_is_valid_but_missing_header_is_not(self):
        self.assertEqual(self.load_text(HEADER), ([], []))
        with self.assertRaises(ValueError):
            self.load_text("")

    def test_rejects_malformed_headers_rows_and_metadata_conflicts(self):
        invalid = [
            "user_id,track_id,score\n1,1,5\n",
            HEADER + "1,1,5,,\n",
            HEADER + "1,1,5,,,,extra\n",
            HEADER + "\n",
            HEADER + '1,1,5,"unterminated,,\n',
            HEADER + "1,1,5,rock,a,t\n2,1,4,jazz,a,t\n",
            HEADER + "1,1,5,,,\n1,1,5,,,\n",
            HEADER + "1,1,5,,,\n1,1,4,,,\n",
        ]
        for text in invalid:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.load_text(text)

    def test_rejects_invalid_identifiers_and_scores(self):
        for column, values in ((0, ["", "0", "-1", "1.0", "alice@example.org", " 1", "01"]),
                               (1, ["", "0", "-1", "True"]),
                               (2, ["", "0", "6", "4.5", "nan"])):
            for value in values:
                row = ["1", "1", "5", "", "", ""]
                row[column] = value
                with self.subTest(column=column, value=value), self.assertRaises(ValueError):
                    self.load_text(HEADER + ",".join(row) + "\n")

    def test_invalid_utf8_is_reported_as_value_error(self):
        with patch.object(Path, "open", side_effect=UnicodeDecodeError(
                "utf-8", b"\xff", 0, 1, "invalid")):
            with self.assertRaises(ValueError):
                load_dataset(Path("dataset.csv"))

    def test_split_is_reproducible_sorted_disjoint_and_does_not_mutate(self):
        rows = [{"user_id": u, "track_id": t, "score": 4}
                for u in range(1, 13) for t in range(1, 16)]
        original = [dict(row) for row in rows]
        for scenario in ("normal", "cold_user", "cold_item"):
            with self.subTest(scenario=scenario):
                train, test = split_dataset(rows, scenario, 42)
                self.assertEqual((train, test), split_dataset(rows[::-1], scenario, 42))
                self.assertNotEqual((train, test), split_dataset(rows, scenario, 43))
                key = lambda row: (row["user_id"], row["track_id"])
                self.assertEqual(train, sorted(train, key=key))
                self.assertEqual(test, sorted(test, key=key))
                self.assertFalse(set(map(key, train)) & set(map(key, test)))
                self.assertEqual(sorted(train + test, key=key), original)
                if scenario == "normal":
                    for user in range(1, 13):
                        self.assertEqual(sum(r["user_id"] == user for r in test), 3)
                else:
                    field = "user_id" if scenario == "cold_user" else "track_id"
                    held_out = {r[field] for r in test}
                    self.assertEqual(len(held_out), 2 if field == "user_id" else 3)
                    self.assertFalse(held_out & {r[field] for r in train})
                train[0]["score"] = 1
                self.assertEqual(rows, original)

    def test_split_does_not_change_global_rng(self):
        state = random.getstate()
        split_dataset([{"user_id": 1, "track_id": t, "score": 5}
                       for t in range(1, 6)], "normal", 42)
        self.assertEqual(random.getstate(), state)

    def test_holdout_selection_never_uses_scores_or_skip_counts(self):
        rows = [{"user_id": u, "track_id": t, "score": 5, "skip_count": 0}
                for u in range(1, 7) for t in range(1, 7)]
        changed = [dict(row, score=1, skip_count=3) for row in rows]
        pairs = lambda partition: [
            [(r["user_id"], r["track_id"]) for r in side] for side in partition
        ]
        for scenario in ("normal", "cold_user", "cold_item"):
            with self.subTest(scenario=scenario):
                original_split = split_dataset(rows, scenario, 42)
                changed_split = split_dataset(changed, scenario, 42)
                self.assertEqual(pairs(original_split), pairs(changed_split))
                self.assertTrue(all(r["skip_count"] == 0
                                    for side in original_split for r in side))
                self.assertTrue(all(r["skip_count"] == 3
                                    for side in changed_split for r in side))

    def test_tiny_and_empty_split_policy(self):
        one = [{"user_id": 1, "track_id": 1, "score": 5}]
        two = one + [{"user_id": 1, "track_id": 2, "score": 4}]
        for scenario in ("normal", "cold_user", "cold_item"):
            self.assertEqual(split_dataset([], scenario, 42), ([], []))
            self.assertEqual(split_dataset(one, scenario, 42), (one, []))
        self.assertEqual(tuple(map(len, split_dataset(two, "normal", 42))), (1, 1))
        self.assertEqual(split_dataset(two, "cold_user", 42), (two, []))
        self.assertEqual(tuple(map(len, split_dataset(two, "cold_item", 42))), (1, 1))

    def test_split_rejects_invalid_requests_and_duplicate_pairs(self):
        row = {"user_id": 1, "track_id": 1, "score": 5}
        for scenario, seed in (("other", 42), ("normal", True), ("normal", "42")):
            with self.subTest(scenario=scenario, seed=seed), self.assertRaises(ValueError):
                split_dataset([], scenario, seed)
        for rows in ([row, row], [{}], [{"user_id": True, "track_id": 1, "score": 5}],
                     [{"user_id": 1, "track_id": 1, "score": None}],
                     [dict(row, skip_count=-1)], [dict(row, skip_count=True)], None):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                split_dataset(rows, "normal", 42)

    def test_synthetic_fixture_has_overlap_crossover_and_relevant_holdouts(self):
        path = Path(__file__).resolve().parents[1] / "experiments" / "synthetic.csv"
        tracks, rows = load_dataset(path)
        self.assertEqual(len(tracks), 15)
        self.assertEqual(len({r["user_id"] for r in rows}), 12)
        self.assertGreaterEqual(len({t["genre"] for t in tracks}), 3)
        genres = {t["id"]: t["genre"] for t in tracks}
        for user in range(1, 13):
            user_rows = [r for r in rows if r["user_id"] == user]
            self.assertGreaterEqual(len(user_rows), 5)
            self.assertGreaterEqual(len({genres[r["track_id"]] for r in user_rows}), 2)
        for scenario in ("normal", "cold_user", "cold_item"):
            train, test = split_dataset(rows, scenario, 42)
            self.assertTrue(train)
            self.assertTrue(any(r["score"] >= 4 for r in test))
            self.assertEqual(len(tracks), 15)
        with path.open(encoding="utf-8", newline="") as source:
            self.assertEqual(next(csv.reader(source)), HEADER.strip().split(","))
