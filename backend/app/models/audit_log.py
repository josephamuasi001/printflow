"""audit_log: an append-only record of security-relevant actions.

Rows are written by backend/app/services/audit.py inside the same
transaction as the action they describe, so an action and its audit entry
are saved together or not at all.

Append-only: SQLite triggers (created by migration 0002) abort any UPDATE or
DELETE on this table, so application code, including a future bug, cannot
change history. This is NOT absolute protection: anyone who can open the
database file directly (for example with a SQLite tool, as the Windows user
who owns the file) can drop the triggers and edit rows. The audit log
protects against mistakes and ordinary misuse of the app, not against
someone with full access to the computer's files.

Unlike other tables there is no updated_at or archived_at: rows never change.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db import clock
from backend.app.db.base import Base
from backend.app.db.mixins import UUIDPrimaryKeyMixin
from backend.app.db.types import UTCDateTime, UUIDType

# Created by migration 0002; startup and every migration check they exist.
AUDIT_LOG_TRIGGERS: frozenset[str] = frozenset({"trg_audit_log_no_update", "trg_audit_log_no_delete"})

OUTCOMES = ("success", "failure", "denied")


def _now() -> datetime:
    return clock.utc_now()


class AuditLog(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        CheckConstraint("outcome IN ('success', 'failure', 'denied')", name="outcome_valid"),
        CheckConstraint("length(action) > 0", name="action_not_blank"),
        CheckConstraint("details IS NULL OR json_valid(details)", name="details_is_json"),
    )

    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_now, index=True)
    actor_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
