"""Embedded metadata is real evidence; paths and malformed files supply none."""

import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import TPE1
from mutagen.wave import WAVE

from bot.audio_metadata import AudioMetadata, AudioMetadataReader
from audio_fixtures import tagged_wav


class AudioMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.reader = AudioMetadataReader()

    def test_reads_real_wav_id3_artist_genre_and_custom_tags(self):
        track = tagged_wav(self.root, "a.wav", artist="Alpha", genre="rock", tags=["guitar", "live"])
        self.assertEqual(self.reader.read(track.path), AudioMetadata("Alpha", "rock", "guitar live"))

    def test_untagged_missing_and_invalid_files_do_not_invent_metadata(self):
        track = tagged_wav(self.root, "rock/Artist Alpha - song.wav")
        self.assertEqual(self.reader.read(track.path), AudioMetadata())
        track.path.unlink()
        self.assertEqual(self.reader.read(track.path), AudioMetadata())
        invalid = self.root / "rock.mp3"
        invalid.write_text("invalid audio")
        self.assertEqual(self.reader.read(invalid), AudioMetadata())

    def test_cache_refreshes_after_real_tag_changes(self):
        track = tagged_wav(self.root, "a.wav", artist="Alpha")
        self.assertEqual(self.reader.read(track.path).artist, "Alpha")
        with patch("bot.audio_metadata.mutagen.File", side_effect=AssertionError("cache miss")):
            self.assertEqual(self.reader.read(track.path).artist, "Alpha")
        audio = WAVE(track.path)
        audio.tags.add(TPE1(encoding=3, text=["A different artist"]))
        audio.save()
        self.assertEqual(self.reader.read(track.path).artist, "A different artist")
        self.reader.retain(set())
        self.assertEqual(self.reader._cache, {})

    def test_overlapping_disk_workers_can_read_and_prune_the_cache(self):
        tracks = [tagged_wav(self.root, f"{i}.wav", artist="Alpha") for i in range(12)]

        def scan(_):
            self.reader.retain({track.path for track in tracks})
            return [self.reader.read(track.path).artist for track in tracks]

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(scan, range(16)))
        self.assertTrue(all(result == ["Alpha"] * len(tracks) for result in results))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    def test_reads_real_flac_vorbis_comments(self):
        path = self.root / "actual.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                        "-t", "0.1", "-metadata", "artist=Alpha", "-metadata", "genre=jazz",
                        "-metadata", "tags=piano acoustic", str(path)], check=True, timeout=10)
        self.assertEqual(self.reader.read(path), AudioMetadata("Alpha", "jazz", "piano acoustic"))
