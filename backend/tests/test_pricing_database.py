"""Pricing database safeguards: migration 0005, immutability triggers, startup checks.

Rates used here are illustrative test values only.
"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient

from backend.app.db.migrations import alembic_config, apply_migrations
from backend.app.db.session import Database
from backend.app.db.startup import EXIT_DATABASE_UNUSABLE, DatabaseStartupError, prepare_database
from backend.app.models import PROTECTED_TABLE_TRIGGERS
from backend.app.models.price_list import PRICE_LIST_TRIGGERS
from backend.app.models.service import CATALOGUE_TRIGGERS
from backend.tests.db_helpers import HEAD, raw_query, revision_of, table_names
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.pricing_helpers import (
    PRINTING_RATES,
    ok,
    printing_service,
    published_printing,
    set_prices,
    start_draft,
)

PRICING_TABLES = {
    "services",
    "service_options",
    "service_choices",
    "service_addons",
    "price_list_versions",
    "price_list_service_terms",
    "price_rates",
    "price_list_taxes",
}


def _raw(database: Database) -> sqlite3.Connection:
    connection = sqlite3.connect(database.path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _hex(value: str) -> str:
    return uuid.UUID(value).hex


# --- migration ---------------------------------------------------------------------------------------


def test_head_is_0013() -> None:
    assert HEAD == "0013"  # Phase 12 M2: customer portal submissions become orders


def test_migration_creates_tables_but_no_services_or_prices(database: Database) -> None:
    """Owner's safeguard: no provisional prices in the production database."""
    assert PRICING_TABLES <= table_names(database.path)
    for table in PRICING_TABLES:
        assert raw_query(database.path, f"SELECT count(*) FROM {table}") == [(0,)], table
    keys = {row[0] for row in raw_query(database.path, "SELECT key FROM app_metadata")}
    assert "cashier_discount_limit_bp" not in keys  # the 10 % default lives in code until changed


def test_pricing_triggers_are_protected_at_startup_and_in_migrations() -> None:
    for table, triggers in {**CATALOGUE_TRIGGERS, **PRICE_LIST_TRIGGERS}.items():
        assert PROTECTED_TABLE_TRIGGERS[table] == triggers


