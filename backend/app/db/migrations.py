"""Running Alembic migrations safely at startup.

How an upgrade runs (``apply_migrations``):

1. A dedicated connection is opened and ``PRAGMA foreign_keys = OFF`` is set
   BEFORE the transaction starts (SQLite ignores that PRAGMA inside a
   transaction). SQLite's table-rebuild procedure, used by Alembic's batch
   mode, requires foreign keys to be off.
2. ``BEGIN IMMEDIATE`` starts ONE transaction for all pending migrations.
3. Alembic runs the migrations inside that transaction.
4. ``PRAGMA foreign_key_check`` must report no broken references, and the
   protection triggers of app_metadata and audit_log must still exist.
5. Only then is the transaction committed. Any error -> rollback, and the
   database is exactly as it was before (schema and data).
6. The connection is discarded, so a connection with foreign keys off is
   never reused.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, inspect

from backend.app.db.engine import BEGIN_MODE_OPTION, create_db_engine
from backend.app.models import PROTECTED_TABLE_TRIGGERS

logger = logging.getLogger(__name__)

# backend/app/db/migrations.py -> backend/migrations
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

ALEMBIC_VERSION_TABLE = "alembic_version"


class MigrationError(RuntimeError):
    """A migration failed and was rolled back."""


class SchemaState(Enum):
    EMPTY = "empty"  # brand-new database, nothing to protect
    CURRENT = "current"  # up to date
    PENDING = "pending"  # older revision; migrations needed
    NEWER = "newer"  # revision unknown to this app (made by a newer PrintFlow)
    UNVERSIONED = "unversioned"  # has tables but no migration record


@dataclass(frozen=True)
class SchemaStatus:
    state: SchemaState
    current: str | None
    head: str
    pending: list[str] = field(default_factory=list)  # oldest first


def alembic_config(connection: Connection | None = None, script_location: Path = MIGRATIONS_DIR) -> Config:
    config = Config()
    # Config values use %-interpolation, so a literal % must be doubled.
    config.set_main_option("script_location", str(script_location).replace("%", "%%"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def _script_head(script: ScriptDirectory) -> str:
    heads = script.get_heads()
    if len(heads) != 1:
        raise MigrationError(f"Migrations must have exactly one head, found {heads}")
    return heads[0]


def inspect_schema(engine: Engine, script_location: Path = MIGRATIONS_DIR) -> SchemaStatus:
    """Compare the database's migration revision with the app's latest one."""
    script = ScriptDirectory.from_config(alembic_config(script_location=script_location))
    head = _script_head(script)

    with engine.connect() as connection:
        current_heads = MigrationContext.configure(connection).get_current_heads()
        tables = set(inspect(connection).get_table_names()) - {ALEMBIC_VERSION_TABLE}

    if len(current_heads) > 1:
        return SchemaStatus(SchemaState.NEWER, ",".join(current_heads), head)
    current = current_heads[0] if current_heads else None

    if current is None:
        state = SchemaState.UNVERSIONED if tables else SchemaState.EMPTY
        pending = [] if tables else [rev.revision for rev in reversed(list(script.walk_revisions()))]
        return SchemaStatus(state, None, head, pending)
    if current == head:
        return SchemaStatus(SchemaState.CURRENT, current, head)

    known = {rev.revision for rev in script.walk_revisions()}
    if current not in known:
        return SchemaStatus(SchemaState.NEWER, current, head)

    pending = [rev.revision for rev in script.iterate_revisions(head, current)]
    return SchemaStatus(SchemaState.PENDING, current, head, list(reversed(pending)))


def _check_identity_protection(connection: Connection) -> None:
    """Refuse to commit a migration that removed protection triggers.

    Alembic's batch mode rebuilds a table by creating a new one and dropping
    the old one, and SQLite drops a table's triggers with it. A migration
    that rebuilds app_metadata (installation identity) or audit_log
    (append-only) must recreate their triggers; if it forgets, this check
    rolls the whole migration back.
    """
    names = {row[0] for row in connection.exec_driver_sql("SELECT name, type FROM sqlite_master")}
    for table, triggers in PROTECTED_TABLE_TRIGGERS.items():
        if table in names:
            missing = triggers - names
            if missing:
                raise MigrationError(f"Migration removed {table} protection triggers: {sorted(missing)}")


def apply_migrations(database_path: Path, script_location: Path = MIGRATIONS_DIR) -> None:
    """Upgrade to the latest revision in one all-or-nothing transaction."""
    base_engine = create_db_engine(database_path)
    connection = base_engine.execution_options(**{BEGIN_MODE_OPTION: "IMMEDIATE"}).connect()
    try:
        driver = connection.connection.driver_connection
        driver.execute("PRAGMA foreign_keys = OFF")  # before BEGIN, see module docstring
        if driver.execute("PRAGMA foreign_keys").fetchone()[0] != 0:
            raise MigrationError("Could not disable foreign keys for the migration")

        transaction = connection.begin()
        try:
            command.upgrade(alembic_config(connection, script_location), "head")
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise MigrationError(f"Migration left {len(violations)} broken foreign-key reference(s): {violations[:5]}")
            _check_identity_protection(connection)
            transaction.commit()
        except BaseException:
            transaction.rollback()
            raise
    except MigrationError:
        raise
    except Exception as error:
        raise MigrationError(f"{type(error).__name__}: {error}") from error
    finally:
        # Discard instead of returning to the pool: this connection has
        # foreign keys off.
        connection.invalidate()
        connection.close()
        base_engine.dispose()
