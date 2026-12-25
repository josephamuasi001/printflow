"""Customer side of the upload portal (Phase 7 M3; orders since Phase 12).

A customer starts a request with a name and phone number and receives a
private link token (shown once; only its SHA-256 fingerprint is stored).
With it they upload files (checked exactly like staff uploads), choose how
each is printed, see the price, and send it. Sending creates a real order
straight away (Phase 12, owner's decision). After that the same token shows
the order's status (tracking), nothing else.

Phase 12 rules (owner's decisions):

- PDF files and pictures (JPEG, PNG) are priced here. Word, Excel,
  PowerPoint, RTF and text files are accepted too (P2, owner's decision
  2026-12-18) with the same safety checks as staff uploads, but their pages
  cannot be counted before staff prepare them, so they are "priced by the
  shop": the customer's choices are kept, the order line stays unpriced and
  the order waits at checkout until staff price it. Other types are refused
  before any bytes are received.
- Each file is printed on A4 standard paper with the customer's colour,
  sides, copies and lamination (see print_options.py). The customer never
  chooses a service or sends a price.
- The price comes from the backend pricing engine and the current published
  price list. When the customer sends the request it is priced again; if the
  total or the price list differs from the one they were shown, nothing is
  created and they see the new price to confirm (``price_changed``).
- The order is a walk-in in the customer's name; their phone number stays
  on this request (never a new customer record, never merged by phone).
  Staff accept it, and may link it to an existing customer later.

Owner's limits (changeable later): 20 files and 500 MB per request, 5 new
requests per device (network address) per hour, at most 50 orders waiting
to be accepted, uploads refused when less than 5 GB of disk would stay free,
and a request not sent within 2 hours expires (its files are deleted).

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
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models import document as doc
from backend.app.models import order as order_model
from backend.app.models import order_line as order_line_model
from backend.app.models import portal as model
from backend.app.models.document import Document
from backend.app.models.order import Order
from backend.app.models.order_line import DESCRIPTION_MAX_LENGTH, OrderLine
from backend.app.models.portal import PortalSubmission, PortalSubmissionItem
from backend.app.models.price_list import PriceListVersion
from backend.app.models.service import Service
from backend.app.services import audit, order_pricing, order_progress, page_sets
from backend.app.services import orders as order_service
from backend.app.services.auth import validate_full_name
from backend.app.services.customers import normalise_phone
from backend.app.services.documents import isolation, records, storage
from backend.app.services.documents.records import STATUS_FOR_TYPE, FileRefusedError, Received
from backend.app.services.portal import PortalError, counting, print_options
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import NotFoundError, PricingRuleError

logger = logging.getLogger("printflow.portal")

PRICE_CHECK_FAILED = "We could not confirm your price, so nothing was sent. Please ask at the counter."

MAX_FILES = 20
MAX_REQUEST_BYTES = 500 * 1024 * 1024
MAX_NEW_PER_ADDRESS_PER_HOUR = 5
MAX_PENDING = 50
# W-series: the online portal (through the tunnel) has its own, stricter
# limits, counted apart from the Wi-Fi portal so internet traffic can never
# block customers in the shop. Cloudflare's free plan refuses uploads over
# 100 MB, so online files are kept under that.
MAX_NEW_ONLINE_PER_ADDRESS_PER_HOUR = 3
MAX_PENDING_ONLINE = 20
ONLINE_MAX_FILE_BYTES = 90 * 1024 * 1024
DRAFT_LIFETIME = timedelta(hours=2)
TOKEN_BYTES = 32

# Owner's decisions: PDF files and pictures, priced here (Phase 12); Office
# and text files, priced by the shop after staff prepare them (P2).
PRICED_TYPES = (doc.PDF, doc.JPEG, doc.PNG)
COUNTER_TYPES = (doc.DOC, doc.DOCX, doc.XLS, doc.XLSX, doc.PPT, doc.PPTX, doc.RTF, doc.TXT)
PORTAL_TYPES = PRICED_TYPES + COUNTER_TYPES
PORTAL_EXTENSIONS = (
    ".doc", ".docx", ".jpeg", ".jpg", ".pdf", ".png", ".ppt", ".pptx", ".rtf", ".txt", ".xls", ".xlsx",
)
TYPE_REFUSED = (
    "This kind of file cannot be sent here. Send PDF, photos (JPG, PNG), Word, Excel, PowerPoint, RTF or text "
    "files, or ask at the counter."
)
# Why an Office or text file has no price yet (shown to the customer).
COUNTER_PRICED = "priced_by_shop"
# K2: the colour pages do not fit the file once its pages were counted.
COLOUR_PAGES_UNFIT = "colour_pages_unfit"

# Reference codes: no 0/O, 1/I/L, 2/Z, 5/S, 6/G, 8/B (easy to read aloud).
REFERENCE_ALPHABET = "ACDEFHJKMNPQRTUVWXY3479"
_NOT_FOUND = "This request was not found. Start a new one, or ask at the counter."

# What the customer sees on the tracking page for each stage of their order.
_TRACK_LABELS = {
    order_model.RECEIVED: "Received, waiting for the shop to accept it",
    order_model.IN_PROGRESS: "Being printed",
    order_model.READY_FOR_PICKUP: "Ready for pickup",
    order_model.COLLECTED: "Collected",
    order_model.CANCELLED: "Cancelled",
}
_ACCEPTED_LABEL = "Accepted by the shop"
_CANCELLED_MESSAGE = "This order was cancelled. Please ask at the counter."


@dataclass(frozen=True)
class Choices:
    """How the customer wants one file printed (A4, standard paper)."""

    colour: str
    sides: str
    copies: int = 1
    laminate: bool = False
    note: str | None = None
    colour_pages: str | None = None  # K2: e.g. "1, 3, 7-9" (with colour = "colour")
    orientation: str | None = None  # O1: "portrait" / "landscape"; None = Automatic


@dataclass(frozen=True)
class Estimate:
    total_pesewas: int  # sum of the priced files
    priced_items: int
    unpriced_items: int  # files that cannot be ordered as chosen
    version_no: int | None
    counter_items: int = 0  # Office and text files: priced by the shop later
    counting_items: int = 0  # P5: Office files whose pages the shop PC is counting now

    @property
    def complete(self) -> bool:
        """Every file is either priced or priced by the shop: it can be sent."""
        return self.unpriced_items == 0 and self.counting_items == 0 and self.priced_items + self.counter_items > 0


@dataclass(frozen=True)
class DraftView:
    submission: PortalSubmission
    items: list[PortalSubmissionItem]
    estimate: Estimate


@dataclass(frozen=True)
class SubmitResult:
    """Either the order was created, or the price changed (nothing created;
    ``view`` holds the new prices for the customer to confirm)."""

    view: DraftView
    order: Order | None

    @property
    def price_changed(self) -> bool:
        return self.order is None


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
    # Files the shop still has to price (Office and text files) while the
    # order has no total yet; 0 once staff priced it.
    counter_files: int = 0
    payment: PaymentView | None = None  # orders sent from the portal, not cancelled
    # Received → Accepted → Printing → Paid → Ready (orders only; empty if cancelled).
    progress: tuple[order_progress.Step, ...] = ()
    # P7: the shop edited a file and updated its price: (before, after) in pesewas.
    price_update: tuple[int, int] | None = None


# Payment as the customer sees it (Phase 12). Staff record every payment
# (Phase 9 payments); the customer only says how they will pay.
UNPAID = "unpaid"  # no payment method chosen yet
PROCESSING = "processing"  # method chosen, the shop has not recorded the full amount yet
PAID = "paid"  # the shop recorded payments covering the whole total


@dataclass(frozen=True)
class PaymentView:
    status: str
    choice: str | None  # "cash" or "mobile_money"
    total_pesewas: int
    paid_pesewas: int
    balance_pesewas: int
    momo_number: str | None  # the shop's MoMo details; None: MoMo not offered
    momo_name: str | None
    # W3: an online order (paid in full by MoMo before printing) and the
    # transaction ID the customer typed (staff check it before recording).
    online: bool = False
    momo_claim_id: str | None = None


@dataclass(frozen=True)
class Offer:
    """What the upload page may offer now (shown before any upload)."""

    available: bool
    message: str | None  # why not, for the customer
    setup: print_options.PrintSetup | None
    lamination_pesewas: int | None  # the extra's price, when offered and priced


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


def _pending_count(session: Session, online: bool = False) -> int:
    """Portal orders nobody has accepted yet, plus old-style requests still
    waiting for review (sent before Phase 12). Wi-Fi and online apart."""
    waiting_orders = session.scalar(
        select(func.count())
        .select_from(Order)
        .where(
            Order.source == order_model.PORTAL,
            Order.status == order_model.RECEIVED,
            Order.accepted_at.is_(None),
            Order.online.is_(online),
        )
    )
    waiting_requests = session.scalar(
        select(func.count())
        .select_from(PortalSubmission)
        .where(PortalSubmission.status.in_(model.PENDING_STATUSES), PortalSubmission.online.is_(online))
    )
    return int(waiting_orders or 0) + int(waiting_requests or 0)


def _check_pending(session: Session, online: bool = False) -> None:
    if _pending_count(session, online) >= (MAX_PENDING_ONLINE if online else MAX_PENDING):
        raise PortalError(
            "too_many_pending",
            "The shop has many orders waiting right now. Please try again later or ask at the counter.",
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
    """The price list portal prices come from, or None when none is usable:
    nothing published, or the published list holds taxes. Taxes are off
    (Phase 6), and the portal's price is the sum of its lines: with a tax
    the order's total would differ from the price the customer confirmed.
    Publishing refuses taxes; this guards lists published before that."""
    try:
        version = order_pricing.current_version(session)
    except NotFoundError:
        return None
    if order_pricing.version_taxes(session, version):
        return None
    return version


def check_upload_type(expected_type: str) -> None:
    """Before receiving any bytes: the file name must be a PDF or picture.
    The content is checked again after the upload (record_file)."""
    if expected_type not in PORTAL_TYPES:
        raise PortalError("file_type_not_accepted", TYPE_REFUSED, 415)


def price_item(
    session: Session, item: PortalSubmissionItem, version: PriceListVersion | None
) -> tuple[int | None, str | None]:
    """The item's price (pesewas) with its stored choices, or why it has none."""
    if item.detected_type in COUNTER_TYPES and item.page_count is None:
        # P5: still being counted, or priced by the shop (not countable here).
        return None, counting.COUNTING if item.unpriced_reason == counting.COUNTING else COUNTER_PRICED
    if item.service_id is None or item.pricing_inputs is None:
        return None, "no_service"
    service = session.get(Service, item.service_id)
    if service is None or service.is_archived:
        return None, "service_unavailable"
    if version is None:
        return None, "no_price_list"
    inputs = order_pricing.inputs_from_json(item.pricing_inputs)
    if inputs.pages is None:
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
    total = priced = unpriced = counter = counting_now = 0
    for item in items:
        amount, reason = price_item(session, item, version)
        if reason == counting.COUNTING:
            counting_now += 1
        elif reason == COUNTER_PRICED:
            counter += 1
        elif amount is None:
            unpriced += 1
        else:
            priced += 1
            total += amount
    return Estimate(total, priced, unpriced, version.version_no if version else None, counter, counting_now)