def test_migration_creates_every_pricing_trigger(database: Database) -> None:
    names = {row[0] for row in raw_query(database.path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    for triggers in (*CATALOGUE_TRIGGERS.values(), *PRICE_LIST_TRIGGERS.values()):
        assert triggers <= names


def test_downgrade_to_0004_and_upgrade_again(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "printflow.db"
    apply_migrations(db_path)
    database = Database(db_path)
    try:
        with database.engine.connect() as connection:
            command.downgrade(alembic_config(connection), "0004")
            connection.commit()
        assert revision_of(db_path) == "0004"
        assert not PRICING_TABLES & table_names(db_path)
        triggers = {row[0] for row in raw_query(db_path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        assert not any("price" in name or "service" in name for name in triggers)
        assert {"orders", "order_events", "customers"} <= table_names(db_path)  # Phase 5 untouched
    finally:
        database.close()
    apply_migrations(db_path)
    assert revision_of(db_path) == HEAD
    assert PRICING_TABLES <= table_names(db_path)


def test_upgrading_a_phase5_database_keeps_its_orders(tmp_path: Path) -> None:
    """0004 -> head through the normal startup path (backup first, then migrate)."""
    db_path, backups = tmp_path / "data" / "printflow.db", tmp_path / "backups"
    apply_migrations(db_path)
    database = Database(db_path)
    with database.engine.connect() as connection:
        command.downgrade(alembic_config(connection), "0004")
        connection.commit()
    database.close()
    connection = sqlite3.connect(db_path)
    connection.execute(
        "INSERT INTO order_number_sequences (year, code, last_value) VALUES (2026, 'FAYA', 7)"
    )
    connection.commit()
    connection.close()

    ready = prepare_database(db_path, backups, app_version="test")
    try:
        assert revision_of(db_path) == HEAD
        assert raw_query(db_path, "SELECT last_value FROM order_number_sequences") == [(7,)]
        assert list((backups / "pre-migration").glob("*.db")), "a verified backup is taken before migrating"
    finally:
        ready.database.close()


# --- published price lists are immutable ------------------------------------------------------------


@pytest.fixture
def published(client: TestClient, staff: Staff) -> dict[str, str]:  # noqa: F811
    published_printing(client, staff.owner)
    versions = ok(client.get("/api/v1/pricing/price-lists", headers=staff.owner.headers))["price_lists"]
    (version,) = versions
    return {"version_id": version["id"]}


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE price_list_versions SET note = 'changed' WHERE id = :v",
        "UPDATE price_list_versions SET status = 'draft', version_no = NULL, published_at = NULL, "
        "published_by_employee_id = NULL WHERE id = :v",
        "DELETE FROM price_list_versions WHERE id = :v",
        "UPDATE price_rates SET amount_pesewas = 1 WHERE version_id = :v",
        "DELETE FROM price_rates WHERE version_id = :v",
        "INSERT INTO price_rates (id, version_id, service_id, component, selector, amount_pesewas, rate_key) "
        "SELECT lower(hex(randomblob(16))), version_id, service_id, 'side_rate', '{}', 5, 'new' "
        "FROM price_rates WHERE version_id = :v LIMIT 1",
        "UPDATE price_list_service_terms SET minimum_charge_pesewas = 999 WHERE version_id = :v",
        "DELETE FROM price_list_service_terms WHERE version_id = :v",
        "INSERT INTO price_list_taxes (id, version_id, name, rate_basis_points) "
        "VALUES (lower(hex(randomblob(16))), :v, 'Sneaky tax', 100)",
    ],
)
def test_published_price_list_cannot_be_changed(database: Database, published: dict[str, str], statement: str) -> None:
    connection = _raw(database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="published price list"):
            connection.execute(statement, {"v": _hex(published["version_id"])})
    finally:
        connection.close()
    assert raw_query(database.path, "SELECT count(*) FROM price_rates") == [(len(PRINTING_RATES),)]
    assert raw_query(database.path, "SELECT status, version_no, note FROM price_list_versions") == [
        ("published", 1, None)
    ]


def test_moving_a_rate_into_a_published_list_is_refused(
    client: TestClient, database: Database, staff: Staff, published: dict[str, str]  # noqa: F811
) -> None:
    start_draft(client, staff.owner)
    connection = _raw(database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="published price list"):
            connection.execute(
                "UPDATE price_rates SET version_id = :v WHERE version_id <> :v", {"v": _hex(published["version_id"])}
            )
    finally:
        connection.close()


def test_drafts_can_still_be_changed_directly(
    client: TestClient, database: Database, staff: Staff, published: dict[str, str]  # noqa: F811
) -> None:
    start_draft(client, staff.owner)
    connection = _raw(database)
    try:
        connection.execute(
            "UPDATE price_rates SET amount_pesewas = 75 WHERE version_id IN "
            "(SELECT id FROM price_list_versions WHERE status = 'draft')"
        )
        connection.commit()
    finally:
        connection.close()


def test_only_one_draft_can_exist(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    start_draft(client, staff.owner)
    connection = _raw(database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute(
                "INSERT INTO price_list_versions (id, status, revision, created_by_employee_id, created_at, updated_at) "
                "SELECT lower(hex(randomblob(16))), 'draft', 1, created_by_employee_id, created_at, updated_at "
                "FROM price_list_versions"
            )
    finally:
        connection.close()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE price_list_versions SET status = 'published'",  # published needs a number, time and publisher
        "UPDATE price_list_versions SET version_no = 3",  # a draft has no number
        "UPDATE price_list_versions SET status = 'archived'",
        "UPDATE price_list_versions SET revision = 0",
    ],
)
def test_version_rows_must_be_consistent(
    client: TestClient, database: Database, staff: Staff, statement: str  # noqa: F811
) -> None:
    start_draft(client, staff.owner)
    connection = _raw(database)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(statement)
    finally:
        connection.close()


def test_database_rejects_bad_rate_values(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    service = printing_service(client, staff.owner)
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, service["id"], PRINTING_RATES))
    connection = _raw(database)
    try:
        for statement in (
            "UPDATE price_rates SET amount_pesewas = -1",
            "UPDATE price_rates SET amount_pesewas = 1000000000",
            "UPDATE price_rates SET selector = 'not json'",
            "UPDATE price_rates SET tier_min = 0",
            "UPDATE price_rates SET tier_min = 10, tier_max = 5",
            "UPDATE price_list_service_terms SET minimum_charge_pesewas = -5",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)
    finally:
        connection.close()


# --- catalogue: archive, never delete; keys never change ------------------------------------------------


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM services", "archived, never deleted"),
        ("DELETE FROM service_options", "archived, never deleted"),
        ("DELETE FROM service_choices", "archived, never deleted"),
        ("UPDATE services SET pricing_method = 'per_unit'", "pricing method cannot change"),
        ("UPDATE service_options SET key = 'size'", "cannot change"),
        ("UPDATE service_choices SET key = 'a4_paper' WHERE key = 'a4'", "cannot change"),
        ("UPDATE service_choices SET is_standard = 1 WHERE key = 'glossy_art'", "cannot change"),
        (
            "UPDATE service_choices SET width_mm = 600 WHERE is_custom_size = 1",
            "cannot change",
        ),
    ],
)
def test_catalogue_rows_are_archived_not_deleted_and_keys_are_fixed(
    client: TestClient, database: Database, staff: Staff, statement: str, message: str  # noqa: F811
) -> None:
    printing_service(client, staff.owner)
    connection = _raw(database)
    try:
        with pytest.raises(sqlite3.IntegrityError, match=message):
            connection.execute(statement)
    finally:
        connection.close()


