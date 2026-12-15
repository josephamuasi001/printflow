"""Discounts and surcharges on orders (Phase 6, Milestone 2).

Owner's decisions:

- No automatic discounts: every adjustment is made by a person, with a
  reason (3-500 characters).
- A cashier (``orders.adjust``) may give PERCENTAGE discounts as long as all
  discounts on the order together stay within the cashier limit (10 % of
  the subtotal by default, configurable in pricing settings).
- Fixed-amount discounts, surcharges and anything above the limit need an
  Owner/Admin (``orders.adjust_unlimited``). Either the Owner/Admin does it
  while signed in, or they APPROVE the cashier's request by entering their
  own username and password on the cashier's screen. The approver is
  recorded on the adjustment and in the audit log.
- Adjustments are voided (with a reason), never edited or deleted. Voiding a
  discount raises the price, so the cashier may do it; voiding a surcharge
  lowers the price, so it needs the same Owner/Admin approval.
- The total can never go below zero.
- Only open, fully priced orders can be adjusted.

Approval passwords are checked exactly like sign-in (services/auth.py): one
scrypt computation outside any transaction, the same lockout counter, and an
audit row for every failure. The password and the typed username are never
logged or audited.

Order history (order_events) does not record adjustments: operators can read
it and must not see prices. The audit log records them instead.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth import passwords
from backend.app.auth.roles import Permission, permissions_for
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.order_adjustment import (
    ADJUSTMENT_KINDS,
    PERCENT_DISCOUNT,
    REASON_MAX_LENGTH,
    REASON_MIN_LENGTH,
    SURCHARGE,
    OrderAdjustment,
)
from backend.app.services import audit, money, order_pricing
from backend.app.services import auth as auth_service
from backend.app.services import orders as order_service
from backend.app.services.pricing.settings import read_cashier_limit

APPROVAL_ACTION = "orders.adjustment_approval"
MAX_AMOUNT_PESEWAS = 999_999_999


class AdjustmentNotFoundError(Exception):
    pass


class OrderNotPricedError(Exception):
    """Some active line has no price yet, so the order has no total."""


class ApprovalRequiredError(Exception):
    """Above what this employee may do alone: an Owner/Admin must approve."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ApprovalFailedError(Exception):
    """The approval sign-in failed. Deliberately carries no reason."""


@dataclass(frozen=True)
class Approval:
    """An Owner/Admin's own username and password, typed on this screen."""

    username: str
    password: str


def _clean_reason(raw: str | None) -> str:
    text = " ".join(raw.split()) if raw else ""
    if not REASON_MIN_LENGTH <= len(text) <= REASON_MAX_LENGTH:
        raise order_service.OrderInputError(
            "invalid_reason", f"Give a reason of {REASON_MIN_LENGTH}-{REASON_MAX_LENGTH} characters."
        )
    return text


def _clean_value(kind: str, basis_points: int | None, amount_pesewas: int | None) -> tuple[int | None, int | None]:
    if kind not in ADJUSTMENT_KINDS:
        raise order_service.OrderInputError("invalid_adjustment_kind", "Unknown kind of adjustment.")
    if kind == PERCENT_DISCOUNT:
        if amount_pesewas is not None or basis_points is None:
            raise order_service.OrderInputError("invalid_adjustment", "Enter the discount as a percentage.")
        if not 1 <= basis_points <= 10_000:
            raise order_service.OrderInputError("invalid_percent", "The discount must be from 0.01 % to 100 %.")
        return basis_points, None
    if basis_points is not None or amount_pesewas is None:
        raise order_service.OrderInputError("invalid_adjustment", "Enter the amount in cedis.")
    if not 1 <= amount_pesewas <= MAX_AMOUNT_PESEWAS:
        raise order_service.OrderInputError("invalid_amount", "The amount must be more than zero.")
    return None, amount_pesewas


# --- Owner/Admin approval -------------------------------------------------------------------


