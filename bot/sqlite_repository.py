"""Persistent SQLite/SQLCipher-compatible implementation of ``DataRepository``.

* One connection, serialised by a lock and run in a worker thread, so the event loop is
  never blocked and every operation is one atomic transaction (rolled back on failure).
* All SQL is parameterized; values are never formatted into statements.
* Discord snowflakes are stored only as ``users.discord_id``. Everything else, including
  model inputs, uses the internal ``users.id`` / ``tracks.id``.
"""

import asyncio
import logging
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

from bot.audio_metadata import AudioMetadata
from bot.database import ConnectFunction, Connection, KeySetup, migrate, open_connection
from bot.library import music_directory
from bot.queue import Track
from bot.repository import CatalogueTrack, Interaction, RepositorySnapshot

if TYPE_CHECKING:
    from bot.player import PlaybackOutcome

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Onboarding:
    status: str = "pending"
    genres: tuple[str, ...] = ()
    completed_at: str | None = None


@dataclass(frozen=True)
class HistoryEntry:
    event_id: str
    track_id: str
    status: str
    listened_seconds: float
    created_at: str


def _discord_id(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("Discord user ID must be a positive integer")
    return value


class SQLiteRepository:
    """Durable repository; call ``await open()`` at startup and ``await close()`` at shutdown."""

    persistent = True

    def __init__(self, path: Path | str, *, connect: ConnectFunction | None = None,
                 key_setup: KeySetup | None = None) -> None:
        self._path = path
        self._connect = connect
        self._key_setup = key_setup
        self._lock = threading.Lock()
        self._connection: Connection | None = None

    # ---- lifecycle -------------------------------------------------------------------

    async def open(self) -> None:
        if self._connection is not None:
            return
        await asyncio.to_thread(self._open)

    def _open(self) -> None:
        connection = open_connection(self._path, connect=self._connect, key_setup=self._key_setup)
        try:
            migrate(connection)
        except BaseException:
            connection.close()
            raise
        self._connection = connection

    async def close(self) -> None:
        await asyncio.to_thread(self._close)

    def _close(self) -> None:
        with self._lock:
            connection, self._connection = self._connection, None
            if connection is None:
                return
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                LOG.warning("WAL checkpoint failed during shutdown", exc_info=True)
            finally:
                connection.close()

    async def __aenter__(self) -> "SQLiteRepository":
        await self.open()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # ---- transaction plumbing --------------------------------------------------------

    async def _run(self, work: Callable[[Connection], Any]) -> Any:
        return await asyncio.to_thread(self._execute, work)

    def _execute(self, work: Callable[[Connection], Any]) -> Any:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("Repository is not open")
            connection.execute("BEGIN IMMEDIATE")
            try:
                result = work(connection)
                connection.execute("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    # ---- helpers (run inside a transaction) ------------------------------------------

    @staticmethod
    def _bump(connection: Connection) -> None:
        connection.execute("UPDATE repository_state SET revision = revision + 1 WHERE id = 1")

    def _user(self, connection: Connection, discord_user_id: int) -> int:
        row = connection.execute("SELECT id FROM users WHERE discord_id = ?",
                                 (str(discord_user_id),)).fetchone()
        if row:
            return row[0]
        cursor = connection.execute(
            "INSERT INTO users (discord_id, pseudonym_id) VALUES (?, ?)",
            (str(discord_user_id), "P" + secrets.token_hex(6)))
        self._bump(connection)
        return cursor.lastrowid

    @staticmethod
    def _find_user(connection: Connection, discord_user_id: int) -> int | None:
        row = connection.execute("SELECT id FROM users WHERE discord_id = ?",
                                 (str(discord_user_id),)).fetchone()
        return row[0] if row else None

    def _track(self, connection: Connection, track: Track) -> int:
        row = connection.execute("SELECT id FROM tracks WHERE file_path = ?",
                                 (track.track_id,)).fetchone()
        if row:
            return row[0]
        # Unscanned entries (e.g. manual outcomes) stay unavailable until discovery.
        cursor = connection.execute(
            "INSERT INTO tracks (title, file_path, is_available) VALUES (?, ?, 0)",
            (track.title, track.track_id))
        self._bump(connection)
        return cursor.lastrowid

    # ---- DataRepository --------------------------------------------------------------

    async def sync_catalogue(self, tracks: Sequence[Track], *,
                             metadata: Mapping[str, AudioMetadata] | None = None) -> None:
        available = {track.track_id: track for track in tracks}

        def work(connection: Connection) -> None:
            changed = False
            for track_id, track in available.items():
                meta = (metadata.get(track_id, AudioMetadata()) if metadata is not None else None)
                row = connection.execute(
                    "SELECT id, title, artist, genre, tags, is_available FROM tracks WHERE file_path = ?",
                    (track_id,)).fetchone()
                if row is None:
                    meta = meta or AudioMetadata()
                    connection.execute(
                        "INSERT INTO tracks (title, artist, genre, tags, file_path, is_available)"
                        " VALUES (?, ?, ?, ?, ?, 1)",
                        (track.title, meta.artist, meta.genre, meta.tags, track_id))
                    changed = True
                    continue
                new = (track.title,
                       *((meta.artist, meta.genre, meta.tags) if meta is not None else row[2:5]), 1)
                if tuple(row[1:]) != new:
                    connection.execute(
                        "UPDATE tracks SET title = ?, artist = ?, genre = ?, tags = ?, is_available = ?"
                        " WHERE id = ?", (*new, row[0]))
                    changed = True
            for row_id, file_path in connection.execute(
                    "SELECT id, file_path FROM tracks WHERE is_available = 1").fetchall():
                if file_path not in available:
                    connection.execute("UPDATE tracks SET is_available = 0 WHERE id = ?", (row_id,))
                    changed = True
            if changed:
                self._bump(connection)

        await self._run(work)

    async def get_or_create_user(self, discord_user_id: int) -> int:
        discord_user_id = _discord_id(discord_user_id)
        return await self._run(lambda connection: self._user(connection, discord_user_id))

    async def snapshot(self) -> RepositorySnapshot:
        root = music_directory()

        def work(connection: Connection) -> RepositorySnapshot:
            revision = connection.execute(
                "SELECT revision FROM repository_state WHERE id = 1").fetchone()[0]
            tracks = tuple(
                CatalogueTrack(row[0], Track(row[1], root / row[1], row[2]), bool(row[6]),
                               AudioMetadata(row[3], row[4], row[5]))
                for row in connection.execute(
                    "SELECT id, file_path, title, artist, genre, tags, is_available"
                    " FROM tracks ORDER BY id"))
            interactions = tuple(
                Interaction(row[0], row[1], row[2], row[3])
                for row in connection.execute(
                    """SELECT k.user_id, k.track_id, r.score, COALESCE(s.skips, 0)
                       FROM (SELECT user_id, track_id FROM ratings
                             UNION
                             SELECT user_id, track_id FROM playback_events WHERE status = 'skipped') AS k
                       LEFT JOIN ratings AS r
                              ON r.user_id = k.user_id AND r.track_id = k.track_id
                       LEFT JOIN (SELECT user_id, track_id, COUNT(*) AS skips FROM playback_events
                                  WHERE status = 'skipped' GROUP BY user_id, track_id) AS s
                              ON s.user_id = k.user_id AND s.track_id = k.track_id
                       ORDER BY k.user_id, k.track_id"""))
            return RepositorySnapshot(revision, tracks, interactions)

        return await self._run(work)

    async def revision(self) -> int:
        return await self._run(lambda connection: connection.execute(
            "SELECT revision FROM repository_state WHERE id = 1").fetchone()[0])

    async def save_rating(self, discord_user_id: int, track: Track, score: int) -> None:
        if type(score) is not int or not 1 <= score <= 5:
            raise ValueError("Score must be an integer from 1 to 5")
        discord_user_id = _discord_id(discord_user_id)

        def work(connection: Connection) -> None:
            user_id, track_id = self._user(connection, discord_user_id), self._track(connection, track)
            cursor = connection.execute(
                """INSERT INTO ratings (user_id, track_id, score) VALUES (?, ?, ?)
                   ON CONFLICT (user_id, track_id) DO UPDATE
                       SET score = excluded.score, updated_at = datetime('now')
                       WHERE ratings.score != excluded.score""",
                (user_id, track_id, score))
            if cursor.rowcount > 0:
                self._bump(connection)

        await self._run(work)

    async def record_outcome(self, outcome: "PlaybackOutcome") -> None:
        discord_user_id = _discord_id(outcome.discord_user_id)

        def work(connection: Connection) -> None:
            if connection.execute("SELECT 1 FROM playback_events WHERE event_id = ?",
                                  (outcome.event_id,)).fetchone():
                return  # already delivered
            user_id, track_id = self._user(connection, discord_user_id), self._track(connection, outcome.track)
            connection.execute(
                """INSERT INTO playback_events (event_id, user_id, track_id, list_id, status, listened_seconds)
                   VALUES (?, ?, ?, (SELECT id FROM recommendation_lists WHERE id = ?), ?, ?)""",
                (outcome.event_id, user_id, track_id, outcome.track.recommendation_list_id,
                 outcome.status, float(outcome.listened_seconds)))
            self._bump(connection)

        await self._run(work)

    async def save_recommendation_list(self, discord_user_id: int, requested_algorithm: str,
                                       tracks: Sequence[Track]) -> int | None:
        """Persist one generated list; returns its ID, or None when it has no tracks."""
        discord_user_id = _discord_id(discord_user_id)
        if not tracks:
            return None

        def work(connection: Connection) -> int:
            user_id = self._user(connection, discord_user_id)
            first = tracks[0]
            list_id = connection.execute(
                """INSERT INTO recommendation_lists (user_id, algorithm, requested_algorithm, fallback_reason)
                   VALUES (?, ?, ?, ?)""",
                (user_id, first.algorithm or requested_algorithm, requested_algorithm,
                 first.fallback_reason)).lastrowid
            seen: set[int] = set()
            for track in tracks:
                track_id = self._track(connection, track)
                if track_id in seen:
                    continue
                seen.add(track_id)
                connection.execute(
                    "INSERT INTO recommendation_items (list_id, track_id, rank) VALUES (?, ?, ?)",
                    (list_id, track_id, len(seen)))
            return list_id

        return await self._run(work)

    # ---- favourites, onboarding, history ---------------------------------------------

    async def add_favourite(self, discord_user_id: int, track: Track) -> None:
        discord_user_id = _discord_id(discord_user_id)

        def work(connection: Connection) -> None:
            connection.execute("INSERT OR IGNORE INTO favourites (user_id, track_id) VALUES (?, ?)",
                               (self._user(connection, discord_user_id), self._track(connection, track)))

        await self._run(work)

    async def remove_favourite(self, discord_user_id: int, track: Track) -> None:
        discord_user_id = _discord_id(discord_user_id)

        def work(connection: Connection) -> None:
            connection.execute(
                """DELETE FROM favourites
                   WHERE user_id = (SELECT id FROM users WHERE discord_id = ?)
                     AND track_id = (SELECT id FROM tracks WHERE file_path = ?)""",
                (str(discord_user_id), track.track_id))

        await self._run(work)

    async def favourites(self, discord_user_id: int) -> tuple[str, ...]:
        discord_user_id = _discord_id(discord_user_id)
        return tuple(row[0] for row in await self._run(lambda connection: connection.execute(
            """SELECT t.file_path FROM favourites f
               JOIN users u ON u.id = f.user_id JOIN tracks t ON t.id = f.track_id
               WHERE u.discord_id = ? ORDER BY f.added_at, t.id""", (str(discord_user_id),)).fetchall()))

    async def get_onboarding(self, discord_user_id: int) -> Onboarding:
        discord_user_id = _discord_id(discord_user_id)

        def work(connection: Connection) -> Onboarding:
            row = connection.execute(
                """SELECT o.status, o.genres, o.completed_at FROM user_onboarding o
                   JOIN users u ON u.id = o.user_id WHERE u.discord_id = ?""",
                (str(discord_user_id),)).fetchone()
            return Onboarding(row[0], tuple((row[1] or "").split()), row[2]) if row else Onboarding()

        return await self._run(work)

    async def complete_onboarding(self, discord_user_id: int, genres: Sequence[str] = ()) -> None:
        discord_user_id = _discord_id(discord_user_id)
        if any(not isinstance(genre, str) or not genre or genre.split() != [genre] for genre in genres):
            raise ValueError("Genres must be non-empty strings without whitespace")

        def work(connection: Connection) -> None:
            connection.execute(
                """INSERT INTO user_onboarding (user_id, status, genres, completed_at)
                   VALUES (?, 'completed', ?, datetime('now'))
                   ON CONFLICT (user_id) DO UPDATE
                       SET status = 'completed', genres = excluded.genres, completed_at = datetime('now')""",
                (self._user(connection, discord_user_id), " ".join(genres)))

        await self._run(work)

    async def history(self, discord_user_id: int, limit: int = 50) -> tuple[HistoryEntry, ...]:
        discord_user_id = _discord_id(discord_user_id)
        if type(limit) is not int or limit < 0:
            raise ValueError("Limit must be a nonnegative integer")

        def work(connection: Connection) -> tuple[HistoryEntry, ...]:
            return tuple(HistoryEntry(*row) for row in connection.execute(
                """SELECT e.event_id, t.file_path, e.status, e.listened_seconds, e.created_at
                   FROM playback_events e
                   JOIN users u ON u.id = e.user_id JOIN tracks t ON t.id = e.track_id
                   WHERE u.discord_id = ? ORDER BY e.id DESC LIMIT ?""", (str(discord_user_id), limit)))

        return await self._run(work)
