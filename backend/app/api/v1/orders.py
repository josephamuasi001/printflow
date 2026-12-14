"""Order routes: /api/v1/orders/... (Phase 5).

| Route                                         | Permission            |
|-----------------------------------------------|-----------------------|
| GET    /orders                                | orders.view           |
| POST   /orders                                | orders.manage         |
| GET    /orders/{id}                           | orders.view           |
| PATCH  /orders/{id}                           | orders.manage         |
| POST   /orders/{id}/lines                     | orders.manage         |
| PATCH  /orders/{id}/lines/{line_id}           | orders.manage         |
| POST   /orders/{id}/lines/{line_id}/remove    | orders.manage         |
| POST   /orders/{id}/status                    | orders.update_status  |
| POST   /orders/{id}/cancel                    | orders.cancel         |
| GET    /orders/{id}/history                   | orders.view           |

Viewers without ``orders.view_all`` (operators) see open orders only; a
closed order answers 404 for them. Customer phone numbers are included only
for viewers with ``customers.view``. The service layer re-checks every
permission and rule inside its transaction.

Changes carry the ``version`` the client loaded; a mismatch answers
409 ``order_changed``. Responses are marked no-store (customer data).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictInt

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.models.customer import Customer
from backend.app.models.order import STATUS_LABELS
from backend.app.models.order_line import COLOUR_MODE_LABELS, OrderLine
from backend.app.services import orders as order_service

router = APIRouter(prefix="/orders", tags=["orders"])

StatusName = Literal["received", "in_progress", "ready_for_pickup", "collected", "cancelled"]
ColourMode = Literal["black_white", "colour"]
# Generous transport limits; the service applies the exact rules with clear messages.
ShortText = Annotated[str, Field(max_length=1000)]
LongText = Annotated[str, Field(max_length=5000)]
Version = Annotated[StrictInt, Field(ge=1)]
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _date_only(value: Any) -> Any:
    """Accept only a plain YYYY-MM-DD date (no times, timestamps or numbers)."""
    if isinstance(value, str) and _ISO_DATE.fullmatch(value):
        return value
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    raise ValueError("Use a date in the form YYYY-MM-DD.")


StrictDate = Annotated[date, BeforeValidator(_date_only)]


# --- requests ---------------------------------------------------------------------------


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LineIn(_Request):
    description: ShortText
    copies: StrictInt
    colour_mode: ColourMode
    notes: LongText | None = None


class CreateOrderRequest(_Request):
    customer_id: uuid.UUID | None = None
    walk_in_name: ShortText | None = None
    customer_notes: LongText | None = None
    due_date: StrictDate | None = None
    is_urgent: StrictBool = False
    lines: Annotated[list[LineIn], Field(max_length=200)]


class UpdateOrderRequest(_Request):
    """Only the fields sent are changed. Send null to clear an optional field
    (customer_id: null turns the order into a walk-in)."""

    version: Version
    reason: ShortText | None = None
    customer_id: uuid.UUID | None = None
    walk_in_name: ShortText | None = None
    customer_notes: LongText | None = None
    due_date: StrictDate | None = None
    is_urgent: StrictBool | None = None


class AddLineRequest(LineIn):
    version: Version
    reason: ShortText | None = None


class UpdateLineRequest(_Request):
    version: Version
    reason: ShortText | None = None
    description: ShortText | None = None
    copies: StrictInt | None = None
    colour_mode: ColourMode | None = None
    notes: LongText | None = None


class VersionedRequest(_Request):
    version: Version
    reason: ShortText | None = None


class StatusRequest(VersionedRequest):
    to_status: StatusName


class CancelRequest(_Request):
    version: Version
    reason: ShortText


# --- responses --------------------------------------------------------------------------------


class CustomerRef(BaseModel):
    id: uuid.UUID
    full_name: str
    # Only for viewers allowed to see customer details (not operators).
    phone: str | None
    is_active: bool


class EmployeeRef(BaseModel):
    id: uuid.UUID
    full_name: str


class OrderLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    description: str
    copies: int
    colour_mode: str
    colour_mode_label: str
    notes: str | None
    removed_at: datetime | None


class StatusOptionOut(BaseModel):
    status: str
    label: str
    reason_required: bool


class AllowedOut(BaseModel):
    edit: bool
    edit_requires_reason: bool
    cancel: bool
    statuses: list[StatusOptionOut]


class OrderSummaryOut(BaseModel):
    id: uuid.UUID
    order_number: str
    status: str
    status_label: str
    is_urgent: bool
    due_date: date | None
    customer: CustomerRef | None
    walk_in_name: str | None
    line_count: int
    total_copies: int
    version: int
    created_at: datetime
    updated_at: datetime


class OrderListResponse(BaseModel):
    orders: list[OrderSummaryOut]
    total: int
    limit: int
    offset: int


class OrderOut(BaseModel):
    id: uuid.UUID
    order_number: str
    status: str
    status_label: str
    status_changed_at: datetime
    is_urgent: bool
    due_date: date | None
    customer: CustomerRef | None
    walk_in_name: str | None
    customer_notes: str | None
    cancel_reason: str | None
    cancelled_at: datetime | None
    collected_at: datetime | None
    created_by: EmployeeRef
    version: int
    created_at: datetime
    updated_at: datetime
    lines: list[OrderLineOut]  # active lines first by number, then removed ones
    allowed: AllowedOut


class OrderEventOut(BaseModel):
    id: uuid.UUID
    event_type: str
    from_status: str | None
    to_status: str | None
    reason: str | None
    details: dict[str, Any] | None
    employee: EmployeeRef
    occurred_at: datetime


class OrderHistoryResponse(BaseModel):
    events: list[OrderEventOut]


# --- helpers ------------------------------------------------------------------------------------


def _customer_ref(customer: Customer | None, permissions: Collection[Permission]) -> CustomerRef | None:
    if customer is None:
        return None
    show_phone = Permission.CUSTOMERS_VIEW in permissions
    return CustomerRef(
        id=customer.id,
        full_name=customer.full_name,
        phone=customer.phone if show_phone else None,
        is_active=not customer.is_archived,
    )


def _line_out(line: OrderLine) -> OrderLineOut:
    return OrderLineOut(
        id=line.id,
        line_no=line.line_no,
        description=line.description,
        copies=line.copies,
        colour_mode=line.colour_mode,
        colour_mode_label=COLOUR_MODE_LABELS[line.colour_mode],
        notes=line.notes,
        removed_at=line.removed_at,
    )


def summary_out(item: order_service.OrderSummary, permissions: Collection[Permission]) -> OrderSummaryOut:
    order = item.order
    return OrderSummaryOut(
        id=order.id,
        order_number=order.order_number,
        status=order.status,
        status_label=STATUS_LABELS[order.status],
        is_urgent=order.is_urgent,
        due_date=order.due_date,
        customer=_customer_ref(item.customer, permissions),
        walk_in_name=order.walk_in_name,
        line_count=item.line_count,
        total_copies=item.total_copies,
        version=order.version,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def _order_out(detail: order_service.OrderDetail, permissions: Collection[Permission]) -> OrderOut:
    order = detail.order
    allowed = order_service.allowed_actions(order, permissions)
    lines = sorted(detail.lines, key=lambda line: (line.is_removed, line.line_no))
    return OrderOut(
        id=order.id,
        order_number=order.order_number,
        status=order.status,
        status_label=STATUS_LABELS[order.status],
        status_changed_at=order.status_changed_at,
        is_urgent=order.is_urgent,
        due_date=order.due_date,
        customer=_customer_ref(detail.customer, permissions),
        walk_in_name=order.walk_in_name,
        customer_notes=order.customer_notes,
        cancel_reason=order.cancel_reason,
        cancelled_at=order.cancelled_at,
        collected_at=order.collected_at,
        created_by=EmployeeRef(id=detail.created_by.id, full_name=detail.created_by.full_name),
        version=order.version,
        created_at=order.created_at,
        updated_at=order.updated_at,
        lines=[_line_out(line) for line in lines],
        allowed=AllowedOut(
            edit=allowed.edit,
            edit_requires_reason=allowed.edit_requires_reason,
            cancel=allowed.cancel,
            statuses=[
                StatusOptionOut(status=o.status, label=STATUS_LABELS[o.status], reason_required=o.reason_required)
                for o in allowed.statuses
            ],
        ),
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


def list_response(
    page: order_service.OrderPage, permissions: Collection[Permission], limit: int, offset: int
) -> OrderListResponse:
    return OrderListResponse(
        orders=[summary_out(item, permissions) for item in page.orders], total=page.total, limit=limit, offset=offset
    )


# --- routes ---------------------------------------------------------------------------------------


@router.get("", response_model=OrderListResponse)
def list_orders(
    request: Request,
    response: Response,
    q: Annotated[str | None, Query(max_length=order_service.SEARCH_MAX_LENGTH)] = None,
    status: Annotated[list[StatusName] | None, Query()] = None,
    urgent: bool | None = None,
    due_before: date | None = None,
    customer_id: uuid.UUID | None = None,
    sort: Literal["newest", "due"] = "newest",
    limit: Annotated[int, Query(ge=1, le=order_service.MAX_PAGE_SIZE)] = order_service.DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    auth: AuthContext = require(Permission.ORDERS_VIEW),
) -> OrderListResponse:
    _no_store(response)
    with translate_service_errors():
        page = order_service.list_orders(
            _database(request),
            auth.permissions,
            query=q,
            statuses=status,
            urgent=urgent,
            due_before=due_before,
            customer_id=customer_id,
            sort=sort,
            limit=limit,
            offset=offset,
        )
    return list_response(page, auth.permissions, limit, offset)


@router.post("", response_model=OrderOut, status_code=201)
def create_order(
    body: CreateOrderRequest, request: Request, response: Response, auth: AuthContext = require(Permission.ORDERS_MANAGE)
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        detail = order_service.create_order(
            _database(request),
            auth,
            customer_id=body.customer_id,
            walk_in_name=body.walk_in_name,
            customer_notes=body.customer_notes,
            due_date=body.due_date,
            is_urgent=body.is_urgent,
            lines=[order_service.LineInput(l.description, l.copies, l.colour_mode, l.notes) for l in body.lines],
        )
    return _order_out(detail, auth.permissions)


@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.ORDERS_VIEW)
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        return _order_out(order_service.get_order(_database(request), auth.permissions, order_id), auth.permissions)


@router.patch("/{order_id}", response_model=OrderOut)
def update_order(
    order_id: uuid.UUID,
    body: UpdateOrderRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_MANAGE),
) -> OrderOut:
    _no_store(response)
    sent = body.model_fields_set
    if "is_urgent" in sent and body.is_urgent is None:
        raise ApiError(422, "Urgent must be true or false.", code="invalid_is_urgent")
    changes: dict[str, Any] = {
        name: getattr(body, name)
        for name in ("customer_id", "walk_in_name", "customer_notes", "due_date", "is_urgent")
        if name in sent
    }
    with translate_service_errors():
        detail = order_service.update_order(
            _database(request), auth, order_id, version=body.version, reason=body.reason, **changes
        )
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/lines", response_model=OrderOut)
def add_line(
    order_id: uuid.UUID,
    body: AddLineRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_MANAGE),
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        detail = order_service.add_line(
            _database(request),
            auth,
            order_id,
            order_service.LineInput(body.description, body.copies, body.colour_mode, body.notes),
            version=body.version,
            reason=body.reason,
        )
    return _order_out(detail, auth.permissions)


@router.patch("/{order_id}/lines/{line_id}", response_model=OrderOut)
def update_line(
    order_id: uuid.UUID,
    line_id: uuid.UUID,
    body: UpdateLineRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_MANAGE),
) -> OrderOut:
    _no_store(response)
    sent = body.model_fields_set
    for name in ("description", "copies", "colour_mode"):
        if name in sent and getattr(body, name) is None:
            raise ApiError(422, f"{name.replace('_', ' ').capitalize()} cannot be empty.", code=f"invalid_{name}")
    extra: dict[str, Any] = {"notes": body.notes} if "notes" in sent else {}
    with translate_service_errors():
        detail = order_service.update_line(
            _database(request),
            auth,
            order_id,
            line_id,
            version=body.version,
            reason=body.reason,
            description=body.description,
            copies=body.copies,
            colour_mode=body.colour_mode,
            **extra,
        )
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/lines/{line_id}/remove", response_model=OrderOut)
def remove_line(
    order_id: uuid.UUID,
    line_id: uuid.UUID,
    body: VersionedRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_MANAGE),
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        detail = order_service.remove_line(
            _database(request), auth, order_id, line_id, version=body.version, reason=body.reason
        )
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/status", response_model=OrderOut)
def change_status(
    order_id: uuid.UUID,
    body: StatusRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_UPDATE_STATUS),
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        detail = order_service.change_status(
            _database(request), auth, order_id, to_status=body.to_status, version=body.version, reason=body.reason
        )
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/cancel", response_model=OrderOut)
def cancel_order(
    order_id: uuid.UUID,
    body: CancelRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_CANCEL),
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        detail = order_service.cancel_order(
            _database(request), auth, order_id, version=body.version, reason=body.reason
        )
    return _order_out(detail, auth.permissions)


@router.get("/{order_id}/history", response_model=OrderHistoryResponse)
def order_history(
    order_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.ORDERS_VIEW)
) -> OrderHistoryResponse:
    import json

    _no_store(response)
    with translate_service_errors():
        entries = order_service.order_history(_database(request), auth.permissions, order_id)
    return OrderHistoryResponse(
        events=[
            OrderEventOut(
                id=e.event.id,
                event_type=e.event.event_type,
                from_status=e.event.from_status,
                to_status=e.event.to_status,
                reason=e.event.reason,
                details=json.loads(e.event.details) if e.event.details else None,
                employee=EmployeeRef(id=e.employee.id, full_name=e.employee.full_name),
                occurred_at=e.event.occurred_at,
            )
            for e in entries
        ]
    )
