"""User-facing backup listing, creation, and safe restore staging."""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from alembic.script import ScriptDirectory

from backend.app.db.backup import (
    BackupError,
    BackupKind,
    BackupResult,
    create_verified_backup,
    migration_revision,
    sha256_of,
    table_counts,
    verify_backup,
)
from backend.app.db.migrations import MIGRATIONS_DIR, alembic_config
from backend.app.db.session import Database
from backend.app.models.audit_log import AuditLog
from backend.app.models.employee import Employee
from backend.app.services import audit

logger = logging.getLogger(__name__)

BACKUP_FOLDERS = ("pre-migration", "manual", "daily", "before-restore")
CHECKSUM_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class BackupRecord:
    id: str | None
    name: str
    kind: str
    created_at: str | None
    size_bytes: int
    restorable: bool
    issue: str | None


@dataclass(frozen=True)
class RestoreStage:
    restore_id: str
    backup_id: str
    staged_path: Path
    marker_path: Path


def current_revision(database_path: Path) -> str:
    try:
        connection = sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True)
        try:
            revision = migration_revision(connection)
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise BackupError(f"Could not read the current database revision: {error}") from error
    if revision is None:
        raise BackupError("The database has no migration revision.")
    return revision


def create_backup(
    database_path: Path,
    backup_dir: Path,
    *,
    app_version: str,
    kind: BackupKind,
) -> BackupResult:
    revision = current_revision(database_path)
    return create_verified_backup(
        database_path,
        backup_dir,
        from_revision=revision,
        to_revision=revision,
        app_version=app_version,
        kind=kind,
    )


def create_daily_backup_if_due(
    database_path: Path,
    backup_dir: Path,
    *,
    app_version: str,
    now: datetime | None = None,
) -> BackupResult | None:
    current_time = now or datetime.now(UTC)
    daily_dir = backup_dir / "daily"
    if daily_dir.exists():
        for manifest_path in daily_dir.glob("*.json"):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise BackupError(f"Could not inspect a daily backup manifest: {error}") from error
            if not isinstance(manifest, dict):
                raise BackupError(f"Invalid daily backup manifest: {manifest_path.name}")
            created_at = manifest.get("created_at")
            if manifest.get("kind") == "daily" and isinstance(created_at, str):
                try:
                    created_date = datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(UTC).date()
                except ValueError as error:
                    raise BackupError(f"Invalid daily backup timestamp in {manifest_path.name}") from error
                if created_date == current_time.astimezone(UTC).date():
                    return None
    return create_backup(database_path, backup_dir, app_version=app_version, kind="daily")


def list_backups(backup_dir: Path) -> list[BackupRecord]:
    records: list[BackupRecord] = []
    for folder in BACKUP_FOLDERS:
        directory = backup_dir / folder
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.db"), key=lambda candidate: candidate.name, reverse=True):
            manifest_path = path.with_suffix(".json")
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("manifest is not an object")
                backup_id = manifest.get("sha256")
                kind = manifest.get("kind")
                created_at = manifest.get("created_at")
                valid = (
                    manifest.get("file") == path.name
                    and isinstance(backup_id, str)
                    and CHECKSUM_RE.fullmatch(backup_id) is not None
                    and kind in BACKUP_FOLDERS
                    and isinstance(created_at, str)
                )
                records.append(
                    BackupRecord(
                        id=backup_id if valid else None,
                        name=path.name,
                        kind=kind if isinstance(kind, str) else folder,
                        created_at=created_at if isinstance(created_at, str) else None,
                        size_bytes=path.stat().st_size,
                        restorable=bool(valid and path.is_file()),
                        issue=None if valid and path.is_file() else "Backup manifest is missing or invalid.",
                    )
                )
            except (OSError, ValueError, json.JSONDecodeError) as error:
                try:
                    size_bytes = path.stat().st_size
                except OSError:
                    size_bytes = 0
                records.append(
                    BackupRecord(
                        id=None,
                        name=path.name,
                        kind=folder,
                        created_at=None,
                        size_bytes=size_bytes,
                        restorable=False,
                        issue=f"Could not read backup manifest: {error}",
                    )
                )
    return sorted(records, key=lambda record: record.created_at or "", reverse=True)


