"""Database models.

Every model module must be imported here so that its table is registered on
Base.metadata. Alembic compares that metadata with the migrations
(``alembic check``) to catch models and migrations drifting apart.
"""

from backend.app.models.app_metadata import AppMetadata

__all__ = ["AppMetadata"]
