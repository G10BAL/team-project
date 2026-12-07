from math import sqrt
import unittest

from recommender.collaborative import CollaborativeRecommender
from tests.test_popularity import catalogue, rating


class CollaborativeTests(unittest.TestCase):
    def test_agreement_opposition_and_two_common_rating_minimum(self):
        rows = [
            rating(7, 10, 5), rating(7, 20, 1),
            rating(42, 10, 4), rating(42, 20, 2),
            rating(42, 30, 5), rating(42, 40, 3),
            rating(3, 10, 1), rating(3, 20, 5), rating(3, 50, 5),
            rating(4, 10, 5), rating(4, 60, 5),
        ]
        model = CollaborativeRecommender()
        model.fit(catalogue(10, 20, 30, 40, 50, 60), rows)
        results = model.recommend(7, 20, {10})
        self.assertEqual([r.track_id for r in results], [30, 40])
        self.assertAlmostEqual(results[0].score, 1.0)
        self.assertAlmostEqual(results[1].score, 0.5)
        self.assertTrue(all(r.algorithm_used == "collaborative" for r in results))
        self.assertIn("training", results[0].explanation)

    def test_weighted_predictions_on_normalized_scale(self):
        rows = [rating(7, 10, 5), rating(7, 20, 3)]
        for uid, common, prediction in ((10, (5, 3), 5), (20, (4, 4), 1)):
            rows += [rating(uid, 10, common[0]), rating(uid, 20, common[1]),
                     rating(uid, 30, prediction)]
        model = CollaborativeRecommender()
        model.fit(catalogue(10, 20, 30), rows)
        result = model.recommend(7, exclude_track_ids={10, 20})[0]
        self.assertEqual(result.track_id, 30)
        self.assertAlmostEqual(result.score, 1 / (1 + 1 / sqrt(2)))

    def test_max_five_neighbours_stable_user_id_ties_and_track_ties(self):
        rows = [rating(70, 10, 5), rating(70, 20, 1)]
        for uid in (6, 5, 4, 3, 2, 1):
            rows += [rating(uid, 10, 5), rating(uid, 20, 1), rating(uid, 30, 4),
                     rating(uid, 40, 4)]
        rows += [rating(6, 90, 5)]
        model = CollaborativeRecommender()
        model.fit(catalogue(90, 40, 30, 20, 10), rows)
        results = model.recommend(70, 20, {10})
        self.assertEqual([(r.track_id, r.score) for r in results], [(30, .75), (40, .75)])
        model.fit(catalogue(10, 20, 30, 40, 90), list(reversed(rows)))
        self.assertEqual(model.recommend(70, 20, {10}), results)

    def test_higher_similarity_beats_lower_user_id(self):
        rows = [rating(70, 10, 5), rating(70, 20, 3)]
        for uid in range(1, 6):
            rows += [rating(uid, 10, 4), rating(uid, 20, 4)]
        rows += [rating(99, 10, 5), rating(99, 20, 3), rating(99, 30, 5)]
        model = CollaborativeRecommender()
        model.fit(catalogue(10, 20, 30), rows)
        self.assertEqual([r.track_id for r in model.recommend(70, 5, {10, 20})], [30])

    def test_no_signal_unknown_catalogue_items_and_snapshot_refit(self):
        model = CollaborativeRecommender()
        with self.assertRaises(RuntimeError):
            model.recommend(7)
        tracks = catalogue(10, 20, 30)
        rows = [rating(7, 10, 3), rating(7, 20, 3),
                rating(8, 10, 3), rating(8, 20, 3), rating(8, 30, 5)]
        model.fit(tracks, rows)
        self.assertEqual(model.recommend(7), [])  # Zero norm, not artificial similarity.
        rows[0]["score"] = rows[2]["score"] = 5
        model.fit(tracks, rows)
        before = model.recommend(7)
        rows[0]["score"] = 1
        tracks[2]["is_available"] = False
        self.assertEqual(model.recommend(7), before)
        self.assertEqual(model.recommend(999), [])
        self.assertEqual(model.recommend(7, 0), [])
        with self.assertRaises(ValueError):
            model.fit(catalogue(1, 1), [])
        self.assertEqual(model.recommend(7), before)
        model.fit(catalogue(30), [rating(7, 10, 5), rating(8, 10, 5),
                                 rating(7, 20, 5), rating(8, 20, 5), rating(8, 30, 5)])
        self.assertEqual(model.recommend(7), [])  # Unknown items cannot establish overlap.
        model.fit([], [])
        self.assertEqual(model.recommend(7), [])
