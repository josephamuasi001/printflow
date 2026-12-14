"""SQLite engine with PrintFlow's required connection settings.

Every new connection is configured and then *checked*. If SQLite refuses a
setting (for example WAL mode on a network drive), the connection is rejected
with ``DatabaseConfigurationError`` instead of silently running in a weaker,
less crash-safe mode.

Transactions: Python's sqlite3 driver normally decides on its own when to
start and commit transactions, and it commits before statements like
CREATE TABLE. That breaks atomic migrations: in Phase 3 testing, a failed
migration left a half-created schema. So the driver's transaction handling is
switched off (``isolation_level = None``) and SQLAlchemy sends ``BEGIN``
itself. This is the approach documented by SQLAlchemy for pysqlite.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import URL

BUSY_TIMEOUT_MS = 5000

# Name of a connection execution option choosing how transactions start:
#   DEFERRED  - default; takes the write lock only when the first write happens
#   IMMEDIATE - takes the write lock at BEGIN (used for write transactions)
BEGIN_MODE_OPTION = "printflow_begin_mode"
_BEGIN_MODES = frozenset({"DEFERRED", "IMMEDIATE"})

# What every connection must report after configuration.
# synchronous: 0=OFF, 1=NORMAL, 2=FULL, 3=EXTRA.
REQUIRED_SETTINGS: dict[str, Any] = {
    "journal_mode": "wal",
    "synchronous": 2,
    "foreign_keys": 1,
    "busy_timeout": BUSY_TIMEOUT_MS,
}


class DatabaseConfigurationError(RuntimeError):
    """SQLite did not accept one of PrintFlow's required settings."""


def read_connection_settings(dbapi_connection: sqlite3.Connection) -> dict[str, Any]:
    cursor = dbapi_connection.cursor()
    try:
        values: dict[str, Any] = {}
        for name in REQUIRED_SETTINGS:
            row = cursor.execute(f"PRAGMA {name}").fetchone()
            values[name] = row[0] if row else None
        return values
    finally:
        cursor.close()


def configure_connection(dbapi_connection: sqlite3.Connection) -> None:
    """Apply and verify PrintFlow's settings on a raw sqlite3 connection."""
    # Let SQLAlchemy (not the driver) control transactions. See module docstring.
    dbapi_connection.isolation_level = None

    cursor = dbapi_connection.cursor()
    try:
        # busy_timeout first, so the journal_mode change can wait briefly if
        # another connection is busy.
        cursor.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA synchronous = FULL")
        cursor.execute("PRAGMA foreign_keys = ON")
    finally:
        cursor.close()

    actual = read_connection_settings(dbapi_connection)
    wrong = {
        name: (actual[name], expected)
        for name, expected in REQUIRED_SETTINGS.items()
        if str(actual[name]).lower() != str(expected).lower()
    }
    if wrong:
        details = ", ".join(f"{name}={got!r} (required {want!r})" for name, (got, want) in wrong.items())
        raise DatabaseConfigurationError(f"SQLite rejected required settings: {details}")


def create_db_engine(database_path: Path) -> Engine:
    """Create the engine for the SQLite file at ``database_path``."""
    if not database_path.is_absolute():
        raise ValueError("database_path must be absolute")
    database_path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        URL.create("sqlite", database=str(database_path)),
        # Connections are used by FastAPI's worker threads. The pool hands
        # each connection to one thread at a time, so this is safe.
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: sqlite3.Connection, _record: object) -> None:
        configure_connection(dbapi_connection)

    @event.listens_for(engine, "begin")
    def _on_begin(connection: Connection) -> None:
        mode = connection.get_execution_options().get(BEGIN_MODE_OPTION, "DEFERRED")
        if mode not in _BEGIN_MODES:
            raise ValueError(f"invalid {BEGIN_MODE_OPTION}: {mode!r}")
        connection.exec_driver_sql(f"BEGIN {mode}")

    return engine
