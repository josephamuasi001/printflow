"""The database startup sequence (steps 2-7) and its exit codes."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.app.db import startup as startup_module
from backend.app.db.backup import BackupError, sha256_of
from backend.app.db.migrations import MIGRATIONS_DIR
from backend.app.db.session import Database
from backend.app.db.startup import (
    EXIT_BACKUP_FAILED,
    EXIT_DATABASE_UNUSABLE,
    EXIT_MIGRATION_FAILED,
    DatabaseReady,
    DatabaseStartupError,
    prepare_database,
)
from backend.tests.db_helpers import (
    FAILING_0002,
    HARMLESS_0002,
    HEAD,
    TEST_REVISION,
    migrations_copy,
    raw_query,
    revision_of,
)


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "data" / "printflow.db", tmp_path / "backups"


def _start(paths: tuple[Path, Path], scripts: Path = MIGRATIONS_DIR) -> DatabaseReady:
    return prepare_database(paths[0], paths[1], app_version="0.1.0", script_location=scripts)


def _start_and_close(paths: tuple[Path, Path], scripts: Path = MIGRATIONS_DIR) -> DatabaseReady:
    ready = _start(paths, scripts)
    ready.database.close()
    return ready


def _backups(paths: tuple[Path, Path]) -> list[Path]:
    folder = paths[1] / "pre-migration"
    return sorted(folder.glob("*.db")) if folder.exists() else []


def _expect_exit(code: int, paths: tuple[Path, Path], scripts: Path = MIGRATIONS_DIR) -> DatabaseStartupError:
    with pytest.raises(DatabaseStartupError) as info:
        _start(paths, scripts)
    assert info.value.exit_code == code, str(info.value)
    return info.value


# --- normal starts --------------------------------------------------------------


def test_first_start_creates_database_without_backup(paths: tuple[Path, Path]) -> None:
    ready = _start_and_close(paths)
    assert ready.revision == HEAD
    assert ready.installation_id.version == 7
    assert ready.backup is None  # a new, empty database has nothing to protect
    assert _backups(paths) == []


def test_restart_keeps_installation_id_and_makes_no_backup(paths: tuple[Path, Path]) -> None:
    first = _start_and_close(paths)
    second = _start_and_close(paths)
    assert second.installation_id == first.installation_id
    assert second.backup is None


def test_steps_are_logged_in_order(paths: tuple[Path, Path], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="printflow.database"):
        _start_and_close(paths)
    steps = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Database startup step") and "done" not in r.getMessage()]
    assert [s.split(":")[0] for s in steps] == [f"Database startup step {n}" for n in range(2, 8)]


def test_pending_migration_is_backed_up_then_applied(tmp_path: Path, paths: tuple[Path, Path]) -> None:
    first = _start_and_close(paths)
    scripts = migrations_copy(tmp_path, {"0002_test.py": HARMLESS_0002})

    ready = _start_and_close(paths, scripts)

    assert ready.revision == TEST_REVISION
    assert ready.installation_id == first.installation_id  # preserved across migration
    assert ready.backup is not None
    assert _backups(paths) == [ready.backup.path]
    assert revision_of(ready.backup.path) == HEAD  # the backup is the pre-migration state


def test_shutdown_checkpoint_leaves_complete_main_file(paths: tuple[Path, Path]) -> None:
    ready = _start(paths)
    with ready.database.transaction() as session:
        session.execute(text("INSERT INTO app_metadata (key, value, created_at, updated_at) VALUES ('k', 'v', 'x', 'x')"))
    ready.database.close()
    wal = Path(f"{paths[0]}-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    assert raw_query(paths[0], "SELECT value FROM app_metadata WHERE key = 'k'") == [("v",)]


# --- exit code 4: migration failed -----------------------------------------------------


def test_failed_migration_exits_4_database_unchanged_backup_kept(tmp_path: Path, paths: tuple[Path, Path]) -> None:
    first = _start_and_close(paths)
    scripts = migrations_copy(tmp_path, {"0002_fail.py": FAILING_0002})

    error = _expect_exit(EXIT_MIGRATION_FAILED, paths, scripts)

    assert "rolled back" in str(error) and "Backup kept" in str(error)
    assert revision_of(paths[0]) == HEAD
    assert len(_backups(paths)) == 1  # original backup preserved

    # The original app version still starts normally with the same identity.
    again = _start_and_close(paths)
    assert again.installation_id == first.installation_id


# --- exit code 5: backup failed -------------------------------------------------------------


def test_backup_failure_exits_5_and_skips_migration(
    tmp_path: Path, paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_and_close(paths)
    scripts = migrations_copy(tmp_path, {"0002_test.py": HARMLESS_0002})

    def failing_backup(*_args: object, **_kwargs: object) -> None:
        raise BackupError("simulated: disk full")

    monkeypatch.setattr(startup_module, "create_verified_backup", failing_backup)

    error = _expect_exit(EXIT_BACKUP_FAILED, paths, scripts)
    assert "migration not attempted" in str(error)
    assert revision_of(paths[0]) == HEAD  # migration never ran


# --- exit code 6: database unusable --------------------------------------------------------------


def test_file_that_is_not_a_database_exits_6_untouched(paths: tuple[Path, Path]) -> None:
    paths[0].parent.mkdir(parents=True)
    paths[0].write_bytes(b"definitely not sqlite " * 500)
    before = sha256_of(paths[0])

    _expect_exit(EXIT_DATABASE_UNUSABLE, paths)
    assert sha256_of(paths[0]) == before


def test_corrupted_database_exits_6_untouched(paths: tuple[Path, Path]) -> None:
    ready = _start(paths)
    with ready.database.transaction() as session:
        session.execute(text("CREATE TABLE filler (id INTEGER PRIMARY KEY, data TEXT)"))
        session.execute(text("INSERT INTO filler (data) VALUES (:d)"), [{"d": "x" * 500} for _ in range(200)])
    ready.database.close()

    data = bytearray(paths[0].read_bytes())
    page_size = int.from_bytes(data[16:18], "big")
    data[page_size * 3 : page_size * 3 + 100] = b"\x00\xff" * 50  # damage a B-tree page header
    paths[0].write_bytes(bytes(data))
    before = sha256_of(paths[0])

    error = _expect_exit(EXIT_DATABASE_UNUSABLE, paths)
    assert "integrity" in str(error).lower() or "malformed" in str(error).lower()
    assert sha256_of(paths[0]) == before


def test_newer_database_exits_6_untouched(paths: tuple[Path, Path]) -> None:
    ready = _start(paths)
    with ready.database.transaction() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    ready.database.close()

    error = _expect_exit(EXIT_DATABASE_UNUSABLE, paths)
    assert "newer than this PrintFlow version" in str(error)
    assert revision_of(paths[0]) == "9999"
    assert _backups(paths) == []


def test_foreign_database_exits_6(paths: tuple[Path, Path]) -> None:
    database = Database(paths[0])
    with database.transaction() as session:
        session.execute(text("CREATE TABLE photos (id INTEGER)"))
    database.close()

    error = _expect_exit(EXIT_DATABASE_UNUSABLE, paths)
    assert "not a PrintFlow database" in str(error)


def test_missing_protection_triggers_exit_6(paths: tuple[Path, Path]) -> None:
    ready = _start(paths)
    with ready.database.transaction() as session:
        session.execute(text("DROP TRIGGER trg_app_metadata_protect_update"))
    ready.database.close()

    error = _expect_exit(EXIT_DATABASE_UNUSABLE, paths)
    assert "protection triggers are missing" in str(error)
