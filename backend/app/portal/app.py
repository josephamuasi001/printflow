"""The customer upload portal's API (Phase 7 M3): a SEPARATE app.

It runs on its own listener (backend/app/portal/server.py) on the PC's
address on the shop's Wi-Fi, never on the employee API's 127.0.0.1 port, and
contains none of the employee routes: nothing here can reach orders,
customers, prices, employees or settings except through the functions in
backend/app/services/portal/requests.py.

| Route                                        | Needs                      |
|----------------------------------------------|----------------------------|
| GET    /p/{key}/api/options                  | access key                 |
| POST   /p/{key}/api/requests                 | access key                 |
| GET    /p/{key}/api/request                  | access key + request token |
| POST   /p/{key}/api/request/files            | access key + request token |
| PUT    /p/{key}/api/request/files/{item_id}  | access key + request token |
| DELETE /p/{key}/api/request/files/{item_id}  | access key + request token |
| POST   /p/{key}/api/request/submit           | access key + request token |
| GET    /api/track                            | request token              |
| POST   /api/track/payment                    | request token              |
| POST   /api/track/momo                       | request token (online, W3) |
| GET    /p/{key}/                             | access key (upload page)   |
| GET    /t/                                   | nothing (tracking page)    |
| GET    /static/{file}                        | nothing (page assets)      |

- Access key: the random part of the address in the QR code. A wrong key
  answers 404, like a page that does not exist.
- Request token: the customer's private token, sent in the
  ``X-Portal-Token`` header (never in the address, so it never appears in
  logs). Tracking needs no access key: links keep working after the key is
  changed.
- Every response: no-store, nosniff, no referrer, no framing. API
  responses get a Content-Security-Policy that allows nothing; the HTML
  pages (M4) one that allows only this server's own scripts, styles and
  API: no inline code, no other sites.
- The pages are plain HTML, CSS and JavaScript in ``static`` (owner's
  decision: no build step, nothing loaded from the internet). The request
  token stays in the address's #fragment, which is never sent to a server.
- The Host header must be exactly ``<portal address>:<port>``.
- W-series: the SAME app also runs as the online portal (``online=``), on
  a second listener on 127.0.0.1 whose only client is cloudflared. There
  the keyed routes above live at ``/o/api/...`` with no access key, the page
  is ``/o/`` (``/`` redirects there), ``/p/{key}/...`` does not exist, the
  Host must be the shop's online address (or the current Quick Tunnel
  address in Test mode), the customer's address comes from Cloudflare's
  ``CF-Connecting-IP``, and requests get online limits (3 an hour per
  address, 20 waiting, 90 MB a file). Orders made there are ``online``.
- Phase 12: sending a request creates the order (see
  services/portal/requests.py). The customer sends back the total and price
  list version they were shown; a different price answers 409
  ``price_changed`` with the new prices (``error.details.request``).
- Logs show the route's pattern (``/p/{key}/api/request``), never the key,
  the token, names, phone numbers or file names.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app import __version__
from backend.app.api.v1 import documents as documents_api
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.core.config import Settings
from backend.app.core.errors import ApiError, error_response, register_error_handlers
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.models import portal as portal_model
from backend.app.services import money, order_pricing, page_sets
from backend.app.services import shop as shop_service
from backend.app.services.documents import isolation, storage
from backend.app.services.portal import print_options
from backend.app.services.portal import requests as portal_requests
from backend.app.services.portal import settings as portal_settings

logger = logging.getLogger("printflow.portal")

TOKEN_HEADER = "X-Portal-Token"
API_CSP = "default-src 'none'; frame-ancestors 'none'"
# D1: img-src also allows blob: so the page can show the first-page pictures it
# fetched itself (with the private token in a header, never in an address).
PAGE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}

STATIC_DIR = Path(__file__).parent / "static"
# Only these files are ever served (no paths from the request reach the disk).
STATIC_FILES = {
    "portal.css": "text/css; charset=utf-8",
    "common.js": "text/javascript; charset=utf-8",
    "portal.js": "text/javascript; charset=utf-8",
    "track.js": "text/javascript; charset=utf-8",
}


class PortalGuardMiddleware:
    """Host check, security headers and a request log line without secrets."""

    def __init__(self, app: ASGIApp, *, allowed_host: str | Callable[[str], bool]) -> None:
        self.app = app
        self._allowed = allowed_host if callable(allowed_host) else allowed_host.__eq__

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex[:16]
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status_code = 500

        async def send_with_headers(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                is_page = headers.get("content-type", "").startswith("text/html")
                headers["Content-Security-Policy"] = PAGE_CSP if is_page else API_CSP
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            if not self._allowed(Headers(scope=scope).get("host", "")):
                response = error_response(400, "Invalid host header", request_id, code="invalid_host")
                await response(scope, receive, send_with_headers)
                return
            await self.app(scope, receive, send_with_headers)
        finally:
            route = scope.get("route")
            pattern = getattr(route, "path", None) or "(no route)"
            logger.info(
                "portal %s %s -> %d (%.1f ms) request_id=%s",
                scope["method"],
                pattern,
                status_code,
                (time.perf_counter() - started) * 1000,
                request_id,
            )


# --- request and response bodies ---------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartRequest(_Body):
    full_name: Annotated[str, Field(max_length=200)]
    phone: Annotated[str, Field(max_length=60)]


class ChoicesIn(_Body):
    """How one file is printed (A4, standard paper). The service, paper and
    prices are decided by the shop, never sent by the customer."""

    colour: Annotated[str, Field(max_length=60)]
    sides: Literal["single", "double"]
    copies: StrictInt = 1
    laminate: StrictBool = False
    note: Annotated[str, Field(max_length=1000)] | None = None
    # K2 some pages in colour (with colour "colour"): e.g. "1, 3, 7-9".
    colour_pages: Annotated[str, Field(max_length=300)] | None = None
    # O1 page orientation; null = Automatic (as the file is). Free.
    orientation: Literal["portrait", "landscape"] | None = None


class SubmitRequest(_Body):
    message: Annotated[str, Field(max_length=1000)] | None = None
    # The price the customer was shown and confirms (from the last quote).
    quoted_total_pesewas: Annotated[StrictInt, Field(ge=0)]
    price_list_version: StrictInt


class ColourOut(BaseModel):
    key: str
    label: str


class SidesOut(BaseModel):
    key: str
    label: str


class LaminationOut(BaseModel):
    label: str
    price_pesewas: int
    price: str


class OptionsOut(BaseModel):
    available: bool
    message: str | None  # why ordering is not available now
    paper: str | None  # e.g. "A4"
    colours: list[ColourOut]
    sides: list[SidesOut]
    lamination: LaminationOut | None  # None: not offered now
    # K2: "Some pages in colour" can be chosen (the service has both colours).
    mixed_colour: bool = False
    max_files: int
    max_file_mb: int
    max_request_mb: int
    max_copies: int
    accepted_extensions: list[str]
    # D3: Mobile Money can be chosen before sending (both set, or both null: cash only).
    momo_number: str | None = None
    momo_name: str | None = None


class FileOut(BaseModel):
    id: uuid.UUID
    name: str
    type_label: str
    size_bytes: int
    page_count: int | None
    colour: str | None
    sides: str | None
    laminate: bool
    colour_pages: str | None = None  # K2: "1, 3, 7–9" when some pages are in colour
    orientation: str | None = None  # O1: "portrait" / "landscape"; null = Automatic
    copies: int
    note: str | None
    price_pesewas: int | None
    price: str | None
    unpriced_reason: str | None
    # D1: a small picture of the first page can be fetched (.../files/{id}/thumbnail).
    has_thumbnail: bool = False


class QuoteOut(BaseModel):
    total_pesewas: int
    total: str
    priced_files: int
    unpriced_files: int  # cannot be ordered as chosen
    counter_files: int  # Office and text files: priced by the shop after checking them
    counting_files: int  # P5: Office files whose pages the shop PC is counting now (wait to send)
    complete: bool  # every file priced or priced by the shop: the request can be sent
    # Send back with the request: if the price list changed meanwhile, the
    # customer sees the new price before anything is created.
    price_list_version: int | None


class DraftOut(BaseModel):
    reference: str
    status: str
    expires_at: datetime
    files: list[FileOut]
    quote: QuoteOut


class StartOut(DraftOut):
    # Shown once. The customer keeps it (the page stores it in the address's
    # #fragment, which browsers never send to the server).
    token: str


class PaymentChoiceRequest(_Body):
    method: Literal["cash", "mobile_money"]


class MomoClaimRequest(_Body):
    transaction_id: Annotated[str, Field(max_length=60)]


class PaymentOut(BaseModel):
    status: str  # "unpaid", "processing" or "paid"
    choice: str | None  # "cash" or "mobile_money"
    total_pesewas: int
    total: str
    paid_pesewas: int
    paid: str
    balance_pesewas: int
    balance: str
    momo_number: str | None  # the shop's MoMo number; None: MoMo not offered
    momo_name: str | None
    # W3: an online order, and the MoMo transaction ID the customer typed
    # (shown back to them only). It pays and prints like a Wi-Fi order.
    online: bool = False
    momo_claim_id: str | None = None


class ShopOut(BaseModel):
    """What the customer pages say about the shop (S3). Shown to anyone on
    the shop's Wi-Fi, like the sign above the counter: no secrets here."""

    name: str | None
    phone: str | None
    location: str | None
    colour: str  # D2: the shop's accent colour ("#RRGGBB"; PrintFlow orange by default)


