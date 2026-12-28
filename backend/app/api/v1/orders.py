"""Order routes: /api/v1/orders/... (Phase 5; prices Phase 6).

| Route                                         | Permission            |
|-----------------------------------------------|-----------------------|
| GET    /orders                                | orders.view           |
| POST   /orders                                | orders.manage         |
| GET    /orders/{id}                           | orders.view           |
| PATCH  /orders/{id}                           | orders.manage         |
| POST   /orders/{id}/lines                     | orders.manage         |
| PATCH  /orders/{id}/lines/{line_id}           | orders.manage         |
| POST   /orders/{id}/lines/{line_id}/remove    | orders.manage         |
| POST   /orders/{id}/lines/{line_id}/price-from-files | orders.manage    |
| POST   /orders/{id}/status                    | orders.update_status  |
| POST   /orders/{id}/accept                    | orders.update_status  |
| POST   /orders/{id}/customer-notified         | orders.update_status  |
| POST   /orders/{id}/cancel                    | orders.cancel         |
| POST   /orders/{id}/reject                    | portal.review         |
| GET    /orders/{id}/history                   | orders.view           |
| POST   /orders/{id}/adjustments               | orders.adjust         |
| POST   /orders/{id}/adjustments/{adj}/void    | orders.adjust         |
| GET    /orders/{id}/price-summary             | pricing.view          |

Viewers without ``orders.view_all`` (operators) see open orders only; a
closed order answers 404 for them. Customer phone numbers are included only
for viewers with ``customers.view``. The service layer re-checks every
permission and rule inside its transaction.

Prices (Phase 6): lines may carry ``pricing`` (a service and its choices);
the backend calculates every amount. Prices, totals and adjustments appear
in responses ONLY for viewers with ``pricing.view`` (owner's decision:
operators see no prices). For everyone else those keys are absent, not
empty (``response_model_exclude_unset``). Adding a priced line also needs
``pricing.view`` (checked by the service).

Customer portal orders (Phase 12): ``source`` is "portal", ``created_by`` is
null (the customer sent it) and ``portal`` carries the request's reference,
the name the customer typed and their phone number (the phone only for
viewers with ``customers.view``). ``allowed.accept`` says whether this viewer
may accept it; until then it cannot move to In progress. GET /orders can
filter with ``source`` and ``awaiting_acceptance``.

Changes carry the ``version`` the client loaded; a mismatch answers
409 ``order_changed``. Responses are marked no-store (customer data).
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Collection
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictInt

from backend.app.api.v1.pricing import (
    METRE_DECIMALS,
    AddonChoiceIn,
    ChargeOut,
    KeyText,
    NumberText,
    TaxAmountOut,
    _m2,
    _metres_to_mm,
    _plain,
)
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.models.customer import Customer
from backend.app.models.order import STATUS_LABELS, Order
from backend.app.models.order_adjustment import KIND_LABELS, PERCENT_DISCOUNT, OrderAdjustment
from backend.app.models.order_line import COLOUR_MODE_LABELS, OrderLine
from backend.app.services import adjustments as adjustment_service
from backend.app.services import money, order_pricing, page_sets
from backend.app.services import orders as order_service
from backend.app.services.pricing import engine

router = APIRouter(prefix="/orders", tags=["orders"])

StatusName = Literal["received", "in_progress", "ready_for_pickup", "collected", "cancelled"]
ColourMode = Literal["black_white", "colour"]
AdjustmentKind = Literal["percent_discount", "amount_discount", "surcharge"]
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


class LinePricingIn(_Request):
    """The service and choices a line is priced with. ``quantity`` is only for
    per-unit services (pages scanned or typed...); other services use the
    line's copies. Sizes are in metres, as text (e.g. "1.2")."""

    service_id: uuid.UUID
    selections: Annotated[dict[KeyText, KeyText], Field(max_length=20)] = {}
    quantity: NumberText | StrictInt | None = None
    pages: StrictInt | None = None
    sides: Literal["single", "double"] | None = None
    width_m: NumberText | None = None
    height_m: NumberText | None = None
    addons: Annotated[list[AddonChoiceIn], Field(max_length=20)] = []
    # Some pages in colour (printing, colour chosen): e.g. "1, 3, 7-9".
    colour_pages: Annotated[str, Field(max_length=page_sets.TEXT_MAX_LENGTH)] | None = None
    # O1 page orientation (printing); null = Automatic. Free.
    orientation: Literal["portrait", "landscape"] | None = None


