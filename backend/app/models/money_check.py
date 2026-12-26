"""The admin money check (A-series, migration 0021).

Owner's decision: money recorded by staff stays "awaiting admin check" until
the Owner/Admin has counted the cash and checked the Mobile Money and bank
transfers against the shop's statement. The cashier types no count: they
hand over; the admin counts alone and accepts.

- ``money_check_start``  when the check began (payments from before it
  count as checked: the old shifts were counted under the old rule).
- ``money_handovers``    a person hands over their money: their open cash
  shift (if any) with the cash expected in the drawer, and the Mobile Money
  and bank transfers they recorded since their last hand-over.
- ``money_handover_payments``  which payments each hand-over holds (each
  payment once).
- ``money_self_checks``  payments recorded by an Owner/Admin: checked when
  recorded (owner's decision: nobody else could check them).
- ``money_checks``       the admin's check of a hand-over: the cash counted,
  the difference, what was missing, a note. Once, never changed.
- ``money_check_items``  each Mobile Money / bank transfer of a hand-over,
  found in the statement or not.

Every table is append-only (database triggers). Payments are never touched.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType


def _fixed(table: str) -> frozenset[str]:
    return frozenset({f"trg_{table}_no_update", f"trg_{table}_no_delete"})


MONEY_CHECK_TRIGGERS: dict[str, frozenset[str]] = {
    "money_check_start": _fixed("money_check_start"),
    "money_handovers": _fixed("money_handovers") | {"trg_money_handovers_valid"},
    "money_handover_payments": _fixed("money_handover_payments") | {"trg_money_handover_payments_valid"},
    "money_self_checks": _fixed("money_self_checks") | {"trg_money_self_checks_valid"},
    "money_checks": _fixed("money_checks") | {"trg_money_checks_valid"},
    "money_check_items": _fixed("money_check_items") | {"trg_money_check_items_valid"},
}

AMOUNT = "BETWEEN 0 AND 99999999999"


class MoneyCheckStart(Base):
    __tablename__ = "money_check_start"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class MoneyHandover(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "money_handovers"
    __table_args__ = (
        CheckConstraint(f"opening_float_pesewas {AMOUNT}", name="float_range"),
        CheckConstraint(f"cash_pesewas {AMOUNT}", name="cash_range"),
        CheckConstraint(f"momo_pesewas {AMOUNT}", name="momo_range"),
        CheckConstraint(f"bank_pesewas {AMOUNT}", name="bank_range"),
        CheckConstraint("payments >= 0", name="payments_positive"),
        CheckConstraint("expected_cash_pesewas = opening_float_pesewas + cash_pesewas", name="expected_adds_up"),
        CheckConstraint(
            "cash_shift_id IS NOT NULL OR (opening_float_pesewas = 0 AND cash_pesewas = 0)", name="cash_needs_shift"
        ),
    )

    # Whose money it is.
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    handed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    # The person themselves, or an Owner/Admin when they left without handing over.
    handed_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False
    )
    cash_shift_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("cash_shifts.id", ondelete="RESTRICT"), nullable=True, unique=True
    )
    opening_float_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    cash_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)  # cash kept (after change)
    expected_cash_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    momo_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    bank_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    payments: Mapped[int] = mapped_column(Integer, nullable=False)


class MoneyHandoverPayment(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "money_handover_payments"

    handover_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("money_handovers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, unique=True
    )


class MoneySelfCheck(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "money_self_checks"

    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)


class MoneyCheck(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "money_checks"
    __table_args__ = (
        CheckConstraint("counted_cash_pesewas IS NULL OR counted_cash_pesewas BETWEEN 0 AND 99999999999", name="counted_range"),
        CheckConstraint("(counted_cash_pesewas IS NULL) = (cash_difference_pesewas IS NULL)", name="counted_with_difference"),
        CheckConstraint(f"missing_pesewas {AMOUNT}", name="missing_range"),
        CheckConstraint("note IS NULL OR length(trim(note)) BETWEEN 3 AND 500", name="note_length"),
        CheckConstraint(
            "note IS NOT NULL OR (missing_pesewas = 0 AND coalesce(cash_difference_pesewas, 0) = 0)",
            name="difference_needs_note",
        ),
    )

    handover_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("money_handovers.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    checked_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False
    )
    # Null when the hand-over held no cash shift.
    counted_cash_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    cash_difference_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)  # counted - expected
    missing_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)  # MoMo / bank not found
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class MoneyCheckItem(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "money_check_items"

    check_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("money_checks.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    found: Mapped[bool] = mapped_column(Boolean, nullable=False)
