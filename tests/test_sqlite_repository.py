"""Persistent repository: initialization, migrations, foreign keys, rollback and close/reopen."""

import asyncio
import os
import sqlite3
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from bot import database
from bot.audio_metadata import AudioMetadata
from bot.queue import Track
from bot.recommendation_provider import RecommendationTrackProvider
from bot.sqlite_repository import SQLiteRepository

DISCORD_ID = 900000000000000001


@dataclass(frozen=True)
class Outcome:
    """Duck-typed stand-in for bot.player.PlaybackOutcome (which needs discord.py)."""
    discord_user_id: int
    track: Track
    status: str
    listened_seconds: float
    event_id: str = field(default_factory=lambda: uuid4().hex)


class SQLiteTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "nested" / "resonance.db"
        self.a = Track("nested/a.mp3", Path("/music/nested/a.mp3"), "a")
        self.b = Track("b.mp3", Path("/music/b.mp3"), "b")

    async def open(self) -> SQLiteRepository:
        repo = SQLiteRepository(self.path)
        await repo.open()
        self.addAsyncCleanup(repo.close)
        return repo

    def raw(self, sql: str, params=()):
        connection = sqlite3.connect(self.path)
        try:
            return connection.execute(sql, params).fetchall()
        finally:
            connection.close()


class InitializationTests(SQLiteTestCase):
    async def test_creates_missing_directory_schema_and_pragmas(self):
        repo = await self.open()
        self.assertTrue(self.path.is_file())
        tables = {row[0] for row in self.raw("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        self.assertTrue({"users", "tracks", "ratings", "favourites", "recommendation_lists",
                         "recommendation_items", "playback_events", "user_onboarding",
                         "repository_state", "schema_migrations", "v_experiment_export"} <= tables)
        self.assertEqual(self.raw("PRAGMA journal_mode")[0][0].lower(), "wal")
        connection = repo._connection
        self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    async def test_repeated_startup_is_idempotent_and_keeps_data(self):
        repo = await self.open()
        await repo.save_rating(DISCORD_ID, self.a, 4)
        await repo.close()
        for _ in range(2):
            repo = await self.open()
            await repo.close()
        self.assertEqual([row[0] for row in self.raw("SELECT version FROM schema_migrations ORDER BY version")],
                         [version for version, _ in database.MIGRATIONS])
        self.assertEqual(self.raw("SELECT score FROM ratings"), [(4,)])

    async def test_open_twice_and_close_twice_are_safe_and_use_after_close_fails(self):
        repo = await self.open()
        await repo.open()
        await repo.close()
        await repo.close()
        with self.assertRaises(RuntimeError):
            await repo.revision()

    async def test_database_path_uses_environment_and_never_the_working_directory(self):
        with patch.dict(os.environ, {"RESONANCE_DB_PATH": str(self.path)}):
            self.assertEqual(database.database_path(), self.path.resolve())
        with patch.dict(os.environ, {}, clear=True):
            default = database.database_path()
            self.assertTrue(default.is_absolute())
            self.assertEqual(default, Path(database.__file__).resolve().parent.parent / "data" / "resonance.db")
            with tempfile.TemporaryDirectory() as elsewhere:
                cwd = os.getcwd()
                os.chdir(elsewhere)
                try:
                    self.assertEqual(database.database_path(), default)  # independent of cwd
                finally:
                    os.chdir(cwd)

    async def test_key_setup_runs_before_any_other_statement(self):
        calls = []

        class Spy:
            def __init__(self, inner):
                self.inner = inner

            def execute(self, sql, *args):
                calls.append(sql.split()[0:2])
                return self.inner.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self.inner, name)

        def connect(target, **kwargs):
            return Spy(sqlite3.connect(target, **kwargs))

        connection = database.open_connection(
            self.path, connect=connect, key_setup=lambda conn: calls.append(["KEY"]))
        connection.close()
        self.assertEqual(calls[0], ["KEY"])

    async def test_failed_migration_rolls_back_and_is_not_recorded(self):
        broken = Path(self.temp.name) / "broken.sql"
        broken.write_text("CREATE TABLE half_done (id INTEGER);\nTHIS IS NOT SQL;", encoding="utf-8")
        connection = database.open_connection(self.path)
        try:
            with patch.object(database, "MIGRATIONS", ((1, str(broken)),)), \
                    patch.object(database, "DATABASE_DIRECTORY", Path("/")):
                with self.assertRaises(sqlite3.Error):
                    database.migrate(connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'half_done'").fetchall(), [])
            self.assertEqual(connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0], 0)
        finally:
            connection.close()

    async def test_newer_database_than_application_is_refused(self):
        repo = await self.open()
        await repo.close()
        connection = sqlite3.connect(self.path)
        try:
            with connection:
                connection.execute("INSERT INTO schema_migrations (version) VALUES (999)")
        finally:
            connection.close()
        with self.assertRaises(RuntimeError):
            await SQLiteRepository(self.path).open()


