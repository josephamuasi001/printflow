"""Staff routes for the customer upload portal: /api/v1/portal/... (Phase 7 M3).

| Route                                   | Permission     |
|-----------------------------------------|----------------|
| GET  /portal/status                     | portal.review  |
| GET  /portal/qr.svg                     | portal.review  |
| PUT  /portal/settings                   | portal.manage  |
| PUT  /portal/print-options              | portal.manage  |
| PUT  /portal/payment-details            | portal.manage  |
| POST /portal/settings/new-key           | portal.manage  |
| PUT  /portal/services/{service_id}      | portal.manage  |
| GET  /portal/requests?status=...        | portal.review  |
| GET  /portal/requests/{id}              | portal.review  |
| POST /portal/requests/{id}/review       | portal.review  |
| POST /portal/requests/{id}/accept       | portal.review (+ orders.manage, checked by the service) |
| POST /portal/requests/{id}/reject       | portal.review  |

These run on the employee API (127.0.0.1, token, session) like every other
staff route; the customer-facing portal is a different app on a different
listener (backend/app/portal/). A request's files are read through the
normal /api/v1/documents/{id}/... routes (portal.review holders can see a
request's documents before it is accepted).

Phase 12: customers' requests become orders by themselves (see
/api/v1/orders, ``source=portal``). The Owner/Admin chooses the printing
service and lamination extra customers order with (PUT /portal/print-options);
the status says whether ordering from phones works now and, if not, why.
The shop's MoMo number and account name (PUT /portal/payment-details) are
shown to customers who choose to pay by Mobile Money; staff still record
every payment themselves (Phase 9 payments).
The request review routes remain for requests sent before Phase 12.

Responses are no-store: they contain customers' names and phone numbers.
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import date, datetime
from typing import Annotated, Literal

import segno
from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.models import portal as model
from backend.app.services import money
from backend.app.services.portal import review
from backend.app.services.portal import network as portal_network
from backend.app.services.portal import settings as portal_settings

router = APIRouter(prefix="/portal", tags=["portal"])


# --- bodies --------------------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsRequest(_Body):
    enabled: StrictBool
    host: Annotated[str, Field(max_length=45)] | None = None
    port: StrictInt = portal_settings.DEFAULT_PORT


class ServiceVisibleRequest(_Body):
    visible: StrictBool


class PrintOptionsRequest(_Body):
    # None turns ordering from phones off.
    service_id: uuid.UUID | None = None
    # The key of the service's flat-fee extra used for lamination; None: no lamination.
    lamination_addon: Annotated[str, Field(min_length=1, max_length=60)] | None = None


class PaymentDetailsRequest(_Body):
    # Both empty (or null): MoMo is not offered to portal customers.
    momo_number: Annotated[str, Field(max_length=30)] | None = None
    momo_name: Annotated[str, Field(max_length=100)] | None = None


class AcceptLineIn(_Body):
    item_id: uuid.UUID
    description: Annotated[str, Field(max_length=500)] | None = None
    copies: StrictInt | None = None
    colour_mode: Annotated[str, Field(max_length=20)] | None = None
    notes: Annotated[str, Field(max_length=2000)] | None = None
    use_customer_choices: StrictBool = True


class AcceptRequest(_Body):
    customer: Literal["existing", "new", "walk_in"]
    customer_id: uuid.UUID | None = None
    full_name: Annotated[str, Field(max_length=200)] | None = None
    phone: Annotated[str, Field(max_length=60)] | None = None
    lines: Annotated[list[AcceptLineIn], Field(max_length=100)] = []
    due_date: date | None = None
    is_urgent: StrictBool = False


class RejectRequest(_Body):
    message: Annotated[str, Field(max_length=1000)]


# --- responses -------------------------------------------------------------------------------------


class StatusOut(BaseModel):
    enabled: bool
    running: bool
    host: str | None
    port: int
    url: str | None  # the address customers use NOW (what the QR code below holds)
    error: str | None
    addresses: list[str]
    # P4: the PC got a new address on the same Wi-Fi and the portal followed
    # it, so a QR code printed for the saved address no longer works.
    listening_host: str | None
    qr_outdated: bool
    # Windows treats the portal's Wi-Fi as a "Public" network, where the
    # firewall usually blocks phones (read only; staff change it in Windows).
    network_public: bool = False
    network_name: str | None = None
    # Phase 12: what customers order with, and whether that works now.
    print_service_id: uuid.UUID | None
    lamination_addon: str | None
    ordering_available: bool
    ordering_problem: str | None  # for staff: why customers cannot order now
    momo_number: str | None  # the shop's MoMo number shown to customers
    momo_name: str | None


class ServiceVisibleOut(BaseModel):
    id: uuid.UUID
    name: str
    portal_visible: bool


class CustomerMatchOut(BaseModel):
    id: uuid.UUID
    full_name: str
    phone: str


class ItemOut(BaseModel):
    id: uuid.UUID
    name: str
    type: str
    type_label: str
    size_bytes: int
    page_count: int | None
    customer_pages: int | None
    document_id: uuid.UUID | None
    document_status: str | None
    preview_pages: int
    service_id: uuid.UUID | None
    service_name: str | None
    copies: int
    pricing_inputs: dict[str, object] | None
    note: str | None
    estimate_pesewas: int | None
    estimate: str | None
    unpriced_reason: str | None


class RequestOut(BaseModel):
    id: uuid.UUID
    reference: str
    status: str
    status_label: str
    customer_name: str
    phone: str
    customer_note: str | None
    submitted_at: datetime | None
    estimate_pesewas: int | None
    estimate: str | None
    estimate_is_final: bool = False
    unpriced_items: int | None
    reviewed_by: str | None
    reviewed_at: datetime | None
    decided_by: str | None
    decided_at: datetime | None
    rejection_message: str | None
    order_id: uuid.UUID | None
    order_number: str | None
    items: list[ItemOut]
    same_phone_customers: list[CustomerMatchOut]


class RequestListOut(BaseModel):
    requests: list[RequestOut]


def _ghs(pesewas: int | None) -> str | None:
    return None if pesewas is None else f"GHS {money.format_amount(pesewas)}"


def _request_out(view: review.RequestView) -> RequestOut:
    s = view.submission
    return RequestOut(
        id=s.id,
        reference=s.reference,
        status=s.status,
        status_label=model.STATUS_LABELS[s.status],
        customer_name=s.customer_name,
        phone=s.phone,
        customer_note=s.customer_note,
        submitted_at=s.submitted_at,
        estimate_pesewas=s.estimate_pesewas,
        estimate=_ghs(s.estimate_pesewas),
        unpriced_items=s.unpriced_items,
        reviewed_by=view.reviewed_by,
        reviewed_at=s.reviewed_at,
        decided_by=view.decided_by,
        decided_at=s.decided_at,
        rejection_message=s.rejection_message,
        order_id=s.order_id,
        order_number=view.order_number,
        items=[
            ItemOut(
                id=entry.item.id,
                name=entry.item.original_name,
                type=entry.item.detected_type,
                type_label=doc.TYPE_LABELS[entry.item.detected_type],
                size_bytes=entry.item.size_bytes,
                page_count=entry.item.page_count,
                customer_pages=entry.item.customer_pages,
                document_id=entry.item.document_id,
                document_status=entry.document.status if entry.document else None,
                preview_pages=(entry.document.preview_pages or 0) if entry.document else 0,
                service_id=entry.item.service_id,
                service_name=entry.service_name,
                copies=entry.item.copies,
                pricing_inputs=json.loads(entry.item.pricing_inputs) if entry.item.pricing_inputs else None,
                note=entry.item.note,
                estimate_pesewas=entry.item.estimate_pesewas,
                estimate=_ghs(entry.item.estimate_pesewas),
                unpriced_reason=entry.item.unpriced_reason,
            )
            for entry in view.items
        ],
        same_phone_customers=[CustomerMatchOut(id=c.id, full_name=c.full_name, phone=c.phone) for c in view.same_phone],
    )


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _status(request: Request) -> StatusOut:
    database = _database(request)
    current = portal_settings.get_settings(database)
    server = getattr(request.app.state, "portal_server", None)
    status = server.status() if server is not None else None
    problem = portal_settings.ordering_problem(database)
    listening = status.host if status and status.running else None
    profile = portal_network.profile_for(listening or current.host) if current.enabled else None
    return StatusOut(
        network_public=bool(profile and profile.is_public),
        network_name=profile.name if profile else None,
        enabled=current.enabled,
        running=bool(status and status.running),
        host=current.host,
        port=current.port,
        url=current.url_for(listening or current.host),
        error=status.error if status else None,
        addresses=portal_settings.local_addresses(),
        listening_host=listening,
        qr_outdated=listening is not None and current.host is not None and listening != current.host,
        print_service_id=current.print_service_id,
        lamination_addon=current.lamination_addon,
        ordering_available=problem is None,
        ordering_problem=problem,
        momo_number=current.momo_number,
        momo_name=current.momo_name,
    )


def _apply(request: Request) -> None:
    server = getattr(request.app.state, "portal_server", None)
    if server is not None:
        server.apply()


# --- settings ----------------------------------------------------------------------------------------


@router.get("/status", response_model=StatusOut)
def get_status(request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_REVIEW)) -> StatusOut:
    _no_store(response)
    return _status(request)


@router.get("/qr.svg")
def get_qr(request: Request, auth: AuthContext = require(Permission.PORTAL_REVIEW)) -> Response:
    """The portal's address as a QR code (SVG) for the counter."""
    current = portal_settings.get_settings(_database(request))
    server = getattr(request.app.state, "portal_server", None)
    status = server.status() if server is not None else None
    # P4: the address the portal really listens on (it may have followed the PC).
    url = current.url_for(status.host if status and status.running else current.host)
    if url is None:
        raise ApiError(409, "Set up the portal's address first.", code="portal_not_configured")
    out = io.BytesIO()
    segno.make_qr(url, error="m").save(out, kind="svg", scale=8, border=4, xmldecl=False)
    return Response(content=out.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.put("/settings", response_model=StatusOut)
def update_settings(
    body: SettingsRequest, request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_MANAGE)
) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        portal_settings.update_settings(_database(request), auth, enabled=body.enabled, host=body.host, port=body.port)
    _apply(request)
    return _status(request)