def test_addon_key_and_basis_are_fixed(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    banner = ok(
        client.post(
            "/api/v1/pricing/services",
            json={"name": "Banner", "category": "banner", "pricing_method": "area", "unit_label": "banner"},
            headers=staff.owner.headers,
        ),
        201,
    )
    ok(
        client.post(
            f"/api/v1/pricing/services/{banner['id']}/addons",
            json={"label": "Eyelets", "basis": "per_item"},
            headers=staff.owner.headers,
        ),
        201,
    )
    connection = _raw(database)
    try:
        for statement in (
            "UPDATE service_addons SET basis = 'flat'",
            "UPDATE service_addons SET key = 'rings'",
            "DELETE FROM service_addons",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)
        connection.execute("UPDATE service_addons SET label = 'Metal eyelets'")  # labels may change
    finally:
        connection.close()


# --- startup refuses a database whose pricing triggers were removed ------------------------------------


@pytest.mark.parametrize(
    "trigger",
    sorted(name for triggers in (*CATALOGUE_TRIGGERS.values(), *PRICE_LIST_TRIGGERS.values()) for name in triggers),
)
def test_startup_refuses_a_database_without_a_pricing_trigger(tmp_path: Path, trigger: str) -> None:
    db_path, backups = tmp_path / "data" / "printflow.db", tmp_path / "backups"
    prepare_database(db_path, backups, app_version="test").database.close()

    connection = sqlite3.connect(db_path)
    connection.execute(f"DROP TRIGGER {trigger}")
    connection.commit()
    connection.close()

    with pytest.raises(DatabaseStartupError, match="protection triggers are missing") as raised:
        prepare_database(db_path, backups, app_version="test")
    assert raised.value.exit_code == EXIT_DATABASE_UNUSABLE
