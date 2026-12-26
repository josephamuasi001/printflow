"""Immutable payment records and printable receipt identifiers (Phase 9)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db import clock
from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

PAYMENT_METHODS = ("cash", "mobile_money", "bank_transfer")
PAYMENT_TRIGGERS: frozenset[str] = frozenset(
    # trg_payments_not_on_deleted_order: migration 0015 (C2).
    # trg_payments_record_needs: migration 0018 (T4).
    # trg_payments_not_into_handed_over_shift: migration 0021 (admin money check).
    {
        "trg_payments_no_update",
        "trg_payments_no_delete",
        "trg_payments_not_on_deleted_order",
        "trg_payments_record_needs",
        "trg_payments_not_into_handed_over_shift",
    }
)


def _now() -> datetime:
    return clock.utc_now()


class Payment(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("method IN ('cash', 'mobile_money', 'bank_transfer')", name="method_valid"),
        CheckConstraint("received_pesewas BETWEEN 1 AND 999999999", name="received_range"),
        CheckConstraint("change_pesewas BETWEEN 0 AND received_pesewas", name="change_range"),
        CheckConstraint(
            "applied_pesewas BETWEEN 1 AND received_pesewas AND "
            "received_pesewas = applied_pesewas + change_pesewas",
            name="amounts_add_up",
        ),
        CheckConstraint("method = 'cash' OR change_pesewas = 0", name="change_is_cash_only"),
        CheckConstraint("balance_after_pesewas >= 0", name="balance_nonnegative"),
        CheckConstraint("length(receipt_number) BETWEEN 1 AND 60", name="receipt_number_length"),
        UniqueConstraint("receipt_number"),
        UniqueConstraint("idempotency_key"),
        Index("ix_payments_order_created", "order_id", "created_at"),
        CheckConstraint(
            "transaction_id IS NULL OR (length(transaction_id) BETWEEN 4 AND 40 AND method <> 'cash')",
            name="transaction_id_valid",
        ),
        Index(
            "ux_payments_transaction_id",
            "method",
            "transaction_id",
            unique=True,
            sqlite_where=text("transaction_id IS NOT NULL"),
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    method: Mapped[str] = mapped_column(String(20), nullable=False)
    received_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    change_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False, default=0)
    applied_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    balance_after_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    receipt_number: Mapped[str] = mapped_column(String(60), nullable=False)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_now)
    # T4 (migration 0018; NULL on payments before 0.7.0). Mobile Money: the
    # transaction ID from the MoMo message, never used twice. Cash: the
    # open shift of the person who took it.
    transaction_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # No foreign key (added in place, migration 0018): trg_payments_record_needs
    # checks the shift exists, is this person's, and is open.
    cash_shift_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType, nullable=True, index=True)
