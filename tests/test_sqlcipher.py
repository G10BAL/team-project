"""SQLCipher integration: configuration failures, wrong keys, encryption at rest, restart.

Two groups:

* ``SQLCipherConfigurationTests`` always run. They use ``FakeCipherDriver`` (a stand-in that only
  imitates SQLCipher's key semantics on top of sqlite3 and encrypts nothing) to prove the
  application logic: no fallback to plain SQLite, key never logged, wrong key refused.
* ``RealSQLCipherTests`` need the real ``sqlcipher3`` driver and verify actual encryption.
  Without the driver they are skipped; set ``RESONANCE_REQUIRE_SQLCIPHER=1`` (CI) to make a
  missing driver a failure instead of a silent skip.
"""

import hashlib
import logging
import os
import sqlite3
import sys
import tempfile
import traceback
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from bot import database
from bot.database import DatabaseConfigurationError, DatabaseKeyError, sqlcipher_key_setup
from bot.queue import Track
from bot.sqlite_repository import SQLiteRepository, create_repository

KEY = "correct horse 'battery' staple — ключ 🔑"
OTHER_KEY = "another-secret-passphrase"
DISCORD_ID = 900000000000000001
_real_connect = sqlite3.connect


@dataclass(frozen=True)
class Outcome:
    discord_user_id: int
    track: Track
    status: str
    listened_seconds: float
    event_id: str = field(default_factory=lambda: uuid4().hex)


class _FakeCipherConnection:
    """Imitates SQLCipher semantics for tests only: NOT encryption."""

    def __init__(self, path, **kwargs):
        self._path = Path(str(path))
        self._inner = _real_connect(str(path), **kwargs)
        self._key = ""
        self._unlocked = False

    def _unlock(self):
        if self._unlocked:
            return
        marker = Path(str(self._path) + ".fakekey")
        if marker.exists():
            if marker.read_text(encoding="utf-8") != self._key:
                raise sqlite3.DatabaseError("file is not a database")
        elif self._path.exists() and self._path.stat().st_size > 0:
            raise sqlite3.DatabaseError("file is not a database")  # an existing plaintext file
        else:
            marker.write_text(self._key, encoding="utf-8")
        self._unlocked = True

    def execute(self, sql, params=()):
        text = sql.strip()
        if text.upper().startswith("PRAGMA KEY"):
            self._key = text.split("=", 1)[1].strip()
            return self._inner.execute("SELECT 1")
        if text.upper() == "PRAGMA CIPHER_VERSION":
            return self._inner.execute("SELECT '4.5.0-fake'")
        self._unlock()
        return self._inner.execute(sql, params)

    def executescript(self, script):
        self._unlock()
        return self._inner.executescript(script)

    def __getattr__(self, name):
        return getattr(self._inner, name)


FakeCipherDriver = SimpleNamespace(connect=lambda target, **kw: _FakeCipherConnection(target, **kw))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.text = []

    def emit(self, record):
        self.text.append(record.getMessage() + (self.format(record) if record.exc_info else ""))


class TempDatabaseCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "data" / "resonance.db"
        self.environ = {"RESONANCE_DB_PATH": str(self.path), "RESONANCE_DB_KEY": KEY}
        self.a = Track("nested/a.mp3", Path("/music/nested/a.mp3"), "UniqueTitleAlpha")
        self.b = Track("b.mp3", Path("/music/b.mp3"), "b")


