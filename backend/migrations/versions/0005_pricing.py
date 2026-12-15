"""Pricing: service catalogue and versioned price lists.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-15

- services                  what the shop sells; one fixed pricing method each
- service_options           questions asked when pricing (paper size, material...)
- service_choices           their answers (A4, Flex/PVC...); custom paper
                            sizes carry their dimensions, packages their
                            components
- service_addons            extras (eyelets, hemming, graphic design)
- price_list_versions       draft / published versions; one draft at most
- price_list_service_terms  per version and service: minimum charge, minimum area
- price_rates               the prices, in whole pesewas
- price_list_taxes          taxes per version (none by default)

Triggers:
- catalogue rows are archived, never deleted, and their keys (and a service's
  pricing method, an add-on's basis) never change, so old price lists can
  always be explained;
- a published version, and everything belonging to it, can never be changed
  or deleted, and nothing can be added to it.

This migration creates NO services and NO prices (owner's decision: no
provisional prices in the production database).

All foreign keys use ON DELETE RESTRICT.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIMESTAMP = sa.String(length=26)  # backend/app/db/types.py UTCDateTime
PESEWAS = sa.Integer()  # backend/app/db/types.py Pesewas
KEY_FORMAT = "length(key) BETWEEN 1 AND 40 AND key NOT GLOB '*[^a-z0-9_]*'"

# (table, column whose version is checked) for the published-version guards.
_VERSION_CHILDREN = ("price_rates", "price_list_service_terms", "price_list_taxes")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", TIMESTAMP, nullable=False),
        sa.Column("updated_at", TIMESTAMP, nullable=False),
    ]


def upgrade() -> None:
    # --- catalogue ---------------------------------------------------------------------
    op.create_table(
        "services",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("name_key", sa.String(length=100), nullable=False),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("pricing_method", sa.String(length=20), nullable=False),
        sa.Column("unit_label", sa.String(length=30), nullable=False),
        sa.Column("quantity_decimals", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_by_employee_id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.Column("archived_at", TIMESTAMP, nullable=True),
        sa.CheckConstraint(
            "category IN ('printing', 'scanning', 'typing', 'editing', 'binding', 'lamination', "
            "'banner', 'academic', 'other')",
            name=op.f("ck_services_category_valid"),
        ),
        sa.CheckConstraint(
            "pricing_method IN ('printing', 'per_unit', 'tiered', 'area', 'package')",
            name=op.f("ck_services_pricing_method_valid"),
        ),
        sa.CheckConstraint("length(trim(name)) > 0", name=op.f("ck_services_name_not_blank")),
        sa.CheckConstraint("length(trim(unit_label)) > 0", name=op.f("ck_services_unit_label_not_blank")),
        sa.CheckConstraint("quantity_decimals BETWEEN 0 AND 2", name=op.f("ck_services_quantity_decimals_range")),
        sa.ForeignKeyConstraint(
            ["created_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_services_created_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_services")),
        sa.UniqueConstraint("name_key", name=op.f("uq_services_name_key")),
    )
    op.create_index(op.f("ix_services_created_by_employee_id"), "services", ["created_by_employee_id"], unique=False)

    op.create_table(
        "service_options",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        *_timestamps(),
        sa.Column("archived_at", TIMESTAMP, nullable=True),
        sa.CheckConstraint(KEY_FORMAT, name=op.f("ck_service_options_key_format")),
        sa.CheckConstraint(
            "NOT (is_system AND archived_at IS NOT NULL)", name=op.f("ck_service_options_system_not_archived")
        ),
        sa.CheckConstraint("length(trim(label)) > 0", name=op.f("ck_service_options_label_not_blank")),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"], name=op.f("fk_service_options_service_id_services"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_options")),
        sa.UniqueConstraint("service_id", "key", name=op.f("uq_service_options_service_id_key")),
    )
    op.create_index(op.f("ix_service_options_service_id"), "service_options", ["service_id"], unique=False)

    op.create_table(
        "service_choices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("option_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_custom_size", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("width_mm", sa.Integer(), nullable=True),
        sa.Column("height_mm", sa.Integer(), nullable=True),
        sa.Column("is_standard", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("components", sa.Text(), nullable=True),
        *_timestamps(),
        sa.Column("archived_at", TIMESTAMP, nullable=True),
        sa.CheckConstraint(KEY_FORMAT, name=op.f("ck_service_choices_key_format")),
        sa.CheckConstraint(
            "(is_custom_size AND width_mm BETWEEN 10 AND 5000 AND height_mm BETWEEN 10 AND 5000) OR "
            "(NOT is_custom_size AND width_mm IS NULL AND height_mm IS NULL)",
            name=op.f("ck_service_choices_custom_size_dimensions"),
        ),
        sa.CheckConstraint(
            "NOT (is_system AND archived_at IS NOT NULL)", name=op.f("ck_service_choices_system_not_archived")
        ),
        sa.CheckConstraint(
            "components IS NULL OR json_valid(components)", name=op.f("ck_service_choices_components_is_json")
        ),
        sa.CheckConstraint("length(trim(label)) > 0", name=op.f("ck_service_choices_label_not_blank")),
        sa.ForeignKeyConstraint(
            ["option_id"],
            ["service_options.id"],
            name=op.f("fk_service_choices_option_id_service_options"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_choices")),
        sa.UniqueConstraint("option_id", "key", name=op.f("uq_service_choices_option_id_key")),
    )
    op.create_index(op.f("ix_service_choices_option_id"), "service_choices", ["option_id"], unique=False)

    op.create_table(
        "service_addons",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=40), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("basis", sa.String(length=20), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        *_timestamps(),
        sa.Column("archived_at", TIMESTAMP, nullable=True),
        sa.CheckConstraint("basis IN ('flat', 'per_item', 'per_metre')", name=op.f("ck_service_addons_basis_valid")),
        sa.CheckConstraint(KEY_FORMAT, name=op.f("ck_service_addons_key_format")),
        sa.CheckConstraint("length(trim(label)) > 0", name=op.f("ck_service_addons_label_not_blank")),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"], name=op.f("fk_service_addons_service_id_services"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_addons")),
        sa.UniqueConstraint("service_id", "key", name=op.f("uq_service_addons_service_id_key")),
    )
    op.create_index(op.f("ix_service_addons_service_id"), "service_addons", ["service_id"], unique=False)

    # --- price lists ------------------------------------------------------------------
    op.create_table(
        "price_list_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("based_on_version_id", sa.Uuid(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_by_employee_id", sa.Uuid(), nullable=False),
        sa.Column("published_at", TIMESTAMP, nullable=True),
        sa.Column("published_by_employee_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "(status = 'draft' AND version_no IS NULL AND published_at IS NULL "
            "AND published_by_employee_id IS NULL) OR "
            "(status = 'published' AND version_no >= 1 AND published_at IS NOT NULL "
            "AND published_by_employee_id IS NOT NULL)",
            name=op.f("ck_price_list_versions_published_fields"),
        ),
        sa.CheckConstraint("status IN ('draft', 'published')", name=op.f("ck_price_list_versions_status_valid")),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_price_list_versions_revision_positive")),
        sa.ForeignKeyConstraint(
            ["based_on_version_id"],
            ["price_list_versions.id"],
            name=op.f("fk_price_list_versions_based_on_version_id_price_list_versions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_price_list_versions_created_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["published_by_employee_id"],
            ["employees.id"],
            name=op.f("fk_price_list_versions_published_by_employee_id_employees"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_list_versions")),
        sa.UniqueConstraint("version_no", name=op.f("uq_price_list_versions_version_no")),
    )
    op.create_index(
        op.f("ix_price_list_versions_created_by_employee_id"),
        "price_list_versions",
        ["created_by_employee_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_price_list_versions_published_by_employee_id"),
        "price_list_versions",
        ["published_by_employee_id"],
        unique=False,
    )
    # At most one draft (partial unique index).
    op.create_index(
        "ix_price_list_versions_single_draft",
        "price_list_versions",
        ["status"],
        unique=True,
        sqlite_where=sa.text("status = 'draft'"),
    )

    op.create_table(
        "price_list_service_terms",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("minimum_charge_pesewas", PESEWAS, server_default=sa.text("0"), nullable=False),
        sa.Column("minimum_area_mm2", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint(
            "minimum_area_mm2 BETWEEN 0 AND 100000000", name=op.f("ck_price_list_service_terms_minimum_area_range")
        ),
        sa.CheckConstraint(
            "minimum_charge_pesewas BETWEEN 0 AND 999999999",
            name=op.f("ck_price_list_service_terms_minimum_charge_range"),
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
            name=op.f("fk_price_list_service_terms_service_id_services"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["price_list_versions.id"],
            name=op.f("fk_price_list_service_terms_version_id_price_list_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("version_id", "service_id", name=op.f("pk_price_list_service_terms")),
    )
    op.create_index(
        op.f("ix_price_list_service_terms_service_id"), "price_list_service_terms", ["service_id"], unique=False
    )

    op.create_table(
        "price_rates",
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
        sa.CheckConstraint("amount_pesewas BETWEEN 0 AND 999999999", name=op.f("ck_price_rates_amount_range")),
        sa.CheckConstraint("json_valid(selector)", name=op.f("ck_price_rates_selector_is_json")),
        sa.CheckConstraint(
            "tier_max IS NULL OR (tier_min IS NOT NULL AND tier_max >= tier_min)",
            name=op.f("ck_price_rates_tier_max_after_min"),
        ),
        sa.CheckConstraint("tier_min IS NULL OR tier_min >= 1", name=op.f("ck_price_rates_tier_min_positive")),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"], name=op.f("fk_price_rates_service_id_services"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["price_list_versions.id"],
            name=op.f("fk_price_rates_version_id_price_list_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_rates")),
        sa.UniqueConstraint(
            "version_id", "service_id", "rate_key", name=op.f("uq_price_rates_version_id_service_id_rate_key")
        ),
    )
    op.create_index(op.f("ix_price_rates_service_id"), "price_rates", ["service_id"], unique=False)
    op.create_index(op.f("ix_price_rates_version_id"), "price_rates", ["version_id"], unique=False)

    op.create_table(
        "price_list_taxes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("rate_basis_points", sa.Integer(), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name=op.f("ck_price_list_taxes_name_not_blank")),
        sa.CheckConstraint("rate_basis_points BETWEEN 1 AND 10000", name=op.f("ck_price_list_taxes_rate_range")),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["price_list_versions.id"],
            name=op.f("fk_price_list_taxes_version_id_price_list_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_list_taxes")),
        sa.UniqueConstraint("version_id", "name", name=op.f("uq_price_list_taxes_version_id_name")),
    )
    op.create_index(op.f("ix_price_list_taxes_version_id"), "price_list_taxes", ["version_id"], unique=False)

    # --- triggers -----------------------------------------------------------------------
    # Not absolute: anyone with direct access to the database file can drop
    # them (see backend/app/models/service.py and price_list.py). Startup and
    # every migration check that they exist.
    for table in ("services", "service_options", "service_choices", "service_addons"):
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_no_delete
            BEFORE DELETE ON {table}
            BEGIN
                SELECT RAISE(ABORT, '{table} rows are archived, never deleted');
            END
            """
        )
    op.execute(
        """
        CREATE TRIGGER trg_services_method_fixed
        BEFORE UPDATE OF pricing_method ON services
        WHEN NEW.pricing_method IS NOT OLD.pricing_method
        BEGIN
            SELECT RAISE(ABORT, 'a service''s pricing method cannot change');
        END
        """
    )
    for table, columns in (
        ("service_options", ("key", "service_id")),
        ("service_choices", ("key", "option_id", "is_custom_size", "width_mm", "height_mm", "is_standard")),
        ("service_addons", ("key", "service_id", "basis")),
    ):
        changed = " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in columns)
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_key_fixed
            BEFORE UPDATE ON {table}
            WHEN {changed}
            BEGIN
                SELECT RAISE(ABORT, '{table}: keys and pricing meaning cannot change once created');
            END
            """
        )

    op.execute(
        """
        CREATE TRIGGER trg_price_list_versions_published_no_update
        BEFORE UPDATE ON price_list_versions
        WHEN OLD.status = 'published'
        BEGIN
            SELECT RAISE(ABORT, 'a published price list cannot be changed');
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_price_list_versions_published_no_delete
        BEFORE DELETE ON price_list_versions
        WHEN OLD.status = 'published'
        BEGIN
            SELECT RAISE(ABORT, 'a published price list cannot be deleted');
        END
        """
    )
    published = "(SELECT status FROM price_list_versions WHERE id = {row}.version_id) = 'published'"
    for table in _VERSION_CHILDREN:
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_published_no_insert
            BEFORE INSERT ON {table}
            WHEN {published.format(row="NEW")}
            BEGIN
                SELECT RAISE(ABORT, 'a published price list cannot be changed');
            END
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_published_no_update
            BEFORE UPDATE ON {table}
            WHEN {published.format(row="OLD")} OR {published.format(row="NEW")}
            BEGIN
                SELECT RAISE(ABORT, 'a published price list cannot be changed');
            END
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_published_no_delete
            BEFORE DELETE ON {table}
            WHEN {published.format(row="OLD")}
            BEGIN
                SELECT RAISE(ABORT, 'a published price list cannot be changed');
            END
            """
        )


