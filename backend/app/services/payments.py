"""Staff-recorded payments and audited, in-app receipts (Phase 9).

T4 (owner's decisions, anti-theft):

- Mobile Money needs the transaction ID from the MoMo message; the same ID
  is never accepted twice (database: unique index). Bank transfers may give
  a reference; cash never has one.
- Cash is taken in the person's open cash shift (services/cash_shifts.py),
  so their drawer can be counted against what they took.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission, permissions_for
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models.customer import Customer
from backend.app.models.employee import Employee
from backend.app.models.order import CANCELLED, OPEN_STATUSES, Order
from backend.app.models.payment import PAYMENT_METHODS, Payment
from backend.app.services import audit, money, orders as order_service
from backend.app.services import cash_shifts, money_check

TRANSACTION_ID_MIN = 4
TRANSACTION_ID_MAX = 40
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
SEARCH_MAX_LENGTH = 100
METHOD_LABELS = {
    "cash": "Cash",
    "mobile_money": "Mobile Money",
    "bank_transfer": "Bank transfer",
}


class PaymentError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class PaymentEntry:
    payment: Payment
    employee_name: str
    # A1: checked / not_found / awaiting_check / not_handed_over (money_check.py).
    money_state: str = money_check.CHECKED


@dataclass(frozen=True)
class PaymentOrder:
    order_id: uuid.UUID
    order_number: str
    status: str
    customer_name: str | None
    total_pesewas: int | None
    paid_pesewas: int
    balance_due_pesewas: int | None


@dataclass(frozen=True)
class PaymentHistory:
    order: PaymentOrder
    payments: list[PaymentEntry]
    # A1: the order's money: checked, not_found, awaiting_check, or None (nothing paid).
    money_state: str | None = None


@dataclass(frozen=True)
class PaymentPage:
    orders: list[PaymentOrder]
    total: int


@dataclass(frozen=True)
class Receipt:
    payment: Payment
    employee_name: str
    order: PaymentOrder
    customer_name: str | None


def _paid_total(session: Session, order_id: uuid.UUID) -> int:
    return int(
        session.scalar(
            select(func.coalesce(func.sum(Payment.applied_pesewas), 0)).where(Payment.order_id == order_id)
        )
        or 0
    )


def _order_summary(
    session: Session,
    order: Order,
    paid: int | None = None,
    customer: Customer | None = None,
) -> PaymentOrder:
    if order.customer_id and customer is None:
        customer = session.get(Customer, order.customer_id)
    paid_amount = _paid_total(session, order.id) if paid is None else paid
    total = order.total_pesewas
    balance = None if total is None else max(total - paid_amount, 0)
    return PaymentOrder(
        order_id=order.id,
        order_number=order.order_number,
        status=order.status,
        customer_name=customer.full_name if customer else order.walk_in_name,
        total_pesewas=total,
        paid_pesewas=paid_amount,
        balance_due_pesewas=balance,
    )


def _payment_history(session: Session, order: Order) -> PaymentHistory:
    rows = session.execute(
        select(Payment, Employee.full_name)
        .join(Employee, Employee.id == Payment.employee_id)
        .where(Payment.order_id == order.id)
        .order_by(Payment.created_at, Payment.id)
    ).all()
    states = money_check.states_of(session, [payment for payment, _name in rows])
    return PaymentHistory(
        order=_order_summary(session, order),
        payments=[PaymentEntry(payment, employee_name, states[payment.id]) for payment, employee_name in rows],
        money_state=money_check.order_state_from(states.values()),
    )


def _visible_order_for(session: Session, actor: AuthContext, order_id: uuid.UUID) -> tuple[Employee, Order]:
    acting, permissions = order_service._fresh_actor(session, actor, Permission.PAYMENTS_RECORD)
    return acting, order_service._visible_order(session, order_id, permissions)


def get_order_payments(database: Database, actor: AuthContext, order_id: uuid.UUID) -> PaymentHistory:
    with database.read() as session:
        _acting, order = _visible_order_for(session, actor, order_id)
        return _payment_history(session, order)


def list_orders_due(
    database: Database,
    actor: AuthContext,
    *,
    query: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> PaymentPage:
    if not 1 <= limit <= MAX_PAGE_SIZE or offset < 0:
        raise PaymentError("invalid_page", "The requested page is invalid.", 422)
    text = " ".join((query or "").split())
    if len(text) > SEARCH_MAX_LENGTH:
        raise PaymentError("query_too_long", "Search text is too long.", 422)
    paid = (
        select(func.coalesce(func.sum(Payment.applied_pesewas), 0))
        .where(Payment.order_id == Order.id)
        .scalar_subquery()
    )
    conditions = [
        Order.status != CANCELLED,
        Order.deleted_at.is_(None),
        Order.total_pesewas.is_not(None),
        Order.total_pesewas > paid,
    ]
    if text:
        conditions.append(
            or_(
                Order.order_number.contains(text.upper(), autoescape=True),
                Order.walk_in_name.contains(text, autoescape=True),
                Customer.full_name.contains(text, autoescape=True),
            )
        )
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.PAYMENTS_RECORD)
        if Permission.ORDERS_VIEW_ALL not in permissions:
            conditions.append(Order.status.in_(OPEN_STATUSES))
        base = select(Order.id).outerjoin(Customer, Customer.id == Order.customer_id).where(*conditions)
        total = int(session.scalar(select(func.count()).select_from(base.subquery())) or 0)
        rows = session.execute(
            select(Order, Customer, paid)
            .outerjoin(Customer, Customer.id == Order.customer_id)
            .where(*conditions)
            .order_by(Order.due_date.is_(None), Order.due_date, Order.created_at, Order.id)
            .limit(limit)
            .offset(offset)
        ).all()
        return PaymentPage(
            orders=[
                _order_summary(session, order, int(paid_amount), customer)
                for order, customer, paid_amount in rows
            ],
            total=total,
        )


def clean_transaction_id(method: str, raw: str | None) -> str | None:
    """T4: the MoMo transaction ID as staff typed it, without spaces, in
    capitals (letters, digits, dots and dashes; its format differs between
    networks, so only its shape is checked)."""
    text = "".join((raw or "").split()).upper()
    if method == "cash":
        if text:
            raise PaymentError("invalid_transaction_id", "Cash payments have no transaction ID.", 422)
        return None
    if not text:
        if method == "mobile_money":
            raise PaymentError(
                "transaction_id_required", "Type the transaction ID from the Mobile Money message.", 422
            )
        return None
    if not TRANSACTION_ID_MIN <= len(text) <= TRANSACTION_ID_MAX or not all(c.isalnum() or c in ".-" for c in text):
        raise PaymentError(
            "invalid_transaction_id",
            f"The transaction ID must be {TRANSACTION_ID_MIN}-{TRANSACTION_ID_MAX} letters or digits.",
            422,
        )
    return text


def record_payment(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    *,
    method: str,
    amount: object,
    idempotency_key: uuid.UUID,
    expected_balance_pesewas: int | None = None,
    transaction_id: str | None = None,
) -> PaymentHistory:
    """``expected_balance_pesewas`` (G5, the one-tap "Paid" button): the
    balance the screen showed. If it no longer matches, nothing is recorded
    and the caller gets a 409, so a stale screen never takes a wrong amount.
    A repeated request key still returns the first result unchanged."""
    if method not in PAYMENT_METHODS:
        raise PaymentError("invalid_method", "Choose Cash, Mobile Money, or bank transfer.", 422)
    received = money.parse_amount(amount, what="payment amount")
    if received <= 0:
        raise PaymentError("invalid_amount", "The payment must be more than GH₵0.00.", 422)
    reference = clean_transaction_id(method, transaction_id)

    with database.transaction() as session:
        acting, order = _visible_order_for(session, actor, order_id)
        existing = session.scalar(select(Payment).where(Payment.idempotency_key == idempotency_key))
        if existing is not None:
            if (
                existing.order_id != order.id
                or existing.employee_id != acting.id
                or existing.method != method
                or existing.received_pesewas != received
                or existing.transaction_id != reference
            ):
                raise PaymentError(
                    "idempotency_conflict",
                    "This payment request key was already used with different details. Reload the order before retrying.",
                )
            return _payment_history(session, order)
        if order.deleted_at is not None:
            raise PaymentError("order_deleted", "Payments cannot be recorded on a deleted order.")
        if order.status == CANCELLED:
            raise PaymentError("order_cancelled", "Payments cannot be recorded on a cancelled order.")
        if order.total_pesewas is None:
            raise PaymentError("order_not_priced", "Price every line before recording a payment.")
        balance = order.total_pesewas - _paid_total(session, order.id)
        if balance <= 0:
            raise PaymentError("already_paid", "This order has no balance due.")
        if expected_balance_pesewas is not None and expected_balance_pesewas != balance:
            raise PaymentError(
                "balance_changed",
                "The balance changed since this screen loaded. Check the new balance before taking payment.",
            )
        if received > balance and method != "cash":
            raise PaymentError(
                "noncash_overpayment",
                "Mobile Money and bank-transfer payments cannot exceed the remaining balance.",
            )
        shift = cash_shifts.open_shift_of(session, acting.id) if method == "cash" else None
        if method == "cash" and shift is None:
            raise PaymentError(
                "shift_required", "Start your cash shift (count the cash in the drawer) before taking cash."
            )
        if shift is not None and money_check.shift_handed_over(session, shift.id):
            raise PaymentError(
                "money_handed_over",
                "You have handed over your money and it is waiting for the admin's check. "
                "Take Mobile Money or a bank transfer, or ask the admin to check your money first.",
            )
        if reference is not None and session.scalar(
            select(Payment.id).where(Payment.method == method, Payment.transaction_id == reference).limit(1)
        ):
            raise PaymentError(
                "transaction_id_used",
                "This transaction ID was already recorded for another payment. Check the Mobile Money message.",
            )
        applied = min(received, balance)
        change = received - applied
        payment_id = new_id()
        payment = Payment(
            id=payment_id,
            order_id=order.id,
            employee_id=acting.id,
            method=method,
            received_pesewas=received,
            change_pesewas=change,
            applied_pesewas=applied,
            balance_after_pesewas=balance - applied,
            receipt_number=f"PF-R-{payment_id.hex.upper()}",
            idempotency_key=idempotency_key,
            created_at=clock.utc_now(),
            transaction_id=reference,
            cash_shift_id=shift.id if shift is not None else None,
        )
        session.add(payment)
        session.flush()
        # An Owner/Admin's own payment is checked when recorded (nobody else could check it).
        money_check.self_check(session, payment, permissions_for(acting.role))
        audit.record(
            session,
            action="payment.recorded",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="payment",
            target_id=payment.id,
            details={
                "order_id": str(order.id),
                "method": method,
                "received_pesewas": received,
                "change_pesewas": change,
                "applied_pesewas": applied,
                "balance_after_pesewas": payment.balance_after_pesewas,
                "transaction_id": reference,
                "cash_shift_id": str(shift.id) if shift is not None else None,
            },
        )
        return _payment_history(session, order)


def issue_receipt(database: Database, actor: AuthContext, payment_id: uuid.UUID) -> Receipt:
    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.RECEIPTS_ISSUE)
        payment = session.get(Payment, payment_id)
        if payment is None:
            raise PaymentError("not_found", "Payment not found.", 404)
        order = order_service._visible_order(session, payment.order_id, permissions)
        employee = session.get(Employee, payment.employee_id)
        if employee is None:
            raise PaymentError("not_found", "Payment not found.", 404)
        customer = session.get(Customer, order.customer_id) if order.customer_id else None
        audit.record(
            session,
            action="receipt.issued",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="payment",
            target_id=payment.id,
            details={"order_id": str(order.id), "receipt_number": payment.receipt_number, "channel": "in_app"},
        )
        return Receipt(
            payment=payment,
            employee_name=employee.full_name,
            order=_order_summary(session, order),
            customer_name=customer.full_name if customer else order.walk_in_name,
        )
