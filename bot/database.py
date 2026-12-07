"""Database location, connection boundary and forward-only migrations.

The connection boundary is the single place where a SQLCipher driver plugs in (issue #17):
pass a DB-API ``connect`` callable (for example ``sqlcipher3.dbapi2.connect``) and a
``key_setup`` hook that runs before any other statement. Key policy is not decided here.
"""

import logging
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable

LOG = logging.getLogger(__name__)

DATABASE_DIRECTORY = Path(__file__).resolve().parent.parent / "database"
# Versions are applied in order; never edit a released file, add a new version instead.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (1, "initial_structure.sql"),
    (2, "migrations/002_runtime_persistence.sql"),
)
BUSY_TIMEOUT_MS = 5000

Connection = Any  # sqlite3.Connection or a SQLCipher-compatible equivalent
ConnectFunction = Callable[..., Connection]
KeySetup = Callable[[Connection], None]


def database_path() -> Path:
    """RESONANCE_DB_PATH (``/app/data/resonance.db`` in Docker), else ``<repo>/data/resonance.db``.

    The default is anchored to the repository, never to the current working directory.
    """
    configured = os.getenv("RESONANCE_DB_PATH")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / "data" / "resonance.db"


def open_connection(path: Path | str, *, connect: ConnectFunction | None = None,
                    key_setup: KeySetup | None = None) -> Connection:
    """Open a configured autocommit connection; transactions are explicit (BEGIN/COMMIT)."""
    target = str(path)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    connection = (connect or sqlite3.connect)(
        target, isolation_level=None, check_same_thread=False)
    try:
        if key_setup is not None:
            key_setup(connection)  # must precede every other statement for SQLCipher
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("SQLite foreign key enforcement could not be enabled")
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal" and target != ":memory:":
            LOG.warning("WAL is not supported here (journal_mode=%s); continuing", mode)
    except BaseException:
        connection.close()
        raise
    return connection


def migrate(connection: Connection) -> list[int]:
    """Apply pending migrations; each runs in its own transaction. Safe to repeat."""
    connection.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version    INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL DEFAULT (datetime('now')))""")
    applied = {row[0] for row in connection.execute("SELECT version FROM schema_migrations")}
    newly_applied = []
    for version, filename in MIGRATIONS:
        if version in applied:
            continue
        sql = (DATABASE_DIRECTORY / filename).read_text(encoding="utf-8")
        script = (f"BEGIN IMMEDIATE;\n{sql}\n"
                  f"INSERT INTO schema_migrations (version) VALUES ({int(version)});\nCOMMIT;")
        try:
            connection.executescript(script)
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        newly_applied.append(version)
        LOG.info("Applied database migration %s", version)
    unknown = applied - {version for version, _ in MIGRATIONS}
    if unknown:
        raise RuntimeError(f"Database has newer migrations than this build: {sorted(unknown)}")
    return newly_applied
