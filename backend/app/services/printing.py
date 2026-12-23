"""Staff-initiated printing and immutable attempt history (Phase 8).

Phase 12 M5: before an attempt exists staff confirm the printer settings
the file's order line asks for (services/print_settings.py). The attempt is
created only with a confirmation that matches the request, and saves the
confirmed settings and the time in the same transaction; a trigger keeps
them unchanged afterwards. Every reprint is a new attempt with a new
confirmation. Nothing is ever printed automatically.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.models.document import Document
from backend.app.models.employee import Employee
from backend.app.models.order import OPEN_STATUSES, Order
from backend.app.models.print_attempt import PRINT_OUTCOMES, PrintAttempt
from backend.app.services import audit
from backend.app.services import orders as order_service
from backend.app.services import print_settings
from backend.app.services.documents import records, storage

FINAL_OUTCOMES = set(PRINT_OUTCOMES) - {"pending", "submitted"}


class PrintJobError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class QueueItem:
    document: records.DocumentView
    order_number: str
    order_status: str
    attempts: list[tuple[PrintAttempt, str | None]]


def _read_prepared(documents_dir: Path, document: Document) -> tuple[bytes | None, records.IntegrityResult]:
    if document.prepared_key is None:
        return None, records.IntegrityResult(document.id, "missing")
    try:
        path = storage.path_of(documents_dir, document.prepared_key)
        data = path.read_bytes()
    except (OSError, storage.StorageError):
        return None, records.IntegrityResult(document.id, "missing")
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != document.prepared_size_bytes or digest != document.prepared_sha256:
        return None, records.IntegrityResult(document.id, "changed")
    return data, records.IntegrityResult(document.id, "ok")


def _ensure_printable(document: Document) -> None:
    if document.is_removed:
        raise records.DocumentRemovedError()
    if document.order_id is None:
        raise records.DocumentNotFoundError()
    if document.status != doc.READY or document.prepared_key is None:
        raise records.NotPreparedError()


def _get_actor_and_document(
    session: Session, actor: AuthContext, document_id: uuid.UUID
) -> tuple[Employee, Document]:
    acting, permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
    document = records._visible_document(session, document_id, permissions)
    _ensure_printable(document)
    return acting, document


def list_queue(database: Database, actor: AuthContext) -> list[QueueItem]:
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
        query = (
            select(Document, Order)
            .join(Order, Document.order_id == Order.id)
            .where(Document.removed_at.is_(None))
        )
        if Permission.ORDERS_VIEW_ALL not in permissions:
            query = query.where(Order.status.in_(OPEN_STATUSES))
        pairs = list(session.execute(query.order_by(Order.order_number, Document.created_at, Document.id)))
        documents = [document for document, _order in pairs]
        if not documents:
            return []
        attempts = list(
            session.scalars(
                select(PrintAttempt)
                .where(PrintAttempt.document_id.in_([d.id for d in documents]))
                .order_by(PrintAttempt.created_at.desc(), PrintAttempt.id.desc())
            )
        )
        names = records._names(session, {attempt.employee_id for attempt in attempts})
        by_document: dict[uuid.UUID, list[tuple[PrintAttempt, str | None]]] = {}
        for attempt in attempts:
            by_document.setdefault(attempt.document_id, []).append((attempt, names.get(attempt.employee_id)))
        views = {view.document.id: view for view in records._views(session, documents)}
        return [
            QueueItem(
                document=views[document.id],
                order_number=order.order_number,
                order_status=order.status,
                attempts=by_document.get(document.id, []),
            )
            for document, order in pairs
        ]


def requested_settings(database: Database, actor: AuthContext, document_id: uuid.UUID) -> print_settings.Requested:
    """What the file should be printed with, for the confirmation checklist."""
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
        document = records._visible_document(session, document_id, permissions)
        if document.is_removed:
            raise records.DocumentRemovedError()
        if document.order_id is None:
            raise records.DocumentNotFoundError()
        return print_settings.requested_for(session, document)


def create_attempt(
    database: Database,
    actor: AuthContext,
    documents_dir: Path,
    document_id: uuid.UUID,
    confirmed: print_settings.Confirmed,
) -> PrintAttempt:
    with database.read() as session:
        _acting, document = _get_actor_and_document(session, actor, document_id)
        print_settings.check_confirmation(print_settings.requested_for(session, document), confirmed)
        data, integrity = _read_prepared(documents_dir, document)
    if not integrity.ok or data is None:
        records._audit_integrity(database, actor, integrity)
        raise records.FileIntegrityError(integrity.state)

    with database.transaction() as session:
        acting, document = _get_actor_and_document(session, actor, document_id)
        # Checked again here: the order may have changed meanwhile.
        settings = print_settings.check_confirmation(print_settings.requested_for(session, document), confirmed)
        attempt = PrintAttempt(
            document_id=document.id,
            order_id=document.order_id,
            employee_id=acting.id,
            outcome="pending",
            requested_settings=print_settings.to_json(settings),
            settings_confirmed_at=clock.utc_now(),
        )
        session.add(attempt)
        session.flush()
        audit.record(
            session,
            action="print_job.started",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="print_attempt",
            target_id=attempt.id,
            details={
                "document_id": str(document.id),
                "order_id": str(document.order_id),
                "settings_source": settings["source"],
                "line_no": settings["line_no"],
                "paper": settings["paper"],
                "colour": settings["colour"],
                "sides": settings["sides"],
                "copies": settings["copies"],
                "extras": ", ".join(settings["extras"]) or None,
                "chosen_by_staff": ", ".join(settings["chosen_by_staff"]) or None,
                # K4: which pages of a file with some pages in colour.
                # (the full list is on the attempt; audit values are at most 200 characters)
                **(
                    {"part": settings["part"], "pages": _short(settings["pages"])}
                    if settings.get("part")
                    else {}
                ),
                **({"orientation": settings["orientation"]} if settings.get("orientation") else {}),
            },
        )
        return attempt


def _short(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def prepared_file_for_attempt(
    database: Database, actor: AuthContext, documents_dir: Path, attempt_id: uuid.UUID
) -> bytes:
    with database.read() as session:
        acting, permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
        attempt = session.get(PrintAttempt, attempt_id)
        if attempt is None:
            raise PrintJobError("not_found", "Print attempt not found.", 404)
        document = records._visible_document(session, attempt.document_id, permissions)
        if attempt.outcome != "pending":
            raise PrintJobError("print_attempt_closed", "This print attempt is no longer waiting for printing.")
        _ensure_printable(document)
        data, integrity = _read_prepared(documents_dir, document)

    if not integrity.ok or data is None:
        records._audit_integrity(database, actor, integrity)
        fail_attempt(
            database,
            actor,
            attempt_id,
            reason=f"prepared_file_{integrity.state}",
        )
        raise records.FileIntegrityError(integrity.state)

    with database.transaction() as session:
        current, permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
        attempt = session.get(PrintAttempt, attempt_id, populate_existing=True)
        if attempt is None:
            raise PrintJobError("not_found", "Print attempt not found.", 404)
        document = records._visible_document(session, attempt.document_id, permissions)
        _ensure_printable(document)
        if attempt.outcome != "pending":
            raise PrintJobError("print_attempt_closed", "This print attempt is no longer waiting for printing.")
        audit.record(
            session,
            action="print_job.file_verified",
            outcome="success",
            actor_employee_id=current.id,
            target_type="print_attempt",
            target_id=attempt.id,
        )
    return data


def report_submission(
    database: Database,
    actor: AuthContext,
    attempt_id: uuid.UUID,
    *,
    printer_name: str | None,
    manually_confirmed: bool,
) -> PrintAttempt:
    printer = " ".join((printer_name or "").split()) or None
    if printer is not None and (len(printer) > 200 or any(ord(char) < 32 for char in printer)):
        raise PrintJobError("invalid_printer", "The printer name is invalid.", 422)
    with database.transaction() as session:
        acting, attempt = _visible_attempt(session, actor, attempt_id)
        if attempt.outcome != "pending":
            raise PrintJobError("print_attempt_closed", "This print attempt is no longer waiting for printing.")
        attempt.outcome = "submitted"
        attempt.printer_name = printer
        attempt.submitted_at = clock.utc_now()
        audit.record(
            session,
            action="print_job.submitted",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="print_attempt",
            target_id=attempt.id,
            details={
                "document_id": str(attempt.document_id),
                "order_id": str(attempt.order_id),
                "printer": printer,
                "manually_confirmed": manually_confirmed,
            },
        )
        session.flush()
        return attempt


def confirm_outcome(
    database: Database,
    actor: AuthContext,
    attempt_id: uuid.UUID,
    *,
    outcome: str,
    reason: str | None,
) -> PrintAttempt:
    if outcome not in FINAL_OUTCOMES:
        raise PrintJobError("invalid_outcome", "Choose printed, cancelled or failed.", 422)
    clean_reason = " ".join((reason or "").split()) or None
    if outcome == "failed" and (clean_reason is None or len(clean_reason) < 3):
        raise PrintJobError("reason_required", "Give a reason for the failed print attempt.", 422)
    if clean_reason is not None and len(clean_reason) > 500:
        raise PrintJobError("invalid_reason", "The reason must be at most 500 characters.", 422)
    with database.transaction() as session:
        acting, attempt = _visible_attempt(session, actor, attempt_id)
        if attempt.outcome not in {"pending", "submitted"}:
            raise PrintJobError("print_attempt_closed", "This print attempt already has a final outcome.")
        if outcome == "printed" and attempt.outcome != "submitted":
            raise PrintJobError("submission_required", "Confirm a Windows submission before marking it printed.")
        attempt.outcome = outcome
        attempt.confirmed_at = clock.utc_now()
        attempt.reason = clean_reason if outcome in {"failed", "cancelled"} else None
        audit.record(
            session,
            action="print_job.outcome_confirmed",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="print_attempt",
            target_id=attempt.id,
            details={
                "document_id": str(attempt.document_id),
                "order_id": str(attempt.order_id),
                "outcome": outcome,
                "reason": clean_reason,
            },
        )
        session.flush()
        return attempt


def fail_attempt(
    database: Database,
    actor: AuthContext,
    attempt_id: uuid.UUID,
    *,
    reason: str,
) -> PrintAttempt:
    return confirm_outcome(
        database,
        actor,
        attempt_id,
        outcome="failed",
        reason=reason,
    )


def _visible_attempt(session: Session, actor: AuthContext, attempt_id: uuid.UUID) -> tuple[Employee, PrintAttempt]:
    acting, permissions = order_service._fresh_actor(session, actor, Permission.PRINTING_RUN)
    attempt = session.get(PrintAttempt, attempt_id, populate_existing=True)
    if attempt is None:
        raise PrintJobError("not_found", "Print attempt not found.", 404)
    records._visible_document(session, attempt.document_id, permissions)
    return acting, attempt
