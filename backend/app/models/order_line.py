"""order_lines: one line per document or piece of work in an order.

Example: "Document A, 2 copies, black and white" and "Document B, 1 copy,
colour" are two lines of one order.

- ``line_no`` (1, 2, 3...) is unique within the order and never reused, so
  "line 2" always means the same thing in the order history.
- A removed line is marked (``removed_at``), never deleted.
- Each line's ``id`` is the attachment point for uploaded documents (Phase 7);
  Phase 6 adds the service and the price charged.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

BLACK_WHITE = "black_white"
COLOUR = "colour"
COLOUR_MODES = (BLACK_WHITE, COLOUR)
COLOUR_MODE_LABELS = {BLACK_WHITE: "Black and white", COLOUR: "Colour"}

DESCRIPTION_MAX_LENGTH = 300
NOTES_MAX_LENGTH = 1000
MAX_COPIES = 10_000


class OrderLine(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "order_lines"
    __table_args__ = (
        UniqueConstraint("order_id", "line_no"),
        CheckConstraint("line_no >= 1", name="line_no_positive"),
        CheckConstraint("length(trim(description)) > 0", name="description_not_blank"),
        CheckConstraint("copies BETWEEN 1 AND 10000", name="copies_range"),
        CheckConstraint("colour_mode IN ('black_white', 'colour')", name="colour_mode_valid"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(DESCRIPTION_MAX_LENGTH), nullable=False)
    copies: Mapped[int] = mapped_column(Integer, nullable=False)
    colour_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(NOTES_MAX_LENGTH), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    @property
    def is_removed(self) -> bool:
        return self.removed_at is not None
