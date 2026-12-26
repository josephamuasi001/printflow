"""The admin money check (A-series).

Owner's decisions:

- Money recorded by staff stays **awaiting admin check** until the
  Owner/Admin has counted the cash and checked each Mobile Money / bank
  transfer against the shop's statement. Customers still collect as normal;
  only the books wait.
- The cashier **hands over** and types no count. The admin counts alone,
  ticks each MoMo / bank payment as found or not found, and accepts. Any
  difference needs a note and stays recorded against that person.
- After a hand-over the person takes **no more cash** until the admin has
  checked (Mobile Money and bank transfers can still be recorded; they go
  into the next hand-over).
- Payments recorded by an Owner/Admin count as checked when recorded.
- Payments from before the check began count as checked.

A payment's state:

- ``checked``           counted / found by the admin, recorded by an
                        Owner/Admin, or from before the check began;
- ``not_found``         the admin did not find this MoMo / bank payment;
- ``awaiting_check``    handed over, the admin has not checked yet;
- ``not_handed_over``   still with the person who took it.

All amounts are integer pesewas. Nothing here changes or deletes a payment.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission, permissions_for
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.cash_shift import CashShift
from backend.app.models.employee import Employee
from backend.app.models.money_check import (
    MoneyCheck,
    MoneyCheckItem,
    MoneyCheckStart,
    MoneyHandover,
    MoneyHandoverPayment,
    MoneySelfCheck,
)
from backend.app.models.order import Order
from backend.app.models.payment import Payment
from backend.app.services import audit, money
from backend.app.services import orders as order_service

CASH, MOMO, BANK = "cash", "mobile_money", "bank_transfer"
CHECKED, NOT_FOUND, AWAITING_CHECK, NOT_HANDED_OVER = "checked", "not_found", "awaiting_check", "not_handed_over"
NOTE_MIN, NOTE_MAX = 3, 500


class MoneyCheckError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# --- views ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PaymentRow:
    payment: Payment
    order_number: str
    state: str


@dataclass(frozen=True)
class Totals:
    cash_pesewas: int = 0
    momo_pesewas: int = 0
    bank_pesewas: int = 0
    payments: int = 0

    @property
    def total_pesewas(self) -> int:
        return self.cash_pesewas + self.momo_pesewas + self.bank_pesewas


@dataclass(frozen=True)
class Pending:
    """What a person would hand over now."""

    employee_id: uuid.UUID
    shift: CashShift | None  # open and not handed over yet
    rows: list[PaymentRow]
    totals: Totals

    @property
    def expected_cash_pesewas(self) -> int:
        return (self.shift.opening_float_pesewas if self.shift else 0) + self.totals.cash_pesewas

    @property
    def empty(self) -> bool:
        return self.shift is None and not self.rows

    @property
    def oldest_at(self) -> datetime | None:
        times = [row.payment.created_at for row in self.rows]
        if self.shift is not None:
            times.append(self.shift.opened_at)
        return min(times) if times else None


@dataclass(frozen=True)
class HandoverView:
    handover: MoneyHandover
    employee_name: str
    handed_by_name: str
    rows: list[PaymentRow]
    check: MoneyCheck | None
    checked_by_name: str | None
    found: dict[uuid.UUID, bool]  # MoMo / bank payment -> found in the statement

    @property
    def shortfall_pesewas(self) -> int:
        """What the admin found missing: cash short plus MoMo / bank not found."""
        if self.check is None:
            return 0
        short = -min(self.check.cash_difference_pesewas or 0, 0)
        return short + self.check.missing_pesewas


@dataclass(frozen=True)
class MyMoney:
    pending: Pending
    waiting: list[HandoverView]  # handed over, not checked yet
    can_take_cash: bool  # False while a handed-over shift waits for the check


@dataclass(frozen=True)
class PersonPending:
    employee_id: uuid.UUID
    name: str
    pending: Pending


@dataclass(frozen=True)
class Overview:
    not_handed_over: list[PersonPending]
    awaiting_check: list[HandoverView]

    @property
    def awaiting_pesewas(self) -> int:
        """Money taken (cash after change, MoMo, bank) waiting for the check; the float is not takings."""
        return sum(h.handover.cash_pesewas + h.handover.momo_pesewas + h.handover.bank_pesewas for h in self.awaiting_check)

    @property
    def not_handed_over_pesewas(self) -> int:
        return sum(p.pending.totals.total_pesewas for p in self.not_handed_over)


@dataclass
class PersonDay:
    employee_id: uuid.UUID
    name: str
    states: dict[str, int] = field(default_factory=lambda: {CHECKED: 0, NOT_FOUND: 0, AWAITING_CHECK: 0, NOT_HANDED_OVER: 0})
    payments: int = 0
    cash_difference_pesewas: int = 0  # from checks made this day
    missing_pesewas: int = 0


@dataclass(frozen=True)
class DayView:
    day: date
    people: list[PersonDay]
    handovers: list[HandoverView]  # handed over or checked this day
    accepted: bool  # every payment of the day is checked (or found missing)
    accepted_at: datetime | None
    payments: int


# --- states ---------------------------------------------------------------------------------


def started_at(session: Session) -> datetime:
    row = session.get(MoneyCheckStart, 1)
    if row is None:  # pragma: no cover - the migration always writes it
        raise RuntimeError("the money check has no start")
    return row.started_at


def states_of(session: Session, payments: Collection[Payment]) -> dict[uuid.UUID, str]:
    if not payments:
        return {}
    ids = [p.id for p in payments]
    start = started_at(session)
    self_checked = set(session.scalars(select(MoneySelfCheck.payment_id).where(MoneySelfCheck.payment_id.in_(ids))))
    links = dict(
        session.execute(
            select(MoneyHandoverPayment.payment_id, MoneyHandoverPayment.handover_id).where(
                MoneyHandoverPayment.payment_id.in_(ids)
            )
        ).all()
    )
    checked_handovers = (
        set(session.scalars(select(MoneyCheck.handover_id).where(MoneyCheck.handover_id.in_(set(links.values())))))
        if links
        else set()
    )
    not_found = set(
        session.scalars(select(MoneyCheckItem.payment_id).where(MoneyCheckItem.payment_id.in_(ids), MoneyCheckItem.found.is_(False)))
    )
    result: dict[uuid.UUID, str] = {}
    for p in payments:
        if p.id in self_checked:
            result[p.id] = CHECKED
        elif p.id in links:
            if links[p.id] not in checked_handovers:
                result[p.id] = AWAITING_CHECK
            else:
                result[p.id] = NOT_FOUND if p.id in not_found else CHECKED
        else:
            result[p.id] = CHECKED if p.created_at < start else NOT_HANDED_OVER
    return result


def order_money_state(session: Session, order_id: uuid.UUID) -> str | None:
    """The order's money: ``checked``, ``not_found``, ``awaiting_check`` (any
    payment not checked yet), or None when nothing was paid."""
    payments = list(session.scalars(select(Payment).where(Payment.order_id == order_id)))
    return order_state_from(states_of(session, payments).values())


def order_state_from(payment_states: Iterable[str]) -> str | None:
    states = set(payment_states)
    if not states:
        return None
    if NOT_FOUND in states:
        return NOT_FOUND
    if states & {AWAITING_CHECK, NOT_HANDED_OVER}:
        return AWAITING_CHECK
    return CHECKED


def self_check(session: Session, payment: Payment, permissions: Collection[Permission]) -> None:
    """Called when a payment is recorded: an Owner/Admin's own payment is checked at once."""
    if Permission.MONEY_CHECK in permissions:
        session.add(MoneySelfCheck(payment_id=payment.id, checked_at=payment.created_at))
        session.flush()