def _view(session: Session, submission: PortalSubmission) -> DraftView:
    items = _items(session, submission.id)
    return DraftView(submission, items, _estimate(session, items, _current_version(session)))


def _apply_choices(
    session: Session,
    item: PortalSubmissionItem,
    setup: print_options.PrintSetup,
    version: PriceListVersion | None,
    *,
    colour: str,
    sides: str,
    copies: int,
    laminate: bool,
    colour_pages: str | None = None,
    orientation: str | None = None,
) -> None:
    """Store the choices as the engine's input and price them now. A
    combination the price list does not offer is refused (the customer picks
    another); without a published price list the file stays unpriced.
    Office and text files keep the choices (pages unknown) for staff, and
    are priced by the shop."""
    if item.detected_type in COUNTER_TYPES and item.page_count is None:
        item.service_id = setup.service_id
        item.pricing_inputs = order_pricing.inputs_to_json(
            setup.inputs(
                pages=None, colour=colour, sides=sides, laminate=laminate, colour_pages=colour_pages, orientation=orientation
            )
        )
        item.copies = copies
        item.customer_pages = None
        still_counting = item.unpriced_reason == counting.COUNTING
        item.estimate_pesewas, item.unpriced_reason = None, counting.COUNTING if still_counting else COUNTER_PRICED
        return
    if item.page_count is None:
        raise PortalError("pages_unknown", "The number of pages in this file could not be read.", 422)
    inputs = setup.inputs(
        pages=item.page_count,
        colour=colour,
        sides=sides,
        laminate=laminate,
        colour_pages=colour_pages,
        orientation=orientation,
    )
    if version is not None:
        try:
            order_pricing.price_line(session, inputs, copies, version=version, correction=False)
        except engine.PricingInputError as error:
            raise PortalError(error.code, error.message) from None
        except (engine.NotOfferedError, PricingRuleError):
            raise PortalError(
                "not_offered", "That choice is not available right now. Please choose another or ask at the counter."
            ) from None
    item.service_id = setup.service_id
    item.pricing_inputs = order_pricing.inputs_to_json(inputs)
    item.copies = copies
    item.customer_pages = None
    amount, reason = price_item(session, item, version)
    item.estimate_pesewas = amount
    item.unpriced_reason = reason


