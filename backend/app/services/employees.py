"""Employee management (Owner/Admin only).

Every change runs in one BEGIN IMMEDIATE transaction that:

1. reloads the ACTING admin and checks again that they are active and hold
   ``employees.manage``. The route already checked this, but another admin
   could have demoted or deactivated them a moment earlier;
2. applies the change, revoking sessions where needed, in the same
   transaction (so a deactivated employee is signed out at the same instant);
3. writes the audit entry.

Last-admin safeguard: PrintFlow always keeps at least one ACTIVE Owner/Admin.
Demoting or deactivating the last one is refused. Because the count happens
inside the BEGIN IMMEDIATE transaction, two admins demoting each other at the
same moment cannot both succeed: SQLite runs the second transaction only
after the first has committed, and it then sees one admin left.

Role changes need no session revocation: permissions are read from the
database on every request, so a new role applies to the very next request.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth import passwords
from backend.app.auth.roles import Permission, Role, has_permission
from backend.app.auth.sessions import AuthContext, revoke_all_for_employee
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models.employee import Employee
from backend.app.services import audit
from backend.app.services.auth import PasswordRejectedError, validate_full_name, validate_username


class EmployeeNotFoundError(Exception):
    pass


class UsernameTakenError(Exception):
    pass


class LastAdminError(Exception):
    pass


class NotPermittedError(Exception):
    """The acting admin no longer has permission (changed meanwhile)."""


class InvalidRoleError(ValueError):
    pass


class SelfActionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _validate_role(role: str) -> str:
    try:
        return Role(role).value
    except ValueError:
        raise InvalidRoleError(f"Unknown role {role!r}.") from None


def _check_actor(session: Session, actor: AuthContext) -> Employee:
    employee = session.get(Employee, actor.employee_id, populate_existing=True)
    if (
        employee is None
        or employee.is_archived
        or not has_permission(employee.role, Permission.EMPLOYEES_MANAGE)
    ):
        raise NotPermittedError()
    return employee


def _target(session: Session, employee_id: uuid.UUID) -> Employee:
    employee = session.get(Employee, employee_id, populate_existing=True)
    if employee is None:
        raise EmployeeNotFoundError()
    return employee


def active_admin_count(session: Session) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(Employee)
            .where(Employee.role == Role.ADMIN.value, Employee.archived_at.is_(None))
        )
        or 0
    )


def _guard_last_admin(session: Session, target: Employee, *, losing_admin: bool) -> None:
    if losing_admin and target.role == Role.ADMIN.value and not target.is_archived:
        if active_admin_count(session) <= 1:
            raise LastAdminError()


def _record(session: Session, actor: Employee, action: str, target: Employee, **details: str | int | bool) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor.id,
        target_type="employee",
        target_id=target.id,
        details=details or None,
    )


def _check_password(password: str, username: str, full_name: str) -> None:
    problems = passwords.password_problems(password, username=username, full_name=full_name)
    if problems:
        raise PasswordRejectedError(problems)


# --- Reading -----------------------------------------------------------------------


def list_employees(database: Database) -> list[Employee]:
    """All employees, active first, then by name."""
    with database.read() as session:
        return list(
            session.scalars(
                select(Employee).order_by(Employee.archived_at.is_not(None), Employee.full_name, Employee.username)
            )
        )


# --- Changes -----------------------------------------------------------------------


def create_employee(
    database: Database,
    actor: AuthContext,
    *,
    username: str,
    full_name: str,
    role: str,
    temporary_password: str,
) -> Employee:
    """New employee with an admin-chosen temporary password. They must change
    it the first time they sign in."""
    username = validate_username(username)
    full_name = validate_full_name(full_name)
    role = _validate_role(role)
    _check_password(temporary_password, username, full_name)
    with database.read() as session:
        if session.scalar(select(Employee.id).where(Employee.username == username)) is not None:
            raise UsernameTakenError()

    password_hash = passwords.hash_secret(temporary_password)

    with database.transaction() as session:
        acting = _check_actor(session, actor)
        if session.scalar(select(Employee.id).where(Employee.username == username)) is not None:
            raise UsernameTakenError()
        now = clock.utc_now()
        employee = Employee(
            id=new_id(),
            username=username,
            full_name=full_name,
            role=role,
            password_hash=password_hash,
            must_change_password=True,
            password_changed_at=now,
        )
        session.add(employee)
        session.flush()
        _record(session, acting, "employee.created", employee, role=role)
    return employee


def update_employee(
    database: Database,
    actor: AuthContext,
    employee_id: uuid.UUID,
    *,
    full_name: str | None = None,
    role: str | None = None,
) -> Employee:
    new_name = validate_full_name(full_name) if full_name is not None else None
    new_role = _validate_role(role) if role is not None else None

    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        details: dict[str, str | int | bool] = {}
        if new_role is not None and new_role != employee.role:
            _guard_last_admin(session, employee, losing_admin=new_role != Role.ADMIN.value)
            details.update(from_role=employee.role, to_role=new_role)
            employee.role = new_role
        if new_name is not None and new_name != employee.full_name:
            employee.full_name = new_name
            details["name_changed"] = True
        if details:
            _record(session, acting, "employee.updated", employee, **details)
    return employee


def reset_password(
    database: Database, actor: AuthContext, employee_id: uuid.UUID, *, temporary_password: str
) -> Employee:
    """Admin sets a temporary password; the employee must change it at their
    next sign-in. All their sessions end immediately; any lock is cleared."""
    if employee_id == actor.employee_id:
        raise SelfActionError("use_change_password", "Use Change password for your own account.")
    with database.read() as session:
        target = _target(session, employee_id)
    _check_password(temporary_password, target.username, target.full_name)
    password_hash = passwords.hash_secret(temporary_password)

    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        now = clock.utc_now()
        employee.password_hash = password_hash
        employee.must_change_password = True
        employee.password_changed_at = now
        employee.failed_login_count = 0
        employee.locked_until = None
        ended = revoke_all_for_employee(session, employee.id, "password_reset", now)
        _record(session, acting, "employee.password_reset", employee, sessions_ended=ended)
    return employee


def deactivate(database: Database, actor: AuthContext, employee_id: uuid.UUID) -> Employee:
    """Archive the employee and sign them out everywhere, in one transaction."""
    if employee_id == actor.employee_id:
        raise SelfActionError("cannot_deactivate_self", "You cannot deactivate your own account.")
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        if employee.is_archived:
            return employee
        _guard_last_admin(session, employee, losing_admin=True)
        now = clock.utc_now()
        employee.archive()
        ended = revoke_all_for_employee(session, employee.id, "deactivated", now)
        _record(session, acting, "employee.deactivated", employee, sessions_ended=ended)
    return employee


def reactivate(database: Database, actor: AuthContext, employee_id: uuid.UUID) -> Employee:
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        if not employee.is_archived:
            return employee
        employee.unarchive()
        employee.failed_login_count = 0
        employee.locked_until = None
        _record(session, acting, "employee.reactivated", employee)
    return employee


def unlock(database: Database, actor: AuthContext, employee_id: uuid.UUID) -> Employee:
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        employee = _target(session, employee_id)
        was_locked = employee.is_locked(clock.utc_now())
        employee.locked_until = None
        employee.failed_login_count = 0
        _record(session, acting, "employee.unlocked", employee, was_locked=was_locked)
    return employee


def is_locked(employee: Employee, now: datetime | None = None) -> bool:
    return employee.is_locked(now or clock.utc_now())