class MigrationTests(SQLiteTestCase):
    async def test_version_one_database_upgrades_without_losing_rows(self):
        connection = database.open_connection(self.path)
        with patch.object(database, "MIGRATIONS", database.MIGRATIONS[:1]):
            database.migrate(connection)
        connection.executescript("""
            INSERT INTO users (id, discord_id, pseudonym_id) VALUES (1, '111', 'P1');
            INSERT INTO tracks (id, title, file_path) VALUES (1, 't', 'a.mp3');
            INSERT INTO ratings (user_id, track_id, score) VALUES (1, 1, 5);
            INSERT INTO recommendation_lists (id, user_id, algorithm, experiment_id) VALUES (7, 1, 'tfidf', 'e1');
            INSERT INTO recommendation_items (list_id, track_id, rank) VALUES (7, 1, 1);
        """)
        connection.close()
        repo = await self.open()
        self.assertEqual(self.raw("SELECT id, algorithm, requested_algorithm, experiment_id FROM recommendation_lists"),
                         [(7, "tfidf", "tfidf", "e1")])
        self.assertEqual(self.raw("SELECT list_id, track_id, rank FROM recommendation_items"), [(7, 1, 1)])
        self.assertEqual(self.raw("SELECT score FROM ratings"), [(5,)])
        self.assertEqual(self.raw("SELECT is_available FROM tracks"), [(1,)])
        self.assertEqual(self.raw("SELECT pseudonym_id, rating FROM v_experiment_export"), [("P1", 5)])
        # The upgraded lists accept real model identifiers.
        await repo.save_recommendation_list(111, "hybrid", [self.a])
        self.assertEqual(self.raw("SELECT count(*) FROM recommendation_lists"), [(2,)])


