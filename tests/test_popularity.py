from dataclasses import FrozenInstanceError
from copy import deepcopy
import unittest

from recommender import PopularityRecommender, RecommendationResult


def catalogue(*ids):
    return [{"id": track_id, "is_available": True} for track_id in ids]


def rating(user_id, track_id, score, skip_count=0):
    return dict(user_id=user_id, track_id=track_id, score=score, skip_count=skip_count)


class PopularityTests(unittest.TestCase):
    def test_distinct_positive_raters_and_deterministic_ties(self):
        model = PopularityRecommender()
        rows = [
            rating(1, 30, 5), rating(1, 30, 5), rating(2, 30, 4),
            rating(3, 20, 5), rating(4, 10, 4), rating(5, 10, 3),
            rating(6, 999, 5),
        ]
        del rows[0]["skip_count"]  # Omitted aggregate defaults to zero.
        model.fit(catalogue(40, 30, 20, 10), rows)
        results = model.recommend(99, k=10)
        self.assertEqual([(r.track_id, r.score) for r in results],
                         [(30, 2.0), (10, 1.0), (20, 1.0), (40, 0.0)])
        self.assertTrue(all(isinstance(r, RecommendationResult) for r in results))
        self.assertTrue(all(r.algorithm_used == "popularity" for r in results))
        self.assertIn("0 distinct users", results[-1].explanation)
        self.assertIn("training", results[0].explanation)
        self.assertEqual(model.recommend(99, 2), results[:2])
        with self.assertRaises(FrozenInstanceError):
            results[0].score = 999
        model.fit(catalogue(10, 20, 30, 40), list(reversed(rows)))
        self.assertEqual(model.recommend(99, 10), results)

    def test_availability_personal_and_external_exclusions(self):
        model = PopularityRecommender()
        tracks = catalogue(1, 2, 3, 4, 5, 6)
        tracks[5]["is_available"] = 0
        model.fit(tracks, [
            rating(7, 1, 1), rating(7, 2, 2), rating(7, 3, None, 2),
            rating(7, 4, 3, 1), rating(8, 5, 1),
        ])
        excluded = {5}
        self.assertEqual([r.track_id for r in model.recommend(7, 20, excluded)], [4])
        self.assertEqual(excluded, {5})
        self.assertEqual([r.track_id for r in model.recommend(99, 20)], [1, 2, 3, 4, 5])
        self.assertEqual(model.recommend(7, 20, {4, 5}), [])

    def test_empty_small_unknown_user_and_zero_k(self):
        model = PopularityRecommender()
        with self.assertRaises(RuntimeError):
            model.recommend(1)
        model.fit([], [])
        self.assertEqual(model.recommend(1), [])
        model.fit(catalogue(2, 1), [])
        self.assertEqual([r.track_id for r in model.recommend(999, 100)], [1, 2])
        self.assertEqual(model.recommend(999, 0), [])

    def test_refit_replaces_state(self):
        model = PopularityRecommender()
        model.fit(catalogue(1, 2), [rating(7, 1, 1), rating(8, 2, 5)])
        model.fit(catalogue(1), [])
        self.assertEqual([(r.track_id, r.score) for r in model.recommend(7)], [(1, 0.0)])

    def test_training_snapshot_does_not_leak_later_held_out_values(self):
        model = PopularityRecommender()
        tracks = catalogue(1, 2, 3)
        train = [rating(7, 1, 3), rating(8, 2, 4)]
        original = deepcopy((tracks, train))
        model.fit(tracks, train)
        before = model.recommend(7)
        self.assertEqual((tracks, train), original)
        # Held-out ratings/skips and later catalogue mutations are never fitted.
        train[0].update(score=1, skip_count=10)
        train[1]["score"] = 1
        train.extend([rating(9, 3, 5), rating(10, 3, 5)])
        tracks[1]["is_available"] = False
        tracks.append({"id": 4, "is_available": True})
        self.assertEqual(model.recommend(7), before)
        self.assertEqual([(r.track_id, r.score) for r in before],
                         [(2, 1.0), (1, 0.0), (3, 0.0)])

    def test_rejects_conflicting_duplicate_interactions(self):
        for second in (rating(1, 1, 4), rating(1, 1, 5, 2)):
            with self.subTest(second=second), self.assertRaises(ValueError):
                PopularityRecommender().fit(catalogue(1), [rating(1, 1, 5), second])

    def test_malformed_fit_is_rejected_without_replacing_snapshot(self):
        bad_inputs = [
            ({}, []), ([], {}),
            ([None], []), ([{"id": 1}], []),
            (catalogue(1, 1), []),
            ([{"id": True, "is_available": True}], []),
            ([{"id": 0, "is_available": True}], []),
            ([{"id": 1, "is_available": "yes"}], []),
            (catalogue(1), [None]),
            (catalogue(1), [{"user_id": 1, "track_id": 1}]),
        ]
        for field, values in {
            "user_id": [True, 0, "1"],
            "track_id": [-1, 1.0],
            "score": [0, 6, True, 4.5, "5"],
            "skip_count": [-1, True, 1.5],
        }.items():
            for value in values:
                row = rating(1, 1, 5)
                row[field] = value
                bad_inputs.append((catalogue(1), [row]))
        model = PopularityRecommender()
        model.fit(catalogue(9), [])
        for tracks, rows in bad_inputs:
            with self.subTest(tracks=tracks, rows=rows):
                with self.assertRaises(ValueError):
                    model.fit(tracks, rows)
                self.assertEqual([r.track_id for r in model.recommend(1)], [9])

    def test_recommend_validates_arguments(self):
        model = PopularityRecommender()
        model.fit(catalogue(1), [])
        for kwargs in (
            {"k": -1}, {"k": True}, {"k": 1.5},
            {"user_id": False}, {"user_id": "1"}, {"user_id": 0},
            {"exclude_track_ids": [1]}, {"exclude_track_ids": {True}},
            {"exclude_track_ids": {-1}},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                model.recommend(**({"user_id": 1} | kwargs))


if __name__ == "__main__":
    unittest.main()
