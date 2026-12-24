"""Document records: upload, list, download, integrity check and removal.

Rules (Phase 7 M1):

- Every document belongs to an order. Staff can upload to, and remove from,
  OPEN orders only (received, in progress, ready for pickup): like order
  lines, a collected or cancelled order no longer changes.
- Who sees a document is who sees its order: without ``orders.view_all``
  (operators) only documents of open orders exist. A portal document not
  yet on an order is seen by staff with ``portal.review`` (Phase 7 M3).
- Removal needs a reason (3-500 characters). The file is kept on disk;
  deleting files waits for the owner's retention decision.
- Every new staff upload is linked to a line of its own order (Phase 12
  M5, migration 0014): the line says how the file is printed. Staff may
  move the link to another active line of the same order while the order
  is open; a link is never cleared and never guessed for older files.
- Everything that changes something is audited in the same transaction.
  The audit log records ids, the detected type, size and fingerprint,
  never the file's name (it may contain a customer's name).
- Office and RTF files (Portal P3): staff open a working copy in Word,
  Excel or PowerPoint (the original is never changed), save it as PDF and
  attach that PDF. It becomes the file's print-ready PDF, once; its pages
  are counted and a portal file's line is priced from the customer's
  saved choices. Printing still goes through PrintFlow.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models import document as doc
from backend.app.models.document import Document
from backend.app.models.employee import Employee
from backend.app.models.order import DESK, Order
from backend.app.models.order_line import OrderLine
from backend.app.models.portal import PortalSubmissionItem
from backend.app.services import audit, order_pricing
from backend.app.services import orders as order_service
from backend.app.services import print_settings
from backend.app.services.documents import storage

logger = logging.getLogger("printflow.documents")

STATUS_FOR_TYPE: dict[str, str] = {
    doc.PDF: doc.READY,
    doc.JPEG: doc.PENDING_CONVERSION,
    doc.PNG: doc.PENDING_CONVERSION,
    doc.TXT: doc.PENDING_CONVERSION,
    doc.DOCX: doc.NEEDS_PREPARATION,
    doc.XLSX: doc.NEEDS_PREPARATION,
    doc.PPTX: doc.NEEDS_PREPARATION,
    doc.DOC: doc.NEEDS_PREPARATION,
    doc.XLS: doc.NEEDS_PREPARATION,
    doc.PPT: doc.NEEDS_PREPARATION,
    doc.RTF: doc.NEEDS_PREPARATION,
}

MAX_PAGE_COUNT = 1_000_000
READ_CHUNK = 1024 * 1024


class DocumentNotFoundError(Exception):
    pass


class DocumentRemovedError(Exception):
    pass


class FileRefusedError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class DocumentInputError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class FileIntegrityError(Exception):
    """The stored original is missing or no longer matches its fingerprint."""

    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


@dataclass(frozen=True)
class Received:
    """An upload that has fully arrived in the incoming folder."""

    path: Path
    size: int
    sha256: str


@dataclass(frozen=True)
class DocumentView:
    document: Document
    uploaded_by: str | None
    removed_by: str | None
    # Its order line and the print settings that come from it (Phase 12 M5).
    requested: print_settings.Requested | None = None

    @property
    def analysis(self) -> dict[str, Any]:
        return dict(json.loads(self.document.analysis)) if self.document.analysis else {}


@dataclass(frozen=True)
class IntegrityResult:
    document_id: uuid.UUID
    state: str  # "ok", "missing" or "changed"

    @property
    def ok(self) -> bool:
        return self.state == "ok"


# --- helpers -------------------------------------------------------------------------------------


def _open_order(session: Session, order_id: uuid.UUID, permissions: Collection[Permission]) -> Order:
    order = order_service._visible_order(session, order_id, permissions)
    if not order.is_open:
        raise order_service.OrderClosedError()
    return order


def _visible_document(session: Session, document_id: uuid.UUID, permissions: Collection[Permission]) -> Document:
    document = session.get(Document, document_id, populate_existing=True)
    if document is None:
        raise DocumentNotFoundError()
    if document.order_id is None:
        # A portal document before its request is accepted (Phase 7 M3).
        from backend.app.services.portal.review import visible_portal_document

        if not visible_portal_document(session, document, permissions):
            raise DocumentNotFoundError()
        return document
    order = session.get(Order, document.order_id)
    if order is None or not order_service._may_see(order, permissions):
        raise DocumentNotFoundError()
    return document


def _names(session: Session, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = session.execute(select(Employee.id, Employee.full_name).where(Employee.id.in_(wanted)))
    return {row.id: row.full_name for row in rows}


def _views(session: Session, documents: list[Document]) -> list[DocumentView]:
    names = _names(session, {d.uploaded_by_employee_id for d in documents} | {d.removed_by_employee_id for d in documents})
    return [
        DocumentView(
            d,
            names.get(d.uploaded_by_employee_id) if d.uploaded_by_employee_id else None,
            names.get(d.removed_by_employee_id) if d.removed_by_employee_id else None,
            print_settings.requested_for(session, d) if d.order_id is not None else None,
        )
        for d in documents
    ]


def _active_line(session: Session, order: Order, line_id: uuid.UUID) -> OrderLine:
    """A line the file may be linked to: an active line of the same order."""
    line = session.get(OrderLine, line_id)
    if line is None or line.order_id != order.id:
        raise DocumentInputError("line_not_in_order", "Choose a line of this order.", 422)
    if line.is_removed:
        raise DocumentInputError("line_removed", "That line was removed from the order. Choose another line.", 409)
    return line


def _clean_reason(raw: str | None) -> str:
    reason = " ".join((raw or "").split())
    if len(reason) < doc.REMOVAL_REASON_MIN_LENGTH:
        raise DocumentInputError("reason_required", "Give a reason (at least 3 characters) for removing the document.")
    if len(reason) > doc.REMOVAL_REASON_MAX_LENGTH:
        raise DocumentInputError("invalid_reason", f"The reason must be at most {doc.REMOVAL_REASON_MAX_LENGTH} characters.")
    return reason


def fingerprint(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(READ_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


# --- upload ------------------------------------------------------------------------------------


def _uploader_order(session: Session, actor: AuthContext, order_id: uuid.UUID) -> tuple[Employee, frozenset[Permission], Order]:
    """T3: documents.attach uploads; without documents.manage (cashiers) only
    to a desk order the employee made themselves."""
    acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_ATTACH)
    order = _open_order(session, order_id, permissions)
    if Permission.DOCUMENTS_MANAGE not in permissions and (
        order.source != DESK or order.created_by_employee_id != acting.id
    ):
        raise order_service.NotPermittedError()
    return acting, permissions, order


def check_upload_allowed(
    database: Database, actor: AuthContext, order_id: uuid.UUID, order_line_id: uuid.UUID
) -> None:
    """Before receiving any bytes: may this employee upload to this order and
    line now? Checked again in the transaction that records the document."""
    with database.read() as session:
        _acting, _permissions, order = _uploader_order(session, actor, order_id)
        _active_line(session, order, order_line_id)


def record_refusal(
    database: Database,
    actor: AuthContext,
    order_id: uuid.UUID,
    *,
    expected_type: str,
    received: Received | None,
    reason: str,
) -> None:
    """Audit a refused upload. The refused bytes are never kept."""
    with database.transaction() as session:
        audit.record(
            session,
            action="document.upload_refused",
            outcome="failure",
            actor_employee_id=actor.employee_id,
            target_type="order",
            target_id=order_id,
            details={
                "claimed_type": expected_type,
                "reason": reason,
                "size_bytes": received.size if received else None,
                "sha256": received.sha256 if received else None,
            },
        )


def record_upload(
    database: Database,
    actor: AuthContext,
    documents_dir: Path,
    order_id: uuid.UUID,
    *,
    order_line_id: uuid.UUID,
    name: str,
    expected_type: str,
    received: Received,
    result: dict[str, Any],
) -> DocumentView:
    """Store a checked upload as an original and record it.

    ``result`` is the checking process's verdict; it is trusted only for
    facts it can describe (page count, sizes), never for the type: the type
    must be exactly the one the name promised.
    """
    if not result.get("ok"):
        raise FileRefusedError(str(result.get("code")), str(result.get("message")))
    detected = result["type"]
    if detected != expected_type or detected not in STATUS_FOR_TYPE:
        raise FileRefusedError("analysis_failed", "The file could not be checked safely, so it was not accepted.")
    page_count = result.get("page_count")
    if page_count is not None and not 1 <= page_count <= MAX_PAGE_COUNT:
        raise FileRefusedError("analysis_failed", "The file could not be checked safely, so it was not accepted.")

    document_id = new_id()
    key = storage.store_original(documents_dir, received.path, document_id)
    stored = storage.path_of(documents_dir, key)
    try:
        with database.transaction() as session:
            acting, _permissions, order = _uploader_order(session, actor, order_id)
            line = _active_line(session, order, order_line_id)
            row = Document(
                id=document_id,
                order_id=order.id,
                order_line_id=line.id,
                source=doc.SOURCE_STAFF,
                original_name=name,
                detected_type=detected,
                size_bytes=received.size,
                sha256=received.sha256,
                storage_key=key,
                status=STATUS_FOR_TYPE[detected],
                page_count=page_count,
                analysis=json.dumps(result.get("analysis") or {}, sort_keys=True, separators=(",", ":")),
                uploaded_by_employee_id=acting.id,
            )
            session.add(row)
            audit.record(
                session,
                action="document.uploaded",
                outcome="success",
                actor_employee_id=acting.id,
                target_type="document",
                target_id=document_id,
                details={
                    "order_id": str(order.id),
                    "line_no": line.line_no,
                    "type": detected,
                    "status": row.status,
                    "size_bytes": received.size,
                    "sha256": received.sha256,
                    "page_count": page_count,
                },
            )
            session.flush()
            return _views(session, [row])[0]
    except BaseException:
        # Not recorded, so not kept: an original exists only with its row.
        storage.discard(stored)
        raise


def link_line(
    database: Database, actor: AuthContext, document_id: uuid.UUID, order_line_id: uuid.UUID
) -> DocumentView:
    """Link a file to (another) active line of its own order. Audited with
    line numbers only, never the file's name."""
    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        document = _visible_document(session, document_id, permissions)
        if document.is_removed:
            raise DocumentRemovedError()
        if document.order_id is None:
            raise DocumentNotFoundError()
        order = _open_order(session, document.order_id, permissions)
        line = _active_line(session, order, order_line_id)
        if document.order_line_id != line.id:
            old = session.get(OrderLine, document.order_line_id) if document.order_line_id else None
            document.order_line_id = line.id
            audit.record(
                session,
                action="document.line_linked",
                outcome="success",
                actor_employee_id=acting.id,
                target_type="document",
                target_id=document.id,
                details={
                    "order_id": str(order.id),
                    "from_line_no": old.line_no if old else None,
                    "to_line_no": line.line_no,
                },
            )
            session.flush()
        return _views(session, [document])[0]


