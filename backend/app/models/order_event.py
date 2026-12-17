"""order_events: the history of each order. Append-only.

Every change to an order (creation, edits, line changes, status changes,
cancellation) adds one row in the same transaction as the change.

``details`` holds only non-sensitive facts: which fields changed, line
numbers, copies, colour mode, statuses and dates. Customer names, phone
numbers, walk-in names, notes and document descriptions are NOT copied here;
a flag such as ``"customer_notes_changed": true`` is recorded instead
(owner's safeguard). Staff-typed reasons are stored in ``reason``.

Two triggers reject UPDATE and DELETE (created by migration 0004; startup and
every migration check they exist). As with the audit log, this is not
absolute protection: someone with direct access to the database file can
drop the triggers.

``employee_id`` is empty only for the "created" event of an order a customer
sent from the portal (Phase 12, migration 0013).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db import clock
from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

ORDER_EVENT_TRIGGERS: frozenset[str] = frozenset({"trg_order_events_no_update", "trg_order_events_no_delete"})

EVENT_TYPES = (
    "created",
    "edited",
    "line_added",
    "line_changed",
    "line_removed",
    "status_changed",
    "cancelled",
    "accepted",  # Phase 12: a staff member accepted a customer portal order
)


def _now() -> datetime:
    return clock.utc_now()


class OrderEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "order_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('created', 'edited', 'line_added', 'line_changed', 'line_removed', "
            "'status_changed', 'cancelled', 'accepted')",
            name="event_type_valid",
        ),
        CheckConstraint("details IS NULL OR json_valid(details)", name="details_is_json"),
        # Only a customer portal order is created without a staff member.
        CheckConstraint("employee_id IS NOT NULL OR event_type = 'created'", name="employee_recorded"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_now)
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