class SQLCipherConfigurationTests(TempDatabaseCase):
    def driver(self):
        return patch("bot.sqlite_repository.load_sqlcipher_driver", return_value=FakeCipherDriver)

    async def open_repo(self, environ=None):
        with self.driver():
            repo = create_repository(environ=environ or self.environ)
        await repo.open()
        self.addAsyncCleanup(repo.close)
        return repo

    async def test_missing_or_blank_key_fails_before_anything_is_created(self):
        for env in ({"RESONANCE_DB_PATH": str(self.path)},
                    {**self.environ, "RESONANCE_DB_KEY": ""},
                    {**self.environ, "RESONANCE_DB_KEY": "   "},
                    {**self.environ, "RESONANCE_DB_KEY": "a\x00b"}):
            with self.subTest(env=env), self.driver(), self.assertRaises(DatabaseConfigurationError) as ctx:
                create_repository(environ=env)
            self.assertIn("RESONANCE_DB_KEY", str(ctx.exception))
        self.assertFalse(self.path.parent.exists())

    async def test_missing_driver_fails_without_fallback(self):
        with patch.dict(sys.modules, {"sqlcipher3": None}):  # makes "import sqlcipher3" fail
            with self.assertRaises(DatabaseConfigurationError) as ctx:
                create_repository(environ=self.environ)
        self.assertIn("sqlcipher3", str(ctx.exception))
        self.assertFalse(self.path.parent.exists())

    async def test_a_driver_that_is_not_sqlcipher_is_refused(self):
        with patch("bot.sqlite_repository.load_sqlcipher_driver", return_value=sqlite3):
            repo = create_repository(environ=self.environ)
        with self.assertRaises(DatabaseConfigurationError) as ctx:
            await repo.open()
        self.assertIn("not SQLCipher", str(ctx.exception))
        self.assertTrue(not self.path.exists() or self.path.stat().st_size == 0)
        self.assertIsNone(repo._connection)

    async def test_create_repository_opens_nothing_and_uses_the_configured_path(self):
        with self.driver():
            repo = create_repository(environ=self.environ)
        self.assertIsInstance(repo, SQLiteRepository)
        self.assertEqual(Path(repo._path), self.path.resolve())
        self.assertFalse(self.path.parent.exists())

    async def test_wrong_key_is_refused_and_the_file_is_untouched(self):
        repo = await self.open_repo()
        await repo.save_rating(DISCORD_ID, self.a, 4)
        await repo.close()
        before = _sha(self.path)
        with self.driver():
            wrong = create_repository(environ={**self.environ, "RESONANCE_DB_KEY": OTHER_KEY})
        with self.assertRaises(DatabaseKeyError):
            await wrong.open()
        self.assertIsNone(wrong._connection)
        self.assertEqual(_sha(self.path), before)
        again = await self.open_repo()  # the right key still works
        self.assertEqual((await again.snapshot()).interactions[0].score, 4)

    async def test_existing_plaintext_database_is_never_opened_or_converted(self):
        self.path.parent.mkdir(parents=True)
        plain = _real_connect(self.path)
        plain.execute("CREATE TABLE secret (x TEXT)")
        plain.execute("INSERT INTO secret VALUES ('plain data')")
        plain.commit()
        plain.close()
        before = _sha(self.path)
        with self.driver():
            repo = create_repository(environ=self.environ)
        with self.assertRaises(DatabaseKeyError):
            await repo.open()
        self.assertEqual(_sha(self.path), before)

    async def test_plain_sqlite_connect_is_never_used_as_a_fallback(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("fell back to plain sqlite3.connect")

        with patch.object(database.sqlite3, "connect", forbidden):
            repo = await self.open_repo()
            await repo.save_rating(DISCORD_ID, self.a, 5)
        self.assertEqual(len((await repo.snapshot()).interactions), 1)

    async def test_key_is_quoted_as_an_sql_literal(self):
        statements = []

        class Spy:
            def execute(self, sql, *args):
                statements.append(sql)
                return SimpleNamespace(fetchone=lambda: ("4.5.0",))

        sqlcipher_key_setup("it's")(Spy())
        self.assertEqual(statements[0], "PRAGMA key = 'it''s'")

    async def test_key_never_appears_in_logs_errors_or_repr(self):
        capture = _LogCapture()
        root = logging.getLogger()
        previous = root.level
        root.addHandler(capture)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, capture)
        self.addCleanup(root.setLevel, previous)
        texts = []

        repo = await self.open_repo()
        texts.append(repr(repo))
        await repo.save_rating(DISCORD_ID, self.a, 4)
        await repo.close()
        with self.driver():
            wrong = create_repository(environ={**self.environ, "RESONANCE_DB_KEY": OTHER_KEY})
        try:
            await wrong.open()
        except DatabaseKeyError as exc:
            texts += [str(exc), repr(exc), "".join(traceback.format_exception(exc))]
        for env in ({"RESONANCE_DB_PATH": str(self.path)}, {**self.environ, "RESONANCE_DB_KEY": " "}):
            try:
                create_repository(environ=env)
            except DatabaseConfigurationError as exc:
                texts += [str(exc), "".join(traceback.format_exception(exc))]
        with patch.dict(sys.modules, {"sqlcipher3": None}):
            try:
                create_repository(environ=self.environ)
            except DatabaseConfigurationError as exc:
                texts += [str(exc), "".join(traceback.format_exception(exc))]
        texts += capture.text
        joined = "\n".join(texts)
        for secret in (KEY, OTHER_KEY, "battery", "staple"):
            self.assertNotIn(secret, joined)

    async def test_database_path_comes_from_the_environment(self):
        with self.driver():
            repo = create_repository(environ={**self.environ, "RESONANCE_DB_PATH": "/app/data/resonance.db"})
        self.assertEqual(Path(repo._path), Path("/app/data/resonance.db").resolve())