class LineIn(_Request):
    description: ShortText
    copies: StrictInt
    # Required for unpriced lines; for priced lines it comes from the price choices.
    colour_mode: ColourMode | None = None
    notes: LongText | None = None
    pricing: LinePricingIn | None = None


class CreateOrderRequest(_Request):
    customer_id: uuid.UUID | None = None
    walk_in_name: ShortText | None = None
    # With the walk-in's name: they become (or are matched to) a customer.
    walk_in_phone: Annotated[str, Field(max_length=40)] | None = None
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
    pricing: LinePricingIn | None = None


class PriceFromFilesRequest(_Request):
    """T3: the service and its choices; the pages are counted from the files
    (any ``pages`` sent is ignored)."""

    version: Version
    reason: ShortText | None = None
    pricing: LinePricingIn


class VersionedRequest(_Request):
    version: Version
    reason: ShortText | None = None


class StatusRequest(VersionedRequest):
    to_status: StatusName


class CancelRequest(_Request):
    version: Version
    reason: ShortText


class AcceptRequest(_Request):
    version: Version


class NotifiedRequest(_Request):
    """Staff sent the "ready for pickup" SMS themselves from the shop phone."""

    method: Literal["sms"]


class AdjustmentRequest(_Request):
    version: Version
    kind: AdjustmentKind
    percent: NumberText | StrictInt | None = None  # percent_discount, e.g. "10" or "7.5"
    amount: NumberText | None = None  # amount_discount and surcharge, in cedis, e.g. "5.00"
    reason: ShortText


class VoidAdjustmentRequest(_Request):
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


class LinePricingOut(BaseModel):
    """The choices the line was priced with (to show or correct them)."""

    service_id: uuid.UUID
    selections: dict[str, str]
    quantity: str | None
    pages: int | None
    sides: str | None
    width_m: str | None
    height_m: str | None
    addons: list[dict[str, str]]
    colour_pages: str | None = None
    orientation: str | None = None


class LinePriceOut(BaseModel):
    service_id: uuid.UUID
    service_name: str
    price_list_version_id: uuid.UUID
    price_list_version_no: int
    inputs: LinePricingOut
    charges: list[ChargeOut]
    subtotal_pesewas: int
    subtotal: str
    printed_sides: int | None
    sheets: int | None
    area_m2: str | None
    billable_area_m2: str | None
    priced_at: datetime


class OrderLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    description: str
    copies: int
    colour_mode: str | None
    colour_mode_label: str | None
    # Some pages in colour: the colour pages ("1, 3, 7–9") and how many pages
    # the file has (shown to everyone: operators print them).
    colour_pages: str | None = None
    page_count: int | None = None
    # O1: "portrait" or "landscape"; null = Automatic (as the file is).
    orientation: str | None = None
    notes: str | None
    removed_at: datetime | None
    # Only for viewers with pricing.view (absent otherwise); null = not priced yet.
    price: LinePriceOut | None = None


class StatusOptionOut(BaseModel):
    status: str
    label: str
    reason_required: bool


class AllowedOut(BaseModel):
    edit: bool
    edit_requires_reason: bool
    cancel: bool
    statuses: list[StatusOptionOut]
    accept: bool  # a customer portal order this viewer may accept now
    delete: bool = False  # C2: never paid, and this viewer may delete it
    lines_locked: bool = False  # T1: printed; this viewer can't change prices, copies or lines
    reject: bool = False  # an untouched portal order this viewer may reject


class NextFileOut(BaseModel):
    id: uuid.UUID
    name: str
    ready: bool  # prepared and printable now (else waiting for preparation)


class OrderProgressOut(BaseModel):
    """Where the order stands in the guided workflow (worked out from its
    records, never stored). Amounts only for viewers with pricing.view;
    everyone sees whether it is fully paid (owner's decision: operators may
    know an order is paid, not how much it cost)."""

    stage: Literal["accept", "review", "print", "checkout", "complete", "ready", "collected", "cancelled"]
    needs_acceptance: bool  # portal orders; desk orders skip the Accept stage
    files_required: int
    files_printed: int
    is_priced: bool
    fully_paid: bool
    ready_at: datetime | None
    # The next required file to print; only for viewers with documents.view.
    next_file: NextFileOut | None = None
    # Only for viewers with pricing.view (absent otherwise).
    total_pesewas: int | None = None
    paid_pesewas: int | None = None
    balance_pesewas: int | None = None
    balance: str | None = None
    # A1: paid money waits for the Owner/Admin's check (only for viewers with pricing.view).
    money_state: Literal["checked", "not_found", "awaiting_check"] | None = None


