"""Versioned direct costs and order-line cost snapshots.

Revision ID: 0012
Revises: 0011
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: Union[str, Sequence[str], None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)
PESEWAS = sa.Integer()


def upgrade() -> None:
    op.create_table(
        "cost_list_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("based_on_version_id", sa.Uuid(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_by_employee_id", sa.Uuid(), nullable=False),
        sa.Column("published_at", TIMESTAMP, nullable=True),
        sa.Column("published_by_employee_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint(
            "(status = 'draft' AND version_no IS NULL AND published_at IS NULL AND published_by_employee_id IS NULL) OR "
            "(status = 'published' AND version_no >= 1 AND published_at IS NOT NULL AND published_by_employee_id IS NOT NULL)",
            name=op.f("ck_cost_list_versions_published_fields"),
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_cost_list_versions_revision_positive")),
        sa.CheckConstraint("status IN ('draft', 'published')", name=op.f("ck_cost_list_versions_status_valid")),
        sa.ForeignKeyConstraint(
            ["based_on_version_id"], ["cost_list_versions.id"],
            name=op.f("fk_cost_list_versions_based_on_version_id_cost_list_versions"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_employee_id"], ["employees.id"],
            name=op.f("fk_cost_list_versions_created_by_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["published_by_employee_id"], ["employees.id"],
            name=op.f("fk_cost_list_versions_published_by_employee_id_employees"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_list_versions")),
        sa.UniqueConstraint("version_no", name=op.f("uq_cost_list_versions_version_no")),
    )
    op.create_index(
        op.f("ix_cost_list_versions_created_by_employee_id"),
        "cost_list_versions",
        ["created_by_employee_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cost_list_versions_published_by_employee_id"),
        "cost_list_versions",
        ["published_by_employee_id"],
        unique=False,
    )
    op.create_index(
        "ix_cost_list_versions_single_draft",
        "cost_list_versions",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'draft'"),
    )
    op.create_table(
        "cost_list_service_terms",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("minimum_charge_pesewas", PESEWAS, server_default=sa.text("0"), nullable=False),
        sa.Column("minimum_area_mm2", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint(
            "minimum_area_mm2 BETWEEN 0 AND 100000000",
            name=op.f("ck_cost_list_service_terms_minimum_area_range"),
        ),
        sa.CheckConstraint(
            "minimum_charge_pesewas BETWEEN 0 AND 999999999",
            name=op.f("ck_cost_list_service_terms_minimum_charge_range"),
        ),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"],
            name=op.f("fk_cost_list_service_terms_service_id_services"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["version_id"], ["cost_list_versions.id"],
            name=op.f("fk_cost_list_service_terms_version_id_cost_list_versions"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("version_id", "service_id", name=op.f("pk_cost_list_service_terms")),
    )
    op.create_index(
        op.f("ix_cost_list_service_terms_service_id"),
        "cost_list_service_terms",
        ["service_id"],
        unique=False,
    )
    op.create_table(
        "cost_rates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("component", sa.String(length=30), nullable=False),
        sa.Column("selector", sa.String(length=1000), nullable=False),
        sa.Column("addon_key", sa.String(length=40), nullable=True),
        sa.Column("tier_min", sa.Integer(), nullable=True),
        sa.Column("tier_max", sa.Integer(), nullable=True),
        sa.Column("amount_pesewas", PESEWAS, nullable=False),
        sa.Column("rate_key", sa.String(length=1200), nullable=False),
        sa.CheckConstraint("amount_pesewas BETWEEN 0 AND 999999999", name=op.f("ck_cost_rates_amount_range")),
        sa.CheckConstraint("json_valid(selector)", name=op.f("ck_cost_rates_selector_is_json")),
        sa.CheckConstraint(
            "tier_max IS NULL OR (tier_min IS NOT NULL AND tier_max >= tier_min)",
            name=op.f("ck_cost_rates_tier_max_after_min"),
        ),
        sa.CheckConstraint("tier_min IS NULL OR tier_min >= 1", name=op.f("ck_cost_rates_tier_min_positive")),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"], name=op.f("fk_cost_rates_service_id_services"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["version_id"], ["cost_list_versions.id"],
            name=op.f("fk_cost_rates_version_id_cost_list_versions"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cost_rates")),
        sa.UniqueConstraint("version_id", "service_id", "rate_key", name=op.f("uq_cost_rates_version_id_service_id_rate_key")),
    )
    op.create_index(op.f("ix_cost_rates_service_id"), "cost_rates", ["service_id"], unique=False)
    op.create_index(op.f("ix_cost_rates_version_id"), "cost_rates", ["version_id"], unique=False)

    with op.batch_alter_table("order_lines", recreate="always") as batch:
        batch.add_column(sa.Column("cost_list_version_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("cost_breakdown", sa.Text(), nullable=True))
        batch.add_column(sa.Column("cost_subtotal_pesewas", PESEWAS, nullable=True))
        batch.add_column(sa.Column("costed_at", TIMESTAMP, nullable=True))
        batch.create_check_constraint(
            op.f("ck_order_lines_cost_fields_together"),
            "(cost_list_version_id IS NULL AND cost_breakdown IS NULL AND cost_subtotal_pesewas IS NULL AND costed_at IS NULL) OR "
            "(cost_list_version_id IS NOT NULL AND cost_breakdown IS NOT NULL AND cost_subtotal_pesewas IS NOT NULL AND costed_at IS NOT NULL)",
        )
        batch.create_check_constraint(
            op.f("ck_order_lines_cost_breakdown_is_json"),
            "cost_breakdown IS NULL OR json_valid(cost_breakdown)",
        )
        batch.create_check_constraint(
            op.f("ck_order_lines_cost_subtotal_range"),
            "cost_subtotal_pesewas IS NULL OR cost_subtotal_pesewas BETWEEN 0 AND 100000000000",
        )
        batch.create_foreign_key(
            op.f("fk_order_lines_cost_list_version_id_cost_list_versions"),
            "cost_list_versions",
            ["cost_list_version_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    op.create_index(
        op.f("ix_order_lines_cost_list_version_id"), "order_lines", ["cost_list_version_id"], unique=False
    )

    op.execute(
        """
        CREATE TRIGGER trg_cost_list_versions_published_no_update
        BEFORE UPDATE ON cost_list_versions
        WHEN OLD.status = 'published'
        BEGIN
            SELECT RAISE(ABORT, 'a published cost list cannot be changed');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_cost_list_versions_published_no_delete
        BEFORE DELETE ON cost_list_versions
        WHEN OLD.status = 'published'
        BEGIN
            SELECT RAISE(ABORT, 'a published cost list cannot be deleted');
        END
        """
    )
    for table in ("cost_rates", "cost_list_service_terms"):
        published = "(SELECT status FROM cost_list_versions WHERE id = {row}.version_id) = 'published'"
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_published_no_insert
            BEFORE INSERT ON {table}
            WHEN {published.format(row="NEW")}
            BEGIN
                SELECT RAISE(ABORT, 'a published cost list cannot be changed');
            END
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_published_no_update
            BEFORE UPDATE ON {table}
            WHEN {published.format(row="OLD")} OR {published.format(row="NEW")}
            BEGIN
                SELECT RAISE(ABORT, 'a published cost list cannot be changed');
            END
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_published_no_delete
            BEFORE DELETE ON {table}
            WHEN {published.format(row="OLD")}
            BEGIN
                SELECT RAISE(ABORT, 'a published cost list cannot be changed');
            END
            """
        )


