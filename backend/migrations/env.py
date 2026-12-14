"""Alembic environment for PrintFlow.

Two ways in:

1. From the backend at startup (normal case). backend/app/db/migrations.py
   passes an open connection that is ALREADY inside a transaction, with
   foreign keys switched off. Alembic sees the existing transaction and does
   not commit by itself; the backend checks foreign keys and then commits or
   rolls back everything.

2. From the alembic command line (developers only), with ``-x db=<path>``
   pointing at a scratch database.
"""

from __future__ import annotations

import logging.config
from pathlib import Path

from alembic import context
from sqlalchemy import Connection

import backend.app.models  # noqa: F401  (registers every model on Base.metadata)
from backend.app.db.base import Base
from backend.app.db.engine import create_db_engine

config = context.config
target_metadata = Base.metadata


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # SQLite can only do a few ALTER TABLE operations; "batch" mode
        # rebuilds the table (create new, copy rows, drop old, rename).
        render_as_batch=True,
        # One transaction for the whole upgrade, not one per migration.
        transaction_per_migration=False,
        # Alembic assumes SQLite cannot roll back CREATE/ALTER TABLE, because
        # Python's sqlite3 driver normally commits before them. PrintFlow's
        # engine disables that (backend/app/db/engine.py), so schema changes
        # ARE transactional; tests prove a failed migration rolls back fully.
        transactional_ddl=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_from_backend(connection: Connection) -> None:
    run_migrations(connection)


def run_from_command_line() -> None:
    if config.config_file_name:
        logging.config.fileConfig(config.config_file_name)
    db = context.get_x_argument(as_dictionary=True).get("db")
    if not db:
        raise SystemExit("Pass a scratch database: alembic -c backend/alembic.ini -x db=C:\\temp\\pf-dev.db <command>")
    engine = create_db_engine(Path(db).resolve())
    try:
        with engine.connect() as connection:
            run_migrations(connection)
            connection.commit()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported for PrintFlow.")

_connection = config.attributes.get("connection")
if _connection is not None:
    run_from_backend(_connection)
else:
    run_from_command_line()