try:  # the real driver, if installed
    from sqlcipher3 import dbapi2 as _sqlcipher
except ImportError:
    _sqlcipher = None

if _sqlcipher is None and os.getenv("RESONANCE_REQUIRE_SQLCIPHER") == "1":
    class MissingDriverIsAFailure(unittest.TestCase):
        def test_sqlcipher3_must_be_installed(self):
            self.fail("RESONANCE_REQUIRE_SQLCIPHER=1 but the 'sqlcipher3' driver is not installed")


@unittest.skipIf(_sqlcipher is None, "sqlcipher3 is not installed: real SQLCipher tests skipped")
class RealSQLCipherTests(TempDatabaseCase):
    async def open_repo(self, key=KEY):
        repo = create_repository(environ={**self.environ, "RESONANCE_DB_KEY": key})
        await repo.open()
        self.addAsyncCleanup(repo.close)
        return repo

    def plain_read(self):
        connection = sqlite3.connect(self.path)
        try:
            return connection.execute("SELECT name FROM sqlite_master").fetchall()
        finally:
            connection.close()

    async def test_database_is_encrypted_at_rest(self):
        repo = await self.open_repo()
        await repo.sync_catalogue([self.a])
        await repo.save_rating(DISCORD_ID, self.a, 5)
        await repo.close()
        raw = self.path.read_bytes()
        self.assertFalse(raw.startswith(b"SQLite format 3\x00"))
        self.assertNotIn(b"UniqueTitleAlpha", raw)
        self.assertNotIn(b"ratings", raw)
        for sidecar in (Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")):
            if sidecar.exists():
                self.assertNotIn(b"UniqueTitleAlpha", sidecar.read_bytes())
        with self.assertRaises(sqlite3.DatabaseError):
            self.plain_read()

    async def test_cipher_is_active_and_wal_and_foreign_keys_are_on(self):
        repo = await self.open_repo()
        connection = repo._connection
        self.assertTrue(connection.execute("PRAGMA cipher_version").fetchone())
        self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    async def test_wrong_key_is_refused_without_modifying_the_file(self):
        repo = await self.open_repo()
        await repo.save_rating(DISCORD_ID, self.a, 3)
        await repo.close()
        before = _sha(self.path)
        wrong = create_repository(environ={**self.environ, "RESONANCE_DB_KEY": OTHER_KEY})
        with self.assertRaises(DatabaseKeyError):
            await wrong.open()
        self.assertEqual(_sha(self.path), before)
        self.assertEqual((await (await self.open_repo()).snapshot()).interactions[0].score, 3)

    async def test_missing_key_fails_even_though_an_encrypted_database_exists(self):
        repo = await self.open_repo()
        await repo.close()
        before = _sha(self.path)
        with self.assertRaises(DatabaseConfigurationError):
            create_repository(environ={"RESONANCE_DB_PATH": str(self.path)})
        self.assertEqual(_sha(self.path), before)

    async def test_plaintext_database_is_refused(self):
        self.path.parent.mkdir(parents=True)
        plain = sqlite3.connect(self.path)
        plain.execute("CREATE TABLE t (x)")
        plain.commit()
        plain.close()
        before = _sha(self.path)
        repo = create_repository(environ=self.environ)
        with self.assertRaises(DatabaseKeyError):
            await repo.open()
        self.assertEqual(_sha(self.path), before)

    async def test_data_survives_close_and_reopen(self):
        repo = await self.open_repo()
        await repo.sync_catalogue([self.a, self.b])
        await repo.save_rating(DISCORD_ID, self.a, 5)
        await repo.record_outcome(Outcome(DISCORD_ID, self.b, "skipped", 2))
        await repo.record_outcome(Outcome(DISCORD_ID, self.b, "stopped", 2))
        await repo.add_favourite(DISCORD_ID, self.a)
        list_id = await repo.save_recommendation_list(DISCORD_ID, "hybrid", [self.a])
        before = await repo.snapshot()
        await repo.close()
        for _ in range(2):  # repeated startup keeps everything
            reopened = await self.open_repo()
            after = await reopened.snapshot()
            self.assertEqual((after.revision, after.tracks, after.interactions),
                             (before.revision, before.tracks, before.interactions))
            self.assertEqual(await reopened.favourites(DISCORD_ID), (self.a.track_id,))
            self.assertEqual(len(await reopened.history(DISCORD_ID)), 2)
            self.assertIsInstance(list_id, int)
            await reopened.close()

    async def test_users_are_isolated_under_encryption(self):
        repo = await self.open_repo()
        await repo.save_rating(111, self.a, 5)
        await repo.save_rating(222, self.a, 1)
        await repo.record_outcome(Outcome(111, self.b, "skipped", 1))
        uid1, uid2 = await repo.get_or_create_user(111), await repo.get_or_create_user(222)
        rows = {(r.user_id, r.track_id): (r.score, r.skip_count) for r in (await repo.snapshot()).interactions}
        ids = {e.track.track_id: e.internal_id for e in (await repo.snapshot()).tracks}
        self.assertEqual(rows, {(uid1, ids[self.a.track_id]): (5, 0), (uid1, ids[self.b.track_id]): (None, 1),
                                (uid2, ids[self.a.track_id]): (1, 0)})
        self.assertEqual(await repo.history(222), ())

    async def test_failed_transaction_rolls_back_under_encryption(self):
        repo = await self.open_repo()
        original = repo._track
        calls = []

        def failing(connection, track):
            calls.append(track.track_id)
            if len(calls) == 2:
                raise RuntimeError("injected failure")
            return original(connection, track)

        repo._track = failing
        with self.assertRaises(RuntimeError):
            await repo.save_recommendation_list(DISCORD_ID, "popularity", [self.a, self.b])
        repo._track = original
        self.assertFalse(repo._connection.in_transaction)
        for table in ("users", "tracks", "recommendation_lists", "recommendation_items"):
            self.assertEqual(repo._connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
        await repo.save_rating(DISCORD_ID, self.a, 2)  # still usable
        self.assertEqual(repo._connection.execute("SELECT score FROM ratings").fetchone()[0], 2)

    async def test_catalogue_fields_round_trip_under_encryption(self):
        from bot.audio_metadata import AudioMetadata
        meta = AudioMetadata("art", "jazz", "calm", album="Blue", duration_seconds=215, file_hash="ab" * 32)
        repo = await self.open_repo()
        await repo.sync_catalogue([self.a], metadata={self.a.track_id: meta})
        await repo.close()
        (entry,) = (await (await self.open_repo()).snapshot()).tracks
        self.assertEqual(entry.metadata, meta)
        self.assertEqual(entry.track.database_id, entry.internal_id)

    async def test_keys_with_quotes_and_unicode_work(self):
        for number, key in enumerate(("it's", 'say "hi"', "żółć-ключ-🔑", "semi;colon -- comment")):
            with self.subTest(key=key):
                self.environ["RESONANCE_DB_PATH"] = str(self.path.with_name(f"keys{number}.db"))  # fresh file
                repo = await self.open_repo(key)
                await repo.save_rating(DISCORD_ID, self.a, 4)
                await repo.close()
                again = await self.open_repo(key)
                self.assertEqual((await again.snapshot()).interactions[0].score, 4)
                await again.close()


if __name__ == "__main__":
    unittest.main()