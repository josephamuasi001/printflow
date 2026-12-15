"""Customer side of the upload portal (Phase 7 M3).

A customer starts a request with a name and phone number and receives a
private link token (shown once; only its SHA-256 fingerprint is stored).
With it they upload files (checked exactly like staff uploads), choose a
service for each, see an estimate, and submit. After submitting, the same
token shows the request's status (tracking), nothing else.

Owner's limits (changeable later): 20 files and 500 MB per request, 5 new
requests per device (network address) per hour, at most 50 requests waiting
for review, uploads refused when less than 5 GB of disk would stay free, and
a request not submitted within 2 hours expires (its files are deleted).

Estimates use the backend pricing engine and the current published price
list. They are NOT final: staff check every request, and the order created
on acceptance is priced again. A file whose price cannot be worked out
(no service chosen, page count unknown, no price set...) is "unpriced" and
the total says so.

Privacy: names, phone numbers and file names are never logged or audited.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models import document as doc
from backend.app.models import portal as model
from backend.app.models.document import Document
from backend.app.models.order import STATUS_LABELS as ORDER_STATUS_LABELS
from backend.app.models.order import Order
from backend.app.models.portal import PortalSubmission, PortalSubmissionItem
from backend.app.models.price_list import PriceListServiceTerms, PriceListVersion
from backend.app.models.service import PRINTING, TIERED, Service
from backend.app.services import audit, money, order_pricing
from backend.app.services.auth import validate_full_name
from backend.app.services.customers import normalise_phone
from backend.app.services.documents import records, storage
from backend.app.services.documents.records import STATUS_FOR_TYPE, FileRefusedError, Received
from backend.app.services.portal import PortalError
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import NotFoundError, PricingRuleError, ServiceRows, load_service

logger = logging.getLogger("printflow.portal")

MAX_FILES = 20
MAX_REQUEST_BYTES = 500 * 1024 * 1024
MAX_NEW_PER_ADDRESS_PER_HOUR = 5
MAX_PENDING = 50
DRAFT_LIFETIME = timedelta(hours=2)
TOKEN_BYTES = 32

# Reference codes: no 0/O, 1/I/L, 2/Z, 5/S, 6/G, 8/B (easy to read aloud).
REFERENCE_ALPHABET = "ACDEFHJKMNPQRTUVWXY3479"
_NOT_FOUND = "This request was not found. Start a new one, or ask at the counter."


@dataclass(frozen=True)
class Choices:
    """What the customer chose for one file (same meaning as an order line's)."""

    service_id: uuid.UUID | None
    selections: dict[str, str]
    sides: str | None = None
    copies: int = 1
    pages: int | None = None  # only when the file's own page count is unknown
    width_mm: int | None = None
    height_mm: int | None = None
    quantity: str | int | None = None
    addons: tuple[tuple[str, str | int], ...] = ()
    note: str | None = None


@dataclass(frozen=True)
class Estimate:
    total_pesewas: int  # sum of the priced files
    priced_items: int
    unpriced_items: int
    version_no: int | None

    @property
    def complete(self) -> bool:
        return self.unpriced_items == 0 and self.priced_items > 0


@dataclass(frozen=True)
class DraftView:
    submission: PortalSubmission
    items: list[PortalSubmissionItem]
    estimate: Estimate


@dataclass(frozen=True)
class TrackView:
    reference: str
    status: str
    status_label: str
    submitted_at: datetime | None
    files: int
    estimate_pesewas: int | None
    unpriced_items: int | None
    message: str | None
    order_number: str | None
    order_status_label: str | None


# --- helpers ---------------------------------------------------------------------------------------


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_reference(session: Session) -> str:
    while True:
        raw = "".join(secrets.choice(REFERENCE_ALPHABET) for _ in range(6))
        reference = f"{raw[:3]}-{raw[3:]}"
        if session.scalar(select(PortalSubmission.id).where(PortalSubmission.reference == reference)) is None:
            return reference


def _by_token(session: Session, token: str | None) -> PortalSubmission:
    if not token or len(token) > 100:
        raise PortalError("not_found", _NOT_FOUND, status=404)
    submission = session.scalar(
        select(PortalSubmission).where(PortalSubmission.token_hash == token_hash(token)).execution_options(
            populate_existing=True
        )
    )
    if submission is None:
        raise PortalError("not_found", _NOT_FOUND, status=404)
    return submission


def _draft(session: Session, token: str | None) -> PortalSubmission:
    submission = _by_token(session, token)
    if submission.status != model.DRAFT:
        raise PortalError("already_submitted", "This request has already been sent; it can no longer change.", 409)
    if submission.expires_at <= clock.utc_now():
        raise PortalError("expired", "This request expired before it was sent. Please start a new one.", 410)
    return submission


def _items(session: Session, submission_id: uuid.UUID) -> list[PortalSubmissionItem]:
    return list(
        session.scalars(
            select(PortalSubmissionItem)
            .where(PortalSubmissionItem.submission_id == submission_id)
            .order_by(PortalSubmissionItem.created_at, PortalSubmissionItem.id)
        )
    )


def _pending_count(session: Session) -> int:
    return int(
        session.scalar(
            select(func.count()).select_from(PortalSubmission).where(PortalSubmission.status.in_(model.PENDING_STATUSES))
        )
        or 0
    )


def _check_pending(session: Session) -> None:
    if _pending_count(session) >= MAX_PENDING:
        raise PortalError(
            "too_many_pending",
            "The shop has many requests waiting right now. Please try again later or ask at the counter.",
            503,
        )


def _clean_note(raw: str | None, what: str = "note") -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) > model.NOTE_MAX_LENGTH:
        raise PortalError("invalid_note", f"The {what} must be at most {model.NOTE_MAX_LENGTH} characters.")
    return text