# --- what the page may offer ---------------------------------------------------------------------------


def offer(database: Database) -> Offer:
    with database.read() as session:
        try:
            setup = print_options.current(session)
        except PortalError as error:
            return Offer(False, error.message, None, None)
        version = _current_version(session)
        if version is None:
            return Offer(False, print_options.NOT_AVAILABLE, None, None)
        lamination = None
        if setup.lamination_key is not None:
            # The extra's own price: one page with and without it.
            def one_page(laminate: bool) -> int | None:
                inputs = setup.inputs(pages=1, colour=setup.colours[0].key, sides=engine.SINGLE, laminate=laminate)
                try:
                    return order_pricing.price_line(session, inputs, 1, version=version, correction=False).subtotal_pesewas
                except (engine.PricingInputError, engine.NotOfferedError, PricingRuleError):
                    return None

            with_it, without = one_page(True), one_page(False)
            if with_it is not None and without is not None:
                lamination = with_it - without
            else:
                setup = print_options.PrintSetup(
                    setup.service_id, setup.service_name, setup.size_key, setup.stock_key, setup.colours, None, None
                )
        return Offer(True, None, setup, lamination)


# --- drafts ---------------------------------------------------------------------------------------


def start_request(
    database: Database, *, full_name: str, phone: str, client_address: str, online: bool = False
) -> tuple[DraftView, str]:
    """A new draft and its private token (returned once, never stored).
    ``online``: started on the online portal (W-series), with its own limits."""
    name = validate_full_name(full_name)
    phone_text, digits = normalise_phone(phone)
    address = (client_address or "unknown")[:45]
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = clock.utc_now()
    with database.transaction() as session:
        print_options.current(session)  # not offered: say so before any upload
        if online:
            from backend.app.services.portal import settings as portal_settings

            if portal_settings.read(session).momo_number is None:  # W3: online orders are paid by MoMo
                raise PortalError(
                    "momo_not_offered", "Online ordering is not available right now. Please contact the shop.", 503
                )
        _check_pending(session, online)
        recent = session.scalar(
            select(func.count())
            .select_from(PortalSubmission)
            .where(
                PortalSubmission.client_address == address,
                PortalSubmission.online.is_(online),
                PortalSubmission.created_at >= now - timedelta(hours=1),
            )
        )
        if (recent or 0) >= (MAX_NEW_ONLINE_PER_ADDRESS_PER_HOUR if online else MAX_NEW_PER_ADDRESS_PER_HOUR):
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
            online=online,
            status=model.DRAFT,
            expires_at=now + DRAFT_LIFETIME,
        )
        session.add(submission)
        session.flush()
        return _view(session, submission), token


