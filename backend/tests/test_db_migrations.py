"""Migrations: schema states, all-or-nothing upgrades, models vs migrations,
installation identity protection."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import exc, text

from backend.app.db.migrations import (
    MigrationError,
    SchemaState,
    alembic_config,
    apply_migrations,
    inspect_schema,
)
from backend.app.db.session import Database
from backend.app.db.startup import ensure_installation_identity, read_installation_id
from backend.app.models.app_metadata import PROTECTION_TRIGGERS
from backend.tests.db_helpers import (
    FAILING_0002,
    HARMLESS_0002,
    HEAD,
    ORPHAN_FK_0002,
    TEST_REVISION,
    migrations_copy,
    raw_query,
    revision_of,
    revision_source,
    table_names,
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "printflow.db"


@pytest.fixture
def migrated(db_path: Path) -> Iterator[Database]:
    apply_migrations(db_path)
    database = Database(db_path)
    ensure_installation_identity(database)
    yield database
    database.close()


# --- schema states -----------------------------------------------------------


def test_new_database_is_empty_then_current(db_path: Path) -> None:
    database = Database(db_path)
    try:
        status = inspect_schema(database.engine)
        assert status.state is SchemaState.EMPTY
        assert status.pending == [
            "0001",
            "0002",
            "0003",
            "0004",
            "0005",
            "0006",
            "0007",
            "0008",
            "0009",
            "0010",
            "0011",
            "0012",
            "0013",
            "0014",
            "0015",
            "0016",
            "0017",
            "0018",
            "0019",
            "0020",
            "0021",
            "0022",
        ]
        apply_migrations(db_path)
        status = inspect_schema(database.engine)
        assert (status.state, status.current, status.head) == (SchemaState.CURRENT, HEAD, HEAD)
    finally:
        database.close()


def test_older_revision_is_pending(tmp_path: Path, migrated: Database) -> None:
    scripts = migrations_copy(tmp_path, {"0002_test.py": HARMLESS_0002})
    status = inspect_schema(migrated.engine, scripts)
    assert (status.state, status.current, status.head, status.pending) == (
        SchemaState.PENDING,
        HEAD,
        TEST_REVISION,
        [TEST_REVISION],
    )


def test_unknown_revision_is_newer(migrated: Database) -> None:
    with migrated.transaction() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    assert inspect_schema(migrated.engine).state is SchemaState.NEWER


def test_tables_without_version_are_unversioned(db_path: Path) -> None:
    database = Database(db_path)
    try:
        with database.transaction() as session:
            session.execute(text("CREATE TABLE someone_elses_table (x INTEGER)"))
        assert inspect_schema(database.engine).state is SchemaState.UNVERSIONED
    finally:
        database.close()


# --- upgrade / downgrade --------------------------------------------------------


def test_upgrade_creates_app_metadata_and_triggers(db_path: Path, migrated: Database) -> None:
    assert {"app_metadata", "alembic_version"} <= table_names(db_path)
    triggers = {row[0] for row in raw_query(db_path, "SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert PROTECTION_TRIGGERS <= triggers


def test_downgrade_to_base_and_upgrade_again(db_path: Path) -> None:
    apply_migrations(db_path)
    database = Database(db_path)
    try:
        with database.engine.connect() as connection:
            command.downgrade(alembic_config(connection), "base")
            connection.commit()
        assert table_names(db_path) == {"alembic_version"}
        assert revision_of(db_path) is None
    finally:
        database.close()
    apply_migrations(db_path)
    assert revision_of(db_path) == HEAD


def test_models_match_migrations(migrated: Database) -> None:
    """`alembic check`: fails if a model was changed without a migration."""
    with migrated.engine.connect() as connection:
        command.check(alembic_config(connection))


def test_upgrade_is_idempotent(db_path: Path, migrated: Database) -> None:
    apply_migrations(db_path)  # already at head: nothing happens
    assert revision_of(db_path) == HEAD


# --- failure handling -------------------------------------------------------------


def test_failing_migration_rolls_back_schema_and_data(tmp_path: Path, db_path: Path, migrated: Database) -> None:
    installation_id = read_installation_id(migrated)
    scripts = migrations_copy(tmp_path, {"0002_fail.py": FAILING_0002})

    with pytest.raises(MigrationError, match="simulated migration failure"):
        apply_migrations(db_path, scripts)

    assert revision_of(db_path) == HEAD
    assert "half_done" not in table_names(db_path)
    assert read_installation_id(migrated) == installation_id


def test_broken_foreign_keys_block_the_commit(tmp_path: Path, db_path: Path, migrated: Database) -> None:
    scripts = migrations_copy(tmp_path, {"0002_orphan.py": ORPHAN_FK_0002})

    with pytest.raises(MigrationError, match="broken foreign-key"):
        apply_migrations(db_path, scripts)

    assert revision_of(db_path) == HEAD
    assert not {"owner", "pet"} & table_names(db_path)


def test_foreign_keys_are_on_again_after_migrating(tmp_path: Path, db_path: Path, migrated: Database) -> None:
    apply_migrations(db_path, migrations_copy(tmp_path, {"0002_test.py": HARMLESS_0002}))
    with migrated.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


# --- installation identity -----------------------------------------------------------


def test_installation_id_is_created_once(migrated: Database) -> None:
    first = read_installation_id(migrated)
    assert isinstance(first, uuid.UUID) and first.version == 7
    assert ensure_installation_identity(migrated) == first  # second call changes nothing


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE app_metadata SET value = 'hijacked' WHERE key = 'installation_id'",
        "DELETE FROM app_metadata WHERE key = 'installation_id'",
        "UPDATE app_metadata SET value = 'x' WHERE key = 'database_created_at'",
        "DELETE FROM app_metadata",
    ],
)
def test_triggers_block_changes_to_identity(migrated: Database, statement: str) -> None:
    before = read_installation_id(migrated)
    with pytest.raises(exc.IntegrityError, match="installation identity rows cannot be"):
        with migrated.transaction() as session:
            session.execute(text(statement))
    assert read_installation_id(migrated) == before


def test_other_metadata_keys_can_change(migrated: Database) -> None:
    with migrated.transaction() as session:
        session.execute(
            text("INSERT INTO app_metadata (key, value, created_at, updated_at) VALUES ('note', 'a', 'x', 'x')")
        )
        session.execute(text("UPDATE app_metadata SET value = 'b' WHERE key = 'note'"))
        session.execute(text("DELETE FROM app_metadata WHERE key = 'note'"))


REBUILD_KEEPING_TRIGGERS_0002 = revision_source(
    TEST_REVISION,
    HEAD,
    """
