"""Per-guild priority FIFO queue, independent of Discord and SQLite."""

from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

TrackSource = Literal["manual", "random", "recommendation"]


@dataclass(frozen=True)
class Track:
    track_id: str
    path: Path
    title: str
    database_id: int | None = None
    algorithm: str | None = None
    recommendation_list_id: int | None = None
    source: TrackSource = "random"
    requested_algorithm: str | None = None
    fallback_reason: str | None = None


class MusicQueue:
    MANUAL_LIMIT = 25
    AUTOMATIC_LIMIT = 3

    def __init__(self) -> None:
        self._tracks: deque[Track] = deque()

    def __len__(self) -> int:
        return len(self._tracks)

    @property
    def manual_count(self) -> int:
        return sum(track.source == "manual" for track in self._tracks)

    @property
    def automatic_count(self) -> int:
        return len(self) - self.manual_count

    def ids(self) -> set[str]:
        """Track membership for automatic exclusions, not queue entry identity."""
        return {track.track_id for track in self._tracks}

    def snapshot(self) -> tuple[Track, ...]:
        return tuple(self._tracks)

    def add(self, track: Track) -> bool:
        if track.source == "manual":
            if self.manual_count >= self.MANUAL_LIMIT:
                return False
            if self.promote(track.track_id) is not None:
                return True
            # Each deque position is an occurrence; manual track IDs may repeat.
            self._tracks.insert(self.manual_count, track)
        else:
            if track.track_id in self.ids() or self.automatic_count >= self.AUTOMATIC_LIMIT:
                return False
            self._tracks.append(track)
        return True

    def promote(self, track_id: str) -> Track | None:
        """Move an automatic entry to the manual FIFO, preserving DB/ML metadata."""
        if self.manual_count >= self.MANUAL_LIMIT:
            return None
        for index, track in enumerate(self._tracks):
            if track.track_id == track_id and track.source != "manual":
                manual = replace(track, source="manual")
                del self._tracks[index]
                self._tracks.insert(self.manual_count, manual)
                return manual
        return None

    def pop(self) -> Track | None:
        return self._tracks.popleft() if self._tracks else None

    def remove(self, position: int) -> Track | None:
        if not 1 <= position <= len(self._tracks):
            return None
        track = self._tracks[position - 1]
        del self._tracks[position - 1]
        return track

    def clear(self) -> int:
        count = len(self._tracks)
        self._tracks.clear()
        return count
