"""Staff side of the upload portal (Phase 7 M3).

- portal.review (Cashier, Owner/Admin): list and open submitted requests,
  see their files, start reviewing, accept or reject.
- Accepting also needs orders.manage (and customers.manage to create a new
  customer). It happens in ONE transaction: the customer record (when staff
  create one), the order (priced again with the current price list, through
  the normal order code), linking the request's documents to the order, and
  the request's decision. The portal never creates customers by itself:
  staff choose each time (existing customer, new customer or walk-in).
- Rejecting needs a message for the customer (3-500 characters).

Drafts are never shown to staff; expired drafts are not either.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models import portal as model
from backend.app.models.customer import Customer
from backend.app.models.document import Document
from backend.app.models.employee import Employee
from backend.app.models.order import Order
from backend.app.models.order_line import DESCRIPTION_MAX_LENGTH
from backend.app.models.portal import PortalSubmission, PortalSubmissionItem
from backend.app.models.service import Service
from backend.app.services import audit, customers, order_pricing
from backend.app.services import orders as order_service
from backend.app.services.auth import validate_full_name
from backend.app.services.portal import PortalError

VISIBLE_STATUSES = (model.SUBMITTED, model.UNDER_REVIEW, model.ACCEPTED, model.REJECTED)

EXISTING = "existing"
NEW = "new"
WALK_IN = "walk_in"
CUSTOMER_MODES = (EXISTING, NEW, WALK_IN)


@dataclass(frozen=True)
class RequestItemView:
    item: PortalSubmissionItem
    service_name: str | None
    document: Document | None


@dataclass(frozen=True)
class RequestView:
    submission: PortalSubmission
    items: list[RequestItemView]
    reviewed_by: str | None
    decided_by: str | None
    order_number: str | None
    same_phone: list[Customer] = field(default_factory=list)


@dataclass(frozen=True)
class AcceptLine:
    """Staff's version of one file's order line. Missing values come from
    the customer's choices; ``use_customer_choices=False`` makes an unpriced
    line (then ``colour_mode`` is needed, as for any unpriced line)."""

    item_id: uuid.UUID
    description: str | None = None
    copies: int | None = None
    colour_mode: str | None = None
    notes: str | None = None
    use_customer_choices: bool = True


@dataclass(frozen=True)
class Acceptance:
    customer_mode: str
    customer_id: uuid.UUID | None = None
    full_name: str | None = None  # new customer / walk-in name; default: as the customer typed it
    phone: str | None = None  # new customer; default: as the customer typed it
    lines: tuple[AcceptLine, ...] = ()
    due_date: date | None = None
    is_urgent: bool = False


# --- helpers ---------------------------------------------------------------------------------------


def _not_found() -> PortalError:
    return PortalError("not_found", "Portal request not found.", 404)


def _visible(session: Session, request_id: uuid.UUID) -> PortalSubmission:
    submission = session.get(PortalSubmission, request_id, populate_existing=True)
    if submission is None or submission.status not in VISIBLE_STATUSES:
        raise _not_found()
    return submission


def _names(session: Session, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return {row.id: row.full_name for row in session.execute(select(Employee.id, Employee.full_name).where(Employee.id.in_(wanted)))}


def _items(session: Session, submission_id: uuid.UUID) -> list[PortalSubmissionItem]:
    return list(
        session.scalars(
            select(PortalSubmissionItem)
            .where(PortalSubmissionItem.submission_id == submission_id)
            .order_by(PortalSubmissionItem.created_at, PortalSubmissionItem.id)
        )
    )


def _view(session: Session, submission: PortalSubmission, *, detail: bool) -> RequestView:
    items: list[RequestItemView] = []
    if detail:
        for item in _items(session, submission.id):
            service = session.get(Service, item.service_id) if item.service_id else None
            document = session.get(Document, item.document_id) if item.document_id else None
            items.append(RequestItemView(item, service.name if service else None, document))
    names = _names(session, {submission.reviewed_by_employee_id, submission.decided_by_employee_id})
    order = session.get(Order, submission.order_id) if submission.order_id else None
    same = customers.same_phone(session, submission.phone_digits) if detail else []
    return RequestView(
        submission=submission,
        items=items,
        reviewed_by=names.get(submission.reviewed_by_employee_id) if submission.reviewed_by_employee_id else None,
        decided_by=names.get(submission.decided_by_employee_id) if submission.decided_by_employee_id else None,
        order_number=order.order_number if order else None,
        same_phone=same,
    )


def _audit(session: Session, employee: Employee, action: str, submission: PortalSubmission, **details: object) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=employee.id,
        target_type="portal_submission",
        target_id=submission.id,
        details=dict(details) or None,  # type: ignore[arg-type]
    )


# --- reading ---------------------------------------------------------------------------------------


def list_requests(database: Database, *, status: str | None = None) -> list[RequestView]:
    """Newest first. ``status`` None: those waiting (submitted, under review)."""
    if status is not None and status not in VISIBLE_STATUSES:
        raise PortalError("invalid_status", "Unknown request status.")
    wanted = (status,) if status else model.PENDING_STATUSES
    with database.read() as session:
        rows = session.scalars(
            select(PortalSubmission)
            .where(PortalSubmission.status.in_(wanted))
            .order_by(PortalSubmission.submitted_at.desc(), PortalSubmission.id.desc())
            .limit(200)
        ).all()
        return [_view(session, row, detail=False) for row in rows]


def get_request(database: Database, request_id: uuid.UUID) -> RequestView:
    with database.read() as session:
        return _view(session, _visible(session, request_id), detail=True)


def visible_portal_document(session: Session, document: Document, permissions: Collection[Permission]) -> bool:
    """Staff with portal.review see the files of requests they can review
    (before acceptance a portal document has no order yet)."""
    if Permission.PORTAL_REVIEW not in permissions or document.submission_id is None:
        return False
    submission = session.get(PortalSubmission, document.submission_id)
    return submission is not None and submission.status in VISIBLE_STATUSES


# --- decisions ---------------------------------------------------------------------------------------


def _open_for_decision(session: Session, request_id: uuid.UUID) -> PortalSubmission:
    submission = _visible(session, request_id)
    if submission.status not in model.PENDING_STATUSES:
        raise PortalError("already_decided", "This request has already been accepted or rejected.", 409)
    return submission


def start_review(database: Database, actor: AuthContext, request_id: uuid.UUID) -> RequestView:
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_REVIEW)
        submission = _open_for_decision(session, request_id)
        if submission.status == model.SUBMITTED:
            submission.status = model.UNDER_REVIEW
            submission.reviewed_by_employee_id = employee.id
            submission.reviewed_at = clock.utc_now()
            session.flush()
            _audit(session, employee, "portal.review_started", submission)
        return _view(session, submission, detail=True)


def reject(database: Database, actor: AuthContext, request_id: uuid.UUID, message: str | None) -> RequestView:
    text = " ".join((message or "").split())
    if not model.MESSAGE_MIN_LENGTH <= len(text) <= model.NOTE_MAX_LENGTH:
        raise PortalError(
            "message_required", f"Write a message for the customer ({model.MESSAGE_MIN_LENGTH}-{model.NOTE_MAX_LENGTH} characters)."
        )
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_REVIEW)
        submission = _open_for_decision(session, request_id)
        submission.status = model.REJECTED
        submission.rejection_message = text
        submission.decided_by_employee_id = employee.id
        submission.decided_at = clock.utc_now()
        session.flush()
        _audit(session, employee, "portal.rejected", submission)
        return _view(session, submission, detail=True)


def _description(item: PortalSubmissionItem) -> str:
    text = " ".join(item.original_name.split())
    return text[:DESCRIPTION_MAX_LENGTH]


def _order_lines(items: list[PortalSubmissionItem], overrides: tuple[AcceptLine, ...]) -> list[order_service.LineInput]:
    by_item = {line.item_id: line for line in overrides}
    unknown = set(by_item) - {item.id for item in items}
    if unknown or len(by_item) != len(overrides):
        raise PortalError("invalid_lines", "Each line must name a different file of this request.")
    lines = []
    for item in items:
        given = by_item.get(item.id, AcceptLine(item.id))
        pricing = None
        if given.use_customer_choices and item.pricing_inputs is not None:
            pricing = order_pricing.inputs_from_json(item.pricing_inputs)
        if pricing is None and given.colour_mode is None:
            raise PortalError(
                "line_details_required",
                "A file has no service the customer chose: choose black and white or colour for its line.",
            )
        lines.append(
            order_service.LineInput(
                description=given.description if given.description is not None else _description(item),
                copies=given.copies if given.copies is not None else item.copies,
                colour_mode=given.colour_mode,
                notes=given.notes if given.notes is not None else item.note,
                pricing=pricing,
            )
        )
    return lines


def accept(database: Database, actor: AuthContext, request_id: uuid.UUID, acceptance: Acceptance) -> RequestView:
    if acceptance.customer_mode not in CUSTOMER_MODES:
        raise PortalError("invalid_customer_mode", "Choose an existing customer, a new customer or walk-in.")
    if (acceptance.customer_mode == EXISTING) != (acceptance.customer_id is not None):
        raise PortalError("customer_required", "Choose the existing customer (and only for that choice).")
    with database.transaction() as session:
        employee, permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_REVIEW)
        if Permission.ORDERS_MANAGE not in permissions:
            raise order_service.NotPermittedError()
        submission = _open_for_decision(session, request_id)
        items = _items(session, submission.id)
        lines = _order_lines(items, acceptance.lines)

        customer_id = acceptance.customer_id
        walk_in = None
        if acceptance.customer_mode == NEW:
            acting = customers.check_actor(session, actor)
            name = validate_full_name(acceptance.full_name or submission.customer_name)
            phone_text, digits = customers.normalise_phone(acceptance.phone or submission.phone)
            customer_id = customers.insert_customer(session, acting, name, phone_text, digits).id
        elif acceptance.customer_mode == WALK_IN:
            walk_in = acceptance.full_name or submission.customer_name

        new = order_service.prepare_order(
            lines=lines,
            customer_id=customer_id,
            walk_in_name=walk_in,
            customer_notes=submission.customer_note,
            due_date=acceptance.due_date,
            is_urgent=acceptance.is_urgent,
        )
        order = order_service.insert_order(session, employee, permissions, new)
        for document in session.scalars(select(Document).where(Document.submission_id == submission.id)):
            if document.order_id is None:
                document.order_id = order.id
        session.flush()
        submission.status = model.ACCEPTED
        submission.order_id = order.id
        submission.decided_by_employee_id = employee.id
        submission.decided_at = clock.utc_now()
        if submission.reviewed_by_employee_id is None:
            submission.reviewed_by_employee_id = employee.id
            submission.reviewed_at = submission.decided_at
        session.flush()
        _audit(
            session,
            employee,
            "portal.accepted",
            submission,
            order_id=str(order.id),
            customer_choice=acceptance.customer_mode,
            lines=len(lines),
        )
        return _view(session, submission, detail=True)


# --- which services the portal offers -----------------------------------------------------------------


def set_service_visible(database: Database, actor: AuthContext, service_id: uuid.UUID, visible: bool) -> Service:
    if not isinstance(visible, bool):
        raise PortalError("invalid_visible", "Visible must be true or false.")
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_MANAGE)
        service = session.get(Service, service_id, populate_existing=True)
        if service is None:
            raise PortalError("not_found", "Service not found.", 404)
        if visible and service.is_archived:
            raise PortalError("service_archived", "An archived service cannot be offered on the portal.", 409)
        if service.portal_visible != visible:
            service.portal_visible = visible
            session.flush()
            audit.record(
                session,
                action="portal.service_visibility_changed",
                outcome="success",
                actor_employee_id=employee.id,
                target_type="service",
                target_id=service.id,
                details={"visible": visible},
            )
        return service

