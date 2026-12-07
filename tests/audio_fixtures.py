"""Disposable real audio/tag fixtures; no demo catalogue data is seeded."""

import wave
from pathlib import Path

from mutagen.id3 import TCON, TPE1, TXXX
from mutagen.wave import WAVE

from bot.queue import Track


def tagged_wav(root: Path, name: str, *, artist=None, genre=None, tags=None) -> Track:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(48000)
        audio.writeframes(b"\0\0" * 4800 * 2)
    if any(value is not None for value in (artist, genre, tags)):
        audio = WAVE(path)
        audio.add_tags()
        for frame, value in ((TPE1, artist), (TCON, genre)):
            if value is not None:
                audio.tags.add(frame(encoding=3, text=[value]))
        if tags is not None:
            audio.tags.add(TXXX(encoding=3, desc="TAGS", text=tags if isinstance(tags, list) else [tags]))
        audio.save()
    return Track(path.relative_to(root).as_posix(), path, path.stem)