def get_draft(database: Database, token: str | None) -> DraftView:
    with database.read() as session:
        return _view(session, _draft(session, token))


def check_file_allowed(
    database: Database, documents_dir: Path, token: str | None, size: int, expected_type: str
) -> None:
    """Before receiving any bytes. Checked again when the file is recorded."""
    check_upload_type(expected_type)
    with database.read() as session:
        submission = _draft(session, token)
        if submission.online and size > ONLINE_MAX_FILE_BYTES:
            raise PortalError(
                "file_too_large",
                f"Online, each file must be at most {ONLINE_MAX_FILE_BYTES // (1024 * 1024)} MB. "
                "Bring larger files to the shop.",
                413,
            )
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
    """Keep a checked file in the draft (``documents\\portal``), priced with
    the default choices: black and white, single-sided, 1 copy, no lamination."""
    if not result.get("ok"):
        raise FileRefusedError(str(result.get("code")), str(result.get("message")))
    detected = result["type"]
    page_count = result.get("page_count")
    if detected not in PORTAL_TYPES:
        raise PortalError("file_type_not_accepted", TYPE_REFUSED, 415)
    if detected in COUNTER_TYPES:
        page_count = None  # counted when staff prepare the file (priced by the shop)
    elif detected != doc.PDF and page_count is None:
        page_count = 1  # a photo prints on one page (analysis counts pages only for PDFs)
    if (
        detected != expected_type
        or detected not in STATUS_FOR_TYPE
        or (detected not in COUNTER_TYPES and (page_count is None or not 1 <= page_count <= records.MAX_PAGE_COUNT))
    ):
        raise FileRefusedError("analysis_failed", "The file could not be checked safely, so it was not accepted.")
    item_id = new_id()
    target = storage.portal_draft_path(documents_dir, item_id)
    os.replace(received.path, target)
    picture = storage.portal_thumbnail_path(documents_dir, item_id)
    if detected in PRICED_TYPES:
        # D1: a small picture of the first page (in the separate checking process).
        isolation.run_thumbnail(target, detected, picture)
    try:
        with database.transaction() as session:
            submission = _draft(session, token)
            _check_room(session, submission, received.size)
            setup = print_options.current(session)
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
            colour = next((c.key for c in setup.colours if c.key == "black_white"), setup.colours[0].key)
            try:
                _apply_choices(
                    session, item, setup, _current_version(session), colour=colour, sides=engine.SINGLE, copies=1, laminate=False
                )
            except PortalError:
                item.unpriced_reason = "not_offered"  # the customer picks another choice
            if counting.countable(detected) and _counted_or_counting(session, submission.id) < counting.COUNT_LIMIT:
                # P5: the shop PC counts its pages now, so the price is known before sending.
                item.estimate_pesewas, item.unpriced_reason = None, counting.COUNTING
            session.flush()
            return _view(session, submission)
    except BaseException:
        storage.discard(target)
        storage.discard(picture)
        raise


