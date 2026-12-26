"""Where an order stands in the guided workflow (Guided workflow G4).

Nothing here is stored: the stage and the customer's progress are worked out
from the order's own records every time it is read, so they can never drift
from what actually happened.

Staff stages (one main action each)::

    accept    a customer portal order nobody has accepted yet
    review    received (desk orders start here): check it, then start work
    print     in progress, a required file has not been printed yet
    checkout  in progress, everything printed, money still owed
    complete  in progress, everything printed and fully paid
    ready     ready for pickup        (final screens:
    collected collected                no stage action
    cancelled cancelled                beyond the existing ones)

A *required file* is a file on the order that has not been removed and is
either linked to a line that still exists or not linked to a line at all
(files still waiting for staff preparation count). A file linked to a
removed line is not required. A file is *printed* once it has a print
attempt whose outcome is ``printed`` (staff confirmed it). K4: a file with
some pages in colour is printed in parts (colour pages, black and white
pages); it is printed once every part it had has a printed attempt.

An order with no required files skips printing ("Nothing to print", owner's
decision). An order that is not fully priced cannot be paid through
PrintFlow, so it waits at checkout until it is priced. A total of 0 is paid.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any
from datetime import datetime

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from backend.app.models import document as document_model
from backend.app.models import order as order_model
from backend.app.models.document import Document
from backend.app.models.order import Order
from backend.app.models.order_line import OrderLine
from backend.app.models.payment import Payment
from backend.app.models.print_attempt import PrintAttempt
from backend.app.services import print_settings

ACCEPT = "accept"
REVIEW = "review"
PRINT = "print"
CHECKOUT = "checkout"
COMPLETE = "complete"
READY = "ready"
COLLECTED = "collected"
CANCELLED = "cancelled"
STAGES = (ACCEPT, REVIEW, PRINT, CHECKOUT, COMPLETE, READY, COLLECTED, CANCELLED)

PRINTED = "printed"


@dataclass(frozen=True)
class Progress:
    stage: str
    needs_acceptance: bool  # a portal order (desk orders are accepted by being taken)
    accepted_at: datetime | None
    files_required: int
    files_printed: int
    is_priced: bool
    total_pesewas: int | None
    paid_pesewas: int
    balance_pesewas: int | None  # None while not fully priced
    ready_at: datetime | None  # when it became ready for pickup (if it is, or was collected)
    # The first required file not printed yet (by line number, then upload
    # order): what the Print stage offers to print next.
    next_file_id: uuid.UUID | None = None
    next_file_name: str | None = None
    next_file_ready: bool = False  # prepared and printable now
    # A1: the money paid: checked / not_found / awaiting_check, None when nothing paid.
    money_state: str | None = None

    @property
    def all_printed(self) -> bool:
        return self.files_printed >= self.files_required

    @property
    def fully_paid(self) -> bool:
        return self.balance_pesewas == 0


def stage_for(
    *,
    status: str,
    awaiting_acceptance: bool,
    files_required: int,
    files_printed: int,
    fully_paid: bool,
) -> str:
    """The rules, kept free of the database so each one is tested directly."""
    if status == order_model.CANCELLED:
        return CANCELLED
    if status == order_model.COLLECTED:
        return COLLECTED
    if status == order_model.READY_FOR_PICKUP:
        return READY
    if status == order_model.RECEIVED:
        return ACCEPT if awaiting_acceptance else REVIEW
    # In progress.
    if files_printed < files_required:
        return PRINT
    return COMPLETE if fully_paid else CHECKOUT


def _required_documents(order_id: uuid.UUID):
    """The order's required files (see the module docstring)."""
    line_still_there = exists().where(OrderLine.id == Document.order_line_id, OrderLine.removed_at.is_(None))
    return select(Document.id).where(
        Document.order_id == order_id,
        Document.removed_at.is_(None),
        or_(Document.order_line_id.is_(None), line_still_there),
    )


