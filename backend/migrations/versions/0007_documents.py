"""Documents: uploaded files and their checked facts (Phase 7 M1).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15

- documents   one row per uploaded file: detected type, size, SHA-256
              fingerprint, storage place, status, page count and analysis.
              Removed (who, when, why), never deleted; two triggers.

A new table only: no existing table is rebuilt or changed, and no data is
copied or invented. The customer upload portal's tables arrive with
Phase 7 M3, once the owner has decided the portal's open questions.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: Union[str, Sequence[str], None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)  # backend/app/db/types.py UTCDateTime

DOCUMENT_TYPES = "'pdf', 'jpeg', 'png', 'docx', 'xlsx', 'pptx', 'doc', 'xls', 'ppt', 'rtf', 'txt'"
DOCUMENT_STATUSES = "'ready', 'pending_conversion', 'needs_preparation', 'conversion_failed'"
MAX_FILE_BYTES = 100 * 1024 * 1024


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("detected_type", sa.String(length=10), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("analysis", sa.Text(), nullable=True),
        sa.Column("uploaded_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("removed_at", TIMESTAMP, nullable=True),
        sa.Column("removed_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("removal_reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint(f"detected_type IN ({DOCUMENT_TYPES})", name=op.f("ck_documents_detected_type_valid")),
        sa.CheckConstraint(f"status IN ({DOCUMENT_STATUSES})", name=op.f("ck_documents_status_valid")),
        sa.CheckConstraint("source IN ('staff', 'portal')", name=op.f("ck_documents_source_valid")),
        sa.CheckConstraint(
            "source <> 'staff' OR (order_id IS NOT NULL AND uploaded_by_employee_id IS NOT NULL)",
            name=op.f("ck_documents_staff_upload_has_order_and_employee"),
        ),
        sa.CheckConstraint(f"size_bytes BETWEEN 1 AND {MAX_FILE_BYTES}", name=op.f("ck_documents_size_range")),
        sa.CheckConstraint(
            "length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'", name=op.f("ck_documents_sha256_is_hex")
        ),
        sa.CheckConstraint(
            "length(trim(original_name)) >= 1 AND length(original_name) <= 255",
            name=op.f("ck_documents_original_name_given"),
        ),
        sa.CheckConstraint("page_count IS NULL OR page_count >= 1", name=op.f("ck_documents_page_count_positive")),
        sa.CheckConstraint("analysis IS NULL OR json_valid(analysis)", name=op.f("ck_documents_analysis_is_json")),
        sa.CheckConstraint(
            "(removed_at IS NULL AND removed_by_employee_id IS NULL AND removal_reason IS NULL) OR "
            "(removed_at IS NOT NULL AND removed_by_employee_id IS NOT NULL AND length(trim(removal_reason)) >= 3)",
            name=op.f("ck_documents_removal_fields_together"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_documents_order_id_orders"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_documents_uploaded_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["removed_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_documents_removed_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_documents_storage_key")),
    )
    op.create_index(op.f("ix_documents_order_id"), "documents", ["order_id"], unique=False)
    op.create_index(
        op.f("ix_documents_uploaded_by_employee_id"), "documents", ["uploaded_by_employee_id"], unique=False
    )
    op.create_index(op.f("ix_documents_removed_by_employee_id"), "documents", ["removed_by_employee_id"], unique=False)

    # Not absolute: anyone with direct access to the database file can drop
    # these (see backend/app/models/document.py). Startup and every
    # migration check that they exist.
    op.execute(
        """
        CREATE TRIGGER trg_documents_no_delete
        BEFORE DELETE ON documents
        BEGIN
            SELECT RAISE(ABORT, 'documents are removed, never deleted');
        END
        """
    )
    # What the file IS never changes. A portal document may be attached to
    # an order once (order_id empty -> set); a removal is final.
    op.execute(
        """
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
                OR NEW.removal_reason IS NOT OLD.removal_reason))
        BEGIN
            SELECT RAISE(ABORT, 'a document''s facts cannot change and a removal is final');
        END
        """
    )


def downgrade() -> None:
    # Developer tool only (PrintFlow never downgrades at startup). Refuses
    # while any document exists: dropping the rows would orphan the files on
    # disk and lose their fingerprints.
    bind = op.get_bind()
    count = bind.exec_driver_sql("SELECT count(*) FROM documents").scalar_one()
    if count:
        raise RuntimeError(f"{count} document(s) exist; cannot downgrade to 0006")
    op.execute("DROP TRIGGER IF EXISTS trg_documents_facts_fixed")
    op.execute("DROP TRIGGER IF EXISTS trg_documents_no_delete")
    op.drop_index(op.f("ix_documents_removed_by_employee_id"), table_name="documents")
    op.drop_index(op.f("ix_documents_uploaded_by_employee_id"), table_name="documents")
    op.drop_index(op.f("ix_documents_order_id"), table_name="documents")
    op.drop_table("documents")