class StepOut(BaseModel):
    key: Literal["received", "accepted", "printing", "paid", "ready"]
    label: str
    state: Literal["done", "current", "waiting"]
    detail: str | None


class PriceUpdateOut(BaseModel):
    before: str
    after: str


class TrackOut(BaseModel):
    reference: str
    status: str
    status_label: str
    submitted_at: datetime | None
    files: int
    total_pesewas: int | None
    total: str | None
    message: str | None
    order_number: str | None
    order_status: str | None
    # Files the shop still has to price; the total so far covers the others.
    counter_files: int
    payment: PaymentOut | None  # portal orders (not cancelled) only
    # The order's five steps (orders only; empty for requests and cancelled orders).
    progress: list[StepOut]
    # P7: the shop edited a file and updated its price ("GHS 1.50" -> "GHS 2.00").
    price_update: PriceUpdateOut | None = None


def _ghs(pesewas: int | None) -> str | None:
    return None if pesewas is None else f"GHS {money.format_amount(pesewas)}"


def _file_out(item: Any, documents_dir: Path | None = None) -> FileOut:
    chosen = None
    if item.pricing_inputs is not None:
        chosen = print_options.choices_of(order_pricing.inputs_from_json(item.pricing_inputs))
    return FileOut(
        id=item.id,
        name=item.original_name,
        type_label=doc.TYPE_LABELS[item.detected_type],
        size_bytes=item.size_bytes,
        page_count=item.page_count,
        colour=chosen.colour if chosen else None,
        sides=chosen.sides if chosen else None,
        laminate=chosen.laminate if chosen else False,
        colour_pages=(
            page_sets.label(page_sets.parse(chosen.colour_pages)) if chosen and chosen.colour_pages else None
        ),
        orientation=chosen.orientation if chosen else None,
        copies=item.copies,
        note=item.note,
        price_pesewas=item.estimate_pesewas,
        price=_ghs(item.estimate_pesewas),
        unpriced_reason=item.unpriced_reason,
        has_thumbnail=documents_dir is not None and (documents_dir / storage.PORTAL_THUMBNAILS / f"{item.id.hex}.png").is_file(),
    )