def _counted_or_counting(session: Session, submission_id: uuid.UUID) -> int:
    """Office files of this request the shop PC has counted or is counting (P5)."""
    return sum(
        1
        for item in _items(session, submission_id)
        if item.detected_type in COUNTER_TYPES and (item.page_count is not None or item.unpriced_reason == counting.COUNTING)
    )


def finish_counting(database: Database, item_id: uuid.UUID, pages: int | None) -> None:
    """P5: the shop PC counted a draft file's pages (or could not). Price it
    with the customer's choices; if it could not, the shop prices it (P2)."""
    with database.transaction() as session:
        item = session.get(PortalSubmissionItem, item_id)
        if item is None or item.unpriced_reason != counting.COUNTING or item.page_count is not None:
            return
        submission = session.get(PortalSubmission, item.submission_id)
        if submission is None or submission.status != model.DRAFT:
            return
        if pages is None:
            item.estimate_pesewas, item.unpriced_reason = None, COUNTER_PRICED
            return
        item.page_count = pages
        setup = print_options.current(session)
        chosen = print_options.choices_of(order_pricing.inputs_from_json(item.pricing_inputs)) if item.pricing_inputs else None
        try:
            _apply_choices(
                session,
                item,
                setup,
                _current_version(session),
                colour=chosen.colour if chosen else next((c.key for c in setup.colours if c.key == "black_white"), setup.colours[0].key),
                sides=chosen.sides if chosen else engine.SINGLE,
                copies=item.copies,
                laminate=chosen.laminate if chosen else False,
                colour_pages=chosen.colour_pages if chosen else None,
                orientation=chosen.orientation if chosen else None,
            )
        except PortalError as error:
            # K2: colour pages that do not fit the counted file are the
            # customer's to fix (never changed for them).
            reason = COLOUR_PAGES_UNFIT if error.code.startswith("colour_pages") else "not_offered"
            item.estimate_pesewas, item.unpriced_reason = None, reason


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
    storage.discard(storage.portal_thumbnail_path(documents_dir, item_id))
    return view


def set_choices(database: Database, token: str | None, item_id: uuid.UUID, choices: Choices) -> DraftView:
    """Record how the customer wants one file printed and price it."""
    if isinstance(choices.copies, bool) or not isinstance(choices.copies, int) or not 1 <= choices.copies <= model.MAX_COPIES:
        raise PortalError("invalid_copies", f"Copies must be from 1 to {model.MAX_COPIES:,}.")
    if not isinstance(choices.laminate, bool):
        raise PortalError("invalid_laminate", "Lamination must be yes or no.")
    note = _clean_note(choices.note)
    with database.transaction() as session:
        submission = _draft(session, token)
        item = _draft_item(session, submission, item_id)
        setup = print_options.current(session)
        _apply_choices(
            session,
            item,
            setup,
            _current_version(session),
            colour=choices.colour,
            sides=choices.sides,
            copies=choices.copies,
            laminate=choices.laminate,
            colour_pages=choices.colour_pages,
            orientation=choices.orientation,
        )
        item.note = note
        session.flush()
        return _view(session, submission)