# --- reading -----------------------------------------------------------------------------------


def list_documents(
    database: Database, permissions: Collection[Permission], order_id: uuid.UUID, *, include_removed: bool = False
) -> list[DocumentView]:
    with database.read() as session:
        order_service._visible_order(session, order_id, permissions)
        query = select(Document).where(Document.order_id == order_id)
        if not include_removed:
            query = query.where(Document.removed_at.is_(None))
        return _views(session, list(session.scalars(query.order_by(Document.created_at, Document.id))))


def get_document(database: Database, permissions: Collection[Permission], document_id: uuid.UUID) -> DocumentView:
    with database.read() as session:
        return _views(session, [_visible_document(session, document_id, permissions)])[0]


def _check_file(documents_dir: Path, document: Document) -> IntegrityResult:
    try:
        path = storage.path_of(documents_dir, document.storage_key)
    except storage.StorageError:
        return IntegrityResult(document.id, "missing")
    if not path.is_file():
        return IntegrityResult(document.id, "missing")
    size, digest = fingerprint(path)
    if size != document.size_bytes or digest != document.sha256:
        return IntegrityResult(document.id, "changed")
    return IntegrityResult(document.id, "ok")


def _audit_integrity(database: Database, actor: AuthContext, result: IntegrityResult) -> None:
    with database.transaction() as session:
        audit.record(
            session,
            action="document.integrity_checked",
            outcome="success" if result.ok else "failure",
            actor_employee_id=actor.employee_id,
            target_type="document",
            target_id=result.document_id,
            details={"result": result.state},
        )
    if not result.ok:
        logger.error("Document %s failed its integrity check (%s)", result.document_id, result.state)


