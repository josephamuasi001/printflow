"""order_number_sequences: one counter per (year, shop code).

Order numbers look like ``PF-2026-FAYA-000001``. The six-digit part comes
from ``last_value`` here, increased by one inside the SAME write transaction
that creates the order (services/order_numbers.py). Because SQLite runs one
write transaction at a time, two orders created at the same moment always get
different, consecutive numbers, and a failed order creation rolls the counter
back too (no gaps).

This is a bookkeeping table, not a business record: no timestamps, no
archiving.
"""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base

MAX_SEQUENCE = 999_999  # six digits


class OrderNumberSequence(Base):
    __tablename__ = "order_number_sequences"
    __table_args__ = (
        CheckConstraint("last_value BETWEEN 0 AND 999999", name="last_value_range"),
        CheckConstraint("code GLOB '[A-Z][A-Z][A-Z][A-Z]'", name="code_format"),
        CheckConstraint("year BETWEEN 2000 AND 9999", name="year_range"),
    )

    year: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    code: Mapped[str] = mapped_column(String(4), primary_key=True)
    last_value: Mapped[int] = mapped_column(Integer, nullable=False)