def shift_handed_over(session: Session, shift_id: uuid.UUID) -> bool:
    return session.scalar(select(MoneyHandover.id).where(MoneyHandover.cash_shift_id == shift_id)) is not None


# --- helpers ----------------------------------------------------------------------------------


def _numbers(session: Session, order_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    ids = set(order_ids)
    if not ids:
        return {}
    return dict(session.execute(select(Order.id, Order.order_number).where(Order.id.in_(ids))).all())


def _names(session: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return {e.id: e.full_name for e in session.scalars(select(Employee).where(Employee.id.in_(wanted)))}


def _rows(session: Session, payments: list[Payment]) -> list[PaymentRow]:
    numbers = _numbers(session, (p.order_id for p in payments))
    states = states_of(session, payments)
    return [PaymentRow(p, numbers.get(p.order_id, ""), states[p.id]) for p in sorted(payments, key=lambda p: (p.created_at, p.id))]


def _totals(payments: Iterable[Payment]) -> Totals:
    cash = momo = bank = count = 0
    for p in payments:
        count += 1
        if p.method == CASH:
            cash += p.applied_pesewas
        elif p.method == MOMO:
            momo += p.applied_pesewas
        else:
            bank += p.applied_pesewas
    return Totals(cash, momo, bank, count)


def _open_shift(session: Session, employee_id: uuid.UUID) -> CashShift | None:
    return session.scalar(
        select(CashShift).where(CashShift.employee_id == employee_id, CashShift.closed_at.is_(None))
    )


def pending_for(session: Session, employee_id: uuid.UUID) -> Pending:
    start = started_at(session)
    shift = _open_shift(session, employee_id)
    if shift is not None and shift_handed_over(session, shift.id):
        shift = None
    linked = select(MoneyHandoverPayment.payment_id)
    self_checked = select(MoneySelfCheck.payment_id)
    others = list(
        session.scalars(
            select(Payment).where(
                Payment.employee_id == employee_id,
                Payment.method != CASH,
                Payment.created_at >= start,
                Payment.id.not_in(linked),
                Payment.id.not_in(self_checked),
            )
        )
    )
    cash = (
        list(
            session.scalars(
                select(Payment).where(
                    Payment.cash_shift_id == shift.id, Payment.method == CASH, Payment.id.not_in(self_checked)
                )
            )
        )
        if shift is not None
        else []
    )
    payments = cash + others
    return Pending(employee_id=employee_id, shift=shift, rows=_rows(session, payments), totals=_totals(payments))


def _view(session: Session, handover: MoneyHandover) -> HandoverView:
    payments = list(
        session.scalars(
            select(Payment)
            .join(MoneyHandoverPayment, MoneyHandoverPayment.payment_id == Payment.id)
            .where(MoneyHandoverPayment.handover_id == handover.id)
        )
    )
    check = session.scalar(select(MoneyCheck).where(MoneyCheck.handover_id == handover.id))
    found = (
        dict(session.execute(select(MoneyCheckItem.payment_id, MoneyCheckItem.found).where(MoneyCheckItem.check_id == check.id)).all())
        if check is not None
        else {}
    )
    names = _names(
        session, (handover.employee_id, handover.handed_by_employee_id, check.checked_by_employee_id if check else None)
    )
    return HandoverView(
        handover=handover,
        employee_name=names.get(handover.employee_id, ""),
        handed_by_name=names.get(handover.handed_by_employee_id, ""),
        rows=_rows(session, payments),
        check=check,
        checked_by_name=names.get(check.checked_by_employee_id) if check else None,
        found=found,
    )


def _clean_note(raw: str | None) -> str | None:
    text = " ".join((raw or "").split())
    if not text:
        return None
    if not NOTE_MIN <= len(text) <= NOTE_MAX:
        raise MoneyCheckError("invalid_note", f"The note must be {NOTE_MIN}-{NOTE_MAX} characters.", 422)
    return text


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


# --- what the routes call -------------------------------------------------------------------


def my_money(database: Database, actor: AuthContext) -> MyMoney:
    with database.read() as session:
        acting, _ = order_service._fresh_actor(session, actor, Permission.MONEY_HAND_OVER)
        pending = pending_for(session, acting.id)
        waiting = [
            _view(session, h)
            for h in session.scalars(
                select(MoneyHandover)
                .where(
                    MoneyHandover.employee_id == acting.id,
                    MoneyHandover.id.not_in(select(MoneyCheck.handover_id)),
                )
                .order_by(MoneyHandover.handed_at)
            )
        ]
        blocked = any(view.handover.cash_shift_id is not None for view in waiting)
        return MyMoney(pending=pending, waiting=waiting, can_take_cash=not blocked)


def hand_over(database: Database, actor: AuthContext, *, employee_id: uuid.UUID | None = None) -> HandoverView:
    """Hand over your money (or, as Owner/Admin, someone's who left without
    handing over). Nothing is counted here."""
    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.MONEY_HAND_OVER)
        whose = acting.id if employee_id is None else employee_id
        for_someone_else = whose != acting.id
        if for_someone_else and Permission.MONEY_CHECK not in permissions:
            raise MoneyCheckError("forbidden", "Only the Owner/Admin can hand over someone else's money.", 403)
        person = session.get(Employee, whose)
        if person is None:
            raise MoneyCheckError("not_found", "Employee not found.", 404)
        if not for_someone_else and Permission.MONEY_CHECK in permissions:
            raise MoneyCheckError(
                "not_needed", "Your own payments are checked when you record them; there is nothing to hand over."
            )
        pending = pending_for(session, whose)
        if pending.empty:
            raise MoneyCheckError("nothing_to_hand_over", "There is no money to hand over: no open cash shift and no payments since the last hand-over.")
        now = clock.utc_now()
        shift = pending.shift
        handover = MoneyHandover(
            employee_id=whose,
            handed_at=now,
            handed_by_employee_id=acting.id,
            cash_shift_id=shift.id if shift else None,
            opening_float_pesewas=shift.opening_float_pesewas if shift else 0,
            cash_pesewas=pending.totals.cash_pesewas,
            expected_cash_pesewas=pending.expected_cash_pesewas,
            momo_pesewas=pending.totals.momo_pesewas,
            bank_pesewas=pending.totals.bank_pesewas,
            payments=pending.totals.payments,
        )
        session.add(handover)
        session.flush()
        for row in pending.rows:
            session.add(MoneyHandoverPayment(handover_id=handover.id, payment_id=row.payment.id))
        session.flush()
        audit.record(
            session,
            action="money.handed_over",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="money_handover",
            target_id=handover.id,
            details={
                "employee_id": str(whose),
                "for_someone_else": for_someone_else,
                "expected_cash_pesewas": handover.expected_cash_pesewas,
                "momo_pesewas": handover.momo_pesewas,
                "bank_pesewas": handover.bank_pesewas,
                "payments": handover.payments,
            },
        )
        return _view(session, handover)


def get_handover(database: Database, actor: AuthContext, handover_id: uuid.UUID) -> HandoverView:
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.MONEY_CHECK)
        handover = session.get(MoneyHandover, handover_id)
        if handover is None:
            raise MoneyCheckError("not_found", "Hand-over not found.", 404)
        return _view(session, handover)


