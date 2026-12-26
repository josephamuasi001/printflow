"""Private cost-list management and Owner/Admin reports (Phase 10)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.services import costs, money, reports
from backend.app.services.payments import METHOD_LABELS
from backend.app.services.pricing import engine

router = APIRouter(tags=["costs and reports"])

ShortText = Annotated[str, Field(max_length=1000)]
NumberText = Annotated[str, Field(max_length=30)]
KeyText = Annotated[str, Field(max_length=100)]


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftRequest(_Request):
    note: ShortText | None = None


class RateIn(_Request):
    component: KeyText
    selector: Annotated[dict[KeyText, KeyText], Field(max_length=20)] = {}
    addon_key: KeyText | None = None
    tier_min: StrictInt | None = None
    tier_max: StrictInt | None = None
    amount: NumberText


class ServiceCostsRequest(_Request):
    rates: Annotated[list[RateIn], Field(max_length=costs.MAX_RATES_PER_SERVICE)]
    minimum_charge: NumberText = "0"
    minimum_area_m2: NumberText | None = None


class PublishRequest(_Request):
    revision: Annotated[StrictInt, Field(ge=1)]


class RateOut(BaseModel):
    component: str
    selector: dict[str, str]
    addon_key: str | None
    tier_min: int | None
    tier_max: int | None
    amount_pesewas: int
    amount: str


class ServiceCostsOut(BaseModel):
    service_id: uuid.UUID
    service_name: str
    pricing_method: str
    service_archived: bool
    minimum_charge_pesewas: int
    minimum_charge: str
    minimum_area_m2: str
    rates: list[RateOut]


class CostListOut(BaseModel):
    id: uuid.UUID
    status: str
    version_no: int | None
    note: str | None
    revision: int
    based_on_version_id: uuid.UUID | None
    created_at: datetime
    created_by_name: str | None
    published_at: datetime | None
    published_by_name: str | None
    services: list[ServiceCostsOut]


class ProblemOut(BaseModel):
    level: Literal["error", "warning"]
    code: str
    message: str


class DraftOut(CostListOut):
    can_publish: bool
    problems: list[ProblemOut]


class CostHistoryOut(BaseModel):
    cost_lists: list[CostListOut]


class OrderReportRowOut(BaseModel):
    order_id: uuid.UUID
    order_number: str
    status: str
    created_at: datetime
    revenue_pesewas: int | None
    direct_cost_pesewas: int | None
    gross_profit_pesewas: int | None
    uncosted_lines: int


class OrderReportOut(BaseModel):
    date_from: date
    date_to: date
    orders: list[OrderReportRowOut]
    revenue_pesewas: int
    costed_revenue_pesewas: int
    direct_cost_pesewas: int
    gross_profit_pesewas: int
    costed_orders: int
    uncosted_orders: int
    cancelled_orders: int


class CashReportRowOut(BaseModel):
    payment_date: str
    method: str
    received_pesewas: int
    change_pesewas: int
    applied_pesewas: int
    cancelled_order_applied_pesewas: int


class CashReportOut(BaseModel):
    date_from: date
    date_to: date
    rows: list[CashReportRowOut]
    received_pesewas: int
    change_pesewas: int
    applied_pesewas: int
    cancelled_order_applied_pesewas: int


class SummaryBucketOut(BaseModel):
    key: str
    applied_pesewas: int


class SummaryMethodOut(BaseModel):
    method: str
    method_label: str
    payments: int
    applied_pesewas: int


class SummaryServiceOut(BaseModel):
    service_id: uuid.UUID | None
    name: str | None
    kind: Literal["service", "unpriced", "other"]
    lines: int
    copies: int


class SummaryReportOut(BaseModel):
    date_from: date
    date_to: date
    granularity: Literal["hour_block", "day", "week", "month", "year"]
    revenue_pesewas: int
    payments: int
    buckets: list[SummaryBucketOut]
    orders: int
    status_counts: dict[str, int]
    collected: int
    methods: list[SummaryMethodOut]
    services: list[SummaryServiceOut]
    # A3: the period's money by the admin's check (pesewas).
    money_states: dict[str, int] = {}


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _cost_list_out(view: costs.CostListView) -> CostListOut:
    version = view.version
    return CostListOut(
        id=version.id,
        status=version.status,
        version_no=version.version_no,
        note=version.note,
        revision=version.revision,
        based_on_version_id=version.based_on_version_id,
        created_at=version.created_at,
        created_by_name=view.created_by_name,
        published_at=version.published_at,
        published_by_name=view.published_by_name,
        services=[
            ServiceCostsOut(
                service_id=entry.service.id,
                service_name=entry.service.name,
                pricing_method=entry.service.pricing_method,
                service_archived=entry.service.is_archived,
                minimum_charge_pesewas=entry.terms.minimum_charge_pesewas,
                minimum_charge=money.format_amount(entry.terms.minimum_charge_pesewas),
                minimum_area_m2=_plain(Decimal(entry.terms.minimum_area_mm2) / engine.MM2_PER_M2),
                rates=[
                    RateOut(
                        component=rate.component,
                        selector=dict(engine_rate.selector),
                        addon_key=rate.addon_key,
                        tier_min=rate.tier_min,
                        tier_max=rate.tier_max,
                        amount_pesewas=rate.amount_pesewas,
                        amount=money.format_amount(rate.amount_pesewas),
                    )
                    for rate in entry.rates
                    for engine_rate in (costs.to_engine_rate(rate),)
                ],
            )
            for entry in view.entries
        ],
    )


def _draft_out(view: costs.DraftView) -> DraftOut:
    return DraftOut(
        **_cost_list_out(view.cost_list).model_dump(),
        can_publish=not any(problem.level == "error" for problem in view.problems),
        problems=[ProblemOut(level=problem.level, code=problem.code, message=problem.message) for problem in view.problems],
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/cost-lists", response_model=CostHistoryOut)
def list_cost_lists(
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> CostHistoryOut:
    _no_store(response)
    return CostHistoryOut(cost_lists=[_cost_list_out(item) for item in costs.list_versions(_database(request))])


@router.get("/cost-lists/current", response_model=CostListOut)
def get_current_cost_list(
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> CostListOut:
    _no_store(response)
    with translate_service_errors():
        return _cost_list_out(costs.get_current(_database(request)))


@router.post("/cost-lists/draft", response_model=DraftOut, status_code=201)
def create_cost_draft(
    body: DraftRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> DraftOut:
    _no_store(response)
    with translate_service_errors():
        return _draft_out(costs.create_draft(_database(request), auth, note=body.note))


@router.get("/cost-lists/draft", response_model=DraftOut)
def get_cost_draft(
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> DraftOut:
    _no_store(response)
    with translate_service_errors():
        return _draft_out(costs.get_draft(_database(request)))


@router.put("/cost-lists/draft/services/{service_id}", response_model=DraftOut)
def set_draft_service_costs(
    service_id: uuid.UUID,
    body: ServiceCostsRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> DraftOut:
    _no_store(response)
    minimum_area = Decimal(0)
    if body.minimum_area_m2 is not None:
        minimum_area = money.parse_decimal(
            body.minimum_area_m2,
            what="minimum area",
            max_decimals=4,
            minimum=Decimal(0),
            maximum=Decimal(100),
        )
    rates = [
        costs.RateInput(
            component=rate.component,
            selector=dict(rate.selector),
            amount_pesewas=money.parse_amount(rate.amount, what=f"cost {position}"),
            addon_key=rate.addon_key,
            tier_min=rate.tier_min,
            tier_max=rate.tier_max,
        )
        for position, rate in enumerate(body.rates, start=1)
    ]
    with translate_service_errors():
        view = costs.set_service_costs(
            _database(request),
            auth,
            service_id,
            rates=rates,
            minimum_charge_pesewas=money.parse_amount(body.minimum_charge, what="minimum cost"),
            minimum_area_mm2=int(minimum_area * engine.MM2_PER_M2),
        )
    return _draft_out(view)


@router.delete("/cost-lists/draft", status_code=204)
def discard_cost_draft(
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> Response:
    _no_store(response)
    with translate_service_errors():
        costs.discard_draft(_database(request), auth)
    return Response(status_code=204)


@router.post("/cost-lists/draft/publish", response_model=CostListOut)
def publish_cost_draft(
    body: PublishRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> CostListOut:
    _no_store(response)
    with translate_service_errors():
        return _cost_list_out(costs.publish(_database(request), auth, revision=body.revision))


@router.get("/cost-lists/{version_id}", response_model=CostListOut)
def get_cost_list(
    version_id: uuid.UUID,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> CostListOut:
    _no_store(response)
    with translate_service_errors():
        return _cost_list_out(costs.get_version(_database(request), version_id))


@router.get("/reports/orders", response_model=OrderReportOut)
def get_order_report(
    request: Request,
    response: Response,
    date_from: date = Query(),
    date_to: date = Query(),
    auth: AuthContext = require(Permission.REPORTS_VIEW),
) -> OrderReportOut:
    _no_store(response)
    with translate_service_errors():
        report = reports.order_report(_database(request), auth, date_from=date_from, date_to=date_to)
    return OrderReportOut(
        date_from=report.date_from,
        date_to=report.date_to,
        orders=[OrderReportRowOut(**row.__dict__) for row in report.orders],
        revenue_pesewas=report.revenue_pesewas,
        costed_revenue_pesewas=report.costed_revenue_pesewas,
        direct_cost_pesewas=report.direct_cost_pesewas,
        gross_profit_pesewas=report.gross_profit_pesewas,
        costed_orders=report.costed_orders,
        uncosted_orders=report.uncosted_orders,
        cancelled_orders=report.cancelled_orders,
    )


@router.get("/reports/cash", response_model=CashReportOut)
def get_cash_report(
    request: Request,
    response: Response,
    date_from: date = Query(),
    date_to: date = Query(),
    auth: AuthContext = require(Permission.REPORTS_VIEW),
) -> CashReportOut:
    _no_store(response)
    with translate_service_errors():
        report = reports.cash_report(_database(request), auth, date_from=date_from, date_to=date_to)
    return CashReportOut(
        date_from=report.date_from,
        date_to=report.date_to,
        rows=[CashReportRowOut(**row.__dict__) for row in report.rows],
        received_pesewas=report.received_pesewas,
        change_pesewas=report.change_pesewas,
        applied_pesewas=report.applied_pesewas,
        cancelled_order_applied_pesewas=report.cancelled_order_applied_pesewas,
    )


@router.get("/reports/summary", response_model=SummaryReportOut)
def get_summary_report(
    request: Request,
    response: Response,
    date_to: date = Query(),
    date_from: date | None = Query(default=None),
    auth: AuthContext = require(Permission.REPORTS_VIEW),
) -> SummaryReportOut:
    """UI revamp U3: the Reports & Analytics figures for one period. Without
    ``date_from``: all time (from the first recorded order or payment)."""
    _no_store(response)
    with translate_service_errors():
        report = reports.summary_report(_database(request), auth, date_from=date_from, date_to=date_to)
    return SummaryReportOut(
        date_from=report.date_from,
        date_to=report.date_to,
        granularity=report.granularity,  # type: ignore[arg-type]
        revenue_pesewas=report.revenue_pesewas,
        payments=report.payments,
        buckets=[SummaryBucketOut(key=b.key, applied_pesewas=b.applied_pesewas) for b in report.buckets],
        orders=report.orders,
        status_counts=report.status_counts,
        collected=report.collected,
        methods=[
            SummaryMethodOut(
                method=m.method,
                method_label=METHOD_LABELS.get(m.method, m.method),
                payments=m.payments,
                applied_pesewas=m.applied_pesewas,
            )
            for m in report.methods
        ],
        services=[
            SummaryServiceOut(service_id=x.service_id, name=x.name, kind=x.kind, lines=x.lines, copies=x.copies)  # type: ignore[arg-type]
            for x in report.services
        ],
        money_states=report.money_states,
    )
