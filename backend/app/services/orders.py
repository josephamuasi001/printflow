"""Orders (Phase 5): registration, lines, editing, status workflow, history.

Owner's decisions implemented here:

- An order may have a customer or be a walk-in (optional walk-in name only).
- Each document or piece of work is its own line: description, copies,
  colour mode (black and white or colour), optional notes. 1-100 lines.
- Stages: received -> in_progress -> ready_for_pickup -> collected, plus
  cancelled. See TRANSITIONS for who may move an order where.
- Cashiers and admins may correct an order while it is open; once work has
  started (in_progress or ready_for_pickup) every correction needs a reason.
  Collected and cancelled orders are read-only.
- Cancelling needs a reason (cashier or admin).
- Operators see all OPEN orders, customer names but never phone numbers
  (the phone rule is applied in the API layer).
- Collection dates earlier than today are refused.
- Every change writes an order_events row in the same transaction. Details
  never copy customer names, phone numbers, walk-in names, notes or line
  descriptions: only which fields changed, plus non-personal facts (line
  numbers, copies, colour mode, statuses, dates, customer ids).

Prices (Phase 6, see services/order_pricing.py): a line may be priced with a
service from the catalogue (``LineInput.pricing``); it then stores a
snapshot of its inputs and breakdown. Priced printing lines take their
colour mode from the colour choice; other priced services have none.
Corrections on the same service keep the line's original price list. Every
change that affects lines recalculates the order's totals in the same
transaction. Order history records only flags (priced, price_changed,
service_changed), never amounts: operators can read it.

Customer portal orders (Phase 12): a customer's request becomes an order
with ``source = 'portal'`` and no staff creator (``insert_order`` with no
acting employee; see services/portal/requests.py). A staff member with
orders.update_status accepts it (``accept_order``: who and when, a history
event and an audit entry; no new status). Until it is accepted the order
cannot move to in_progress. Everything else works as for desk orders.

Concurrency: every change states the order ``version`` it was based on; a
mismatch means someone else changed the order first (OrderChangedError).
Each change re-checks the acting employee's permissions inside its
BEGIN IMMEDIATE transaction.
"""

from __future__ import annotations

import dataclasses
import json
import re
import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission, permissions_for
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.customer import Customer
from backend.app.models.cost_list import CostListVersion
from backend.app.models import document as document_model
from backend.app.models.document import Document
from backend.app.models.employee import Employee
from backend.app.models.print_attempt import PrintAttempt
from backend.app.models.order import (
    CANCELLED,
    COLLECTED,
    CUSTOMER_NOTES_MAX_LENGTH,
    DESK,
    IN_PROGRESS,
    OPEN_STATUSES,
    ORDER_SOURCES,
    ORDER_STATUSES,
    PORTAL,
    READY_FOR_PICKUP,
    REASON_MAX_LENGTH,
    REASON_MIN_LENGTH,
    RECEIVED,
    STATUS_LABELS,
    WALK_IN_NAME_MAX_LENGTH,
    Order,
)
from backend.app.models.audit_log import AuditLog
from backend.app.models.order_event import OrderEvent
from backend.app.models.order_adjustment import OrderAdjustment
from backend.app.models.order_line import COLOUR_MODES, DESCRIPTION_MAX_LENGTH, MAX_COPIES, NOTES_MAX_LENGTH, OrderLine
from backend.app.models.payment import Payment
from backend.app.models.portal import PortalSubmission
from backend.app.models.price_list import PriceListVersion
from backend.app.models.service import PRINTING
from backend.app.services import audit, order_numbers, order_pricing, order_progress
from backend.app.services import costs as cost_service
from backend.app.services import customers as customer_service
from backend.app.services.order_pricing import LinePricingInput, PricedLine

MAX_ACTIVE_LINES = 100
STARTED_STATUSES = (IN_PROGRESS, READY_FOR_PICKUP)
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
SEARCH_MAX_LENGTH = 100
_PHONE_QUERY = re.compile(r"\+?[0-9 ().\-]+")
_NON_DIGITS = re.compile(r"[^0-9]")


# --- errors ---------------------------------------------------------------------------


class OrderNotFoundError(Exception):
    """Unknown order, or one this viewer may not see (operators: closed orders)."""


class LineNotFoundError(Exception):
    pass


class NotPermittedError(Exception):
    pass


class OrderChangedError(Exception):
    """The order changed since the client loaded it (version mismatch)."""


class OrderClosedError(Exception):
    """Collected and cancelled orders cannot be changed."""