def _draft_out(view: portal_requests.DraftView, documents_dir: Path | None = None) -> dict[str, Any]:
    s = view.submission
    return {
        "reference": s.reference,
        "status": s.status,
        "expires_at": s.expires_at,
        "files": [_file_out(i, documents_dir) for i in view.items],
        "quote": QuoteOut(
            total_pesewas=view.estimate.total_pesewas,
            total=_ghs(view.estimate.total_pesewas) or "",
            priced_files=view.estimate.priced_items,
            unpriced_files=view.estimate.unpriced_items,
            counter_files=view.estimate.counter_items,
            counting_files=view.estimate.counting_items,
            complete=view.estimate.complete,
            price_list_version=view.estimate.version_no,
        ),
    }


def _track_out(view: portal_requests.TrackView) -> TrackOut:
    return TrackOut(
        reference=view.reference,
        status=view.status,
        status_label=view.status_label,
        submitted_at=view.submitted_at,
        files=view.files,
        total_pesewas=view.estimate_pesewas,
        total=_ghs(view.estimate_pesewas),
        message=view.message,
        order_number=view.order_number,
        order_status=view.order_status_label,
        counter_files=view.counter_files,
        payment=_payment_out(view.payment),
        progress=[
            StepOut(key=step.key, label=step.label, state=step.state, detail=step.detail)  # type: ignore[arg-type]
            for step in view.progress
        ],
        price_update=(
            PriceUpdateOut(before=_ghs(view.price_update[0]) or "", after=_ghs(view.price_update[1]) or "")
            if view.price_update
            else None
        ),
    )


