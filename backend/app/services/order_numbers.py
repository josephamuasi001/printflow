"""Order numbers: ``PF-{year}-{CODE}-{six digits}``, e.g. ``PF-2026-FAYA-000001``.

- PF       identifies PrintFlow.
- year     the order's creation year (UTC, which is also Ghana time).
- CODE     the shop code: four letters A-Z, stored in app_metadata under
           ``order_number_code``. The owner chose FAYA; it is the default
           until an Owner/Admin sets another one.
- six digits  a counter per (year, code), restarting at 000001 each year;
           up to 999,999 orders per year.

Safety under simultaneous orders: ``next_number`` must be called inside the
BEGIN IMMEDIATE transaction that inserts the order. SQLite lets only one write
transaction run at a time, so the counter cannot be read twice before it is
increased, and if the order creation fails the counter rolls back with it
(no gaps, no duplicates). The UNIQUE constraints on orders are a second line
of defence.

The code can be changed only while the current year has no orders yet, so the
numbers of one year never mix two codes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.models.app_metadata import AppMetadata
from backend.app.models.order import Order
from backend.app.models.order_number_sequence import MAX_SEQUENCE, OrderNumberSequence

ORDER_NUMBER_CODE_KEY = "order_number_code"
# Only for installs set up before the "Create your shop" steps, which never
# stored a code: their order numbers stay as they were. New shops store their
# own code at setup.
DEFAULT_CODE = "FAYA"
PREFIX = "PF"

_CODE_PATTERN = re.compile(r"[A-Z]{4}")
# PF-2026-FAYA-000123, any case, surrounding spaces ignored.
FULL_NUMBER_PATTERN = re.compile(r"PF-(\d{4})-([A-Z]{4})-(\d{6})")


class InvalidOrderNumberCodeError(ValueError):
    pass


class OrderNumberCodeLockedError(Exception):
    """This year already has orders under the current code."""


class OrderNumbersExhaustedError(Exception):
    """999,999 orders already numbered this year under this code."""


@dataclass(frozen=True)
class CodeStatus:
    code: str
    year: int
    # True once the current year has orders: the code can no longer change.
    locked: bool


def format_number(year: int, code: str, seq: int) -> str:
    return f"{PREFIX}-{year}-{code}-{seq:06d}"


def validate_code(raw: str) -> str:
    code = raw.strip().upper()
    if not _CODE_PATTERN.fullmatch(code):
        raise InvalidOrderNumberCodeError("The shop code must be exactly four letters A-Z.")
    return code


def current_code(session: Session) -> str:
    stored = session.get(AppMetadata, ORDER_NUMBER_CODE_KEY)
    return stored.value if stored is not None else DEFAULT_CODE


def _year_has_orders(session: Session, year: int) -> bool:
    return bool(session.scalar(select(func.count()).select_from(Order).where(Order.number_year == year)))


def code_status(session: Session, now: datetime) -> CodeStatus:
    return CodeStatus(code=current_code(session), year=now.year, locked=_year_has_orders(session, now.year))


def set_code(session: Session, raw: str, now: datetime) -> tuple[str, str]:
    """Change the shop code inside the caller's transaction. Returns (old, new)."""
    new = validate_code(raw)
    old = current_code(session)
    if new == old:
        return old, new
    if _year_has_orders(session, now.year):
        raise OrderNumberCodeLockedError()
    session.execute(
        sqlite_insert(AppMetadata)
        .values(key=ORDER_NUMBER_CODE_KEY, value=new, created_at=now, updated_at=now)
        .on_conflict_do_update(index_elements=["key"], set_={"value": new, "updated_at": now})
    )
    return old, new


def next_number(session: Session, now: datetime) -> tuple[int, str, int, str]:
    """Take the next number: (year, code, seq, "PF-...").

    MUST run inside the write transaction that inserts the order.
    """
    if not session.in_transaction():
        raise RuntimeError("next_number must run inside the order's write transaction")
    year, code = now.year, current_code(session)
    used = session.scalar(
        select(OrderNumberSequence.last_value).where(
            OrderNumberSequence.year == year, OrderNumberSequence.code == code
        )
    )
    if used is not None and used >= MAX_SEQUENCE:
        raise OrderNumbersExhaustedError()
    seq = session.execute(
        sqlite_insert(OrderNumberSequence)
        .values(year=year, code=code, last_value=1)
        .on_conflict_do_update(
            index_elements=["year", "code"], set_={"last_value": OrderNumberSequence.last_value + 1}
        )
        .returning(OrderNumberSequence.last_value)
    ).scalar_one()
    return year, code, seq, format_number(year, code, seq)
