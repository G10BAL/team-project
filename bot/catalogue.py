"""Shared full catalogue scan, independent of Discord and recommender models."""
import asyncio
from dataclasses import dataclass, replace
from bot.audio_metadata import AudioMetadataReader
from bot.library import find_tracks, music_directory
from bot.local_search import readable_file
from bot.queue import Track
from bot.repository import DataRepository


@dataclass(frozen=True)
class ScanResult:
    available: int
    new: int
    updated: int
    unavailable: int


class CatalogueScanner:
    def __init__(self, repository: DataRepository):
        self.repository = repository
        self.reader = AudioMetadataReader()
        self.lock = asyncio.Lock()

    async def scan(self) -> ScanResult:
        async with self.lock:
            def discover():
                root = music_directory()
                if not root.is_dir():
                    raise OSError("Music directory does not exist")
                tracks, metadata = [], {}
                for path in find_tracks():
                    if not path.resolve().is_relative_to(root.resolve()) or not readable_file(path):
                        continue
                    meta = self.reader.read(path, full=True)
                    if not readable_file(path):
                        continue
                    track = Track(path.relative_to(root).as_posix(), path, meta.title or path.stem)
                    tracks.append(track)
                    metadata[track.track_id] = replace(meta, title=None)
                self.reader.retain({track.path for track in tracks})
                return tracks, metadata

            tracks, metadata = await asyncio.to_thread(discover)
            before = {e.track.track_id: e for e in (await self.repository.snapshot()).tracks}
            await self.repository.sync_catalogue(tracks, metadata=metadata)
            ids = {track.track_id for track in tracks}
            return ScanResult(
                len(ids), len(ids - before.keys()),
                sum(t.track_id in before and (
                    not before[t.track_id].is_available
                    or before[t.track_id].track.title != t.title
                    or before[t.track_id].metadata != metadata[t.track_id]
                ) for t in tracks),
                sum(e.is_available and key not in ids for key, e in before.items()),
            )
