"""Track selection contract and local shuffle implementation."""

import asyncio
import random
from typing import Protocol

from bot.library import find_tracks, music_directory
from bot.queue import Track


class TrackProvider(Protocol):
    async def get_tracks(
        self, discord_user_id: int, limit: int, exclude_track_ids: set[str]
    ) -> list[Track]:
        """Return at most limit tracks; never return excluded or duplicate IDs."""
        ...


class RandomTrackProvider:
    """Each player owns its own shuffle cycle; concurrent requests are serialized."""

    def __init__(self) -> None:
        self._remaining: list[str] = []
        self._previous: str | None = None
        self._lock = asyncio.Lock()

    async def get_tracks(
        self, discord_user_id: int, limit: int, exclude_track_ids: set[str]
    ) -> list[Track]:
        if limit <= 0:
            return []
        async with self._lock:
            return await self._select(limit, set(exclude_track_ids))

    async def _select(self, limit: int, blocked: set[str]) -> list[Track]:
        def discover():
            root = music_directory()
            return {path.relative_to(root).as_posix(): path for path in find_tracks()}

        catalogue = await asyncio.to_thread(discover)
        self._remaining = [tid for tid in self._remaining if tid in catalogue]
        selected = []

        while len(selected) < limit:
            eligible = set(catalogue) - blocked
            if not eligible:
                break
            candidates = [tid for tid in self._remaining if tid in eligible]
            if not candidates:
                self._remaining = list(catalogue)
                random.shuffle(self._remaining)
                candidates = [tid for tid in self._remaining if tid in eligible]
            if len(candidates) > 1 and candidates[-1] == self._previous:
                candidates.pop()
            tid = candidates[-1]
            self._remaining.remove(tid)
            self._previous = tid
            blocked.add(tid)
            selected.append(Track(tid, catalogue[tid], catalogue[tid].stem, algorithm="random", source="random"))

        return selected
