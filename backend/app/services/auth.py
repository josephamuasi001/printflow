"""First-run setup, sign-in and sign-out.

Sign-in is built so that it does not reveal whether a username exists or
what state an account is in:

- Every failure (unknown username, wrong password, locked account,
  deactivated account) raises the same ``InvalidCredentialsError``, which the
  API turns into one identical 401 response.
- Every attempt performs exactly ONE scrypt computation with the current
  parameters, through the same concurrency limit: the real hash for an
  active account, a dummy one otherwise. Every failed attempt also writes
  one audit row. So the cost of each path is the same; tests count the
  scrypt calls rather than relying on wall-clock timing.

The slow password check runs OUTSIDE any database transaction, so other
requests are not blocked while it runs. A short ``BEGIN IMMEDIATE``
transaction then reloads the employee and records the outcome, so two
simultaneous attempts cannot miscount failures or bypass a lock.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth import passwords, policy, recovery
from backend.app.auth.passwords import PasswordProblem
from backend.app.auth.roles import Role
from backend.app.auth.sessions import AuthContext, context_for, create_session, revoke
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models.employee import FULL_NAME_MAX_LENGTH, Employee
from backend.app.models.employee_session import EmployeeSession
from backend.app.services import audit

logger = logging.getLogger(__name__)

USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]{3,32}$")


class InvalidCredentialsError(Exception):
    """Sign-in failed. Deliberately carries no reason."""


class SetupAlreadyDoneError(Exception):
    pass


class InvalidUsernameError(ValueError):
    pass


class InvalidFullNameError(ValueError):
    pass


class PasswordRejectedError(ValueError):
    def __init__(self, problems: list[PasswordProblem]) -> None:
        super().__init__("password rejected")
        self.problems = problems


@dataclass(frozen=True)
class SignedIn:
    token: str
    context: AuthContext


@dataclass(frozen=True)
class SetupResult:
    signed_in: SignedIn
    recovery_code: str


def normalise_username(raw: str) -> str:
    return raw.strip().lower()


def validate_username(raw: str) -> str:
    username = normalise_username(raw)
    if not USERNAME_PATTERN.fullmatch(username):
        raise InvalidUsernameError(
            "Usernames are 3-32 characters: letters a-z, digits, dot, underscore or hyphen."
        )
    return username


def validate_full_name(raw: str) -> str:
    full_name = " ".join(raw.split())
    if not full_name or len(full_name) > FULL_NAME_MAX_LENGTH:
        raise InvalidFullNameError(f"Enter a name of 1-{FULL_NAME_MAX_LENGTH} characters.")
    return full_name


# --- First-run setup -----------------------------------------------------------


def needs_setup(database: Database) -> bool:
    """True while no employee exists at all (archived ones count as existing)."""
    with database.read() as session:
        return not session.scalar(select(func.count()).select_from(Employee))


def setup_owner(database: Database, *, username: str, full_name: str, password: str) -> SetupResult:
    """Create the first Owner/Admin, sign them in, issue the recovery code.

    Allowed only while there are no employees; the check is repeated inside
    a BEGIN IMMEDIATE transaction, so two simultaneous setup requests cannot
    both succeed.
    """
    # Once set up, this endpoint is closed: answer 409 whatever was sent,
    # before looking at the input at all.
    if not needs_setup(database):
        raise SetupAlreadyDoneError()
    username = validate_username(username)
    full_name = validate_full_name(full_name)
    problems = passwords.password_problems(password, username=username, full_name=full_name)
    if problems:
        raise PasswordRejectedError(problems)

    # Slow hashing before the transaction, so the write lock is held briefly.
    password_hash = passwords.hash_secret(password)
    code = recovery.new_code()
    code_hash = recovery.hash_code(code)

    with database.transaction() as session:
        if session.scalar(select(func.count()).select_from(Employee)):
            raise SetupAlreadyDoneError()  # rolls back; nothing is written
        now = clock.utc_now()
        employee = Employee(
            id=new_id(),
            username=username,
            full_name=full_name,
            role=Role.ADMIN.value,
            password_hash=password_hash,
            must_change_password=False,
            password_changed_at=now,
            last_login_at=now,
        )
        session.add(employee)
        recovery.store_code_hash(session, code_hash, now)
        token, row = create_session(session, employee, now)
        audit.record(
            session,
            action="auth.setup_owner",
            outcome="success",
            actor_employee_id=employee.id,
            target_type="employee",
            target_id=employee.id,
            details={"role": Role.ADMIN.value, "session_started": True},
        )
        context = context_for(employee, row)
    logger.info("First-run setup completed: owner account created")
    return SetupResult(SignedIn(token, context), code)


# --- Sign-in -------------------------------------------------------------------


def login(database: Database, *, username: str, password: str) -> SignedIn:
    normalised = normalise_username(username)

    employee: Employee | None = None
    if USERNAME_PATTERN.fullmatch(normalised):
        with database.read() as session:
            employee = session.scalar(select(Employee).where(Employee.username == normalised))

    # Step 1: exactly one scrypt computation, outside any transaction.
    now = clock.utc_now()
    checked_hash: str | None = None
    if employee is not None and not employee.is_archived and not employee.is_locked(now):
        checked_hash = employee.password_hash
        password_ok = passwords.verify_secret(password, checked_hash)
    else:
        passwords.dummy_verify(password)
        password_ok = False

    # A second, separate computation only after a SUCCESSFUL sign-in whose
    # stored hash uses outdated parameters.
    upgraded_hash: str | None = None
    if password_ok and checked_hash is not None and passwords.needs_rehash(checked_hash):
        upgraded_hash = passwords.hash_secret(password)

    # Step 2: record the outcome in one short write transaction.
    result: SignedIn | None = None
    with database.transaction() as session:
        now = clock.utc_now()
        if employee is None:
            # The typed username is deliberately NOT recorded: people
            # sometimes type their password into the username box.
            audit.record(session, action="auth.login", outcome="failure", details={"reason": "unknown_account"})
        else:
            fresh = session.get(Employee, employee.id, populate_existing=True)
            assert fresh is not None  # employees are never deleted
            result = _record_attempt(session, fresh, now, checked_hash, password_ok, upgraded_hash)

    if result is None:
        raise InvalidCredentialsError()
    return result


def _record_attempt(
    session: Session,
    employee: Employee,
    now: datetime,
    checked_hash: str | None,
    password_ok: bool,
    upgraded_hash: str | None,
) -> SignedIn | None:
    def failed(reason: str, outcome: audit.Outcome = "failure", **extra: str | int | bool) -> None:
        audit.record(
            session,
            action="auth.login",
            outcome=outcome,
            target_type="employee",
            target_id=employee.id,
            details={"reason": reason, **extra},
        )

    if employee.is_archived:
        failed("account_inactive")
        return None
    if employee.is_locked(now) or checked_hash is None:
        # Locked now, or it was locked when the password check started (so
        # the password was never checked). Attempts during a lock are
        # recorded but do not extend it.
        failed("account_locked", outcome="denied")
        return None
    if employee.password_hash != checked_hash:
        failed("password_changed_during_attempt")  # rare race; not counted
        return None

    if not password_ok:
        employee.failed_login_count += 1
        attempts = employee.failed_login_count
        failed("wrong_password", failed_attempts=attempts)
        if attempts >= policy.MAX_FAILED_LOGINS:
            employee.locked_until = now + policy.LOCKOUT_DURATION
            # A fresh count of attempts starts after the lock expires.
            employee.failed_login_count = 0
            audit.record(
                session,
                action="auth.account_locked",
                outcome="success",
                target_type="employee",
                target_id=employee.id,
                details={"locked_minutes": int(policy.LOCKOUT_DURATION.total_seconds() // 60)},
            )
        return None

    employee.failed_login_count = 0
    employee.locked_until = None
    employee.last_login_at = now
    if upgraded_hash is not None:
        employee.password_hash = upgraded_hash  # same password, stronger parameters
    token, row = create_session(session, employee, now)
    audit.record(
        session,
        action="auth.login",
        outcome="success",
        actor_employee_id=employee.id,
        target_type="employee_session",
        target_id=row.id,
        details={"credential_upgraded": True} if upgraded_hash is not None else None,
    )
    return SignedIn(token, context_for(employee, row))


# --- Sign-out ------------------------------------------------------------------


def logout(database: Database, context: AuthContext) -> None:
    with database.transaction() as session:
        row = session.get(EmployeeSession, context.session_id, populate_existing=True)
        if row is None or row.revoked_at is not None:
            return
        revoke(row, "logout", clock.utc_now())
        audit.record(
            session,
            action="auth.logout",
            outcome="success",
            actor_employee_id=context.employee_id,
            target_type="employee_session",
            target_id=row.id,
        )
