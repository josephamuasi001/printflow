"""Discounts and surcharges on orders (Phase 6, Milestone 2).

Owner's decisions:

- No automatic discounts: every adjustment is made by a person, with a
  reason (3-500 characters).
- A cashier (``orders.adjust``) may give PERCENTAGE discounts as long as all
  discounts on the order together stay within the cashier limit (10 % of
  the subtotal by default, configurable in pricing settings).
- Fixed-amount discounts, surcharges and anything above the limit are done
  by an Owner/Admin (``orders.adjust_unlimited``) signed in on their OWN
  account (decision 13, confirmed in Phase 6 M4). There is no "approve on the
  cashier's screen with the admin password": no admin password is ever typed
  outside the sign-in screen. The approver columns of order_adjustments
  (added in migration 0006) therefore stay empty.
- Adjustments are voided (with a reason), never edited or deleted. Voiding a
  discount raises the price, so the cashier may do it; voiding a surcharge
  lowers the price, so only an Owner/Admin may.
- The total can never go below zero.
- Only open, fully priced orders can be adjusted.

Order history (order_events) does not record adjustments: operators can read
it and must not see prices. The audit log records them instead.
"""

from __future__ import annotations

import uuid

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.order_adjustment import (
    ADJUSTMENT_KINDS,
    PERCENT_DISCOUNT,
    REASON_MAX_LENGTH,
    REASON_MIN_LENGTH,
    SURCHARGE,
    OrderAdjustment,
)
from backend.app.services import audit, money, order_pricing
from backend.app.services import orders as order_service
from backend.app.services.pricing.settings import read_cashier_limit

MAX_AMOUNT_PESEWAS = 999_999_999
ASK_OWNER = "Ask an Owner/Admin to sign in on their own account and do it."


class AdjustmentNotFoundError(Exception):
    pass


class OrderNotPricedError(Exception):
    """Some active line has no price yet, so the order has no total."""


class OwnerAdminRequiredError(Exception):
    """Above what this employee may do: only an Owner/Admin, signed in on
    their own account, can make this adjustment."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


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
) -> order_service.OrderDetail:
    basis_points, amount_pesewas = _clean_value(kind, basis_points, amount_pesewas)
    clean_reason = _clean_reason(reason)

    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.ORDERS_ADJUST)
        order = order_service._visible_order(session, order_id, permissions)
        if not order.is_open:
            raise order_service.OrderClosedError()
        order_service._check_version(order, version)
        order_service._ensure_total_editable(session, order)
        if order.total_pesewas is None or order.subtotal_pesewas is None:
            raise OrderNotPricedError()

        if Permission.ORDERS_ADJUST_UNLIMITED not in permissions:
            limit_bp = read_cashier_limit(session)
            if kind != PERCENT_DISCOUNT:
                needs, message = True, f"Only an Owner/Admin can add fixed-amount discounts and surcharges. {ASK_OWNER}"
            else:
                assert basis_points is not None
                after = order_pricing.discounts_total(session, order) + money.percentage_of(
                    order.subtotal_pesewas, basis_points
                )
                needs = after > money.percentage_of(order.subtotal_pesewas, limit_bp)
                message = (
                    f"Discounts above {money.format_percent(limit_bp)} % of the order can only be given by an "
                    f"Owner/Admin. {ASK_OWNER}"
                )
            if needs:
                raise OwnerAdminRequiredError(message)

        adjustment = OrderAdjustment(
            order_id=order.id,
            kind=kind,
            basis_points=basis_points,
            amount_pesewas=amount_pesewas,
            reason=clean_reason,
            employee_id=acting.id,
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
) -> order_service.OrderDetail:
    clean_reason = _clean_reason(reason)

    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.ORDERS_ADJUST)
        order = order_service._visible_order(session, order_id, permissions)
        if not order.is_open:
            raise order_service.OrderClosedError()
        order_service._check_version(order, version)
        order_service._ensure_total_editable(session, order)
        adjustment = session.get(OrderAdjustment, adjustment_id, populate_existing=True)
        if adjustment is None or adjustment.order_id != order.id:
            raise AdjustmentNotFoundError()
        if not adjustment.is_active:
            raise order_service.OrderInputError(
                "adjustment_voided", "This adjustment was already voided.", status=409
            )

        if adjustment.kind == SURCHARGE and Permission.ORDERS_ADJUST_UNLIMITED not in permissions:
            raise OwnerAdminRequiredError(f"Only an Owner/Admin can remove a surcharge. {ASK_OWNER}")

        adjustment.voided_at = clock.utc_now()
        adjustment.voided_by_employee_id = acting.id
        adjustment.void_reason = clean_reason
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
            },
        )
        session.flush()
        return order_service._detail(session, order)
