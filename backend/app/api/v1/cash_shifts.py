"""Cash shifts: start by counting the drawer, close by counting it again (T4).

| Method | Path                         | Access          |
|--------|------------------------------|-----------------|
| GET    /cash-shifts/current          | payments.record |
| POST   /cash-shifts                  | payments.record |
| POST   /cash-shifts/{id}/close       | payments.record (A1: only an Owner/Admin, own shift; staff hand over at /money) |
| GET    /cash-shifts                  | reports.view    |
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from backend.app.api.v1.documents import EmployeeRef, _database, _no_store
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.services import cash_shifts
from backend.app.services.money import format_amount

router = APIRouter(prefix="/cash-shifts", tags=["cash shifts"])


class ShiftOut(BaseModel):
    id: uuid.UUID
    employee: EmployeeRef
    opened_at: datetime
    opening_float_pesewas: int
    opening_float: str
    # Blind count: while the shift is open, only the Owner/Admin sees how much
    # cash is expected; the person counting sees it after they have counted.
    cash_taken_pesewas: int | None
    cash_taken: str | None
    cash_payments: int
    # While open: float + cash taken so far. Closed: as worked out at the close.
    expected_pesewas: int | None
    expected: str | None
    closed_at: datetime | None = None
    closed_by: EmployeeRef | None = None
    counted_pesewas: int | None = None
    counted: str | None = None
    difference_pesewas: int | None = None
    difference: str | None = None
    close_note: str | None = None


class CurrentShiftOut(BaseModel):
    shift: ShiftOut | None


class ShiftListOut(BaseModel):
    shifts: list[ShiftOut]


class StartShiftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opening_float: Annotated[StrictStr, Field(min_length=1, max_length=12)]


class CloseShiftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    counted: Annotated[StrictStr, Field(min_length=1, max_length=12)]
    note: Annotated[str, Field(max_length=cash_shifts.NOTE_MAX)] | None = None


def _signed(pesewas: int) -> str:
    return ("-" if pesewas < 0 else "") + format_amount(abs(pesewas))


def _blind(auth: AuthContext) -> bool:
    return Permission.REPORTS_VIEW not in auth.permissions


def shift_out(view: cash_shifts.ShiftView, *, blind: bool = False) -> ShiftOut:
    shift = view.shift
    expected = shift.expected_pesewas if shift.expected_pesewas is not None else view.expected_now_pesewas
    hidden = blind and shift.is_open
    return ShiftOut(
        id=shift.id,
        employee=EmployeeRef(id=shift.employee_id, full_name=view.employee_name),
        opened_at=shift.opened_at,
        opening_float_pesewas=shift.opening_float_pesewas,
        opening_float=format_amount(shift.opening_float_pesewas),
        cash_taken_pesewas=None if hidden else view.cash_taken_pesewas,
        cash_taken=None if hidden else format_amount(view.cash_taken_pesewas),
        cash_payments=view.payments,
        expected_pesewas=None if hidden else expected,
        expected=None if hidden else format_amount(expected),
        closed_at=shift.closed_at,
        closed_by=EmployeeRef(id=shift.closed_by_employee_id, full_name=view.closed_by_name)
        if shift.closed_by_employee_id
        else None,
        counted_pesewas=shift.counted_pesewas,
        counted=format_amount(shift.counted_pesewas) if shift.counted_pesewas is not None else None,
        difference_pesewas=shift.difference_pesewas,
        difference=_signed(shift.difference_pesewas) if shift.difference_pesewas is not None else None,
        close_note=shift.close_note,
    )


@router.get("/current", response_model=CurrentShiftOut)
def current_shift(
    request: Request, response: Response, auth: AuthContext = require(Permission.PAYMENTS_RECORD)
) -> CurrentShiftOut:
    _no_store(response)
    with translate_service_errors():
        view = cash_shifts.current_shift(_database(request), auth)
    return CurrentShiftOut(shift=shift_out(view, blind=_blind(auth)) if view else None)


@router.post("", response_model=ShiftOut, status_code=201)
def start_shift(
    body: StartShiftBody, request: Request, response: Response, auth: AuthContext = require(Permission.PAYMENTS_RECORD)
) -> ShiftOut:
    _no_store(response)
    with translate_service_errors():
        view = cash_shifts.start_shift(_database(request), auth, opening_float=body.opening_float)
    return shift_out(view, blind=_blind(auth))


@router.post("/{shift_id}/close", response_model=ShiftOut)
def close_shift(
    shift_id: Annotated[uuid.UUID, Path_()],
    body: CloseShiftBody,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PAYMENTS_RECORD),
) -> ShiftOut:
    _no_store(response)
    with translate_service_errors():
        view = cash_shifts.close_shift(_database(request), auth, shift_id, counted=body.counted, note=body.note)
    return shift_out(view)


@router.get("", response_model=ShiftListOut)
def list_shifts(
    request: Request,
    response: Response,
    open_only: Annotated[bool, Query()] = False,
    auth: AuthContext = require(Permission.REPORTS_VIEW),
) -> ShiftListOut:
    _no_store(response)
    with translate_service_errors():
        views = cash_shifts.list_shifts(_database(request), auth, open_only=open_only)
    return ShiftListOut(shifts=[shift_out(view) for view in views])