class IntegrityTests(SQLiteTestCase):
    async def test_foreign_keys_and_constraints_are_enforced(self):
        repo = await self.open()
        conn = repo._connection
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO ratings (user_id, track_id, score) VALUES (99, 99, 3)")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO playback_events (event_id, user_id, track_id, status) VALUES ('e', 99, 99, 'finished')")
        await repo.save_rating(DISCORD_ID, self.a, 3)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE ratings SET score = 6")

    async def test_cascade_removes_a_users_data(self):
        repo = await self.open()
        await repo.save_rating(DISCORD_ID, self.a, 3)
        await repo.add_favourite(DISCORD_ID, self.a)
        await repo.record_outcome(Outcome(DISCORD_ID, self.a, "skipped", 1))
        repo._connection.execute("DELETE FROM users")
        for table in ("ratings", "favourites", "playback_events"):
            self.assertEqual(self.raw(f"SELECT count(*) FROM {table}"), [(0,)])

    async def test_failed_write_rolls_back_every_statement_of_the_transaction(self):
        repo = await self.open()
        original = repo._track
        calls = []

        def failing_track(connection, track):
            calls.append(track.track_id)
            if len(calls) == 2:
                raise sqlite3.OperationalError("injected failure")
            return original(connection, track)

        repo._track = failing_track
        with self.assertRaises(sqlite3.OperationalError):
            await repo.save_recommendation_list(DISCORD_ID, "popularity", [self.a, self.b])
        repo._track = original
        self.assertFalse(repo._connection.in_transaction)
        for table in ("users", "tracks", "recommendation_lists", "recommendation_items"):
            self.assertEqual(self.raw(f"SELECT count(*) FROM {table}"), [(0,)], table)
        self.assertEqual(await repo.revision(), 0)
        await repo.save_rating(DISCORD_ID, self.a, 2)  # connection is still usable
        self.assertEqual(self.raw("SELECT score FROM ratings"), [(2,)])

    async def test_validation_errors_write_nothing(self):
        repo = await self.open()
        for score in (0, 6, True, 1.2, "5", None):
            with self.subTest(score=score), self.assertRaises(ValueError):
                await repo.save_rating(DISCORD_ID, self.a, score)
        for uid in (0, -1, True, "111", None):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                await repo.get_or_create_user(uid)
        self.assertEqual(self.raw("SELECT count(*) FROM users"), [(0,)])
        self.assertEqual(self.raw("SELECT count(*) FROM tracks"), [(0,)])

    async def test_hostile_strings_are_stored_as_data(self):
        repo = await self.open()
        evil = Track("x'); DROP TABLE users;--.mp3", Path("/music/x.mp3"), "'; DELETE FROM tracks;--")
        await repo.sync_catalogue([evil], metadata={evil.track_id: AudioMetadata("a'--", "g\"", "t;")})
        await repo.save_rating(DISCORD_ID, evil, 5)
        snapshot = await repo.snapshot()
        self.assertEqual(snapshot.tracks[0].track.track_id, evil.track_id)
        self.assertEqual(snapshot.tracks[0].track.title, evil.title)
        self.assertEqual(snapshot.tracks[0].metadata.artist, "a'--")
        self.assertEqual(self.raw("SELECT count(*) FROM users"), [(1,)])