class InvalidTransitionError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class OrderInputError(ValueError):
    """Invalid input. ``code`` is the API error code, ``status`` the HTTP status."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# --- the status workflow -------------------------------------------------------------------


@dataclass(frozen=True)
class TransitionRule:
    # Permissions needed IN ADDITION to orders.update_status (checked by the route).
    requires: tuple[Permission, ...]
    reason_required: bool


TRANSITIONS: dict[tuple[str, str], TransitionRule] = {
    (RECEIVED, IN_PROGRESS): TransitionRule((), False),
    (IN_PROGRESS, READY_FOR_PICKUP): TransitionRule((), False),
    # Handing the work over is the front desk's job.
    (READY_FOR_PICKUP, COLLECTED): TransitionRule((Permission.ORDERS_MANAGE,), False),
    # Going back corrects a mistake or a reprint: always explained.
    (IN_PROGRESS, RECEIVED): TransitionRule((), True),
    (READY_FOR_PICKUP, IN_PROGRESS): TransitionRule((), True),
    # Undoing a collection marked by mistake: Owner/Admin only.
    (COLLECTED, READY_FOR_PICKUP): TransitionRule((Permission.ORDERS_MANAGE, Permission.EMPLOYEES_MANAGE), True),
}
# Cancelling has its own action (orders.cancel, reason always required).


def _can_transition(permissions: Collection[Permission], rule: TransitionRule) -> bool:
    return Permission.ORDERS_UPDATE_STATUS in permissions and all(p in permissions for p in rule.requires)


@dataclass(frozen=True)
class StatusOption:
    status: str
    reason_required: bool


@dataclass(frozen=True)
class AllowedActions:
    """What THIS viewer may do with the order now. For display only: every
    action is checked again when it is requested."""

    edit: bool
    edit_requires_reason: bool
    cancel: bool
    statuses: list[StatusOption]
    accept: bool = False  # a customer portal order waiting to be accepted
    # T1: a file of this order was sent to a printer, so its lines (prices,
    # copies, services) are locked for this viewer. Owner/Admin: False, but
    # every line correction then needs a reason (edit_requires_reason).
    lines_locked: bool = False
    # Owner's decision (after T1): cashiers may still REJECT a customer's
    # portal order nobody accepted yet (portal.review), if it took no payment
    # and nothing of it was printed. Cancelling stays Owner/Admin only.
    reject: bool = False


def _blocked_until_accepted(order: Order, to_status: str) -> bool:
    return order.awaiting_acceptance and to_status == IN_PROGRESS


def _check_complete(session: Session, order: Order) -> None:
    """Completing an order (in progress -> ready for pickup) needs every
    required file printed and the order fully paid, for desk and portal
    orders alike (owner's decision A, G5). No balance may stay outstanding."""
    progress = order_progress.progress_of(session, order)
    if not progress.all_printed:
        raise OrderInputError(
            "not_ready_to_complete",
            f"Print every file before completing this order ({progress.files_printed} of "
            f"{progress.files_required} printed).",
            409,
        )
    if not progress.is_priced:
        raise OrderInputError("not_ready_to_complete", "Price every line before completing this order.", 409)
    if not progress.fully_paid:
        raise OrderInputError("not_ready_to_complete", "Take full payment before completing this order.", 409)


def allowed_actions(
    order: Order, permissions: Collection[Permission], *, was_printed: bool = False, has_payments: bool = False
) -> AllowedActions:
    statuses = [
        StatusOption(to, rule.reason_required)
        for (frm, to), rule in TRANSITIONS.items()
        if frm == order.status and _can_transition(permissions, rule) and not _blocked_until_accepted(order, to)
    ]
    return AllowedActions(
        edit=order.is_open and Permission.ORDERS_MANAGE in permissions,
        edit_requires_reason=order.status in STARTED_STATUSES or was_printed,
        cancel=order.is_open and Permission.ORDERS_CANCEL in permissions,
        statuses=statuses,
        accept=order.awaiting_acceptance and Permission.ORDERS_UPDATE_STATUS in permissions,
        lines_locked=was_printed and Permission.ORDERS_CORRECT_PRINTED not in permissions,
        reject=order.awaiting_acceptance
        and not was_printed
        and not has_payments
        and Permission.PORTAL_REVIEW in permissions,
    )


# --- input validation ------------------------------------------------------------------------


@dataclass(frozen=True)
class LineInput:
    """One line. ``pricing`` (Phase 6) prices it with a service from the
    catalogue; without it the line stays unpriced and needs a colour mode
    (as in Phase 5). For priced printing lines the colour comes from the
    service's colour choice; other services have no colour mode."""

    description: str
    copies: int
    colour_mode: str | None = None
    notes: str | None = None
    pricing: LinePricingInput | None = None


def _clean_description(raw: str) -> str:
    text = " ".join(raw.split())
    if not text or len(text) > DESCRIPTION_MAX_LENGTH:
        raise OrderInputError(
            "invalid_description", f"Describe the document or work in 1-{DESCRIPTION_MAX_LENGTH} characters."
        )
    return text


def _clean_optional(raw: str | None, *, code: str, label: str, max_length: int, collapse: bool) -> str | None:
    """Optional free text: trimmed; empty becomes None."""
    if raw is None:
        return None
    text = " ".join(raw.split()) if collapse else raw.strip()
    if not text:
        return None
    if len(text) > max_length:
        raise OrderInputError(code, f"{label} can be at most {max_length} characters.")
    return text


def _clean_copies(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_COPIES:
        raise OrderInputError("invalid_copies", f"Copies must be a whole number from 1 to {MAX_COPIES:,}.")
    return value


def _clean_colour_mode(value: str) -> str:
    if value not in COLOUR_MODES:
        raise OrderInputError("invalid_colour_mode", "Choose black and white or colour.")
    return value


def clean_line(line: LineInput) -> LineInput:
    if line.colour_mode is None and line.pricing is None:
        raise OrderInputError("invalid_colour_mode", "Choose black and white or colour.")
    return LineInput(
        description=_clean_description(line.description),
        copies=_clean_copies(line.copies),
        colour_mode=_clean_colour_mode(line.colour_mode) if line.colour_mode is not None else None,
        notes=_clean_optional(line.notes, code="invalid_notes", label="Line notes", max_length=NOTES_MAX_LENGTH, collapse=False),
        pricing=line.pricing,
    )


def _clean_reason(raw: str | None, *, required: bool) -> str | None:
    text = " ".join(raw.split()) if raw else ""
    if not text:
        if required:
            raise OrderInputError("reason_required", "Give a reason for this change.")
        return None
    if not REASON_MIN_LENGTH <= len(text) <= REASON_MAX_LENGTH:
        raise OrderInputError(
            "invalid_reason", f"The reason must be {REASON_MIN_LENGTH}-{REASON_MAX_LENGTH} characters."
        )
    return text


def _clean_due_date(value: date | None, today: date) -> date | None:
    if value is not None and value < today:
        raise OrderInputError("invalid_due_date", "The collection date cannot be earlier than today.")
    return value


def _clean_walk_in_name(raw: str | None) -> str | None:
    return _clean_optional(
        raw, code="invalid_walk_in_name", label="The walk-in name", max_length=WALK_IN_NAME_MAX_LENGTH, collapse=True
    )


def _clean_customer_notes(raw: str | None) -> str | None:
    return _clean_optional(
        raw, code="invalid_customer_notes", label="Customer notes", max_length=CUSTOMER_NOTES_MAX_LENGTH, collapse=False
    )


# --- shared transaction helpers ---------------------------------------------------------------


def _fresh_actor(session: Session, actor: AuthContext, needed: Permission) -> tuple[Employee, frozenset[Permission]]:
    """Reload the acting employee inside the transaction (they may have been
    demoted or deactivated a moment ago) and check ``needed``."""
    employee = session.get(Employee, actor.employee_id, populate_existing=True)
    if employee is None or employee.is_archived:
        raise NotPermittedError()
    permissions = permissions_for(employee.role)
    if needed not in permissions:
        raise NotPermittedError()
    return employee, permissions


def _visible_order(session: Session, order_id: uuid.UUID, permissions: Collection[Permission]) -> Order:
    order = session.get(Order, order_id, populate_existing=True)
    if order is None or not _may_see(order, permissions):
        raise OrderNotFoundError()
    return order


def _may_see(order: Order, permissions: Collection[Permission]) -> bool:
    return Permission.ORDERS_VIEW_ALL in permissions or order.is_open


def _check_version(order: Order, version: int) -> None:
    if order.version != version:
        raise OrderChangedError()


def _bump(order: Order) -> None:
    order.version += 1


def _active_customer(session: Session, customer_id: uuid.UUID) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise OrderInputError("customer_not_found", "That customer does not exist.")
    if customer.is_archived:
        raise OrderInputError(
            "customer_archived", "That customer is archived. Restore the customer first.", status=409
        )
    return customer


def _event(
    session: Session,
    order: Order,
    employee: Employee | None,
    event_type: str,
    now: datetime,
    *,
    from_status: str | None = None,
    to_status: str | None = None,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    session.add(
        OrderEvent(
            order_id=order.id,
            employee_id=employee.id if employee is not None else None,
            occurred_at=now,
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            reason=reason,
            details=json.dumps(details, sort_keys=True, separators=(",", ":")) if details else None,
        )
    )


def _change(before: Any, after: Any) -> dict[str, Any]:
    return {"from": before, "to": after}


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _correction_reason(order: Order, reason: str | None) -> str | None:
    """Open orders only; after work started a reason is required."""
    if not order.is_open:
        raise OrderClosedError()
    return _clean_reason(reason, required=order.status in STARTED_STATUSES)


def _active_lines(session: Session, order_id: uuid.UUID) -> list[OrderLine]:
    return list(
        session.scalars(
            select(OrderLine)
            .where(OrderLine.order_id == order_id, OrderLine.removed_at.is_(None))
            .order_by(OrderLine.line_no)
        )
    )


def was_printed(session: Session, order_id: uuid.UUID) -> bool:
    """T1: any file of this order was sent to a printer (submitted, whatever
    happened next). Print attempts can never be deleted or moved back to
    'pending' (database triggers), so this cannot be undone by staff."""
    return (
        session.scalar(
            select(PrintAttempt.id)
            .where(PrintAttempt.order_id == order_id, PrintAttempt.submitted_at.is_not(None))
            .limit(1)
        )
        is not None
    )


def _ensure_printed_correctable(
    session: Session, order: Order, permissions: Collection[Permission], reason: str | None
) -> None:
    """T1 (owner's decision, anti-theft): after printing, only the
    Owner/Admin may change what the customer pays for, and always with a
    reason. Call it only for changes that affect the money."""
    if not was_printed(session, order.id):
        return
    if Permission.ORDERS_CORRECT_PRINTED not in permissions:
        raise OrderInputError(
            "printed_locks_lines",
            "Files of this order were already printed, so its lines are locked. Ask the Owner/Admin to correct it.",
            status=409,
        )
    if reason is None:
        raise OrderInputError("reason_required", "This order was printed: give a reason for this correction.")


def _ensure_total_editable(session: Session, order: Order) -> None:
    has_payment = session.scalar(select(Payment.id).where(Payment.order_id == order.id).limit(1))
    if has_payment is not None:
        raise OrderInputError(
            "payment_locks_price",
            "This order has a payment, so changes that affect its total are locked.",
            status=409,
        )


# --- prices (Phase 6) -------------------------------------------------------------------------------


def _require_pricing(permissions: Collection[Permission]) -> None:
    if Permission.PRICING_VIEW not in permissions:
        raise NotPermittedError()


def _resolve_colour(given: str | None, priced: PricedLine) -> str | None:
    """The colour mode stored on a priced line: from the colour choice for
    printing; none for other services."""
    if priced.service.pricing_method != PRINTING:
        if given is not None:
            raise OrderInputError(
                "colour_mode_not_used", f"{priced.service.name} has no colour mode. Leave it empty."
            )
        return None
    if priced.colour_mode is None:
        return given  # a printing service without a colour option
    if given is not None and given != priced.colour_mode:
        raise OrderInputError(
            "colour_mode_mismatch", "The colour mode does not match the colour chosen for the price."
        )
    return priced.colour_mode


class _Versions:
    """The current published price list, loaded once per transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._current: PriceListVersion | None = None

    def current(self) -> PriceListVersion:
        if self._current is None:
            self._current = order_pricing.current_version(self._session)
        return self._current


def _price_new(session: Session, versions: _Versions, line: LineInput) -> tuple[PricedLine | None, str | None]:
    """Price a new line (latest published price list). Returns the price
    (None if unpriced) and the colour mode to store."""
    if line.pricing is None:
        return None, line.colour_mode
    priced = order_pricing.price_line(
        session, line.pricing, line.copies, version=versions.current(), correction=False
    )
    return priced, _resolve_colour(line.colour_mode, priced)


def _refresh_totals(session: Session, order: Order) -> None:
    try:
        order_pricing.refresh_totals(session, order)
    except order_pricing.TotalBelowZeroError:
        raise OrderInputError(
            "total_below_zero",
            "This would make the order's total less than zero. Void a discount first.",
            status=409,
        ) from None


# --- reading -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OrderSummary:
    order: Order
    customer: Customer | None
    line_count: int
    total_copies: int


@dataclass(frozen=True)
class OrderDetail:
    order: Order
    customer: Customer | None
    lines: list[OrderLine]  # all lines, removed ones included, by line number
    created_by: Employee | None  # None: sent by a customer from the portal
    adjustments: list[OrderAdjustment]  # all, voided ones included, oldest first
    employee_names: dict[uuid.UUID, str]  # who made, approved or voided adjustments
    accepted_by: Employee | None = None  # portal orders, once accepted
    portal_request: PortalSubmission | None = None  # portal orders: name, phone, reference
    progress: order_progress.Progress | None = None  # guided workflow stage (worked out, not stored)
    notification: Notification | None = None  # G5: "SMS sent" since the order became ready
    has_payments: bool = False  # C2: an order with any payment is never deleted
    was_printed: bool = False  # T1: a file was sent to a printer; lines locked for staff
    deleted_by: Employee | None = None  # C2


@dataclass(frozen=True)
class Notification:
    """Staff told the customer their order is ready (G5). Kept in the audit
    log only (no migration): the action, who and when; never the phone."""

    sent_at: datetime
    method: str
    sent_by: str | None  # employee's name


@dataclass(frozen=True)
class OrderPage:
    orders: list[OrderSummary]
    total: int


@dataclass(frozen=True)
class HistoryEntry:
    event: OrderEvent
    employee: Employee | None  # None: the customer sent the order from the portal


def _search_condition(query: str, permissions: Collection[Permission]) -> ColumnElement[bool] | None:
    text = " ".join(query.split())
    if not text:
        return None
    upper = text.upper()
    full = order_numbers.FULL_NUMBER_PATTERN.fullmatch(upper)
    if full:
        return Order.order_number == upper
    conditions: list[ColumnElement[bool]] = [
        Order.order_number.contains(upper, autoescape=True),
        Customer.full_name.contains(text, autoescape=True),
        Order.walk_in_name.contains(text, autoescape=True),
    ]
    if text.isdigit() and len(text) <= 6:
        conditions.append(Order.number_seq == int(text))  # "123" finds ...-000123
    # Searching by phone number only for those allowed to see phone numbers.
    if Permission.CUSTOMERS_VIEW in permissions and _PHONE_QUERY.fullmatch(text):
        digits = _NON_DIGITS.sub("", text)
        if len(digits) >= 3:
            conditions.append(Customer.phone_digits.contains(digits, autoescape=True))
    return or_(*conditions)


def list_orders(
    database: Database,
    permissions: Collection[Permission],
    *,
    query: str | None = None,
    statuses: Iterable[str] | None = None,
    urgent: bool | None = None,
    due_before: date | None = None,
    customer_id: uuid.UUID | None = None,
    source: str | None = None,
    awaiting_acceptance: bool | None = None,
    include_deleted: bool = False,
    sort: str = "newest",
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> OrderPage:
    if source is not None and source not in ORDER_SOURCES:
        raise OrderInputError("invalid_source", "Show orders from the desk or from the customer portal.")
    wanted = set(statuses or ())
    unknown = wanted - set(ORDER_STATUSES)
    if unknown:
        raise OrderInputError("invalid_status", "Unknown order status.")
    conditions: list[ColumnElement[bool]] = []
    visible = set(ORDER_STATUSES) if Permission.ORDERS_VIEW_ALL in permissions else set(OPEN_STATUSES)
    allowed = (wanted & visible) if wanted else visible
    if not allowed:
        return OrderPage(orders=[], total=0)
    conditions.append(Order.status.in_(sorted(allowed)))
    # C2: deleted orders are hidden; only the Owner/Admin may ask to see them.
    if not (include_deleted and Permission.SETTINGS_MANAGE in permissions):
        conditions.append(Order.deleted_at.is_(None))
    if urgent is not None:
        conditions.append(Order.is_urgent.is_(urgent))
    if due_before is not None:
        conditions.append(and_(Order.due_date.is_not(None), Order.due_date <= due_before))
    if customer_id is not None:
        conditions.append(Order.customer_id == customer_id)
    if source is not None:
        conditions.append(Order.source == source)
    if awaiting_acceptance is not None:
        waiting = and_(Order.source == PORTAL, Order.status == RECEIVED, Order.accepted_at.is_(None))
        conditions.append(waiting if awaiting_acceptance else ~waiting)
    if query:
        condition = _search_condition(query, permissions)
        if condition is not None:
            conditions.append(condition)

    line_count = (
        select(func.count(OrderLine.id))
        .where(OrderLine.order_id == Order.id, OrderLine.removed_at.is_(None))
        .scalar_subquery()
    )
    total_copies = (
        select(func.coalesce(func.sum(OrderLine.copies), 0))
        .where(OrderLine.order_id == Order.id, OrderLine.removed_at.is_(None))
        .scalar_subquery()
    )
    if sort == "due":
        # Urgent first, then the earliest collection date, then the oldest order.
        ordering = (Order.is_urgent.desc(), Order.due_date.is_(None), Order.due_date, Order.created_at, Order.id)
    elif sort == "newest":
        ordering = (Order.created_at.desc(), Order.id.desc())
    else:
        raise OrderInputError("invalid_sort", "Sort by 'newest' or 'due'.")

    base = select(Order).outerjoin(Customer, Customer.id == Order.customer_id).where(*conditions)
    with database.read() as session:
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        rows = session.execute(
            select(Order, Customer, line_count, total_copies)
            .outerjoin(Customer, Customer.id == Order.customer_id)
            .where(*conditions)
            .order_by(*ordering)
            .limit(limit)
            .offset(offset)
        ).all()
        return OrderPage(
            orders=[OrderSummary(order=o, customer=c, line_count=n, total_copies=t) for o, c, n, t in rows],
            total=total,
        )


def _detail(session: Session, order: Order) -> OrderDetail:
    customer = session.get(Customer, order.customer_id) if order.customer_id else None
    lines = list(session.scalars(select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.line_no)))
    created_by = session.get(Employee, order.created_by_employee_id) if order.created_by_employee_id else None
    accepted_by = session.get(Employee, order.accepted_by_employee_id) if order.accepted_by_employee_id else None
    portal_request = (
        session.scalar(select(PortalSubmission).where(PortalSubmission.order_id == order.id))
        if order.source == PORTAL
        else None
    )
    adjustments = list(
        session.scalars(
            select(OrderAdjustment)
            .where(OrderAdjustment.order_id == order.id)
            .order_by(OrderAdjustment.created_at, OrderAdjustment.id)
        )
    )
    people = {
        person
        for a in adjustments
        for person in (a.employee_id, a.voided_by_employee_id)
        if person is not None
    }
    names = (
        {e.id: e.full_name for e in session.scalars(select(Employee).where(Employee.id.in_(people)))} if people else {}
    )
    return OrderDetail(
        order=order,
        customer=customer,
        lines=lines,
        created_by=created_by,
        adjustments=adjustments,
        employee_names=names,
        accepted_by=accepted_by,
        portal_request=portal_request,
        progress=order_progress.progress_of(session, order),
        notification=_notification(session, order),
        has_payments=_has_payments(session, order.id),
        was_printed=was_printed(session, order.id),
        deleted_by=session.get(Employee, order.deleted_by_employee_id) if order.deleted_by_employee_id else None,
    )


def _has_payments(session: Session, order_id: uuid.UUID) -> bool:
    return session.scalar(select(Payment.id).where(Payment.order_id == order_id).limit(1)) is not None


def may_delete(detail: OrderDetail, permissions: Collection[Permission]) -> bool:
    """C2: the Owner/Admin (orders.cancel; T1: no longer cashiers) may delete an order that never took a payment."""
    return detail.order.deleted_at is None and not detail.has_payments and Permission.ORDERS_CANCEL in permissions


NOTIFIED_ACTION = "orders.customer_notified"
NOTIFY_METHODS = ("sms",)


def _notification(session: Session, order: Order) -> Notification | None:
    """The latest notification since the order last became ready for pickup
    (a reprint that goes back to In progress needs a new message)."""
    if order.status not in (READY_FOR_PICKUP, COLLECTED):
        return None
    query = (
        select(AuditLog, Employee.full_name)
        .outerjoin(Employee, Employee.id == AuditLog.actor_employee_id)
        .where(
            AuditLog.action == NOTIFIED_ACTION,
            AuditLog.outcome == "success",
            AuditLog.target_type == "order",
            AuditLog.target_id == str(order.id),
        )
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    if order.status == READY_FOR_PICKUP:
        query = query.where(AuditLog.occurred_at >= order.status_changed_at)
    row = session.execute(query).first()
    if row is None:
        return None
    entry, name = row
    method = json.loads(entry.details).get("method", "sms") if entry.details else "sms"
    return Notification(sent_at=entry.occurred_at, method=method, sent_by=name)


def _customer_phone(session: Session, order: Order) -> str | None:
    if order.customer_id is not None:
        customer = session.get(Customer, order.customer_id)
        if customer is not None and customer.phone:
            return customer.phone
    if order.source == PORTAL:
        request = session.scalar(select(PortalSubmission).where(PortalSubmission.order_id == order.id))
        if request is not None and request.phone:
            return request.phone
    return None


def record_customer_notified(
    database: Database, actor: AuthContext, order_id: uuid.UUID, *, method: str
) -> OrderDetail:
    """Staff confirm they sent the "ready for pickup" message themselves (from
    the shop phone; PrintFlow sends nothing over the internet). Needs
    orders.update_status plus customers.view (the phone number is shown).
    Recorded once per time the order becomes ready; the order itself and its
    version are unchanged."""
    if method not in NOTIFY_METHODS:
        raise OrderInputError("invalid_method", "Unknown notification method.")
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_UPDATE_STATUS)
        if Permission.CUSTOMERS_VIEW not in permissions:
            raise NotPermittedError()
        order = _visible_order(session, order_id, permissions)
        if order.status != READY_FOR_PICKUP:
            raise InvalidTransitionError("Tell the customer once the order is ready for pickup.")
        if _customer_phone(session, order) is None:
            raise OrderInputError("no_phone", "This order has no phone number to message.", 409)
        if _notification(session, order) is not None:
            raise OrderInputError("already_notified", "The customer has already been told this order is ready.", 409)
        audit.record(
            session,
            action=NOTIFIED_ACTION,
            outcome="success",
            actor_employee_id=acting.id,
            target_type="order",
            target_id=order.id,
            details={"method": method},
        )
        session.flush()
        return _detail(session, order)


def get_order(database: Database, permissions: Collection[Permission], order_id: uuid.UUID) -> OrderDetail:
    with database.read() as session:
        return _detail(session, _visible_order(session, order_id, permissions))


def order_history(database: Database, permissions: Collection[Permission], order_id: uuid.UUID) -> list[HistoryEntry]:
    with database.read() as session:
        order = _visible_order(session, order_id, permissions)
        rows = session.execute(
            select(OrderEvent, Employee)
            .outerjoin(Employee, Employee.id == OrderEvent.employee_id)
            .where(OrderEvent.order_id == order.id)
            .order_by(OrderEvent.occurred_at, OrderEvent.id)
        ).all()
        return [HistoryEntry(event=e, employee=emp) for e, emp in rows]


def ensure_customer_exists(database: Database, customer_id: uuid.UUID) -> None:
    with database.read() as session:
        if session.get(Customer, customer_id) is None:
            raise OrderInputError("customer_not_found", "Customer not found.", status=404)


# --- creating --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class NewOrder:
    """A validated new order (see ``prepare_order``)."""

    lines: list[LineInput]
    customer_id: uuid.UUID | None
    walk_in_name: str | None
    # A walk-in with a phone becomes (or is matched to) a customer: (as typed, digits).
    walk_in_phone: tuple[str, str] | None
    customer_notes: str | None
    due_date: date | None
    is_urgent: bool
    now: datetime


def prepare_order(
    *,
    lines: list[LineInput],
    customer_id: uuid.UUID | None = None,
    walk_in_name: str | None = None,
    walk_in_phone: str | None = None,
    customer_notes: str | None = None,
    due_date: date | None = None,
    is_urgent: bool = False,
) -> NewOrder:
    """Check a new order's input before any transaction starts."""
    if not lines:
        raise OrderInputError("no_lines", "Add at least one document or piece of work.")
    if len(lines) > MAX_ACTIVE_LINES:
        raise OrderInputError("too_many_lines", f"An order can have at most {MAX_ACTIVE_LINES} lines.")
    clean_lines = [clean_line(line) for line in lines]
    walk_in = _clean_walk_in_name(walk_in_name)
    if customer_id is not None and walk_in is not None:
        raise OrderInputError(
            "walk_in_name_with_customer", "A walk-in name is only for orders without a customer record."
        )
    phone = None
    if walk_in_phone is not None and walk_in_phone.strip():
        if customer_id is not None:
            raise OrderInputError("walk_in_phone_with_customer", "A walk-in phone is only for orders without a customer record.")
        if walk_in is None:
            raise OrderInputError("walk_in_name_required", "Enter the customer's name with their phone number.")
        try:
            walk_in = customer_service.validate_full_name(walk_in)
            phone = customer_service.normalise_phone(walk_in_phone)
        except (customer_service.InvalidPhoneError, ValueError) as error:
            raise OrderInputError("invalid_walk_in_phone", str(error)) from error
    notes = _clean_customer_notes(customer_notes)
    now = clock.utc_now()
    due = _clean_due_date(due_date, now.date())
    return NewOrder(clean_lines, customer_id, walk_in, phone, notes, due, is_urgent, now)


def insert_order(
    session: Session,
    acting: Employee | None,
    permissions: Collection[Permission],
    new: NewOrder,
    *,
    source: str = DESK,
    online: bool = False,
) -> Order:
    """Create a prepared order inside the caller's transaction (also used by
    the customer upload portal, Phase 7 M3 and Phase 12). For a desk order
    ``acting`` must already have been checked for orders.manage in this
    transaction. A portal order (``source='portal'``) has no acting employee:
    the customer sent it, and the portal itself decided what may be priced."""
    if source not in ORDER_SOURCES or (acting is None) != (source == PORTAL):
        raise ValueError("a desk order needs a staff member; a portal order has none")
    if online and source != PORTAL:
        raise ValueError("only a portal order can come online")
    if acting is not None and any(line.pricing is not None for line in new.lines):
        _require_pricing(permissions)
    customer_id, walk_in_name, customer_added = new.customer_id, new.walk_in_name, None
    if new.customer_id is not None:
        _active_customer(session, new.customer_id)
    elif new.walk_in_phone is not None and acting is not None and walk_in_name is not None:
        customer, customer_added = customer_service.find_or_add_from_order(session, acting, walk_in_name, *new.walk_in_phone)
        customer_id, walk_in_name = customer.id, None
    versions = _Versions(session)
    prices = [_price_new(session, versions, line) for line in new.lines]
    year, code, seq, number = order_numbers.next_number(session, new.now)
    order = Order(
        order_number=number,
        number_year=year,
        number_code=code,
        number_seq=seq,
        customer_id=customer_id,
        walk_in_name=walk_in_name,
        status=RECEIVED,
        status_changed_at=new.now,
        is_urgent=new.is_urgent,
        due_date=new.due_date,
        customer_notes=new.customer_notes,
        created_by_employee_id=acting.id if acting is not None else None,
        source=source,
        online=online,
        version=1,
    )
    session.add(order)
    session.flush()
    for line_no, (line, (priced, colour)) in enumerate(zip(new.lines, prices, strict=True), start=1):
        row = OrderLine(
            order_id=order.id,
            line_no=line_no,
            description=line.description,
            copies=line.copies,
            colour_mode=colour,
            notes=line.notes,
        )
        if priced is not None:
            order_pricing.apply_price(row, priced)
            cost_service.calculate_snapshot(
                session, row, priced, order_pricing.inputs_from_json(priced.inputs_json), line.copies
            )
        session.add(row)
    _refresh_totals(session, order)
    _event(
        session,
        order,
        acting,
        "created",
        new.now,
        to_status=RECEIVED,
        details={
            "lines": len(new.lines),
            "priced_lines": sum(1 for priced, _colour in prices if priced is not None),
            "walk_in": customer_id is None,
            **({"customer_added": customer_added} if customer_added is not None else {}),
            "is_urgent": new.is_urgent,
            "due_date": _iso(new.due_date),
            **({"source": PORTAL} if source == PORTAL else {}),
        },
    )
    session.flush()
    return order


def create_order(
    database: Database,
    actor: AuthContext,
    *,
    lines: list[LineInput],
    customer_id: uuid.UUID | None = None,
    walk_in_name: str | None = None,
    walk_in_phone: str | None = None,
    customer_notes: str | None = None,
    due_date: date | None = None,
    is_urgent: bool = False,
) -> OrderDetail:
    new = prepare_order(
        lines=lines,
        customer_id=customer_id,
        walk_in_name=walk_in_name,
        walk_in_phone=walk_in_phone,
        customer_notes=customer_notes,
        due_date=due_date,
        is_urgent=is_urgent,
    )
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_MANAGE)
        order = insert_order(session, acting, permissions, new)
        return _detail(session, order)


# --- editing -----------------------------------------------------------------------------------------

_UNSET: Any = object()


def update_order(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    *,
    version: int,
    reason: str | None = None,
    customer_id: uuid.UUID | None = _UNSET,
    walk_in_name: str | None = _UNSET,
    customer_notes: str | None = _UNSET,
    due_date: date | None = _UNSET,
    is_urgent: bool = _UNSET,
) -> OrderDetail:
    """Correct an open order. Only the fields passed are changed."""
    new_walk_in = _clean_walk_in_name(walk_in_name) if walk_in_name is not _UNSET else _UNSET
    new_notes = _clean_customer_notes(customer_notes) if customer_notes is not _UNSET else _UNSET
    if is_urgent is not _UNSET and not isinstance(is_urgent, bool):
        raise OrderInputError("invalid_is_urgent", "Urgent must be true or false.")
    now = clock.utc_now()

    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_MANAGE)
        order = _visible_order(session, order_id, permissions)
        clean_reason = _correction_reason(order, reason)
        _check_version(order, version)

        details: dict[str, Any] = {}
        target_customer = order.customer_id if customer_id is _UNSET else customer_id
        if customer_id is not _UNSET and customer_id != order.customer_id:
            if customer_id is not None:
                _active_customer(session, customer_id)
            details["customer"] = _change(
                str(order.customer_id) if order.customer_id else None, str(customer_id) if customer_id else None
            )
            order.customer_id = customer_id
            if customer_id is not None and order.walk_in_name is not None:
                order.walk_in_name = None  # a customer record replaces the walk-in name
                details["walk_in_name_changed"] = True
        if new_walk_in is not _UNSET and new_walk_in != order.walk_in_name:
            if target_customer is not None and new_walk_in is not None:
                raise OrderInputError(
                    "walk_in_name_with_customer", "A walk-in name is only for orders without a customer record."
                )
            order.walk_in_name = new_walk_in
            details["walk_in_name_changed"] = True
        if new_notes is not _UNSET and new_notes != order.customer_notes:
            order.customer_notes = new_notes
            details["customer_notes_changed"] = True
        if due_date is not _UNSET and due_date != order.due_date:
            _clean_due_date(due_date, now.date())
            details["due_date"] = _change(_iso(order.due_date), _iso(due_date))
            order.due_date = due_date
        if is_urgent is not _UNSET and is_urgent != order.is_urgent:
            details["is_urgent"] = _change(order.is_urgent, is_urgent)
            order.is_urgent = is_urgent

        if details:
            _bump(order)
            _event(session, order, acting, "edited", now, reason=clean_reason, details=details)
            session.flush()
        return _detail(session, order)


def add_line(
    database: Database, actor: AuthContext, order_id: uuid.UUID, line: LineInput, *, version: int, reason: str | None = None
) -> OrderDetail:
    clean = clean_line(line)
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_MANAGE)
        order = _visible_order(session, order_id, permissions)
        clean_reason = _correction_reason(order, reason)
        _check_version(order, version)
        if len(_active_lines(session, order.id)) >= MAX_ACTIVE_LINES:
            raise OrderInputError("too_many_lines", f"An order can have at most {MAX_ACTIVE_LINES} lines.")
        _ensure_total_editable(session, order)
        if clean.pricing is not None:
            _require_pricing(permissions)
        priced, colour = _price_new(session, _Versions(session), clean)
        last = session.scalar(select(func.max(OrderLine.line_no)).where(OrderLine.order_id == order.id)) or 0
        row = OrderLine(
            order_id=order.id,
            line_no=last + 1,  # never reuses the number of a removed line
            description=clean.description,
            copies=clean.copies,
            colour_mode=colour,
            notes=clean.notes,
        )
        if priced is not None:
            order_pricing.apply_price(row, priced)
            cost_service.calculate_snapshot(
                session, row, priced, order_pricing.inputs_from_json(priced.inputs_json), clean.copies
            )
        session.add(row)
        _refresh_totals(session, order)
        _bump(order)
        _event(
            session,
            order,
            acting,
            "line_added",
            now,
            reason=clean_reason,
            details={"line_no": last + 1, "copies": clean.copies, "colour_mode": colour, "priced": priced is not None},
        )
        session.flush()
        return _detail(session, order)


