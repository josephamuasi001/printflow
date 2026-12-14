"""Employee sessions.

After signing in, React sends the session token on every request in the
``X-PrintFlow-Session`` header (in addition to the per-launch API token).
Every request re-checks the session in the database, so a revoked session
stops working immediately.

Order of checks on each request (``authenticate``):

1. Look up the SHA-256 of the token. Unknown or revoked -> 401.
2. Past ``expires_at`` (12 h after sign-in)  -> revoke as "expired", 401.
3. Idle for 15 minutes or more               -> revoke as "idle_timeout", 401.
   This check uses the stored ``last_seen_at`` BEFORE it is refreshed, so a
   request after a long pause can never revive the session.
4. Employee deactivated                       -> revoke as "deactivated", 401.
5. Otherwise refresh ``last_seen_at`` if it is at least a minute old.

``expires_at`` is set once, when the session is created, and never changed.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth import policy
from backend.app.auth.roles import Permission, permissions_for
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models.employee import Employee
from backend.app.models.employee_session import EmployeeSession
from backend.app.services import audit

SESSION_HEADER = "X-PrintFlow-Session"
_TOKEN_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class SessionInvalidError(Exception):
    """No valid session: missing, unknown, revoked, expired or idle."""


@dataclass(frozen=True)
class AuthContext:
    """Who is making the request. Never contains the session token."""

    employee_id: uuid.UUID
    username: str
    full_name: str
    role: str
    must_change_password: bool
    session_id: uuid.UUID
    session_expires_at: datetime
    last_seen_at: datetime

    @property
    def permissions(self) -> frozenset[Permission]:
        return permissions_for(self.role)

    @property
    def idle_expires_at(self) -> datetime:
        return min(self.last_seen_at + policy.SESSION_IDLE_TIMEOUT, self.session_expires_at)


def new_token() -> str:
    """32 random bytes from the operating system's secure generator, as hex."""
    return secrets.token_hex(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def context_for(employee: Employee, session_row: EmployeeSession) -> AuthContext:
    return AuthContext(
        employee_id=employee.id,
        username=employee.username,
        full_name=employee.full_name,
        role=employee.role,
        must_change_password=employee.must_change_password,
        session_id=session_row.id,
        session_expires_at=session_row.expires_at,
        last_seen_at=session_row.last_seen_at,
    )


def create_session(session: Session, employee: Employee, now: datetime) -> tuple[str, EmployeeSession]:
    """Add a new session row; returns (token, row). The token is not stored."""
    token = new_token()
    row = EmployeeSession(
        id=new_id(),
        employee_id=employee.id,
        token_hash=hash_token(token),
        created_at=now,
        last_seen_at=now,
        expires_at=now + policy.SESSION_ABSOLUTE_LIFETIME,
    )
    session.add(row)
    return token, row


def revoke(row: EmployeeSession, reason: str, now: datetime) -> None:
    if row.revoked_at is None:
        row.revoked_at = now
        row.revoke_reason = reason


def revoke_all_for_employee(
    session: Session,
    employee_id: uuid.UUID,
    reason: str,
    now: datetime,
    *,
    keep_session_id: uuid.UUID | None = None,
) -> int:
    """Revoke every open session of an employee (except ``keep_session_id``)
    inside the caller's transaction. Returns how many were revoked."""
    query = select(EmployeeSession).where(
        EmployeeSession.employee_id == employee_id, EmployeeSession.revoked_at.is_(None)
    )
    if keep_session_id is not None:
        query = query.where(EmployeeSession.id != keep_session_id)
    rows = list(session.scalars(query))
    for row in rows:
        revoke(row, reason, now)
    return len(rows)


def _end_reason(row: EmployeeSession, employee: Employee, now: datetime) -> str | None:
    if now >= row.expires_at:
        return "expired"
    if now - row.last_seen_at >= policy.SESSION_IDLE_TIMEOUT:
        return "idle_timeout"
    if employee.is_archived:
        return "deactivated"
    return None


def authenticate(database: Database, token: str | None) -> AuthContext:
    """Resolve a session token to an AuthContext, or raise SessionInvalidError."""
    if not token or not _TOKEN_PATTERN.fullmatch(token):
        raise SessionInvalidError()
    token_hash = hash_token(token)
    now = clock.utc_now()

    with database.read() as session:
        found = session.execute(
            select(EmployeeSession, Employee)
            .join(Employee, Employee.id == EmployeeSession.employee_id)
            .where(EmployeeSession.token_hash == token_hash)
        ).one_or_none()
    if found is None:
        raise SessionInvalidError()
    row, employee = found
    if row.revoked_at is not None:
        raise SessionInvalidError()

    if _end_reason(row, employee, now) is None and now - row.last_seen_at < policy.LAST_SEEN_WRITE_INTERVAL:
        return context_for(employee, row)  # valid, and no write needed

    # Something must be written: either the session ends now, or last_seen_at
    # is refreshed. Re-read inside the write transaction so a concurrent
    # logout or revocation is respected.
    ended = False
    with database.transaction() as session:
        now = clock.utc_now()
        row = session.get(EmployeeSession, row.id, populate_existing=True)
        employee = session.get(Employee, employee.id, populate_existing=True)
        if row is None or employee is None or row.revoked_at is not None:
            ended = True
        else:
            reason = _end_reason(row, employee, now)
            if reason is not None:
                revoke(row, reason, now)
                audit.record(
                    session,
                    action="auth.session_ended",
                    outcome="denied",
                    actor_employee_id=employee.id,
                    target_type="employee_session",
                    target_id=row.id,
                    details={"reason": reason},
                )
                ended = True
            else:
                row.last_seen_at = now
    if ended:
        raise SessionInvalidError()
    return context_for(employee, row)