def check(
    database: Database,
    actor: AuthContext,
    handover_id: uuid.UUID,
    *,
    counted_cash: object | None,
    found: dict[uuid.UUID, bool],
    note: str | None = None,
) -> HandoverView:
    """The Owner/Admin's count and tick-off of a hand-over, once."""
    clean_note = _clean_note(note)
    with database.transaction() as session:
        acting, _ = order_service._fresh_actor(session, actor, Permission.MONEY_CHECK)
        handover = session.get(MoneyHandover, handover_id)
        if handover is None:
            raise MoneyCheckError("not_found", "Hand-over not found.", 404)
        if session.scalar(select(MoneyCheck.id).where(MoneyCheck.handover_id == handover.id)):
            raise MoneyCheckError("already_checked", "This hand-over has already been checked.")
        if handover.employee_id == acting.id:
            raise MoneyCheckError("own_money", "Someone else must check your money.", 403)
        view = _view(session, handover)
        others = {row.payment.id for row in view.rows if row.payment.method != CASH}
        if set(found) != others:
            raise MoneyCheckError(
                "tick_every_payment", "Mark every Mobile Money and bank payment as found or not found in the statement.", 422
            )
        counted: int | None = None
        difference: int | None = None
        shift: CashShift | None = None
        if handover.cash_shift_id is not None:
            if counted_cash is None or counted_cash == "":
                raise MoneyCheckError("count_required", "Count the cash in the drawer and type the amount.", 422)
            counted = money.parse_amount(counted_cash, what="cash counted")
            if counted < 0:
                raise MoneyCheckError("invalid_amount", "The cash counted cannot be negative.", 422)
            difference = counted - handover.expected_cash_pesewas
            shift = session.get(CashShift, handover.cash_shift_id, populate_existing=True)
        elif counted_cash not in (None, ""):
            raise MoneyCheckError("no_cash", "This hand-over has no cash to count.", 422)
        amounts = {row.payment.id: row.payment.applied_pesewas for row in view.rows}
        missing = sum(amounts[payment_id] for payment_id, was_found in found.items() if not was_found)
        if clean_note is None and (missing or difference):
            raise MoneyCheckError("note_required", "Say what happened: the money does not tally.", 422)
        now = clock.utc_now()
        record = MoneyCheck(
            handover_id=handover.id,
            checked_at=now,
            checked_by_employee_id=acting.id,
            counted_cash_pesewas=counted,
            cash_difference_pesewas=difference,
            missing_pesewas=missing,
            note=clean_note,
        )
        session.add(record)
        session.flush()
        for payment_id in sorted(found):
            session.add(MoneyCheckItem(check_id=record.id, payment_id=payment_id, found=found[payment_id]))
        if shift is not None and shift.closed_at is None:
            # The admin's count closes the cashier's shift (it was handed over, so no cash came in since).
            shift.closed_at = now
            shift.closed_by_employee_id = acting.id
            shift.expected_pesewas = handover.expected_cash_pesewas
            shift.counted_pesewas = counted
            shift.difference_pesewas = difference
            shift.close_note = clean_note
        session.flush()
        audit.record(
            session,
            action="money.checked",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="money_handover",
            target_id=handover.id,
            details={
                "employee_id": str(handover.employee_id),
                "expected_cash_pesewas": handover.expected_cash_pesewas,
                "counted_cash_pesewas": counted,
                "cash_difference_pesewas": difference,
                "missing_pesewas": missing,
                "not_found": sum(1 for v in found.values() if not v),
                "with_note": clean_note is not None,
            },
        )
        return _view(session, handover)


