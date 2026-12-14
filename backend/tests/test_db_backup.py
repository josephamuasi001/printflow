"""Verified, SQLite-aware backups."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from sqlalchemy import text

from backend.app.db import backup as backup_module
from backend.app.db.backup import BackupError, create_verified_backup, sha256_of, verify_backup
from backend.app.db.migrations import apply_migrations
from backend.app.db.session import Database
from backend.app.db.startup import ensure_installation_identity
from backend.tests.db_helpers import HEAD, TEST_REVISION, raw_query


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "printflow.db"


@pytest.fixture
def database(db_path: Path) -> Iterator[Database]:
    apply_migrations(db_path)
    db = Database(db_path)
    ensure_installation_identity(db)
    with db.transaction() as session:
        session.execute(text("CREATE TABLE sample (id INTEGER PRIMARY KEY, label TEXT)"))
        session.execute(
            text("INSERT INTO sample (id, label) VALUES (:id, :label)"),
            [{"id": i, "label": f"row {i}"} for i in range(300)],
        )
    yield db
    db.close()


def _backup(db_path: Path, tmp_path: Path) -> backup_module.BackupResult:
    return create_verified_backup(
        db_path, tmp_path / "backups", from_revision=HEAD, to_revision=TEST_REVISION, app_version="0.1.0"
    )


def test_backup_includes_data_still_in_the_wal(db_path: Path, tmp_path: Path, database: Database) -> None:
    wal = Path(f"{db_path}-wal")
    assert wal.exists() and wal.stat().st_size > 0  # recent data lives in the WAL

    result = _backup(db_path, tmp_path)

    assert raw_query(result.path, "SELECT count(*) FROM sample") == [(300,)]
    assert result.table_counts["sample"] == 300
    assert result.table_counts["app_metadata"] == 2


def test_backup_is_single_verified_file_with_manifest(db_path: Path, tmp_path: Path, database: Database) -> None:
    result = _backup(db_path, tmp_path)

    folder = result.path.parent
    assert folder == tmp_path / "backups" / "pre-migration"
    assert sorted(p.suffix for p in folder.iterdir()) == [".db", ".json"]  # no .partial, -wal, -shm
    assert result.path.name.startswith("printflow-") and result.path.name.endswith(f"-{HEAD}-to-{TEST_REVISION}.db")
    assert raw_query(result.path, "PRAGMA journal_mode") == [("delete",)]

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["sha256"] == sha256_of(result.path) == result.sha256
    assert manifest["from_revision"] == HEAD and manifest["to_revision"] == TEST_REVISION
    assert manifest["table_counts"] == result.table_counts
    assert manifest["file"] == result.path.name


def test_source_database_is_untouched(db_path: Path, tmp_path: Path, database: Database) -> None:
    before = raw_query(db_path, "SELECT key, value FROM app_metadata ORDER BY key")
    _backup(db_path, tmp_path)
    assert raw_query(db_path, "SELECT key, value FROM app_metadata ORDER BY key") == before
    with database.read() as session:
        assert session.execute(text("SELECT count(*) FROM sample")).scalar_one() == 300


def test_not_enough_disk_space(db_path: Path, tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    class Usage(NamedTuple):
        total: int
        used: int
        free: int

    monkeypatch.setattr(backup_module.shutil, "disk_usage", lambda _p: Usage(10**9, 10**9, 1024))
    with pytest.raises(BackupError, match="Not enough free disk space"):
        _backup(db_path, tmp_path)
    assert list((tmp_path / "backups" / "pre-migration").iterdir()) == []


def test_failed_verification_leaves_no_backup(
    db_path: Path, tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_verify(path: Path, *_args: object) -> None:
        assert path.name.endswith(".partial")  # verification runs before the rename
        raise BackupError("simulated verification failure")

    monkeypatch.setattr(backup_module, "verify_backup", broken_verify)
    with pytest.raises(BackupError, match="simulated"):
        _backup(db_path, tmp_path)
    assert list((tmp_path / "backups" / "pre-migration").iterdir()) == []


# --- verify_backup on its own ---------------------------------------------------


@pytest.fixture
def good_backup(db_path: Path, tmp_path: Path, database: Database) -> backup_module.BackupResult:
    return _backup(db_path, tmp_path)


def test_verify_accepts_good_backup(good_backup: backup_module.BackupResult) -> None:
    verify_backup(good_backup.path, HEAD, good_backup.table_counts)


def test_verify_rejects_wrong_revision(good_backup: backup_module.BackupResult) -> None:
    with pytest.raises(BackupError, match="revision"):
        verify_backup(good_backup.path, TEST_REVISION, good_backup.table_counts)


def test_verify_rejects_missing_rows(good_backup: backup_module.BackupResult) -> None:
    counts = {**good_backup.table_counts, "sample": 301}
    with pytest.raises(BackupError, match="row counts"):
        verify_backup(good_backup.path, HEAD, counts)


def test_verify_rejects_corrupted_file(good_backup: backup_module.BackupResult, tmp_path: Path) -> None:
    damaged = tmp_path / "damaged.db"
    shutil.copyfile(good_backup.path, damaged)
    data = bytearray(damaged.read_bytes())
    page_size = int.from_bytes(data[16:18], "big")
    assert len(data) >= page_size * 4
    # Overwrite the header of page 3, a table B-tree page. (Damage inside a
    # page's unused free space is harmless and correctly not reported.)
    data[page_size * 2 : page_size * 2 + 100] = b"\x00\xff" * 50
    damaged.write_bytes(bytes(data))
    with pytest.raises(BackupError):
        verify_backup(damaged, HEAD, good_backup.table_counts)


def test_verify_rejects_non_database(tmp_path: Path) -> None:
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"this is not a database" * 100)
    with pytest.raises(BackupError):
        verify_backup(junk, HEAD, {})


def test_verify_rejects_copy_with_wal_file(good_backup: backup_module.BackupResult) -> None:
    Path(f"{good_backup.path}-wal").write_bytes(b"")
    with pytest.raises(BackupError, match="self-contained"):
        verify_backup(good_backup.path, HEAD, good_backup.table_counts)


def test_verify_opens_read_only(good_backup: backup_module.BackupResult) -> None:
    before = sha256_of(good_backup.path)
    verify_backup(good_backup.path, HEAD, good_backup.table_counts)
    assert sha256_of(good_backup.path) == before
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        connection = sqlite3.connect(f"file:{good_backup.path.as_posix()}?mode=ro", uri=True)
        try:
            connection.execute("DELETE FROM sample")
        finally:
            connection.close()
