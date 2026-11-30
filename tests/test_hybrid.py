import unittest

from recommender.content_based import ContentBasedRecommender
from recommender.collaborative import CollaborativeRecommender
from recommender.hybrid import HybridRecommender
from tests.test_popularity import catalogue, rating


class HybridTests(unittest.TestCase):
    def test_blends_full_union_before_top_k_with_missing_scores_zero(self):
        tracks = catalogue(10, 20, 30, 40, 50)
        for track, genre in zip(tracks, ("rock", None, "pop", "rock jazz", "rock")):
            track["genre"] = genre
        rows = [rating(7, 10, 5), rating(7, 20, 3),
                rating(8, 10, 5), rating(8, 20, 3),
                rating(8, 30, 5), rating(8, 40, 4)]
        cb, cf, hybrid = ContentBasedRecommender(), CollaborativeRecommender(), HybridRecommender()
        for model in (cb, cf, hybrid):
            model.fit(tracks, rows)
        excluded = {10, 20}
        self.assertEqual(cb.recommend(7, 1, excluded)[0].track_id, 50)
        self.assertEqual(cf.recommend(7, 1, excluded)[0].track_id, 30)
        results = hybrid.recommend(7, 10, excluded)
        self.assertEqual([r.track_id for r in results], [40, 30, 50])
        cb_scores = {r.track_id: r.score for r in cb.recommend(7, 10, excluded)}
        self.assertAlmostEqual(results[0].score, .5 * (.75 + cb_scores[40]))
        self.assertAlmostEqual(results[1].score, .5)
        self.assertAlmostEqual(results[2].score, .5)
        self.assertEqual(hybrid.recommend(7, 1, excluded), results[:1])
        self.assertTrue(all(r.algorithm_used == "hybrid" for r in results))
        self.assertIn("0.5", results[0].explanation)

    def test_content_fallback_uses_onboarding_without_fabricating_ratings(self):
        tracks = [{**row, "genre": genre} for row, genre in
                  zip(catalogue(10, 20, 30), ("rock", "rock", "pop"))]
        model = HybridRecommender()
        model.fit(tracks, [rating(8, 30, 5)], onboarding_preferences={7: {10}})
        results = model.recommend(7, 5, {10})
        self.assertEqual([r.track_id for r in results], [20])
        self.assertEqual(results[0].algorithm_used, "content_based")
        self.assertIn("no collaborative evidence", results[0].explanation)
        # Unknown user has neither ratings nor onboarding: popularity, not imaginary likes.
        results = model.recommend(99, 5)
        self.assertEqual([(r.track_id, r.score) for r in results], [(30, 1), (10, 0), (20, 0)])
        self.assertTrue(all(r.algorithm_used == "popularity" for r in results))
        self.assertIn("no collaborative or content-based evidence", results[0].explanation)

    def test_cf_fallback_without_metadata_preserves_supported_zero_prediction(self):
        rows = [rating(7, 10, 5), rating(7, 20, 3), rating(8, 10, 5),
                rating(8, 20, 3), rating(8, 30, 1)]
        model = HybridRecommender()
        model.fit(catalogue(10, 20, 30, 40), rows)
        results = model.recommend(7, 10, {10, 20})
        self.assertEqual([(r.track_id, r.score) for r in results], [(30, 0)])
        self.assertEqual(results[0].algorithm_used, "collaborative")
        self.assertIn("no content-based evidence", results[0].explanation)

    def test_empty_no_evidence_and_all_excluded_stay_empty(self):
        model = HybridRecommender()
        with self.assertRaises(RuntimeError):
            model.recommend(7)
        model.fit([], [])
        self.assertEqual(model.recommend(7), [])
        model.fit(catalogue(20, 10), [])
        self.assertEqual([r.track_id for r in model.recommend(7, 10)], [10, 20])
        self.assertEqual(model.recommend(7, 0), [])
        self.assertEqual(model.recommend(7, 5, {10, 20}), [])

    def test_snapshot_and_failed_refit_then_clear_all_models(self):
        tracks = [{**row, "genre": "rock"} for row in catalogue(10, 20)]
        rows, preferences = [rating(7, 10, 5)], {7: {20}}
        model = HybridRecommender()
        model.fit(tracks, rows, onboarding_preferences=preferences)
        before = model.recommend(7)
        tracks[0]["is_available"] = False
        tracks[1]["genre"] = "jazz"
        rows[0]["score"] = 1
        preferences[7].clear()
        self.assertEqual(model.recommend(7), before)
        with self.assertRaises(ValueError):
            model.fit([{**tracks[0], "genre": []}], [])
        self.assertEqual(model.recommend(7), before)
        with self.assertRaises(ValueError):
            model.fit(tracks, [], onboarding_preferences={7: [10]})
        self.assertEqual(model.recommend(7), before)
        model.fit(catalogue(99), [])
        self.assertEqual([(r.track_id, r.score, r.algorithm_used) for r in model.recommend(7)],
                         [(99, 0.0, "popularity")])
