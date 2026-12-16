"""Owner/Admin order-profit and payment-cash reports."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import case, func, select

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.order import CANCELLED, Order
from backend.app.models.order_line import OrderLine
from backend.app.models.payment import Payment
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