class PortalRequestOut(BaseModel):
    """Where a customer portal order came from."""

    reference: str
    customer_name: str  # as the customer typed it
    # Only for viewers allowed to see customer details (not operators).
    phone: str | None
    submitted_at: datetime | None


class OrderSummaryOut(BaseModel):
    id: uuid.UUID
    order_number: str
    status: str
    status_label: str
    is_urgent: bool
    due_date: date | None
    customer: CustomerRef | None
    walk_in_name: str | None
    source: str  # "desk" or "portal"
    online: bool = False  # W-series: sent through the online portal (pays and prints like a Wi-Fi order)
    awaiting_acceptance: bool  # a portal order nobody has accepted yet
    deleted: bool = False  # C2: only listed when the Owner asks to see deleted orders
    line_count: int
    total_copies: int
    version: int
    created_at: datetime
    updated_at: datetime
    # Only for viewers with pricing.view (absent otherwise); null = not fully priced.
    total_pesewas: int | None = None
    total: str | None = None


class OrderListResponse(BaseModel):
    orders: list[OrderSummaryOut]
    total: int
    limit: int
    offset: int


class AdjustmentOut(BaseModel):
    id: uuid.UUID
    kind: str
    kind_label: str
    basis_points: int | None
    percent: str | None
    amount_pesewas: int | None  # as entered (fixed amounts only)
    # Effect on the order now: negative for discounts. Null once voided or
    # while the order is not fully priced.
    effect_pesewas: int | None
    effect: str | None
    reason: str
    created_by: EmployeeRef
    created_at: datetime
    voided_at: datetime | None
    voided_by: EmployeeRef | None
    void_reason: str | None


class OrderPricingOut(BaseModel):
    is_priced: bool  # every active line priced; totals are null otherwise
    unpriced_lines: int
    subtotal_pesewas: int | None
    subtotal: str | None
    adjustments_pesewas: int | None
    adjustments_total: str | None
    taxes: list[TaxAmountOut]
    tax_pesewas: int | None
    total_pesewas: int | None
    total: str | None
    adjustments: list[AdjustmentOut]  # voided ones included
    can_adjust: bool  # open, priced, and this viewer has orders.adjust
    adjust_unlimited: bool  # no cashier limit for this viewer


class NotificationOut(BaseModel):
    method: Literal["sms"]
    sent_at: datetime
    sent_by: str | None


class DeletedOut(BaseModel):
    deleted_at: datetime
    deleted_by: EmployeeRef | None
    reason: str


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
    created_by: EmployeeRef | None  # null: sent by the customer from the portal
    source: str  # "desk" or "portal"
    online: bool = False  # W-series: sent through the online portal (pays and prints like a Wi-Fi order)
    # W3: the MoMo transaction ID the online customer typed (staff check it, then record the payment).
    momo_claim_id: str | None = None
    momo_claim_at: datetime | None = None
    accepted_at: datetime | None
    # Portal orders: how the customer said they will pay ("cash" or
    # "mobile_money"); staff still record the payment itself.
    payment_choice: str | None
    accepted_by: EmployeeRef | None
    portal: PortalRequestOut | None  # portal orders only
    version: int
    created_at: datetime
    updated_at: datetime
    lines: list[OrderLineOut]  # active lines first by number, then removed ones
    allowed: AllowedOut
    progress: OrderProgressOut
    # G5: staff confirmed they told the customer it is ready (null until then).
    notification: NotificationOut | None
    # C2: a deleted order (only the Owner/Admin can still open it from the list).
    deleted: DeletedOut | None = None
    # Only for viewers with pricing.view (absent otherwise).
    pricing: OrderPricingOut | None = None


class OrderEventOut(BaseModel):
    id: uuid.UUID
    event_type: str
    from_status: str | None
    to_status: str | None
    reason: str | None
    details: dict[str, Any] | None
    employee: EmployeeRef | None  # null: the customer sent the order from the portal
    occurred_at: datetime


class OrderHistoryResponse(BaseModel):
    events: list[OrderEventOut]


