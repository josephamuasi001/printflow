"""The print watch, for the Owner/Admin (V4).

| Method | Path                                         | Access               |
|--------|----------------------------------------------|----------------------|
| GET    /print-watch/summary                         | print_watch.view     |
| GET    /print-watch/days/{day}                      | print_watch.view     |
| POST   /print-watch/prints/{print_id}/explanation   | print_watch.explain  |
| POST   /print-watch/check-now                       | print_watch.view     |

``check-now`` runs the watch's guard at once (after the one-time Windows
setup, so its result is recorded without waiting a minute). The setup itself
runs from the desktop app, behind Windows' administrator prompt; no route
changes Windows.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.documents import EmployeeRef, _database, _no_store
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.services.print_watch import review

router = APIRouter(prefix="/print-watch", tags=["print watch"])


class StatusOut(BaseModel):
    watching: bool
    last_seen_at: datetime | None
    stopped_normally: bool | None
    set_up_at: datetime | None
    windows_log_on: bool | None
    kept_printers: list[str]


class DaySummaryOut(BaseModel):
    day: date
    outside: int
    unexplained: int
    unexplained_pesewas: int
    problems: int


class SummaryOut(BaseModel):
    status: StatusOut
    unexplained: int
    unexplained_pesewas: int
    problems_7_days: int
    days: list[DaySummaryOut]


class ExplanationOut(BaseModel):
    reason: str
    reason_label: str
    order_id: uuid.UUID | None
    order_number: str | None
    note: str | None
    explained_by: EmployeeRef
    explained_at: datetime


class OutsidePrintOut(BaseModel):
    id: uuid.UUID
    printed_at: datetime
    recorded_at: datetime
    source: str
    outcome: str
    document_name: str | None
    printer_name: str
    windows_user: str | None
    machine: str | None
    pages: int | None
    copies: int | None
    total_pages: int | None
    sides: str | None
    paper: str | None
    colour: str
    colour_pages: int | None
    colour_source: str
    signed_in: EmployeeRef | None
    estimate_pesewas: int | None
    estimate_note: str | None
    explanation: ExplanationOut | None


class TotalsOut(BaseModel):
    outside: int
    cancelled: int
    pages: int
    estimate_pesewas: int
    not_priced: int
    explained: int
    unexplained: int
    unexplained_pesewas: int
    printflow: int


class EventOut(BaseModel):
    id: uuid.UUID
    at: datetime
    kind: str
    problem: bool
    printer_name: str | None
    started_at: datetime | None
    ended_at: datetime | None
    detail: str | None


class DayOut(BaseModel):
    day: date
    prints: list[OutsidePrintOut]
    totals: TotalsOut
    events: list[EventOut]


class ExplainBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Literal["shop_use", "test_page", "order", "other"]
    order_number: Annotated[str, Field(max_length=40)] | None = None
    note: Annotated[str, Field(max_length=review.NOTE_MAX * 2)] | None = None


class CheckNowOut(BaseModel):
    checked: bool  # false: the print watch is not running in this PrintFlow
    status: StatusOut


def status_out(status: review.WatchStatus) -> StatusOut:
    return StatusOut(**status.__dict__)


def print_out(item: review.PrintRow) -> OutsidePrintOut:
    row = item.row
    e = item.explanation
    return OutsidePrintOut(
        id=row.id,
        printed_at=item.printed_at,
        recorded_at=row.recorded_at,
        source=row.source,
        outcome=row.outcome,
        document_name=row.document_name,
        printer_name=row.printer_name,
        windows_user=row.windows_user,
        machine=row.machine,
        pages=row.pages,
        copies=row.copies,
        total_pages=item.total_pages,
        sides=row.sides,
        paper=row.paper,
        colour=row.colour,
        colour_pages=row.colour_pages,
        colour_source=row.colour_source,
        signed_in=None
        if row.signed_in_employee_id is None
        else EmployeeRef(id=row.signed_in_employee_id, full_name=item.signed_in_name),
        estimate_pesewas=row.estimate_pesewas,
        estimate_note=row.estimate_note,
        explanation=None
        if e is None
        else ExplanationOut(
            reason=e.reason,
            reason_label=review.REASON_LABELS.get(e.reason, e.reason),
            order_id=e.order_id,
            order_number=e.order_number,
            note=e.note,
            explained_by=EmployeeRef(id=e.by_employee_id, full_name=e.by_name),
            explained_at=e.at,
        ),
    )


@router.get("/summary", response_model=SummaryOut)
def get_summary(request: Request, response: Response, auth: AuthContext = require(Permission.PRINT_WATCH_VIEW)) -> SummaryOut:
    _no_store(response)
    with translate_service_errors():
        result = review.summary(_database(request), auth)
    return SummaryOut(
        status=status_out(result.status),
        unexplained=result.unexplained,
        unexplained_pesewas=result.unexplained_pesewas,
        problems_7_days=result.problems_7_days,
        days=[DaySummaryOut(**d.__dict__) for d in result.days],
    )


@router.get("/days/{day}", response_model=DayOut)
def get_day(
    request: Request, response: Response, day: date, auth: AuthContext = require(Permission.PRINT_WATCH_VIEW)
) -> DayOut:
    _no_store(response)
    with translate_service_errors():
        view = review.day_view(_database(request), auth, day=day)
    return DayOut(
        day=view.day,
        prints=[print_out(item) for item in view.prints],
        totals=TotalsOut(**view.totals.__dict__),
        events=[
            EventOut(
                id=e.id,
                at=e.at,
                kind=e.kind,
                problem=e.kind in review.PROBLEMS,
                printer_name=e.printer_name,
                started_at=e.started_at,
                ended_at=e.ended_at,
                detail=e.detail,
            )
            for e in view.events
        ],
    )


@router.post("/prints/{print_id}/explanation", response_model=OutsidePrintOut)
def explain_print(
    request: Request,
    response: Response,
    print_id: uuid.UUID,
    body: ExplainBody,
    auth: AuthContext = require(Permission.PRINT_WATCH_EXPLAIN),
) -> OutsidePrintOut:
    _no_store(response)
    with translate_service_errors():
        item = review.explain(
            _database(request), auth, print_id, reason=body.reason, order_number=body.order_number, note=body.note
        )
    return print_out(item)


@router.post("/check-now", response_model=CheckNowOut)
def check_now(request: Request, response: Response, auth: AuthContext = require(Permission.PRINT_WATCH_VIEW)) -> CheckNowOut:
    _no_store(response)
    database = _database(request)
    with translate_service_errors():
        review.status(database, auth)  # checks the permission against the database first
        guard = getattr(request.app.state, "print_watch_guard", None)
        checked = guard is not None
        if guard is not None:
            guard.check_now()
        status = review.status(database, auth)
    return CheckNowOut(checked=checked, status=status_out(status))