def _current_version(session: Session) -> PriceListVersion | None:
    try:
        return order_pricing.current_version(session)
    except NotFoundError:
        return None


def offered_service(session: Session, service_id: uuid.UUID) -> ServiceRows:
    """A service customers may choose: ticked for the portal and not archived."""
    try:
        rows = load_service(session, service_id)
    except NotFoundError:
        raise PortalError("unknown_service", "That service is not offered here.") from None
    if not rows.service.portal_visible or rows.service.is_archived:
        raise PortalError("unknown_service", "That service is not offered here.")
    return rows


def price_item(
    session: Session, item: PortalSubmissionItem, version: PriceListVersion | None
) -> tuple[int | None, str | None]:
    """The item's estimate (pesewas) or why it is unpriced."""
    if item.service_id is None or item.pricing_inputs is None:
        return None, "no_service"
    service = session.get(Service, item.service_id)
    if service is None or not service.portal_visible or service.is_archived:
        return None, "service_unavailable"
    if version is None:
        return None, "no_price_list"
    inputs = order_pricing.inputs_from_json(item.pricing_inputs)
    if service.pricing_method in (PRINTING, TIERED) and inputs.pages is None:
        return None, "pages_unknown"
    try:
        priced = order_pricing.price_line(session, inputs, item.copies, version=version, correction=False)
    except PricingRuleError as error:
        return None, error.code[:40]
    except engine.PricingInputError as error:
        return None, error.code[:40]
    except engine.NotOfferedError:
        return None, "not_offered"
    return priced.subtotal_pesewas, None


def _estimate(session: Session, items: Sequence[PortalSubmissionItem], version: PriceListVersion | None) -> Estimate:
    total = priced = unpriced = 0
    for item in items:
        amount, _reason = price_item(session, item, version)
        if amount is None:
            unpriced += 1
        else:
            priced += 1
            total += amount
    return Estimate(total, priced, unpriced, version.version_no if version else None)


def _view(session: Session, submission: PortalSubmission) -> DraftView:
    items = _items(session, submission.id)
    return DraftView(submission, items, _estimate(session, items, _current_version(session)))


# --- catalogue ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OfferedService:
    rows: ServiceRows
    priced: bool  # has prices in the current published list


def catalogue(database: Database) -> list[OfferedService]:
    with database.read() as session:
        version = _current_version(session)
        services = session.scalars(
            select(Service)
            .where(Service.portal_visible.is_(True), Service.archived_at.is_(None))
            .order_by(Service.sort_order, Service.name)
        ).all()
        result = []
        for service in services:
            priced = version is not None and session.get(PriceListServiceTerms, (version.id, service.id)) is not None
            result.append(OfferedService(load_service(session, service.id), priced))
        return result