def verify_document(
    database: Database, actor: AuthContext, documents_dir: Path, document_id: uuid.UUID
) -> IntegrityResult:
    """Compare the stored original with its recorded size and fingerprint."""
    with database.read() as session:
        document = _visible_document(session, document_id, actor.permissions)
    result = _check_file(documents_dir, document)
    _audit_integrity(database, actor, result)
    return result


def original_for_download(
    database: Database, actor: AuthContext, documents_dir: Path, document_id: uuid.UUID
) -> tuple[Path, DocumentView]:
    """The stored original, verified first: a damaged or changed file is
    never handed out as if it were the customer's."""
    with database.read() as session:
        document = _visible_document(session, document_id, actor.permissions)
        view = _views(session, [document])[0]
    if document.is_removed:
        raise DocumentRemovedError()
    result = _check_file(documents_dir, document)
    if not result.ok:
        _audit_integrity(database, actor, result)
        raise FileIntegrityError(result.state)
    with database.transaction() as session:
        audit.record(
            session,
            action="document.downloaded",
            outcome="success",
            actor_employee_id=actor.employee_id,
            target_type="document",
            target_id=document.id,
        )
    return storage.path_of(documents_dir, document.storage_key), view


# --- removal -----------------------------------------------------------------------------------


def remove_document(database: Database, actor: AuthContext, document_id: uuid.UUID, reason: str | None) -> DocumentView:
    clean = _clean_reason(reason)
    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        document = _visible_document(session, document_id, permissions)
        if document.is_removed:
            raise DocumentRemovedError()
        if document.order_id is None:
            raise DocumentInputError(
                "portal_request_document",
                "This file belongs to a portal request that is not accepted yet. Reject the request instead.",
                status=409,
            )
        _open_order(session, document.order_id, permissions)
        document.removed_at = clock.utc_now()
        document.removed_by_employee_id = acting.id
        document.removal_reason = clean
        audit.record(
            session,
            action="document.removed",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="document",
            target_id=document.id,
            details={"order_id": str(document.order_id)},
        )
        session.flush()
        return _views(session, [document])[0]