def _line_of(session: Session, order: Order, line_id: uuid.UUID) -> OrderLine:
    line = session.get(OrderLine, line_id, populate_existing=True)
    if line is None or line.order_id != order.id:
        raise LineNotFoundError()
    if line.is_removed:
        raise OrderInputError("line_removed", "This line was removed and can no longer be changed.", status=409)
    return line


def update_line(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    line_id: uuid.UUID,
    *,
    version: int,
    reason: str | None = None,
    description: str | None = None,
    copies: int | None = None,
    colour_mode: str | None = None,
    notes: str | None = _UNSET,
    pricing: LinePricingInput | None = None,
    pages_from_files: bool = False,
) -> OrderDetail:
    """Correct a line. Prices (owner's decision): a correction on the SAME
    service keeps the line's original price list; choosing another service
    (or pricing an unpriced line) uses the latest published list. Changing
    the copies of a priced line recalculates it with its stored choices and
    original price list."""
    new_description = _clean_description(description) if description is not None else None
    new_copies = _clean_copies(copies) if copies is not None else None
    new_mode = _clean_colour_mode(colour_mode) if colour_mode is not None else None
    new_notes = (
        _clean_optional(notes, code="invalid_notes", label="Line notes", max_length=NOTES_MAX_LENGTH, collapse=False)
        if notes is not _UNSET
        else _UNSET
    )
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_MANAGE)
        if pricing is not None:
            _require_pricing(permissions)
        order = _visible_order(session, order_id, permissions)
        clean_reason = _correction_reason(order, reason)
        _check_version(order, version)
        line = _line_of(session, order, line_id)
        if pages_from_files:
            # T3: the pages are counted from the line's files, never typed.
            if pricing is None:
                raise OrderInputError("pricing_required", "Choose the service to price this line with.")
            pricing = dataclasses.replace(pricing, pages=_pages_of_files(session, line))

        details: dict[str, Any] = {"pages_from_files": True} if pages_from_files else {}
        target_copies = new_copies if new_copies is not None else line.copies

        priced: PricedLine | None = None
        if pricing is not None:
            if line.is_priced and pricing.service_id == line.service_id:
                priced = order_pricing.reprice_correction(session, line, pricing, target_copies)
            else:
                priced = order_pricing.price_line(
                    session, pricing, target_copies, version=order_pricing.current_version(session), correction=False
                )
                details["service_changed"] = line.is_priced
            target_mode = _resolve_colour(new_mode, priced)
        elif line.is_priced:
            if new_mode is not None and new_mode != line.colour_mode:
                raise OrderInputError(
                    "colour_mode_priced", "This line is priced: change the colour in its price choices instead."
                )
            target_mode = line.colour_mode
            if target_copies != line.copies:
                assert line.pricing_inputs is not None
                stored = order_pricing.inputs_from_json(line.pricing_inputs)
                priced = order_pricing.reprice_correction(session, line, stored, target_copies)
        else:
            target_mode = new_mode if new_mode is not None else line.colour_mode

        if new_description is not None and new_description != line.description:
            line.description = new_description
            details["description_changed"] = True
        if target_copies != line.copies:
            details["copies"] = _change(line.copies, target_copies)
            line.copies = target_copies
        if target_mode != line.colour_mode:
            details["colour_mode"] = _change(line.colour_mode, target_mode)
            line.colour_mode = target_mode
        if new_notes is not _UNSET and new_notes != line.notes:
            line.notes = new_notes
            details["notes_changed"] = True
        if priced is not None:
            unchanged = (
                line.is_priced
                and line.price_list_version_id == priced.version.id
                and line.pricing_inputs == priced.inputs_json
                and line.price_breakdown == priced.breakdown_json
            )
            if not unchanged:
                # Flags only: amounts never go into the order history.
                details["priced" if not line.is_priced else "price_changed"] = True
                old_inputs = order_pricing.inputs_from_json(line.pricing_inputs) if line.pricing_inputs else None
                new_inputs = order_pricing.inputs_from_json(priced.inputs_json)
                for name in ("colour_pages", "orientation"):  # K1, O1
                    before = getattr(old_inputs, name) if old_inputs else None
                    if before != getattr(new_inputs, name):
                        details[name] = _change(before, getattr(new_inputs, name))
                previous_service_id = line.service_id
                previous_cost_version_id = line.cost_list_version_id
                order_pricing.apply_price(line, priced)
                if previous_service_id != priced.service.id:
                    cost_service.calculate_snapshot(
                        session, line, priced, order_pricing.inputs_from_json(priced.inputs_json), target_copies
                    )
                elif previous_cost_version_id is not None:
                    previous_cost_version = session.get(CostListVersion, previous_cost_version_id)
                    if previous_cost_version is not None:
                        cost_service.calculate_snapshot(
                            session,
                            line,
                            priced,
                            order_pricing.inputs_from_json(priced.inputs_json),
                            target_copies,
                            version=previous_cost_version,
                        )
        if not details.get("service_changed"):
            details.pop("service_changed", None)
        if set(details) == {"pages_from_files"}:
            details = {}  # nothing changed

        if details:
            if {"copies", "colour_mode", "priced", "price_changed", "service_changed"} & details.keys():
                _ensure_printed_correctable(session, order, permissions, clean_reason)
                _ensure_total_editable(session, order)
            details["line_no"] = line.line_no
            _refresh_totals(session, order)
            _bump(order)
            _event(session, order, acting, "line_changed", now, reason=clean_reason, details=details)
            session.flush()
        return _detail(session, order)


