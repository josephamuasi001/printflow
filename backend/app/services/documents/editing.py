"""P7: staff edit a customer's Word, Excel or PowerPoint file, then update the price.

1. **Edit in Word** opens the file's working copy (records.open_working_copy);
   the customer's original is never touched. Allowed also after the file was
   converted (R2/P5), while its order is open.
2. **Done editing** (``use_edited_copy``): the saved working copy is checked
   like any upload and becomes the line's NEW file (source: staff). The old
   file is marked removed with the reason "replaced by the edited copy": it
   stays on the PC and can still be downloaded. The background worker
   converts the new file and counts its pages (R2).
3. **Update price** (``price_check`` / ``update_price``): when the new page
   count does not match the line's price, staff see old and new price and
   apply the new one with one click. The line is repriced with the customer's
   choices on its own price list (a correction, owner's rule), and the audit
   log records it; the customer's tracking page shows the change.

A paid order's prices stay locked (Phase 9): the edited file is still used,
but the price cannot change. No migration: documents are added and removed
as before, and the price change is told to the customer from the audit log
(like G5's "customer notified").
"""

from __future__ import annotations

import dataclasses
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.document import Document
from backend.app.models.order import Order
from backend.app.models.order_line import OrderLine
from backend.app.models.price_list import PriceListVersion
from backend.app.services import audit, order_pricing
from backend.app.services import orders as order_service
from backend.app.services.documents import isolation, records, storage

REPLACED_REASON = "Replaced by the edited copy"
PRICE_UPDATED_ACTION = "orders.price_updated_after_edit"


def _edited_name(name: str) -> str:
    path = Path(name)
    stem = path.stem if not path.stem.endswith(" (edited)") else path.stem[: -len(" (edited)")]
    return f"{stem} (edited){path.suffix}"[:255]


def use_edited_copy(database: Database, actor: AuthContext, documents_dir: Path, document_id: uuid.UUID) -> records.DocumentView:
    """Done editing: the saved working copy becomes the line's new file."""
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.DOCUMENTS_MANAGE)
        document = records._visible_document(session, document_id, permissions)
        records._editable(session, document, permissions, allow_prepared=True)
        if document.order_line_id is None:
            raise records.DocumentInputError("no_line", "Link this file to a line of the order first.", 409)
        order_id, line_id, kind, name, original_sha = (
            document.order_id,
            document.order_line_id,
            document.detected_type,
            document.original_name,
            document.sha256,
        )
    copy = storage.existing_working_copy(documents_dir, document_id)
    if copy is None:
        raise records.DocumentInputError("no_working_copy", "Open the file with Edit in Word first.", 409)

    incoming = storage.new_incoming_path(documents_dir)
    try:
        try:
            shutil.copyfile(copy, incoming)
        except OSError:
            raise records.DocumentInputError(
                "word_still_open", "Save your changes and close Word, then press Done editing again.", 409
            ) from None
        size, digest = records.fingerprint(incoming)
        if digest == original_sha:
            raise records.DocumentInputError("no_changes", "No changes were saved in Word yet.", 409)
        storage.check_free_space(documents_dir, size)
        result = isolation.run_checks(incoming, kind)
        if not result.get("ok"):
            raise records.FileRefusedError(str(result.get("code")), str(result.get("message")))
        new = records.record_upload(
            database,
            actor,
            documents_dir,
            order_id,  # type: ignore[arg-type]
            order_line_id=line_id,
            name=_edited_name(name),
            expected_type=kind,
            received=records.Received(incoming, size, digest),
            result=result,
        )
    finally:
        storage.discard(incoming)
    records.remove_document(database, actor, document_id, REPLACED_REASON)
    with database.transaction() as session:
        audit.record(
            session,
            action="document.edited_copy_used",
            outcome="success",
            actor_employee_id=actor.employee_id,
            target_type="document",
            target_id=new.document.id,
            details={"replaces": str(document_id), "order_id": str(order_id)},
        )
    return new


@dataclass(frozen=True)
class PriceCheck:
    needed: bool  # the file's pages no longer match the line's price
    line_no: int | None = None
    pages_before: int | None = None
    pages_after: int | None = None
    subtotal_before: int | None = None
    subtotal_after: int | None = None
    locked: bool = False  # the order has a payment: prices cannot change (Phase 9)
    problem: str | None = None  # why no new price could be worked out