# --- drafts ---------------------------------------------------------------------------------------


def start_request(
    database: Database, *, full_name: str, phone: str, client_address: str
) -> tuple[DraftView, str]:
    """A new draft and its private token (returned once, never stored)."""
    name = validate_full_name(full_name)
    phone_text, digits = normalise_phone(phone)
    address = (client_address or "unknown")[:45]
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = clock.utc_now()
    with database.transaction() as session:
        _check_pending(session)
        recent = session.scalar(
            select(func.count())
            .select_from(PortalSubmission)
            .where(PortalSubmission.client_address == address, PortalSubmission.created_at >= now - timedelta(hours=1))
        )
        if (recent or 0) >= MAX_NEW_PER_ADDRESS_PER_HOUR:
            raise PortalError(
                "too_many_requests", "Too many requests from this device. Please try again later.", 429
            )
        submission = PortalSubmission(
            reference=_new_reference(session),
            token_hash=token_hash(token),
            customer_name=name,
            phone=phone_text,
            phone_digits=digits,
            client_address=address,
            status=model.DRAFT,
            expires_at=now + DRAFT_LIFETIME,
        )
        session.add(submission)
        session.flush()
        return _view(session, submission), token


def get_draft(database: Database, token: str | None) -> DraftView:
    with database.read() as session:
        return _view(session, _draft(session, token))


def check_file_allowed(database: Database, documents_dir: Path, token: str | None, size: int) -> None:
    """Before receiving any bytes. Checked again when the file is recorded."""
    with database.read() as session:
        submission = _draft(session, token)
        _check_room(session, submission, size)
    storage.check_free_space(documents_dir, size, keep_free=storage.PORTAL_MIN_FREE_BYTES)


def _check_room(session: Session, submission: PortalSubmission, size: int) -> None:
    items = _items(session, submission.id)
    if len(items) >= MAX_FILES:
        raise PortalError("too_many_files", f"A request can have at most {MAX_FILES} files.", 409)
    if sum(item.size_bytes for item in items) + size > MAX_REQUEST_BYTES:
        raise PortalError(
            "request_too_large", f"All files together must be at most {MAX_REQUEST_BYTES // (1024 * 1024)} MB.", 413
        )


def record_file(
    database: Database,
    documents_dir: Path,
    token: str | None,
    *,
    name: str,
    expected_type: str,
    received: Received,
    result: dict[str, Any],
) -> DraftView:
    """Keep a checked file in the draft (``documents\\portal``)."""
    if not result.get("ok"):
        raise FileRefusedError(str(result.get("code")), str(result.get("message")))
    detected = result["type"]
    page_count = result.get("page_count")
    if (
        detected != expected_type
        or detected not in STATUS_FOR_TYPE
        or (page_count is not None and not 1 <= page_count <= records.MAX_PAGE_COUNT)
    ):
        raise FileRefusedError("analysis_failed", "The file could not be checked safely, so it was not accepted.")
    item_id = new_id()
    target = storage.portal_draft_path(documents_dir, item_id)
    os.replace(received.path, target)
    try:
        with database.transaction() as session:
            submission = _draft(session, token)
            _check_room(session, submission, received.size)
            item = PortalSubmissionItem(
                id=item_id,
                submission_id=submission.id,
                original_name=name,
                detected_type=detected,
                size_bytes=received.size,
                sha256=received.sha256,
                page_count=page_count,
                analysis=json.dumps(result.get("analysis") or {}, sort_keys=True, separators=(",", ":")),
                copies=1,
            )
            session.add(item)
            session.flush()
            return _view(session, submission)
    except BaseException:
        storage.discard(target)
        raise


def _draft_item(session: Session, submission: PortalSubmission, item_id: uuid.UUID) -> PortalSubmissionItem:
    item = session.get(PortalSubmissionItem, item_id, populate_existing=True)
    if item is None or item.submission_id != submission.id:
        raise PortalError("file_not_found", "That file is not part of this request.", 404)
    return item