def _pages_of_files(session: Session, line: OrderLine) -> int:
    """T3: the pages per copy of a line = the counted pages of its files (a
    picture prints on one page). Refused while a file is still being
    counted (Office files are counted when they are prepared)."""
    files = list(
        session.scalars(select(Document).where(Document.order_line_id == line.id, Document.removed_at.is_(None)))
    )
    if not files:
        raise OrderInputError("no_files", "This line has no file to count its pages from. Attach the file first.", 409)
    total = 0
    for file in files:
        if file.page_count is not None:
            total += file.page_count
        elif file.detected_type in (document_model.JPEG, document_model.PNG):
            total += 1
        else:
            raise OrderInputError(
                "pages_not_counted",
                "The pages of a file on this line are still being counted. Try again in a moment.",
                409,
            )
    return total


def price_line_from_files(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    line_id: uuid.UUID,
    *,
    version: int,
    pricing: LinePricingInput,
    reason: str | None = None,
) -> OrderDetail:
    """T3 (owner's decision, anti-theft): price a line with the pages counted
    from its files (a customer's pen drive, a file from this PC). Every rule
    of a line correction applies (T1 lock, payment lock, reason after work
    started); the order history says the pages came from the files."""
    return update_line(
        database, actor, order_id, line_id, version=version, reason=reason, pricing=pricing, pages_from_files=True
    )


