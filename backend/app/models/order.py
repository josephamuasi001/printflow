"""orders: print orders registered at the front desk (Phase 5).

- ``id`` (UUIDv7) is the real key. ``order_number`` (``PF-2026-FAYA-000001``)
  is what people see, search and write on paper; it is unique but never used
  as a key.
- ``customer_id`` is empty for a walk-in order; a walk-in may carry an
  optional ``walk_in_name`` (no phone).
- Orders are never deleted or archived: ``cancelled`` is the end of an order
  that is no longer wanted.
- ``version`` rises by one on every change. Changes must say which version
  they were based on, so two cashiers cannot silently overwrite each other.

Prices (Phase 6, migration 0006): the totals below are kept up to date in
the same transaction as every line or adjustment change
(services/order_pricing.py). They are all empty while any active line is
unpriced; otherwise ``total = subtotal + adjustments + tax`` and never below 0.

- ``subtotal_pesewas``     sum of the active lines' prices
- ``adjustments_pesewas``  surcharges minus discounts (see order_adjustments)
- ``tax_pesewas``          taxes on (subtotal + adjustments); none by default
- ``tax_breakdown``        JSON list of the taxes applied, when any

Documents arrive in Phase 7 (they attach to order_lines).

Customer portal orders (Phase 12, migration 0013):

- ``source``                   'desk' (registered by staff) or 'portal'
                               (sent by a customer from the shop's Wi-Fi).
- ``created_by_employee_id``   empty only for portal orders.
- ``accepted_at`` / ``accepted_by_employee_id``
                               a staff member accepted the portal order
                               (no separate status: owner's decision). A
                               portal order must be accepted before work
                               starts. Desk orders are never "accepted".

A portal order is a walk-in with the customer's name; their phone number
stays on the portal request (portal_submissions), not on the order.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

RECEIVED = "received"
IN_PROGRESS = "in_progress"
READY_FOR_PICKUP = "ready_for_pickup"
COLLECTED = "collected"
CANCELLED = "cancelled"

ORDER_STATUSES = (RECEIVED, IN_PROGRESS, READY_FOR_PICKUP, COLLECTED, CANCELLED)
# Migration 0015 (C2): only unpaid orders are deleted, and a deletion is final.
ORDER_TRIGGERS: frozenset[str] = frozenset(
    {"trg_orders_delete_only_unpaid", "trg_orders_deletion_final", "trg_orders_online_fixed"}
)
OPEN_STATUSES = (RECEIVED, IN_PROGRESS, READY_FOR_PICKUP)
STATUS_LABELS = {
    RECEIVED: "Received",
    IN_PROGRESS: "In progress",
    READY_FOR_PICKUP: "Ready for pickup",
    COLLECTED: "Collected",
    CANCELLED: "Cancelled",
}

DESK = "desk"
PORTAL = "portal"
ORDER_SOURCES = (DESK, PORTAL)

# How a portal customer said they will pay (Phase 12). Payments themselves
# are recorded by staff (backend/app/models/payment.py).
PAYMENT_CHOICES = ("cash", "mobile_money")

ORDER_NUMBER_MAX_LENGTH = 24
WALK_IN_NAME_MAX_LENGTH = 100
CUSTOMER_NOTES_MAX_LENGTH = 2000
REASON_MIN_LENGTH = 3
REASON_MAX_LENGTH = 500


class Order(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("number_year", "number_code", "number_seq"),
        CheckConstraint(
            "status IN ('received', 'in_progress', 'ready_for_pickup', 'collected', 'cancelled')",
            name="status_valid",
        ),
        # The visible number must always match its parts.
        CheckConstraint(
            "order_number = printf('PF-%d-%s-%06d', number_year, number_code, number_seq)",
            name="order_number_matches_parts",
        ),
        CheckConstraint("number_seq BETWEEN 1 AND 999999", name="number_seq_range"),
        CheckConstraint("number_code GLOB '[A-Z][A-Z][A-Z][A-Z]'", name="number_code_format"),
        CheckConstraint("customer_id IS NULL OR walk_in_name IS NULL", name="walk_in_name_only_for_walk_ins"),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL) OR "
            "(status <> 'cancelled' AND cancelled_at IS NULL AND cancel_reason IS NULL)",
            name="cancelled_with_reason",
        ),
        CheckConstraint("(status = 'collected') = (collected_at IS NOT NULL)", name="collected_with_time"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "(subtotal_pesewas IS NULL AND adjustments_pesewas IS NULL AND tax_pesewas IS NULL "
            "AND total_pesewas IS NULL) OR "
            "(subtotal_pesewas >= 0 AND tax_pesewas >= 0 AND adjustments_pesewas IS NOT NULL AND total_pesewas >= 0 "
            "AND total_pesewas = subtotal_pesewas + adjustments_pesewas + tax_pesewas)",
            name="totals_add_up",
        ),
        CheckConstraint("tax_breakdown IS NULL OR json_valid(tax_breakdown)", name="tax_breakdown_is_json"),
        CheckConstraint("source IN ('desk', 'portal')", name="source_valid"),
        CheckConstraint("source = 'portal' OR created_by_employee_id IS NOT NULL", name="desk_order_has_creator"),
        CheckConstraint("(accepted_at IS NULL) = (accepted_by_employee_id IS NULL)", name="acceptance_recorded"),
        CheckConstraint("accepted_at IS NULL OR source = 'portal'", name="accepted_only_portal"),
        CheckConstraint(
            "payment_choice IS NULL OR (source = 'portal' AND payment_choice IN ('cash', 'mobile_money'))",
            name="payment_choice_valid",
        ),
        CheckConstraint("(payment_choice IS NULL) = (payment_choice_at IS NULL)", name="payment_choice_recorded"),
        CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by_employee_id IS NULL) AND (deleted_at IS NULL) = (delete_reason IS NULL)",
            name="deletion_recorded",
        ),
        # W-series (0019): online orders and the MoMo ID the customer typed.
        CheckConstraint("online IN (0, 1) AND (online = 0 OR source = 'portal')", name="online_valid"),
        CheckConstraint(
            "momo_claim_id IS NULL OR (online = 1 AND length(momo_claim_id) BETWEEN 4 AND 40)", name="momo_claim_valid"
        ),
        CheckConstraint("(momo_claim_at IS NULL) = (momo_claim_id IS NULL)", name="momo_claim_together"),
        Index("ix_orders_source_status", "source", "status"),
    )

    order_number: Mapped[str] = mapped_column(String(ORDER_NUMBER_MAX_LENGTH), nullable=False, unique=True)
    number_year: Mapped[int] = mapped_column(Integer, nullable=False)
    number_code: Mapped[str] = mapped_column(String(4), nullable=False)
    number_seq: Mapped[int] = mapped_column(Integer, nullable=False)

    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("customers.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    walk_in_name: Mapped[str | None] = mapped_column(String(WALK_IN_NAME_MAX_LENGTH), nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    status_changed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    is_urgent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    customer_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    cancel_reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    collected_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    created_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))

    subtotal_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    adjustments_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    tax_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    total_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    tax_breakdown: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped[str] = mapped_column(String(10), nullable=False, default=DESK, server_default=text("'desk'"))
    accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    accepted_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    # Portal orders only: how the customer said they will pay, and when.
    payment_choice: Mapped[str | None] = mapped_column(String(20), nullable=True)
    payment_choice_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # C2: an unwanted, unpaid order is deleted by marking it (migration 0015).
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    deleted_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    delete_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # W-series (0019): came from the online portal (never changes); online
    # orders pay and print like Wi-Fi ones (0022). The customer's typed MoMo ID
    # is only a claim: staff check the MoMo phone and record the payment.
    online: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    momo_claim_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    momo_claim_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def awaiting_acceptance(self) -> bool:
        """A portal order nobody has accepted yet (work may not start)."""
        return self.source == PORTAL and self.accepted_at is None and self.status == RECEIVED