class SummaryChargeOut(BaseModel):
    label: str
    quantity: str
    unit: str
    unit_price: str | None
    amount: str


class SummaryLineOut(BaseModel):
    line_no: int
    description: str
    copies: int
    service_name: str | None
    charges: list[SummaryChargeOut]
    subtotal: str | None


class SummaryAdjustmentOut(BaseModel):
    label: str  # "Discount (10 %)", "Discount", "Surcharge"; never the reason
    amount: str  # signed: "-5.00" or "3.00"


class PriceSummaryOut(BaseModel):
    """What the customer may be told: no reasons, notes, phone numbers or
    staff names."""

    order_number: str
    customer_name: str | None
    status_label: str
    is_priced: bool
    lines: list[SummaryLineOut]
    subtotal: str | None
    adjustments: list[SummaryAdjustmentOut]
    taxes: list[TaxAmountOut]
    total: str | None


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


def _shows_prices(permissions: Collection[Permission]) -> bool:
    return Permission.PRICING_VIEW in permissions


def _amount(pesewas: int | None) -> str | None:
    return None if pesewas is None else money.format_amount(pesewas)


def _mm_to_metres(mm: int | None) -> str | None:
    return None if mm is None else _plain(Decimal(mm) / 1000)


def _line_price_out(line: OrderLine) -> LinePriceOut | None:
    breakdown = order_pricing.breakdown_of(line)
    if breakdown is None or line.pricing_inputs is None:
        return None
    assert line.service_id and line.price_list_version_id and line.subtotal_pesewas is not None and line.priced_at
    inputs = order_pricing.inputs_from_json(line.pricing_inputs)
    return LinePriceOut(
        service_id=line.service_id,
        service_name=breakdown["service_name"],
        price_list_version_id=line.price_list_version_id,
        price_list_version_no=breakdown["price_list_version_no"],
        inputs=LinePricingOut(
            service_id=inputs.service_id,
            selections=inputs.selections,
            quantity=None if inputs.quantity is None else _plain(inputs.quantity),
            pages=inputs.pages,
            sides=inputs.sides,
            width_m=_mm_to_metres(inputs.width_mm),
            height_m=_mm_to_metres(inputs.height_mm),
            addons=[{"key": a.key, "quantity": _plain(a.quantity)} for a in inputs.addons],
            colour_pages=inputs.colour_pages,
            orientation=inputs.orientation,
        ),
        charges=[
            ChargeOut(
                kind=c["kind"],
                label=c["label"],
                quantity=_plain(Decimal(c["quantity"])),
                unit=c["unit"],
                unit_price_pesewas=c["unit_price_pesewas"],
                amount_pesewas=c["amount_pesewas"],
                amount=money.format_amount(c["amount_pesewas"]),
                includes=c["includes"],
            )
            for c in breakdown["charges"]
        ],
        subtotal_pesewas=line.subtotal_pesewas,
        subtotal=money.format_amount(line.subtotal_pesewas),
        printed_sides=breakdown["printed_sides"],
        sheets=breakdown["sheets"],
        area_m2=None if breakdown["area_mm2"] is None else _m2(breakdown["area_mm2"]),
        billable_area_m2=None if breakdown["billable_area_mm2"] is None else _m2(breakdown["billable_area_mm2"]),
        priced_at=line.priced_at,
    )


def _line_out(line: OrderLine, permissions: Collection[Permission]) -> OrderLineOut:
    inputs = order_pricing.inputs_from_json(line.pricing_inputs) if line.pricing_inputs else None
    colour_pages = inputs.colour_page_numbers if inputs else None
    out = OrderLineOut(
        id=line.id,
        line_no=line.line_no,
        description=line.description,
        copies=line.copies,
        colour_mode=line.colour_mode,
        colour_mode_label=(
            "Some pages in colour"
            if colour_pages
            else COLOUR_MODE_LABELS[line.colour_mode] if line.colour_mode else None
        ),
        colour_pages=page_sets.label(colour_pages) if colour_pages else None,
        page_count=inputs.pages if inputs else None,
        orientation=inputs.orientation if inputs else None,
        notes=line.notes,
        removed_at=line.removed_at,
    )
    if _shows_prices(permissions):
        out.price = _line_price_out(line)
    return out


