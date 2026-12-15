"""Local music discovery and repeat-safe shuffle selection."""

import os
import random
from pathlib import Path

SUPPORTED_EXTENSIONS = {".mp3", ".flac", ".wav", ".ogg", ".m4a", ".opus"}


def music_directory() -> Path:
    configured = os.getenv("BOT_MUSIC_DIRECTORY") or os.getenv("MUSIC_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if Path("/music").is_dir():
        return Path("/music")
    return Path(__file__).resolve().parent.parent / "music"


def find_tracks() -> list[Path]:
    root = music_directory()
    if not root.is_dir():
        return []
    return sorted(
        (path for path in root.rglob("*")
         if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
         and path.resolve().is_relative_to(root.resolve())),
        key=str,
    )


class ShuffleLibrary:
    """Use each available track once per shuffle cycle, when possible."""

    def __init__(self) -> None:
        self.remaining: list[Path] = []
        self.previous: Path | None = None

    def next_track(self) -> Path | None:
        available = find_tracks()
        if not available:
            self.remaining.clear()
            return None

        available_set = set(available)
        self.remaining = [path for path in self.remaining if path in available_set]

        if not self.remaining:
            self.remaining = available.copy()
            random.shuffle(self.remaining)
            if len(self.remaining) > 1 and self.remaining[-1] == self.previous:
                self.remaining[0], self.remaining[-1] = (
                    self.remaining[-1], self.remaining[0]
                )

        selected = self.remaining.pop()
        self.previous = selected
        return selected