def remove_file(database: Database, documents_dir: Path, token: str | None, item_id: uuid.UUID) -> DraftView:
    with database.transaction() as session:
        submission = _draft(session, token)
        item = _draft_item(session, submission, item_id)
        session.delete(item)
        session.flush()
        view = _view(session, submission)
    storage.discard(storage.portal_draft_path(documents_dir, item_id))
    return view


def _inputs(session: Session, item: PortalSubmissionItem, choices: Choices) -> order_pricing.LinePricingInput | None:
    if choices.service_id is None:
        return None
    rows = offered_service(session, choices.service_id)
    service = rows.service
    pages = None
    if service.pricing_method in (PRINTING, TIERED):
        pages = item.page_count or choices.pages
    quantity = None
    if choices.quantity is not None:
        quantity = money.parse_decimal(
            choices.quantity, what="quantity", max_decimals=2, minimum=Decimal("0.01"), maximum=Decimal(engine.MAX_QUANTITY)
        )
    addons = tuple(
        engine.AddonRequest(
            key=key,
            quantity=money.parse_decimal(
                amount, what="quantity of the extra", max_decimals=3, minimum=Decimal("0.001"),
                maximum=engine.MAX_ADDON_METRES * 10,
            ),
        )
        for key, amount in choices.addons
    )
    return order_pricing.LinePricingInput(
        service_id=service.id,
        selections=dict(choices.selections),
        pages=pages,
        sides=choices.sides,
        width_mm=choices.width_mm,
        height_mm=choices.height_mm,
        quantity=quantity,
        addons=addons,
    )


def set_choices(database: Database, token: str | None, item_id: uuid.UUID, choices: Choices) -> DraftView:
    """Record what the customer wants done with one file and price it.

    Choices the catalogue does not allow are refused (the customer fixes
    them); a missing price only makes the file "unpriced"."""
    if isinstance(choices.copies, bool) or not 1 <= choices.copies <= model.MAX_COPIES:
        raise PortalError("invalid_copies", f"Copies must be from 1 to {model.MAX_COPIES:,}.")
    if choices.pages is not None and not 1 <= choices.pages <= model.MAX_CUSTOMER_PAGES:
        raise PortalError("invalid_pages", f"Pages must be from 1 to {model.MAX_CUSTOMER_PAGES:,}.")
    note = _clean_note(choices.note)
    with database.transaction() as session:
        submission = _draft(session, token)
        item = _draft_item(session, submission, item_id)
        inputs = _inputs(session, item, choices)
        item.service_id = inputs.service_id if inputs else None
        item.pricing_inputs = order_pricing.inputs_to_json(inputs) if inputs else None
        item.copies = choices.copies
        item.customer_pages = choices.pages if item.page_count is None else None
        item.note = note
        version = _current_version(session)
        # Check the choices against the catalogue by pricing them now. When the
        # pages are unknown (Office files) the price waits for staff.
        pages_missing = inputs is not None and inputs.pages is None and _pages_for_method(session, inputs.service_id)
        if inputs is not None and version is not None and not pages_missing:
            try:
                order_pricing.price_line(session, inputs, choices.copies, version=version, correction=False)
            except engine.PricingInputError as error:
                raise PortalError(error.code, error.message) from None
            except (engine.NotOfferedError, PricingRuleError):
                pass  # no price for this combination: unpriced, staff decide
        amount, reason = price_item(session, item, version)
        item.estimate_pesewas = amount
        item.unpriced_reason = reason
        session.flush()
        return _view(session, submission)


def _pages_for_method(session: Session, service_id: uuid.UUID) -> bool:
    """Does this service's price depend on the page count?"""
    service = session.get(Service, service_id)
    return service is not None and service.pricing_method in (PRINTING, TIERED)