def remove_line(
    database: Database, actor: AuthContext, order_id: uuid.UUID, line_id: uuid.UUID, *, version: int, reason: str | None = None
) -> OrderDetail:
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_MANAGE)
        order = _visible_order(session, order_id, permissions)
        clean_reason = _correction_reason(order, reason)
        _check_version(order, version)
        line = _line_of(session, order, line_id)
        if len(_active_lines(session, order.id)) <= 1:
            raise OrderInputError(
                "last_line", "An order needs at least one line. Cancel the order instead.", status=409
            )
        _ensure_printed_correctable(session, order, permissions, clean_reason)
        _ensure_total_editable(session, order)
        line.removed_at = now
        _refresh_totals(session, order)
        _bump(order)
        _event(session, order, acting, "line_removed", now, reason=clean_reason, details={"line_no": line.line_no})
        session.flush()
        return _detail(session, order)


# --- status and cancellation -------------------------------------------------------------------------


def change_status(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    *,
    to_status: str,
    version: int,
    reason: str | None = None,
) -> OrderDetail:
    if to_status == CANCELLED:
        raise InvalidTransitionError("Use Cancel order to cancel an order (a reason is required).")
    if to_status not in ORDER_STATUSES:
        raise OrderInputError("invalid_status", "Unknown order status.")
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_UPDATE_STATUS)
        order = _visible_order(session, order_id, permissions)
        from_status = order.status
        rule = TRANSITIONS.get((from_status, to_status))
        if rule is None:
            raise InvalidTransitionError(
                f"An order cannot move from {STATUS_LABELS[from_status]} to {STATUS_LABELS[to_status]}."
            )
        if not _can_transition(permissions, rule):
            raise NotPermittedError()
        _check_version(order, version)
        if _blocked_until_accepted(order, to_status):
            raise InvalidTransitionError("Accept this customer order before starting work on it.")
        if from_status == IN_PROGRESS and to_status == READY_FOR_PICKUP:
            _check_complete(session, order)
        clean_reason = _clean_reason(reason, required=rule.reason_required)

        order.status = to_status
        order.status_changed_at = now
        if to_status == COLLECTED:
            order.collected_at = now
        elif from_status == COLLECTED:
            order.collected_at = None
        _bump(order)
        _event(
            session, order, acting, "status_changed", now, from_status=from_status, to_status=to_status, reason=clean_reason
        )
        session.flush()
        return _detail(session, order)


