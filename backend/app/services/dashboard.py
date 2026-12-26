"""The daily overview on the start page (UI revamp U2). Read-only.

One call returns today's figures for the signed-in employee. "Today" is the
UTC calendar day: Ghana uses UTC all year, and the reports count days the
same way.

What each employee gets follows the permissions they already have:

* everyone with ``orders.view``: today's order counts by status, the newest
  of today's orders and today's order activity, limited to the orders they
  may see (operators: open orders only, like the Orders list);
* ``payments.record`` (front desk, Owner/Admin): the money taken today and
  its four-hour blocks. Operators get no money figures (``None``);
* ``pricing.view``: the totals of today's orders (as in the Orders list);
* ``orders.view_all``: how many orders were collected today (collected
  orders are hidden from those who see open orders only);
* ``print_watch.view`` (Owner/Admin, V4): a warning line about prints made
  outside PrintFlow that nobody has explained yet, and whether PrintFlow is
  watching. No file names.
* ``money.check`` (Owner/Admin, A3): staff money waiting for the admin's
  check, and money staff still hold (not handed over).

Activity comes from the order history (``order_events``), which never
stores customer names, phones, notes or file names. Staff-typed reasons are
not returned here.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import and_, ColumnElement, func, select

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.customer import Customer
from backend.app.models.employee import Employee
from backend.app.models.order import COLLECTED, OPEN_STATUSES, ORDER_STATUSES, Order
from backend.app.models.order_event import OrderEvent
from backend.app.models.payment import Payment
from backend.app.services import orders as order_service
from backend.app.services import staff_report
from backend.app.services import money_check
from backend.app.services.print_watch import review as watch_review

BLOCK_HOURS = 4
BLOCKS = 24 // BLOCK_HOURS
RECENT_ORDERS = 5
RECENT_ACTIVITY = 8
# Shown on the start page; edits and line changes stay in each order's history.
ACTIVITY_EVENTS = ("created", "accepted", "status_changed", "cancelled")


@dataclass(frozen=True)
class TodayOrder:
    order_id: uuid.UUID
    order_number: str
    customer_name: str | None
    status: str
    source: str
    online: bool
    is_urgent: bool
    total_pesewas: int | None
    created_at: datetime


@dataclass(frozen=True)
class TodayActivity:
    order_id: uuid.UUID
    order_number: str
    event_type: str
    from_status: str | None
    to_status: str | None
    employee_name: str | None
    occurred_at: datetime


@dataclass(frozen=True)
class TodayPayment:
    order_id: uuid.UUID
    order_number: str
    applied_pesewas: int
    method: str
    occurred_at: datetime


@dataclass(frozen=True)
class TodayOverview:
    day: date
    orders_today: int
    status_counts: dict[str, int]
    collected_today: int | None
    revenue_pesewas: int | None
    revenue_blocks: list[int] | None
    payments_today: int | None
    recent_orders: list[TodayOrder]
    activity: list[TodayActivity]
    payments: list[TodayPayment] | None
    # T4: orders already printed but not fully paid (people who take money see them).
    printed_unpaid: list[staff_report.UnpaidRow] | None = None
    # V4: prints made outside PrintFlow (Owner/Admin).
    print_watch: watch_review.Warning | None = None
    # A3: money waiting for the admin's check (Owner/Admin).
    money_check: money_check.Warning | None = None


def _visible(permissions: Collection[Permission]) -> ColumnElement[bool]:
    allowed = ORDER_STATUSES if Permission.ORDERS_VIEW_ALL in permissions else OPEN_STATUSES
    # C2: deleted orders never count on the dashboard.
    return and_(Order.status.in_(allowed), Order.deleted_at.is_(None))


def today_overview(database: Database, actor: AuthContext, *, now: datetime | None = None) -> TodayOverview:
    current = (now or clock.utc_now()).astimezone(UTC)
    day = current.date()
    start = datetime.combine(day, time.min, tzinfo=UTC)
    end = start + timedelta(days=1)
    with database.read() as session:
        _, permissions = order_service._fresh_actor(session, actor, Permission.ORDERS_VIEW)
        visible = _visible(permissions)
        created_today = (Order.created_at >= start, Order.created_at < end)

        counts = {status: 0 for status in ORDER_STATUSES}
        for status, count in session.execute(
            select(Order.status, func.count(Order.id)).where(*created_today, visible).group_by(Order.status)
        ):
            counts[status] = int(count)
        if Permission.ORDERS_VIEW_ALL not in permissions:
            counts = {status: count for status, count in counts.items() if status in OPEN_STATUSES}

        collected_today: int | None = None
        if Permission.ORDERS_VIEW_ALL in permissions:
            collected_today = int(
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

        shows_prices = Permission.PRICING_VIEW in permissions
        recent_orders = [
            TodayOrder(
                order_id=order.id,
                order_number=order.order_number,
                customer_name=customer.full_name if customer is not None else order.walk_in_name,
                status=order.status,
                source=order.source,
                online=order.online,
                is_urgent=order.is_urgent,
                total_pesewas=order.total_pesewas if shows_prices else None,
                created_at=order.created_at,
            )
            for order, customer in session.execute(
                select(Order, Customer)
                .outerjoin(Customer, Customer.id == Order.customer_id)
                .where(*created_today, visible)
                .order_by(Order.created_at.desc(), Order.id.desc())
                .limit(RECENT_ORDERS)
            )
        ]

        activity = [
            TodayActivity(
                order_id=event.order_id,
                order_number=order_number,
                event_type=event.event_type,
                from_status=event.from_status,
                to_status=event.to_status,
                employee_name=employee_name,
                occurred_at=event.occurred_at,
            )
            for event, order_number, employee_name in session.execute(
                select(OrderEvent, Order.order_number, Employee.full_name)
                .join(Order, Order.id == OrderEvent.order_id)
                .outerjoin(Employee, Employee.id == OrderEvent.employee_id)
                .where(
                    OrderEvent.occurred_at >= start,
                    OrderEvent.occurred_at < end,
                    OrderEvent.event_type.in_(ACTIVITY_EVENTS),
                    visible,
                )
                .order_by(OrderEvent.occurred_at.desc(), OrderEvent.id.desc())
                .limit(RECENT_ACTIVITY)
            )
        ]

        revenue: int | None = None
        blocks: list[int] | None = None
        payment_count: int | None = None
        payments: list[TodayPayment] | None = None
        printed_unpaid: list[staff_report.UnpaidRow] | None = None
        watch_warning = watch_review.warning(session, current) if Permission.PRINT_WATCH_VIEW in permissions else None
        money_warning = money_check.warning(session) if Permission.MONEY_CHECK in permissions else None
        if Permission.PAYMENTS_RECORD in permissions:
            printed_unpaid = staff_report.printed_unpaid(session)
            rows = session.execute(
                select(Payment.applied_pesewas, Payment.method, Payment.created_at, Order.id, Order.order_number)
                .join(Order, Order.id == Payment.order_id)
                .where(Payment.created_at >= start, Payment.created_at < end)
                .order_by(Payment.created_at.desc(), Payment.id.desc())
            ).all()
            blocks = [0] * BLOCKS
            for applied, _method, created_at, _order_id, _number in rows:
                blocks[created_at.astimezone(UTC).hour // BLOCK_HOURS] += int(applied)
            revenue = sum(blocks)
            payment_count = len(rows)
            payments = [
                TodayPayment(
                    order_id=order_id,
                    order_number=number,
                    applied_pesewas=int(applied),
                    method=method,
                    occurred_at=created_at,
                )
                for applied, method, created_at, order_id, number in rows[:RECENT_ACTIVITY]
            ]

    return TodayOverview(
        day=day,
        orders_today=sum(counts.values()),
        status_counts=counts,
        collected_today=collected_today,
        revenue_pesewas=revenue,
        revenue_blocks=blocks,
        payments_today=payment_count,
        recent_orders=recent_orders,
        activity=activity,
        payments=payments,
        printed_unpaid=printed_unpaid,
        print_watch=watch_warning,
        money_check=money_warning,
    )
