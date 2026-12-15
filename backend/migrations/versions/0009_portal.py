"""Customer upload portal (Phase 7 M3).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-15

- portal_submissions        one customer request: reference (K7Q-4M2),
                            fingerprint of the customer's private link
                            token, name and phone as typed, status,
                            estimate, review and decision. Never deleted.
- portal_submission_items   one uploaded file of a request, with the
                            customer's choices and its estimate. Can only
                            change (or be removed) while the request is a
                            draft.
- services.portal_visible   the Owner/Admin ticks which services customers
                            may choose (nothing is shown until ticked).
- documents.submission_id   the request a portal document came from; set
                            once, never changed (trigger replaced).

services gets a plain ADD COLUMN. documents is rebuilt (its new foreign key
needs a name) and its two triggers are created again.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: Union[str, Sequence[str], None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)
STATUSES = "'draft', 'submitted', 'under_review', 'accepted', 'rejected', 'expired'"
DOCUMENT_TYPES = "'pdf', 'jpeg', 'png', 'docx', 'xlsx', 'pptx', 'doc', 'xls', 'ppt', 'rtf', 'txt'"
MAX_FILE_BYTES = 100 * 1024 * 1024
HEX64 = "length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*'"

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
                OR NEW.removal_reason IS NOT OLD.removal_reason))
          OR (OLD.prepared_key IS NOT NULL AND (
                NEW.prepared_key IS NOT OLD.prepared_key
                OR NEW.prepared_sha256 IS NOT OLD.prepared_sha256
                OR NEW.prepared_size_bytes IS NOT OLD.prepared_size_bytes)){extra}
        BEGIN
            SELECT RAISE(ABORT, 'a document''s facts cannot change and a removal is final');
        END
"""
_NO_DELETE = """
        CREATE TRIGGER trg_documents_no_delete
        BEFORE DELETE ON documents
        BEGIN
            SELECT RAISE(ABORT, 'documents are removed, never deleted');
        END
"""
_SUBMISSION_FIXED = """
          OR NEW.submission_id IS NOT OLD.submission_id"""


def _fk(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=op.f(f"fk_{table}_{column}_{target}"), ondelete="RESTRICT"
    )


