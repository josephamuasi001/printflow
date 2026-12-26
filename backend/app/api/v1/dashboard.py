"""The daily overview on the start page (UI revamp U2). Read-only.

| Route                  | Permission   |
|------------------------|--------------|
| GET /dashboard/today   | orders.view  |

Money, order totals and collected counts are only filled in for employees
whose permissions already show them elsewhere (see
backend/app/services/dashboard.py); the others get ``null``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.services import dashboard
from backend.app.services.payments import METHOD_LABELS

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


class TodayOrderOut(BaseModel):
    id: uuid.UUID
    order_number: str
    customer_name: str | None
    status: str
    source: str
    online: bool = False  # W-series
    is_urgent: bool
    total_pesewas: int | None
    created_at: datetime


class TodayActivityOut(BaseModel):
    order_id: uuid.UUID
    order_number: str
    event_type: str
    from_status: str | None
    to_status: str | None
    employee_name: str | None
    occurred_at: datetime


class TodayPaymentOut(BaseModel):
    order_id: uuid.UUID
    order_number: str
    applied_pesewas: int
    method_label: str
    occurred_at: datetime


class PrintedUnpaidOut(BaseModel):
    order_id: uuid.UUID
    order_number: str
    status: str
    first_printed_at: datetime
    total_pesewas: int | None
    paid_pesewas: int
    balance_pesewas: int | None


class PrintWatchWarningOut(BaseModel):
    watching: bool
    set_up: bool
    unexplained: int
    unexplained_pesewas: int
    outside_today: int
    problems_today: int


class MoneyCheckWarningOut(BaseModel):
    awaiting_handovers: int
    awaiting_pesewas: int
    people_holding: int
    held_pesewas: int
    oldest_at: datetime | None


class TodayOut(BaseModel):
    day: date
    orders_today: int
    status_counts: dict[str, int]
    collected_today: int | None
    revenue_pesewas: int | None
    revenue_blocks: list[int] | None
    block_hours: int
    payments_today: int | None
    recent_orders: list[TodayOrderOut]
    activity: list[TodayActivityOut]
    payments: list[TodayPaymentOut] | None
    # T4: printed but not fully paid (for people who take money; else null).
    printed_unpaid: list[PrintedUnpaidOut] | None = None
    # V4: prints made outside PrintFlow (print_watch.view; else null).
    print_watch: PrintWatchWarningOut | None = None
    # A3: money waiting for the admin's check (money.check; else null).
    money_check: MoneyCheckWarningOut | None = None


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


@router.get("/today", response_model=TodayOut)
def get_today(
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_VIEW),
) -> TodayOut:
    response.headers["Cache-Control"] = "no-store"
    with translate_service_errors():
        today = dashboard.today_overview(_database(request), auth)
    return TodayOut(
        day=today.day,
        orders_today=today.orders_today,
        status_counts=today.status_counts,
        collected_today=today.collected_today,
        revenue_pesewas=today.revenue_pesewas,
        revenue_blocks=today.revenue_blocks,
        block_hours=dashboard.BLOCK_HOURS,
        payments_today=today.payments_today,
        recent_orders=[
            TodayOrderOut(
                id=o.order_id,
                order_number=o.order_number,
                customer_name=o.customer_name,
                status=o.status,
                source=o.source,
                online=o.online,
                is_urgent=o.is_urgent,
                total_pesewas=o.total_pesewas,
                created_at=o.created_at,
            )
            for o in today.recent_orders
        ],
        activity=[TodayActivityOut(**a.__dict__) for a in today.activity],
        payments=None
        if today.payments is None
        else [
            TodayPaymentOut(
                order_id=p.order_id,
                order_number=p.order_number,
                applied_pesewas=p.applied_pesewas,
                method_label=METHOD_LABELS.get(p.method, p.method),
                occurred_at=p.occurred_at,
            )
            for p in today.payments
        ],
        printed_unpaid=None
        if today.printed_unpaid is None
        else [
            PrintedUnpaidOut(
                order_id=row.order_id,
                order_number=row.order_number,
                status=row.status,
                first_printed_at=row.first_printed_at,
                total_pesewas=row.total_pesewas,
                paid_pesewas=row.paid_pesewas,
                balance_pesewas=row.balance_pesewas,
            )
            for row in today.printed_unpaid
        ],
        print_watch=None if today.print_watch is None else PrintWatchWarningOut(**today.print_watch.__dict__),
        money_check=None if today.money_check is None else MoneyCheckWarningOut(**today.money_check.__dict__),
    )