def _payment_out(view: portal_requests.PaymentView | None) -> PaymentOut | None:
    if view is None:
        return None
    return PaymentOut(
        status=view.status,
        choice=view.choice,
        total_pesewas=view.total_pesewas,
        total=_ghs(view.total_pesewas) or "",
        paid_pesewas=view.paid_pesewas,
        paid=_ghs(view.paid_pesewas) or "",
        balance_pesewas=view.balance_pesewas,
        balance=_ghs(view.balance_pesewas) or "",
        momo_number=view.momo_number,
        momo_name=view.momo_name,
        online=view.online,
        momo_claim_id=view.momo_claim_id,
    )


def request_token(x_portal_token: Annotated[str | None, Header(max_length=100)] = None) -> str:
    if not x_portal_token:
        raise ApiError(404, "This request was not found.", code="not_found")
    return x_portal_token


Token = Annotated[str, Depends(request_token)]


# --- the app -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OnlineChannel:
    """W-series: this app is the ONLINE portal, reached only through the
    Cloudflare tunnel (its listener is on 127.0.0.1). ``allows_host`` says
    whether a Host header is the shop's online address (live) or the current
    test address; ``is_open`` whether online ordering is on right now."""

    allows_host: Callable[[str], bool]
    is_open: Callable[[], bool]


def _online_client(request: Request) -> str:
    """The customer's own address, which Cloudflare passes in
    CF-Connecting-IP. Trusted only here: the online listener accepts
    connections from this PC alone (cloudflared), never from the network."""
    raw = request.headers.get("cf-connecting-ip", "").strip()
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return "online-unknown"


