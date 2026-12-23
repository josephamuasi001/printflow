"""Document routes: /api/v1/documents/... (Phase 7 M1).

| Route                                  | Permission        |
|----------------------------------------|-------------------|
| GET    /documents?order_id=...         | documents.view    |
| POST   /documents?order_id=...&order_line_id=... | documents.manage |
| GET    /documents/{id}                 | documents.view    |
| GET    /documents/{id}/file            | documents.view    |
| POST   /documents/{id}/verify          | documents.view    |
| POST   /documents/{id}/remove          | documents.manage  |
| GET    /documents/{id}/prepared        | documents.view    |
| GET    /documents/{id}/previews/{page} | documents.view    |
| POST   /documents/{id}/prepare         | documents.manage  |
| POST   /documents/{id}/line            | documents.manage  |
| POST   /documents/{id}/working-copy    | documents.manage  |
| POST   /documents/{id}/prepared-pdf    | documents.manage  |
| POST   /documents/{id}/price-from-choices | orders.manage   |

Every new staff upload names the line of its order that the file is printed
for (Phase 12 M5); ``/line`` moves a file to another active line of the same
order. ``line`` and ``print_settings`` show that line and the settings that
come from it (never prices, so operators see them too).

Preparation (Phase 7 M2) runs in the background queue
(services/documents/preparation.py). ``/prepared`` serves the print file
(a separately stored prepared PDF only) and ``/previews/{n}`` a PNG of page
n; both only after the file's fingerprint is verified. ``/prepare`` puts a
document whose automatic preparation failed back in the queue.

Uploading: the request body is the file's raw bytes (not a form), sent with

    Content-Length: <exact size>           required; at most 100 MB
    X-File-Name: <percent-encoded name>    e.g. encodeURIComponent(file.name)

The backend refuses before reading anything if the size, name, extension,
order or permission is wrong; otherwise it streams the body to a temporary
file in ``documents\\incoming`` while computing its SHA-256 fingerprint and
stopping as soon as more bytes arrive than announced. The file is then
checked in a separate process (services/documents/isolation.py). Accepted
files are moved, unchanged, into ``documents\\originals`` and recorded;
refused files are deleted and the refusal is audited. The backend never
prints a file or opens it in another program.

Office and RTF files (Portal P3): ``/working-copy`` makes (once) an
editable copy in ``documents\\working`` and returns its file name; the
desktop app opens it in Word, Excel or PowerPoint when staff ask. Staff
save it as PDF and send that PDF to ``/prepared-pdf`` (uploaded like any
file, checked the same way): it becomes the file's print-ready PDF, its
pages are counted and, for a portal file, its line is priced from the
customer's saved choices. The original never changes.

Documents follow their order's visibility (operators: open orders only).
The file name is returned to staff but never logged or audited. Responses
are marked no-store.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote

import anyio
from fastapi import APIRouter, Query, Request, Response
from fastapi import Path as Path_
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.config import Settings
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.services import page_sets, print_settings
from backend.app.services.documents import detect, editing, isolation, records, storage

router = APIRouter(prefix="/documents", tags=["documents"])

FILE_NAME_HEADER = "X-File-Name"
FILE_NAME_HEADER_MAX_LENGTH = 2048

MEDIA_TYPES = {
    doc.PDF: "application/pdf",
    doc.JPEG: "image/jpeg",
    doc.PNG: "image/png",
    doc.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    doc.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    doc.PPTX: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    doc.DOC: "application/msword",
    doc.XLS: "application/vnd.ms-excel",
    doc.PPT: "application/vnd.ms-powerpoint",
    doc.RTF: "application/rtf",
    doc.TXT: "text/plain",
}


class RemoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, Field(max_length=1000)]


class LinkLineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_line_id: uuid.UUID


class EmployeeRef(BaseModel):
    id: uuid.UUID
    full_name: str | None


class LineRefOut(BaseModel):
    id: uuid.UUID
    line_no: int
    description: str
    removed: bool


class PrintSettingsOut(BaseModel):
    """Printer settings for a file; ``None``: the request does not say, staff choose."""

    paper: str | None
    colour: str | None
    sides: str | None
    copies: int
    extras: list[str]  # manual jobs such as lamination, never printer settings
    # K4 some pages in colour: the colour pages ("1, 3, 7–9") and pages per copy.
    colour_pages: str | None = None
    page_count: int | None = None
    # O1: "portrait" / "landscape"; null = Automatic (as the file is).
    orientation: str | None = None


class PrintPartOut(BaseModel):
    """K4: one of the two print jobs of a file with some pages in colour."""

    key: str  # "colour" or "black_white"
    label: str
    colour: str  # the printer's colour setting for this job
    pages: str  # stored form for the printer, e.g. "1,3,7-9"
    pages_label: str  # "1, 3, 7–9"
    page_total: int  # pages per copy in this job
    grey_pages: str | None  # colour job, double-sided: black-and-white backs drawn in greys
    grey_pages_label: str | None


class RequestedSettingsOut(BaseModel):
    state: str  # "ready", "line_required", "line_removed" or "pages_mismatch"
    source: str | None  # "order_line", "portal_request" or None
    line: LineRefOut | None
    settings: PrintSettingsOut | None
    missing: list[str]
    parts: list[PrintPartOut] = []  # K4: two jobs, each printed separately; empty for ordinary files


class DocumentOut(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID | None
    name: str
    type: str
    type_label: str
    status: str
    status_label: str
    size_bytes: int
    sha256: str
    page_count: int | None
    analysis: dict[str, Any]
    uploaded_by: EmployeeRef | None
    uploaded_at: datetime
    removed: bool
    removed_at: datetime | None
    removed_by: EmployeeRef | None
    removal_reason: str | None
    prepared_at: datetime | None
    prepared_size_bytes: int | None
    prepared_sha256: str | None
    preview_pages: int
    preparation_error: str | None
    order_line_id: uuid.UUID | None
    print_settings: RequestedSettingsOut | None


def requested_out(requested: print_settings.Requested | None) -> RequestedSettingsOut | None:
    if requested is None:
        return None
    line, settings = requested.line, requested.settings
    return RequestedSettingsOut(
        state=requested.state,
        source=requested.source,
        line=LineRefOut(id=line.id, line_no=line.line_no, description=line.description, removed=line.removed)
        if line
        else None,
        settings=PrintSettingsOut(
            paper=settings.paper,
            colour=settings.colour,
            sides=settings.sides,
            copies=settings.copies,
            extras=list(settings.extras),
            colour_pages=page_sets.label(settings.colour_pages) if settings.colour_pages else None,
            page_count=settings.page_count,
            orientation=settings.orientation,
        )
        if settings
        else None,
        missing=requested.missing,
        parts=[
            PrintPartOut(
                key=part.key,
                label=part.label,
                colour=part.colour,
                pages=page_sets.canonical(part.pages),
                pages_label=page_sets.label(part.pages),
                page_total=len(part.pages),
                grey_pages=page_sets.canonical(part.grey_pages) if part.grey_pages else None,
                grey_pages_label=page_sets.label(part.grey_pages) if part.grey_pages else None,
            )
            for part in requested.parts
        ],
    )


class DocumentListResponse(BaseModel):
    documents: list[DocumentOut]


class VerifyResponse(BaseModel):
    document_id: uuid.UUID
    ok: bool
    result: str


class WorkingCopyOut(BaseModel):
    document_id: uuid.UUID
    file_name: str  # e.g. PF-2026-FAYA-000123-line2.docx (never the customer's name)
    new_copy: bool  # false: the copy made earlier, with any edits, is kept


class PricedFromChoicesOut(BaseModel):
    pricing: str  # as PreparedPdfOut.pricing
    line_no: int | None
    message: str


class PreparedPdfOut(BaseModel):
    document: DocumentOut
    pricing: str  # "priced", "already_priced", "no_choices", "not_permitted" or "not_priced"
    line_no: int | None
    message: str


PRICING_MESSAGES = {
    records.PRICED: "Ready to print. Line {line} is priced from the customer's choices ({pages}).",
    records.ALREADY_PRICED: "Ready to print. Line {line} already had a price, so it was not changed.",
    records.NO_CHOICES: "Ready to print. Price its line on the order (there are no saved customer choices).",
    records.NOT_PERMITTED: "Ready to print. Ask someone who can set prices to price its line.",
    records.NOT_PRICED: "Ready to print, but its line could not be priced automatically. Price it on the order.",
}


def _pricing_message(pricing: str, line_no: int | None, pages: int | None) -> str:
    counted = f"{pages} page" + ("" if pages == 1 else "s")
    return PRICING_MESSAGES[pricing].format(line=line_no if line_no is not None else "", pages=counted)


def _out(view: records.DocumentView) -> DocumentOut:
    d = view.document
    return DocumentOut(
        id=d.id,
        order_id=d.order_id,
        name=d.original_name,
        type=d.detected_type,
        type_label=doc.TYPE_LABELS[d.detected_type],
        status=d.status,
        status_label=doc.STATUS_LABELS[d.status],
        size_bytes=d.size_bytes,
        sha256=d.sha256,
        page_count=d.page_count,
        analysis=view.analysis,
        uploaded_by=EmployeeRef(id=d.uploaded_by_employee_id, full_name=view.uploaded_by)
        if d.uploaded_by_employee_id
        else None,
        uploaded_at=d.created_at,
        removed=d.is_removed,
        removed_at=d.removed_at,
        removed_by=EmployeeRef(id=d.removed_by_employee_id, full_name=view.removed_by)
        if d.removed_by_employee_id
        else None,
        removal_reason=d.removal_reason,
        prepared_at=d.prepared_at,
        prepared_size_bytes=d.prepared_size_bytes,
        prepared_sha256=d.prepared_sha256,
        preview_pages=d.preview_pages or 0,
        preparation_error=d.preparation_error,
        order_line_id=d.order_line_id,
        print_settings=requested_out(view.requested),
    )


def _wake_preparation(request: Request) -> None:
    worker = getattr(request.app.state, "preparation_worker", None)
    if worker is not None:
        worker.wake()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


def _documents_dir(request: Request) -> Path:
    settings: Settings = request.app.state.settings
    return settings.documents_dir


def _upload_name(request: Request) -> tuple[str, str]:
    """The cleaned display name and the type its extension promises."""
    raw = request.headers.get(FILE_NAME_HEADER)
    if not raw or len(raw) > FILE_NAME_HEADER_MAX_LENGTH:
        raise ApiError(422, "The file's name is missing.", code="invalid_file_name")
    try:
        decoded = unquote(raw, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ApiError(422, "The file's name could not be read.", code="invalid_file_name") from None
    with translate_service_errors():
        name = detect.clean_name(decoded)
        return name, detect.expected_type(name)


def _upload_size(request: Request) -> int:
    if "transfer-encoding" in request.headers:
        raise ApiError(411, "Send the file with its exact size (Content-Length).", code="length_required")
    raw = request.headers.get("content-length")
    if raw is None or not raw.isascii() or not raw.isdigit():
        raise ApiError(411, "Send the file with its exact size (Content-Length).", code="length_required")
    size = int(raw)
    if size == 0:
        raise ApiError(422, "The file is empty.", code="empty_file")
    if size > doc.MAX_FILE_BYTES:
        raise ApiError(
            413, f"The file is larger than {doc.MAX_FILE_BYTES // (1024 * 1024)} MB.", code="file_too_large"
        )
    return size


async def _receive(request: Request, target: Path, size: int) -> records.Received:
    """Stream the body to ``target``, fingerprinting as it arrives and
    stopping as soon as it is longer than announced."""
    digest = hashlib.sha256()
    received = 0
    with target.open("xb") as out:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                received += len(chunk)
                if received > size:
                    raise ApiError(400, "The file is larger than announced.", code="size_mismatch")
                digest.update(chunk)
                await anyio.to_thread.run_sync(out.write, chunk)
        except ClientDisconnect:
            raise ApiError(400, "The upload was interrupted.", code="upload_interrupted") from None
        out.flush()
        os.fsync(out.fileno())
    if received != size:
        raise ApiError(400, "The upload was incomplete.", code="upload_interrupted")
    return records.Received(target, size, digest.hexdigest())


# --- routes ---------------------------------------------------------------------------------------


@router.get("", response_model=DocumentListResponse)
def list_documents(
    request: Request,
    response: Response,
    order_id: uuid.UUID,
    include_removed: bool = False,
    auth: AuthContext = require(Permission.DOCUMENTS_VIEW),
) -> DocumentListResponse:
    _no_store(response)
    with translate_service_errors():
        views = records.list_documents(
            _database(request), auth.permissions, order_id, include_removed=include_removed
        )
    return DocumentListResponse(documents=[_out(view) for view in views])


@router.post("", response_model=DocumentOut, status_code=201)
async def upload_document(
    request: Request,
    response: Response,
    order_id: Annotated[uuid.UUID, Query()],
    order_line_id: Annotated[uuid.UUID, Query()],
    auth: AuthContext = require(Permission.DOCUMENTS_MANAGE),
) -> DocumentOut:
    _no_store(response)
    database = _database(request)
    documents_dir = _documents_dir(request)
    name, expected_type = _upload_name(request)
    size = _upload_size(request)
    with translate_service_errors():
        await anyio.to_thread.run_sync(records.check_upload_allowed, database, auth, order_id, order_line_id)
        await anyio.to_thread.run_sync(storage.check_free_space, documents_dir, size)

    incoming = await anyio.to_thread.run_sync(storage.new_incoming_path, documents_dir)
    try:
        received = await _receive(request, incoming, size)
        result = await anyio.to_thread.run_sync(isolation.run_checks, incoming, expected_type)
        if not result["ok"]:
            await anyio.to_thread.run_sync(
                lambda: records.record_refusal(
                    database, auth, order_id, expected_type=expected_type, received=received, reason=result["code"]
                )
            )
            raise ApiError(422, result["message"], code=result["code"])
        with translate_service_errors():
            view = await anyio.to_thread.run_sync(
                lambda: records.record_upload(
                    database,
                    auth,
                    documents_dir,
                    order_id,
                    order_line_id=order_line_id,
                    name=name,
                    expected_type=expected_type,
                    received=received,
                    result=result,
                )
            )
    finally:
        await anyio.to_thread.run_sync(storage.discard, incoming)
    _wake_preparation(request)
    return _out(view)


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.DOCUMENTS_VIEW)
) -> DocumentOut:
    _no_store(response)
    with translate_service_errors():
        return _out(records.get_document(_database(request), auth.permissions, document_id))


@router.get("/{document_id}/file")
def download_original(
    document_id: uuid.UUID, request: Request, auth: AuthContext = require(Permission.DOCUMENTS_VIEW)
) -> FileResponse:
    """The original file exactly as uploaded, after checking its fingerprint."""
    with translate_service_errors():
        path, view = records.original_for_download(_database(request), auth, _documents_dir(request), document_id)
    return FileResponse(
        path,
        media_type=MEDIA_TYPES[view.document.detected_type],
        filename=view.document.original_name,
        content_disposition_type="attachment",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/{document_id}/verify", response_model=VerifyResponse)
def verify_document(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.DOCUMENTS_VIEW)
) -> VerifyResponse:
    _no_store(response)
    with translate_service_errors():
        result = records.verify_document(_database(request), auth, _documents_dir(request), document_id)
    return VerifyResponse(document_id=result.document_id, ok=result.ok, result=result.state)


@router.post("/{document_id}/remove", response_model=DocumentOut)
def remove_document(
    document_id: uuid.UUID,
    body: RemoveRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.DOCUMENTS_MANAGE),
) -> DocumentOut:
    _no_store(response)
    with translate_service_errors():
        return _out(records.remove_document(_database(request), auth, document_id, body.reason))


@router.post("/{document_id}/line", response_model=DocumentOut)
def link_document_line(
    document_id: uuid.UUID,
    body: LinkLineRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.DOCUMENTS_MANAGE),
) -> DocumentOut:
    _no_store(response)
    with translate_service_errors():
        return _out(records.link_line(_database(request), auth, document_id, body.order_line_id))


@router.get("/{document_id}/prepared")
def download_prepared(
    document_id: uuid.UUID, request: Request, auth: AuthContext = require(Permission.DOCUMENTS_VIEW)
) -> FileResponse:
    """The print-ready PDF, after checking its fingerprint."""
    with translate_service_errors():
        path, view = records.prepared_for_download(_database(request), auth, _documents_dir(request), document_id)
    stem = view.document.original_name.rsplit(".", 1)[0]
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=f"{stem}.pdf",
        content_disposition_type="attachment",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{document_id}/previews/{page}")
def get_preview(
    document_id: uuid.UUID,
    page: Annotated[int, Path_(ge=1, le=10_000)],
    request: Request,
    auth: AuthContext = require(Permission.DOCUMENTS_VIEW),
) -> FileResponse:
    with translate_service_errors():
        path = records.preview_for(_database(request), auth, _documents_dir(request), document_id, page)
    return FileResponse(
        path, media_type="image/png", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    )


@router.post("/{document_id}/prepare", response_model=DocumentOut)
def retry_preparation(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.DOCUMENTS_MANAGE)
) -> DocumentOut:
    _no_store(response)
    with translate_service_errors():
        view = records.retry_preparation(_database(request), auth, document_id)
    _wake_preparation(request)
    return _out(view)


@router.post("/{document_id}/working-copy", response_model=WorkingCopyOut)
def open_working_copy(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.DOCUMENTS_MANAGE)
) -> WorkingCopyOut:
    """Make (once) the editable copy of an Office or RTF file; the desktop app opens it."""
    _no_store(response)
    with translate_service_errors():
        copy = records.open_working_copy(_database(request), auth, _documents_dir(request), document_id)
    return WorkingCopyOut(document_id=copy.document_id, file_name=copy.file_name, new_copy=copy.made)


@router.post("/{document_id}/prepared-pdf", response_model=PreparedPdfOut)
async def attach_prepared_pdf(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.DOCUMENTS_MANAGE)
) -> PreparedPdfOut:
    """Attach the PDF staff saved from an Office file as its print-ready PDF."""
    _no_store(response)
    database = _database(request)
    documents_dir = _documents_dir(request)
    _name, expected_type = _upload_name(request)
    if expected_type != doc.PDF:
        raise ApiError(422, "Attach the PDF you saved (File, Save As, PDF).", code="pdf_required")
    size = _upload_size(request)
    with translate_service_errors():
        await anyio.to_thread.run_sync(records.check_attach_allowed, database, auth, document_id)
        await anyio.to_thread.run_sync(storage.check_free_space, documents_dir, size)

    incoming = await anyio.to_thread.run_sync(storage.new_incoming_path, documents_dir)
    work: Path | None = None
    try:
        received = await _receive(request, incoming, size)
        checked = await anyio.to_thread.run_sync(isolation.run_checks, incoming, doc.PDF)
        if not checked["ok"] or checked.get("type") != doc.PDF:
            code = str(checked.get("code") or "analysis_failed")
            await anyio.to_thread.run_sync(
                lambda: records.record_prepared_refusal(database, auth, document_id, received=received, reason=code)
            )
            raise ApiError(422, str(checked.get("message") or "The PDF could not be checked safely."), code=code)
        work = await anyio.to_thread.run_sync(storage.new_work_dir, documents_dir)
        result = await anyio.to_thread.run_sync(isolation.run_preparation, incoming, doc.PDF, "", work)
        with translate_service_errors():
            view = await anyio.to_thread.run_sync(
                lambda: records.attach_prepared_pdf(
                    database, auth, documents_dir, document_id, received=received, result=result, work=work
                )
            )
    finally:
        await anyio.to_thread.run_sync(storage.discard, incoming)
        if work is not None:
            await anyio.to_thread.run_sync(storage.remove_tree, work)
    with translate_service_errors():
        pricing, line_no = await anyio.to_thread.run_sync(
            records.price_from_portal_choices, database, auth, document_id
        )
        if pricing == records.PRICED:
            view = await anyio.to_thread.run_sync(records.get_document, database, auth.permissions, document_id)
    return PreparedPdfOut(
        document=_out(view),
        pricing=pricing,
        line_no=line_no,
        message=_pricing_message(pricing, line_no, view.document.page_count),
    )


@router.post("/{document_id}/price-from-choices", response_model=PricedFromChoicesOut)
def price_from_choices(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.ORDERS_MANAGE)
) -> PricedFromChoicesOut:
    """R2: after Office converted a portal file automatically, price its line
    from the customer's saved choices and the pages counted. Called by the
    staff app as soon as someone who may price has the order open, so the
    order history names them (as when attaching a PDF by hand). A line that
    already has a price is never changed; without pricing.view nothing is
    priced ("not_permitted")."""
    _no_store(response)
    database = _database(request)
    with translate_service_errors():
        pricing, line_no = records.price_from_portal_choices(database, auth, document_id)
        view = records.get_document(database, auth.permissions, document_id)
    return PricedFromChoicesOut(
        pricing=pricing, line_no=line_no, message=_pricing_message(pricing, line_no, view.document.page_count)
    )


# --- P7: edit a customer's Office file in Word, then update the price ------------------------------


class PriceCheckOut(BaseModel):
    needed: bool
    line_no: int | None = None
    pages_before: int | None = None
    pages_after: int | None = None
    subtotal_before_pesewas: int | None = None
    subtotal_after_pesewas: int | None = None
    locked: bool = False  # the order has a payment: its prices cannot change
    problem: str | None = None


class UpdatePriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Annotated[int, Field(ge=1)]


class PriceUpdatedOut(BaseModel):
    order_id: uuid.UUID
    version: int


@router.post("/{document_id}/use-edited-copy", response_model=DocumentOut, status_code=201)
def use_edited_copy(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.DOCUMENTS_MANAGE)
) -> DocumentOut:
    """P7 "Done editing": the saved working copy becomes the line's new file
    (checked like any upload); the old file is removed with a reason and kept."""
    _no_store(response)
    with translate_service_errors():
        view = editing.use_edited_copy(_database(request), auth, _documents_dir(request), document_id)
    _wake_preparation(request)
    return _out(view)


@router.get("/{document_id}/price-check", response_model=PriceCheckOut)
def price_check(
    document_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(Permission.PRICING_VIEW)
) -> PriceCheckOut:
    """P7: does the file's page count still match its line's price? If not, the new price."""
    _no_store(response)
    with translate_service_errors():
        check = editing.price_check(_database(request), auth, document_id)
    return PriceCheckOut(
        needed=check.needed,
        line_no=check.line_no,
        pages_before=check.pages_before,
        pages_after=check.pages_after,
        subtotal_before_pesewas=check.subtotal_before,
        subtotal_after_pesewas=check.subtotal_after,
        locked=check.locked,
        problem=check.problem,
    )


@router.post("/{document_id}/update-price", response_model=PriceUpdatedOut)
def update_price(
    document_id: uuid.UUID,
    body: UpdatePriceRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.ORDERS_MANAGE),
) -> PriceUpdatedOut:
    """P7 "Update price": reprice the file's line for its new page count; the
    customer's tracking page shows the change."""
    _no_store(response)
    with translate_service_errors():
        detail = editing.update_price(_database(request), auth, document_id, version=body.version)
    return PriceUpdatedOut(order_id=detail.order.id, version=detail.order.version)
