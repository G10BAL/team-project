from copy import deepcopy
from math import sqrt
import unittest

from recommender.content_based import ContentBasedRecommender
from tests.test_popularity import catalogue, rating


class ContentBasedTests(unittest.TestCase):
    def test_each_metadata_field_guides_similarity_not_popularity(self):
        for field in ("genre", "artist", "tags"):
            with self.subTest(field=field):
                tracks = catalogue(10, 30, 90)
                for track, text in zip(tracks, ("Ambient", "AMBIENT", "metal")):
                    track[field] = text
                model = ContentBasedRecommender()
                model.fit(tracks, [rating(7, 10, 4), rating(8, 90, 5)])
                results = model.recommend(7, exclude_track_ids={10})
                self.assertEqual([r.track_id for r in results], [30])
                self.assertAlmostEqual(results[0].score, 1.0)
                self.assertEqual(results[0].algorithm_used, "content_based")

    def test_multiple_tastes_separate_onboarding_and_distinct_seeds(self):
        tracks = catalogue(10, 20, 30, 40, 50)
        for track, genre in zip(tracks, ("rock", "jazz", "rock", "jazz", "pop")):
            track["genre"] = genre
        rows = [rating(7, 10, 5)]
        onboarding = {7: {10, 20, 999}}
        original = deepcopy((tracks, rows, onboarding))
        model = ContentBasedRecommender()
        model.fit(tracks, rows, onboarding_preferences=onboarding)
        results = model.recommend(7, 10, {10, 20})
        self.assertEqual([r.track_id for r in results], [30, 40])
        for result in results:
            self.assertAlmostEqual(result.score, 1 / sqrt(2))
        self.assertEqual((tracks, rows, onboarding), original)
        tracks[2]["genre"] = "pop"
        rows[0]["score"] = 1
        onboarding[7].clear()
        self.assertEqual(model.recommend(7, 10, {10, 20}), results)

    def test_rejected_onboarding_seeds_do_not_shape_profile(self):
        tracks = catalogue(1, 2, 3, 4)
        for track, genre in zip(tracks, ("rock", "jazz", "jazz", "rock")):
            track["genre"] = genre
        model = ContentBasedRecommender()
        model.fit(tracks, [rating(7, 1, 2), rating(7, 2, 5, 2)],
                  onboarding_preferences={7: {1, 2}})
        self.assertEqual(model.recommend(7), [])
        model.fit(tracks, [rating(7, 1, 5), rating(7, 2, None, 2)],
                  onboarding_preferences={7: {2}})
        self.assertEqual([r.track_id for r in model.recommend(7, 10)], [1, 4])

    def test_empty_vocabulary_profile_and_refit(self):
        model = ContentBasedRecommender()
        with self.assertRaises(RuntimeError):
            model.recommend(7)
        for tracks in ([], catalogue(10), [{**catalogue(10)[0], "genre": None, "tags": "!"}]):
            model.fit(tracks, [], onboarding_preferences={7: {10}})
            self.assertEqual(model.recommend(7), [])
        model.fit([{**catalogue(10)[0], "genre": "rock"}], [rating(7, 10, 5)])
        self.assertEqual(model.recommend(99), [])
        self.assertEqual(model.recommend(7, 0), [])
        model.fit(catalogue(10), [])
        self.assertEqual(model.recommend(7), [])

    def test_tokenization_keeps_field_roles_and_ignores_single_character_tokens(self):
        tracks = [
            {**catalogue(10)[0], "genre": "ROCK!"},
            {**catalogue(20)[0], "artist": "rock"},
            {**catalogue(30)[0], "genre": "rock"},
            {**catalogue(40)[0], "genre": "x"},
        ]
        model = ContentBasedRecommender()
        model.fit(tracks, [rating(7, 10, 5)])
        self.assertEqual([r.track_id for r in model.recommend(7, 10, {10})], [30])
        model.fit([tracks[-1]], [], onboarding_preferences={7: {40}})
        self.assertEqual(model.recommend(7), [])

    def test_bad_metadata_or_preferences_preserves_previous_fit(self):
        model = ContentBasedRecommender()
        tracks = [{**catalogue(10)[0], "genre": "rock"}]
        model.fit(tracks, [], onboarding_preferences={7: {10}})
        before = model.recommend(7)
        for field in ("genre", "artist", "tags"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                model.fit([{**tracks[0], field: ["bad"]}], [])
            self.assertEqual(model.recommend(7), before)
        for preferences in ([], {True: {10}}, {7: [10]}, {7: {False}}, {7: {-1}}):
            with self.subTest(preferences=preferences), self.assertRaises(ValueError):
                model.fit(tracks, [], onboarding_preferences=preferences)
            self.assertEqual(model.recommend(7), before)
