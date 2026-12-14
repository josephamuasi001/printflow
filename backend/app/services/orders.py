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

Concurrency: every change states the order ``version`` it was based on; a
mismatch means someone else changed the order first (OrderChangedError).
Each change re-checks the acting employee's permissions inside its
BEGIN IMMEDIATE transaction.
"""

from __future__ import annotations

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
from backend.app.models.employee import Employee
from backend.app.models.order import (
    CANCELLED,
    COLLECTED,
    CUSTOMER_NOTES_MAX_LENGTH,
    IN_PROGRESS,
    OPEN_STATUSES,
    ORDER_STATUSES,
    READY_FOR_PICKUP,
    REASON_MAX_LENGTH,
    REASON_MIN_LENGTH,
    RECEIVED,
    STATUS_LABELS,
    WALK_IN_NAME_MAX_LENGTH,
    Order,
)
from backend.app.models.order_event import OrderEvent
from backend.app.models.order_line import COLOUR_MODES, DESCRIPTION_MAX_LENGTH, MAX_COPIES, NOTES_MAX_LENGTH, OrderLine
from backend.app.services import audit, order_numbers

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


def allowed_actions(order: Order, permissions: Collection[Permission]) -> AllowedActions:
    statuses = [
        StatusOption(to, rule.reason_required)
        for (frm, to), rule in TRANSITIONS.items()
        if frm == order.status and _can_transition(permissions, rule)
    ]
    return AllowedActions(
        edit=order.is_open and Permission.ORDERS_MANAGE in permissions,
        edit_requires_reason=order.status in STARTED_STATUSES,
        cancel=order.is_open and Permission.ORDERS_CANCEL in permissions,
        statuses=statuses,
    )


# --- input validation ------------------------------------------------------------------------


@dataclass(frozen=True)
class LineInput:
    description: str
    copies: int
    colour_mode: str
    notes: str | None = None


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
    return LineInput(
        description=_clean_description(line.description),
        copies=_clean_copies(line.copies),
        colour_mode=_clean_colour_mode(line.colour_mode),
        notes=_clean_optional(line.notes, code="invalid_notes", label="Line notes", max_length=NOTES_MAX_LENGTH, collapse=False),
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
    employee: Employee,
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
            employee_id=employee.id,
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
    created_by: Employee


@dataclass(frozen=True)
class OrderPage:
    orders: list[OrderSummary]
    total: int


@dataclass(frozen=True)
class HistoryEntry:
    event: OrderEvent
    employee: Employee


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
    sort: str = "newest",
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> OrderPage:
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
    if urgent is not None:
        conditions.append(Order.is_urgent.is_(urgent))
    if due_before is not None:
        conditions.append(and_(Order.due_date.is_not(None), Order.due_date <= due_before))
    if customer_id is not None:
        conditions.append(Order.customer_id == customer_id)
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
    created_by = session.get(Employee, order.created_by_employee_id)
    assert created_by is not None
    return OrderDetail(order=order, customer=customer, lines=lines, created_by=created_by)


def get_order(database: Database, permissions: Collection[Permission], order_id: uuid.UUID) -> OrderDetail:
    with database.read() as session:
        return _detail(session, _visible_order(session, order_id, permissions))


def order_history(database: Database, permissions: Collection[Permission], order_id: uuid.UUID) -> list[HistoryEntry]:
    with database.read() as session:
        order = _visible_order(session, order_id, permissions)
        rows = session.execute(
            select(OrderEvent, Employee)
            .join(Employee, Employee.id == OrderEvent.employee_id)
            .where(OrderEvent.order_id == order.id)
            .order_by(OrderEvent.occurred_at, OrderEvent.id)
        ).all()
        return [HistoryEntry(event=e, employee=emp) for e, emp in rows]


def ensure_customer_exists(database: Database, customer_id: uuid.UUID) -> None:
    with database.read() as session:
        if session.get(Customer, customer_id) is None:
            raise OrderInputError("customer_not_found", "Customer not found.", status=404)


# --- creating --------------------------------------------------------------------------------------


def create_order(
    database: Database,
    actor: AuthContext,
    *,
    lines: list[LineInput],
    customer_id: uuid.UUID | None = None,
    walk_in_name: str | None = None,
    customer_notes: str | None = None,
    due_date: date | None = None,
    is_urgent: bool = False,
) -> OrderDetail:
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
    notes = _clean_customer_notes(customer_notes)
    now = clock.utc_now()
    due = _clean_due_date(due_date, now.date())

    with database.transaction() as session:
        acting, _permissions = _fresh_actor(session, actor, Permission.ORDERS_MANAGE)
        if customer_id is not None:
            _active_customer(session, customer_id)
        year, code, seq, number = order_numbers.next_number(session, now)
        order = Order(
            order_number=number,
            number_year=year,
            number_code=code,
            number_seq=seq,
            customer_id=customer_id,
            walk_in_name=walk_in,
            status=RECEIVED,
            status_changed_at=now,
            is_urgent=is_urgent,
            due_date=due,
            customer_notes=notes,
            created_by_employee_id=acting.id,
            version=1,
        )
        session.add(order)
        session.flush()
        for line_no, line in enumerate(clean_lines, start=1):
            session.add(
                OrderLine(
                    order_id=order.id,
                    line_no=line_no,
                    description=line.description,
                    copies=line.copies,
                    colour_mode=line.colour_mode,
                    notes=line.notes,
                )
            )
        _event(
            session,
            order,
            acting,
            "created",
            now,
            to_status=RECEIVED,
            details={
                "lines": len(clean_lines),
                "walk_in": customer_id is None,
                "is_urgent": is_urgent,
                "due_date": _iso(due),
            },
        )
        session.flush()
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
        last = session.scalar(select(func.max(OrderLine.line_no)).where(OrderLine.order_id == order.id)) or 0
        session.add(
            OrderLine(
                order_id=order.id,
                line_no=last + 1,  # never reuses the number of a removed line
                description=clean.description,
                copies=clean.copies,
                colour_mode=clean.colour_mode,
                notes=clean.notes,
            )
        )
        _bump(order)
        _event(
            session,
            order,
            acting,
            "line_added",
            now,
            reason=clean_reason,
            details={"line_no": last + 1, "copies": clean.copies, "colour_mode": clean.colour_mode},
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
) -> OrderDetail:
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
        order = _visible_order(session, order_id, permissions)
        clean_reason = _correction_reason(order, reason)
        _check_version(order, version)
        line = _line_of(session, order, line_id)

        details: dict[str, Any] = {}
        if new_description is not None and new_description != line.description:
            line.description = new_description
            details["description_changed"] = True
        if new_copies is not None and new_copies != line.copies:
            details["copies"] = _change(line.copies, new_copies)
            line.copies = new_copies
        if new_mode is not None and new_mode != line.colour_mode:
            details["colour_mode"] = _change(line.colour_mode, new_mode)
            line.colour_mode = new_mode
        if new_notes is not _UNSET and new_notes != line.notes:
            line.notes = new_notes
            details["notes_changed"] = True

        if details:
            details["line_no"] = line.line_no
            _bump(order)
            _event(session, order, acting, "line_changed", now, reason=clean_reason, details=details)
            session.flush()
        return _detail(session, order)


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
        line.removed_at = now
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
