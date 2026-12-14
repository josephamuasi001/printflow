"""employees: people who sign in to PrintFlow.

Deactivating an employee archives the row (``archived_at``); rows are never
deleted, so audit entries and (later) orders keep pointing at a real person.
A username stays reserved after deactivation, so old records are never
confused with a new person who reuses the name.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import ArchivableMixin, TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 32
FULL_NAME_MAX_LENGTH = 100

# Kept in step with backend/app/auth/roles.py (a test checks this).
ROLE_VALUES = ("admin", "cashier", "operator")


class Employee(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
    __tablename__ = "employees"
    __table_args__ = (
        # Usernames: lowercase a-z, 0-9, ".", "_", "-"; 3-32 characters.
        CheckConstraint(
            "username = lower(username) AND length(username) BETWEEN 3 AND 32 "
            "AND username NOT GLOB '*[^a-z0-9._-]*'",
            name="username_format",
        ),
        CheckConstraint("length(trim(full_name)) > 0", name="full_name_not_blank"),
        CheckConstraint("role IN ('admin', 'cashier', 'operator')", name="role_valid"),
        CheckConstraint("failed_login_count >= 0", name="failed_login_count_not_negative"),
    )

    username: Mapped[str] = mapped_column(String(USERNAME_MAX_LENGTH), nullable=False, unique=True)
    full_name: Mapped[str] = mapped_column(String(FULL_NAME_MAX_LENGTH), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    password_changed_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    failed_login_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    def is_locked(self, now: datetime) -> bool:
        return self.locked_until is not None and now < self.locked_until