with op.batch_alter_table('app_metadata', recreate='always') as batch:
    batch.add_column(sa.Column('note', sa.String(50), nullable=True))
op.execute(\"\"\"CREATE TRIGGER IF NOT EXISTS trg_app_metadata_protect_update BEFORE UPDATE ON app_metadata
WHEN OLD.key IN ('installation_id', 'database_created_at')
BEGIN SELECT RAISE(ABORT, 'app_metadata: installation identity rows cannot be changed'); END\"\"\")
op.execute(\"\"\"CREATE TRIGGER IF NOT EXISTS trg_app_metadata_protect_delete BEFORE DELETE ON app_metadata
WHEN OLD.key IN ('installation_id', 'database_created_at')
BEGIN SELECT RAISE(ABORT, 'app_metadata: installation identity rows cannot be deleted'); END\"\"\")
""",
)


REBUILD_FORGETTING_TRIGGERS_0002 = revision_source(
    TEST_REVISION,
    HEAD,
    "with op.batch_alter_table('app_metadata', recreate='always') as batch:\n"
    "    batch.add_column(sa.Column('note', sa.String(50), nullable=True))",
)


def test_migration_that_drops_protection_is_rolled_back(tmp_path: Path, db_path: Path, migrated: Database) -> None:
    """SQLite drops a table's triggers when batch mode rebuilds it."""
    before = read_installation_id(migrated)
    scripts = migrations_copy(tmp_path, {"0002_rebuild.py": REBUILD_FORGETTING_TRIGGERS_0002})

    with pytest.raises(MigrationError, match="protection triggers"):
        apply_migrations(db_path, scripts)

    assert revision_of(db_path) == HEAD
    triggers = {row[0] for row in raw_query(db_path, "SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert PROTECTION_TRIGGERS <= triggers
    assert read_installation_id(migrated) == before


def test_table_rebuild_preserves_installation_id(tmp_path: Path, db_path: Path, migrated: Database) -> None:
    """A future migration that rebuilds app_metadata keeps the ID (rows are
    copied) as long as it recreates the triggers, which readiness checks."""
    before = read_installation_id(migrated)
    apply_migrations(db_path, migrations_copy(tmp_path, {"0002_rebuild.py": REBUILD_KEEPING_TRIGGERS_0002}))
    migrated.engine.dispose()

    assert read_installation_id(migrated) == before
    triggers = {row[0] for row in raw_query(db_path, "SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert PROTECTION_TRIGGERS <= triggers
