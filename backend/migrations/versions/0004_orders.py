"""Orders, order lines, order history and order-number counters.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14

- order_number_sequences  one counter per (year, shop code); the six-digit
                          part of PF-2026-FAYA-000001
- orders                  UUID key plus a unique visible order number;
                          customer optional (walk-in); status workflow;
                          never deleted (cancelled instead)
- order_lines             one line per document or piece of work; removed
                          lines are marked, never deleted
- order_events            order history; UPDATE and DELETE blocked by
                          triggers (append-only)

All foreign keys use ON DELETE RESTRICT.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)  # backend/app/db/types.py UTCDateTime


def upgrade() -> None:
    op.create_table(
        "order_number_sequences",
        sa.Column("year", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("code", sa.String(length=4), nullable=False),
        sa.Column("last_value", sa.Integer(), nullable=False),
        sa.CheckConstraint("code GLOB '[A-Z][A-Z][A-Z][A-Z]'", name=op.f("ck_order_number_sequences_code_format")),
        sa.CheckConstraint(
            "last_value BETWEEN 0 AND 999999", name=op.f("ck_order_number_sequences_last_value_range")
        ),
        sa.CheckConstraint("year BETWEEN 2000 AND 9999", name=op.f("ck_order_number_sequences_year_range")),
        sa.PrimaryKeyConstraint("year", "code", name=op.f("pk_order_number_sequences")),
    )

    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_number", sa.String(length=24), nullable=False),
        sa.Column("number_year", sa.Integer(), nullable=False),
        sa.Column("number_code", sa.String(length=4), nullable=False),
        sa.Column("number_seq", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("walk_in_name", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("status_changed_at", TIMESTAMP, nullable=False),
        sa.Column("is_urgent", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("customer_notes", sa.Text(), nullable=True),
        sa.Column("cancel_reason", sa.String(length=500), nullable=True),
        sa.Column("cancelled_at", TIMESTAMP, nullable=True),
        sa.Column("collected_at", TIMESTAMP, nullable=True),
        sa.Column("created_by_employee_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL) OR "
            "(status <> 'cancelled' AND cancelled_at IS NULL AND cancel_reason IS NULL)",
            name=op.f("ck_orders_cancelled_with_reason"),
        ),
        sa.CheckConstraint(
            "(status = 'collected') = (collected_at IS NOT NULL)", name=op.f("ck_orders_collected_with_time")
        ),
        sa.CheckConstraint("number_code GLOB '[A-Z][A-Z][A-Z][A-Z]'", name=op.f("ck_orders_number_code_format")),
        sa.CheckConstraint(
            "order_number = printf('PF-%d-%s-%06d', number_year, number_code, number_seq)",
            name=op.f("ck_orders_order_number_matches_parts"),
        ),
        sa.CheckConstraint(
            "status IN ('received', 'in_progress', 'ready_for_pickup', 'collected', 'cancelled')",
            name=op.f("ck_orders_status_valid"),
        ),
        sa.CheckConstraint(
            "customer_id IS NULL OR walk_in_name IS NULL", name=op.f("ck_orders_walk_in_name_only_for_walk_ins")
        ),
        sa.CheckConstraint("number_seq BETWEEN 1 AND 999999", name=op.f("ck_orders_number_seq_range")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_orders_version_positive")),
        sa.ForeignKeyConstraint(
            ["created_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_orders_created_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"], ["customers.id"], name=op.f("fk_orders_customer_id_customers"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_orders")),
        sa.UniqueConstraint(
            "number_year", "number_code", "number_seq", name=op.f("uq_orders_number_year_number_code_number_seq")
        ),
        sa.UniqueConstraint("order_number", name=op.f("uq_orders_order_number")),
    )
    op.create_index(op.f("ix_orders_created_by_employee_id"), "orders", ["created_by_employee_id"], unique=False)
    op.create_index(op.f("ix_orders_customer_id"), "orders", ["customer_id"], unique=False)
    op.create_index(op.f("ix_orders_due_date"), "orders", ["due_date"], unique=False)
    op.create_index(op.f("ix_orders_status"), "orders", ["status"], unique=False)

    op.create_table(
        "order_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("copies", sa.Integer(), nullable=False),
        sa.Column("colour_mode", sa.String(length=20), nullable=False),
        sa.Column("notes", sa.String(length=1000), nullable=True),
        sa.Column("removed_at", TIMESTAMP, nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint(
            "colour_mode IN ('black_white', 'colour')", name=op.f("ck_order_lines_colour_mode_valid")
        ),
        sa.CheckConstraint("copies BETWEEN 1 AND 10000", name=op.f("ck_order_lines_copies_range")),
        sa.CheckConstraint(
            "length(trim(description)) > 0", name=op.f("ck_order_lines_description_not_blank")
        ),
        sa.CheckConstraint("line_no >= 1", name=op.f("ck_order_lines_line_no_positive")),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_order_lines_order_id_orders"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_lines")),
        sa.UniqueConstraint("order_id", "line_no", name=op.f("uq_order_lines_order_id_line_no")),
    )

    op.create_table(
        "order_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", TIMESTAMP, nullable=False),
        sa.Column("event_type", sa.String(length=20), nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("details", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "event_type IN ('created', 'edited', 'line_added', 'line_changed', 'line_removed', "
            "'status_changed', 'cancelled')",
            name=op.f("ck_order_events_event_type_valid"),
        ),
        sa.CheckConstraint("details IS NULL OR json_valid(details)", name=op.f("ck_order_events_details_is_json")),
        sa.ForeignKeyConstraint(
            ["employee_id"], ["employees.id"], name=op.f("fk_order_events_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_order_events_order_id_orders"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_events")),
    )
    op.create_index(op.f("ix_order_events_employee_id"), "order_events", ["employee_id"], unique=False)
    op.create_index(op.f("ix_order_events_order_id"), "order_events", ["order_id"], unique=False)

    # Append-only. Not absolute: anyone with direct access to the database
    # file can drop these triggers (see backend/app/models/order_event.py).
    op.execute(
        """
        CREATE TRIGGER trg_order_events_no_update
        BEFORE UPDATE ON order_events
        BEGIN
            SELECT RAISE(ABORT, 'order_events is append-only: history cannot be changed');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_order_events_no_delete
        BEFORE DELETE ON order_events
        BEGIN
            SELECT RAISE(ABORT, 'order_events is append-only: history cannot be deleted');
        END
        """
    )


def downgrade() -> None:
    # Developer tool only (PrintFlow never downgrades at startup). Dropping
    # these tables destroys all orders and their history.
    op.execute("DROP TRIGGER IF EXISTS trg_order_events_no_delete")
    op.execute("DROP TRIGGER IF EXISTS trg_order_events_no_update")
    op.drop_index(op.f("ix_order_events_order_id"), table_name="order_events")
    op.drop_index(op.f("ix_order_events_employee_id"), table_name="order_events")
    op.drop_table("order_events")
    op.drop_table("order_lines")
    op.drop_index(op.f("ix_orders_status"), table_name="orders")
    op.drop_index(op.f("ix_orders_due_date"), table_name="orders")
    op.drop_index(op.f("ix_orders_customer_id"), table_name="orders")
    op.drop_index(op.f("ix_orders_created_by_employee_id"), table_name="orders")
    op.drop_table("orders")
    op.drop_table("order_number_sequences")
