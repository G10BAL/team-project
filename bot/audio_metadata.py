"""Read embedded audio tags only; never infer metadata from paths or titles."""

from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import mutagen


@dataclass(frozen=True)
class AudioMetadata:
    artist: str | None = None
    genre: str | None = None
    tags: str | None = None
    # Stored by the repository; filled in by the metadata extraction (not part of tag reading yet).
    album: str | None = None
    duration_seconds: int | None = None
    file_hash: str | None = None  # SHA-256, 64 lowercase hex characters


class AudioMetadataReader:
    """Worker-thread reader with a bounded-by-catalogue file fingerprint cache."""

    def __init__(self) -> None:
        self._cache: dict[Path, tuple[tuple[int, int], AudioMetadata]] = {}
        self._lock = Lock()

    @staticmethod
    def _text(value: object) -> str | None:
        value = getattr(value, "text", value)
        values = value if isinstance(value, (list, tuple)) else [value]
        parts = []
        for item in values:
            if isinstance(item, bytes):
                try:
                    item = item.decode("utf-8")
                except UnicodeDecodeError:
                    continue
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return " ".join(parts) or None

    def read(self, path: Path) -> AudioMetadata:
        try:
            stat = path.stat()
            fingerprint = (stat.st_mtime_ns, stat.st_size)
            with self._lock:
                cached = self._cache.get(path)
            if cached is not None and cached[0] == fingerprint:
                return cached[1]
            audio = mutagen.File(path)
            raw = {str(key).casefold(): value for key, value in (audio.tags or {}).items()} if audio else {}

            def first(*keys):
                for key in keys:
                    text = self._text(raw.get(key))
                    if text:
                        return text
                return None

            metadata = AudioMetadata(
                first("artist", "tpe1", "©art"),
                first("genre", "tcon", "©gen"),
                first("tags", "keywords", "txxx:tags", "txxx:keywords",
                      "----:com.apple.itunes:tags", "----:com.apple.itunes:keywords"),
            )
        except (OSError, mutagen.MutagenError, ValueError):
            # Missing tags, unsupported/corrupt audio and unreadable files provide no evidence.
            return AudioMetadata()
        with self._lock:
            self._cache[path] = (fingerprint, metadata)
        return metadata

    def retain(self, paths: set[Path]) -> None:
        # A timed-out asyncio request can leave its disk worker running.
        with self._lock:
            self._cache = {path: cached for path, cached in self._cache.items() if path in paths}