def submit(database: Database, documents_dir: Path, token: str | None, note: str | None) -> DraftView:
    """Send the request to the shop: each file becomes a portal document."""
    clean = _clean_note(note, "message")
    moved: list[tuple[Path, Path]] = []
    try:
        with database.transaction() as session:
            submission = _draft(session, token)
            _check_pending(session)
            items = _items(session, submission.id)
            if not items:
                raise PortalError("no_files", "Add at least one file before sending.", 409)
            version = _current_version(session)
            for item in items:
                amount, reason = price_item(session, item, version)
                item.estimate_pesewas, item.unpriced_reason = amount, reason
                document_id = new_id()
                source = storage.portal_draft_path(documents_dir, item.id)
                size, sha256 = records.fingerprint(source)
                if (size, sha256) != (item.size_bytes, item.sha256):
                    raise PortalError(
                        "file_changed", "One of the files could not be read again. Remove it and upload it again.", 409
                    )
                key = storage.store_original(documents_dir, source, document_id)
                moved.append((storage.path_of(documents_dir, key), source))
                session.add(
                    Document(
                        id=document_id,
                        order_id=None,
                        submission_id=submission.id,
                        source=doc.SOURCE_PORTAL,
                        original_name=item.original_name,
                        detected_type=item.detected_type,
                        size_bytes=item.size_bytes,
                        sha256=item.sha256,
                        storage_key=key,
                        status=STATUS_FOR_TYPE[item.detected_type],
                        page_count=item.page_count,
                        analysis=item.analysis,
                    )
                )
                session.flush()
                item.document_id = document_id
            session.flush()  # items change while the request is still a draft (trigger)
            estimate = _estimate(session, items, version)
            submission.status = model.SUBMITTED
            submission.submitted_at = clock.utc_now()
            submission.customer_note = clean
            submission.price_list_version_id = version.id if version else None
            submission.estimate_pesewas = estimate.total_pesewas if estimate.priced_items else None
            submission.unpriced_items = estimate.unpriced_items
            session.flush()
            audit.record(
                session,
                action="portal.submitted",
                outcome="success",
                target_type="portal_submission",
                target_id=submission.id,
                details={
                    "files": len(items),
                    "estimate_pesewas": submission.estimate_pesewas,
                    "unpriced_items": estimate.unpriced_items,
                },
            )
            return DraftView(submission, items, estimate)
    except BaseException:
        # Not recorded: put the files back where the draft expects them.
        for original, draft in reversed(moved):
            try:
                os.chmod(original, 0o600)
                os.replace(original, draft)
            except OSError:
                logger.warning("Could not return a portal file to its draft after a failed submission")
        raise


# --- tracking ----------------------------------------------------------------------------------------


def track(database: Database, token: str | None) -> TrackView:
    with database.read() as session:
        submission = _by_token(session, token)
        files = int(
            session.scalar(
                select(func.count())
                .select_from(PortalSubmissionItem)
                .where(PortalSubmissionItem.submission_id == submission.id)
            )
            or 0
        )
        order = session.get(Order, submission.order_id) if submission.order_id else None
        status = submission.status
        if status == model.DRAFT and submission.expires_at <= clock.utc_now():
            status = model.EXPIRED
        return TrackView(
            reference=submission.reference,
            status=status,
            status_label=model.STATUS_LABELS[status],
            submitted_at=submission.submitted_at,
            files=files,
            estimate_pesewas=submission.estimate_pesewas,
            unpriced_items=submission.unpriced_items,
            message=submission.rejection_message if status == model.REJECTED else None,
            order_number=order.order_number if order else None,
            order_status_label=ORDER_STATUS_LABELS[order.status] if order else None,
        )


# --- expiry ------------------------------------------------------------------------------------------


def expire_drafts(database: Database, documents_dir: Path) -> int:
    """Drafts older than 2 hours: delete their files and mark them expired.
    Also deletes draft files left without an item (e.g. after a crash)."""
    now = clock.utc_now()
    with database.transaction() as session:
        stale = list(
            session.scalars(
                select(PortalSubmission).where(PortalSubmission.status == model.DRAFT, PortalSubmission.expires_at <= now)
            )
        )
        for submission in stale:
            for item in _items(session, submission.id):
                session.delete(item)
            session.flush()
            submission.status = model.EXPIRED
        if stale:
            session.flush()
            audit.record(session, action="portal.drafts_expired", outcome="success", details={"requests": len(stale)})
        keep = set(
            session.scalars(
                select(PortalSubmissionItem.id)
                .join(PortalSubmission, PortalSubmission.id == PortalSubmissionItem.submission_id)
                .where(PortalSubmission.status == model.DRAFT)
            )
        )
    storage.clean_portal_drafts(documents_dir, keep)
    return len(stale)