def _context(session, document_id: uuid.UUID, permissions):  # type: ignore[no-untyped-def]
    document = records._visible_document(session, document_id, permissions)
    line = session.get(OrderLine, document.order_line_id) if document.order_line_id else None
    order = session.get(Order, document.order_id) if document.order_id else None
    return document, line, order


def price_check(database: Database, actor: AuthContext, document_id: uuid.UUID) -> PriceCheck:
    with database.read() as session:
        _acting, permissions = order_service._fresh_actor(session, actor, Permission.PRICING_VIEW)
        document, line, order = _context(session, document_id, permissions)
        if (
            document.is_removed
            or document.page_count is None
            or line is None
            or line.is_removed
            or order is None
            or not order.is_open
            or not line.is_priced
            or line.pricing_inputs is None
        ):
            return PriceCheck(needed=False)
        inputs = order_pricing.inputs_from_json(line.pricing_inputs)
        if inputs.pages is None or inputs.pages == document.page_count:
            return PriceCheck(needed=False)
        new_inputs = dataclasses.replace(inputs, pages=document.page_count)
        version = session.get(PriceListVersion, line.price_list_version_id)
        locked = order_service._has_payments(session, order.id)
        try:
            priced = order_pricing.price_line(session, new_inputs, line.copies, version=version, correction=True)  # type: ignore[arg-type]
            after, problem = priced.subtotal_pesewas, None
        except Exception as error:  # a rule of the price list refuses it: staff price it by hand
            after, problem = None, getattr(error, "message", "This file cannot be priced automatically.")
        return PriceCheck(
            needed=True,
            line_no=line.line_no,
            pages_before=inputs.pages,
            pages_after=document.page_count,
            subtotal_before=line.subtotal_pesewas,
            subtotal_after=after,
            locked=locked,
            problem=problem,
        )


def update_price(database: Database, actor: AuthContext, document_id: uuid.UUID, *, version: int) -> order_service.OrderDetail:
    """Update price: reprice the file's line for its new page count (one click)."""
    check = price_check(database, actor, document_id)
    if not check.needed:
        raise records.DocumentInputError("price_up_to_date", "The price already matches this file.", 409)
    if check.locked:
        raise records.DocumentInputError(
            "order_paid", "This order already has a payment, so its prices cannot change.", 409
        )
    if check.subtotal_after is None:
        raise records.DocumentInputError("cannot_price", check.problem or "This file cannot be priced automatically.", 409)
    with database.read() as session:
        document, line, order = _context(session, document_id, actor.permissions)
        inputs = dataclasses.replace(order_pricing.inputs_from_json(line.pricing_inputs), pages=document.page_count)  # type: ignore[union-attr, arg-type]
        order_id, line_id, order_number = order.id, line.id, order.order_number  # type: ignore[union-attr]
    detail = order_service.update_line(
        database,
        actor,
        order_id,
        line_id,
        version=version,
        reason=f"The customer's file was edited: now {check.pages_after} pages",
        pricing=inputs,
    )
    with database.transaction() as session:
        audit.record(
            session,
            action=PRICE_UPDATED_ACTION,
            outcome="success",
            actor_employee_id=actor.employee_id,
            target_type="order",
            target_id=order_id,
            details={
                "order_number": order_number,
                "line_no": check.line_no or 0,
                "before_pesewas": check.subtotal_before or 0,
                "after_pesewas": check.subtotal_after,
            },
        )
    return detail


def latest_price_update(session, order_id: uuid.UUID) -> tuple[int, int] | None:  # type: ignore[no-untyped-def]
    """For the customer's tracking page: the edited file's price before and
    after the last update (pesewas), or None."""
    from backend.app.models.audit_log import AuditLog
    import json

    rows = session.scalars(
        select(AuditLog)
        .where(AuditLog.action == PRICE_UPDATED_ACTION, AuditLog.target_id == str(order_id))
        .order_by(AuditLog.occurred_at.desc())
        .limit(1)
    ).all()
    if not rows:
        return None
    details = json.loads(rows[0].details or "{}")
    return int(details.get("before_pesewas", 0)), int(details.get("after_pesewas", 0))
