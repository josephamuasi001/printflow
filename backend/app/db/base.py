"""Declarative base for all PrintFlow models.

The naming convention gives every constraint and index a predictable name.
That matters for SQLite migrations: Alembic changes SQLite tables by rebuilding
them, and it can only recreate (or drop) a constraint reliably if it has a
known name. Without names, SQLite would leave them anonymous.
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Every PrintFlow table inherits from this."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