@router.put("/print-options", response_model=StatusOut)
def update_print_options(
    body: PrintOptionsRequest, request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_MANAGE)
) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        portal_settings.update_print_options(
            _database(request), auth, service_id=body.service_id, lamination_addon=body.lamination_addon
        )
    return _status(request)


@router.put("/payment-details", response_model=StatusOut)
def update_payment_details(
    body: PaymentDetailsRequest, request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_MANAGE)
) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        portal_settings.update_payment_details(
            _database(request), auth, momo_number=body.momo_number, momo_name=body.momo_name
        )
    return _status(request)


@router.post("/settings/new-key", response_model=StatusOut)
def new_access_key(request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_MANAGE)) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        portal_settings.rotate_access_key(_database(request), auth)
    return _status(request)


@router.put("/services/{service_id}", response_model=ServiceVisibleOut)
def set_service_visible(
    service_id: uuid.UUID,
    body: ServiceVisibleRequest,
    request: Request,
    auth: AuthContext = require(Permission.PORTAL_MANAGE),
) -> ServiceVisibleOut:
    with translate_service_errors():
        service = review.set_service_visible(_database(request), auth, service_id, body.visible)
    return ServiceVisibleOut(id=service.id, name=service.name, portal_visible=service.portal_visible)


# --- requests ----------------------------------------------------------------------------------------


