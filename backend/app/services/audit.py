"""Writing audit entries.

``record`` adds an entry to the caller's open transaction, so the entry is
committed together with the action it describes, or rolled back with it::

    with database.transaction() as session:
        employee.failed_login_count += 1
        audit.record(session, action="auth.login", outcome="failure", ...)

Secrets must never reach the audit log. As a safety net, ``record`` rejects
``details`` keys that suggest a secret or a typed username (anything
containing "password", "token", "hash", "code", "secret" or "username") and
only accepts short plain values. Callers identify people by employee id.
"""

from __future__ import annotations

import json
import uuid
from typing import Literal

from sqlalchemy.orm import Session

from backend.app.db import clock
from backend.app.models.audit_log import AuditLog

Outcome = Literal["success", "failure", "denied"]
DetailValue = str | int | bool | None

FORBIDDEN_KEY_PARTS = ("password", "token", "hash", "code", "secret", "username")
MAX_DETAIL_VALUE_LENGTH = 200
MAX_DETAIL_KEYS = 20


class AuditDetailsError(ValueError):
    """``details`` contained something that must not be audited."""


def _check_details(details: dict[str, DetailValue]) -> None:
    if len(details) > MAX_DETAIL_KEYS:
        raise AuditDetailsError("too many audit detail keys")
    for key, value in details.items():
        lowered = key.lower()
        if any(part in lowered for part in FORBIDDEN_KEY_PARTS):
            raise AuditDetailsError(f"audit detail key {key!r} is not allowed (possible secret)")
        if value is not None and not isinstance(value, (str, int, bool)):
            raise AuditDetailsError(f"audit detail {key!r} must be a plain value")
        if isinstance(value, str) and len(value) > MAX_DETAIL_VALUE_LENGTH:
            raise AuditDetailsError(f"audit detail {key!r} is too long")


def record(
    session: Session,
    *,
    action: str,
    outcome: Outcome,
    actor_employee_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    details: dict[str, DetailValue] | None = None,
) -> AuditLog:
    if details:
        _check_details(details)
    entry = AuditLog(
        occurred_at=clock.utc_now(),
        actor_employee_id=actor_employee_id,
        action=action,
        outcome=outcome,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        details=json.dumps(details, sort_keys=True, separators=(",", ":")) if details else None,
    )
    session.add(entry)
    return entry