def downgrade() -> None:
    for table in ("cost_rates", "cost_list_service_terms"):
        for action in ("insert", "update", "delete"):
            op.execute(f"DROP TRIGGER trg_{table}_published_no_{action}")
    op.execute("DROP TRIGGER trg_cost_list_versions_published_no_delete")
    op.execute("DROP TRIGGER trg_cost_list_versions_published_no_update")
    op.drop_index(op.f("ix_order_lines_cost_list_version_id"), table_name="order_lines")
    with op.batch_alter_table("order_lines", recreate="always") as batch:
        batch.drop_constraint(op.f("fk_order_lines_cost_list_version_id_cost_list_versions"), type_="foreignkey")
        batch.drop_constraint(op.f("ck_order_lines_cost_fields_together"), type_="check")
        batch.drop_constraint(op.f("ck_order_lines_cost_breakdown_is_json"), type_="check")
        batch.drop_constraint(op.f("ck_order_lines_cost_subtotal_range"), type_="check")
        batch.drop_column("costed_at")
        batch.drop_column("cost_subtotal_pesewas")
        batch.drop_column("cost_breakdown")
        batch.drop_column("cost_list_version_id")
    op.drop_index(op.f("ix_cost_rates_version_id"), table_name="cost_rates")
    op.drop_index(op.f("ix_cost_rates_service_id"), table_name="cost_rates")
    op.drop_table("cost_rates")
    op.drop_index(op.f("ix_cost_list_service_terms_service_id"), table_name="cost_list_service_terms")
    op.drop_table("cost_list_service_terms")
    op.drop_index("ix_cost_list_versions_single_draft", table_name="cost_list_versions")
    op.drop_index(op.f("ix_cost_list_versions_published_by_employee_id"), table_name="cost_list_versions")
    op.drop_index(op.f("ix_cost_list_versions_created_by_employee_id"), table_name="cost_list_versions")
    op.drop_table("cost_list_versions")
