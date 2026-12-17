"""Phase 7 M1 database safeguards: migration 0007, document triggers, startup checks."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.app.db.base import Base
from backend.app.db.migrations import apply_migrations
from backend.app.db.session import Database
from backend.app.db.startup import EXIT_DATABASE_UNUSABLE, DatabaseStartupError, prepare_database
from backend.app.models import PROTECTED_TABLE_TRIGGERS
from backend.app.models.document import DOCUMENT_TRIGGERS
from backend.tests import document_helpers as h
from backend.tests.db_helpers import HEAD, raw_query, revision_of
from backend.tests.order_helpers import Staff, new_order, staff  # noqa: F401
from backend.tests.test_documents_api import uploaded
from backend.tests.test_order_pricing_database import _checks, _downgrade


def test_document_triggers_are_protected_and_created(database: Database) -> None:
    assert PROTECTED_TABLE_TRIGGERS["documents"] == DOCUMENT_TRIGGERS
    names = {row[0] for row in raw_query(database.path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert DOCUMENT_TRIGGERS <= names
    for table, triggers in PROTECTED_TABLE_TRIGGERS.items():
        assert triggers <= names, table  # nothing earlier was lost


def test_migrated_check_constraints_match_the_model(database: Database, tmp_path: Path) -> None:
    import backend.app.models  # noqa: F401

    fresh = tmp_path / "models.db"
    engine = create_engine(f"sqlite:///{fresh}")
    Base.metadata.create_all(engine)
    engine.dispose()
    query = "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
    migrated = _checks(raw_query(database.path, query)[0][0])
    assert migrated == _checks(raw_query(fresh, query)[0][0])
    assert len(migrated) == 10


def test_downgrade_to_0006_and_upgrade_again(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "printflow.db"
    ready = prepare_database(db_path, tmp_path / "backups", app_version="test")
    _downgrade(ready.database, "0006")
    assert revision_of(db_path) == "0006"
    assert raw_query(db_path, "SELECT name FROM sqlite_master WHERE name = 'documents'") == []
    ready.database.engine.dispose()
    apply_migrations(db_path)
    assert revision_of(db_path) == HEAD
    ready.database.close()


@pytest.fixture
def stored(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    order = new_order(client, staff.cashier)
    return uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))


def test_downgrade_refuses_while_documents_exist(database: Database, stored: dict[str, Any]) -> None:
    with pytest.raises(RuntimeError, match="document"):
        _downgrade(database, "0006")
    assert revision_of(database.path) == HEAD


def _run(database: Database, sql: str, *params: Any) -> None:
    connection = sqlite3.connect(database.path)
    try:
        connection.execute(sql, params)
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM documents",
        "UPDATE documents SET sha256 = '{}'".format("0" * 64),
        "UPDATE documents SET size_bytes = size_bytes + 1",
        "UPDATE documents SET detected_type = 'docx'",
        "UPDATE documents SET original_name = 'other.pdf'",
        "UPDATE documents SET storage_key = 'originals/00/" + "0" * 32 + "'",
        "UPDATE documents SET source = 'portal'",
        "UPDATE documents SET created_at = '2000-01-01 00:00:00.000000'",
        "UPDATE documents SET order_id = NULL",
        "UPDATE documents SET uploaded_by_employee_id = removed_by_employee_id",
    ],
)
def test_document_facts_cannot_change(database: Database, stored: dict[str, Any], change: str) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _run(database, change)


def test_status_can_change_but_a_removal_is_final(
    database: Database, stored: dict[str, Any], staff: Staff  # noqa: F811
) -> None:
    _run(database, "UPDATE documents SET status = 'conversion_failed'")
    _run(
        database,
        "UPDATE documents SET removed_at = '2026-12-15 10:00:00.000000', removed_by_employee_id = ?, "
        "removal_reason = 'wrong file'",
        staff.owner.id.hex,
    )
    for change in (
        "UPDATE documents SET removed_at = NULL, removed_by_employee_id = NULL, removal_reason = NULL",
        "UPDATE documents SET removal_reason = 'another reason'",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _run(database, change)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE documents SET status = 'printed'",
        "UPDATE documents SET page_count = 0",
        "UPDATE documents SET analysis = 'not json'",
        "UPDATE documents SET removed_at = '2026-12-15 10:00:00.000000'",  # no who or why
    ],
)
def test_database_rejects_bad_values(database: Database, stored: dict[str, Any], change: str) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _run(database, change)


@pytest.mark.parametrize("trigger", sorted(DOCUMENT_TRIGGERS))
def test_startup_refuses_a_database_without_a_document_trigger(tmp_path: Path, trigger: str) -> None:
    db_path, backups = tmp_path / "data" / "printflow.db", tmp_path / "backups"
    prepare_database(db_path, backups, app_version="test").database.close()
    connection = sqlite3.connect(db_path)
    connection.execute(f"DROP TRIGGER {trigger}")
    connection.commit()
    connection.close()
    with pytest.raises(DatabaseStartupError, match="protection triggers are missing") as raised:
        prepare_database(db_path, backups, app_version="test")
    assert raised.value.exit_code == EXIT_DATABASE_UNUSABLE


def test_upgrading_a_phase6_database_keeps_everything(tmp_path: Path) -> None:
    """A 0006 database with data gets the new empty table and nothing else changes."""
    db_path = tmp_path / "data" / "printflow.db"
    ready = prepare_database(db_path, tmp_path / "backups", app_version="test")
    _downgrade(ready.database, "0006")
    ready.database.close()
    before = {
        row[0]: row[1] for row in raw_query(db_path, "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")
    }
    again = prepare_database(db_path, tmp_path / "backups", app_version="test")
    assert again.backup is not None  # a verified backup is taken before 0007
    after = {row[0]: row[1] for row in raw_query(db_path, "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")}
    again.database.close()
    added = set(after) - set(before)
    portal = {name for name in added if "portal" in name}  # Phase 7 M3 (migration 0009)
    assert portal >= {"portal_submissions", "portal_submission_items", "trg_portal_submissions_no_delete"}
    # Later phases add more tables (print attempts, payments, cost lists);
    # this test is about the documents and portal ones.
    assert added - portal >= {
        "documents",
        "ix_documents_order_id",
        "ix_documents_uploaded_by_employee_id",
        "ix_documents_removed_by_employee_id",
        "ix_documents_submission_id",
        "trg_documents_no_delete",
        "trg_documents_facts_fixed",
    }
    # No existing table, index or trigger changed, except: services gaining
    # portal_visible (0009, ADD COLUMN), order_lines gaining its cost list
    # (Phase 10), and orders and order_events rebuilt for portal orders (0013).
    changed = {name for name in before if after[name] != before[name]}
    assert changed == {"services", "order_lines", "orders", "order_events"}
    assert after["services"].replace(" portal_visible BOOLEAN DEFAULT 0 NOT NULL,", "") == before["services"]
