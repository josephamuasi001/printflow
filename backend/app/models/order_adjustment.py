"""order_adjustments: discounts and surcharges on an order (Phase 6).

Owner's decisions:

- Every adjustment has a reason (3-500 characters) and records who made it.
- Cashiers may give PERCENTAGE discounts only, up to the configurable limit
  (10 % by default, services/pricing/settings.py). Fixed-amount discounts,
  surcharges and anything above the limit need an Owner/Admin (permission
  ``orders.adjust_unlimited``): either the Owner/Admin makes it while signed
  in, or they approve the cashier's request by entering their own username
  and password (``approved_by_employee_id``). Voiding a surcharge lowers the
  price, so it needs the same (``void_approved_by_employee_id``).
- A wrong adjustment is VOIDED (with who, when and why), never edited or
  deleted, so the history of every price stays explainable.

Kinds:

- ``percent_discount``  ``basis_points`` (1000 == 10 %) of the order's
                        subtotal; the amount follows the subtotal if lines change.
- ``amount_discount``   ``amount_pesewas`` off the order.
- ``surcharge``         ``amount_pesewas`` added to the order.

Two triggers (migration 0006) refuse DELETE and any UPDATE except voiding an
active adjustment once. As with the audit log, triggers are not absolute
protection: someone with direct access to the database file can drop them.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db import clock
from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

ORDER_ADJUSTMENT_TRIGGERS: frozenset[str] = frozenset(
    {"trg_order_adjustments_no_delete", "trg_order_adjustments_void_only"}
)

PERCENT_DISCOUNT = "percent_discount"
AMOUNT_DISCOUNT = "amount_discount"
SURCHARGE = "surcharge"
ADJUSTMENT_KINDS = (PERCENT_DISCOUNT, AMOUNT_DISCOUNT, SURCHARGE)
KIND_LABELS = {PERCENT_DISCOUNT: "Discount", AMOUNT_DISCOUNT: "Discount", SURCHARGE: "Surcharge"}

REASON_MIN_LENGTH = 3
REASON_MAX_LENGTH = 500


def _now() -> datetime:
    return clock.utc_now()


class OrderAdjustment(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "order_adjustments"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('percent_discount', 'amount_discount', 'surcharge')", name="kind_valid"
        ),
        CheckConstraint(
            "(kind = 'percent_discount' AND basis_points BETWEEN 1 AND 10000 AND amount_pesewas IS NULL) OR "
            "(kind <> 'percent_discount' AND basis_points IS NULL AND amount_pesewas BETWEEN 1 AND 999999999)",
            name="value_matches_kind",
        ),
        CheckConstraint("length(trim(reason)) >= 3", name="reason_given"),
        CheckConstraint(
            "(voided_at IS NULL AND voided_by_employee_id IS NULL AND void_reason IS NULL) OR "
            "(voided_at IS NOT NULL AND voided_by_employee_id IS NOT NULL AND length(trim(void_reason)) >= 3)",
            name="void_fields_together",
        ),
        CheckConstraint(
            "void_approved_by_employee_id IS NULL OR voided_at IS NOT NULL", name="void_approval_with_void"
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    basis_points: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_pesewas: Mapped[int | None] = mapped_column(Pesewas, nullable=True)
    reason: Mapped[str] = mapped_column(String(REASON_MAX_LENGTH), nullable=False)
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # The Owner/Admin who approved it with their own sign-in, when the
    # employee making it was not allowed to on their own (above the cashier
    # limit, a fixed amount or a surcharge).
    approved_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_now)
    voided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    voided_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    void_reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH), nullable=True)
    # Owner/Admin approval of the void (voiding a surcharge lowers the price).
    void_approved_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )

    @property
    def is_active(self) -> bool:
        return self.voided_at is None
