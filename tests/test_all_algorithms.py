"""All four original algorithms run through the adapter with real audio tags."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.player import PlaybackOutcome
from bot.recommendation_provider import ALGORITHM_LABELS, RecommendationTrackProvider
from bot.repository import InMemoryRepository
from audio_fixtures import tagged_wav


class AlgorithmIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.repo = InMemoryRepository()

    async def dataset(self, *, metadata=True, candidate_score=5):
        a, b, x, y = [tagged_wav(self.root, name,
                                 artist=artist if metadata else None,
                                 genre=genre if metadata else None,
                                 tags=tags if metadata else None)
                      for name, artist, genre, tags in (
                          ("seed-a.wav", "Alpha", "rock", "guitar"),
                          ("seed-b.wav", "Beta", "jazz", "piano"),
                          ("candidate-x.wav", "Alpha", "rock", "guitar"),
                          ("candidate-y.wav", "Beta", "jazz", "piano"))]
        for user, track, score in ((100, a, 5), (100, b, 1), (200, a, 5), (200, b, 1),
                                   (200, x, candidate_score), (200, y, 1)):
            await self.repo.save_rating(user, track, score)
        return a, b, x, y

    async def test_all_four_models_produce_their_own_rankings_and_real_labels(self):
        a, b, x, _ = await self.dataset()
        for algorithm in ALGORITHM_LABELS:
            with self.subTest(algorithm=algorithm):
                results = await RecommendationTrackProvider(self.repo, algorithm).get_recommendations(
                    100, 3, {a.track_id, b.track_id})
                self.assertTrue(results)
                self.assertEqual(results[0].track.track_id, x.track_id)
                self.assertTrue(all(result.track.algorithm == algorithm for result in results))
                self.assertTrue(all(result.track.requested_algorithm == algorithm for result in results))
                self.assertTrue(all(result.track.source == "recommendation" for result in results))
                self.assertTrue(all(result.track.database_id is None for result in results))
                self.assertTrue(all(result.track.fallback_reason is None for result in results))
        snapshot = await self.repo.snapshot()
        entry = next(entry for entry in snapshot.tracks if entry.track.track_id == x.track_id)
        self.assertEqual((entry.metadata.artist, entry.metadata.genre, entry.metadata.tags), ("Alpha", "rock", "guitar"))

    async def test_every_model_preserves_rating_skip_external_and_file_exclusions(self):
        a, b, x, y = await self.dataset()
        await self.repo.save_rating(100, x, 2)
        y.path.unlink()
        for algorithm in ALGORITHM_LABELS:
            results = await RecommendationTrackProvider(self.repo, algorithm).get_tracks(100, 3, {a.track_id, b.track_id})
            self.assertEqual(results, [])
        await self.repo.save_rating(100, x, 5)
        for _ in range(2):
            await self.repo.record_outcome(PlaybackOutcome(100, x, "skipped", 1))
        for algorithm in ALGORITHM_LABELS:
            self.assertEqual(await RecommendationTrackProvider(self.repo, algorithm).get_tracks(
                100, 3, {a.track_id, b.track_id}), [])
        other = await RecommendationTrackProvider(self.repo).get_tracks(300, 10, {a.track_id, b.track_id})
        self.assertEqual([track.track_id for track in other], [x.track_id])

    async def test_missing_personal_evidence_falls_back_to_real_popularity(self):
        track = tagged_wav(self.root, "a.wav")
        await self.repo.save_rating(200, track, 5)
        for algorithm in ("content_based", "collaborative", "hybrid"):
            with self.subTest(algorithm=algorithm):
                result = (await RecommendationTrackProvider(self.repo, algorithm).get_recommendations(100, 3, set()))[0]
                self.assertEqual(result.track.requested_algorithm, algorithm)
                self.assertEqual(result.track.algorithm, "popularity")
                self.assertTrue(result.track.fallback_reason)
                self.assertIn("1 distinct users", result.explanation)

    async def test_all_models_fall_back_to_filtered_random_on_cold_start(self):
        tracks = [tagged_wav(self.root, f"{i}.wav") for i in range(4)]
        await self.repo.save_rating(100, tracks[0], 1)
        for _ in range(2):
            await self.repo.record_outcome(PlaybackOutcome(100, tracks[1], "skipped", 0))
        for algorithm in ALGORITHM_LABELS:
            provider = RecommendationTrackProvider(self.repo, algorithm)
            result = await provider.get_tracks(100, 3, {tracks[2].track_id})
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].track_id, tracks[3].track_id)
            self.assertEqual(result[0].algorithm, "random")
            self.assertEqual(result[0].requested_algorithm, algorithm)
            self.assertEqual(result[0].source, "random")
            self.assertIn("No positive ratings", result[0].fallback_reason)

    async def test_hybrid_preserves_its_content_only_fallback(self):
        a = tagged_wav(self.root, "seed.wav", genre="rock", artist="Alpha")
        x = tagged_wav(self.root, "candidate.wav", genre="rock", artist="Alpha")
        await self.repo.save_rating(100, a, 5)
        result = await RecommendationTrackProvider(self.repo, "hybrid").get_tracks(100, 3, {a.track_id})
        self.assertEqual([track.track_id for track in result], [x.track_id])
        self.assertEqual(result[0].algorithm, "content_based")
        self.assertIn("No collaborative evidence", result[0].fallback_reason)

    async def test_supported_zero_cf_predictions_are_not_replaced_by_random(self):
        a, b, x, y = await self.dataset(metadata=False, candidate_score=1)
        for algorithm in ("collaborative", "hybrid"):
            result = await RecommendationTrackProvider(self.repo, algorithm).get_recommendations(
                100, 3, {a.track_id, b.track_id, y.track_id})
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].track.algorithm, "collaborative")
            self.assertEqual(result[0].score, 0)
            self.assertEqual(result[0].track.source, "recommendation")
            self.assertEqual(result[0].track.track_id, x.track_id)

    async def test_invalid_algorithm_and_model_errors_do_not_fake_fallback(self):
        with self.assertRaises(ValueError):
            RecommendationTrackProvider(self.repo, "unknown")
        tagged_wav(self.root, "a.wav")
        for name in ("ContentBasedRecommender", "CollaborativeRecommender", "HybridRecommender"):
            algorithm = {"ContentBasedRecommender": "content_based", "CollaborativeRecommender": "collaborative",
                         "HybridRecommender": "hybrid"}[name]
            with patch(f"bot.recommendation_provider.{name}.fit", side_effect=RuntimeError("fit failed")):
                with self.assertRaisesRegex(RuntimeError, "fit failed"):
                    await RecommendationTrackProvider(self.repo, algorithm).get_tracks(100, 3, set())
