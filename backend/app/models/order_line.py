"""order_lines: one line per document or piece of work in an order.

Example: "Document A, 2 copies, black and white" and "Document B, 1 copy,
colour" are two lines of one order.

- ``line_no`` (1, 2, 3...) is unique within the order and never reused, so
  "line 2" always means the same thing in the order history.
- A removed line is marked (``removed_at``), never deleted.
- Each line's ``id`` is the attachment point for uploaded documents (Phase 7).

Prices (Phase 6, migration 0006). A line is either UNPRICED (all price
columns empty: orders from before Phase 6, or work not yet given a service)
or PRICED, with all of these filled in together:

- ``service_id``             the service from the catalogue
- ``price_list_version_id``  the published price list used. A correction
                             keeps this version (owner's decision); a new
                             service on the line uses the latest one.
- ``pricing_inputs``         JSON snapshot of the choices made (options,
                             pages, sides, size, quantity, extras)
- ``price_breakdown``        JSON snapshot of the result: each charge with
                             label, quantity, unit price and amount
- ``subtotal_pesewas``       the line's price in pesewas
- ``priced_at``              when it was (last) priced

Snapshots mean later catalogue or price changes never alter a saved line.
``colour_mode`` is required for unpriced lines (Phase 5 rule); for printing
it mirrors the colour choice; other services (binding, typing...) have none.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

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
        CheckConstraint("colour_mode IS NULL OR colour_mode IN ('black_white', 'colour')", name="colour_mode_valid"),
        # Unpriced lines keep the Phase 5 rule: the colour mode is required.
        CheckConstraint("service_id IS NOT NULL OR colour_mode IS NOT NULL", name="colour_mode_when_unpriced"),
        # Priced: every price column filled; unpriced: none.
        CheckConstraint(
            "(service_id IS NULL AND price_list_version_id IS NULL AND pricing_inputs IS NULL "
            "AND price_breakdown IS NULL AND subtotal_pesewas IS NULL AND priced_at IS NULL) OR "
            "(service_id IS NOT NULL AND price_list_version_id IS NOT NULL AND pricing_inputs IS NOT NULL "
            "AND price_breakdown IS NOT NULL AND subtotal_pesewas IS NOT NULL AND priced_at IS NOT NULL)",
            name="price_fields_together",
        ),
        CheckConstraint("pricing_inputs IS NULL OR json_valid(pricing_inputs)", name="pricing_inputs_is_json"),
        CheckConstraint("price_breakdown IS NULL OR json_valid(price_breakdown)", name="price_breakdown_is_json"),
        CheckConstraint(
            "(cost_list_version_id IS NULL AND cost_breakdown IS NULL AND cost_subtotal_pesewas IS NULL "
            "AND costed_at IS NULL) OR "
            "(cost_list_version_id IS NOT NULL AND cost_breakdown IS NOT NULL AND cost_subtotal_pesewas IS NOT NULL "
            "AND costed_at IS NOT NULL)",
            name="cost_fields_together",
        ),
        CheckConstraint("cost_breakdown IS NULL OR json_valid(cost_breakdown)", name="cost_breakdown_is_json"),
        CheckConstraint(
            "subtotal_pesewas IS NULL OR subtotal_pesewas BETWEEN 0 AND 100000000000", name="subtotal_range"
        ),
        CheckConstraint(
            "cost_subtotal_pesewas IS NULL OR cost_subtotal_pesewas BETWEEN 0 AND 100000000000",
            name="cost_subtotal_range",
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(String(DESCRIPTION_MAX_LENGTH), nullable=False)
    copies: Mapped[int] = mapped_column(Integer, nullable=False)
    colour_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(NOTES_MAX_LENGTH), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    price_list_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    pricing_inputs: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_breakdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    subtotal_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    priced_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    cost_list_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("cost_list_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    cost_breakdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_subtotal_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    costed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    @property
    def is_priced(self) -> bool:
        return self.service_id is not None

    @property
    def is_removed(self) -> bool:
        return self.removed_at is not None