# --- sending: the request becomes an order -----------------------------------------------------------


def _description(item: PortalSubmissionItem) -> str:
    return " ".join(item.original_name.split())[:DESCRIPTION_MAX_LENGTH]


def _counter_line(item: PortalSubmissionItem, setup: print_options.PrintSetup) -> order_service.LineInput:
    """An Office or text file's order line: unpriced (staff price it after
    preparing the file), with the customer's choices written in its notes so
    nobody has to ask again. The choices also stay on the request's item."""
    inputs = order_pricing.inputs_from_json(item.pricing_inputs)  # type: ignore[arg-type]
    chosen = print_options.choices_of(inputs)
    label = next((c.label for c in setup.colours if c.key == chosen.colour), chosen.colour)
    if chosen.colour in order_line_model.COLOUR_MODES:
        colour_mode = chosen.colour
    else:
        colour_mode = order_line_model.BLACK_WHITE if "black" in label.lower() else order_line_model.COLOUR
    if chosen.colour_pages:
        label = f"Some pages in colour (pages {page_sets.label(page_sets.parse(chosen.colour_pages))}, the rest black and white)"
    parts = [label, print_options.SIDE_LABELS.get(chosen.sides, chosen.sides).lower()]
    if chosen.orientation:
        parts.append(chosen.orientation)
    if chosen.laminate:
        parts.append(setup.lamination_label.lower() if setup.lamination_label else "lamination")
    notes = "Price at the counter (pages counted after preparing the file). Customer chose: " + ", ".join(parts) + "."
    if item.note:
        notes += "\n" + item.note
    return order_service.LineInput(
        description=_description(item), copies=item.copies, colour_mode=colour_mode, notes=notes, pricing=None
    )