def _taxes_out(order: Order) -> list[TaxAmountOut]:
    if not order.tax_breakdown:
        return []
    return [
        TaxAmountOut(
            name=t["name"],
            rate_basis_points=t["rate_basis_points"],
            amount_pesewas=t["amount_pesewas"],
            amount=money.format_amount(t["amount_pesewas"]),
        )
        for t in json.loads(order.tax_breakdown)
    ]


def _effect(order: Order, adjustment: OrderAdjustment) -> int | None:
    if not adjustment.is_active or order.subtotal_pesewas is None:
        return None
    return order_pricing.adjustment_amount(adjustment, order.subtotal_pesewas)


def _pricing_out(detail: order_service.OrderDetail, permissions: Collection[Permission]) -> OrderPricingOut:
    order = detail.order
    names = detail.employee_names

    def ref(employee_id: uuid.UUID | None) -> EmployeeRef | None:
        return None if employee_id is None else EmployeeRef(id=employee_id, full_name=names.get(employee_id, ""))

    adjustments = []
    for a in detail.adjustments:
        effect = _effect(order, a)
        created_by = ref(a.employee_id)
        assert created_by is not None
        adjustments.append(
            AdjustmentOut(
                id=a.id,
                kind=a.kind,
                kind_label=KIND_LABELS[a.kind],
                basis_points=a.basis_points,
                percent=None if a.basis_points is None else money.format_percent(a.basis_points),
                amount_pesewas=a.amount_pesewas,
                effect_pesewas=effect,
                effect=_amount(effect),
                reason=a.reason,
                created_by=created_by,
                created_at=a.created_at,
                voided_at=a.voided_at,
                voided_by=ref(a.voided_by_employee_id),
                void_reason=a.void_reason,
            )
        )
    active = [line for line in detail.lines if not line.is_removed]
    is_priced = order.total_pesewas is not None
    return OrderPricingOut(
        is_priced=is_priced,
        unpriced_lines=sum(1 for line in active if not line.is_priced),
        subtotal_pesewas=order.subtotal_pesewas,
        subtotal=_amount(order.subtotal_pesewas),
        adjustments_pesewas=order.adjustments_pesewas,
        adjustments_total=_amount(order.adjustments_pesewas),
        taxes=_taxes_out(order),
        tax_pesewas=order.tax_pesewas,
        total_pesewas=order.total_pesewas,
        total=_amount(order.total_pesewas),
        adjustments=adjustments,
        can_adjust=order.is_open and is_priced and Permission.ORDERS_ADJUST in permissions,
        adjust_unlimited=Permission.ORDERS_ADJUST_UNLIMITED in permissions,
    )


def summary_out(item: order_service.OrderSummary, permissions: Collection[Permission]) -> OrderSummaryOut:
    order = item.order
    out = OrderSummaryOut(
        id=order.id,
        order_number=order.order_number,
        status=order.status,
        status_label=STATUS_LABELS[order.status],
        is_urgent=order.is_urgent,
        due_date=order.due_date,
        customer=_customer_ref(item.customer, permissions),
        walk_in_name=order.walk_in_name,
        source=order.source,
        online=order.online,
        awaiting_acceptance=order.awaiting_acceptance,
        deleted=order.deleted_at is not None,
        line_count=item.line_count,
        total_copies=item.total_copies,
        version=order.version,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )
    if _shows_prices(permissions):
        out.total_pesewas = order.total_pesewas
        out.total = _amount(order.total_pesewas)
    return out


def _employee_ref(employee: Any) -> EmployeeRef | None:
    return EmployeeRef(id=employee.id, full_name=employee.full_name) if employee is not None else None


def _portal_out(detail: order_service.OrderDetail, permissions: Collection[Permission]) -> PortalRequestOut | None:
    request = detail.portal_request
    if request is None:
        return None
    return PortalRequestOut(
        reference=request.reference,
        customer_name=request.customer_name,
        phone=request.phone if Permission.CUSTOMERS_VIEW in permissions else None,
        submitted_at=request.submitted_at,
    )


