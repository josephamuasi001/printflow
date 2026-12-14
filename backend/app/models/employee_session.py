"""employee_sessions: one row per sign-in.

The session token itself is never stored, only its SHA-256 (``token_hash``).
A plain hash is enough here, unlike passwords: the token is 32 random bytes,
so there is nothing to guess. Anyone reading the database cannot turn a hash
back into a usable token.

A session ends when ``revoked_at`` is set (logout, timeout, password change or
reset, deactivation) or when ``expires_at`` passes. ``expires_at`` is fixed
when the session is created and is never moved later.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

REVOKE_REASONS = ("logout", "idle_timeout", "expired", "password_changed", "password_reset", "deactivated")


class EmployeeSession(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "employee_sessions"
    __table_args__ = (
        CheckConstraint(
            "revoke_reason IS NULL OR revoke_reason IN "
            "('logout', 'idle_timeout', 'expired', 'password_changed', 'password_reset', 'deactivated')",
            name="revoke_reason_valid",
        ),
        CheckConstraint("(revoked_at IS NULL) = (revoke_reason IS NULL)", name="revoked_with_reason"),
        CheckConstraint("length(token_hash) = 64", name="token_hash_length"),
    )

    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