# --- Phase 7 M2: prepared PDFs, previews, retry --------------------------------------------------


class NotPreparedError(Exception):
    """There is no prepared PDF or preview (yet)."""


def _check_prepared(documents_dir: Path, document: Document) -> IntegrityResult:
    try:
        path = storage.path_of(documents_dir, document.prepared_key or "")
    except storage.StorageError:
        return IntegrityResult(document.id, "missing")
    if not path.is_file():
        return IntegrityResult(document.id, "missing")
    size, digest = fingerprint(path)
    if size != document.prepared_size_bytes or digest != document.prepared_sha256:
        return IntegrityResult(document.id, "changed")
    return IntegrityResult(document.id, "ok")


def _print_file(actor: AuthContext, database: Database, documents_dir: Path, document: Document) -> Path:
    """The separately stored, fingerprint-verified prepared PDF."""
    if document.is_removed:
        raise DocumentRemovedError()
    if document.prepared_key is not None:
        result = _check_prepared(documents_dir, document)
        path_key = document.prepared_key
    else:
        raise NotPreparedError()
    if not result.ok:
        _audit_integrity(database, actor, result)
        raise FileIntegrityError(result.state)
    return storage.path_of(documents_dir, path_key)


def prepared_for_download(
    database: Database, actor: AuthContext, documents_dir: Path, document_id: uuid.UUID
) -> tuple[Path, DocumentView]:
    with database.read() as session:
        document = _visible_document(session, document_id, actor.permissions)
        view = _views(session, [document])[0]
    path = _print_file(actor, database, documents_dir, document)
    with database.transaction() as session:
        audit.record(
            session,
            action="document.downloaded",
            outcome="success",
            actor_employee_id=actor.employee_id,
            target_type="document",
            target_id=document.id,
            details={"file": "prepared"},
        )
    return path, view