def submit(
    database: Database,
    documents_dir: Path,
    token: str | None,
    note: str | None,
    *,
    quoted_total_pesewas: int,
    quoted_version: int,
) -> SubmitResult:
    """Price the request again and, if the customer saw exactly this price,
    create the order in ONE transaction: the order (walk-in, Received,
    source portal), one priced line per file, the stored documents, the
    order's history and the audit entry. Otherwise nothing is created and the
    new prices are returned for the customer to confirm."""
    clean = _clean_note(note, "message")
    if isinstance(quoted_total_pesewas, bool) or not isinstance(quoted_total_pesewas, int) or quoted_total_pesewas < 0:
        raise PortalError("invalid_quote", "Refresh the page to see the current price.")
    moved: list[tuple[Path, Path]] = []
    try:
        with database.transaction() as session:
            submission = _draft(session, token)
            _check_pending(session, submission.online)
            items = _items(session, submission.id)
            if not items:
                raise PortalError("no_files", "Add at least one file before sending.", 409)
            setup = print_options.current(session)
            version = _current_version(session)
            if version is None:
                raise PortalError("not_available", print_options.NOT_AVAILABLE, 503)

            # Price every file again with the current setup and price list.
            lines: list[order_service.LineInput] = []
            total = 0
            counter = 0
            for item in items:
                if item.detected_type in COUNTER_TYPES and item.page_count is None and item.unpriced_reason == counting.COUNTING:
                    raise PortalError(
                        "still_counting", "Wait a moment: the shop's computer is still counting the pages of a file.", 409
                    )
                if item.detected_type in COUNTER_TYPES and item.page_count is None:
                    if item.pricing_inputs is None:
                        raise PortalError("choices_missing", "Choose how each file is printed before sending.", 409)
                    counter += 1
                    lines.append(_counter_line(item, setup))
                    continue
                if item.pricing_inputs is None or item.page_count is None:
                    raise PortalError("choices_missing", "Choose how each file is printed before sending.", 409)
                chosen = print_options.choices_of(order_pricing.inputs_from_json(item.pricing_inputs))
                try:
                    _apply_choices(
                        session,
                        item,
                        setup,
                        version,
                        colour=chosen.colour,
                        sides=chosen.sides,
                        copies=item.copies,
                        laminate=chosen.laminate,
                        colour_pages=chosen.colour_pages,
                        orientation=chosen.orientation,
                    )
                except PortalError:
                    item.estimate_pesewas, item.unpriced_reason = None, "not_offered"
                if item.estimate_pesewas is None or item.pricing_inputs is None:
                    session.flush()
                    raise PortalError(
                        "not_priced", "One of the files cannot be priced right now. Change its choices or ask at the counter.", 409
                    )
                total += item.estimate_pesewas
                lines.append(
                    order_service.LineInput(
                        description=_description(item),
                        copies=item.copies,
                        notes=item.note,
                        pricing=order_pricing.inputs_from_json(item.pricing_inputs),
                    )
                )
            session.flush()
            if total != quoted_total_pesewas or version.version_no != quoted_version:
                # The new prices are kept on the draft (it is still a draft).
                return SubmitResult(_view(session, submission), None)

            new = order_service.prepare_order(lines=lines, walk_in_name=submission.customer_name, customer_notes=clean)
            order = order_service.insert_order(
                session, None, (), new, source=order_model.PORTAL, online=submission.online
            )
            # With files priced by the shop the order has no total yet.
            if order.total_pesewas != (None if counter else total):
                # Must never happen: the order is priced like the quote. Roll
                # everything back (files too, below) and tell the customer
                # plainly. Logged without names, phones or file names.
                logger.error(
                    "portal order total %s differs from the confirmed price %s; nothing was sent",
                    order.total_pesewas,
                    total,
                )
                raise PortalError("price_check_failed", PRICE_CHECK_FAILED, 409)

            # Line n was made from file n (same loop above), so each file is
            # linked to its own line: exact, not guessed (Phase 12 M5).
            order_lines = list(
                session.scalars(
                    select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.line_no)
                )
            )
            if len(order_lines) != len(items):  # must never happen; rolled back like the price check
                logger.error("portal order has %s lines for %s files; nothing was sent", len(order_lines), len(items))
                raise PortalError("price_check_failed", PRICE_CHECK_FAILED, 409)
            for item, order_line in zip(items, order_lines, strict=True):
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
                        order_id=order.id,
                        order_line_id=order_line.id,
                        submission_id=submission.id,
                        source=doc.SOURCE_PORTAL,
                        original_name=item.original_name,
                        detected_type=item.detected_type,
                        size_bytes=item.size_bytes,
                        sha256=item.sha256,
                        storage_key=key,
                        status=STATUS_FOR_TYPE[item.detected_type],
                        # Pictures are counted when converted, as for staff uploads.
                        page_count=item.page_count if item.detected_type == doc.PDF else None,
                        analysis=item.analysis,
                    )
                )
                session.flush()
                item.document_id = document_id
            session.flush()  # items change while the request is still a draft (trigger)

            submission.status = model.ORDERED
            submission.order_id = order.id
            submission.submitted_at = clock.utc_now()
            submission.customer_note = clean
            submission.price_list_version_id = version.id
            submission.estimate_pesewas = total
            submission.unpriced_items = counter  # files the shop prices
            session.flush()
            audit.record(
                session,
                action="portal.order_submitted",
                outcome="success",
                target_type="order",
                target_id=order.id,
                details={
                    "files": len(items),
                    "total_pesewas": total,
                    "price_list_version": version.version_no,
                    "priced_by_shop": counter,
                },
            )
            return SubmitResult(DraftView(submission, items, _estimate(session, items, version)), order)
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


def _payment_view(session: Session, order: Order) -> PaymentView | None:
    if order.status == order_model.CANCELLED or not order.total_pesewas:
        return None
    from backend.app.services.payments import _paid_total
    from backend.app.services.portal import settings as portal_settings

    paid = _paid_total(session, order.id)
    balance = max(order.total_pesewas - paid, 0)
    if balance == 0:
        status = PAID
    elif order.payment_choice is not None:
        status = PROCESSING
    else:
        status = UNPAID
    shop = portal_settings.read(session)
    return PaymentView(
        status=status,
        choice=order.payment_choice,
        total_pesewas=order.total_pesewas,
        paid_pesewas=paid,
        balance_pesewas=balance,
        momo_number=shop.momo_number,
        momo_name=shop.momo_name,
        online=order.online,
        momo_claim_id=order.momo_claim_id,
    )