@router.get("/requests", response_model=RequestListOut)
def list_requests(
    request: Request,
    response: Response,
    status: Annotated[str | None, Query(max_length=20)] = None,
    auth: AuthContext = require(Permission.PORTAL_REVIEW),
) -> RequestListOut:
    _no_store(response)
    with translate_service_errors():
        views = review.list_requests(_database(request), status=status)
    return RequestListOut(requests=[_request_out(v) for v in views])


@router.get("/requests/{request_id}", response_model=RequestOut)
def get_request(
    request_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_REVIEW)
) -> RequestOut:
    _no_store(response)
    with translate_service_errors():
        return _request_out(review.get_request(_database(request), request_id))


@router.post("/requests/{request_id}/review", response_model=RequestOut)
def start_review(
    request_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_REVIEW)
) -> RequestOut:
    _no_store(response)
    with translate_service_errors():
        return _request_out(review.start_review(_database(request), auth, request_id))


@router.post("/requests/{request_id}/accept", response_model=RequestOut)
def accept(
    request_id: uuid.UUID,
    body: AcceptRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PORTAL_REVIEW),
) -> RequestOut:
    _no_store(response)
    acceptance = review.Acceptance(
        customer_mode=body.customer,
        customer_id=body.customer_id,
        full_name=body.full_name,
        phone=body.phone,
        lines=tuple(
            review.AcceptLine(
                item_id=line.item_id,
                description=line.description,
                copies=line.copies,
                colour_mode=line.colour_mode,
                notes=line.notes,
                use_customer_choices=line.use_customer_choices,
            )
            for line in body.lines
        ),
        due_date=body.due_date,
        is_urgent=body.is_urgent,
    )
    with translate_service_errors():
        return _request_out(review.accept(_database(request), auth, request_id, acceptance))


@router.post("/requests/{request_id}/reject", response_model=RequestOut)
def reject(
    request_id: uuid.UUID,
    body: RejectRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PORTAL_REVIEW),
) -> RequestOut:
    _no_store(response)
    with translate_service_errors():
        return _request_out(review.reject(_database(request), auth, request_id, body.message))
