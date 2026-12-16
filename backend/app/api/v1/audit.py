"""Read-only, paginated access to the append-only audit history."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.models.audit_log import AuditLog
from backend.app.models.employee import Employee

router = APIRouter(prefix="/audit", tags=["audit"])


class AuditEntryOut(BaseModel):
    id: str
    occurred_at: datetime
    actor_employee_id: str | None
    actor_full_name: str | None
    action: str
    outcome: str
    target_type: str | None
    target_id: str | None
    details: dict[str, Any] | None


class AuditPageOut(BaseModel):
    entries: list[AuditEntryOut]
    total: int
    limit: int
    offset: int


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available.", code="service_unavailable")
    return database


@router.get("", response_model=AuditPageOut)
def list_audit(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    action: Annotated[str | None, Query(max_length=64)] = None,
    outcome: Literal["success", "failure", "denied"] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    _auth=require(Permission.AUDIT_VIEW),
) -> AuditPageOut:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ApiError(422, "The start date must not be after the end date.", code="invalid_date_range")

    predicates = []
    if action:
        predicates.append(AuditLog.action.like(f"%{action}%"))
    if outcome is not None:
        predicates.append(AuditLog.outcome == outcome)
    if date_from is not None:
        predicates.append(AuditLog.occurred_at >= datetime.combine(date_from, time.min, tzinfo=UTC))
    if date_to is not None:
        predicates.append(AuditLog.occurred_at <= datetime.combine(date_to, time.max, tzinfo=UTC))

    database = _database(request)
    with database.read() as session:
        total = session.scalar(select(func.count()).select_from(AuditLog).where(*predicates)) or 0
        rows = session.execute(
            select(AuditLog, Employee.full_name)
            .outerjoin(Employee, Employee.id == AuditLog.actor_employee_id)
            .where(*predicates)
            .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()

    entries: list[AuditEntryOut] = []
    for row, actor_full_name in rows:
        try:
            details = json.loads(row.details) if row.details is not None else None
        except json.JSONDecodeError as error:
            raise ApiError(500, "An audit entry contains invalid details.", code="audit_data_invalid") from error
        if details is not None and not isinstance(details, dict):
            raise ApiError(500, "An audit entry contains invalid details.", code="audit_data_invalid")
        entries.append(
            AuditEntryOut(
                id=str(row.id),
                occurred_at=row.occurred_at,
                actor_employee_id=str(row.actor_employee_id) if row.actor_employee_id else None,
                actor_full_name=actor_full_name,
                action=row.action,
                outcome=row.outcome,
                target_type=row.target_type,
                target_id=row.target_id,
                details=details,
            )
        )
    return AuditPageOut(entries=entries, total=total, limit=limit, offset=offset)