def preview_for(
    database: Database, actor: AuthContext, documents_dir: Path, document_id: uuid.UUID, page: int
) -> Path:
    """A page preview, served only after the file it shows is verified."""
    with database.read() as session:
        document = _visible_document(session, document_id, actor.permissions)
    if not document.preview_pages or not 1 <= page <= document.preview_pages:
        raise NotPreparedError()
    _print_file(actor, database, documents_dir, document)
    path = storage.preview_path(documents_dir, document.id, page)
    if not path.is_file():
        raise NotPreparedError()
    return path


def retry_preparation(database: Database, actor: AuthContext, document_id: uuid.UUID) -> DocumentView:
    """Put a document whose automatic preparation failed back in the queue."""
    with database.transaction() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        document = _visible_document(session, document_id, permissions)
        if document.is_removed:
            raise DocumentRemovedError()
        if document.preparation_error is None or document.prepared_key is not None:
            raise DocumentInputError("nothing_to_retry", "This document's preparation has not failed.", status=409)
        if document.status == doc.CONVERSION_FAILED:
            document.status = doc.PENDING_CONVERSION
        document.preparation_error = None
        document.preview_pages = None
        audit.record(
            session,
            action="document.preparation_retried",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="document",
            target_id=document.id,
        )
        session.flush()
        return _views(session, [document])[0]


# --- Portal P3: Office files prepared by staff --------------------------------------------------

# Files staff prepare by hand (no converter): Word, Excel, PowerPoint, RTF.
EDITABLE_TYPES = frozenset(t for t, status in STATUS_FOR_TYPE.items() if status == doc.NEEDS_PREPARATION)
WORKING_EXTENSIONS = {
    doc.DOC: "doc",
    doc.DOCX: "docx",
    doc.XLS: "xls",
    doc.XLSX: "xlsx",
    doc.PPT: "ppt",
    doc.PPTX: "pptx",
    doc.RTF: "rtf",
}
AUTO_PRICE_REASON = "Priced from the customer's choices after the file was prepared."

# What happened to the line when a prepared PDF was attached.
PRICED = "priced"
ALREADY_PRICED = "already_priced"
NO_CHOICES = "no_choices"
NOT_PERMITTED = "not_permitted"
NOT_PRICED = "not_priced"


@dataclass(frozen=True)
class WorkingCopy:
    document_id: uuid.UUID
    file_name: str
    made: bool  # False: the copy made earlier (with any edits) is kept


