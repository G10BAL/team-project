"""Adapter tests using the real, unmodified popularity model and local catalogue."""

import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.player import PlaybackOutcome
from bot.queue import Track
from bot.recommendation_provider import RecommendationTrackProvider
from bot.repository import InMemoryRepository
from playback_fakes import eventually


class RecommendationProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.tracks = []
        for name in ("a.mp3", "nested/b.mp3", "c.flac", "d.wav", "e.opus"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            self.tracks.append(Track(name, path, path.stem))
        self.repo = InMemoryRepository()
        self.provider = RecommendationTrackProvider(self.repo)

    async def test_real_popularity_ranking_and_bidirectional_id_conversion(self):
        a, b = self.tracks[:2]
        # Allocation order is deliberately different from path/ranking order.
        await self.repo.save_rating(100, b, 5)
        await self.repo.save_rating(100, a, 5)
        await self.repo.save_rating(200, a, 4)
        results = await self.provider.get_recommendations(900000000000001, 3, set())
        self.assertEqual([r.track.track_id for r in results[:2]], [a.track_id, b.track_id])
        self.assertEqual([r.score for r in results[:2]], [2, 1])
        self.assertIn("2 distinct users", results[0].explanation)
        self.assertTrue(all(r.track.source == "recommendation" and r.track.algorithm == "popularity"
                            for r in results))
        self.assertTrue(all(r.track.database_id is None and r.track.recommendation_list_id is None
                            for r in results))
        excluded = {a.track_id}
        selected = await self.provider.get_tracks(900000000000001, 1, excluded)
        self.assertEqual(selected[0].track_id, b.track_id)
        self.assertEqual(excluded, {a.track_id})
        snapshot = await self.repo.snapshot()
        self.assertEqual(next(e.internal_id for e in snapshot.tracks if e.track.track_id == b.track_id), 1)
        self.assertEqual(next(e.internal_id for e in snapshot.tracks if e.track.track_id == a.track_id), 2)

    async def test_cold_start_samples_all_eligible_candidates_with_truthful_labels(self):
        excluded = {self.tracks[0].track_id}
        with patch.object(self.provider._random, "sample", wraps=self.provider._random.sample) as sample:
            results = await self.provider.get_recommendations(123, 2, excluded)
        self.assertEqual(len(sample.call_args.args[0]), 4)
        self.assertEqual(len(results), 2)
        self.assertEqual(len({r.track.track_id for r in results}), 2)
        self.assertTrue(all(r.track.source == "random" and r.track.algorithm == "random" for r in results))
        self.assertTrue(all("No positive ratings" in r.explanation for r in results))
        self.assertTrue(all(r.track.track_id not in excluded for r in results))
        self.assertEqual((await self.repo.snapshot()).interactions, ())

    async def test_unavailable_negative_skipped_and_external_exclusions_apply_to_fallback(self):
        a, b, c, d, e = self.tracks
        await self.repo.save_rating(123, a, 1)
        await self.repo.record_outcome(PlaybackOutcome(123, b, "skipped", 1))
        await self.repo.record_outcome(PlaybackOutcome(123, b, "skipped", 1))
        await self.repo.save_rating(999, d, 5)
        d.path.unlink()
        result = await self.provider.get_tracks(123, 3, {c.track_id})
        self.assertEqual([t.track_id for t in result], [e.track_id])
        self.assertEqual(result[0].algorithm, "random")
        other = await self.provider.get_tracks(456, 10, set())
        self.assertEqual({t.track_id for t in other}, {a.track_id, b.track_id, c.track_id, e.track_id})
        snapshot = await self.repo.snapshot()
        self.assertFalse(next(entry for entry in snapshot.tracks if entry.track.track_id == d.track_id).is_available)

    async def test_positive_rating_on_rejected_candidate_does_not_fake_popularity(self):
        a = self.tracks[0]
        await self.repo.save_rating(999, a, 5)
        await self.repo.save_rating(123, a, 2)
        results = await self.provider.get_tracks(123, 10, set())
        self.assertEqual(len(results), 4)
        self.assertTrue(all(t.algorithm == "random" and t.track_id != a.track_id for t in results))

    async def test_empty_one_user_single_track_and_insufficient_candidates(self):
        a = self.tracks[0]
        for track in self.tracks[1:]:
            track.path.unlink()
        first = await self.provider.get_tracks(123, 3, set())
        self.assertEqual([t.track_id for t in first], [a.track_id])
        self.assertEqual(first[0].algorithm, "random")
        await self.repo.save_rating(123, a, 5)
        second = await self.provider.get_tracks(123, 3, set())
        self.assertEqual(second[0].algorithm, "popularity")
        self.assertEqual(await self.provider.get_tracks(123, 3, {a.track_id}), [])
        self.assertEqual(await self.provider.get_tracks(123, 0, set()), [])
        a.path.unlink()
        self.assertEqual(await self.provider.get_tracks(123, 3, set()), [])

    async def test_feedback_during_model_work_recomputes_before_returning(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        actual_rank = self.provider._rank
        calls = []

        def rank(*args):
            calls.append(args[0].revision)
            if len(calls) == 1:
                entered.set()
                release.wait(3)
            return actual_rank(*args)

        with patch.object(self.provider, "_rank", side_effect=rank):
            pending = asyncio.create_task(self.provider.get_tracks(123, 10, set()))
            try:
                await eventually(entered.is_set)
                await self.repo.save_rating(123, self.tracks[0], 1)
            finally:
                release.set()
            result = await pending
        self.assertGreaterEqual(len(calls), 2)
        self.assertNotIn(self.tracks[0].track_id, {t.track_id for t in result})

    async def test_model_failure_is_not_reported_as_cold_start(self):
        with patch("bot.recommendation_provider.PopularityRecommender.fit", side_effect=RuntimeError("fit failed")):
            with self.assertRaisesRegex(RuntimeError, "fit failed"):
                await self.provider.get_tracks(123, 3, set())
        self.assertEqual(len(await self.provider.get_tracks(123, 3, set())), 3)

    async def test_timeout_does_not_leak_late_results_or_shared_model_state(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        actual = self.provider._rank

        def rank(*args):
            entered.set()
            release.wait(3)
            return actual(*args)

        self.provider.REQUEST_TIMEOUT = 0.5
        with patch.object(self.provider, "_rank", side_effect=rank):
            try:
                with self.assertRaises(TimeoutError):
                    await self.provider.get_tracks(123, 3, set())
                self.assertTrue(entered.is_set())
            finally:
                release.set()
        self.provider.REQUEST_TIMEOUT = 3
        self.assertEqual(len(await self.provider.get_tracks(123, 3, set())), 3)

    async def test_future_backend_may_supply_a_real_database_id_without_using_internal_id(self):
        from dataclasses import replace
        from bot.repository import CatalogueTrack, RepositorySnapshot
        from unittest.mock import AsyncMock

        a = self.tracks[0]
        # A future persistent backend explicitly owns this ID; it is not the model ID.
        persistent = replace(a, database_id=901)
        snapshot = RepositorySnapshot(1, (CatalogueTrack(7, persistent, True),), ())
        backend = AsyncMock()
        backend.get_or_create_user.return_value = 10
        backend.snapshot.return_value = snapshot
        backend.revision.return_value = 1
        result = await RecommendationTrackProvider(backend).get_tracks(900000000000001, 3, set())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].track_id, a.track_id)
        self.assertEqual(result[0].database_id, 901)
        self.assertNotEqual(result[0].database_id, 7)
        self.assertEqual(result[0].algorithm, "random")
