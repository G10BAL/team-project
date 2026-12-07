"""Adapter from the existing popularity model to queue Track objects."""

import asyncio
import random
from dataclasses import dataclass, replace

from bot.library import find_tracks, music_directory
from bot.local_search import readable_file
from bot.queue import Track
from bot.repository import DataRepository, RepositorySnapshot
from recommender.popularity import PopularityRecommender


@dataclass(frozen=True)
class TrackRecommendation:
    track: Track
    score: float
    explanation: str


class RecommendationTrackProvider:
    REQUEST_TIMEOUT = 15.0

    def __init__(self, repository: DataRepository) -> None:
        self.repository = repository
        self._lock = asyncio.Lock()
        self._random = random.Random()

    async def _refresh_catalogue(self) -> None:
        def discover():
            root = music_directory()
            return [Track(path.relative_to(root).as_posix(), path, path.stem)
                    for path in find_tracks() if readable_file(path)]

        await self.repository.sync_catalogue(await asyncio.to_thread(discover))

    def _rank(self, snapshot: RepositorySnapshot, user_id: int, limit: int,
              exclude_track_ids: set[str]) -> list[TrackRecommendation]:
        by_id = {entry.internal_id: entry for entry in snapshot.tracks}
        excluded = {entry.internal_id for entry in snapshot.tracks
                    if entry.track.track_id in exclude_track_ids}
        tracks = [{"id": entry.internal_id, "title": entry.track.title,
                   "is_available": entry.is_available and readable_file(entry.track.path)}
                  for entry in snapshot.tracks]
        interactions = [{"user_id": row.user_id, "track_id": row.track_id,
                         "score": row.score, "skip_count": row.skip_count}
                        for row in snapshot.interactions]
        # A request-local model stays isolated even if a cancelled worker finishes late.
        model = PopularityRecommender()
        model.fit(tracks, interactions)
        ranked = model.recommend(user_id, k=len(tracks), exclude_track_ids=excluded)
        cold_start = not any(result.score > 0 for result in ranked)
        selected = (self._random.sample(ranked, min(limit, len(ranked))) if cold_start
                    else ranked[:limit])
        return [TrackRecommendation(
            replace(by_id[result.track_id].track, recommendation_list_id=None,
                    source="random" if cold_start else "recommendation",
                    algorithm="random" if cold_start else "popularity"),
            result.score,
            "No positive ratings among eligible tracks; random selection after exclusions."
            if cold_start else result.explanation,
        ) for result in selected]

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
                        return results
                    # Feedback changed during fit: refit rather than commit stale preferences.

    async def get_tracks(self, discord_user_id: int, limit: int,
                         exclude_track_ids: set[str]) -> list[Track]:
        return [result.track for result in await self.get_recommendations(
            discord_user_id, limit, exclude_track_ids)]
