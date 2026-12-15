"""Document preparation: prepared PDFs and previews (Phase 7 M2).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-15

- documents   new, all empty for existing rows: prepared_key, prepared_sha256,
              prepared_size_bytes, prepared_at, preview_pages,
              preparation_error. Added with ADD COLUMN (no table rebuild).
- trg_documents_facts_fixed is replaced by a version that also fixes a
  prepared PDF once recorded (its key, fingerprint and size never change).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: Union[str, Sequence[str], None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)

_FACTS = """
        CREATE TRIGGER trg_documents_facts_fixed
        BEFORE UPDATE ON documents
        WHEN NEW.id IS NOT OLD.id
          OR NEW.source IS NOT OLD.source
          OR NEW.original_name IS NOT OLD.original_name
          OR NEW.detected_type IS NOT OLD.detected_type
          OR NEW.size_bytes IS NOT OLD.size_bytes
          OR NEW.sha256 IS NOT OLD.sha256
          OR NEW.storage_key IS NOT OLD.storage_key
          OR NEW.uploaded_by_employee_id IS NOT OLD.uploaded_by_employee_id
          OR NEW.created_at IS NOT OLD.created_at
          OR (OLD.order_id IS NOT NULL AND NEW.order_id IS NOT OLD.order_id)
          OR (OLD.removed_at IS NOT NULL AND (
                NEW.removed_at IS NOT OLD.removed_at
                OR NEW.removed_by_employee_id IS NOT OLD.removed_by_employee_id
                OR NEW.removal_reason IS NOT OLD.removal_reason)){extra}
        BEGIN
            SELECT RAISE(ABORT, 'a document''s facts cannot change and a removal is final');
        END
"""
_PREPARED_FIXED = """
          OR (OLD.prepared_key IS NOT NULL AND (
                NEW.prepared_key IS NOT OLD.prepared_key
                OR NEW.prepared_sha256 IS NOT OLD.prepared_sha256
                OR NEW.prepared_size_bytes IS NOT OLD.prepared_size_bytes))"""

COLUMNS = (
    ("prepared_key", sa.String(length=80)),
    ("prepared_sha256", sa.String(length=64)),
    ("prepared_size_bytes", sa.Integer()),
    ("prepared_at", TIMESTAMP),
    ("preview_pages", sa.Integer()),
    ("preparation_error", sa.String(length=40)),
)


def upgrade() -> None:
    for name, kind in COLUMNS:
        op.add_column("documents", sa.Column(name, kind, nullable=True))
    op.execute("DROP TRIGGER trg_documents_facts_fixed")
    op.execute(_FACTS.format(extra=_PREPARED_FIXED))


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_documents_facts_fixed")
    op.execute(_FACTS.format(extra=""))
    for name, _kind in reversed(COLUMNS):
        op.drop_column("documents", name)
