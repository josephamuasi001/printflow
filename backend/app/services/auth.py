"""First-run setup, sign-in, sign-out, changing your own password and owner
recovery.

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
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth import passwords, policy, recovery
from backend.app.auth.passwords import PasswordProblem
from backend.app.auth.roles import Role
from backend.app.auth.sessions import AuthContext, context_for, create_session, revoke, revoke_all_for_employee
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models.app_metadata import AppMetadata
from backend.app.models.employee import FULL_NAME_MAX_LENGTH, Employee
from backend.app.models.employee_session import EmployeeSession
from backend.app.services import audit, order_numbers

if TYPE_CHECKING:
    from backend.app.services.shop import ShopProfile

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


class CurrentPasswordIncorrectError(Exception):
    """Change-password: the current password was wrong."""


class AccountLockedError(Exception):
    """Change-password while the account is locked."""


class RecoveryFailedError(Exception):
    """Recovery code, username or account not valid. Carries no reason."""


class NotAnAdminError(ValueError):
    """Local recovery: the chosen account is not an Owner/Admin."""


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


@dataclass(frozen=True)
class ShopSetup:
    """The shop details from the "Create your shop" steps, already cleaned."""

    profile: ShopProfile
    order_code: str  # validated, four letters A-Z
    starter_catalogue: bool


def setup_owner(
    database: Database, *, username: str, full_name: str, password: str, shop: ShopSetup | None = None
) -> SetupResult:
    """Create the first Owner/Admin, sign them in, issue the recovery code.

    With ``shop``, the same transaction also stores the shop's details, its
    order-number code and, if asked, the price-free starter catalogue, so a
    new shop is either fully created or not at all.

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
        if shop is not None:
            _create_shop(session, employee.id, shop, now)
        context = context_for(employee, row)
    logger.info("First-run setup completed: owner account created")
    return SetupResult(SignedIn(token, context), code)


def _create_shop(session: Session, owner_id: uuid.UUID, shop: ShopSetup, now: datetime) -> None:
    # Imported here: the shop and pricing services import this module.
    from backend.app.services import shop as shop_service
    from backend.app.services.pricing import starter_seed

    session.flush()  # the owner row exists before anything refers to it
    changed = shop_service.write_profile(session, shop.profile, shop_service.ShopProfile())
    audit.record(
        session,
        action="settings.shop_profile_changed",
        outcome="success",
        actor_employee_id=owner_id,
        target_type="setting",
        target_id="shop",
        details={"changed": ",".join(changed), "first_time": True},
    )
    old, new = order_numbers.set_code(session, shop.order_code, now)
    audit.record(
        session,
        action="settings.order_number_code_changed",
        outcome="success",
        actor_employee_id=owner_id,
        target_type="setting",
        target_id=order_numbers.ORDER_NUMBER_CODE_KEY,
        details={"previous": old, "new": new},
    )
    if shop.starter_catalogue and not starter_seed.has_pricing(session):
        starter_seed.add_starter_catalogue(session, owner_id)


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


def register_failed_password(
    session: Session,
    employee: Employee,
    now: datetime,
    *,
    action: str,
    actor_employee_id: uuid.UUID | None,
) -> None:
    """Count a wrong password towards the lockout (inside the caller's
    transaction). Used by sign-in and by change-password, so guessing the
    current password from an unlocked session is limited in the same way."""
    employee.failed_login_count += 1
    attempts = employee.failed_login_count
    audit.record(
        session,
        action=action,
        outcome="failure",
        actor_employee_id=actor_employee_id,
        target_type="employee",
        target_id=employee.id,
        details={"reason": "wrong_password", "failed_attempts": attempts},
    )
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
        register_failed_password(session, employee, now, action="auth.login", actor_employee_id=None)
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


# --- Changing your own password ---------------------------------------------------


def change_password(
    database: Database, context: AuthContext, *, current_password: str, new_password: str
) -> int:
    """Change the signed-in employee's password. Returns how many OTHER
    sessions were ended (this session stays signed in).

    The current password is required even when the change is forced, so a
    session left open on an unattended PC cannot be used to take over the
    account. Wrong current passwords count towards the lockout.
    """
    with database.read() as session:
        employee = session.get(Employee, context.employee_id)
    if employee is None or employee.is_archived:
        raise InvalidCredentialsError()
    if employee.is_locked(clock.utc_now()):
        raise AccountLockedError()

    # Rules first (cheap, and reveal nothing to someone already signed in).
    problems = passwords.password_problems(new_password, username=employee.username, full_name=employee.full_name)
    if new_password == current_password:
        problems.append(PasswordProblem("same_as_current", "Choose a password different from your current one."))
    if problems:
        raise PasswordRejectedError(problems)

    checked_hash = employee.password_hash
    current_ok = passwords.verify_secret(current_password, checked_hash)
    new_hash = passwords.hash_secret(new_password) if current_ok else None

    outcome = "changed"
    ended = 0
    with database.transaction() as session:
        now = clock.utc_now()
        fresh = session.get(Employee, employee.id, populate_existing=True)
        assert fresh is not None
        if fresh.is_locked(now):
            outcome = "locked"
        elif fresh.password_hash != checked_hash:
            outcome = "wrong"  # changed by someone else meanwhile; nothing counted
        elif not current_ok:
            register_failed_password(
                session, fresh, now, action="auth.password_change", actor_employee_id=fresh.id
            )
            outcome = "wrong"
        else:
            assert new_hash is not None
            was_required = fresh.must_change_password
            fresh.password_hash = new_hash
            fresh.must_change_password = False
            fresh.password_changed_at = now
            fresh.failed_login_count = 0
            fresh.locked_until = None
            ended = revoke_all_for_employee(
                session, fresh.id, "password_changed", now, keep_session_id=context.session_id
            )
            audit.record(
                session,
                action="auth.password_change",
                outcome="success",
                actor_employee_id=fresh.id,
                target_type="employee",
                target_id=fresh.id,
                details={"was_required": was_required, "other_sessions_ended": ended},
            )
    if outcome == "locked":
        raise AccountLockedError()
    if outcome == "wrong":
        raise CurrentPasswordIncorrectError()
    return ended