class RepositoryBehaviourTests(SQLiteTestCase):
    async def test_internal_user_ids_are_not_discord_snowflakes(self):
        repo = await self.open()
        uid = await repo.get_or_create_user(DISCORD_ID)
        self.assertEqual(await repo.get_or_create_user(DISCORD_ID), uid)
        self.assertNotEqual(uid, DISCORD_ID)
        other = await repo.get_or_create_user(DISCORD_ID + 1)
        self.assertEqual(sorted((uid, other)), [1, 2])
        await repo.save_rating(DISCORD_ID, self.a, 5)
        snapshot = await repo.snapshot()
        self.assertEqual({row.user_id for row in snapshot.interactions}, {uid})
        self.assertEqual(self.raw("SELECT discord_id FROM users WHERE id = ?", (uid,)), [(str(DISCORD_ID),)])
        self.assertTrue(self.raw("SELECT pseudonym_id FROM users")[0][0].startswith("P"))

    async def test_catalogue_availability_keeps_ids_and_history(self):
        repo = await self.open()
        await repo.sync_catalogue([self.a, self.b], metadata={"b.mp3": AudioMetadata("art", "jazz", "calm")})
        ids = {e.track.track_id: e.internal_id for e in (await repo.snapshot()).tracks}
        await repo.save_rating(DISCORD_ID, self.a, 5)
        await repo.sync_catalogue([self.b])
        missing = await repo.snapshot()
        self.assertFalse(next(e for e in missing.tracks if e.track.track_id == self.a.track_id).is_available)
        self.assertEqual(missing.interactions[0].score, 5)
        await repo.sync_catalogue([self.b, self.a])
        restored = await repo.snapshot()
        self.assertEqual({e.track.track_id: e.internal_id for e in restored.tracks}, ids)
        self.assertTrue(all(e.is_available for e in restored.tracks))
        b = next(e for e in restored.tracks if e.track.track_id == "b.mp3")
        self.assertEqual((b.metadata.artist, b.metadata.genre, b.metadata.tags), ("art", "jazz", "calm"))

    async def test_revision_changes_only_with_model_inputs(self):
        repo = await self.open()
        await repo.sync_catalogue([self.a])
        base = await repo.revision()
        await repo.sync_catalogue([self.a])
        self.assertEqual(await repo.revision(), base)
        await repo.save_rating(DISCORD_ID, self.a, 3)
        rated = await repo.revision()
        self.assertGreater(rated, base)
        await repo.save_rating(DISCORD_ID, self.a, 3)
        await repo.add_favourite(DISCORD_ID, self.a)
        await repo.save_recommendation_list(DISCORD_ID, "popularity", [self.a])
        self.assertEqual(await repo.revision(), rated)
        await repo.save_rating(DISCORD_ID, self.a, 4)
        self.assertGreater(await repo.revision(), rated)

    async def test_rating_update_skips_and_event_idempotency(self):
        repo = await self.open()
        first = Outcome(111, self.a, "skipped", 1)
        await repo.record_outcome(first)
        await repo.record_outcome(first)
        await repo.record_outcome(Outcome(111, self.a, "skipped", 2))
        for status in ("finished", "stopped", "error"):
            await repo.record_outcome(Outcome(111, self.a, status, 3))
        await repo.save_rating(111, self.a, 1)
        await repo.save_rating(111, self.a, 5)
        await repo.save_rating(222, self.a, 2)
        rows = {row.user_id: row for row in (await repo.snapshot()).interactions}
        one, two = await repo.get_or_create_user(111), await repo.get_or_create_user(222)
        self.assertEqual((rows[one].score, rows[one].skip_count), (5, 2))
        self.assertEqual((rows[two].score, rows[two].skip_count), (2, 0))
        self.assertEqual(self.raw("SELECT count(*) FROM playback_events"), [(5,)])

    async def test_only_skips_without_rating_create_an_interaction(self):
        repo = await self.open()
        await repo.record_outcome(Outcome(111, self.a, "finished", 9))
        self.assertEqual((await repo.snapshot()).interactions, ())
        await repo.record_outcome(Outcome(111, self.a, "skipped", 1))
        (row,) = (await repo.snapshot()).interactions
        self.assertEqual((row.score, row.skip_count), (None, 1))

    async def test_concurrent_updates_remain_consistent(self):
        repo = await self.open()
        events = [Outcome(111, self.a, "skipped", 0) for _ in range(20)]
        await asyncio.gather(*(repo.record_outcome(e) for e in events),
                             *(repo.save_rating(111, self.a, score) for score in range(1, 6)))
        (row,) = (await repo.snapshot()).interactions
        self.assertEqual(row.skip_count, 20)
        self.assertIn(row.score, range(1, 6))

    async def test_onboarding_favourites_and_history(self):
        repo = await self.open()
        self.assertEqual((await repo.get_onboarding(DISCORD_ID)).status, "pending")
        await repo.complete_onboarding(DISCORD_ID, ["jazz", "rock"])
        done = await repo.get_onboarding(DISCORD_ID)
        self.assertEqual((done.status, done.genres), ("completed", ("jazz", "rock")))
        self.assertIsNotNone(done.completed_at)
        with self.assertRaises(ValueError):
            await repo.complete_onboarding(DISCORD_ID, ["two words"])
        await repo.add_favourite(DISCORD_ID, self.a)
        await repo.add_favourite(DISCORD_ID, self.a)
        await repo.add_favourite(DISCORD_ID, self.b)
        self.assertEqual(sorted(await repo.favourites(DISCORD_ID)), ["b.mp3", "nested/a.mp3"])
        await repo.remove_favourite(DISCORD_ID, self.a)
        self.assertEqual(await repo.favourites(DISCORD_ID), ("b.mp3",))
        await repo.record_outcome(Outcome(DISCORD_ID, self.a, "finished", 30))
        await repo.record_outcome(Outcome(DISCORD_ID, self.b, "skipped", 2))
        history = await repo.history(DISCORD_ID)
        self.assertEqual([h.status for h in history], ["skipped", "finished"])
        self.assertEqual(len(await repo.history(DISCORD_ID, 1)), 1)
        self.assertEqual(await repo.history(DISCORD_ID + 5), ())


