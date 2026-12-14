"""customers: people who place orders (Phase 5).

Only two details are recorded (owner's decision): full name and phone, both
required.

- ``phone`` is kept exactly as typed, apart from trimming the ends; it is
  never reformatted.
- ``phone_digits`` holds the same number with digits only. It exists for
  searching and for the "same phone number" hint.
- Phone numbers are NOT unique: different customers may share one (for
  example a parent paying for a student).

Customers are archived, never deleted, so their orders keep pointing at a
real row. Names and phone numbers are personal data: they are never written
to log files or audit details (see services/customers.py).
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import ArchivableMixin, TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UUIDType

FULL_NAME_MAX_LENGTH = 100
PHONE_MAX_LENGTH = 30
PHONE_MIN_DIGITS = 9
PHONE_MAX_DIGITS = 15


class Customer(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("length(trim(full_name)) > 0", name="full_name_not_blank"),
        CheckConstraint("length(trim(phone)) > 0", name="phone_not_blank"),
        # Last line of defence; the service validates first with clear messages.
        CheckConstraint(
            "length(phone_digits) BETWEEN 9 AND 15 AND phone_digits NOT GLOB '*[^0-9]*'",
            name="phone_digits_format",
        ),
    )

    full_name: Mapped[str] = mapped_column(String(FULL_NAME_MAX_LENGTH), nullable=False, index=True)
    phone: Mapped[str] = mapped_column(String(PHONE_MAX_LENGTH), nullable=False)
    phone_digits: Mapped[str] = mapped_column(String(PHONE_MAX_DIGITS), nullable=False, index=True)
    created_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