def verify_approval(database: Database, actor: AuthContext, approval: Approval) -> uuid.UUID:
    """Check an Owner/Admin's credentials like sign-in does. Every failure is
    audited (and wrong passwords count towards the lockout) in its own
    committed transaction, then ``ApprovalFailedError`` is raised."""
    normalised = auth_service.normalise_username(approval.username)
    employee: Employee | None = None
    if auth_service.USERNAME_PATTERN.fullmatch(normalised):
        with database.read() as session:
            employee = session.scalar(select(Employee).where(Employee.username == normalised))

    now = clock.utc_now()
    checked_hash: str | None = None
    if employee is not None and not employee.is_archived and not employee.is_locked(now):
        checked_hash = employee.password_hash
        password_ok = passwords.verify_secret(approval.password, checked_hash)
    else:
        passwords.dummy_verify(approval.password)
        password_ok = False

    approver_id: uuid.UUID | None = None
    with database.transaction() as session:
        now = clock.utc_now()

        def failed(reason: str, target: uuid.UUID | None = None, outcome: audit.Outcome = "failure") -> None:
            audit.record(
                session,
                action=APPROVAL_ACTION,
                outcome=outcome,
                actor_employee_id=actor.employee_id,
                target_type="employee" if target else None,
                target_id=target,
                details={"reason": reason},
            )

        if employee is None:
            failed("unknown_account")  # the typed username is deliberately not recorded
        else:
            fresh = session.get(Employee, employee.id, populate_existing=True)
            assert fresh is not None  # employees are never deleted
            if fresh.is_archived:
                failed("account_inactive", fresh.id)
            elif fresh.is_locked(now) or checked_hash is None:
                failed("account_locked", fresh.id, outcome="denied")
            elif fresh.password_hash != checked_hash:
                failed("password_changed_during_attempt", fresh.id)
            elif not password_ok:
                auth_service.register_failed_password(
                    session, fresh, now, action=APPROVAL_ACTION, actor_employee_id=actor.employee_id
                )
            elif Permission.ORDERS_ADJUST_UNLIMITED not in permissions_for(fresh.role):
                failed("not_permitted", fresh.id, outcome="denied")
            else:
                fresh.failed_login_count = 0
                approver_id = fresh.id
    if approver_id is None:
        raise ApprovalFailedError()
    return approver_id


def _approver_still_allowed(session: Session, approver_id: uuid.UUID) -> None:
    """Re-check inside the change's transaction (deactivated or demoted since?)."""
    approver = session.get(Employee, approver_id, populate_existing=True)
    if (
        approver is None
        or approver.is_archived
        or Permission.ORDERS_ADJUST_UNLIMITED not in permissions_for(approver.role)
    ):
        raise ApprovalFailedError()


def _approval_if_needed(database: Database, actor: AuthContext, approval: Approval | None) -> uuid.UUID | None:
    """Check the typed approval before the change's transaction (the password
    check is slow and must not hold the write lock). An Owner/Admin acting
    themselves needs none, so theirs is not checked."""
    if approval is None or Permission.ORDERS_ADJUST_UNLIMITED in actor.permissions:
        return None
    return verify_approval(database, actor, approval)


# --- adding and voiding -------------------------------------------------------------------------


