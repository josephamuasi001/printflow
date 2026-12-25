"""Customer upload portal requests (Phase 7 M3).

A customer on the shop's Wi-Fi opens the portal (QR code at the counter),
gives a name and phone number, uploads files, picks a service for each and
sees an estimate, then submits. Staff (portal.review) review the request and
accept it (an order is created; staff choose the customer record each time)
or reject it with a message to the customer.

- ``portal_submissions``       one request. ``reference`` (e.g. K7Q-4M2) is
  what the customer says at the counter. The customer's private link token
  is stored only as its SHA-256 fingerprint (``token_hash``). The name and
  phone are as typed and are NOT a customer record: the portal never creates
  customers. Never deleted (trigger); once submitted, what the customer sent
  cannot change, and a decision (accepted / rejected / expired) is final.
- ``portal_submission_items``  one uploaded file. While the request is a
  draft its bytes wait in ``documents\\portal\\``; at submission each becomes a
  document (``documents.source = 'portal'``). Items change only while the
  request is a draft (triggers).

Statuses: draft -> submitted -> under_review -> accepted | rejected; a draft
not submitted within 2 hours becomes expired and its files are deleted.

Phase 12 (migration 0013, owner's decision): sending a request now creates
a real order straight away, so new requests go draft -> ordered (with
``order_id``). The name goes on the walk-in order; the phone stays here.
Requests sent before Phase 12 keep the review flow above until decided.

Like the other protected tables, the triggers are not absolute protection
against someone with direct access to the database file.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType
from backend.app.models.document import DOCUMENT_TYPES, MAX_FILE_BYTES

PORTAL_TRIGGERS: dict[str, frozenset[str]] = {
    "portal_submissions": frozenset(
        {"trg_portal_submissions_no_delete", "trg_portal_submissions_fixed", "trg_portal_submissions_online_fixed"}
    ),
    "portal_submission_items": frozenset(
        {"trg_portal_items_draft_only_update", "trg_portal_items_draft_only_delete"}
    ),
}

DRAFT = "draft"
SUBMITTED = "submitted"
UNDER_REVIEW = "under_review"
ACCEPTED = "accepted"
REJECTED = "rejected"
EXPIRED = "expired"
ORDERED = "ordered"
STATUSES = (DRAFT, SUBMITTED, UNDER_REVIEW, ACCEPTED, REJECTED, EXPIRED, ORDERED)
PENDING_STATUSES = (SUBMITTED, UNDER_REVIEW)

STATUS_LABELS = {
    DRAFT: "Not sent yet",
    SUBMITTED: "Received, waiting for review",
    UNDER_REVIEW: "Being reviewed",
    ACCEPTED: "Accepted",
    REJECTED: "Not accepted",
    EXPIRED: "Expired (not sent in time)",
    ORDERED: "Order received",
}

NOTE_MAX_LENGTH = 500
MESSAGE_MIN_LENGTH = 3
MAX_COPIES = 10_000
MAX_CUSTOMER_PAGES = 10_000


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


_HEX64 = "length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*'"


class PortalSubmission(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "portal_submissions"
    __table_args__ = (
        CheckConstraint(f"status IN ({_in(STATUSES)})", name="status_valid"),
        CheckConstraint(
            "reference GLOB '[A-Z0-9][A-Z0-9][A-Z0-9]-[A-Z0-9][A-Z0-9][A-Z0-9]'", name="reference_format"
        ),
        CheckConstraint(_HEX64.format(c="token_hash"), name="token_hash_is_hex"),
        CheckConstraint("estimate_pesewas IS NULL OR estimate_pesewas >= 0", name="estimate_not_negative"),
        CheckConstraint("status IN ('draft', 'expired') OR submitted_at IS NOT NULL", name="submitted_has_time"),
        CheckConstraint("online IN (0, 1)", name="online_valid"),  # W-series (0019)
        CheckConstraint("(status IN ('accepted', 'ordered')) = (order_id IS NOT NULL)", name="order_linked"),
        CheckConstraint(
            "status NOT IN ('accepted', 'rejected') OR (decided_at IS NOT NULL AND decided_by_employee_id IS NOT NULL)",
            name="decision_recorded",
        ),
        CheckConstraint(
            "status <> 'rejected' OR length(trim(rejection_message)) >= 3", name="rejection_has_message"
        ),
    )

    reference: Mapped[str] = mapped_column(String(7), nullable=False, unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    customer_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str] = mapped_column(String(30), nullable=False)
    phone_digits: Mapped[str] = mapped_column(String(15), nullable=False)
    # The customer's address on the shop's network, for the hourly limit.
    client_address: Mapped[str] = mapped_column(String(45), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    # W-series (0019): started on the online portal (own limits); never changes.
    online: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    customer_note: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    price_list_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    # The estimate at submission (sum of the priced files), not final.
    estimate_pesewas: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unpriced_items: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    decided_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    rejection_message: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=True, unique=True
    )


class PortalSubmissionItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "portal_submission_items"
    __table_args__ = (
        CheckConstraint(f"detected_type IN ({_in(DOCUMENT_TYPES)})", name="detected_type_valid"),
        CheckConstraint(f"size_bytes BETWEEN 1 AND {MAX_FILE_BYTES}", name="size_range"),
        CheckConstraint(_HEX64.format(c="sha256"), name="sha256_is_hex"),
        CheckConstraint("length(trim(original_name)) >= 1", name="original_name_given"),
        CheckConstraint(f"copies BETWEEN 1 AND {MAX_COPIES}", name="copies_range"),
        CheckConstraint("page_count IS NULL OR page_count >= 1", name="page_count_positive"),
        CheckConstraint(
            f"customer_pages IS NULL OR customer_pages BETWEEN 1 AND {MAX_CUSTOMER_PAGES}",
            name="customer_pages_range",
        ),
        CheckConstraint("estimate_pesewas IS NULL OR estimate_pesewas >= 0", name="estimate_not_negative"),
        CheckConstraint("analysis IS NULL OR json_valid(analysis)", name="analysis_is_json"),
        CheckConstraint("pricing_inputs IS NULL OR json_valid(pricing_inputs)", name="pricing_inputs_is_json"),
    )

    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("portal_submissions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    detected_type: Mapped[str] = mapped_column(String(10), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set at submission: the document made from this file.
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("documents.id", ondelete="RESTRICT"), nullable=True, unique=True
    )
    # The customer's choice (null: "not sure", staff decide).
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    copies: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    # The customer's choices in the same JSON form as an order line's.
    pricing_inputs: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Pages per copy as told by the customer, when the file's own page count
    # is not known (Office files); staff check it.
    customer_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)
    estimate_pesewas: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unpriced_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
