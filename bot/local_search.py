"""Local catalogue search for slash commands; no database or playback ownership."""

import asyncio
import hashlib
import os
import time
from pathlib import Path

from bot.library import find_tracks, music_directory
from bot.queue import Track


def readable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.R_OK)


def selection_value(track: Track) -> str:
    """Discord choice values are limited to 100 characters; queue IDs are not."""
    if len(track.track_id) <= 100:
        return track.track_id
    return "local:" + hashlib.sha256(track.track_id.encode()).hexdigest()


class AmbiguousTrack(ValueError):
    def __init__(self, matches: list[Track]) -> None:
        super().__init__("Multiple tracks match. Select an autocomplete result or use the exact relative path.")
        self.matches = tuple(matches)


class LocalTrackSearch:
    CACHE_SECONDS = 5.0

    def __init__(self) -> None:
        self._tracks: tuple[Track, ...] = ()
        self._expires = 0.0
        self._loading: asyncio.Task[tuple[Track, ...]] | None = None

    async def _refresh(self) -> tuple[Track, ...]:
        def discover():
            root = music_directory()
            return tuple(Track(path.relative_to(root).as_posix(), path, path.stem, source="manual")
                         for path in find_tracks() if readable_file(path))

        self._tracks = await asyncio.to_thread(discover)
        self._expires = time.monotonic() + self.CACHE_SECONDS
        return self._tracks

    async def catalogue(self, *, fresh: bool = False) -> tuple[Track, ...]:
        if not fresh and time.monotonic() < self._expires:
            return self._tracks
        if self._loading is None or self._loading.done():
            self._loading = asyncio.create_task(self._refresh())
            # Autocomplete may time out while the shared discovery still completes.
            self._loading.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        return await asyncio.shield(self._loading)

    @staticmethod
    def _matches(tracks: tuple[Track, ...], query: str) -> list[Track]:
        query = query.strip().casefold()
        exact = [t for t in tracks if query in (
            t.track_id.casefold(), t.path.name.casefold(), t.title.casefold())]
        # A substring such as "3" also matches every .mp3 suffix. Exact matches
        # must restrict the result set, rather than only sorting ahead of those.
        matches = exact or [t for t in tracks if (
            query in t.title.casefold() or query in t.track_id.rsplit(".", 1)[0].casefold()
            or query == t.path.suffix.lstrip(".").casefold()
            or ("." in query and query in t.track_id.casefold())
        )]

        def rank(track):
            names = (track.track_id.casefold(), track.path.name.casefold(), track.title.casefold())
            score = 0 if query in names else 1 if any(n.startswith(query) for n in names) else 2
            return score, track.track_id.casefold(), track.track_id

        return sorted(matches, key=rank)

    async def search(self, query: str, limit: int = 25, *, fresh: bool = False) -> list[Track]:
        if limit <= 0:
            return []
        return self._matches(await self.catalogue(fresh=fresh), query)[:limit]

    async def resolve(self, query: str) -> Track:
        tracks = await self.catalogue(fresh=True)
        # A full relative path always wins over title/substring matching.
        exact = [track for track in tracks if track.track_id == query]
        if exact:
            return exact[0]
        if not query.strip():
            raise ValueError("Enter a track title or a relative path from /search.")
        selectors = [track for track in tracks if selection_value(track) == query]
        folded = query.strip().casefold()
        path_matches = [track for track in tracks if track.track_id.casefold() == folded]
        name_matches = [track for track in tracks
                        if folded in (track.title.casefold(), track.path.name.casefold())]
        matches = selectors or path_matches or name_matches or self._matches(tracks, query)
        if not matches:
            raise ValueError("No available track matches. Use /search or autocomplete to select a local file.")
        if len(matches) > 1:
            raise AmbiguousTrack(matches)
        return matches[0]
