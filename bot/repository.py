"""Async data boundary (protocol) and the transient in-memory fallback.

Durable storage lives in ``bot.sqlite_repository.SQLiteRepository``."""

import asyncio
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Mapping, Protocol, Sequence

from bot.audio_metadata import AudioMetadata
from bot.queue import Track

if TYPE_CHECKING:
    from bot.player import PlaybackOutcome


@dataclass(frozen=True)
class CatalogueTrack:
    internal_id: int
    track: Track
    is_available: bool
    metadata: AudioMetadata = field(default_factory=AudioMetadata)


@dataclass(frozen=True)
class Interaction:
    user_id: int
    track_id: int
    score: int | None = None
    skip_count: int = 0


@dataclass(frozen=True)
class RepositorySnapshot:
    revision: int
    tracks: tuple[CatalogueTrack, ...]
    interactions: tuple[Interaction, ...]


class DataRepository(Protocol):
    """Adapters must implement atomic writes and consistent snapshots."""

    persistent: bool

    async def sync_catalogue(self, tracks: Sequence[Track], *,
                             metadata: Mapping[str, AudioMetadata] | None = None) -> None: ...
    async def get_or_create_user(self, discord_user_id: int) -> int: ...
    async def snapshot(self) -> RepositorySnapshot: ...
    async def revision(self) -> int: ...
    async def save_rating(self, discord_user_id: int, track: Track, score: int) -> None: ...
    async def record_outcome(self, outcome: "PlaybackOutcome") -> None: ...
    async def save_recommendation_list(self, discord_user_id: int, requested_algorithm: str,
                                       tracks: Sequence[Track]) -> int | None: ...


class InMemoryRepository:
    """Transient fallback with stable IDs until the process exits; nothing is persisted."""

    persistent = False

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._users: dict[int, int] = {}
        self._tracks: dict[str, CatalogueTrack] = {}
        self._interactions: dict[tuple[int, int], Interaction] = {}
        self._outcomes: dict[str, "PlaybackOutcome"] = {}
        self._revision = 0

    def _user(self, discord_user_id: int) -> int:
        if type(discord_user_id) is not int or discord_user_id <= 0:
            raise ValueError("Discord user ID must be a positive integer")
        if discord_user_id not in self._users:
            self._users[discord_user_id] = len(self._users) + 1
            self._revision += 1
        return self._users[discord_user_id]

    def _track(self, track: Track) -> CatalogueTrack:
        if track.track_id not in self._tracks:
            # Unscanned entries (e.g. manual outcomes) are unavailable until discovery.
            self._tracks[track.track_id] = CatalogueTrack(len(self._tracks) + 1, track, False)
            self._revision += 1
        return self._tracks[track.track_id]

    async def sync_catalogue(self, tracks: Sequence[Track], *,
                             metadata: Mapping[str, AudioMetadata] | None = None) -> None:
        available = {track.track_id: track for track in tracks}
        async with self._lock:
            for track in available.values():
                self._track(track)
            for track_id, entry in tuple(self._tracks.items()):
                updated = replace(entry, track=available.get(track_id, entry.track),
                                  is_available=track_id in available,
                                  metadata=(metadata.get(track_id, AudioMetadata())
                                            if metadata is not None and track_id in available
                                            else entry.metadata))
                if updated != entry:
                    self._tracks[track_id] = updated
                    self._revision += 1

    async def get_or_create_user(self, discord_user_id: int) -> int:
        async with self._lock:
            return self._user(discord_user_id)

    async def snapshot(self) -> RepositorySnapshot:
        async with self._lock:
            return RepositorySnapshot(self._revision, tuple(self._tracks.values()),
                                      tuple(self._interactions.values()))

    async def revision(self) -> int:
        async with self._lock:
            return self._revision

    async def save_rating(self, discord_user_id: int, track: Track, score: int) -> None:
        if type(score) is not int or not 1 <= score <= 5:
            raise ValueError("Score must be an integer from 1 to 5")
        async with self._lock:
            user_id, track_id = self._user(discord_user_id), self._track(track).internal_id
            key = (user_id, track_id)
            previous = self._interactions.get(key, Interaction(*key))
            updated = replace(previous, score=score)
            if updated != previous or key not in self._interactions:
                self._interactions[key] = updated
                self._revision += 1

    async def record_outcome(self, outcome: "PlaybackOutcome") -> None:
        async with self._lock:
            if outcome.event_id in self._outcomes:
                return
            user_id = self._user(outcome.discord_user_id)
            track_id = self._track(outcome.track).internal_id
            self._outcomes[outcome.event_id] = outcome
            if outcome.status == "skipped":
                key = (user_id, track_id)
                previous = self._interactions.get(key, Interaction(*key))
                self._interactions[key] = replace(previous, skip_count=previous.skip_count + 1)
            self._revision += 1

    async def save_recommendation_list(self, discord_user_id: int, requested_algorithm: str,
                                       tracks: Sequence[Track]) -> int | None:
        return None  # transient lists have no durable identity

    async def outcomes(self) -> tuple["PlaybackOutcome", ...]:
        """Inspect the transient event history; the player never polls this method."""
        async with self._lock:
            return tuple(self._outcomes.values())
