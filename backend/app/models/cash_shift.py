"""Cash shifts (T4, migration 0018): the drawer counted at the start and at the close."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

CASH_SHIFT_TRIGGERS = frozenset({"trg_cash_shifts_no_delete", "trg_cash_shifts_fixed"})


class CashShift(UUIDPrimaryKeyMixin, Base):
    """Owner's decision: cash is taken in a shift. Expected = the float + the
    cash this person took in the shift; difference = counted - expected.
    One open shift per person; a closed shift never changes."""

    __tablename__ = "cash_shifts"
    __table_args__ = (
        CheckConstraint("opening_float_pesewas BETWEEN 0 AND 999999999", name="float_range"),
        CheckConstraint(
            "(closed_at IS NULL AND closed_by_employee_id IS NULL AND expected_pesewas IS NULL "
            "AND counted_pesewas IS NULL AND difference_pesewas IS NULL AND close_note IS NULL) OR "
            "(closed_at IS NOT NULL AND closed_by_employee_id IS NOT NULL AND expected_pesewas IS NOT NULL "
            "AND counted_pesewas IS NOT NULL AND difference_pesewas IS NOT NULL)",
            name="closed_together",
        ),
        CheckConstraint(
            "counted_pesewas IS NULL OR (counted_pesewas BETWEEN 0 AND 999999999 "
            "AND difference_pesewas = counted_pesewas - expected_pesewas)",
            name="difference_adds_up",
        ),
        CheckConstraint("close_note IS NULL OR length(trim(close_note)) BETWEEN 3 AND 500", name="note_length"),
        Index("ux_cash_shifts_one_open", "employee_id", unique=True, sqlite_where=text("closed_at IS NULL")),
    )

    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    opening_float_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    closed_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True
    )
    expected_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    counted_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    difference_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    close_note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    @property
    def is_open(self) -> bool:
        return self.closed_at is None
