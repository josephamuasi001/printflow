"""The admin money check (A1).

| Method | Path                                   | Access           |
|--------|----------------------------------------|------------------|
| GET    /money/mine                            | money.hand_over  |
| POST   /money/handovers                       | money.hand_over (for someone else: money.check too) |
| GET    /money/overview                        | money.check      |
| GET    /money/days/{day}                      | money.check      |
| GET    /money/handovers/{handover_id}         | money.check      |
| POST   /money/handovers/{handover_id}/check   | money.check      |

The person handing over types no count. While their money waits, they see
their Mobile Money and bank payments, but not the cash expected in the
drawer (blind count, as with T4 shifts): only the Owner/Admin counts.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from backend.app.api.v1.documents import EmployeeRef, _database, _no_store
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.services import money_check
from backend.app.services.money import format_amount

router = APIRouter(prefix="/money", tags=["money check"])

State = Literal["checked", "not_found", "awaiting_check", "not_handed_over"]


def _signed(pesewas: int) -> str:
    return ("-" if pesewas < 0 else "") + format_amount(abs(pesewas))


class PaymentOut(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    order_number: str
    method: str
    applied_pesewas: int
    applied: str
    transaction_id: str | None
    recorded_at: datetime
    state: State
    found: bool | None = None  # MoMo / bank, after the check


class CheckOut(BaseModel):
    checked_at: datetime
    checked_by: EmployeeRef
    counted_cash_pesewas: int | None
    counted_cash: str | None
    cash_difference_pesewas: int | None
    cash_difference: str | None
    missing_pesewas: int
    missing: str
    shortfall_pesewas: int
    shortfall: str
    note: str | None


class HandoverOut(BaseModel):
    id: uuid.UUID
    employee: EmployeeRef
    handed_at: datetime
    handed_by: EmployeeRef
    has_cash_shift: bool
    cash_payments: int
    # Hidden (None) from the person while it waits for the check.
    opening_float_pesewas: int | None
    cash_pesewas: int | None
    expected_cash_pesewas: int | None
    expected_cash: str | None
    momo_pesewas: int
    bank_pesewas: int
    payments: list[PaymentOut]
    check: CheckOut | None


class PendingOut(BaseModel):
    has_cash_shift: bool
    cash_payments: int
    opening_float_pesewas: int | None
    cash_pesewas: int | None
    expected_cash_pesewas: int | None
    momo_pesewas: int
    bank_pesewas: int
    payments: list[PaymentOut]  # MoMo / bank (and, for the admin, cash too)
    oldest_at: datetime | None


class MineOut(BaseModel):
    pending: PendingOut
    waiting: list[HandoverOut]
    can_take_cash: bool
    # Owner/Admin: their own money is checked when recorded; they close their own shift.
    checks_own_money: bool


class PersonPendingOut(BaseModel):
    employee: EmployeeRef
    pending: PendingOut


class OverviewOut(BaseModel):
    not_handed_over: list[PersonPendingOut]
    not_handed_over_pesewas: int
    awaiting_check: list[HandoverOut]
    awaiting_pesewas: int


class PersonDayOut(BaseModel):
    employee: EmployeeRef
    payments: int
    checked_pesewas: int
    not_found_pesewas: int
    awaiting_check_pesewas: int
    not_handed_over_pesewas: int
    cash_difference_pesewas: int
    missing_pesewas: int


class DayOut(BaseModel):
    day: date
    payments: int
    accepted: bool
    accepted_at: datetime | None
    people: list[PersonDayOut]
    handovers: list[HandoverOut]


class HandOverBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Owner/Admin only: hand over for someone who left without doing it.
    employee_id: uuid.UUID | None = None


class FoundItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_id: uuid.UUID
    found: StrictBool


class CheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    counted_cash: Annotated[StrictStr, Field(min_length=1, max_length=12)] | None = None
    items: Annotated[list[FoundItem], Field(max_length=2000)] = []
    note: Annotated[str, Field(max_length=money_check.NOTE_MAX)] | None = None


def _payment(row: money_check.PaymentRow, found: dict[uuid.UUID, bool] | None = None) -> PaymentOut:
    p = row.payment
    return PaymentOut(
        id=p.id,
        order_id=p.order_id,
        order_number=row.order_number,
        method=p.method,
        applied_pesewas=p.applied_pesewas,
        applied=format_amount(p.applied_pesewas),
        transaction_id=p.transaction_id,
        recorded_at=p.created_at,
        state=row.state,  # type: ignore[arg-type]
        found=(found or {}).get(p.id),
    )


def _visible(rows: list[money_check.PaymentRow], blind: bool) -> list[PaymentOut]:
    return [_payment(r) for r in rows if not (blind and r.payment.method == money_check.CASH)]


def handover_out(view: money_check.HandoverView, *, blind: bool = False) -> HandoverOut:
    h = view.handover
    hide = blind and view.check is None
    c = view.check
    return HandoverOut(
        id=h.id,
        employee=EmployeeRef(id=h.employee_id, full_name=view.employee_name),
        handed_at=h.handed_at,
        handed_by=EmployeeRef(id=h.handed_by_employee_id, full_name=view.handed_by_name),
        has_cash_shift=h.cash_shift_id is not None,
        cash_payments=sum(1 for r in view.rows if r.payment.method == money_check.CASH),
        opening_float_pesewas=None if hide else h.opening_float_pesewas,
        cash_pesewas=None if hide else h.cash_pesewas,
        expected_cash_pesewas=None if hide else h.expected_cash_pesewas,
        expected_cash=None if hide else format_amount(h.expected_cash_pesewas),
        momo_pesewas=h.momo_pesewas,
        bank_pesewas=h.bank_pesewas,
        payments=[_payment(r, view.found) for r in view.rows if not (hide and r.payment.method == money_check.CASH)],
        check=CheckOut(
            checked_at=c.checked_at,
            checked_by=EmployeeRef(id=c.checked_by_employee_id, full_name=view.checked_by_name),
            counted_cash_pesewas=c.counted_cash_pesewas,
            counted_cash=format_amount(c.counted_cash_pesewas) if c.counted_cash_pesewas is not None else None,
            cash_difference_pesewas=c.cash_difference_pesewas,
            cash_difference=_signed(c.cash_difference_pesewas) if c.cash_difference_pesewas is not None else None,
            missing_pesewas=c.missing_pesewas,
            missing=format_amount(c.missing_pesewas),
            shortfall_pesewas=view.shortfall_pesewas,
            shortfall=format_amount(view.shortfall_pesewas),
            note=c.note,
        )
        if c is not None
        else None,
    )


def pending_out(pending: money_check.Pending, *, blind: bool = False) -> PendingOut:
    t = pending.totals
    return PendingOut(
        has_cash_shift=pending.shift is not None,
        cash_payments=sum(1 for r in pending.rows if r.payment.method == money_check.CASH),
        opening_float_pesewas=None if blind or pending.shift is None else pending.shift.opening_float_pesewas,
        cash_pesewas=None if blind else t.cash_pesewas,
        expected_cash_pesewas=None if blind else pending.expected_cash_pesewas,
        momo_pesewas=t.momo_pesewas,
        bank_pesewas=t.bank_pesewas,
        payments=_visible(pending.rows, blind),
        oldest_at=pending.oldest_at,
    )


def _blind(auth: AuthContext) -> bool:
    return Permission.MONEY_CHECK not in auth.permissions


@router.get("/mine", response_model=MineOut)
def mine(request: Request, response: Response, auth: AuthContext = require(Permission.MONEY_HAND_OVER)) -> MineOut:
    _no_store(response)
    blind = _blind(auth)
    with translate_service_errors():
        view = money_check.my_money(_database(request), auth)
    return MineOut(
        pending=pending_out(view.pending, blind=blind),
        waiting=[handover_out(h, blind=blind) for h in view.waiting],
        can_take_cash=view.can_take_cash,
        checks_own_money=not blind,
    )


@router.post("/handovers", response_model=HandoverOut, status_code=201)
def hand_over(
    body: HandOverBody, request: Request, response: Response, auth: AuthContext = require(Permission.MONEY_HAND_OVER)
) -> HandoverOut:
    _no_store(response)
    with translate_service_errors():
        view = money_check.hand_over(_database(request), auth, employee_id=body.employee_id)
    return handover_out(view, blind=_blind(auth))


@router.get("/overview", response_model=OverviewOut)
def overview(request: Request, response: Response, auth: AuthContext = require(Permission.MONEY_CHECK)) -> OverviewOut:
    _no_store(response)
    with translate_service_errors():
        view = money_check.overview(_database(request), auth)
    return OverviewOut(
        not_handed_over=[
            PersonPendingOut(employee=EmployeeRef(id=p.employee_id, full_name=p.name), pending=pending_out(p.pending))
            for p in view.not_handed_over
        ],
        not_handed_over_pesewas=view.not_handed_over_pesewas,
        awaiting_check=[handover_out(h) for h in view.awaiting_check],
        awaiting_pesewas=view.awaiting_pesewas,
    )


@router.get("/days/{day}", response_model=DayOut)
def get_day(request: Request, response: Response, day: date, auth: AuthContext = require(Permission.MONEY_CHECK)) -> DayOut:
    _no_store(response)
    with translate_service_errors():
        view = money_check.day_view(_database(request), auth, day=day)
    return DayOut(
        day=view.day,
        payments=view.payments,
        accepted=view.accepted,
        accepted_at=view.accepted_at,
        people=[
            PersonDayOut(
                employee=EmployeeRef(id=p.employee_id, full_name=p.name),
                payments=p.payments,
                checked_pesewas=p.states[money_check.CHECKED],
                not_found_pesewas=p.states[money_check.NOT_FOUND],
                awaiting_check_pesewas=p.states[money_check.AWAITING_CHECK],
                not_handed_over_pesewas=p.states[money_check.NOT_HANDED_OVER],
                cash_difference_pesewas=p.cash_difference_pesewas,
                missing_pesewas=p.missing_pesewas,
            )
            for p in view.people
        ],
        handovers=[handover_out(h) for h in view.handovers],
    )


@router.get("/handovers/{handover_id}", response_model=HandoverOut)
def get_handover(
    handover_id: Annotated[uuid.UUID, Path_()],
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.MONEY_CHECK),
) -> HandoverOut:
    _no_store(response)
    with translate_service_errors():
        view = money_check.get_handover(_database(request), auth, handover_id)
    return handover_out(view)


@router.post("/handovers/{handover_id}/check", response_model=HandoverOut)
def check(
    handover_id: Annotated[uuid.UUID, Path_()],
    body: CheckBody,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.MONEY_CHECK),
) -> HandoverOut:
    _no_store(response)
    found: dict[uuid.UUID, bool] = {}
    for item in body.items:
        if item.payment_id in found:
            raise ApiError(422, "Each payment can be marked once.", code="duplicate_payment")
        found[item.payment_id] = item.found
    with translate_service_errors():
        view = money_check.check(
            _database(request), auth, handover_id, counted_cash=body.counted_cash, found=found, note=body.note
        )
    return handover_out(view)