def accept_order(database: Database, actor: AuthContext, order_id: uuid.UUID, *, version: int) -> OrderDetail:
    """A staff member accepts an order a customer sent from the portal: who
    and when are recorded on the order, in its history and in the audit log.
    The status stays Received (owner's decision); work may start afterwards."""
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_UPDATE_STATUS)
        order = _visible_order(session, order_id, permissions)
        if order.source != PORTAL:
            raise InvalidTransitionError("Only orders sent from the customer portal are accepted.")
        if order.accepted_at is not None:
            raise InvalidTransitionError("This customer order has already been accepted.")
        if order.status != RECEIVED:
            raise InvalidTransitionError(f"A {STATUS_LABELS[order.status].lower()} order cannot be accepted.")
        _check_version(order, version)
        order.accepted_at = now
        order.accepted_by_employee_id = acting.id
        # The customer who sent it becomes (or is matched to) a customer record.
        customer_added = _customer_from_portal(session, acting, order)
        _bump(order)
        _event(session, order, acting, "accepted", now, details=None if customer_added is None else {"customer_added": customer_added})
        session.flush()
        audit.record(
            session,
            action="orders.portal_order_accepted",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="order",
            target_id=order.id,
        )
        return _detail(session, order)


def _customer_from_portal(session: Session, acting: Employee, order: Order) -> bool | None:
    """Accepting a phone order: find or add the customer from the name and
    phone they typed. Returns True (added), False (already a customer) or
    None (nothing to do: no request, no name, or a phone that is not valid)."""
    if order.customer_id is not None or not order.walk_in_name:
        return None
    submission = session.scalar(select(PortalSubmission).where(PortalSubmission.order_id == order.id))
    if submission is None:
        return None
    try:
        name = customer_service.validate_full_name(order.walk_in_name)
        phone = customer_service.normalise_phone(submission.phone)
    except (customer_service.InvalidPhoneError, ValueError):
        return None
    customer, added = customer_service.find_or_add_from_order(session, acting, name, *phone)
    order.customer_id = customer.id
    order.walk_in_name = None
    return added