def _printed_ids(session: Session, required_ids: Any) -> set[uuid.UUID]:
    """The required files that are printed (see the module docstring)."""
    rows = session.execute(
        select(PrintAttempt.document_id, PrintAttempt.requested_settings).where(
            PrintAttempt.document_id.in_(required_ids), PrintAttempt.outcome == PRINTED
        )
    ).all()
    printed: set[uuid.UUID] = set()
    parts_done: dict[uuid.UUID, set[str]] = {}
    parts_needed: dict[uuid.UUID, set[str]] = {}
    for document_id, text in rows:
        saved = print_settings.from_json(text) or {}
        part = saved.get("part")
        if not part:
            printed.add(document_id)
            continue
        parts_done.setdefault(document_id, set()).add(part)
        parts_needed.setdefault(document_id, set()).update(saved.get("parts") or [part])
    printed.update(d for d, done in parts_done.items() if parts_needed[d] <= done)
    return printed


def progress_of(session: Session, order: Order) -> Progress:
    required_ids = _required_documents(order.id)
    files_required = int(session.scalar(select(func.count()).select_from(required_ids.subquery())) or 0)
    printed_ids = _printed_ids(session, required_ids)
    files_printed = len(printed_ids)
    next_file = session.execute(
        select(Document.id, Document.original_name, Document.status, Document.prepared_key)
        .outerjoin(OrderLine, OrderLine.id == Document.order_line_id)
        .where(Document.id.in_(required_ids), Document.id.not_in(printed_ids))
        .order_by(OrderLine.line_no.is_(None), OrderLine.line_no, Document.created_at, Document.id)
        .limit(1)
    ).first()
    paid = int(
        session.scalar(select(func.coalesce(func.sum(Payment.applied_pesewas), 0)).where(Payment.order_id == order.id))
        or 0
    )
    total = order.total_pesewas
    balance = None if total is None else max(total - paid, 0)
    ready_at = (
        order.status_changed_at if order.status == order_model.READY_FOR_PICKUP else None
    )
    return Progress(
        stage=stage_for(
            status=order.status,
            awaiting_acceptance=order.awaiting_acceptance,
            files_required=files_required,
            files_printed=files_printed,
            fully_paid=balance == 0,
        ),
        needs_acceptance=order.source == order_model.PORTAL,
        accepted_at=order.accepted_at,
        files_required=files_required,
        files_printed=files_printed,
        is_priced=total is not None,
        total_pesewas=total,
        paid_pesewas=paid,
        balance_pesewas=balance,
        ready_at=ready_at,
        next_file_id=next_file.id if next_file else None,
        next_file_name=next_file.original_name if next_file else None,
        next_file_ready=bool(
            next_file and next_file.status == document_model.READY and next_file.prepared_key is not None
        ),
        money_state=_money_state(session, order.id) if paid else None,
    )


def _money_state(session: Session, order_id: uuid.UUID) -> str | None:
    # Imported here: money_check uses the orders service, which uses this module.
    from backend.app.services import money_check

    return money_check.order_money_state(session, order_id)


# --- the customer's view -----------------------------------------------------------------------------

DONE = "done"
CURRENT = "current"
WAITING = "waiting"


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    state: str  # done | current | waiting
    detail: str | None = None


def customer_steps(progress: Progress, status: str) -> list[Step]:
    """Received → Accepted → Printing → Paid → Ready for pickup, in the
    customer's words. No staff names, reasons or prices. Empty for a
    cancelled order (the page says it was cancelled instead)."""
    if status == order_model.CANCELLED:
        return []
    started = status in (order_model.IN_PROGRESS, order_model.READY_FOR_PICKUP, order_model.COLLECTED)
    finished = status in (order_model.READY_FOR_PICKUP, order_model.COLLECTED)
    accepted = progress.accepted_at is not None or not progress.needs_acceptance or started

    if progress.files_required == 0:
        printing_detail = "Nothing to print"
    else:
        printing_detail = f"{progress.files_printed} of {progress.files_required} files printed"
    printed = finished or (started and progress.all_printed)

    done = [True, accepted, printed, progress.fully_paid, finished]
    keys = ["received", "accepted", "printing", "paid", "ready"]
    labels = ["Received", "Accepted", "Printing", "Paid", "Ready for pickup"]
    details = [None, None, printing_detail, None, "Collected" if status == order_model.COLLECTED else None]
    steps: list[Step] = []
    current_given = False
    for key, label, is_done, detail in zip(keys, labels, done, details, strict=True):
        if is_done:
            state = DONE
        elif not current_given:
            state = CURRENT
            current_given = True
        else:
            state = WAITING
        steps.append(Step(key=key, label=label, state=state, detail=detail))
    return steps