def overview(database: Database, actor: AuthContext) -> Overview:
    """Owner/Admin: who still holds money, and the hand-overs waiting for a check."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.MONEY_CHECK)
        return overview_in(session)


@dataclass(frozen=True)
class Warning:
    """The Owner/Admin's dashboard line (A3)."""

    awaiting_handovers: int
    awaiting_pesewas: int  # takings waiting for the check (not the float)
    people_holding: int  # staff with money not handed over yet
    held_pesewas: int
    oldest_at: datetime | None  # the oldest money not yet checked


def warning(session: Session) -> Warning:
    view = overview_in(session)
    times = [h.handover.handed_at for h in view.awaiting_check] + [
        p.pending.oldest_at for p in view.not_handed_over if p.pending.oldest_at is not None
    ]
    return Warning(
        awaiting_handovers=len(view.awaiting_check),
        awaiting_pesewas=view.awaiting_pesewas,
        people_holding=len(view.not_handed_over),
        held_pesewas=view.not_handed_over_pesewas,
        oldest_at=min(times) if times else None,
    )


def overview_in(session: Session) -> Overview:
    """Who still holds money, and the hand-overs waiting for a check (inside a session)."""
    start = started_at(session)
    holders = set(
        session.scalars(
            select(Payment.employee_id).where(
                Payment.created_at >= start,
                Payment.id.not_in(select(MoneyHandoverPayment.payment_id)),
                Payment.id.not_in(select(MoneySelfCheck.payment_id)),
            )
        )
    ) | set(
        session.scalars(
            select(CashShift.employee_id).where(
                CashShift.closed_at.is_(None), CashShift.id.not_in(select(MoneyHandover.cash_shift_id).where(MoneyHandover.cash_shift_id.is_not(None)))
            )
        )
    )
    names = _names(session, holders)
    people = []
    for employee_id in holders:
        employee = session.get(Employee, employee_id)
        if employee is None or Permission.MONEY_CHECK in permissions_for(employee.role):
            continue  # an Owner/Admin's own money is checked when recorded
        pending = pending_for(session, employee_id)
        if not pending.empty:
            people.append(PersonPending(employee_id, names.get(employee_id, ""), pending))
    people.sort(key=lambda p: (p.pending.oldest_at or clock.utc_now(), p.name.lower()))
    waiting = [
        _view(session, h)
        for h in session.scalars(
            select(MoneyHandover)
            .where(MoneyHandover.id.not_in(select(MoneyCheck.handover_id)))
            .order_by(MoneyHandover.handed_at)
        )
    ]
    return Overview(not_handed_over=people, awaiting_check=waiting)


