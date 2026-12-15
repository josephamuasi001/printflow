"""Prices on orders: priced lines, order totals and adjustments.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15

- order_lines        rebuilt (batch mode; the table has no triggers):
                     colour_mode becomes optional (binding or typing have no
                     colour) but stays required while a line is unpriced;
                     new price snapshot columns, all empty for existing lines
                     (owner's decision: orders from before Phase 6 stay
                     unpriced until a cashier prices an open one)
- orders             rebuilt: subtotal, adjustments, tax and total in pesewas,
                     all empty for existing orders; a CHECK keeps
                     total = subtotal + adjustments + tax
- order_adjustments  discounts and surcharges; voided, never changed or
                     deleted (two triggers)

Existing rows are copied unchanged; no prices are invented. order_events
(append-only, protected) is NOT rebuilt.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: Union[str, Sequence[str], None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)  # backend/app/db/types.py UTCDateTime
PESEWAS = sa.Integer()  # backend/app/db/types.py Pesewas

LINE_PRICE_FIELDS = (
    "(service_id IS NULL AND price_list_version_id IS NULL AND pricing_inputs IS NULL "
    "AND price_breakdown IS NULL AND subtotal_pesewas IS NULL AND priced_at IS NULL) OR "
    "(service_id IS NOT NULL AND price_list_version_id IS NOT NULL AND pricing_inputs IS NOT NULL "
    "AND price_breakdown IS NOT NULL AND subtotal_pesewas IS NOT NULL AND priced_at IS NOT NULL)"
)
ORDER_TOTALS = (
    "(subtotal_pesewas IS NULL AND adjustments_pesewas IS NULL AND tax_pesewas IS NULL "
    "AND total_pesewas IS NULL) OR "
    "(subtotal_pesewas >= 0 AND tax_pesewas >= 0 AND adjustments_pesewas IS NOT NULL AND total_pesewas >= 0 "
    "AND total_pesewas = subtotal_pesewas + adjustments_pesewas + tax_pesewas)"
)


def upgrade() -> None:
    with op.batch_alter_table("order_lines", recreate="always") as batch:
        batch.add_column(sa.Column("service_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("price_list_version_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("pricing_inputs", sa.Text(), nullable=True))
        batch.add_column(sa.Column("price_breakdown", sa.Text(), nullable=True))
        batch.add_column(sa.Column("subtotal_pesewas", PESEWAS, nullable=True))
        batch.add_column(sa.Column("priced_at", TIMESTAMP, nullable=True))
        batch.alter_column("colour_mode", existing_type=sa.String(length=20), nullable=True)
        batch.drop_constraint(op.f("ck_order_lines_colour_mode_valid"), type_="check")
        batch.create_check_constraint(
            op.f("ck_order_lines_colour_mode_valid"), "colour_mode IS NULL OR colour_mode IN ('black_white', 'colour')"
        )
        batch.create_check_constraint(
            op.f("ck_order_lines_colour_mode_when_unpriced"), "service_id IS NOT NULL OR colour_mode IS NOT NULL"
        )
        batch.create_check_constraint(op.f("ck_order_lines_price_fields_together"), LINE_PRICE_FIELDS)
        batch.create_check_constraint(
            op.f("ck_order_lines_pricing_inputs_is_json"), "pricing_inputs IS NULL OR json_valid(pricing_inputs)"
        )
        batch.create_check_constraint(
            op.f("ck_order_lines_price_breakdown_is_json"), "price_breakdown IS NULL OR json_valid(price_breakdown)"
        )
        batch.create_check_constraint(
            op.f("ck_order_lines_subtotal_range"),
            "subtotal_pesewas IS NULL OR subtotal_pesewas BETWEEN 0 AND 100000000000",
        )
        batch.create_foreign_key(
            op.f("fk_order_lines_service_id_services"), "services", ["service_id"], ["id"], ondelete="RESTRICT"
        )
        batch.create_foreign_key(
            op.f("fk_order_lines_price_list_version_id_price_list_versions"),
            "price_list_versions",
            ["price_list_version_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    op.create_index(op.f("ix_order_lines_service_id"), "order_lines", ["service_id"], unique=False)
    op.create_index(
        op.f("ix_order_lines_price_list_version_id"), "order_lines", ["price_list_version_id"], unique=False
    )

    with op.batch_alter_table("orders", recreate="always") as batch:
        batch.add_column(sa.Column("subtotal_pesewas", PESEWAS, nullable=True))
        batch.add_column(sa.Column("adjustments_pesewas", PESEWAS, nullable=True))
        batch.add_column(sa.Column("tax_pesewas", PESEWAS, nullable=True))
        batch.add_column(sa.Column("total_pesewas", PESEWAS, nullable=True))
        batch.add_column(sa.Column("tax_breakdown", sa.Text(), nullable=True))
        batch.create_check_constraint(op.f("ck_orders_totals_add_up"), ORDER_TOTALS)
        batch.create_check_constraint(
            op.f("ck_orders_tax_breakdown_is_json"), "tax_breakdown IS NULL OR json_valid(tax_breakdown)"
        )

    op.create_table(
        "order_adjustments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("basis_points", sa.Integer(), nullable=True),
        sa.Column("amount_pesewas", PESEWAS, nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("approved_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("voided_at", TIMESTAMP, nullable=True),
        sa.Column("voided_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("void_reason", sa.String(length=500), nullable=True),
        sa.Column("void_approved_by_employee_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "(kind = 'percent_discount' AND basis_points BETWEEN 1 AND 10000 AND amount_pesewas IS NULL) OR "
            "(kind <> 'percent_discount' AND basis_points IS NULL AND amount_pesewas BETWEEN 1 AND 999999999)",
            name=op.f("ck_order_adjustments_value_matches_kind"),
        ),
        sa.CheckConstraint(
            "kind IN ('percent_discount', 'amount_discount', 'surcharge')", name=op.f("ck_order_adjustments_kind_valid")
        ),
        sa.CheckConstraint(
            "(voided_at IS NULL AND voided_by_employee_id IS NULL AND void_reason IS NULL) OR "
            "(voided_at IS NOT NULL AND voided_by_employee_id IS NOT NULL AND length(trim(void_reason)) >= 3)",
            name=op.f("ck_order_adjustments_void_fields_together"),
        ),
        sa.CheckConstraint("length(trim(reason)) >= 3", name=op.f("ck_order_adjustments_reason_given")),
        sa.CheckConstraint(
            "void_approved_by_employee_id IS NULL OR voided_at IS NOT NULL",
            name=op.f("ck_order_adjustments_void_approval_with_void"),
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_order_adjustments_approved_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["void_approved_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_order_adjustments_void_approved_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"], ["employees.id"], name=op.f("fk_order_adjustments_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_order_adjustments_order_id_orders"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["voided_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_order_adjustments_voided_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_adjustments")),
    )
    op.create_index(
        op.f("ix_order_adjustments_approved_by_employee_id"), "order_adjustments", ["approved_by_employee_id"], unique=False
    )
    op.create_index(op.f("ix_order_adjustments_employee_id"), "order_adjustments", ["employee_id"], unique=False)
    op.create_index(op.f("ix_order_adjustments_order_id"), "order_adjustments", ["order_id"], unique=False)
    op.create_index(
        op.f("ix_order_adjustments_voided_by_employee_id"), "order_adjustments", ["voided_by_employee_id"], unique=False
    )
    op.create_index(
        op.f("ix_order_adjustments_void_approved_by_employee_id"),
        "order_adjustments",
        ["void_approved_by_employee_id"],
        unique=False,
    )

    # Not absolute: anyone with direct access to the database file can drop
    # these (see backend/app/models/order_adjustment.py). Startup and every
    # migration check that they exist.
    op.execute(
        """
        CREATE TRIGGER trg_order_adjustments_no_delete
        BEFORE DELETE ON order_adjustments
        BEGIN
            SELECT RAISE(ABORT, 'order adjustments are voided, never deleted');
        END
        """
    )
    # Only voiding is allowed, once: the void columns go from empty to filled
    # and nothing else changes.
    op.execute(
        """
        CREATE TRIGGER trg_order_adjustments_void_only
        BEFORE UPDATE ON order_adjustments
        WHEN OLD.voided_at IS NOT NULL
          OR NEW.voided_at IS NULL
          OR NEW.order_id IS NOT OLD.order_id
          OR NEW.kind IS NOT OLD.kind
          OR NEW.basis_points IS NOT OLD.basis_points
          OR NEW.amount_pesewas IS NOT OLD.amount_pesewas
          OR NEW.reason IS NOT OLD.reason
          OR NEW.employee_id IS NOT OLD.employee_id
          OR NEW.approved_by_employee_id IS NOT OLD.approved_by_employee_id
          OR NEW.created_at IS NOT OLD.created_at
          OR NEW.id IS NOT OLD.id
        BEGIN
            SELECT RAISE(ABORT, 'order adjustments can only be voided, never changed');
        END
        """
    )


def downgrade() -> None:
    # Developer tool only (PrintFlow never downgrades at startup). Drops all
    # adjustments and every line price. Lines without a colour mode (priced
    # binding, typing...) cannot go back to the Phase 5 schema, so the
    # downgrade refuses while any exist.
    bind = op.get_bind()
    missing = bind.exec_driver_sql("SELECT count(*) FROM order_lines WHERE colour_mode IS NULL").scalar_one()
    if missing:
        raise RuntimeError(f"{missing} order line(s) have no colour mode; cannot downgrade to 0005")
    op.execute("DROP TRIGGER IF EXISTS trg_order_adjustments_void_only")
    op.execute("DROP TRIGGER IF EXISTS trg_order_adjustments_no_delete")
    op.drop_index(op.f("ix_order_adjustments_void_approved_by_employee_id"), table_name="order_adjustments")
    op.drop_index(op.f("ix_order_adjustments_voided_by_employee_id"), table_name="order_adjustments")
    op.drop_index(op.f("ix_order_adjustments_order_id"), table_name="order_adjustments")
    op.drop_index(op.f("ix_order_adjustments_employee_id"), table_name="order_adjustments")
    op.drop_index(op.f("ix_order_adjustments_approved_by_employee_id"), table_name="order_adjustments")
    op.drop_table("order_adjustments")

    with op.batch_alter_table("orders", recreate="always") as batch:
        batch.drop_constraint(op.f("ck_orders_tax_breakdown_is_json"), type_="check")
        batch.drop_constraint(op.f("ck_orders_totals_add_up"), type_="check")
        for column in ("tax_breakdown", "total_pesewas", "tax_pesewas", "adjustments_pesewas", "subtotal_pesewas"):
            batch.drop_column(column)

    op.drop_index(op.f("ix_order_lines_price_list_version_id"), table_name="order_lines")
    op.drop_index(op.f("ix_order_lines_service_id"), table_name="order_lines")
    with op.batch_alter_table("order_lines", recreate="always") as batch:
        batch.drop_constraint(op.f("fk_order_lines_price_list_version_id_price_list_versions"), type_="foreignkey")
        batch.drop_constraint(op.f("fk_order_lines_service_id_services"), type_="foreignkey")
        for name in (
            "subtotal_range",
            "price_breakdown_is_json",
            "pricing_inputs_is_json",
            "price_fields_together",
            "colour_mode_when_unpriced",
            "colour_mode_valid",
        ):
            batch.drop_constraint(op.f(f"ck_order_lines_{name}"), type_="check")
        batch.create_check_constraint(
            op.f("ck_order_lines_colour_mode_valid"), "colour_mode IN ('black_white', 'colour')"
        )
        batch.alter_column("colour_mode", existing_type=sa.String(length=20), nullable=False)
        for column in (
            "priced_at",
            "subtotal_pesewas",
            "price_breakdown",
            "pricing_inputs",
            "price_list_version_id",
            "service_id",
        ):
            batch.drop_column(column)
