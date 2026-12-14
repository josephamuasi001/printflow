"""Customers.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14

- customers   full name and phone (both required). The phone is stored as
              typed (trimmed) plus a digits-only copy for searching. Phone
              numbers are deliberately NOT unique. Archived, never deleted.

created_by_employee_id uses ON DELETE RESTRICT like every other foreign key.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)  # backend/app/db/types.py UTCDateTime


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.String(length=100), nullable=False),
        sa.Column("phone", sa.String(length=30), nullable=False),
        sa.Column("phone_digits", sa.String(length=15), nullable=False),
        sa.Column("created_by_employee_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.Column("archived_at", TIMESTAMP, nullable=True),
        sa.CheckConstraint("length(trim(full_name)) > 0", name=op.f("ck_customers_full_name_not_blank")),
        sa.CheckConstraint("length(trim(phone)) > 0", name=op.f("ck_customers_phone_not_blank")),
        sa.CheckConstraint(
            "length(phone_digits) BETWEEN 9 AND 15 AND phone_digits NOT GLOB '*[^0-9]*'",
            name=op.f("ck_customers_phone_digits_format"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_customers_created_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
    )
    op.create_index(op.f("ix_customers_full_name"), "customers", ["full_name"], unique=False)
    op.create_index(op.f("ix_customers_phone_digits"), "customers", ["phone_digits"], unique=False)
    op.create_index(
        op.f("ix_customers_created_by_employee_id"), "customers", ["created_by_employee_id"], unique=False
    )


def downgrade() -> None:
    # Developer tool only (PrintFlow never downgrades at startup). Dropping the
    # table destroys all customer records.
    op.drop_index(op.f("ix_customers_created_by_employee_id"), table_name="customers")
    op.drop_index(op.f("ix_customers_phone_digits"), table_name="customers")
    op.drop_index(op.f("ix_customers_full_name"), table_name="customers")
    op.drop_table("customers")
