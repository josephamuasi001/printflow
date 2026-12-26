"""Owner/Admin order-profit and payment-cash reports, and the Reports & Analytics summary."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.order import CANCELLED, COLLECTED, ORDER_STATUSES, Order
from backend.app.models.order_line import OrderLine
from backend.app.models.payment import Payment
from backend.app.models.service import Service
from backend.app.services import money_check
from backend.app.services import orders as order_service


class ReportInputError(ValueError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class OrderReportRow:
    order_id: uuid.UUID
    order_number: str
    status: str
    created_at: datetime
    revenue_pesewas: int | None
    direct_cost_pesewas: int | None
    gross_profit_pesewas: int | None
    uncosted_lines: int


@dataclass(frozen=True)
class OrderReport:
    date_from: date
    date_to: date
    orders: list[OrderReportRow]
    revenue_pesewas: int
    costed_revenue_pesewas: int
    direct_cost_pesewas: int
    gross_profit_pesewas: int
    costed_orders: int
    uncosted_orders: int
    cancelled_orders: int


@dataclass(frozen=True)
class CashReportRow:
    payment_date: str
    method: str
    received_pesewas: int
    change_pesewas: int
    applied_pesewas: int
    cancelled_order_applied_pesewas: int


@dataclass(frozen=True)
class CashReport:
    date_from: date
    date_to: date
    rows: list[CashReportRow]
    received_pesewas: int
    change_pesewas: int
    applied_pesewas: int
    cancelled_order_applied_pesewas: int


def _validate_dates(date_from: date, date_to: date) -> None:
    if date_from > date_to:
        raise ReportInputError("The start date must be on or before the end date.")


def order_report(database: Database, actor: AuthContext, *, date_from: date, date_to: date) -> OrderReport:
    _validate_dates(date_from, date_to)
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.REPORTS_VIEW)
        orders = list(
            session.scalars(
                select(Order)
                .where(Order.deleted_at.is_(None))  # C2: deleted orders are left out of reports
                .where(func.substr(Order.created_at, 1, 10) >= date_from.isoformat())
                .where(func.substr(Order.created_at, 1, 10) <= date_to.isoformat())
                .order_by(Order.created_at, Order.order_number)
            )
        )
        counts: dict[uuid.UUID, tuple[int, int, int]] = {}
        if orders:
            aggregates = session.execute(
                select(
                    OrderLine.order_id,
                    func.count(OrderLine.id),
                    func.coalesce(func.sum(OrderLine.cost_subtotal_pesewas), 0),
                    func.sum(case((OrderLine.cost_subtotal_pesewas.is_(None), 1), else_=0)),
                )
                .where(OrderLine.order_id.in_([order.id for order in orders]), OrderLine.removed_at.is_(None))
                .group_by(OrderLine.order_id)
            ).all()
            counts = {
                order_id: (int(line_count), int(cost_total), int(uncosted_count))
                for order_id, line_count, cost_total, uncosted_count in aggregates
            }

    rows: list[OrderReportRow] = []
    revenue_total = costed_revenue_total = direct_cost_total = profit_total = 0
    costed_orders = uncosted_orders = cancelled_orders = 0
    for order in orders:
        line_count, direct_cost, uncosted = counts.get(order.id, (0, 0, 0))
        if line_count == 0:
            uncosted = 1
        cancelled = order.status == CANCELLED
        if cancelled:
            cancelled_orders += 1
        priced = order.subtotal_pesewas is not None and order.adjustments_pesewas is not None
        revenue = (
            order.subtotal_pesewas + order.adjustments_pesewas
            if priced and not cancelled
            else None
        )
        is_costed = priced and uncosted == 0 and line_count > 0 and not cancelled
        if not cancelled and priced:
            revenue_total += revenue or 0
        row_cost = direct_cost if is_costed else None
        profit = (revenue or 0) - direct_cost if is_costed and revenue is not None else None
        if is_costed and not cancelled:
            costed_orders += 1
            costed_revenue_total += revenue or 0
            direct_cost_total += direct_cost
            profit_total += profit or 0
        elif not cancelled:
            uncosted_orders += 1
        rows.append(
            OrderReportRow(
                order_id=order.id,
                order_number=order.order_number,
                status=order.status,
                created_at=order.created_at,
                revenue_pesewas=revenue,
                direct_cost_pesewas=row_cost,
                gross_profit_pesewas=profit,
                uncosted_lines=uncosted,
            )
        )
    return OrderReport(
        date_from=date_from,
        date_to=date_to,
        orders=rows,
        revenue_pesewas=revenue_total,
        costed_revenue_pesewas=costed_revenue_total,
        direct_cost_pesewas=direct_cost_total,
        gross_profit_pesewas=profit_total,
        costed_orders=costed_orders,
        uncosted_orders=uncosted_orders,
        cancelled_orders=cancelled_orders,
    )


def cash_report(database: Database, actor: AuthContext, *, date_from: date, date_to: date) -> CashReport:
    _validate_dates(date_from, date_to)
    day = func.substr(Payment.created_at, 1, 10)
    is_cancelled = Order.status == CANCELLED
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.REPORTS_VIEW)
        records = session.execute(
            select(
                day,
                Payment.method,
                func.sum(Payment.received_pesewas),
                func.sum(Payment.change_pesewas),
                func.sum(Payment.applied_pesewas),
                func.sum(case((is_cancelled, Payment.applied_pesewas), else_=0)),
            )
            .join(Order, Order.id == Payment.order_id)
            .where(day >= date_from.isoformat(), day <= date_to.isoformat())
            .group_by(day, Payment.method)
            .order_by(day, Payment.method)
        ).all()
    rows = [
        CashReportRow(
            payment_date=payment_date,
            method=method,
            received_pesewas=int(received),
            change_pesewas=int(change),
            applied_pesewas=int(applied),
            cancelled_order_applied_pesewas=int(cancelled_applied),
        )
        for payment_date, method, received, change, applied, cancelled_applied in records
    ]
    return CashReport(
        date_from=date_from,
        date_to=date_to,
        rows=rows,
        received_pesewas=sum(row.received_pesewas for row in rows),
        change_pesewas=sum(row.change_pesewas for row in rows),
        applied_pesewas=sum(row.applied_pesewas for row in rows),
        cancelled_order_applied_pesewas=sum(row.cancelled_order_applied_pesewas for row in rows),
    )


# --- Reports & Analytics summary (UI revamp U3) --------------------------------------------------
#
# The figures behind the Figma "Reports & Analytics" page for any period:
# money received (applied to orders) in time buckets, orders by status,
# orders collected, payment methods and the most used services. All sums are
# made here, in whole pesewas; the screen only shows them.

SUMMARY_TOP_SERVICES = 5
BLOCK_HOURS = 4


@dataclass(frozen=True)
class SummaryBucket:
    # "00", "04" … for hour blocks; otherwise the bucket's first day (ISO).
    key: str
    applied_pesewas: int


@dataclass(frozen=True)
class SummaryMethod:
    method: str
    payments: int
    applied_pesewas: int


@dataclass(frozen=True)
class SummaryService:
    # None: lines not priced from the price list; "other": the rest after the top ones.
    service_id: uuid.UUID | None
    name: str | None
    kind: str  # "service" | "unpriced" | "other"
    lines: int
    copies: int


@dataclass(frozen=True)
class SummaryReport:
    date_from: date
    date_to: date
    granularity: str  # "hour_block" | "day" | "week" | "month" | "year"
    revenue_pesewas: int
    payments: int
    buckets: list[SummaryBucket]
    orders: int
    status_counts: dict[str, int]
    collected: int
    methods: list[SummaryMethod]
    services: list[SummaryService]
    # A3: the period's money by the admin's check: checked, not_found,
    # awaiting_check, not_handed_over (pesewas).
    money_states: dict[str, int] = field(default_factory=dict)


def _granularity(days: int) -> str:
    if days == 1:
        return "hour_block"
    if days <= 14:
        return "day"
    if days <= 92:
        return "week"
    if days <= 731:
        return "month"
    return "year"


def _bucket_keys(granularity: str, date_from: date, date_to: date) -> list[str]:
    if granularity == "hour_block":
        return [f"{hour:02d}" for hour in range(0, 24, BLOCK_HOURS)]
    if granularity == "day":
        return [(date_from + timedelta(days=i)).isoformat() for i in range((date_to - date_from).days + 1)]
    if granularity == "week":
        return [(date_from + timedelta(days=i)).isoformat() for i in range(0, (date_to - date_from).days + 1, 7)]
    if granularity == "month":
        keys, year, month = [], date_from.year, date_from.month
        while (year, month) <= (date_to.year, date_to.month):
            keys.append(max(date(year, month, 1), date_from).isoformat())
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return keys
    return [max(date(year, 1, 1), date_from).isoformat() for year in range(date_from.year, date_to.year + 1)]


def _bucket_index(granularity: str, date_from: date, moment: datetime) -> int:
    day = moment.astimezone(UTC).date()
    if granularity == "hour_block":
        return moment.astimezone(UTC).hour // BLOCK_HOURS
    if granularity == "day":
        return (day - date_from).days
    if granularity == "week":
        return (day - date_from).days // 7
    if granularity == "month":
        return (day.year * 12 + day.month) - (date_from.year * 12 + date_from.month)
    return day.year - date_from.year


def first_activity_day(session: Session) -> date | None:
    first = [
        value
        for value in (session.scalar(select(func.min(Order.created_at))), session.scalar(select(func.min(Payment.created_at))))
        if value is not None
    ]
    return min(first).astimezone(UTC).date() if first else None


def summary_report(
    database: Database, actor: AuthContext, *, date_from: date | None, date_to: date
) -> SummaryReport:
    """``date_from`` None means "all time": from the first recorded order or payment."""
    with database.read() as session:
        order_service._fresh_actor(session, actor, Permission.REPORTS_VIEW)
        if date_from is None:
            date_from = min(first_activity_day(session) or date_to, date_to)
        _validate_dates(date_from, date_to)
        start = datetime.combine(date_from, time.min, tzinfo=UTC)
        end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=UTC)
        granularity = _granularity((date_to - date_from).days + 1)
        keys = _bucket_keys(granularity, date_from, date_to)

        amounts = [0] * len(keys)
        methods: dict[str, list[int]] = {}
        payments = session.execute(
            select(Payment.created_at, Payment.method, Payment.applied_pesewas).where(
                Payment.created_at >= start, Payment.created_at < end
            )
        ).all()
        for created_at, method, applied in payments:
            amounts[_bucket_index(granularity, date_from, created_at)] += int(applied)
            totals = methods.setdefault(method, [0, 0])
            totals[0] += 1
            totals[1] += int(applied)

        counts = {status: 0 for status in ORDER_STATUSES}
        for status, count in session.execute(
            select(Order.status, func.count(Order.id))
            .where(Order.created_at >= start, Order.created_at < end, Order.deleted_at.is_(None))
            .group_by(Order.status)
        ):
            counts[status] = int(count)

        collected = int(
            session.scalar(
                select(func.count(Order.id)).where(
                    Order.status == COLLECTED,
                    Order.collected_at >= start,
                    Order.collected_at < end,
                    Order.deleted_at.is_(None),
                )
            )
            or 0
        )

        usage = session.execute(
            select(OrderLine.service_id, Service.name, func.count(OrderLine.id), func.coalesce(func.sum(OrderLine.copies), 0))
            .join(Order, Order.id == OrderLine.order_id)
            .outerjoin(Service, Service.id == OrderLine.service_id)
            .where(
                Order.created_at >= start,
                Order.created_at < end,
                Order.status != CANCELLED,
                OrderLine.removed_at.is_(None),
            )
            .group_by(OrderLine.service_id, Service.name)
        ).all()

    priced = sorted(
        (row for row in usage if row[0] is not None), key=lambda row: (-int(row[2]), -int(row[3]), row[1] or "")
    )
    services = [
        SummaryService(service_id=sid, name=name, kind="service", lines=int(lines), copies=int(copies))
        for sid, name, lines, copies in priced[:SUMMARY_TOP_SERVICES]
    ]
    rest = priced[SUMMARY_TOP_SERVICES:]
    if rest:
        services.append(
            SummaryService(
                service_id=None,
                name=None,
                kind="other",
                lines=sum(int(row[2]) for row in rest),
                copies=sum(int(row[3]) for row in rest),
            )
        )
    for sid, _name, lines, copies in usage:
        if sid is None:
            services.append(SummaryService(service_id=None, name=None, kind="unpriced", lines=int(lines), copies=int(copies)))
        money_states = money_check.summary_states(session, date_from, date_to)

    return SummaryReport(
        date_from=date_from,
        date_to=date_to,
        granularity=granularity,
        revenue_pesewas=sum(amounts),
        payments=len(payments),
        buckets=[SummaryBucket(key=key, applied_pesewas=amount) for key, amount in zip(keys, amounts, strict=True)],
        orders=sum(counts.values()),
        status_counts=counts,
        collected=collected,
        methods=[
            SummaryMethod(method=method, payments=totals[0], applied_pesewas=totals[1])
            for method, totals in sorted(methods.items(), key=lambda item: -item[1][1])
        ],
        services=services,
        money_states=money_states,
    )
