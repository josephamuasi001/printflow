"""Cash shifts and the drawer close-out (T4, owner's decision: per shift).

A person who takes cash starts a shift by counting the cash in the drawer
(the float). Every cash payment they record belongs to their open shift.
When they close it they count the drawer again: expected = float + the
cash they took in the shift (the amount kept, after change), difference =
counted - expected. The owner sees every difference, per person.

- One open shift per person (database: unique index).
- A closed shift never changes, and no shift is ever deleted (triggers).
- Admin money check (A1, owner's decision): staff do not close their own
  shift. They hand over their money and the Owner/Admin's count closes it
  (services/money_check.py). Only an Owner/Admin closes a shift here, and
  only their own (their money is checked when recorded).

All amounts are integer pesewas; typed amounts are parsed exactly (never floats).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.cash_shift import CashShift
from backend.app.models.employee import Employee
from backend.app.models.payment import Payment
from backend.app.services import audit, money
from backend.app.services import money_check
from backend.app.services import orders as order_service

NOTE_MIN = 3
NOTE_MAX = 500
CASH = "cash"


class ShiftError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class ShiftView:
    shift: CashShift
    employee_name: str
    closed_by_name: str | None
    cash_taken_pesewas: int  # cash kept from payments in this shift (after change)
    payments: int  # how many cash payments

    @property
    def expected_now_pesewas(self) -> int:
        return self.shift.opening_float_pesewas + self.cash_taken_pesewas


def open_shift_of(session: Session, employee_id: uuid.UUID) -> CashShift | None:
    return session.scalar(select(CashShift).where(CashShift.employee_id == employee_id, CashShift.closed_at.is_(None)))


def _cash_in(session: Session, shift_id: uuid.UUID) -> tuple[int, int]:
    total, count = session.execute(
        select(func.coalesce(func.sum(Payment.applied_pesewas), 0), func.count(Payment.id)).where(
            Payment.cash_shift_id == shift_id, Payment.method == CASH
        )
    ).one()
    return int(total), int(count)


def view_of(session: Session, shift: CashShift) -> ShiftView:
    names = {
        e.id: e.full_name
        for e in session.scalars(
            select(Employee).where(Employee.id.in_({shift.employee_id, shift.closed_by_employee_id} - {None}))
        )
    }
    taken, count = _cash_in(session, shift.id)
    return ShiftView(
        shift=shift,
        employee_name=names.get(shift.employee_id, ""),
        closed_by_name=names.get(shift.closed_by_employee_id) if shift.closed_by_employee_id else None,
        cash_taken_pesewas=taken,
        payments=count,
    )


def _amount(raw: object, what: str) -> int:
    value = money.parse_amount(raw, what=what)
    if value < 0:
        raise ShiftError("invalid_amount", f"The {what} cannot be negative.", 422)
    return value


def _clean_note(raw: str | None, *, required: bool) -> str | None:
    text = " ".join((raw or "").split())
    if not text:
        if required:
            raise ShiftError("note_required", "Say why (for example: the cash was counted by the Owner/Admin).", 422)
        return None
    if not NOTE_MIN <= len(text) <= NOTE_MAX:
        raise ShiftError("invalid_note", f"The note must be {NOTE_MIN}-{NOTE_MAX} characters.", 422)
    return text


def current_shift(database: Database, actor: AuthContext) -> ShiftView | None:
    with database.read() as session:
        acting, _permissions = order_service._fresh_actor(session, actor, Permission.PAYMENTS_RECORD)
        shift = open_shift_of(session, acting.id)
        return view_of(session, shift) if shift else None


def start_shift(database: Database, actor: AuthContext, *, opening_float: object) -> ShiftView:
    float_pesewas = _amount(opening_float, "cash in the drawer")
    with database.transaction() as session:
        acting, _permissions = order_service._fresh_actor(session, actor, Permission.PAYMENTS_RECORD)
        shift_now = open_shift_of(session, acting.id)
        if shift_now is not None and money_check.shift_handed_over(session, shift_now.id):
            raise ShiftError(
                "money_handed_over", "Your money is waiting for the admin's check. A new shift can start after the check."
            )
        if shift_now is not None:
            raise ShiftError("shift_open", "Your shift is already open. Close it before starting a new one.")
        shift = CashShift(employee_id=acting.id, opened_at=clock.utc_now(), opening_float_pesewas=float_pesewas)
        session.add(shift)
        session.flush()
        audit.record(
            session,
            action="cash_shift.started",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="cash_shift",
            target_id=shift.id,
            details={"opening_float_pesewas": float_pesewas},
        )
        return view_of(session, shift)


def close_shift(
    database: Database, actor: AuthContext, shift_id: uuid.UUID, *, counted: object, note: str | None = None
) -> ShiftView:
    """An Owner/Admin counts their own drawer and closes. Everyone else hands
    over (money_check.hand_over); the admin's check closes their shift."""
    counted_pesewas = _amount(counted, "cash counted")
    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.PAYMENTS_RECORD)
        shift = session.get(CashShift, shift_id, populate_existing=True)
        if shift is None:
            raise ShiftError("not_found", "Shift not found.", 404)
        own = shift.employee_id == acting.id
        if not own and Permission.REPORTS_VIEW not in permissions:
            raise ShiftError("not_found", "Shift not found.", 404)
        if not shift.is_open:
            raise ShiftError("shift_closed", "This shift is already closed.")
        if Permission.MONEY_CHECK not in permissions:
            raise ShiftError(
                "hand_over_instead", "Hand over your money instead. The admin counts the drawer and closes your shift.", 403
            )
        if not own:
            raise ShiftError(
                "check_instead", "Check this person's money on the Money check page; the count closes their shift.", 409
            )
        clean_note = _clean_note(note, required=False)
        taken, _count = _cash_in(session, shift.id)
        expected = shift.opening_float_pesewas + taken
        now: datetime = clock.utc_now()
        shift.closed_at = now
        shift.closed_by_employee_id = acting.id
        shift.expected_pesewas = expected
        shift.counted_pesewas = counted_pesewas
        shift.difference_pesewas = counted_pesewas - expected
        shift.close_note = clean_note
        session.flush()
        audit.record(
            session,
            action="cash_shift.closed",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="cash_shift",
            target_id=shift.id,
            details={
                "employee_id": str(shift.employee_id),
                "expected_pesewas": expected,
                "counted_pesewas": counted_pesewas,
                "difference_pesewas": counted_pesewas - expected,
                "closed_for_someone_else": not own,
            },
        )
        return view_of(session, shift)


def list_shifts(database: Database, actor: AuthContext, *, open_only: bool = False, limit: int = 100) -> list[ShiftView]:
    """Owner/Admin: every shift, newest first (open ones to close for someone)."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.REPORTS_VIEW)
        query = select(CashShift).order_by(CashShift.opened_at.desc()).limit(max(1, min(limit, 500)))
        if open_only:
            query = query.where(CashShift.closed_at.is_(None))
        return [view_of(session, shift) for shift in session.scalars(query)]
