"""Printer page-counter readings (T4, migration 0018): optional, append-only."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

PRINTER_COUNTER_TRIGGERS = frozenset({"trg_printer_counters_no_update", "trg_printer_counters_no_delete"})


class PrinterCounterReading(UUIDPrimaryKeyMixin, Base):
    """The page counter a printer shows, read by staff, to compare with the
    pages PrintFlow sent to that printer between two readings."""

    __tablename__ = "printer_counter_readings"
    __table_args__ = (
        CheckConstraint("length(trim(printer_name)) BETWEEN 1 AND 200", name="printer_name_length"),
        CheckConstraint("reading BETWEEN 0 AND 999999999999", name="reading_range"),
        CheckConstraint("note IS NULL OR length(trim(note)) BETWEEN 1 AND 500", name="note_length"),
        Index("ix_printer_counter_readings_printer_taken", "printer_name", "taken_at"),
    )

    printer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    reading: Mapped[int] = mapped_column(Integer, nullable=False)
    taken_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
