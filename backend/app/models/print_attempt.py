"""One staff-controlled Windows print attempt (Phase 8)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

PRINT_OUTCOMES = ("pending", "submitted", "printed", "cancelled", "failed")
PRINT_ATTEMPT_TRIGGERS = frozenset(
    {
        "trg_print_attempts_no_delete",
        "trg_print_attempts_state",
        "trg_print_attempts_record_fixed",
        # W-series (0019): an online order must be fully paid before printing.
        "trg_print_attempts_online_paid",
        "trg_print_attempts_online_paid_send",
    }
)
# T2 (migration 0017): set when an attempt is reported sent to the printer.
ORDER_PRINT = "order"  # the first time this file (or this part of it) went to a printer
REPRINT = "reprint"  # again: free, with a reason, counted apart
PRINT_KINDS = (ORDER_PRINT, REPRINT)


class PrintAttempt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "print_attempts"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('pending', 'submitted', 'printed', 'cancelled', 'failed')",
            name="outcome_valid",
        ),
        CheckConstraint("printer_name IS NULL OR length(printer_name) <= 200", name="printer_name_length"),
        CheckConstraint("reason IS NULL OR length(trim(reason)) BETWEEN 3 AND 500", name="reason_length"),
        CheckConstraint(
            "(outcome <> 'pending' OR submitted_at IS NULL) AND "
            "(outcome NOT IN ('submitted', 'printed') OR submitted_at IS NOT NULL)",
            name="submission_matches_outcome",
        ),
        CheckConstraint("outcome <> 'failed' OR reason IS NOT NULL", name="failed_has_reason"),
        CheckConstraint("pages IS NULL OR pages >= 1", name="pages_positive"),
        CheckConstraint("copies IS NULL OR copies BETWEEN 1 AND 10000", name="copies_range"),
        CheckConstraint(
            "reprint_reason IS NULL OR length(trim(reprint_reason)) BETWEEN 3 AND 500", name="reprint_reason_length"
        ),
        CheckConstraint(
            "print_kind IS NULL OR (print_kind IN ('order', 'reprint') AND submitted_at IS NOT NULL)",
            name="print_kind_valid",
        ),
        CheckConstraint(
            "line_value_pesewas IS NULL OR (line_value_pesewas >= 0 AND print_kind = 'order')",
            name="value_for_order_prints",
        ),
        Index("ix_print_attempts_document_created", "document_id", "created_at"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    outcome: Mapped[str] = mapped_column(String(12), nullable=False, default="pending")
    printer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Phase 12 (migration 0013): what the customer asked for (JSON: colour,
    # sides, copies, paper, lamination) and when staff confirmed the printer
    # settings matched. Set when the attempt is created.
    requested_settings: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings_confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # T2 (migration 0017; NULL on attempts made before 0.7.0). Set when the
    # attempt is made: the line it was printed for, pages per copy of this
    # job, copies, and (for a reprint) why.
    order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("order_lines.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    copies: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reprint_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Set together with outcome 'submitted' (trg_print_attempts_record_fixed):
    # 'order' or 'reprint', and for 'order' the line's price at that moment.
    print_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    line_value_pesewas: Mapped[int | None] = mapped_column(Integer, nullable=True)