def upgrade() -> None:
    op.create_table(
        "portal_submissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=7), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("customer_name", sa.String(length=100), nullable=False),
        sa.Column("phone", sa.String(length=30), nullable=False),
        sa.Column("phone_digits", sa.String(length=15), nullable=False),
        sa.Column("client_address", sa.String(length=45), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("customer_note", sa.String(length=500), nullable=True),
        sa.Column("expires_at", TIMESTAMP, nullable=False),
        sa.Column("submitted_at", TIMESTAMP, nullable=True),
        sa.Column("price_list_version_id", sa.Uuid(), nullable=True),
        sa.Column("estimate_pesewas", sa.Integer(), nullable=True),
        sa.Column("unpriced_items", sa.Integer(), nullable=True),
        sa.Column("reviewed_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", TIMESTAMP, nullable=True),
        sa.Column("decided_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("decided_at", TIMESTAMP, nullable=True),
        sa.Column("rejection_message", sa.String(length=500), nullable=True),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint(f"status IN ({STATUSES})", name=op.f("ck_portal_submissions_status_valid")),
        sa.CheckConstraint(
            "reference GLOB '[A-Z0-9][A-Z0-9][A-Z0-9]-[A-Z0-9][A-Z0-9][A-Z0-9]'",
            name=op.f("ck_portal_submissions_reference_format"),
        ),
        sa.CheckConstraint(HEX64.format(c="token_hash"), name=op.f("ck_portal_submissions_token_hash_is_hex")),
        sa.CheckConstraint(
            "estimate_pesewas IS NULL OR estimate_pesewas >= 0",
            name=op.f("ck_portal_submissions_estimate_not_negative"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'expired') OR submitted_at IS NOT NULL",
            name=op.f("ck_portal_submissions_submitted_has_time"),
        ),
        sa.CheckConstraint(
            "(status = 'accepted') = (order_id IS NOT NULL)", name=op.f("ck_portal_submissions_accepted_has_order")
        ),
        sa.CheckConstraint(
            "status NOT IN ('accepted', 'rejected') OR (decided_at IS NOT NULL AND decided_by_employee_id IS NOT NULL)",
            name=op.f("ck_portal_submissions_decision_recorded"),
        ),
        sa.CheckConstraint(
            "status <> 'rejected' OR length(trim(rejection_message)) >= 3",
            name=op.f("ck_portal_submissions_rejection_has_message"),
        ),
        _fk("portal_submissions", "price_list_version_id", "price_list_versions"),
        _fk("portal_submissions", "reviewed_by_employee_id", "employees"),
        _fk("portal_submissions", "decided_by_employee_id", "employees"),
        _fk("portal_submissions", "order_id", "orders"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portal_submissions")),
        sa.UniqueConstraint("reference", name=op.f("uq_portal_submissions_reference")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_portal_submissions_token_hash")),
        sa.UniqueConstraint("order_id", name=op.f("uq_portal_submissions_order_id")),
    )
    op.create_index(op.f("ix_portal_submissions_status"), "portal_submissions", ["status"], unique=False)
    op.create_index(op.f("ix_portal_submissions_client_address"), "portal_submissions", ["client_address"], unique=False)
    for column in ("price_list_version_id", "reviewed_by_employee_id", "decided_by_employee_id"):
        op.create_index(op.f(f"ix_portal_submissions_{column}"), "portal_submissions", [column], unique=False)

    op.create_table(
        "portal_submission_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("detected_type", sa.String(length=10), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("analysis", sa.Text(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("service_id", sa.Uuid(), nullable=True),
        sa.Column("copies", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("pricing_inputs", sa.Text(), nullable=True),
        sa.Column("customer_pages", sa.Integer(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("estimate_pesewas", sa.Integer(), nullable=True),
        sa.Column("unpriced_reason", sa.String(length=40), nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint(f"detected_type IN ({DOCUMENT_TYPES})", name=op.f("ck_portal_submission_items_detected_type_valid")),
        sa.CheckConstraint(f"size_bytes BETWEEN 1 AND {MAX_FILE_BYTES}", name=op.f("ck_portal_submission_items_size_range")),
        sa.CheckConstraint(HEX64.format(c="sha256"), name=op.f("ck_portal_submission_items_sha256_is_hex")),
        sa.CheckConstraint(
            "length(trim(original_name)) >= 1", name=op.f("ck_portal_submission_items_original_name_given")
        ),
        sa.CheckConstraint("copies BETWEEN 1 AND 10000", name=op.f("ck_portal_submission_items_copies_range")),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count >= 1", name=op.f("ck_portal_submission_items_page_count_positive")
        ),
        sa.CheckConstraint(
            "customer_pages IS NULL OR customer_pages BETWEEN 1 AND 10000",
            name=op.f("ck_portal_submission_items_customer_pages_range"),
        ),
        sa.CheckConstraint(
            "estimate_pesewas IS NULL OR estimate_pesewas >= 0",
            name=op.f("ck_portal_submission_items_estimate_not_negative"),
        ),
        sa.CheckConstraint("analysis IS NULL OR json_valid(analysis)", name=op.f("ck_portal_submission_items_analysis_is_json")),
        sa.CheckConstraint(
            "pricing_inputs IS NULL OR json_valid(pricing_inputs)",
            name=op.f("ck_portal_submission_items_pricing_inputs_is_json"),
        ),
        _fk("portal_submission_items", "submission_id", "portal_submissions"),
        _fk("portal_submission_items", "document_id", "documents"),
        _fk("portal_submission_items", "service_id", "services"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portal_submission_items")),
        sa.UniqueConstraint("document_id", name=op.f("uq_portal_submission_items_document_id")),
    )
    op.create_index(
        op.f("ix_portal_submission_items_submission_id"), "portal_submission_items", ["submission_id"], unique=False
    )
    op.create_index(
        op.f("ix_portal_submission_items_service_id"), "portal_submission_items", ["service_id"], unique=False
    )

    op.add_column(
        "services", sa.Column("portal_visible", sa.Boolean(), server_default=sa.text("0"), nullable=False)
    )
    # documents is rebuilt (batch mode) so the new foreign key gets its
    # name like every other; a rebuild drops the table's triggers, so both
    # are created again straight after (the migration checks them).
    op.execute("DROP TRIGGER trg_documents_facts_fixed")
    op.execute("DROP TRIGGER trg_documents_no_delete")
    with op.batch_alter_table("documents", recreate="always") as batch:
        batch.add_column(sa.Column("submission_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_documents_submission_id_portal_submissions"),
            "portal_submissions",
            ["submission_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_index(op.f("ix_documents_submission_id"), ["submission_id"], unique=False)
    op.execute(_NO_DELETE)
    op.execute(_FACTS.format(extra=_SUBMISSION_FIXED))

    # Not absolute protection (see backend/app/models/portal.py); startup
    # and every migration check that they exist.
    op.execute(
        """
        CREATE TRIGGER trg_portal_submissions_no_delete
        BEFORE DELETE ON portal_submissions
        BEGIN
            SELECT RAISE(ABORT, 'portal requests are never deleted');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_portal_submissions_fixed
        BEFORE UPDATE ON portal_submissions
        WHEN NEW.id IS NOT OLD.id
          OR NEW.reference IS NOT OLD.reference
          OR NEW.token_hash IS NOT OLD.token_hash
          OR NEW.created_at IS NOT OLD.created_at
          OR (OLD.status <> 'draft' AND (
                NEW.customer_name IS NOT OLD.customer_name
                OR NEW.phone IS NOT OLD.phone
                OR NEW.customer_note IS NOT OLD.customer_note
                OR NEW.submitted_at IS NOT OLD.submitted_at
                OR NEW.estimate_pesewas IS NOT OLD.estimate_pesewas
                OR NEW.price_list_version_id IS NOT OLD.price_list_version_id))
          OR (OLD.status IN ('accepted', 'rejected', 'expired') AND (
                NEW.status IS NOT OLD.status
                OR NEW.order_id IS NOT OLD.order_id
                OR NEW.decided_at IS NOT OLD.decided_at
                OR NEW.decided_by_employee_id IS NOT OLD.decided_by_employee_id
                OR NEW.rejection_message IS NOT OLD.rejection_message))
        BEGIN
            SELECT RAISE(ABORT, 'a submitted portal request cannot change and a decision is final');
        END
        """
    )
    # A file can change or be taken out only while its request is a draft.
    op.execute(
        """
        CREATE TRIGGER trg_portal_items_draft_only_update
        BEFORE UPDATE ON portal_submission_items
        WHEN (SELECT status FROM portal_submissions WHERE id = OLD.submission_id) <> 'draft'
        BEGIN
            SELECT RAISE(ABORT, 'the files of a submitted portal request cannot change');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_portal_items_draft_only_delete
        BEFORE DELETE ON portal_submission_items
        WHEN (SELECT status FROM portal_submissions WHERE id = OLD.submission_id) <> 'draft'
        BEGIN
            SELECT RAISE(ABORT, 'the files of a submitted portal request cannot be removed');
        END
        """
    )


def downgrade() -> None:
    # Developer tool only. Refuses once any portal request exists.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM portal_submissions")).scalar():
        raise RuntimeError("portal requests exist; refusing to drop them")
    # Rebuild documents without the column, then restore the 0008 triggers.
    op.execute("DROP TRIGGER trg_documents_facts_fixed")
    op.execute("DROP TRIGGER trg_documents_no_delete")
    with op.batch_alter_table("documents", recreate="always") as batch:
        batch.drop_index(op.f("ix_documents_submission_id"))
        batch.drop_column("submission_id")
    op.execute(_NO_DELETE)
    op.execute(_FACTS.format(extra=""))
    op.drop_column("services", "portal_visible")
    op.drop_table("portal_submission_items")
    op.drop_table("portal_submissions")