def add_adjustment(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    *,
    version: int,
    kind: str,
    reason: str | None,
    basis_points: int | None = None,
    amount_pesewas: int | None = None,
    approval: Approval | None = None,
) -> order_service.OrderDetail:
    basis_points, amount_pesewas = _clean_value(kind, basis_points, amount_pesewas)
    clean_reason = _clean_reason(reason)
    approver_id = _approval_if_needed(database, actor, approval)

    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.ORDERS_ADJUST)
        order = order_service._visible_order(session, order_id, permissions)
        if not order.is_open:
            raise order_service.OrderClosedError()
        order_service._check_version(order, version)
        if order.total_pesewas is None or order.subtotal_pesewas is None:
            raise OrderNotPricedError()

        unlimited = Permission.ORDERS_ADJUST_UNLIMITED in permissions
        approved_by: uuid.UUID | None = None
        if not unlimited:
            limit_bp = read_cashier_limit(session)
            if kind != PERCENT_DISCOUNT:
                needs, message = True, "Fixed-amount discounts and surcharges need an Owner/Admin's approval."
            else:
                assert basis_points is not None
                after = order_pricing.discounts_total(session, order) + money.percentage_of(
                    order.subtotal_pesewas, basis_points
                )
                needs = after > money.percentage_of(order.subtotal_pesewas, limit_bp)
                message = (
                    f"Discounts above {money.format_percent(limit_bp)} % of the order need an Owner/Admin's approval."
                )
            if needs:
                if approver_id is None:
                    raise ApprovalRequiredError(message)
                _approver_still_allowed(session, approver_id)
                approved_by = approver_id

        adjustment = OrderAdjustment(
            order_id=order.id,
            kind=kind,
            basis_points=basis_points,
            amount_pesewas=amount_pesewas,
            reason=clean_reason,
            employee_id=acting.id,
            approved_by_employee_id=approved_by,
            created_at=clock.utc_now(),
        )
        session.add(adjustment)
        session.flush()
        try:
            order_pricing.refresh_totals(session, order)
        except order_pricing.TotalBelowZeroError:
            raise order_service.OrderInputError(
                "total_below_zero", "This would make the order's total less than zero.", status=409
            ) from None
        order_service._bump(order)
        audit.record(
            session,
            action="orders.adjustment_added",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="order",
            target_id=order.id,
            details={
                "adjustment_id": str(adjustment.id),
                "kind": kind,
                "basis_points": basis_points,
                "amount_pesewas": amount_pesewas,
                "approved_by_employee_id": str(approved_by) if approved_by else None,
            },
        )
        session.flush()
        return order_service._detail(session, order)


def void_adjustment(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    adjustment_id: uuid.UUID,
    *,
    version: int,
    reason: str | None,
    approval: Approval | None = None,
) -> order_service.OrderDetail:
    clean_reason = _clean_reason(reason)
    approver_id = _approval_if_needed(database, actor, approval)

    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.ORDERS_ADJUST)
        order = order_service._visible_order(session, order_id, permissions)
        if not order.is_open:
            raise order_service.OrderClosedError()
        order_service._check_version(order, version)
        adjustment = session.get(OrderAdjustment, adjustment_id, populate_existing=True)
        if adjustment is None or adjustment.order_id != order.id:
            raise AdjustmentNotFoundError()
        if not adjustment.is_active:
            raise order_service.OrderInputError(
                "adjustment_voided", "This adjustment was already voided.", status=409
            )

        approved_by: uuid.UUID | None = None
        if adjustment.kind == SURCHARGE and Permission.ORDERS_ADJUST_UNLIMITED not in permissions:
            if approver_id is None:
                raise ApprovalRequiredError("Removing a surcharge needs an Owner/Admin's approval.")
            _approver_still_allowed(session, approver_id)
            approved_by = approver_id

        adjustment.voided_at = clock.utc_now()
        adjustment.voided_by_employee_id = acting.id
        adjustment.void_reason = clean_reason
        adjustment.void_approved_by_employee_id = approved_by
        session.flush()
        try:
            order_pricing.refresh_totals(session, order)
        except order_pricing.TotalBelowZeroError:
            raise order_service.OrderInputError(
                "total_below_zero", "This would make the order's total less than zero.", status=409
            ) from None
        order_service._bump(order)
        audit.record(
            session,
            action="orders.adjustment_voided",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="order",
            target_id=order.id,
            details={
                "adjustment_id": str(adjustment.id),
                "kind": adjustment.kind,
                "approved_by_employee_id": str(approved_by) if approved_by else None,
            },
        )
        session.flush()
        return order_service._detail(session, order)
