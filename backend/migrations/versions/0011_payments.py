"""Append-only payments and receipts (Phase 9).

Revision ID: 0011
Revises: 0010
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: Union[str, Sequence[str], None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("method", sa.String(length=20), nullable=False),
        sa.Column("received_pesewas", sa.Integer(), nullable=False),
        sa.Column("change_pesewas", sa.Integer(), nullable=False),
        sa.Column("applied_pesewas", sa.Integer(), nullable=False),
        sa.Column("balance_after_pesewas", sa.Integer(), nullable=False),
        sa.Column("receipt_number", sa.String(length=60), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.String(length=26), nullable=False),
        sa.CheckConstraint(
            "method IN ('cash', 'mobile_money', 'bank_transfer')",
            name="ck_payments_method_valid",
        ),
        sa.CheckConstraint(
            "received_pesewas BETWEEN 1 AND 999999999",
            name="ck_payments_received_range",
        ),
        sa.CheckConstraint(
            "change_pesewas BETWEEN 0 AND received_pesewas",
            name="ck_payments_change_range",
        ),
        sa.CheckConstraint(
            "applied_pesewas BETWEEN 1 AND received_pesewas AND "
            "received_pesewas = applied_pesewas + change_pesewas",
            name="ck_payments_amounts_add_up",
        ),
        sa.CheckConstraint(
            "method = 'cash' OR change_pesewas = 0",
            name="ck_payments_change_is_cash_only",
        ),
        sa.CheckConstraint(
            "balance_after_pesewas >= 0",
            name="ck_payments_balance_nonnegative",
        ),
        sa.CheckConstraint(
            "length(receipt_number) BETWEEN 1 AND 60",
            name="ck_payments_receipt_number_length",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name="fk_payments_order_id_orders", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"], ["employees.id"], name="fk_payments_employee_id_employees", ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payments"),
        sa.UniqueConstraint("receipt_number", name="uq_payments_receipt_number"),
        sa.UniqueConstraint("idempotency_key", name="uq_payments_idempotency_key"),
    )
    op.create_index("ix_payments_order_id", "payments", ["order_id"])
    op.create_index("ix_payments_employee_id", "payments", ["employee_id"])
    op.create_index("ix_payments_order_created", "payments", ["order_id", "created_at"])
    op.execute(
        """
        CREATE TRIGGER trg_payments_no_update
        BEFORE UPDATE ON payments
        BEGIN
            SELECT RAISE(ABORT, 'payments are immutable');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_payments_no_delete
        BEFORE DELETE ON payments
        BEGIN
            SELECT RAISE(ABORT, 'payments are permanent history');
        END
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_payments_no_delete")
    op.execute("DROP TRIGGER trg_payments_no_update")
    op.drop_table("payments")