def _find_backup(backup_dir: Path, backup_id: str) -> tuple[Path, dict[str, object]]:
    if CHECKSUM_RE.fullmatch(backup_id) is None:
        raise BackupError("Invalid backup identifier.")
    for folder in BACKUP_FOLDERS:
        for path in (backup_dir / folder).glob("*.db"):
            manifest_path = path.with_suffix(".json")
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(manifest, dict):
                continue
            if manifest.get("sha256") == backup_id and manifest.get("file") == path.name:
                return path, manifest
    raise BackupError("The selected backup is no longer available.")


def _verify_listed_backup(path: Path, manifest: dict[str, object], backup_id: str) -> None:
    if not path.is_file() or sha256_of(path) != backup_id:
        raise BackupError("The backup checksum does not match its manifest.")
    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            revision = migration_revision(connection)
            counts = table_counts(connection)
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise BackupError(f"The backup database cannot be read: {error}") from error
    if revision is None or manifest.get("table_counts") != counts:
        raise BackupError("The backup does not match its recorded database contents.")
    if ScriptDirectory.from_config(alembic_config(script_location=MIGRATIONS_DIR)).get_revision(revision) is None:
        raise BackupError("The selected backup was created by a newer or unknown PrintFlow version.")
    verify_backup(path, revision, counts)


def stage_restore(
    backup_dir: Path,
    *,
    backup_id: str,
    actor_employee_id: uuid.UUID | None,
) -> RestoreStage:
    path, manifest = _find_backup(backup_dir, backup_id)
    _verify_listed_backup(path, manifest, backup_id)

    restore_id = str(uuid.uuid4())
    staging_dir = backup_dir / "restore-staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged_path = staging_dir / f"{restore_id}.db"
    marker_path = staging_dir / f"{restore_id}.json"
    try:
        shutil.copyfile(path, staged_path)
        _verify_listed_backup(staged_path, manifest, backup_id)
        marker = {
            "restore_id": restore_id,
            "backup_id": backup_id,
            "actor_employee_id": str(actor_employee_id) if actor_employee_id else None,
            "requested_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        marker_path.write_text(json.dumps(marker, separators=(",", ":")), encoding="utf-8")
    except (OSError, BackupError):
        staged_path.unlink(missing_ok=True)
        marker_path.unlink(missing_ok=True)
        raise
    logger.info("Verified restore staged for backup %s", backup_id[:12])
    return RestoreStage(restore_id, backup_id, staged_path, marker_path)


def record_restore_completions(database: Database, backup_dir: Path) -> None:
    staging_dir = backup_dir / "restore-staging"
    if not staging_dir.exists():
        return
    for marker_path in sorted(staging_dir.glob("*.applied.json")):
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            restore_id = str(uuid.UUID(marker["restore_id"]))
            backup_id = marker["backup_id"]
            actor_value = marker.get("actor_employee_id")
            actor_id = uuid.UUID(actor_value) if actor_value is not None else None
            if marker_path.stem != f"{restore_id}.applied" or CHECKSUM_RE.fullmatch(backup_id) is None:
                raise ValueError("restore marker identity is invalid")
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise BackupError(f"Could not read completed restore marker {marker_path.name}: {error}") from error

        with database.transaction() as session:
            existing = session.scalar(
                select(AuditLog.id).where(
                    AuditLog.action == "backup.restore_completed",
                    AuditLog.target_type == "restore",
                    AuditLog.target_id == restore_id,
                )
            )
            if existing is None:
                actor = session.get(Employee, actor_id) if actor_id else None
                audit.record(
                    session,
                    action="backup.restore_completed",
                    outcome="success",
                    actor_employee_id=actor.id if actor else None,
                    target_type="restore",
                    target_id=restore_id,
                    details={"backup_id": backup_id},
                )
        try:
            marker_path.unlink()
        except OSError:
            logger.warning("Completed restore marker could not be removed: %s", marker_path.name)
