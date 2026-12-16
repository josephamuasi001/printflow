"""Verified, SQLite-aware database backups.

Never copy printflow.db as a plain file while the app might be running:
recently committed data can still be in printflow.db-wal, and a file copy
would miss it. (In Phase 3 testing, a plain copy produced a database with no
tables at all.) Instead, SQLite's online backup API is used: it reads through
SQLite and produces a consistent snapshot that includes WAL contents.

``create_verified_backup`` steps:

1. Check free disk space.
2. Back up to ``<name>.db.partial`` with the online backup API.
3. Make the copy a single self-contained file (journal_mode=DELETE).
4. Verify the copy, opened read-only: full integrity_check, foreign_key_check,
   same migration revision, same row count in every table.
5. Only then rename ``.partial`` -> ``.db`` (an atomic rename) and write a
   JSON manifest with the SHA-256 checksum.

Any failure removes the ``.partial`` file and raises ``BackupError``. A file
named ``*.db`` in the backup folder has always passed verification.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from backend.app.db.engine import BUSY_TIMEOUT_MS

logger = logging.getLogger(__name__)

PRE_MIGRATION_DIR_NAME = "pre-migration"
BackupKind = Literal["pre-migration", "manual", "daily", "before-restore"]
# Free space required: two copies' worth (backup + room for migration growth).
SPACE_MARGIN_BYTES = 50 * 1024 * 1024


class BackupError(RuntimeError):
    """The backup could not be created or did not pass verification."""


@dataclass(frozen=True)
class BackupResult:
    path: Path
    manifest_path: Path
    sha256: str
    table_counts: dict[str, int]
    created_at: datetime


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def table_counts(connection: sqlite3.Connection) -> dict[str, int]:
    names = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    return {name: connection.execute(f"SELECT count(*) FROM {_quote(name)}").fetchone()[0] for name in names}


def migration_revision(connection: sqlite3.Connection) -> str | None:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
    ).fetchone()
    if not exists:
        return None
    row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def verify_backup(path: Path, expected_revision: str | None, expected_counts: dict[str, int]) -> None:
    """Raise BackupError unless ``path`` is a complete, healthy copy."""
    for suffix in ("-wal", "-shm", "-journal"):
        if Path(f"{path}{suffix}").exists():
            raise BackupError(f"Backup is not self-contained ({suffix} file present)")
    try:
        connection = _open_read_only(path)
    except sqlite3.Error as error:
        raise BackupError(f"Backup cannot be opened: {error}") from error
    try:
        integrity = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        if integrity != ["ok"]:
            raise BackupError(f"Backup failed integrity_check: {integrity[:5]}")
        broken = connection.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise BackupError(f"Backup has {len(broken)} broken foreign-key reference(s)")
        revision = migration_revision(connection)
        if revision != expected_revision:
            raise BackupError(f"Backup revision {revision!r} does not match database revision {expected_revision!r}")
        counts = table_counts(connection)
        if counts != expected_counts:
            raise BackupError(f"Backup row counts {counts} do not match database row counts {expected_counts}")
    except sqlite3.Error as error:
        raise BackupError(f"Backup could not be verified: {error}") from error
    finally:
        connection.close()


def _remove_quietly(path: Path) -> None:
    for candidate in (path, Path(f"{path}-journal"), Path(f"{path}-wal"), Path(f"{path}-shm")):
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove incomplete backup file %s", candidate)


def _check_free_space(database_path: Path, target_dir: Path) -> None:
    size = database_path.stat().st_size
    wal = Path(f"{database_path}-wal")
    if wal.exists():
        size += wal.stat().st_size
    required = 2 * size + SPACE_MARGIN_BYTES
    free = shutil.disk_usage(target_dir).free
    if free < required:
        raise BackupError(
            f"Not enough free disk space for a safe backup: {free // (1024 * 1024)} MB free, "
            f"{required // (1024 * 1024)} MB required"
        )


def create_verified_backup(
    database_path: Path,
    backup_dir: Path,
    *,
    from_revision: str | None,
    to_revision: str,
    app_version: str,
    kind: BackupKind = "pre-migration",
) -> BackupResult:
    target_dir = backup_dir / (PRE_MIGRATION_DIR_NAME if kind == "pre-migration" else kind)
    target_dir.mkdir(parents=True, exist_ok=True)
    _check_free_space(database_path, target_dir)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    final_path = target_dir / f"printflow-{stamp}-{from_revision or 'none'}-to-{to_revision}.db"
    partial_path = Path(f"{final_path}.partial")
    manifest_path = final_path.with_suffix(".json")
    if final_path.exists() or partial_path.exists():
        raise BackupError(f"Backup file already exists: {final_path.name}")

    try:
        source = sqlite3.connect(database_path, timeout=BUSY_TIMEOUT_MS / 1000)
        try:
            destination = sqlite3.connect(partial_path)
            try:
                # pages=-1 (default): copy everything in one step, so the
                # snapshot is consistent.
                source.backup(destination)
                destination.execute("PRAGMA journal_mode = DELETE")
                destination.commit()
            finally:
                destination.close()
            expected_revision = migration_revision(source)
            expected_counts = table_counts(source)
        finally:
            source.close()

        verify_backup(partial_path, expected_revision, expected_counts)
        checksum = sha256_of(partial_path)
        os.replace(partial_path, final_path)  # atomic: verified file appears at once
    except BackupError:
        _remove_quietly(partial_path)
        raise
    except (OSError, sqlite3.Error) as error:
        _remove_quietly(partial_path)
        raise BackupError(f"Backup failed: {error}") from error

    created_at = datetime.now(UTC)
    manifest = {
        "kind": kind,
        "created_at": created_at.isoformat().replace("+00:00", "Z"),
        "app_version": app_version,
        "sqlite_version": sqlite3.sqlite_version,
        "source_database": str(database_path),
        "from_revision": from_revision,
        "to_revision": to_revision,
        "file": final_path.name,
        "size_bytes": final_path.stat().st_size,
        "sha256": checksum,
        "table_counts": expected_counts,
        "verified": ["integrity_check", "foreign_key_check", "revision", "table_counts"],
    }
    temporary_manifest = Path(f"{manifest_path}.partial")
    temporary_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(temporary_manifest, manifest_path)

    # Only a prefix: a full 64-character checksum looks like a session token
    # and is redacted by the log filter. The full value is in the manifest.
    logger.info("Verified pre-migration backup written: %s (sha256 %s..., full value in manifest)", final_path, checksum[:12])
    return BackupResult(final_path, manifest_path, checksum, expected_counts, created_at)
