"""Owner/Admin backup operations."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.backup import BackupError
from backend.app.db.session import Database
from backend.app.services import audit, backups as backup_service

router = APIRouter(prefix="/backups", tags=["backups"])


class BackupOut(BaseModel):
    id: str | None
    name: str
    kind: str
    created_at: datetime | None
    size_bytes: int
    restorable: bool
    issue: str | None


class BackupListOut(BaseModel):
    backups: list[BackupOut]


class BackupCreateOut(BaseModel):
    id: str
    name: str
    kind: str
    created_at: datetime
    size_bytes: int


class RestoreRequest(BaseModel):
    backup_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RestoreStageOut(BaseModel):
    restore_id: str
    message: str


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available.", code="service_unavailable")
    return database


def _backup_error(error: BackupError | OSError) -> ApiError:
    return ApiError(503, f"Backup operation failed: {error}", code="backup_operation_failed")


@router.get("", response_model=BackupListOut)
def list_backups(
    request: Request,
    _auth: AuthContext = require(Permission.BACKUPS_MANAGE),
) -> BackupListOut:
    try:
        records = backup_service.list_backups(request.app.state.settings.backup_dir)
    except OSError as error:
        raise ApiError(503, f"Could not list backups: {error}", code="backup_operation_failed") from error
    return BackupListOut(
        backups=[
            BackupOut(
                id=record.id,
                name=record.name,
                kind=record.kind,
                created_at=record.created_at,
                size_bytes=record.size_bytes,
                restorable=record.restorable,
                issue=record.issue,
            )
            for record in records
        ]
    )


@router.post("", response_model=BackupCreateOut, status_code=201)
def create_backup(
    request: Request,
    auth: AuthContext = require(Permission.BACKUPS_MANAGE),
) -> BackupCreateOut:
    database = _database(request)
    try:
        result = backup_service.create_backup(
            database.path,
            request.app.state.settings.backup_dir,
            app_version=request.app.version,
            kind="manual",
        )
    except (BackupError, OSError) as error:
        with database.transaction() as session:
            audit.record(
                session,
                action="backup.created",
                outcome="failure",
                actor_employee_id=auth.employee_id,
                target_type="backup",
                details={"kind": "manual"},
            )
        raise _backup_error(error) from error

    with database.transaction() as session:
        audit.record(
            session,
            action="backup.created",
            outcome="success",
            actor_employee_id=auth.employee_id,
            target_type="backup",
            target_id=result.sha256,
            details={"kind": "manual"},
        )
    return BackupCreateOut(
        id=result.sha256,
        name=result.path.name,
        kind="manual",
        created_at=result.created_at,
        size_bytes=result.path.stat().st_size,
    )


@router.post("/restore", response_model=RestoreStageOut, status_code=202)
def stage_backup_restore(
    body: RestoreRequest,
    request: Request,
    auth: AuthContext = require(Permission.BACKUPS_MANAGE),
) -> RestoreStageOut:
    database = _database(request)
    try:
        backup_service.create_backup(
            database.path,
            request.app.state.settings.backup_dir,
            app_version=request.app.version,
            kind="before-restore",
        )
        stage = backup_service.stage_restore(
            request.app.state.settings.backup_dir,
            backup_id=body.backup_id,
            actor_employee_id=auth.employee_id,
        )
    except (BackupError, OSError) as error:
        with database.transaction() as session:
            audit.record(
                session,
                action="backup.restore_requested",
                outcome="failure",
                actor_employee_id=auth.employee_id,
                target_type="backup",
                target_id=body.backup_id,
            )
        raise _backup_error(error) from error

    with database.transaction() as session:
        audit.record(
            session,
            action="backup.restore_requested",
            outcome="success",
            actor_employee_id=auth.employee_id,
            target_type="backup",
            target_id=body.backup_id,
            details={"restore_id": stage.restore_id},
        )
    return RestoreStageOut(
        restore_id=stage.restore_id,
        message="The backup is verified and staged. Confirm restore in the desktop app.",
    )
