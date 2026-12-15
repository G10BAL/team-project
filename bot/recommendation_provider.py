"""Adapter from the original recommendation models to queue Track objects."""

import asyncio
import logging
import random
from dataclasses import dataclass, replace

from bot.audio_metadata import AudioMetadataReader
from bot.library import find_tracks, music_directory
from bot.local_search import readable_file
from bot.queue import Track
from bot.repository import DataRepository, RepositorySnapshot
from recommender import (
    CollaborativeRecommender, ContentBasedRecommender, HybridRecommender, PopularityRecommender,
)

LOG = logging.getLogger(__name__)

ALGORITHM_LABELS = {
    "popularity": "Popularity",
    "content_based": "Content-Based",
    "collaborative": "Collaborative Filtering",
    "hybrid": "Hybrid",
}
MODEL_TYPES = {
    "popularity": PopularityRecommender,
    "content_based": ContentBasedRecommender,
    "collaborative": CollaborativeRecommender,
    "hybrid": HybridRecommender,
}


@dataclass(frozen=True)
class TrackRecommendation:
    track: Track
    score: float
    explanation: str


class RecommendationTrackProvider:
    REQUEST_TIMEOUT = 15.0

    def __init__(self, repository: DataRepository, algorithm: str = "popularity") -> None:
        if algorithm not in MODEL_TYPES:
            raise ValueError("Unknown recommendation algorithm")
        self.algorithm = algorithm
        self._metadata = AudioMetadataReader()
        self.repository = repository
        self._lock = asyncio.Lock()
        self._random = random.Random()

    async def _refresh_catalogue(self) -> None:
        def discover():
            root = music_directory()
            paths = [path for path in find_tracks() if readable_file(path)]
            metadata = {path: self._metadata.read(path, full=True) for path in paths}
            tracks = [Track(path.relative_to(root).as_posix(), path, metadata[path].title or path.stem)
                      for path in paths]
            self._metadata.retain({track.path for track in tracks})
            return tracks, {track.track_id: replace(metadata[track.path], title=None) for track in tracks}

        tracks, metadata = await asyncio.to_thread(discover)
        await self.repository.sync_catalogue(tracks, metadata=metadata)

    def _rank(self, snapshot: RepositorySnapshot, user_id: int, limit: int,
              exclude_track_ids: set[str]) -> list[TrackRecommendation]:
        by_id = {entry.internal_id: entry for entry in snapshot.tracks}
        excluded = {entry.internal_id for entry in snapshot.tracks
                    if entry.track.track_id in exclude_track_ids}
        tracks = [{"id": entry.internal_id, "title": entry.track.title,
                   "is_available": entry.is_available and readable_file(entry.track.path),
                   "artist": entry.metadata.artist, "genre": entry.metadata.genre,
                   "tags": entry.metadata.tags}
                  for entry in snapshot.tracks]
        interactions = [{"user_id": row.user_id, "track_id": row.track_id,
                         "score": row.score, "skip_count": row.skip_count}
                        for row in snapshot.interactions]
        # Every fit uses the team lead's model, isolated from cancelled requests.
        model = MODEL_TYPES[self.algorithm]()
        model.fit(tracks, interactions)
        ranked = model.recommend(user_id, k=len(tracks), exclude_track_ids=excluded)
        reason = None
        if not ranked and self.algorithm in ("content_based", "collaborative"):
            reason = ("No eligible Content-Based results from available metadata and positive ratings."
                      if self.algorithm == "content_based" else
                      "Insufficient eligible user-kNN evidence from overlapping neighbour ratings.")
            model = PopularityRecommender()
            model.fit(tracks, interactions)
            ranked = model.recommend(user_id, k=len(tracks), exclude_track_ids=excluded)
        if ranked and self.algorithm == "hybrid" and ranked[0].algorithm_used != "hybrid":
            reason = {
                "content_based": "No collaborative evidence; Hybrid used Content-Based.",
                "collaborative": "No content-based evidence; Hybrid used Collaborative Filtering.",
                "popularity": "No collaborative or content-based evidence; Hybrid used Popularity.",
            }[ranked[0].algorithm_used]
        # Supported zero-valued CF predictions remain CF. Only zero-count popularity
        # needs the explicit random policy; use its complete, already-filtered pool.
        cold_start = bool(ranked) and ranked[0].algorithm_used == "popularity" and not any(
            result.score > 0 for result in ranked)
        if cold_start:
            cold_reason = "No positive ratings among eligible tracks; random selection after exclusions."
            reason = f"{reason} {cold_reason}" if reason else cold_reason
            selected = self._random.sample(ranked, min(limit, len(ranked)))
        else:
            selected = ranked[:limit]
        return [TrackRecommendation(
            replace(by_id[result.track_id].track, recommendation_list_id=None,
                    source="random" if cold_start else "recommendation",
                    algorithm="random" if cold_start else result.algorithm_used,
                    requested_algorithm=self.algorithm, fallback_reason=reason),
            result.score,
            f"{reason} {result.explanation}" if reason and not cold_start else
            reason if cold_start else result.explanation,
        ) for result in selected]

    async def _persist(self, discord_user_id: int,
                       results: list[TrackRecommendation]) -> list[TrackRecommendation]:
        """Record the generated list; a storage failure must not stop playback."""
        try:
            list_id = await self.repository.save_recommendation_list(
                discord_user_id, self.algorithm, [result.track for result in results])
        except Exception:
            LOG.exception("Unable to persist the recommendation list")
            return results
        if type(list_id) is not int:
            return results
        return [replace(result, track=replace(result.track, recommendation_list_id=list_id))
                for result in results]

    async def get_recommendations(self, discord_user_id: int, limit: int,
                                  exclude_track_ids: set[str]) -> list[TrackRecommendation]:
        if type(limit) is not int or limit < 0:
            raise ValueError("Limit must be a nonnegative integer")
        if limit == 0:
            return []
        exclusions = set(exclude_track_ids)
        async with asyncio.timeout(self.REQUEST_TIMEOUT):
            async with self._lock:
                await self._refresh_catalogue()
                user_id = await self.repository.get_or_create_user(discord_user_id)
                while True:
                    snapshot = await self.repository.snapshot()
                    results = await asyncio.to_thread(self._rank, snapshot, user_id, limit, exclusions)
                    if snapshot.revision == await self.repository.revision():
                        return await self._persist(discord_user_id, results)
                    # Feedback changed during fit: refit rather than commit stale preferences.

    async def get_tracks(self, discord_user_id: int, limit: int,
                         exclude_track_ids: set[str]) -> list[Track]:
        return [result.track for result in await self.get_recommendations(
            discord_user_id, limit, exclude_track_ids)]
