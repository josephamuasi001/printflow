"""Printer page-counter readings (T4).

| Method | Path                       | Access        |
|--------|----------------------------|---------------|
| GET    /printer-counters/latest    | printing.run  |
| POST   /printer-counters           | printing.run  |
| GET    /printer-counters           | reports.view  |
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from backend.app.api.v1.documents import EmployeeRef, _database, _no_store
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.services import printer_counters

router = APIRouter(prefix="/printer-counters", tags=["printer counters"])


class ReadingOut(BaseModel):
    id: uuid.UUID
    printer_name: str
    reading: int
    taken_at: datetime
    taken_by: EmployeeRef
    note: str | None = None
    previous_reading: int | None = None
    counter_went_up: int | None = None
    pages_sent: int | None = None
    # Counter rise minus pages PrintFlow sent; well above 0 = printed another way.
    unexplained: int | None = None


class ReadingListOut(BaseModel):
    readings: list[ReadingOut]


class RecordReadingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    printer_name: Annotated[str, Field(min_length=1, max_length=printer_counters.NAME_MAX)]
    reading: StrictInt
    note: Annotated[str, Field(max_length=printer_counters.NOTE_MAX)] | None = None


def reading_out(view: printer_counters.ReadingView) -> ReadingOut:
    row = view.reading
    return ReadingOut(
        id=row.id,
        printer_name=row.printer_name,
        reading=row.reading,
        taken_at=row.taken_at,
        taken_by=EmployeeRef(id=row.employee_id, full_name=view.employee_name),
        note=row.note,
        previous_reading=view.previous_reading,
        counter_went_up=view.counter_went_up,
        pages_sent=view.pages_sent,
        unexplained=view.unexplained,
    )


@router.get("/latest", response_model=ReadingListOut)
def latest_readings(
    request: Request, response: Response, auth: AuthContext = require(Permission.PRINTING_RUN)
) -> ReadingListOut:
    _no_store(response)
    with translate_service_errors():
        views = printer_counters.last_readings(_database(request), auth)
    return ReadingListOut(readings=[reading_out(view) for view in views])


@router.post("", response_model=ReadingOut, status_code=201)
def record_reading(
    body: RecordReadingBody, request: Request, response: Response, auth: AuthContext = require(Permission.PRINTING_RUN)
) -> ReadingOut:
    _no_store(response)
    with translate_service_errors():
        view = printer_counters.record_reading(
            _database(request), auth, printer_name=body.printer_name, reading=body.reading, note=body.note
        )
    return reading_out(view)


@router.get("", response_model=ReadingListOut)
def list_readings(
    request: Request,
    response: Response,
    printer: Annotated[str | None, Query(max_length=printer_counters.NAME_MAX)] = None,
    auth: AuthContext = require(Permission.REPORTS_VIEW),
) -> ReadingListOut:
    _no_store(response)
    with translate_service_errors():
        views = printer_counters.list_readings(_database(request), auth, printer_name=printer)
    return ReadingListOut(readings=[reading_out(view) for view in views])
