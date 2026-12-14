"""Reusable column sets for PrintFlow tables.

A model opts in by inheriting, e.g.::

    class Customer(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
        __tablename__ = "customers"
        ...
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ColumnElement
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db import clock
from backend.app.db.types import UTCDateTime, UUIDType, new_id


def _now() -> datetime:
    # Looked up on every call (not bound at import time) so tests that replace
    # clock.utc_now also control model defaults.
    return clock.utc_now()


class UUIDPrimaryKeyMixin:
    """``id``: a UUIDv7 generated in Python when the row is created."""

    id: Mapped[uuid.UUID] = mapped_column(UUIDType, primary_key=True, default=new_id)


class TimestampMixin:
    """``created_at`` and ``updated_at`` in UTC, maintained automatically.

    ``updated_at`` is refreshed by SQLAlchemy on every ORM update and every
    ``update()`` statement. Raw SQL bypasses it, so business tables must not be
    changed with raw SQL; a data migration must set ``updated_at`` itself.
    """

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=_now, onupdate=_now)


class ArchivableMixin:
    """Archive instead of delete.

    ``archived_at`` is NULL while the record is active. Archived records stay
    in the database so old orders and payments still point at real rows.
    Queries choose explicitly whether to include them, e.g.::

        select(Customer).where(Customer.active())
    """

    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, default=None)

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    def archive(self) -> None:
        """Mark as archived. Archiving twice keeps the original time."""
        if self.archived_at is None:
            self.archived_at = clock.utc_now()

    def unarchive(self) -> None:
        self.archived_at = None

    @classmethod
    def active(cls) -> ColumnElement[bool]:
        """SQL condition selecting only records that are not archived."""
        return cls.archived_at.is_(None)  # type: ignore[attr-defined, no-any-return]