# --- Owner recovery ------------------------------------------------------------------


def restore_admin_access(
    session: Session,
    employee: Employee,
    new_password_hash: str,
    now: datetime,
    *,
    method: str,
    new_recovery_code_hash: str | None,
) -> int:
    """Give an Owner/Admin account a new password and make it usable again
    (unlocked, reactivated if deactivated). Ends all of its sessions.
    Used by recovery-by-code and by the local recovery command."""
    reactivated = employee.is_archived
    employee.unarchive()
    employee.password_hash = new_password_hash
    employee.must_change_password = False
    employee.password_changed_at = now
    employee.failed_login_count = 0
    employee.locked_until = None
    ended = revoke_all_for_employee(session, employee.id, "password_reset", now)
    if new_recovery_code_hash is not None:
        recovery.store_code_hash(session, new_recovery_code_hash, now)
    audit.record(
        session,
        action="auth.owner_recovered",
        outcome="success",
        target_type="employee",
        target_id=employee.id,
        details={
            "method": method,
            "reactivated": reactivated,
            "sessions_ended": ended,
            "new_recovery_issued": new_recovery_code_hash is not None,
        },
    )
    return ended


def _stored_recovery_hash(session: Session) -> str | None:
    return session.scalar(select(AppMetadata.value).where(AppMetadata.key == recovery.RECOVERY_CODE_HASH_KEY))


def _find_admin(session: Session, username: str) -> Employee | None:
    normalised = normalise_username(username)
    if not USERNAME_PATTERN.fullmatch(normalised):
        return None
    employee = session.scalar(select(Employee).where(Employee.username == normalised))
    if employee is None or employee.role != Role.ADMIN.value:
        return None
    return employee


def recover_with_code(database: Database, *, username: str, recovery_code: str, new_password: str) -> str:
    """Use the one-time recovery code to set a new password on an Owner/Admin
    account. The code is used up: a NEW code is generated, stored (as a hash)
    and returned; it must be shown to the owner once.

    Every failure (wrong code, unknown username, account not an admin) gives
    the same ``RecoveryFailedError``. The code is always checked first with
    one scrypt computation, so those cases cost the same.
    """
    with database.read() as session:
        stored = _stored_recovery_hash(session)
    normalised_code = recovery.normalise_code(recovery_code)
    if stored is None:
        passwords.dummy_verify(normalised_code)
        code_ok = False
    else:
        code_ok = passwords.verify_secret(normalised_code, stored)

    target: Employee | None = None
    if code_ok:
        with database.read() as session:
            target = _find_admin(session, username)

    if not code_ok or target is None:
        with database.transaction() as session:
            audit.record(
                session,
                action="auth.owner_recovered",
                outcome="failure",
                details={"method": "recovery_code", "reason": "wrong_code" if not code_ok else "not_an_admin"},
            )
        raise RecoveryFailedError()

    problems = passwords.password_problems(new_password, username=target.username, full_name=target.full_name)
    if problems:
        raise PasswordRejectedError(problems)

    new_hash = passwords.hash_secret(new_password)
    new_code = recovery.new_code()
    new_code_hash = recovery.hash_code(new_code)

    with database.transaction() as session:
        # The code must still be the one we checked: two simultaneous
        # recoveries with the same code cannot both succeed.
        if _stored_recovery_hash(session) != stored:
            raise RecoveryFailedError()
        fresh = session.get(Employee, target.id, populate_existing=True)
        if fresh is None or fresh.role != Role.ADMIN.value:
            raise RecoveryFailedError()
        restore_admin_access(
            session, fresh, new_hash, clock.utc_now(), method="recovery_code", new_recovery_code_hash=new_code_hash
        )
    logger.info("Owner access recovered with the recovery code; a new code was issued")
    return new_code


def recover_locally(
    database: Database, *, username: str, new_password: str, issue_new_code: bool
) -> str | None:
    """Local recovery command (needs access to this Windows account's data
    folder). Returns the new recovery code if one was requested."""
    with database.read() as session:
        target = _find_admin(session, username)
    if target is None:
        raise NotAnAdminError("No Owner/Admin account has that username.")
    problems = passwords.password_problems(new_password, username=target.username, full_name=target.full_name)
    if problems:
        raise PasswordRejectedError(problems)

    new_hash = passwords.hash_secret(new_password)
    new_code = recovery.new_code() if issue_new_code else None
    new_code_hash = recovery.hash_code(new_code) if new_code else None
    with database.transaction() as session:
        fresh = session.get(Employee, target.id, populate_existing=True)
        if fresh is None or fresh.role != Role.ADMIN.value:
            raise NotAnAdminError("No Owner/Admin account has that username.")
        restore_admin_access(
            session, fresh, new_hash, clock.utc_now(), method="local_command", new_recovery_code_hash=new_code_hash
        )
    return new_code