def downgrade() -> None:
    # Developer tool only (PrintFlow never downgrades at startup). Dropping
    # these tables destroys the service catalogue and every price list.
    for table in _VERSION_CHILDREN:
        for suffix in ("insert", "update", "delete"):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_published_no_{suffix}")
    op.execute("DROP TRIGGER IF EXISTS trg_price_list_versions_published_no_delete")
    op.execute("DROP TRIGGER IF EXISTS trg_price_list_versions_published_no_update")
    for table in ("service_addons", "service_choices", "service_options"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_key_fixed")
    op.execute("DROP TRIGGER IF EXISTS trg_services_method_fixed")
    for table in ("services", "service_options", "service_choices", "service_addons"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_delete")

    op.drop_index(op.f("ix_price_list_taxes_version_id"), table_name="price_list_taxes")
    op.drop_table("price_list_taxes")
    op.drop_index(op.f("ix_price_rates_version_id"), table_name="price_rates")
    op.drop_index(op.f("ix_price_rates_service_id"), table_name="price_rates")
    op.drop_table("price_rates")
    op.drop_index(op.f("ix_price_list_service_terms_service_id"), table_name="price_list_service_terms")
    op.drop_table("price_list_service_terms")
    op.drop_index("ix_price_list_versions_single_draft", table_name="price_list_versions")
    op.drop_index(op.f("ix_price_list_versions_published_by_employee_id"), table_name="price_list_versions")
    op.drop_index(op.f("ix_price_list_versions_created_by_employee_id"), table_name="price_list_versions")
    op.drop_table("price_list_versions")
    op.drop_index(op.f("ix_service_addons_service_id"), table_name="service_addons")
    op.drop_table("service_addons")
    op.drop_index(op.f("ix_service_choices_option_id"), table_name="service_choices")
    op.drop_table("service_choices")
    op.drop_index(op.f("ix_service_options_service_id"), table_name="service_options")
    op.drop_table("service_options")
    op.drop_index(op.f("ix_services_created_by_employee_id"), table_name="services")
    op.drop_table("services")