class PersistenceAcrossRestartTests(SQLiteTestCase):
    async def test_all_data_survives_close_and_reopen(self):
        repo = await self.open()
        await repo.sync_catalogue([self.a, self.b], metadata={"b.mp3": AudioMetadata("art", "jazz", "calm")})
        uid = await repo.get_or_create_user(DISCORD_ID)
        await repo.save_rating(DISCORD_ID, self.a, 5)
        await repo.record_outcome(Outcome(DISCORD_ID, self.b, "skipped", 2))
        await repo.add_favourite(DISCORD_ID, self.a)
        await repo.complete_onboarding(DISCORD_ID, ["jazz"])
        list_id = await repo.save_recommendation_list(
            DISCORD_ID, "hybrid", [Track("b.mp3", self.b.path, "b", algorithm="popularity",
                                         fallback_reason="No collaborative evidence")])
        before = await repo.snapshot()
        await repo.close()

        reopened = await self.open()
        after = await reopened.snapshot()
        self.assertEqual(after.revision, before.revision)
        self.assertEqual(after.tracks, before.tracks)
        self.assertEqual(after.interactions, before.interactions)
        self.assertEqual(await reopened.get_or_create_user(DISCORD_ID), uid)
        self.assertEqual(await reopened.favourites(DISCORD_ID), ("nested/a.mp3",))
        self.assertEqual((await reopened.get_onboarding(DISCORD_ID)).genres, ("jazz",))
        self.assertEqual(len(await reopened.history(DISCORD_ID)), 1)
        self.assertEqual(self.raw("SELECT id, algorithm, requested_algorithm, fallback_reason FROM recommendation_lists"),
                         [(list_id, "popularity", "hybrid", "No collaborative evidence")])
        self.assertEqual(self.raw("SELECT rank FROM recommendation_items WHERE list_id = ?", (list_id,)), [(1,)])

    async def test_recommendation_provider_persists_its_list_and_ratings_feed_the_next_run(self):
        music = Path(self.temp.name) / "music"
        music.mkdir()
        for name in ("one.mp3", "two.mp3", "three.mp3"):
            (music / name).write_bytes(b"x")
        with patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(music)}):
            repo = await self.open()
            first = await RecommendationTrackProvider(repo).get_recommendations(DISCORD_ID, 3, set())
            self.assertEqual(len(first), 3)
            list_ids = {r.track.recommendation_list_id for r in first}
            self.assertEqual(len(list_ids), 1)
            self.assertIsInstance(list_ids.pop(), int)
            self.assertEqual(self.raw("SELECT count(*) FROM recommendation_items"), [(3,)])
            await repo.save_rating(DISCORD_ID, first[0].track, 5)
            await repo.close()

            reopened = await self.open()
            second = await RecommendationTrackProvider(reopened).get_recommendations(DISCORD_ID, 3, set())
            self.assertEqual(len(second), 3)
            self.assertEqual(self.raw("SELECT score FROM ratings"), [(5,)])
            self.assertEqual(self.raw("SELECT count(*) FROM recommendation_lists"), [(2,)])

    async def test_provider_still_works_when_saving_the_list_fails(self):
        music = Path(self.temp.name) / "music"
        music.mkdir()
        (music / "one.mp3").write_bytes(b"x")
        with patch.dict(os.environ, {"BOT_MUSIC_DIRECTORY": str(music)}):
            repo = await self.open()

            async def broken(*args, **kwargs):
                raise sqlite3.OperationalError("disk full")

            repo.save_recommendation_list = broken
            with self.assertLogs("bot.recommendation_provider", level="ERROR"):
                result = await RecommendationTrackProvider(repo).get_recommendations(DISCORD_ID, 3, set())
            self.assertEqual(len(result), 1)
            self.assertIsNone(result[0].track.recommendation_list_id)


