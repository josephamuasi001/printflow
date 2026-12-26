"""The owner's staff report (T4): who printed, took money and called off what.

For a period (usually one day), per person:

- print jobs sent, pages sent (pages x copies), the value of what was
  printed (each line's price recorded at its first print) and the free
  reprints, with their reasons;
- money taken, by method (MoMo with its transaction IDs);
- discounts or surcharges added and voided (Owner/Admin only since T1);
- orders cancelled, rejected (portal) and deleted;
- their cash shifts closed in the period and the drawer differences;
- (V4, with print_watch.view) prints made outside PrintFlow while they were
  the one signed in to PrintFlow, and their estimated value. Being signed
  in is not proof they printed: it says whose PrintFlow was open.

And for the whole shop, as it is now: orders that were printed but are not
fully paid.

Everything is read from records that cannot be changed or deleted (print
attempts, payments, shifts, order events), so the report cannot be
cleaned up afterwards. Customer names and phones are not in it.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.cash_shift import CashShift
from backend.app.models.employee import Employee
from backend.app.models.money_check import MoneyCheck, MoneyHandover
from backend.app.models.order import CANCELLED, Order
from backend.app.models.order_adjustment import OrderAdjustment
from backend.app.models.order_event import OrderEvent
from backend.app.models.payment import Payment
from backend.app.models.print_attempt import ORDER_PRINT, REPRINT, PrintAttempt
from backend.app.services import money_check
from backend.app.services import orders as order_service
from backend.app.services.print_watch import review as watch_review
from backend.app.services.reports import ReportInputError

MAX_DAYS = 366
NOT_PRINTED = ("cancelled", "failed")
CASH, MOMO = "cash", "mobile_money"


@dataclass
class PersonTotals:
    employee_id: uuid.UUID
    name: str
    role: str
    print_jobs: int = 0
    pages_sent: int = 0
    printed_value_pesewas: int = 0
    reprints: int = 0
    reprint_pages: int = 0
    payments: int = 0
    cash_pesewas: int = 0
    momo_pesewas: int = 0
    other_pesewas: int = 0
    adjustments_added: int = 0
    adjustments_voided: int = 0
    orders_cancelled: int = 0
    orders_rejected: int = 0
    orders_deleted: int = 0
    shifts_closed: int = 0
    shift_difference_pesewas: int = 0
    outside_prints: int = 0
    outside_value_pesewas: int = 0
    # A3, the admin money check: the money they took in the period, by state.
    checked_pesewas: int = 0
    awaiting_pesewas: int = 0  # handed over and not checked yet, or not handed over
    not_found_pesewas: int = 0
    # Hand-overs made, and what the admin's checks in the period found short.
    handovers: int = 0
    shortfall_pesewas: int = 0  # cash short plus MoMo / bank not found
    momo_not_found_pesewas: int = 0

    @property
    def taken_pesewas(self) -> int:
        return self.cash_pesewas + self.momo_pesewas + self.other_pesewas

    @property
    def active(self) -> bool:
        return any(
            (
                self.print_jobs,
                self.payments,
                self.adjustments_added,
                self.adjustments_voided,
                self.orders_cancelled,
                self.orders_rejected,
                self.orders_deleted,
                self.shifts_closed,
                self.outside_prints,
                self.handovers,
            )
        )


@dataclass(frozen=True)
class ReprintRow:
    at: datetime
    employee_id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    pages: int
    reason: str


@dataclass(frozen=True)
class MomoRow:
    at: datetime
    employee_id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    applied_pesewas: int
    transaction_id: str | None
    money_state: str = money_check.CHECKED  # A3: found by the admin, or not (yet)


@dataclass(frozen=True)
class CalledOffRow:
    at: datetime
    employee_id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    what: str  # cancelled | rejected | deleted
    reason: str | None


@dataclass(frozen=True)
class AdjustmentRow:
    at: datetime
    employee_id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    kind: str
    voided: bool  # this row is the void (at = when voided, by whom)
    reason: str


@dataclass(frozen=True)
class ShiftRow:
    shift_id: uuid.UUID
    employee_id: uuid.UUID
    opened_at: datetime
    closed_at: datetime
    closed_by_employee_id: uuid.UUID
    expected_pesewas: int
    counted_pesewas: int
    difference_pesewas: int
    note: str | None


@dataclass(frozen=True)
class UnpaidRow:
    order_id: uuid.UUID
    order_number: str
    status: str
    first_printed_at: datetime
    printed_by_employee_id: uuid.UUID
    total_pesewas: int | None
    paid_pesewas: int

    @property
    def balance_pesewas(self) -> int | None:
        return None if self.total_pesewas is None else self.total_pesewas - self.paid_pesewas


@dataclass(frozen=True)
class OutsideRow:
    at: datetime
    print_id: uuid.UUID
    signed_in_employee_id: uuid.UUID | None
    printer_name: str
    total_pages: int | None
    colour: str
    estimate_pesewas: int | None
    explanation: str | None  # the reason, or None: not explained yet


@dataclass
class StaffReport:
    date_from: date
    date_to: date
    people: list[PersonTotals]
    names: dict[uuid.UUID, str]
    reprints: list[ReprintRow] = field(default_factory=list)
    momo: list[MomoRow] = field(default_factory=list)
    called_off: list[CalledOffRow] = field(default_factory=list)
    adjustments: list[AdjustmentRow] = field(default_factory=list)
    shifts: list[ShiftRow] = field(default_factory=list)
    printed_unpaid: list[UnpaidRow] = field(default_factory=list)
    # None: the reader may not see the print watch.
    outside_prints: list[OutsideRow] | None = None


def _in_range(column, date_from: date, date_to: date):  # noqa: ANN001, ANN202
    day = func.substr(column, 1, 10)
    return (day >= date_from.isoformat()) & (day <= date_to.isoformat())


def _numbers(session: Session, order_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not order_ids:
        return {}
    rows = session.execute(select(Order.id, Order.order_number).where(Order.id.in_(order_ids))).all()
    return {order_id: number for order_id, number in rows}


def _rejected(details: str | None) -> bool:
    try:
        return bool(details) and json.loads(details).get("rejected") is True
    except (ValueError, AttributeError):
        return False


def printed_unpaid(session: Session) -> list[UnpaidRow]:
    """Orders sent to a printer that are not cancelled, deleted or fully paid."""
    first_print = (
        select(
            PrintAttempt.order_id.label("order_id"),
            func.min(PrintAttempt.submitted_at).label("first_at"),
        )
        .where(PrintAttempt.submitted_at.is_not(None))
        .group_by(PrintAttempt.order_id)
        .subquery()
    )
    paid = (
        select(Payment.order_id.label("order_id"), func.sum(Payment.applied_pesewas).label("paid"))
        .group_by(Payment.order_id)
        .subquery()
    )
    rows = session.execute(
        select(Order, first_print.c.first_at, func.coalesce(paid.c.paid, 0))
        .join(first_print, first_print.c.order_id == Order.id)
        .outerjoin(paid, paid.c.order_id == Order.id)
        .where(Order.deleted_at.is_(None), Order.status != CANCELLED)
        .where((Order.total_pesewas.is_(None)) | (func.coalesce(paid.c.paid, 0) < Order.total_pesewas))
        .order_by(first_print.c.first_at)
    ).all()
    result: list[UnpaidRow] = []
    for order, first_at, paid_pesewas in rows:
        printer_id = session.scalar(
            select(PrintAttempt.employee_id)
            .where(PrintAttempt.order_id == order.id, PrintAttempt.submitted_at.is_not(None))
            .order_by(PrintAttempt.submitted_at)
            .limit(1)
        )
        result.append(
            UnpaidRow(
                order_id=order.id,
                order_number=order.order_number,
                status=order.status,
                first_printed_at=first_at,
                printed_by_employee_id=printer_id,
                total_pesewas=order.total_pesewas,
                paid_pesewas=int(paid_pesewas),
            )
        )
    return result


def staff_report(database: Database, actor: AuthContext, *, date_from: date, date_to: date) -> StaffReport:
    if date_from > date_to:
        raise ReportInputError("The start date must be on or before the end date.")
    if (date_to - date_from).days >= MAX_DAYS:
        raise ReportInputError(f"Choose at most {MAX_DAYS} days.")
    with database.read() as session:
        _, permissions = order_service._fresh_actor(session, actor, Permission.REPORTS_VIEW)
        employees = list(session.scalars(select(Employee)))
        names = {e.id: e.full_name for e in employees}
        people = {e.id: PersonTotals(employee_id=e.id, name=e.full_name, role=e.role) for e in employees}

        def person(employee_id: uuid.UUID | None) -> PersonTotals | None:
            return people.get(employee_id) if employee_id is not None else None

        report = StaffReport(date_from=date_from, date_to=date_to, people=[], names=names)
        order_ids: set[uuid.UUID] = set()

        # Prints sent (the time they left PrintFlow).
        attempts = session.scalars(
            select(PrintAttempt)
            .where(PrintAttempt.submitted_at.is_not(None), _in_range(PrintAttempt.submitted_at, date_from, date_to))
            .where(PrintAttempt.outcome.not_in(NOT_PRINTED))
            .order_by(PrintAttempt.submitted_at)
        ).all()
        reprint_attempts = []
        for attempt in attempts:
            who = person(attempt.employee_id)
            pages = (attempt.pages or 0) * (attempt.copies or 1)
            if who is not None:
                who.print_jobs += 1
                who.pages_sent += pages
                if attempt.print_kind == ORDER_PRINT:
                    who.printed_value_pesewas += attempt.line_value_pesewas or 0
                elif attempt.print_kind == REPRINT:
                    who.reprints += 1
                    who.reprint_pages += pages
            if attempt.print_kind == REPRINT:
                reprint_attempts.append((attempt, pages))
                order_ids.add(attempt.order_id)

        payments = session.scalars(
            select(Payment).where(_in_range(Payment.created_at, date_from, date_to)).order_by(Payment.created_at)
        ).all()
        for payment in payments:
            who = person(payment.employee_id)
            if who is not None:
                who.payments += 1
                if payment.method == CASH:
                    who.cash_pesewas += payment.applied_pesewas
                elif payment.method == MOMO:
                    who.momo_pesewas += payment.applied_pesewas
                else:
                    who.other_pesewas += payment.applied_pesewas
            if payment.method == MOMO:
                order_ids.add(payment.order_id)
        states = money_check.states_of(session, payments)
        for payment in payments:
            if (who := person(payment.employee_id)) is not None:
                state = states[payment.id]
                if state == money_check.CHECKED:
                    who.checked_pesewas += payment.applied_pesewas
                elif state == money_check.NOT_FOUND:
                    who.not_found_pesewas += payment.applied_pesewas
                else:
                    who.awaiting_pesewas += payment.applied_pesewas
        for handover in session.scalars(select(MoneyHandover).where(_in_range(MoneyHandover.handed_at, date_from, date_to))):
            if (who := person(handover.employee_id)) is not None:
                who.handovers += 1
        checks = session.execute(
            select(MoneyCheck, MoneyHandover.employee_id)
            .join(MoneyHandover, MoneyHandover.id == MoneyCheck.handover_id)
            .where(_in_range(MoneyCheck.checked_at, date_from, date_to))
        ).all()
        for check, employee_id in checks:
            if (who := person(employee_id)) is not None:
                who.shortfall_pesewas += -min(check.cash_difference_pesewas or 0, 0) + check.missing_pesewas
                who.momo_not_found_pesewas += check.missing_pesewas

        added = session.scalars(
            select(OrderAdjustment).where(_in_range(OrderAdjustment.created_at, date_from, date_to))
        ).all()
        voided = session.scalars(
            select(OrderAdjustment).where(
                OrderAdjustment.voided_at.is_not(None), _in_range(OrderAdjustment.voided_at, date_from, date_to)
            )
        ).all()
        for row in added:
            if (who := person(row.employee_id)) is not None:
                who.adjustments_added += 1
            order_ids.add(row.order_id)
        for row in voided:
            if (who := person(row.voided_by_employee_id)) is not None:
                who.adjustments_voided += 1
            order_ids.add(row.order_id)

        cancels = session.scalars(
            select(OrderEvent)
            .where(OrderEvent.event_type == "cancelled", _in_range(OrderEvent.occurred_at, date_from, date_to))
            .order_by(OrderEvent.occurred_at)
        ).all()
        deletions = session.scalars(
            select(Order).where(Order.deleted_at.is_not(None), _in_range(Order.deleted_at, date_from, date_to))
        ).all()
        for event in cancels:
            rejected = _rejected(event.details)
            if (who := person(event.employee_id)) is not None:
                if rejected:
                    who.orders_rejected += 1
                else:
                    who.orders_cancelled += 1
            order_ids.add(event.order_id)

        shifts = session.scalars(
            select(CashShift)
            .where(CashShift.closed_at.is_not(None), _in_range(CashShift.closed_at, date_from, date_to))
            .order_by(CashShift.closed_at)
        ).all()
        for shift in shifts:
            if (who := person(shift.employee_id)) is not None:
                who.shifts_closed += 1
                who.shift_difference_pesewas += shift.difference_pesewas or 0

        numbers = _numbers(session, order_ids)
        for order in deletions:
            numbers[order.id] = order.order_number
            if (who := person(order.deleted_by_employee_id)) is not None:
                who.orders_deleted += 1

        report.reprints = [
            ReprintRow(
                at=attempt.submitted_at,
                employee_id=attempt.employee_id,
                order_id=attempt.order_id,
                order_number=numbers.get(attempt.order_id, ""),
                pages=pages,
                reason=attempt.reprint_reason or "",
            )
            for attempt, pages in reprint_attempts
        ]
        report.momo = [
            MomoRow(
                at=payment.created_at,
                employee_id=payment.employee_id,
                order_id=payment.order_id,
                order_number=numbers.get(payment.order_id, ""),
                applied_pesewas=payment.applied_pesewas,
                transaction_id=payment.transaction_id,
                money_state=states[payment.id],
            )
            for payment in payments
            if payment.method == MOMO
        ]
        called_off = [
            CalledOffRow(
                at=event.occurred_at,
                employee_id=event.employee_id,
                order_id=event.order_id,
                order_number=numbers.get(event.order_id, ""),
                what="rejected" if _rejected(event.details) else "cancelled",
                reason=event.reason,
            )
            for event in cancels
            if event.employee_id is not None
        ] + [
            CalledOffRow(
                at=order.deleted_at,
                employee_id=order.deleted_by_employee_id,
                order_id=order.id,
                order_number=order.order_number,
                what="deleted",
                reason=order.delete_reason,
            )
            for order in deletions
        ]
        report.called_off = sorted(called_off, key=lambda row: row.at)
        adjustment_rows = [
            AdjustmentRow(row.created_at, row.employee_id, row.order_id, numbers.get(row.order_id, ""), row.kind, False, row.reason)
            for row in added
        ] + [
            AdjustmentRow(
                row.voided_at,
                row.voided_by_employee_id,
                row.order_id,
                numbers.get(row.order_id, ""),
                row.kind,
                True,
                row.void_reason or "",
            )
            for row in voided
        ]
        report.adjustments = sorted(adjustment_rows, key=lambda row: row.at)
        report.shifts = [
            ShiftRow(
                shift_id=shift.id,
                employee_id=shift.employee_id,
                opened_at=shift.opened_at,
                closed_at=shift.closed_at,
                closed_by_employee_id=shift.closed_by_employee_id,
                expected_pesewas=shift.expected_pesewas or 0,
                counted_pesewas=shift.counted_pesewas or 0,
                difference_pesewas=shift.difference_pesewas or 0,
                note=shift.close_note,
            )
            for shift in shifts
        ]
        report.printed_unpaid = printed_unpaid(session)
        if Permission.PRINT_WATCH_VIEW in permissions:
            report.outside_prints = []
            for item in watch_review.outside_between(session, date_from, date_to):
                row = item.row
                if (who := person(row.signed_in_employee_id)) is not None:
                    who.outside_prints += 1
                    who.outside_value_pesewas += row.estimate_pesewas or 0
                report.outside_prints.append(
                    OutsideRow(
                        at=item.printed_at,
                        print_id=row.id,
                        signed_in_employee_id=row.signed_in_employee_id,
                        printer_name=row.printer_name,
                        total_pages=item.total_pages,
                        colour=row.colour,
                        estimate_pesewas=row.estimate_pesewas,
                        explanation=item.explanation.reason if item.explanation else None,
                    )
                )
        report.people = sorted((p for p in people.values() if p.active), key=lambda p: p.name.lower())
        return report