def create_portal_app(
    settings: Settings,
    database: Database,
    *,
    host: str,
    port: int,
    wake_preparation: Callable[[], None] | None = None,
    online: OnlineChannel | None = None,
) -> FastAPI:
    app = FastAPI(title="PrintFlow portal", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.database = database
    register_error_handlers(app)
    documents_dir = settings.documents_dir

    def access_key(key: Annotated[str, Path_(max_length=100)]) -> None:
        current = portal_settings.get_settings(database)
        if not current.enabled or current.access_key is None or not hmac.compare_digest(
            key.encode("utf-8"), current.access_key.encode("utf-8")
        ):
            raise ApiError(404, "Not found", code="not_found")

    def online_open() -> None:
        if online is None or not online.is_open():
            raise ApiError(404, "Not found", code="not_found")

    # The Wi-Fi portal's address has the access key; the online one is plain
    # (owner's decision: a link for flyers), under /o/.
    if online is None:
        keyed = APIRouter(prefix="/p/{key}/api", dependencies=[Depends(access_key)])
    else:
        keyed = APIRouter(prefix="/o/api", dependencies=[Depends(online_open)])
    max_file_bytes = portal_requests.ONLINE_MAX_FILE_BYTES if online is not None else doc.MAX_FILE_BYTES

    @keyed.get("/options", response_model=OptionsOut)
    def options() -> OptionsOut:
        offer = portal_requests.offer(database)
        setup = offer.setup
        lamination = None
        if setup is not None and setup.lamination_label is not None and offer.lamination_pesewas is not None:
            lamination = LaminationOut(
                label=setup.lamination_label,
                price_pesewas=offer.lamination_pesewas,
                price=_ghs(offer.lamination_pesewas) or "",
            )
        return OptionsOut(
            available=offer.available,
            message=offer.message,
            paper="A4" if setup is not None else None,
            colours=[ColourOut(key=c.key, label=c.label) for c in setup.colours] if setup else [],
            sides=[SidesOut(key=k, label=print_options.SIDE_LABELS[k]) for k in print_options.SIDES] if setup else [],
            lamination=lamination,
            mixed_colour=bool(setup and setup.mixed_offered),
            max_files=portal_requests.MAX_FILES,
            max_file_mb=max_file_bytes // (1024 * 1024),
            max_request_mb=portal_requests.MAX_REQUEST_BYTES // (1024 * 1024),
            max_copies=portal_model.MAX_COPIES,
            accepted_extensions=list(portal_requests.PORTAL_EXTENSIONS),
            momo_number=portal_settings.get_settings(database).momo_number,
            momo_name=portal_settings.get_settings(database).momo_name,
        )

    @keyed.post("/requests", response_model=StartOut, status_code=201)
    def start(body: StartRequest, request: Request) -> StartOut:
        if online is not None:
            client = _online_client(request)
        else:
            client = request.client.host if request.client else "unknown"
        portal_requests.expire_drafts(database, documents_dir)
        with translate_service_errors():
            view, token = portal_requests.start_request(
                database, full_name=body.full_name, phone=body.phone, client_address=client, online=online is not None
            )
        return StartOut(**_draft_out(view), token=token)

    @keyed.get("/request", response_model=DraftOut)
    def get_draft(token: Token) -> DraftOut:
        with translate_service_errors():
            return DraftOut(**_draft_out(portal_requests.get_draft(database, token), documents_dir))

    @keyed.post("/request/files", response_model=DraftOut, status_code=201)
    async def upload(request: Request, token: Token) -> DraftOut:
        name, expected_type = documents_api._upload_name(request)
        size = documents_api._upload_size(request)
        with translate_service_errors():
            await anyio.to_thread.run_sync(
                portal_requests.check_file_allowed, database, documents_dir, token, size, expected_type
            )
        incoming = await anyio.to_thread.run_sync(storage.new_incoming_path, documents_dir)
        try:
            received = await documents_api._receive(request, incoming, size)
            result = await anyio.to_thread.run_sync(isolation.run_checks, incoming, expected_type)
            if not result["ok"]:
                raise ApiError(422, result["message"], code=result["code"])
            with translate_service_errors():
                view = await anyio.to_thread.run_sync(
                    lambda: portal_requests.record_file(
                        database,
                        documents_dir,
                        token,
                        name=name,
                        expected_type=expected_type,
                        received=received,
                        result=result,
                    )
                )
        finally:
            await anyio.to_thread.run_sync(storage.discard, incoming)
        # P5: an Office file waits for its pages to be counted by the worker.
        if wake_preparation is not None and view.estimate.counting_items:
            wake_preparation()
        return DraftOut(**_draft_out(view, documents_dir))

    @keyed.get("/request/files/{item_id}/thumbnail", include_in_schema=False)
    def thumbnail(item_id: uuid.UUID, token: Token) -> Response:
        """D1: the small first-page picture of one of the customer's own draft files."""
        with translate_service_errors():
            view = portal_requests.get_draft(database, token)  # checks the private token
        if not any(item.id == item_id for item in view.items):
            raise ApiError(404, "Not found.", code="not_found")
        path = documents_dir / storage.PORTAL_THUMBNAILS / f"{item_id.hex}.png"
        if not path.is_file():
            raise ApiError(404, "No picture yet.", code="not_found")
        return Response(content=path.read_bytes(), media_type="image/png", headers={"Cache-Control": "no-store"})

    @keyed.put("/request/files/{item_id}", response_model=DraftOut)
    def set_choices(item_id: uuid.UUID, body: ChoicesIn, token: Token) -> DraftOut:
        choices = portal_requests.Choices(
            colour=body.colour,
            sides=body.sides,
            copies=body.copies,
            laminate=body.laminate,
            note=body.note,
            colour_pages=body.colour_pages,
            orientation=body.orientation,
        )
        with translate_service_errors():
            return DraftOut(**_draft_out(portal_requests.set_choices(database, token, item_id, choices), documents_dir))

    @keyed.delete("/request/files/{item_id}", response_model=DraftOut)
    def remove_file(item_id: uuid.UUID, token: Token) -> DraftOut:
        with translate_service_errors():
            return DraftOut(**_draft_out(portal_requests.remove_file(database, documents_dir, token, item_id), documents_dir))

    @keyed.post("/request/submit", response_model=TrackOut)
    def submit(body: SubmitRequest, token: Token) -> TrackOut:
        with translate_service_errors():
            result = portal_requests.submit(
                database,
                documents_dir,
                token,
                body.message,
                quoted_total_pesewas=body.quoted_total_pesewas,
                quoted_version=body.price_list_version,
            )
            if result.price_changed:
                raise ApiError(
                    409,
                    "The price has changed. Please check the new price and confirm.",
                    code="price_changed",
                    details={"request": DraftOut(**_draft_out(result.view, documents_dir)).model_dump(mode="json")},
                )
            view = portal_requests.track(database, token)
        if wake_preparation is not None:
            wake_preparation()
        return _track_out(view)

    @app.get("/api/shop", response_model=ShopOut)
    def shop_details() -> ShopOut:
        profile = shop_service.get_profile(database)
        return ShopOut(
            name=profile.name,
            phone=profile.phone,
            location=profile.location,
            colour=profile.portal_colour or shop_service.DEFAULT_PORTAL_COLOUR,
        )

    @app.get("/api/track", response_model=TrackOut)
    def track(token: Token) -> TrackOut:
        with translate_service_errors():
            return _track_out(portal_requests.track(database, token))

    @app.post("/api/track/payment", response_model=TrackOut)
    def choose_payment(body: PaymentChoiceRequest, token: Token) -> TrackOut:
        """The customer says how they will pay (cash or MoMo). Staff record
        the payment itself when the money arrives."""
        with translate_service_errors():
            return _track_out(portal_requests.choose_payment(database, token, body.method))

    @app.post("/api/track/momo", response_model=TrackOut)
    def claim_momo(body: MomoClaimRequest, token: Token) -> TrackOut:
        """W3: an online customer gives the MoMo transaction ID of their
        payment. Staff check it and record the payment themselves."""
        with translate_service_errors():
            return _track_out(portal_requests.claim_momo(database, token, body.transaction_id))

    if online is None:

        @app.get("/p/{key}/", include_in_schema=False, dependencies=[Depends(access_key)])
        def upload_page() -> FileResponse:
            return FileResponse(STATIC_DIR / "portal.html", media_type="text/html; charset=utf-8")

    else:

        @app.get("/o/", include_in_schema=False, dependencies=[Depends(online_open)])
        def online_upload_page() -> FileResponse:
            return FileResponse(STATIC_DIR / "portal.html", media_type="text/html; charset=utf-8")

        @app.get("/", include_in_schema=False, dependencies=[Depends(online_open)])
        def online_home() -> RedirectResponse:
            return RedirectResponse("/o/", status_code=302)

    @app.get("/t/", include_in_schema=False)
    def track_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "track.html", media_type="text/html; charset=utf-8")

    @app.get("/static/{name}", include_in_schema=False)
    def asset(name: Annotated[str, Path_(max_length=40)]) -> FileResponse:
        media_type = STATIC_FILES.get(name)
        if media_type is None:
            raise ApiError(404, "Not found", code="not_found")
        return FileResponse(STATIC_DIR / name, media_type=media_type)

    app.include_router(keyed)
    app.add_middleware(
        PortalGuardMiddleware, allowed_host=online.allows_host if online is not None else f"{host}:{port}"
    )
    return app

