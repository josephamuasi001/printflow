"""The customer upload portal's API (Phase 7 M3): a SEPARATE app.

It runs on its own listener (backend/app/portal/server.py) on the PC's
address on the shop's Wi-Fi, never on the employee API's 127.0.0.1 port, and
contains none of the employee routes: nothing here can reach orders,
customers, prices, employees or settings except through the functions in
backend/app/services/portal/requests.py.

| Route                                        | Needs                      |
|----------------------------------------------|----------------------------|
| GET    /p/{key}/api/catalogue                | access key                 |
| POST   /p/{key}/api/requests                 | access key                 |
| GET    /p/{key}/api/request                  | access key + request token |
| POST   /p/{key}/api/request/files            | access key + request token |
| PUT    /p/{key}/api/request/files/{item_id}  | access key + request token |
| DELETE /p/{key}/api/request/files/{item_id}  | access key + request token |
| POST   /p/{key}/api/request/submit           | access key + request token |
| GET    /api/track                            | request token              |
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
- Logs show the route's pattern (``/p/{key}/api/request``), never the key,
  the token, names, phone numbers or file names.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app import __version__
from backend.app.api.v1 import documents as documents_api
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.core.config import Settings
from backend.app.core.errors import ApiError, error_response, register_error_handlers
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.services import money
from backend.app.services.documents import detect, isolation, storage
from backend.app.services.pricing.common import components_of
from backend.app.services.portal import requests as portal_requests
from backend.app.services.portal import settings as portal_settings

logger = logging.getLogger("printflow.portal")

TOKEN_HEADER = "X-Portal-Token"
API_CSP = "default-src 'none'; frame-ancestors 'none'"
PAGE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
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

    def __init__(self, app: ASGIApp, *, allowed_host: str) -> None:
        self.app = app
        self._allowed_host = allowed_host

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
            if Headers(scope=scope).get("host", "") != self._allowed_host:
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


class AddonIn(_Body):
    key: Annotated[str, Field(min_length=1, max_length=60)]
    quantity: Annotated[str, Field(max_length=20)] | StrictInt = 1


class ChoicesIn(_Body):
    service_id: uuid.UUID | None = None
    selections: Annotated[dict[Annotated[str, Field(max_length=60)], Annotated[str, Field(max_length=60)]], Field(max_length=20)] = {}
    sides: Annotated[str, Field(max_length=10)] | None = None
    copies: StrictInt = 1
    pages: StrictInt | None = None
    width_mm: StrictInt | None = None
    height_mm: StrictInt | None = None
    quantity: Annotated[str, Field(max_length=20)] | StrictInt | None = None
    addons: Annotated[list[AddonIn], Field(max_length=20)] = []
    note: Annotated[str, Field(max_length=1000)] | None = None


class SubmitRequest(_Body):
    message: Annotated[str, Field(max_length=1000)] | None = None


class ChoiceOut(BaseModel):
    key: str
    label: str
    is_standard: bool
    width_mm: int | None
    height_mm: int | None
    is_custom_size: bool
    components: list[str]


class OptionOut(BaseModel):
    key: str
    label: str
    choices: list[ChoiceOut]


class AddonOut(BaseModel):
    key: str
    label: str
    basis: str


class ServiceOut(BaseModel):
    id: uuid.UUID
    name: str
    category: str
    pricing_method: str
    unit_label: str
    description: str | None
    priced: bool
    options: list[OptionOut]
    addons: list[AddonOut]


class CatalogueOut(BaseModel):
    services: list[ServiceOut]
    max_files: int
    max_file_mb: int
    max_request_mb: int
    accepted_extensions: list[str]


class FileOut(BaseModel):
    id: uuid.UUID
    name: str
    type_label: str
    size_bytes: int
    page_count: int | None
    service_id: uuid.UUID | None
    choices: dict[str, Any] | None
    copies: int
    pages: int | None
    note: str | None
    estimate_pesewas: int | None
    estimate: str | None
    unpriced_reason: str | None


class EstimateOut(BaseModel):
    total_pesewas: int
    total: str
    priced_files: int
    unpriced_files: int
    complete: bool
    final: bool = False  # always: staff check every request
    price_list_version: int | None


class DraftOut(BaseModel):
    reference: str
    status: str
    expires_at: datetime
    files: list[FileOut]
    estimate: EstimateOut


class StartOut(DraftOut):
    # Shown once. The customer keeps it (the page stores it in the address's
    # #fragment, which browsers never send to the server).
    token: str


class TrackOut(BaseModel):
    reference: str
    status: str
    status_label: str
    submitted_at: datetime | None
    files: int
    estimate_pesewas: int | None
    estimate: str | None
    estimate_is_final: bool = False
    unpriced_files: int | None
    message: str | None
    order_number: str | None
    order_status: str | None


def _ghs(pesewas: int | None) -> str | None:
    return None if pesewas is None else f"GHS {money.format_amount(pesewas)}"


def _choices(text: str | None) -> dict[str, Any] | None:
    if text is None:
        return None
    data = dict(json.loads(text))
    data.pop("service_id", None)
    return data


def _draft_out(view: portal_requests.DraftView) -> dict[str, Any]:
    s = view.submission
    return {
        "reference": s.reference,
        "status": s.status,
        "expires_at": s.expires_at,
        "files": [
            FileOut(
                id=i.id,
                name=i.original_name,
                type_label=doc.TYPE_LABELS[i.detected_type],
                size_bytes=i.size_bytes,
                page_count=i.page_count,
                service_id=i.service_id,
                choices=_choices(i.pricing_inputs),
                copies=i.copies,
                pages=i.customer_pages,
                note=i.note,
                estimate_pesewas=i.estimate_pesewas,
                estimate=_ghs(i.estimate_pesewas),
                unpriced_reason=i.unpriced_reason,
            )
            for i in view.items
        ],
        "estimate": EstimateOut(
            total_pesewas=view.estimate.total_pesewas,
            total=_ghs(view.estimate.total_pesewas) or "",
            priced_files=view.estimate.priced_items,
            unpriced_files=view.estimate.unpriced_items,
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
        estimate_pesewas=view.estimate_pesewas,
        estimate=_ghs(view.estimate_pesewas),
        unpriced_files=view.unpriced_items,
        message=view.message,
        order_number=view.order_number,
        order_status=view.order_status_label,
    )


def request_token(x_portal_token: Annotated[str | None, Header(max_length=100)] = None) -> str:
    if not x_portal_token:
        raise ApiError(404, "This request was not found.", code="not_found")
    return x_portal_token


Token = Annotated[str, Depends(request_token)]


# --- the app -------------------------------------------------------------------------------------


def create_portal_app(
    settings: Settings,
    database: Database,
    *,
    host: str,
    port: int,
    wake_preparation: Callable[[], None] | None = None,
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

    keyed = APIRouter(prefix="/p/{key}/api", dependencies=[Depends(access_key)])

    @keyed.get("/catalogue", response_model=CatalogueOut)
    def catalogue() -> CatalogueOut:
        offered = portal_requests.catalogue(database)
        return CatalogueOut(
            services=[
                ServiceOut(
                    id=o.rows.service.id,
                    name=o.rows.service.name,
                    category=o.rows.service.category,
                    pricing_method=o.rows.service.pricing_method,
                    unit_label=o.rows.service.unit_label,
                    description=o.rows.service.description,
                    priced=o.priced,
                    options=[
                        OptionOut(
                            key=entry.option.key,
                            label=entry.option.label,
                            choices=[
                                ChoiceOut(
                                    key=c.key,
                                    label=c.label,
                                    is_standard=c.is_standard,
                                    width_mm=c.width_mm,
                                    height_mm=c.height_mm,
                                    is_custom_size=c.is_custom_size,
                                    components=list(components_of(c)),
                                )
                                for c in entry.choices
                                if not c.is_archived
                            ],
                        )
                        for entry in o.rows.options
                        if not entry.option.is_archived
                    ],
                    addons=[
                        AddonOut(key=a.key, label=a.label, basis=a.basis) for a in o.rows.addons if not a.is_archived
                    ],
                )
                for o in offered
            ],
            max_files=portal_requests.MAX_FILES,
            max_file_mb=doc.MAX_FILE_BYTES // (1024 * 1024),
            max_request_mb=portal_requests.MAX_REQUEST_BYTES // (1024 * 1024),
            accepted_extensions=sorted(detect.EXTENSION_TYPES),
        )

    @keyed.post("/requests", response_model=StartOut, status_code=201)
    def start(body: StartRequest, request: Request) -> StartOut:
        client = request.client.host if request.client else "unknown"
        portal_requests.expire_drafts(database, documents_dir)
        with translate_service_errors():
            view, token = portal_requests.start_request(
                database, full_name=body.full_name, phone=body.phone, client_address=client
            )
        return StartOut(**_draft_out(view), token=token)

    @keyed.get("/request", response_model=DraftOut)
    def get_draft(token: Token) -> DraftOut:
        with translate_service_errors():
            return DraftOut(**_draft_out(portal_requests.get_draft(database, token)))

    @keyed.post("/request/files", response_model=DraftOut, status_code=201)
    async def upload(request: Request, token: Token) -> DraftOut:
        name, expected_type = documents_api._upload_name(request)
        size = documents_api._upload_size(request)
        with translate_service_errors():
            await anyio.to_thread.run_sync(portal_requests.check_file_allowed, database, documents_dir, token, size)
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
        return DraftOut(**_draft_out(view))

    @keyed.put("/request/files/{item_id}", response_model=DraftOut)
    def set_choices(item_id: uuid.UUID, body: ChoicesIn, token: Token) -> DraftOut:
        choices = portal_requests.Choices(
            service_id=body.service_id,
            selections=dict(body.selections),
            sides=body.sides,
            copies=body.copies,
            pages=body.pages,
            width_mm=body.width_mm,
            height_mm=body.height_mm,
            quantity=body.quantity,
            addons=tuple((a.key, a.quantity) for a in body.addons),
            note=body.note,
        )
        with translate_service_errors():
            return DraftOut(**_draft_out(portal_requests.set_choices(database, token, item_id, choices)))

    @keyed.delete("/request/files/{item_id}", response_model=DraftOut)
    def remove_file(item_id: uuid.UUID, token: Token) -> DraftOut:
        with translate_service_errors():
            return DraftOut(**_draft_out(portal_requests.remove_file(database, documents_dir, token, item_id)))

    @keyed.post("/request/submit", response_model=TrackOut)
    def submit(body: SubmitRequest, token: Token) -> TrackOut:
        with translate_service_errors():
            portal_requests.submit(database, documents_dir, token, body.message)
            view = portal_requests.track(database, token)
        if wake_preparation is not None:
            wake_preparation()
        return _track_out(view)

    @app.get("/api/track", response_model=TrackOut)
    def track(token: Token) -> TrackOut:
        with translate_service_errors():
            return _track_out(portal_requests.track(database, token))

    @app.get("/p/{key}/", include_in_schema=False, dependencies=[Depends(access_key)])
    def upload_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "portal.html", media_type="text/html; charset=utf-8")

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
    app.add_middleware(PortalGuardMiddleware, allowed_host=f"{host}:{port}")
    return app