def claim_momo(database: Database, token: str | None, transaction_id: object) -> TrackView:
    """W3: an online customer who has sent the MoMo payment types its
    transaction ID. Nothing is paid here: staff check the ID in the shop's
    MoMo statement, then record the payment (the ID is prefilled). It can be
    corrected until the order is fully paid."""
    from backend.app.services import payments as payment_service
    from backend.app.services.portal import settings as portal_settings

    try:
        clean = payment_service.clean_transaction_id("mobile_money", transaction_id if isinstance(transaction_id, str) else None)
    except payment_service.PaymentError as error:
        raise PortalError(error.code, error.message) from None
    with database.transaction() as session:
        submission = _by_token(session, token)
        order = session.get(Order, submission.order_id) if submission.order_id else None
        if submission.status != model.ORDERED or order is None:
            raise PortalError("not_ordered", "This request has no order to pay.", 409)
        if not order.online:
            raise PortalError("not_online", "Please pay at the counter.", 409)
        payment = _payment_view(session, order)
        if payment is None:
            raise PortalError("not_payable", "This order cannot be paid yet. The shop will tell you the price.", 409)
        if payment.status == PAID:
            raise PortalError("already_paid", "This order has already been paid.", 409)
        if portal_settings.read(session).momo_number is None:
            raise PortalError("momo_not_offered", "Mobile Money is not set up yet. Please contact the shop.", 409)
        replaced = order.momo_claim_id is not None
        if order.momo_claim_id != clean:
            order.payment_choice = "mobile_money"
            order.payment_choice_at = clock.utc_now()
            order.momo_claim_id = clean
            order.momo_claim_at = clock.utc_now()
            session.flush()
            audit.record(
                session,
                action="portal.momo_claimed",
                outcome="success",
                target_type="order",
                target_id=order.id,
                details={"replaced": replaced},
            )
    return track(database, token)


def choose_payment(database: Database, token: str | None, method: str) -> TrackView:
    """The customer says how they will pay their portal order: cash at the
    counter, or Mobile Money to the shop's number. Nothing is paid here: staff
    record the payment when the money arrives. The choice can change until
    the order is fully paid."""
    if method not in order_model.PAYMENT_CHOICES:
        raise PortalError("invalid_payment_choice", "Choose cash or Mobile Money.")
    from backend.app.services.portal import settings as portal_settings

    with database.transaction() as session:
        submission = _by_token(session, token)
        order = session.get(Order, submission.order_id) if submission.order_id else None
        if submission.status != model.ORDERED or order is None:
            raise PortalError("not_ordered", "This request has no order to pay.", 409)
        payment = _payment_view(session, order)
        if payment is None:
            raise PortalError("not_payable", "This order cannot be paid here. Please ask at the counter.", 409)
        if payment.status == PAID:
            raise PortalError("already_paid", "This order has already been paid.", 409)
        if method == "mobile_money" and portal_settings.read(session).momo_number is None:
            raise PortalError("momo_not_offered", "Mobile Money is not available right now. Please pay at the counter.", 409)
        if order.payment_choice != method:
            order.payment_choice = method
            order.payment_choice_at = clock.utc_now()
            session.flush()
            audit.record(
                session,
                action="portal.payment_choice_made",
                outcome="success",
                target_type="order",
                target_id=order.id,
                details={"method": method},
            )
    return track(database, token)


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
        label = model.STATUS_LABELS[status]
        message = submission.rejection_message if status == model.REJECTED else None
        order_status_label = order_model.STATUS_LABELS[order.status] if order else None
        estimate = submission.estimate_pesewas
        if status == model.ORDERED and order is not None:
            # The order's own stage, in the customer's words. Internal
            # reasons (e.g. why it was cancelled) are never shown.
            label = _TRACK_LABELS[order.status]
            if order.status == order_model.RECEIVED and order.accepted_at is not None:
                label = _ACCEPTED_LABEL
            order_status_label = label
            if order.status == order_model.CANCELLED:
                message = _CANCELLED_MESSAGE
            if order.total_pesewas is not None:
                estimate = order.total_pesewas
        payment = None
        progress: tuple[order_progress.Step, ...] = ()
        counter_files = 0
        if status == model.ORDERED and order is not None and order.total_pesewas is None and order.status != order_model.CANCELLED:
            counter_files = submission.unpriced_items or 0
        price_update = None
        if status == model.ORDERED and order is not None:
            payment = _payment_view(session, order)
            progress = tuple(order_progress.customer_steps(order_progress.progress_of(session, order), order.status))
            from backend.app.services.documents import editing  # documents import portal models

            price_update = editing.latest_price_update(session, order.id)
        return TrackView(
            price_update=price_update,
            payment=payment,
            progress=progress,
            reference=submission.reference,
            status=status,
            status_label=label,
            submitted_at=submission.submitted_at,
            files=files,
            estimate_pesewas=estimate,
            unpriced_items=submission.unpriced_items,
            message=message,
            order_number=order.order_number if order else None,
            order_status_label=order_status_label,
            counter_files=counter_files,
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
