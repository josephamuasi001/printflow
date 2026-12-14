"""Create app_metadata with protected installation identity rows.

Revision ID: 0001
Revises:
Create Date: 2026-12-14

app_metadata is a small key/value table for facts about this installation.
Two keys are written once and can never change or be deleted; SQLite
triggers enforce that, so not even a bug in application code can alter them:

- installation_id      UUIDv7 identifying this PrintFlow installation
- database_created_at  when this database was first initialised (UTC)
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PROTECTED_KEYS = "('installation_id', 'database_created_at')"


def upgrade() -> None:
    op.create_table(
        "app_metadata",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.String(length=26), nullable=False),
        sa.Column("updated_at", sa.String(length=26), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_app_metadata")),
    )
    op.execute(
        f"""
        CREATE TRIGGER trg_app_metadata_protect_update
        BEFORE UPDATE ON app_metadata
        WHEN OLD.key IN {PROTECTED_KEYS}
        BEGIN
            SELECT RAISE(ABORT, 'app_metadata: installation identity rows cannot be changed');
        END
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER trg_app_metadata_protect_delete
        BEFORE DELETE ON app_metadata
        WHEN OLD.key IN {PROTECTED_KEYS}
        BEGIN
            SELECT RAISE(ABORT, 'app_metadata: installation identity rows cannot be deleted');
        END
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_app_metadata_protect_delete")
    op.execute("DROP TRIGGER IF EXISTS trg_app_metadata_protect_update")
    op.drop_table("app_metadata")