def day_view(database: Database, actor: AuthContext, *, day: date) -> DayView:
    """Owner/Admin: a day's money by person and state, and whether the day is accepted."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.MONEY_CHECK)
        start, end = _day_bounds(day)
        payments = list(session.scalars(select(Payment).where(Payment.created_at >= start, Payment.created_at < end)))
        states = states_of(session, payments)
        names = _names(session, (p.employee_id for p in payments))
        people: dict[uuid.UUID, PersonDay] = {}
        for p in payments:
            person = people.setdefault(p.employee_id, PersonDay(p.employee_id, names.get(p.employee_id, "")))
            person.states[states[p.id]] += p.applied_pesewas
            person.payments += 1
        handovers = list(
            session.scalars(
                select(MoneyHandover)
                .outerjoin(MoneyCheck, MoneyCheck.handover_id == MoneyHandover.id)
                .where(
                    ((MoneyHandover.handed_at >= start) & (MoneyHandover.handed_at < end))
                    | ((MoneyCheck.checked_at >= start) & (MoneyCheck.checked_at < end))
                )
                .order_by(MoneyHandover.handed_at)
            )
        )
        views = [_view(session, h) for h in handovers]
        for view in views:
            if view.check is not None and start <= view.check.checked_at < end:
                person = people.setdefault(
                    view.handover.employee_id, PersonDay(view.handover.employee_id, view.employee_name)
                )
                person.cash_difference_pesewas += view.check.cash_difference_pesewas or 0
                person.missing_pesewas += view.check.missing_pesewas
        accepted = bool(payments) and all(states[p.id] in (CHECKED, NOT_FOUND) for p in payments)
        accepted_at: datetime | None = None
        if accepted:
            ids = [p.id for p in payments]
            times = list(
                session.scalars(
                    select(MoneyCheck.checked_at)
                    .join(MoneyHandoverPayment, MoneyHandoverPayment.handover_id == MoneyCheck.handover_id)
                    .where(MoneyHandoverPayment.payment_id.in_(ids))
                )
            ) + list(session.scalars(select(MoneySelfCheck.checked_at).where(MoneySelfCheck.payment_id.in_(ids))))
            accepted_at = max(times) if times else None
        return DayView(
            day=day,
            people=sorted(people.values(), key=lambda p: p.name.lower()),
            handovers=views,
            accepted=accepted,
            accepted_at=accepted_at,
            payments=len(payments),
        )


def summary_states(session: Session, date_from: date, date_to: date) -> dict[str, int]:
    """Money of a period by state (reports, A3)."""
    start, _ = _day_bounds(date_from)
    _, end = _day_bounds(date_to)
    payments = list(session.scalars(select(Payment).where(Payment.created_at >= start, Payment.created_at < end)))
    totals = {CHECKED: 0, NOT_FOUND: 0, AWAITING_CHECK: 0, NOT_HANDED_OVER: 0}
    states = states_of(session, payments)
    for p in payments:
        totals[states[p.id]] += p.applied_pesewas
    return totals