HASH_A = "a" * 64
HASH_B = "0123456789abcdef" * 4


class CatalogueFieldTests(SQLiteTestCase):
    async def test_extended_catalogue_fields_are_stored_and_returned(self):
        repo = await self.open()
        meta = AudioMetadata("art", "jazz", "calm", album="Blue", duration_seconds=215, file_hash=HASH_A)
        await repo.sync_catalogue([self.a], metadata={self.a.track_id: meta})
        (entry,) = (await repo.snapshot()).tracks
        self.assertEqual(entry.metadata, meta)
        self.assertTrue(entry.is_available)
        self.assertEqual(self.raw("SELECT album, duration_seconds, file_hash FROM tracks"),
                         [("Blue", 215, HASH_A)])

    async def test_changed_fields_bump_revision_and_unchanged_fields_do_not(self):
        repo = await self.open()
        meta = AudioMetadata(album="Blue", duration_seconds=215, file_hash=HASH_A)
        await repo.sync_catalogue([self.a], metadata={self.a.track_id: meta})
        base = await repo.revision()
        await repo.sync_catalogue([self.a], metadata={self.a.track_id: meta})
        self.assertEqual(await repo.revision(), base)
        await repo.sync_catalogue([self.a], metadata={
            self.a.track_id: AudioMetadata(album="Blue", duration_seconds=215, file_hash=HASH_B)})
        self.assertGreater(await repo.revision(), base)
        self.assertEqual(self.raw("SELECT file_hash FROM tracks"), [(HASH_B,)])

    async def test_sync_without_metadata_keeps_stored_fields(self):
        repo = await self.open()
        meta = AudioMetadata("art", album="Blue", duration_seconds=10, file_hash=HASH_A)
        await repo.sync_catalogue([self.a], metadata={self.a.track_id: meta})
        await repo.sync_catalogue([self.a])
        (entry,) = (await repo.snapshot()).tracks
        self.assertEqual(entry.metadata, meta)

    async def test_malformed_fields_are_rejected_and_roll_back_the_whole_sync(self):
        repo = await self.open()
        good = AudioMetadata(album="ok", duration_seconds=5, file_hash=HASH_A)
        for bad in (AudioMetadata(duration_seconds=0), AudioMetadata(duration_seconds=-3),
                    AudioMetadata(duration_seconds=1.5), AudioMetadata(duration_seconds=True),
                    AudioMetadata(file_hash="A" * 64), AudioMetadata(file_hash="abc"),
                    AudioMetadata(file_hash="g" * 64)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await repo.sync_catalogue([self.a, self.b], metadata={
                    self.a.track_id: good, self.b.track_id: bad})
        self.assertEqual(self.raw("SELECT count(*) FROM tracks"), [(0,)])
        self.assertEqual(await repo.revision(), 0)

    async def test_database_constraints_also_reject_malformed_hash(self):
        repo = await self.open()
        with self.assertRaises(sqlite3.IntegrityError):
            repo._connection.execute("INSERT INTO tracks (title, file_path, file_hash) VALUES ('t', 'x', 'XYZ')")

    async def test_availability_flag_is_kept_in_the_snapshot(self):
        repo = await self.open()
        await repo.sync_catalogue([self.a, self.b])
        await repo.sync_catalogue([self.b])
        flags = {e.track.track_id: e.is_available for e in (await repo.snapshot()).tracks}
        self.assertEqual(flags, {self.a.track_id: False, self.b.track_id: True})

    async def test_version_two_database_upgrades_to_catalogue_fields_without_data_loss(self):
        connection = database.open_connection(self.path)
        with patch.object(database, "MIGRATIONS", database.MIGRATIONS[:2]):
            database.migrate(connection)
        connection.executescript("""
            INSERT INTO tracks (id, title, artist, file_path, duration_seconds) VALUES (4, 't', 'art', 'a.mp3', 90);
            INSERT INTO users (id, discord_id, pseudonym_id) VALUES (1, '111', 'P1');
            INSERT INTO ratings (user_id, track_id, score) VALUES (1, 4, 3);
        """)
        connection.close()
        await self.open()
        self.assertEqual(self.raw("SELECT id, artist, duration_seconds, album, file_hash, is_available FROM tracks"),
                         [(4, "art", 90, None, None, 1)])
        self.assertEqual(self.raw("SELECT score FROM ratings"), [(3,)])
        self.assertEqual([row[0] for row in self.raw("SELECT version FROM schema_migrations ORDER BY 1")], [1, 2, 3])


class IdentifierAndStatusTests(SQLiteTestCase):
    async def test_track_identifiers_path_stays_track_id_and_numeric_id_is_database_id(self):
        repo = await self.open()
        await repo.sync_catalogue([self.a, self.b])
        entries = (await repo.snapshot()).tracks
        for entry in entries:
            self.assertIsInstance(entry.internal_id, int)
            self.assertEqual(entry.track.database_id, entry.internal_id)
            self.assertIsInstance(entry.track.track_id, str)
        self.assertEqual({e.track.track_id for e in entries}, {"nested/a.mp3", "b.mp3"})
        self.assertEqual(self.raw("SELECT id, file_path FROM tracks ORDER BY id"),
                         [(e.internal_id, e.track.track_id) for e in entries])

    async def test_discord_id_is_int_in_python_and_text_in_the_database(self):
        repo = await self.open()
        uid = await repo.get_or_create_user(DISCORD_ID)
        self.assertIsInstance(uid, int)
        self.assertEqual(self.raw("SELECT typeof(discord_id), discord_id FROM users"),
                         [("text", str(DISCORD_ID))])
        self.assertNotEqual(uid, DISCORD_ID)

    async def test_only_skipped_increments_skip_count(self):
        repo = await self.open()
        for status in ("finished", "stopped", "error"):
            await repo.record_outcome(Outcome(111, self.a, status, 5))
        self.assertEqual((await repo.snapshot()).interactions, ())
        await repo.record_outcome(Outcome(111, self.a, "skipped", 1))
        (row,) = (await repo.snapshot()).interactions
        self.assertEqual(row.skip_count, 1)
        self.assertEqual(self.raw("SELECT status FROM playback_events ORDER BY id"),
                         [("finished",), ("stopped",), ("error",), ("skipped",)])

    async def test_unknown_status_is_rejected_and_rolled_back(self):
        repo = await self.open()
        with self.assertRaises(sqlite3.IntegrityError):
            await repo.record_outcome(Outcome(111, self.a, "paused", 5))
        for table in ("users", "tracks", "playback_events"):
            self.assertEqual(self.raw(f"SELECT count(*) FROM {table}"), [(0,)], table)

    async def test_event_id_is_unique_per_playback(self):
        repo = await self.open()
        event = Outcome(111, self.a, "skipped", 1)
        await repo.record_outcome(event)
        await repo.record_outcome(event)
        self.assertEqual(self.raw("SELECT count(*) FROM playback_events"), [(1,)])
        with self.assertRaises(sqlite3.IntegrityError):
            repo._connection.execute(
                "INSERT INTO playback_events (event_id, user_id, track_id, status) VALUES (?, 1, 1, 'skipped')",
                (event.event_id,))

    async def test_algorithm_names_are_validated(self):
        repo = await self.open()
        for name in ("popularity", "content_based", "collaborative", "hybrid"):
            self.assertIsInstance(await repo.save_recommendation_list(111, name, [self.a]), int)
        random_fallback = Track("b.mp3", self.b.path, "b", algorithm="random", fallback_reason="cold start")
        self.assertIsInstance(await repo.save_recommendation_list(111, "hybrid", [random_fallback]), int)
        for bad in ("baseline", "tfidf", "", "Popularity"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await repo.save_recommendation_list(111, bad, [self.a])
        with self.assertRaises(ValueError):
            await repo.save_recommendation_list(111, "hybrid", [Track("c.mp3", self.b.path, "c", algorithm="bogus")])
        self.assertEqual(self.raw("SELECT algorithm, requested_algorithm FROM recommendation_lists ORDER BY id"),
                         [("popularity", "popularity"), ("content_based", "content_based"),
                          ("collaborative", "collaborative"), ("hybrid", "hybrid"), ("random", "hybrid")])


class UserIsolationTests(SQLiteTestCase):
    async def test_two_users_never_see_each_others_data(self):
        repo = await self.open()
        await repo.sync_catalogue([self.a, self.b])
        one, two = 111, 222
        await repo.save_rating(one, self.a, 5)
        await repo.save_rating(two, self.a, 1)
        await repo.record_outcome(Outcome(one, self.b, "skipped", 1))
        await repo.record_outcome(Outcome(two, self.a, "finished", 99))
        await repo.add_favourite(one, self.a)
        await repo.complete_onboarding(two, ["jazz"])
        await repo.save_recommendation_list(one, "popularity", [self.a])

        self.assertEqual(await repo.favourites(one), (self.a.track_id,))
        self.assertEqual(await repo.favourites(two), ())
        self.assertEqual([h.track_id for h in await repo.history(one)], [self.b.track_id])
        self.assertEqual([h.status for h in await repo.history(two)], ["finished"])
        self.assertEqual((await repo.get_onboarding(one)).status, "pending")
        self.assertEqual((await repo.get_onboarding(two)).genres, ("jazz",))
        uid1, uid2 = await repo.get_or_create_user(one), await repo.get_or_create_user(two)
        by_user = {}
        for row in (await repo.snapshot()).interactions:
            by_user.setdefault(row.user_id, {})[row.track_id] = (row.score, row.skip_count)
        ids = {e.track.track_id: e.internal_id for e in (await repo.snapshot()).tracks}
        self.assertEqual(by_user[uid1], {ids["nested/a.mp3"]: (5, 0), ids["b.mp3"]: (None, 1)})
        self.assertEqual(by_user[uid2], {ids["nested/a.mp3"]: (1, 0)})
        self.assertEqual(self.raw("SELECT user_id FROM recommendation_lists"), [(uid1,)])

    async def test_changing_one_users_rating_does_not_touch_the_other(self):
        repo = await self.open()
        await repo.save_rating(111, self.a, 5)
        await repo.save_rating(222, self.a, 2)
        await repo.save_rating(111, self.a, 3)
        ratings = {r[0]: r[1] for r in self.raw(
            "SELECT u.discord_id, r.score FROM ratings r JOIN users u ON u.id = r.user_id")}
        self.assertEqual(ratings, {"111": 3, "222": 2})

    async def test_deleting_one_user_leaves_the_other_intact(self):
        repo = await self.open()
        await repo.save_rating(111, self.a, 5)
        await repo.save_rating(222, self.a, 2)
        repo._connection.execute("DELETE FROM users WHERE discord_id = '111'")
        self.assertEqual(self.raw("SELECT score FROM ratings"), [(2,)])


if __name__ == "__main__":
    unittest.main()