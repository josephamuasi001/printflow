"""Customer records (Phase 5).

Rules (owner's decisions):

- Full name and phone are both required; nothing else is recorded.
- The phone is stored exactly as typed, apart from trimming the ends, so the
  displayed number never changes behind the cashier's back. A digits-only copy
  (``phone_digits``) is kept for searching.
- A phone number has 9-15 digits and may contain spaces, dashes, dots and
  brackets, with an optional leading "+" (international numbers allowed).
- Phone numbers are not unique. When a number is already used, the response
  lists those customers as a hint; the save is never blocked.

Privacy: names and phone numbers are personal data. This module never logs
them, and audit entries record only WHAT changed ("name_changed": true), never
the values.

Every change runs in one BEGIN IMMEDIATE transaction that re-checks the acting
employee (they could have been deactivated or demoted a moment earlier) and
writes the audit entry together with the change.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission, has_permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.customer import PHONE_MAX_DIGITS, PHONE_MAX_LENGTH, PHONE_MIN_DIGITS, Customer
from backend.app.models.employee import Employee
from backend.app.services import audit
from backend.app.services.auth import validate_full_name

# Digits, spaces, dashes, dots and brackets, with an optional "+" first.
# [0-9] rather than \d: \d would also accept non-ASCII digits.
_PHONE_PATTERN = re.compile(r"\+?[0-9 ().\-]+")
_NON_DIGITS = re.compile(r"[^0-9]")

# A query made only of phone characters is also searched as a phone number,
# once it has at least this many digits (fewer would match almost everyone).
MIN_PHONE_SEARCH_DIGITS = 3
# "Same phone number" hint: compare the last 9 digits, so 024 123 4567 and
# +233 24 123 4567 are recognised as the same number.
SAME_PHONE_SUFFIX_DIGITS = 9
SAME_PHONE_LIMIT = 5

SEARCH_MAX_LENGTH = 100
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100


class CustomerNotFoundError(Exception):
    pass


class CustomerArchivedError(Exception):
    """Archived customers must be restored before they can be edited."""


class InvalidPhoneError(ValueError):
    pass


class NotPermittedError(Exception):
    """The acting employee no longer has permission (changed meanwhile)."""


@dataclass(frozen=True)
class CustomerPage:
    customers: list[Customer]
    total: int


# --- validation -------------------------------------------------------------------


def normalise_phone(raw: str) -> tuple[str, str]:
    """Return (phone as typed but trimmed, digits only) or raise InvalidPhoneError."""
    phone = raw.strip()
    if not phone:
        raise InvalidPhoneError("Enter a phone number.")
    if len(phone) > PHONE_MAX_LENGTH or not _PHONE_PATTERN.fullmatch(phone):
        raise InvalidPhoneError(
            "A phone number may contain digits, spaces, dashes, dots and brackets, with an optional + at the start."
        )
    digits = _NON_DIGITS.sub("", phone)
    if not PHONE_MIN_DIGITS <= len(digits) <= PHONE_MAX_DIGITS:
        raise InvalidPhoneError(f"A phone number must have {PHONE_MIN_DIGITS}-{PHONE_MAX_DIGITS} digits.")
    return phone, digits


# --- reading ------------------------------------------------------------------------


def _search_condition(query: str) -> ColumnElement[bool] | None:
    text = " ".join(query.split())
    if not text:
        return None
    # LIKE with escaping, so "%" or "_" typed by a cashier match literally.
    # SQLite's LIKE ignores case for A-Z only (not for other alphabets).
    conditions = [Customer.full_name.contains(text, autoescape=True)]
    if _PHONE_PATTERN.fullmatch(text):
        digits = _NON_DIGITS.sub("", text)
        if len(digits) >= MIN_PHONE_SEARCH_DIGITS:
            conditions.append(Customer.phone_digits.contains(digits, autoescape=True))
    return or_(*conditions)


def search_customers(
    database: Database,
    *,
    query: str | None = None,
    include_archived: bool = False,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> CustomerPage:
    """Customers matching ``query`` (part of the name, or part of the phone
    number), ordered by name. Archived customers only when asked for."""
    conditions: list[ColumnElement[bool]] = []
    if not include_archived:
        conditions.append(Customer.active())
    if query:
        condition = _search_condition(query)
        if condition is not None:
            conditions.append(condition)
    with database.read() as session:
        total = session.scalar(select(func.count()).select_from(Customer).where(*conditions)) or 0
        rows = session.scalars(
            select(Customer)
            .where(*conditions)
            .order_by(Customer.archived_at.is_not(None), func.lower(Customer.full_name), Customer.id)
            .limit(limit)
            .offset(offset)
        )
        return CustomerPage(customers=list(rows), total=total)


def get_customer(database: Database, customer_id: uuid.UUID) -> Customer:
    with database.read() as session:
        customer = session.get(Customer, customer_id)
        if customer is None:
            raise CustomerNotFoundError()
        return customer


def _same_phone(session: Session, digits: str, exclude_id: uuid.UUID | None) -> list[Customer]:
    suffix = digits[-SAME_PHONE_SUFFIX_DIGITS:]
    query = select(Customer).where(
        Customer.active(), func.substr(Customer.phone_digits, -SAME_PHONE_SUFFIX_DIGITS) == suffix
    )
    if exclude_id is not None:
        query = query.where(Customer.id != exclude_id)
    return list(session.scalars(query.order_by(func.lower(Customer.full_name), Customer.id).limit(SAME_PHONE_LIMIT)))


# --- changes ------------------------------------------------------------------------


def _check_actor(session: Session, actor: AuthContext) -> Employee:
    employee = session.get(Employee, actor.employee_id, populate_existing=True)
    if (
        employee is None
        or employee.is_archived
        or not has_permission(employee.role, Permission.CUSTOMERS_MANAGE)
    ):
        raise NotPermittedError()
    return employee


def _target(session: Session, customer_id: uuid.UUID) -> Customer:
    customer = session.get(Customer, customer_id, populate_existing=True)
    if customer is None:
        raise CustomerNotFoundError()
    return customer


def _record(session: Session, actor: Employee, action: str, customer: Customer, **details: bool) -> None:
    # Only field NAMES and flags: never the name or phone themselves.
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor.id,
        target_type="customer",
        target_id=customer.id,
        details=dict(details) or None,
    )


def create_customer(
    database: Database, actor: AuthContext, *, full_name: str, phone: str
) -> tuple[Customer, list[Customer]]:
    """New customer, plus other active customers with the same phone number."""
    name = validate_full_name(full_name)
    phone_text, digits = normalise_phone(phone)
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        customer = insert_customer(session, acting, name, phone_text, digits)
        same = _same_phone(session, digits, customer.id)
    return customer, same


def insert_customer(session: Session, acting: Employee, name: str, phone_text: str, digits: str) -> Customer:
    """Add a validated customer inside the caller's transaction (also used
    when staff accept a portal request, Phase 7 M3). ``acting`` must already
    have been checked with ``check_actor``."""
    customer = Customer(full_name=name, phone=phone_text, phone_digits=digits, created_by_employee_id=acting.id)
    session.add(customer)
    session.flush()
    _record(session, acting, "customer.created", customer)
    return customer


def name_key(name: str) -> str:
    """How two names are compared: spaces and capital letters do not matter."""
    return " ".join(name.split()).casefold()


def find_or_add_from_order(
    session: Session, acting: Employee, name: str, phone_text: str, digits: str
) -> tuple[Customer, bool]:
    """The customer for an order that came with a name and phone (a counter
    walk-in, or a phone order being accepted). An active customer with the
    same phone (last 9 digits, so +233 and 0 forms match) AND the same name
    (spaces and capitals ignored) is used as it is, never changed; otherwise a
    new customer is added. Phones may be shared (owner's Phase 5 rule), so the
    same phone with another name is another customer. Returns (customer, added).
    Runs inside the caller's write transaction, so two orders cannot both add
    the same person."""
    wanted = name_key(name)
    for candidate in _same_phone(session, digits, None):
        # _same_phone already matched the last 9 digits, so "+233 20 ..." and "020 ..." are one phone.
        if name_key(candidate.full_name) == wanted:
            return candidate, False
    customer = Customer(full_name=name, phone=phone_text, phone_digits=digits, created_by_employee_id=acting.id)
    session.add(customer)
    session.flush()
    _record(session, acting, "customer.created", customer, from_order=True)
    return customer, True


def check_actor(session: Session, actor: AuthContext) -> Employee:
    """The acting employee, reloaded, if they may manage customers."""
    return _check_actor(session, actor)


def same_phone(session: Session, digits: str) -> list[Customer]:
    """Active customers whose phone number ends with the same 9 digits."""
    return _same_phone(session, digits, None)


def update_customer(
    database: Database,
    actor: AuthContext,
    customer_id: uuid.UUID,
    *,
    full_name: str | None = None,
    phone: str | None = None,
) -> tuple[Customer, list[Customer]]:
    new_name = validate_full_name(full_name) if full_name is not None else None
    new_phone = normalise_phone(phone) if phone is not None else None
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        customer = _target(session, customer_id)
        if customer.is_archived:
            raise CustomerArchivedError()
        changes: dict[str, bool] = {}
        if new_name is not None and new_name != customer.full_name:
            customer.full_name = new_name
            changes["name_changed"] = True
        if new_phone is not None and new_phone[0] != customer.phone:
            customer.phone, customer.phone_digits = new_phone
            changes["phone_changed"] = True
        if changes:
            _record(session, acting, "customer.updated", customer, **changes)
        same = _same_phone(session, customer.phone_digits, customer.id) if "phone_changed" in changes else []
    return customer, same


def archive_customer(database: Database, actor: AuthContext, customer_id: uuid.UUID) -> Customer:
    """Hide a customer from normal lists. Nothing is deleted; their orders keep them."""
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        customer = _target(session, customer_id)
        if not customer.is_archived:
            customer.archive()
            _record(session, acting, "customer.archived", customer)
    return customer


def unarchive_customer(database: Database, actor: AuthContext, customer_id: uuid.UUID) -> Customer:
    with database.transaction() as session:
        acting = _check_actor(session, actor)
        customer = _target(session, customer_id)
        if customer.is_archived:
            customer.unarchive()
            _record(session, acting, "customer.unarchived", customer)
    return customer