def _editable(
    session: Session, document: Document, permissions: Collection[Permission], *, allow_prepared: bool = False
) -> Order:
    """A document staff may prepare by hand now; returns its (open) order.
    ``allow_prepared``: P7, editing in Word is also allowed after the file was
    converted (attaching a PDF by hand is not: a file's PDF is set once)."""
    if document.is_removed:
        raise DocumentRemovedError()
    if document.order_id is None:
        raise DocumentInputError(
            "portal_request_document", "Accept the portal request first, then prepare its files.", 409
        )
    if document.detected_type not in EDITABLE_TYPES:
        raise DocumentInputError(
            "not_editable", "Only Word, Excel, PowerPoint and RTF files are prepared this way.", 409
        )
    if document.prepared_key is not None and not allow_prepared:
        raise DocumentInputError("already_prepared", "This file already has its print-ready PDF.", 409)
    return _open_order(session, document.order_id, permissions)


def working_copy_name(order: Order, line: OrderLine | None, detected_type: str) -> str:
    """``PF-2026-FAYA-000123-line2.docx``: never the customer's file name."""
    line_part = f"-line{line.line_no}" if line is not None else ""
    return f"{order.order_number}{line_part}.{WORKING_EXTENSIONS[detected_type]}"


def open_working_copy(
    database: Database, actor: AuthContext, documents_dir: Path, document_id: uuid.UUID
) -> WorkingCopy:
    """The editable copy staff open in Word, Excel or PowerPoint. Made from
    the verified original the first time; afterwards the same file (with
    staff's edits) is returned, never replaced."""
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        document = _visible_document(session, document_id, permissions)
        order = _editable(session, document, permissions, allow_prepared=True)  # P7: edit after converting too
        line = session.get(OrderLine, document.order_line_id) if document.order_line_id else None
        name = working_copy_name(order, line, document.detected_type)

    existing = storage.existing_working_copy(documents_dir, document.id)
    made = existing is None
    if existing is None:
        result = _check_file(documents_dir, document)
        if not result.ok:
            _audit_integrity(database, actor, result)
            raise FileIntegrityError(result.state)
        existing = storage.make_working_copy(
            storage.path_of(documents_dir, document.storage_key), documents_dir, document.id, name
        )
    with database.transaction() as session:
        audit.record(
            session,
            action="document.working_copy_opened",
            outcome="success",
            actor_employee_id=actor.employee_id,
            target_type="document",
            target_id=document.id,
            details={"order_id": str(order.id), "new_copy": made},
        )
    return WorkingCopy(document.id, existing.name, made)


def check_attach_allowed(database: Database, actor: AuthContext, document_id: uuid.UUID) -> None:
    """Before receiving any bytes: may this employee attach a prepared PDF
    to this document now? Checked again when it is recorded."""
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        _editable(session, _visible_document(session, document_id, permissions), permissions)


def record_prepared_refusal(
    database: Database, actor: AuthContext, document_id: uuid.UUID, *, received: Received, reason: str
) -> None:
    """Audit a refused prepared PDF. The refused bytes are never kept."""
    with database.transaction() as session:
        audit.record(
            session,
            action="document.prepared_pdf_refused",
            outcome="failure",
            actor_employee_id=actor.employee_id,
            target_type="document",
            target_id=document_id,
            details={"reason": reason, "size_bytes": received.size, "sha256": received.sha256},
        )