def _progress_out(detail: order_service.OrderDetail, permissions: Collection[Permission]) -> OrderProgressOut:
    progress = detail.progress
    assert progress is not None  # every OrderDetail is built with its progress
    out = OrderProgressOut(
        stage=progress.stage,  # type: ignore[arg-type]
        needs_acceptance=progress.needs_acceptance,
        files_required=progress.files_required,
        files_printed=progress.files_printed,
        is_priced=progress.is_priced,
        fully_paid=progress.fully_paid,
        ready_at=progress.ready_at,
    )
    if Permission.DOCUMENTS_VIEW in permissions and progress.next_file_id is not None:
        out.next_file = NextFileOut(
            id=progress.next_file_id, name=progress.next_file_name or "", ready=progress.next_file_ready
        )
    if _shows_prices(permissions):
        out.total_pesewas = progress.total_pesewas
        out.paid_pesewas = progress.paid_pesewas
        out.balance_pesewas = progress.balance_pesewas
        out.balance = _amount(progress.balance_pesewas)
        out.money_state = progress.money_state  # type: ignore[assignment]
    return out


def _order_out(detail: order_service.OrderDetail, permissions: Collection[Permission]) -> OrderOut:
    order = detail.order
    allowed = order_service.allowed_actions(
        order, permissions, was_printed=detail.was_printed, has_payments=detail.has_payments
    )
    lines = sorted(detail.lines, key=lambda line: (line.is_removed, line.line_no))
    out = OrderOut(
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
        created_by=_employee_ref(detail.created_by),
        source=order.source,
        online=order.online,
        momo_claim_id=order.momo_claim_id,
        momo_claim_at=order.momo_claim_at,
        accepted_at=order.accepted_at,
        payment_choice=order.payment_choice,
        accepted_by=_employee_ref(detail.accepted_by),
        portal=_portal_out(detail, permissions),
        version=order.version,
        created_at=order.created_at,
        updated_at=order.updated_at,
        lines=[_line_out(line, permissions) for line in lines],
        allowed=AllowedOut(
            edit=allowed.edit,
            edit_requires_reason=allowed.edit_requires_reason,
            cancel=allowed.cancel,
            statuses=[
                StatusOptionOut(status=o.status, label=STATUS_LABELS[o.status], reason_required=o.reason_required)
                for o in allowed.statuses
            ],
            accept=allowed.accept,
            delete=order_service.may_delete(detail, permissions),
            lines_locked=allowed.lines_locked,
            reject=allowed.reject,
        ),
        progress=_progress_out(detail, permissions),
        notification=(
            NotificationOut(
                method=detail.notification.method,
                sent_at=detail.notification.sent_at,
                sent_by=detail.notification.sent_by,
            )
            if detail.notification is not None
            else None
        ),
    )
    if order.deleted_at is not None:
        out.deleted = DeletedOut(
            deleted_at=order.deleted_at, deleted_by=_employee_ref(detail.deleted_by), reason=order.delete_reason or ""
        )
    if _shows_prices(permissions):
        out.pricing = _pricing_out(detail, permissions)
    return out


def _line_pricing(body: LinePricingIn | None) -> order_pricing.LinePricingInput | None:
    """Turn the request into the service's input (text numbers parsed
    exactly; never floats)."""
    if body is None:
        return None
    quantity = (
        None
        if body.quantity is None
        else money.parse_decimal(
            body.quantity, what="quantity", max_decimals=2, minimum=Decimal("0.01"), maximum=Decimal(engine.MAX_QUANTITY)
        )
    )
    addons = tuple(
        engine.AddonRequest(
            key=addon.key,
            quantity=money.parse_decimal(
                addon.quantity,
                what="quantity of the extra",
                max_decimals=METRE_DECIMALS,
                minimum=Decimal("0.001"),
                maximum=engine.MAX_ADDON_METRES * 10,
            ),
        )
        for addon in body.addons
    )
    return order_pricing.LinePricingInput(
        service_id=body.service_id,
        selections=dict(body.selections),
        pages=body.pages,
        sides=body.sides,
        width_mm=_metres_to_mm(body.width_m, "width"),
        height_mm=_metres_to_mm(body.height_m, "height"),
        quantity=quantity,
        addons=addons,
        colour_pages=body.colour_pages,
        orientation=body.orientation,
    )


