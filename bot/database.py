"""Database location, connection boundary and forward-only migrations.

The connection boundary is the single place where a SQLCipher driver plugs in (issue #17):
pass a DB-API ``connect`` callable (for example ``sqlcipher3.dbapi2.connect``) and a
``key_setup`` hook that runs before any other statement. Key policy is not decided here.
"""

import logging
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping

LOG = logging.getLogger(__name__)

DATABASE_DIRECTORY = Path(__file__).resolve().parent.parent / "database"
# Versions are applied in order; never edit a released file, add a new version instead.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (1, "initial_structure.sql"),
    (2, "migrations/002_runtime_persistence.sql"),
    (3, "migrations/003_catalogue_fields.sql"),
)
BUSY_TIMEOUT_MS = 5000

class DatabaseConfigurationError(RuntimeError):
    """The encrypted database cannot be opened as configured; there is no plain-SQLite fallback."""


class DatabaseKeyError(DatabaseConfigurationError):
    """The key does not unlock the database file."""


Connection = Any  # sqlite3.Connection or a SQLCipher-compatible equivalent
ConnectFunction = Callable[..., Connection]
KeySetup = Callable[[Connection], None]


def database_path(environ: Mapping[str, str] | None = None) -> Path:
    """RESONANCE_DB_PATH (``/app/data/resonance.db`` in Docker), else ``<repo>/data/resonance.db``.

    The default is anchored to the repository, never to the current working directory.
    """
    configured = (os.environ if environ is None else environ).get("RESONANCE_DB_PATH")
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


# ---- SQLCipher ----------------------------------------------------------------------------

def database_key(environ: Mapping[str, str] | None = None) -> str:
    """Return RESONANCE_DB_KEY or fail; the value is never logged or placed in messages."""
    key = (os.environ if environ is None else environ).get("RESONANCE_DB_KEY")
    if not key or not key.strip():
        raise DatabaseConfigurationError(
            "RESONANCE_DB_KEY is not set; refusing to open the database without encryption")
    if "\x00" in key:
        raise DatabaseConfigurationError("RESONANCE_DB_KEY must not contain NUL characters")
    return key


def load_sqlcipher_driver() -> Any:
    """Import the SQLCipher DB-API module (``sqlcipher3``); never substitutes plain sqlite3."""
    try:
        from sqlcipher3 import dbapi2
    except ImportError:
        raise DatabaseConfigurationError(
            "The SQLCipher driver 'sqlcipher3' is not installed; refusing to fall back to plain SQLite"
        ) from None
    return dbapi2


def sqlcipher_key_setup(key: str) -> KeySetup:
    """Build the ``key_setup`` hook: apply the key, prove SQLCipher is active, prove the key fits."""
    # PRAGMA key does not accept bound parameters, so the value is embedded as an SQL string
    # literal with quotes doubled. It is never logged and exceptions are raised without context.
    literal = "'" + key.replace("'", "''") + "'"

    def setup(connection: Connection) -> None:
        try:
            connection.execute(f"PRAGMA key = {literal}")
            if not connection.execute("PRAGMA cipher_version").fetchone():
                raise DatabaseConfigurationError(
                    "The configured database driver is not SQLCipher; refusing to open without encryption")
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()  # fails on a wrong key
        except DatabaseConfigurationError:
            raise
        except Exception:
            raise DatabaseKeyError(
                "Unable to unlock the database: RESONANCE_DB_KEY is wrong, or the file is not an "
                "encrypted SQLCipher database") from None

    return setup