def attach_prepared_pdf(
    database: Database,
    actor: AuthContext,
    documents_dir: Path,
    document_id: uuid.UUID,
    *,
    received: Received,
    result: dict[str, Any],
    work: Path,
) -> DocumentView:
    """Record a checked PDF that staff made from an Office file as its
    print-ready PDF (once; it is stored read-only, like every prepared PDF).

    ``result`` is the preparation process's verdict for that PDF (pages and
    previews made in ``work``); ``received`` the checked upload, still in
    the incoming folder. The original is not touched."""
    if not result.get("ok"):
        raise FileRefusedError(str(result.get("code")), "The PDF's pages could not be read, so it was not attached.")
    page_count = result.get("page_count")
    if not isinstance(page_count, int) or not 1 <= page_count <= MAX_PAGE_COUNT:
        raise FileRefusedError("analysis_failed", "The PDF's pages could not be read, so it was not attached.")

    made = work / "prepared.pdf"
    storage.discard(made)
    os.replace(received.path, made)
    size, digest = fingerprint(made)
    if size != received.size or digest != received.sha256:
        raise FileRefusedError("analysis_failed", "The PDF changed while it was being checked, so it was not attached.")

    # A file left by an attempt interrupted before it was recorded (the row
    # has no prepared_key, so nothing refers to it).
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        _editable(session, _visible_document(session, document_id, permissions), permissions)
    storage.discard(storage.path_of(documents_dir, storage.prepared_key_for(document_id)))
    key = storage.store_prepared(documents_dir, made, document_id)
    stored = storage.path_of(documents_dir, key)
    try:
        with database.transaction() as session:
            acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
            document = _visible_document(session, document_id, permissions)
            order = _editable(session, document, permissions)
            document.prepared_key, document.prepared_sha256, document.prepared_size_bytes = key, digest, size
            document.prepared_at = clock.utc_now()
            document.page_count = page_count
            document.status = doc.READY
            document.preparation_error = None
            # 0, not NULL: the background queue never takes this file (it
            # would try to convert the Office original). Set below.
            document.preview_pages = 0
            audit.record(
                session,
                action="document.prepared_by_staff",
                outcome="success",
                actor_employee_id=acting.id,
                target_type="document",
                target_id=document.id,
                details={"order_id": str(order.id), "page_count": page_count, "size_bytes": size, "sha256": digest},
            )
            session.flush()
    except BaseException:
        # Not recorded, so not kept.
        storage.discard(stored)
        raise

    # Previews are a convenience: the PDF is recorded either way.
    preview_pages = result.get("preview_pages")
    if isinstance(preview_pages, int) and preview_pages >= 1 and (work / "previews").is_dir():
        try:
            storage.replace_previews(documents_dir, work / "previews", document_id)
            with database.transaction() as session:
                row = session.get(Document, document_id, populate_existing=True)
                if row is not None:
                    row.preview_pages = preview_pages
        except Exception:
            logger.exception("Previews for document %s could not be stored", document_id)
    return get_document(database, actor.permissions, document_id)


def price_from_portal_choices(database: Database, actor: AuthContext, document_id: uuid.UUID) -> tuple[str, int | None]:
    """After a portal Office file is prepared: price its unpriced line with
    the customer's saved choices and the pages just counted (the latest
    published price list, like any line priced later). Returns what happened
    and the line number; a failure leaves the line for staff to price."""
    with database.read() as session:
        document = _visible_document(session, document_id, actor.permissions)
        line = session.get(OrderLine, document.order_line_id) if document.order_line_id else None
        item = session.scalars(
            select(PortalSubmissionItem).where(PortalSubmissionItem.document_id == document.id)
        ).first()
        order = session.get(Order, document.order_id) if document.order_id else None
        if line is None or order is None or line.is_removed:
            return NOT_PRICED, None
        line_no = line.line_no
        if line.is_priced:
            return ALREADY_PRICED, line_no
        if item is None or item.pricing_inputs is None or document.page_count is None:
            return NO_CHOICES, line_no
        inputs = dataclasses.replace(order_pricing.inputs_from_json(item.pricing_inputs), pages=document.page_count)
        line_id, order_id, version = line.id, order.id, order.version
    if not {Permission.ORDERS_MANAGE, Permission.PRICING_VIEW} <= set(actor.permissions):
        return NOT_PERMITTED, line_no
    try:
        order_service.update_line(
            database, actor, order_id, line_id, version=version, reason=AUTO_PRICE_REASON, pricing=inputs
        )
    except Exception as error:  # the line stays unpriced; staff price it on the order
        logger.warning("Document %s: its line was not priced automatically (%s)", document_id, type(error).__name__)
        return NOT_PRICED, line_no
    return PRICED, line_no