def _line_input(body: LineIn) -> order_service.LineInput:
    return order_service.LineInput(
        body.description, body.copies, body.colour_mode, body.notes, pricing=_line_pricing(body.pricing)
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


@router.get("", response_model=OrderListResponse, response_model_exclude_unset=True)
def list_orders(
    request: Request,
    response: Response,
    q: Annotated[str | None, Query(max_length=order_service.SEARCH_MAX_LENGTH)] = None,
    status: Annotated[list[StatusName] | None, Query()] = None,
    urgent: bool | None = None,
    due_before: date | None = None,
    customer_id: uuid.UUID | None = None,
    source: Literal["desk", "portal"] | None = None,
    awaiting_acceptance: bool | None = None,
    include_deleted: bool = False,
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
            source=source,
            awaiting_acceptance=awaiting_acceptance,
            include_deleted=include_deleted,
            sort=sort,
            limit=limit,
            offset=offset,
        )
    return list_response(page, auth.permissions, limit, offset)


@router.post("", response_model=OrderOut, status_code=201, response_model_exclude_unset=True)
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
            walk_in_phone=body.walk_in_phone,
            customer_notes=body.customer_notes,
            due_date=body.due_date,
            is_urgent=body.is_urgent,
            lines=[_line_input(line) for line in body.lines],
        )
    return _order_out(detail, auth.permissions)


@router.get("/{order_id}", response_model=OrderOut, response_model_exclude_unset=True)
def get_order(
    order_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.ORDERS_VIEW)
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        return _order_out(order_service.get_order(_database(request), auth.permissions, order_id), auth.permissions)


@router.patch("/{order_id}", response_model=OrderOut, response_model_exclude_unset=True)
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


@router.post("/{order_id}/lines", response_model=OrderOut, response_model_exclude_unset=True)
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
            _line_input(body),
            version=body.version,
            reason=body.reason,
        )
    return _order_out(detail, auth.permissions)


@router.patch("/{order_id}/lines/{line_id}", response_model=OrderOut, response_model_exclude_unset=True)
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
            pricing=_line_pricing(body.pricing),
            **extra,
        )
    return _order_out(detail, auth.permissions)


@router.post(
    "/{order_id}/lines/{line_id}/price-from-files", response_model=OrderOut, response_model_exclude_unset=True
)
def price_line_from_files(
    order_id: uuid.UUID,
    line_id: uuid.UUID,
    body: PriceFromFilesRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_MANAGE),
) -> OrderOut:
    """T3: price a line with the pages counted from its files (pen drive or this PC), never typed."""
    _no_store(response)
    pricing = _line_pricing(body.pricing)
    assert pricing is not None
    with translate_service_errors():
        detail = order_service.price_line_from_files(
            _database(request), auth, order_id, line_id, version=body.version, reason=body.reason, pricing=pricing
        )
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/lines/{line_id}/remove", response_model=OrderOut, response_model_exclude_unset=True)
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


@router.post("/{order_id}/status", response_model=OrderOut, response_model_exclude_unset=True)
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


@router.post("/{order_id}/accept", response_model=OrderOut, response_model_exclude_unset=True)
def accept_order(
    order_id: uuid.UUID,
    body: AcceptRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_UPDATE_STATUS),
) -> OrderOut:
    """Accept an order a customer sent from the portal (status unchanged)."""
    _no_store(response)
    with translate_service_errors():
        detail = order_service.accept_order(_database(request), auth, order_id, version=body.version)
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/customer-notified", response_model=OrderOut, response_model_exclude_unset=True)
def customer_notified(
    order_id: uuid.UUID,
    body: NotifiedRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_UPDATE_STATUS),
) -> OrderOut:
    """Record that staff told the customer the order is ready (G5). The
    service also requires customers.view, since the phone number is shown."""
    _no_store(response)
    with translate_service_errors():
        detail = order_service.record_customer_notified(_database(request), auth, order_id, method=body.method)
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/cancel", response_model=OrderOut, response_model_exclude_unset=True)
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


@router.post("/{order_id}/reject", response_model=OrderOut, response_model_exclude_unset=True)
def reject_portal_order(
    order_id: uuid.UUID,
    body: CancelRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PORTAL_REVIEW),
) -> OrderOut:
    """Reject a customer's portal order nobody accepted yet (no payment, nothing printed)."""
    _no_store(response)
    with translate_service_errors():
        detail = order_service.reject_portal_order(
            _database(request), auth, order_id, version=body.version, reason=body.reason
        )
    return _order_out(detail, auth.permissions)


@router.post("/{order_id}/delete", response_model=OrderOut, response_model_exclude_unset=True)
def delete_order(
    order_id: uuid.UUID,
    body: CancelRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_CANCEL),
) -> OrderOut:
    """C2: delete an unwanted, unpaid order (hidden with a reason; nothing erased)."""
    _no_store(response)
    with translate_service_errors():
        detail = order_service.delete_order(_database(request), auth, order_id, version=body.version, reason=body.reason)
    return _order_out(detail, auth.permissions)


