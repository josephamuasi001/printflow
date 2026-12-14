"""app_metadata: facts about this PrintFlow installation.

The table and its protection triggers are created by migration 0001. The
installation_id and database_created_at rows are written once by
backend/app/db/startup.py and can never be changed or deleted (enforced by
SQLite triggers).
"""

from __future__ import annotations

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin

INSTALLATION_ID_KEY = "installation_id"
DATABASE_CREATED_AT_KEY = "database_created_at"

# Created by migration 0001; startup checks they still exist.
PROTECTION_TRIGGERS: frozenset[str] = frozenset(
    {"trg_app_metadata_protect_update", "trg_app_metadata_protect_delete"}
)


class AppMetadata(TimestampMixin, Base):
    __tablename__ = "app_metadata"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