def cancel_order(
    database: Database, actor: AuthContext, order_id: uuid.UUID, *, version: int, reason: str | None
) -> OrderDetail:
    clean_reason = _clean_reason(reason, required=True)
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_CANCEL)
        order = _visible_order(session, order_id, permissions)
        if not order.is_open:
            raise InvalidTransitionError(f"A {STATUS_LABELS[order.status].lower()} order cannot be cancelled.")
        _check_version(order, version)
        from_status = order.status
        order.status = CANCELLED
        order.status_changed_at = now
        order.cancelled_at = now
        order.cancel_reason = clean_reason
        _bump(order)
        _event(session, order, acting, "cancelled", now, from_status=from_status, to_status=CANCELLED, reason=clean_reason)
        session.flush()
        return _detail(session, order)


def reject_portal_order(
    database: Database, actor: AuthContext, order_id: uuid.UUID, *, version: int, reason: str | None
) -> OrderDetail:
    """Reject a customer's portal order nobody accepted yet (owner's
    decision: cashiers may, with portal.review). Only while untouched: no
    payment and nothing printed. It is cancelled with the reason, and the
    history marks it a rejection."""
    clean_reason = _clean_reason(reason, required=True)
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.PORTAL_REVIEW)
        order = _visible_order(session, order_id, permissions)
        _check_version(order, version)
        if not order.awaiting_acceptance:
            raise OrderInputError(
                "not_rejectable", "Only a customer's portal order that nobody accepted yet can be rejected.", status=409
            )
        if _has_payments(session, order.id) or was_printed(session, order.id):
            raise OrderInputError(
                "not_rejectable",
                "This order took a payment or was printed, so it can't be rejected. Ask the Owner/Admin to cancel it.",
                status=409,
            )
        from_status = order.status
        order.status = CANCELLED
        order.status_changed_at = now
        order.cancelled_at = now
        order.cancel_reason = clean_reason
        _bump(order)
        _event(
            session,
            order,
            acting,
            "cancelled",
            now,
            from_status=from_status,
            to_status=CANCELLED,
            reason=clean_reason,
            details={"rejected": True},
        )
        session.flush()
        return _detail(session, order)


