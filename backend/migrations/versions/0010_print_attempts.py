"""Print attempt history and outcome tracking (Phase 8).

Revision ID: 0010
Revises: 0009
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: Union[str, Sequence[str], None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Existing PDFs previously used the original as their print file. Queue
    # them for a separately fingerprinted prepared copy before Phase 8 allows
    # printing.
    op.execute(
        "UPDATE documents SET preview_pages = NULL, preparation_error = NULL "
        "WHERE detected_type = 'pdf' AND prepared_key IS NULL AND removed_at IS NULL"
    )
    op.create_table(
        "print_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.String(length=26), nullable=False),
        sa.Column("updated_at", sa.String(length=26), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("outcome", sa.String(length=12), nullable=False),
        sa.Column("printer_name", sa.String(length=200), nullable=True),
        sa.Column("submitted_at", sa.String(length=26), nullable=True),
        sa.Column("confirmed_at", sa.String(length=26), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.CheckConstraint(
            "outcome IN ('pending', 'submitted', 'printed', 'cancelled', 'failed')",
            name="ck_print_attempts_outcome_valid",
        ),
        sa.CheckConstraint(
            "printer_name IS NULL OR length(printer_name) <= 200",
            name="ck_print_attempts_printer_name_length",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR length(trim(reason)) BETWEEN 3 AND 500",
            name="ck_print_attempts_reason_length",
        ),
        sa.CheckConstraint(
            "(outcome <> 'pending' OR submitted_at IS NULL) AND "
            "(outcome NOT IN ('submitted', 'printed') OR submitted_at IS NOT NULL)",
            name="ck_print_attempts_submission_matches_outcome",
        ),
        sa.CheckConstraint(
            "outcome <> 'failed' OR reason IS NOT NULL",
            name="ck_print_attempts_failed_has_reason",
        ),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], name="fk_print_attempts_document_id_documents", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], name="fk_print_attempts_order_id_orders", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"], name="fk_print_attempts_employee_id_employees", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_print_attempts"),
    )
    op.create_index("ix_print_attempts_document_id", "print_attempts", ["document_id"])
    op.create_index("ix_print_attempts_order_id", "print_attempts", ["order_id"])
    op.create_index("ix_print_attempts_employee_id", "print_attempts", ["employee_id"])
    op.create_index("ix_print_attempts_document_created", "print_attempts", ["document_id", "created_at"])
    op.execute(
        """
        CREATE TRIGGER trg_print_attempts_no_delete
        BEFORE DELETE ON print_attempts
        BEGIN
            SELECT RAISE(ABORT, 'print attempts are permanent history');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_print_attempts_state
        BEFORE UPDATE ON print_attempts
        WHEN NEW.id IS NOT OLD.id
          OR NEW.document_id IS NOT OLD.document_id
          OR NEW.order_id IS NOT OLD.order_id
          OR NEW.employee_id IS NOT OLD.employee_id
          OR NEW.created_at IS NOT OLD.created_at
          OR OLD.outcome IN ('printed', 'cancelled', 'failed')
          OR (OLD.outcome = 'pending' AND NEW.outcome NOT IN ('submitted', 'cancelled', 'failed'))
          OR (OLD.outcome = 'submitted' AND NEW.outcome NOT IN ('printed', 'cancelled', 'failed'))
          OR (OLD.outcome = NEW.outcome)
        BEGIN
            SELECT RAISE(ABORT, 'print attempt identity and final outcome cannot change');
        END
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_print_attempts_state")
    op.execute("DROP TRIGGER trg_print_attempts_no_delete")
    op.drop_table("print_attempts")
