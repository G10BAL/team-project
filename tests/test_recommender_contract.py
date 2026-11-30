from copy import deepcopy
import unittest

from recommender import (
    CollaborativeRecommender, ContentBasedRecommender, HybridRecommender,
    PopularityRecommender, RecommendationResult,
)
from tests.test_popularity import catalogue, rating


MODELS = (PopularityRecommender, ContentBasedRecommender, CollaborativeRecommender, HybridRecommender)


class RecommenderContractTests(unittest.TestCase):
    def test_exclusions_and_results_across_models_and_hybrid_routes(self):
        for route in ("hybrid", "content_based", "collaborative", "popularity"):
            tracks = catalogue(1, 2, 3, 4, 5, 6, 10, 20)
            tracks[3]["is_available"] = False
            if route in ("hybrid", "content_based"):
                for track in tracks:
                    track["genre"] = "rock"
            rows = [rating(7, 10, 5), rating(7, 20, 3),
                    rating(7, 1, 1), rating(7, 2, 2), rating(7, 3, None, 2)]
            if route in ("hybrid", "collaborative"):
                rows += [rating(8, 10, 5), rating(8, 20, 3)]
                rows += [rating(8, 1, 1), rating(8, 2, 2)]
                rows += [rating(8, tid, 5) for tid in range(3, 7)]
            original = deepcopy((tracks, rows))
            for factory in MODELS:
                with self.subTest(route=route, model=factory.__name__):
                    model = factory()
                    model.fit(tracks, rows)
                    excluded = {5, 10, 20}
                    results = model.recommend(7, 50, excluded)
                    if factory in (PopularityRecommender, HybridRecommender) or (
                        factory is ContentBasedRecommender and route in ("hybrid", "content_based")
                    ) or (
                        factory is CollaborativeRecommender and route in ("hybrid", "collaborative")
                    ):
                        self.assertEqual([r.track_id for r in results], [6])
                    else:
                        self.assertEqual(results, [])
                    if factory is HybridRecommender:
                        self.assertEqual(results[0].algorithm_used, route)
                    self.assertTrue(all(isinstance(r, RecommendationResult) for r in results))
                    self.assertEqual(excluded, {5, 10, 20})
                    self.assertEqual((tracks, rows), original)
                    self.assertEqual(model.recommend(7, 0), [])
                    self.assertEqual(model.recommend(7, 5, {1, 2, 3, 4, 5, 6, 10, 20}), [])
                    unknown = model.recommend(99, 2)
                    self.assertLessEqual(len(unknown), 2)
                    self.assertEqual(len({r.track_id for r in unknown}), len(unknown))

    def test_validation_and_failed_refit_for_every_model(self):
        for factory in MODELS:
            with self.subTest(model=factory.__name__):
                model = factory()
                with self.assertRaises(RuntimeError):
                    model.recommend(7)
                tracks = [{**row, "genre": "rock"} for row in catalogue(10, 20)]
                rows = [rating(7, 10, 5), rating(7, 20, 3),
                        rating(8, 10, 5), rating(8, 20, 3)]
                model.fit(tracks, rows)
                before = model.recommend(7)
                for bad_tracks, bad_rows in (
                    (catalogue(10, 10), []),
                    (tracks, [rating(7, 10, 6)]),
                    (tracks, [rating(7, 10, 4), rating(7, 10, 5)]),
                ):
                    with self.assertRaises(ValueError):
                        model.fit(bad_tracks, bad_rows)
                    self.assertEqual(model.recommend(7), before)
                for kwargs in ({"k": -1}, {"k": True}, {"user_id": "7"},
                               {"exclude_track_ids": [10]}):
                    with self.assertRaises(ValueError):
                        model.recommend(**({"user_id": 7} | kwargs))
                model.fit([], [])
                self.assertEqual(model.recommend(7), [])