class OrderHasPaymentsError(Exception):
    """An order that took money is never deleted (C2, owner's decision)."""


def delete_order(
    database: Database, actor: AuthContext, order_id: uuid.UUID, *, version: int, reason: str | None
) -> OrderDetail:
    """C2: delete an unwanted, unpaid order by marking it. It leaves every list,
    the dashboard and the reports; nothing is erased (history, lines and files
    stay). An open order is cancelled first with the same reason, so printing
    and preparation leave it alone. The audit log records who, when, the
    order number and the reason. The database refuses it once a payment exists."""
    clean_reason = _clean_reason(reason, required=True)
    now = clock.utc_now()
    with database.transaction() as session:
        acting, permissions = _fresh_actor(session, actor, Permission.ORDERS_CANCEL)
        order = _visible_order(session, order_id, permissions)
        if order.deleted_at is not None:
            raise InvalidTransitionError("This order has already been deleted.")
        _check_version(order, version)
        if _has_payments(session, order.id):
            raise OrderHasPaymentsError()
        was_status = order.status
        if order.is_open:
            order.status = CANCELLED
            order.status_changed_at = now
            order.cancelled_at = now
            order.cancel_reason = clean_reason
            _event(session, order, acting, "cancelled", now, from_status=was_status, to_status=CANCELLED, reason=clean_reason)
        order.deleted_at = now
        order.deleted_by_employee_id = acting.id
        order.delete_reason = clean_reason
        _bump(order)
        session.flush()
        audit.record(
            session,
            action="orders.order_deleted",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="order",
            target_id=order.id,
            details={"order_number": order.order_number, "status_before": was_status, "reason": clean_reason or ""},
        )
        return _detail(session, order)


# --- order-number code (settings) --------------------------------------------------------------------


def get_number_code(database: Database) -> order_numbers.CodeStatus:
    with database.read() as session:
        return order_numbers.code_status(session, clock.utc_now())


def set_number_code(database: Database, actor: AuthContext, code: str) -> order_numbers.CodeStatus:
    order_numbers.validate_code(code)
    now = clock.utc_now()
    with database.transaction() as session:
        acting, _permissions = _fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        old, new = order_numbers.set_code(session, code, now)
        if old != new:
            audit.record(
                session,
                action="settings.order_number_code_changed",
                outcome="success",
                actor_employee_id=acting.id,
                target_type="setting",
                target_id=order_numbers.ORDER_NUMBER_CODE_KEY,
                details={"previous": old, "new": new},
            )
        return order_numbers.code_status(session, now)