@router.get("/{order_id}/history", response_model=OrderHistoryResponse)
def order_history(
    order_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.ORDERS_VIEW)
) -> OrderHistoryResponse:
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
                employee=_employee_ref(e.employee),
                occurred_at=e.event.occurred_at,
            )
            for e in entries
        ]
    )


# --- adjustments and the customer's price summary (Phase 6) ----------------------------------------


@router.post("/{order_id}/adjustments", response_model=OrderOut, response_model_exclude_unset=True)
def add_adjustment(
    order_id: uuid.UUID,
    body: AdjustmentRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_ADJUST),
) -> OrderOut:
    """A discount or surcharge with a reason. Above the cashier limit, and
    for fixed amounts and surcharges, the answer is 403 ``owner_admin_required``:
    an Owner/Admin must sign in on their own account and add it (decision 13)."""
    _no_store(response)
    with translate_service_errors():
        values: dict[str, int | None]
        if body.kind == PERCENT_DISCOUNT:
            if body.amount is not None or body.percent is None:
                raise ApiError(422, "Enter the discount as a percentage.", code="invalid_adjustment")
            values = {"basis_points": money.parse_percent(body.percent)}
        else:
            if body.percent is not None or body.amount is None:
                raise ApiError(422, "Enter the amount in cedis.", code="invalid_adjustment")
            values = {"amount_pesewas": money.parse_amount(body.amount)}
        detail = adjustment_service.add_adjustment(
            _database(request),
            auth,
            order_id,
            version=body.version,
            kind=body.kind,
            reason=body.reason,
            **values,
        )
    return _order_out(detail, auth.permissions)


@router.post(
    "/{order_id}/adjustments/{adjustment_id}/void", response_model=OrderOut, response_model_exclude_unset=True
)
def void_adjustment(
    order_id: uuid.UUID,
    adjustment_id: uuid.UUID,
    body: VoidAdjustmentRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_ADJUST),
) -> OrderOut:
    _no_store(response)
    with translate_service_errors():
        detail = adjustment_service.void_adjustment(
            _database(request),
            auth,
            order_id,
            adjustment_id,
            version=body.version,
            reason=body.reason,
        )
    return _order_out(detail, auth.permissions)


@router.get("/{order_id}/price-summary", response_model=PriceSummaryOut)
def price_summary(
    order_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.PRICING_VIEW)
) -> PriceSummaryOut:
    """The order's prices as the customer may see them (no reasons, notes,
    phone numbers or staff names)."""
    _no_store(response)
    with translate_service_errors():
        detail = order_service.get_order(_database(request), auth.permissions, order_id)
    order = detail.order
    lines = []
    for line in detail.lines:
        if line.is_removed:
            continue
        breakdown = order_pricing.breakdown_of(line)
        lines.append(
            SummaryLineOut(
                line_no=line.line_no,
                description=line.description,
                copies=line.copies,
                service_name=breakdown["service_name"] if breakdown else None,
                charges=[
                    SummaryChargeOut(
                        label=c["label"],
                        quantity=_plain(Decimal(c["quantity"])),
                        unit=c["unit"],
                        unit_price=_amount(c["unit_price_pesewas"]),
                        amount=money.format_amount(c["amount_pesewas"]),
                    )
                    for c in (breakdown["charges"] if breakdown else [])
                ],
                subtotal=_amount(line.subtotal_pesewas),
            )
        )
    adjustments = []
    for a in detail.adjustments:
        effect = _effect(order, a)
        if effect is None:
            continue
        label = KIND_LABELS[a.kind]
        if a.basis_points is not None:
            label = f"{label} ({money.format_percent(a.basis_points)} %)"
        sign = "-" if effect < 0 else ""
        adjustments.append(SummaryAdjustmentOut(label=label, amount=sign + money.format_amount(abs(effect))))
    return PriceSummaryOut(
        order_number=order.order_number,
        customer_name=detail.customer.full_name if detail.customer else order.walk_in_name,
        status_label=STATUS_LABELS[order.status],
        is_priced=order.total_pesewas is not None,
        lines=lines,
        subtotal=_amount(order.subtotal_pesewas),
        adjustments=adjustments,
        taxes=_taxes_out(order),
        total=_amount(order.total_pesewas),
    )
