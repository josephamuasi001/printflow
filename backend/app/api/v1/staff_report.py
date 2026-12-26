"""The owner's staff report (T4): GET /reports/staff (reports.view)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel

from backend.app.api.v1.dashboard import PrintedUnpaidOut, _database
from backend.app.api.v1.documents import EmployeeRef
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.services import staff_report

router = APIRouter(tags=["costs and reports"])


class PersonOut(BaseModel):
    employee: EmployeeRef
    role: str
    print_jobs: int
    pages_sent: int
    printed_value_pesewas: int
    reprints: int
    reprint_pages: int
    payments: int
    cash_pesewas: int
    momo_pesewas: int
    other_pesewas: int
    taken_pesewas: int
    adjustments_added: int
    adjustments_voided: int
    orders_cancelled: int
    orders_rejected: int
    orders_deleted: int
    shifts_closed: int
    shift_difference_pesewas: int
    outside_prints: int = 0
    outside_value_pesewas: int = 0
    # A3: the admin money check.
    checked_pesewas: int = 0
    awaiting_pesewas: int = 0
    not_found_pesewas: int = 0
    handovers: int = 0
    shortfall_pesewas: int = 0
    momo_not_found_pesewas: int = 0


class ReprintOut(BaseModel):
    at: datetime
    employee: EmployeeRef
    order_id: uuid.UUID
    order_number: str
    pages: int
    reason: str


class MomoOut(BaseModel):
    at: datetime
    employee: EmployeeRef
    order_id: uuid.UUID
    order_number: str
    applied_pesewas: int
    transaction_id: str | None
    money_state: Literal["checked", "not_found", "awaiting_check", "not_handed_over"] = "checked"


class CalledOffOut(BaseModel):
    at: datetime
    employee: EmployeeRef
    order_id: uuid.UUID
    order_number: str
    what: str
    reason: str | None


class AdjustmentOut(BaseModel):
    at: datetime
    employee: EmployeeRef
    order_id: uuid.UUID
    order_number: str
    kind: str
    voided: bool
    reason: str


class ShiftOut(BaseModel):
    shift_id: uuid.UUID
    employee: EmployeeRef
    closed_by: EmployeeRef
    opened_at: datetime
    closed_at: datetime
    expected_pesewas: int
    counted_pesewas: int
    difference_pesewas: int
    note: str | None


class UnpaidOut(PrintedUnpaidOut):
    printed_by: EmployeeRef


class OutsidePrintOut(BaseModel):
    at: datetime
    print_id: uuid.UUID
    signed_in: EmployeeRef | None
    printer_name: str
    total_pages: int | None
    colour: str
    estimate_pesewas: int | None
    explanation: str | None


class StaffReportOut(BaseModel):
    date_from: date
    date_to: date
    people: list[PersonOut]
    reprints: list[ReprintOut]
    momo: list[MomoOut]
    called_off: list[CalledOffOut]
    adjustments: list[AdjustmentOut]
    shifts: list[ShiftOut]
    printed_unpaid: list[UnpaidOut]
    # V4: prints made outside PrintFlow (null without print_watch.view).
    outside_prints: list[OutsidePrintOut] | None = None


@router.get("/reports/staff", response_model=StaffReportOut)
def get_staff_report(
    request: Request,
    response: Response,
    date_from: date = Query(),
    date_to: date = Query(),
    auth: AuthContext = require(Permission.REPORTS_VIEW),
) -> StaffReportOut:
    response.headers["Cache-Control"] = "no-store"
    with translate_service_errors():
        report = staff_report.staff_report(_database(request), auth, date_from=date_from, date_to=date_to)

    def ref(employee_id: uuid.UUID) -> EmployeeRef:
        return EmployeeRef(id=employee_id, full_name=report.names.get(employee_id, ""))

    return StaffReportOut(
        date_from=report.date_from,
        date_to=report.date_to,
        people=[
            PersonOut(
                employee=ref(p.employee_id),
                role=p.role,
                print_jobs=p.print_jobs,
                pages_sent=p.pages_sent,
                printed_value_pesewas=p.printed_value_pesewas,
                reprints=p.reprints,
                reprint_pages=p.reprint_pages,
                payments=p.payments,
                cash_pesewas=p.cash_pesewas,
                momo_pesewas=p.momo_pesewas,
                other_pesewas=p.other_pesewas,
                taken_pesewas=p.taken_pesewas,
                adjustments_added=p.adjustments_added,
                adjustments_voided=p.adjustments_voided,
                orders_cancelled=p.orders_cancelled,
                orders_rejected=p.orders_rejected,
                orders_deleted=p.orders_deleted,
                shifts_closed=p.shifts_closed,
                shift_difference_pesewas=p.shift_difference_pesewas,
                outside_prints=p.outside_prints,
                outside_value_pesewas=p.outside_value_pesewas,
                checked_pesewas=p.checked_pesewas,
                awaiting_pesewas=p.awaiting_pesewas,
                not_found_pesewas=p.not_found_pesewas,
                handovers=p.handovers,
                shortfall_pesewas=p.shortfall_pesewas,
                momo_not_found_pesewas=p.momo_not_found_pesewas,
            )
            for p in report.people
        ],
        reprints=[
            ReprintOut(at=r.at, employee=ref(r.employee_id), order_id=r.order_id, order_number=r.order_number, pages=r.pages, reason=r.reason)
            for r in report.reprints
        ],
        momo=[
            MomoOut(
                at=m.at,
                employee=ref(m.employee_id),
                order_id=m.order_id,
                order_number=m.order_number,
                applied_pesewas=m.applied_pesewas,
                transaction_id=m.transaction_id,
                money_state=m.money_state,  # type: ignore[arg-type]
            )
            for m in report.momo
        ],
        called_off=[
            CalledOffOut(at=c.at, employee=ref(c.employee_id), order_id=c.order_id, order_number=c.order_number, what=c.what, reason=c.reason)
            for c in report.called_off
        ],
        adjustments=[
            AdjustmentOut(
                at=a.at,
                employee=ref(a.employee_id),
                order_id=a.order_id,
                order_number=a.order_number,
                kind=a.kind,
                voided=a.voided,
                reason=a.reason,
            )
            for a in report.adjustments
        ],
        shifts=[
            ShiftOut(
                shift_id=s.shift_id,
                employee=ref(s.employee_id),
                closed_by=ref(s.closed_by_employee_id),
                opened_at=s.opened_at,
                closed_at=s.closed_at,
                expected_pesewas=s.expected_pesewas,
                counted_pesewas=s.counted_pesewas,
                difference_pesewas=s.difference_pesewas,
                note=s.note,
            )
            for s in report.shifts
        ],
        printed_unpaid=[
            UnpaidOut(
                order_id=u.order_id,
                order_number=u.order_number,
                status=u.status,
                first_printed_at=u.first_printed_at,
                total_pesewas=u.total_pesewas,
                paid_pesewas=u.paid_pesewas,
                balance_pesewas=u.balance_pesewas,
                printed_by=ref(u.printed_by_employee_id),
            )
            for u in report.printed_unpaid
        ],
        outside_prints=None
        if report.outside_prints is None
        else [
            OutsidePrintOut(
                at=o.at,
                print_id=o.print_id,
                signed_in=None if o.signed_in_employee_id is None else ref(o.signed_in_employee_id),
                printer_name=o.printer_name,
                total_pages=o.total_pages,
                colour=o.colour,
                estimate_pesewas=o.estimate_pesewas,
                explanation=o.explanation,
            )
            for o in report.outside_prints
        ],
    )
