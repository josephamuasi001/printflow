"""Database startup sequence (steps 2-7; step 1 is configuration, step 8 is
starting the API, both in backend/app/__main__.py).

2. Open the database and apply + verify the SQLite settings.
3. Integrity check (PRAGMA quick_check).
4. Find out whether migrations are pending.
5. If an existing database needs migrating: create and verify a backup.
6. Apply migrations (all-or-nothing), then make sure the installation
   identity exists.
7. Verify the database is ready.

Any problem raises ``DatabaseStartupError`` carrying the agreed exit code.
Nothing in this module ever restores, replaces or deletes the database file.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from sqlalchemy import exc, select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db import clock
from backend.app.db.backup import BackupError, BackupResult, create_verified_backup
from backend.app.db.engine import REQUIRED_SETTINGS, DatabaseConfigurationError, read_connection_settings
from backend.app.db.migrations import (
    MIGRATIONS_DIR,
    MigrationError,
    SchemaState,
    SchemaStatus,
    apply_migrations,
    inspect_schema,
)
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models import PROTECTED_TABLE_TRIGGERS
from backend.app.models.app_metadata import (
    DATABASE_CREATED_AT_KEY,
    INSTALLATION_ID_KEY,
    AppMetadata,
)

logger = logging.getLogger("printflow.database")

# Agreed exit codes (0-3 are defined in backend/app/__main__.py).
EXIT_MIGRATION_FAILED = 4
EXIT_BACKUP_FAILED = 5
EXIT_DATABASE_UNUSABLE = 6

T = TypeVar("T")


class DatabaseStartupError(RuntimeError):
    def __init__(self, exit_code: int, message: str) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class DatabaseReady:
    database: Database
    revision: str
    installation_id: uuid.UUID
    backup: BackupResult | None


@contextmanager
def _step(number: int, name: str) -> Iterator[None]:
    started = time.perf_counter()
    logger.info("Database startup step %d: %s", number, name)
    yield
    logger.info("Database startup step %d done (%.0f ms)", number, (time.perf_counter() - started) * 1000)


def _unusable(message: str) -> DatabaseStartupError:
    return DatabaseStartupError(EXIT_DATABASE_UNUSABLE, message)


def _guard(action: Callable[[], T], describe: str) -> T:
    """Run a database action; turn low-level errors into exit code 6."""
    try:
        return action()
    except (DatabaseConfigurationError, exc.DBAPIError) as error:
        raise _unusable(f"{describe}: {error}") from error


def _open_and_verify(database: Database) -> None:
    with database.engine.connect() as connection:
        settings = read_connection_settings(connection.connection.driver_connection)
    if settings != REQUIRED_SETTINGS:
        raise DatabaseConfigurationError(f"unexpected connection settings {settings}")


def _quick_check(database: Database) -> None:
    with database.engine.connect() as connection:
        rows = [row[0] for row in connection.exec_driver_sql("PRAGMA quick_check")]
    if rows != ["ok"]:
        raise _unusable(f"Database integrity check failed: {rows[:5]}")


def ensure_installation_identity(database: Database) -> uuid.UUID:
    """Write installation_id and database_created_at once; never overwrite."""
    with database.transaction() as session:
        for key, value in (
            (INSTALLATION_ID_KEY, str(new_id())),
            (DATABASE_CREATED_AT_KEY, clock.utc_now().isoformat().replace("+00:00", "Z")),
        ):
            now = clock.utc_now()
            session.execute(
                sqlite_insert(AppMetadata)
                .values(key=key, value=value, created_at=now, updated_at=now)
                .on_conflict_do_nothing(index_elements=["key"])
            )
    return read_installation_id(database)


def read_installation_id(database: Database) -> uuid.UUID:
    with database.read() as session:
        value = session.scalar(select(AppMetadata.value).where(AppMetadata.key == INSTALLATION_ID_KEY))
    if value is None:
        raise _unusable("Installation ID is missing from app_metadata")
    try:
        return uuid.UUID(value)
    except ValueError as error:
        raise _unusable("Installation ID in app_metadata is not a valid UUID") from error


def _verify_ready(database: Database, script_location: Path) -> tuple[str, uuid.UUID]:
    status = inspect_schema(database.engine, script_location)
    if status.state is not SchemaState.CURRENT or status.current is None:
        raise _unusable(f"Database is not at the latest revision after startup ({status.state.value})")
    _open_and_verify(database)
    with database.read() as session:
        if session.execute(text("SELECT 1")).scalar_one() != 1:
            raise _unusable("Database did not answer a simple query")
        triggers = set(
            session.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).scalars()
        )
    for table, required in PROTECTED_TABLE_TRIGGERS.items():
        missing = required - triggers
        if missing:
            raise _unusable(f"{table} protection triggers are missing: {sorted(missing)}")
    return status.current, read_installation_id(database)


def prepare_database(
    database_path: Path,
    backup_dir: Path,
    *,
    app_version: str,
    script_location: Path = MIGRATIONS_DIR,
) -> DatabaseReady:
    """Run startup steps 2-7. The caller must close the returned database."""
    database: Database | None = None
    try:
        with _step(2, "open database and verify connection settings"):
            database = Database(database_path)
            _guard(lambda: _open_and_verify(database), "Database could not be opened safely")

        with _step(3, "integrity check"):
            _guard(lambda: _quick_check(database), "Database integrity check could not run")

        with _step(4, "check for pending migrations"):
            status: SchemaStatus = _guard(
                lambda: inspect_schema(database.engine, script_location), "Could not read migration state"
            )
            logger.info(
                "Schema state: %s (database %s, app %s, pending %s)",
                status.state.value,
                status.current,
                status.head,
                status.pending,
            )
            if status.state is SchemaState.NEWER:
                raise _unusable(
                    f"Database revision {status.current} is newer than this PrintFlow version supports "
                    f"(latest known: {status.head}). It was not modified."
                )
            if status.state is SchemaState.UNVERSIONED:
                raise _unusable("Database contains tables but no migration record; it is not a PrintFlow database.")

        backup: BackupResult | None = None
        with _step(5, "pre-migration backup"):
            if status.state is SchemaState.PENDING:
                try:
                    backup = create_verified_backup(
                        database_path,
                        backup_dir,
                        from_revision=status.current,
                        to_revision=status.head,
                        app_version=app_version,
                    )
                except BackupError as error:
                    raise DatabaseStartupError(
                        EXIT_BACKUP_FAILED, f"Pre-migration backup failed; migration not attempted: {error}"
                    ) from error
            else:
                logger.info("No backup needed (%s)", status.state.value)

        with _step(6, "apply migrations"):
            if status.state in (SchemaState.EMPTY, SchemaState.PENDING):
                try:
                    apply_migrations(database_path, script_location)
                except MigrationError as error:
                    kept = f" Backup kept at {backup.path}." if backup else ""
                    raise DatabaseStartupError(
                        EXIT_MIGRATION_FAILED,
                        f"Migration failed and was rolled back; the database is unchanged.{kept} Cause: {error}",
                    ) from error
                # The pool may hold connections opened before the schema
                # changed; start fresh.
                database.engine.dispose()
            try:
                ensure_installation_identity(database)
            except exc.DBAPIError as error:
                raise DatabaseStartupError(
                    EXIT_MIGRATION_FAILED, f"Could not record the installation identity: {error}"
                ) from error
            database.checkpoint()

        with _step(7, "verify readiness"):
            revision, installation_id = _guard(
                lambda: _verify_ready(database, script_location), "Database readiness check failed"
            )
            logger.info("Database ready: revision %s, installation %s", revision, installation_id)

        return DatabaseReady(database, revision, installation_id, backup)
    except BaseException:
        if database is not None:
            database.engine.dispose()  # release the file; no checkpoint on a failed start
        raise
