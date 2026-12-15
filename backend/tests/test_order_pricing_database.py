"""Phase 6 M2 database safeguards: migration 0006, adjustment triggers, startup checks.

ALL AMOUNTS ARE ILLUSTRATIVE (tests only; see pricing_helpers.py).
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from backend.app.db.base import Base
from backend.app.db.migrations import alembic_config, apply_migrations
from backend.app.db.session import Database
from backend.app.db.startup import EXIT_DATABASE_UNUSABLE, DatabaseStartupError, prepare_database
from backend.app.models import PROTECTED_TABLE_TRIGGERS
from backend.app.models.order_adjustment import ORDER_ADJUSTMENT_TRIGGERS
from backend.tests.db_helpers import HEAD, raw_query, revision_of
from backend.tests.order_helpers import ORDERS, Staff, new_order, staff  # noqa: F401
from backend.tests.pricing_helpers import a4, ok, published_printing


def _downgrade(database: Database, revision: str) -> None:
    """Like backend/app/db/migrations.py does for upgrades: foreign keys off
    while tables with rows are rebuilt, then checked before committing."""
    with database.engine.connect() as connection:
        connection.connection.driver_connection.execute("PRAGMA foreign_keys = OFF")  # type: ignore[union-attr]
        command.downgrade(alembic_config(connection), revision)
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        connection.commit()


# --- migration 0006 ----------------------------------------------------------------------------------


def test_adjustment_triggers_are_protected_and_created(database: Database) -> None:
    assert PROTECTED_TABLE_TRIGGERS["order_adjustments"] == ORDER_ADJUSTMENT_TRIGGERS
    names = {row[0] for row in raw_query(database.path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert ORDER_ADJUSTMENT_TRIGGERS <= names
    # The Phase 5 order history protection survived the table rebuilds.
    assert PROTECTED_TABLE_TRIGGERS["order_events"] <= names


def _checks(sql: str) -> dict[str, str]:
    """CHECK constraints of one CREATE TABLE statement: name -> normalised text."""
    found = {}
    for match in re.finditer(r"CONSTRAINT (\w+) CHECK \(", sql):
        depth, start = 1, match.end()
        position = start
        while depth:
            depth += {"(": 1, ")": -1}.get(sql[position], 0)
            position += 1
        found[match.group(1)] = re.sub(r"\s+", "", sql[start : position - 1]).lower()
    return found


def test_migrated_check_constraints_match_the_models(database: Database, tmp_path: Path) -> None:
    """Alembic's autogenerate does not compare CHECK constraints, so compare
    the migrated schema with a schema built from the models directly."""
    import backend.app.models  # noqa: F401

    fresh = tmp_path / "models.db"
    engine = create_engine(f"sqlite:///{fresh}")
    Base.metadata.create_all(engine)
    engine.dispose()
    for table in ("orders", "order_lines", "order_adjustments"):
        query = f"SELECT sql FROM sqlite_master WHERE type = 'table' AND name = '{table}'"
        migrated = _checks(raw_query(database.path, query)[0][0])
        modelled = _checks(raw_query(fresh, query)[0][0])
        assert migrated == modelled, table
        assert migrated, table


def test_upgrading_keeps_phase_5_orders_unpriced(
    client: TestClient, database: Database, staff: Staff, tmp_path: Path  # noqa: F811
) -> None:
    """0005 -> 0006 through the normal startup path (verified backup first)."""
    order = new_order(client, staff.cashier)
    _downgrade(database, "0005")
    assert revision_of(database.path) == "0005"
    database.close()

    backups = tmp_path / "backups"
    ready = prepare_database(database.path, backups, app_version="test")
    try:
        assert revision_of(database.path) == HEAD
        assert list((backups / "pre-migration").glob("*.db")), "a verified backup is taken before migrating"
        lines = raw_query(
            database.path,
            "SELECT description, copies, colour_mode, service_id, subtotal_pesewas FROM order_lines ORDER BY line_no",
        )
        assert lines == [("Document A", 2, "black_white", None, None), ("Document B", 1, "colour", None, None)]
        totals = raw_query(database.path, "SELECT order_number, subtotal_pesewas, total_pesewas FROM orders")
        assert totals == [(order["order_number"], None, None)]
        assert raw_query(database.path, "SELECT count(*) FROM order_events") == [(1,)]
    finally:
        ready.database.close()


def test_downgrade_refuses_lines_without_a_colour_mode(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    service = published_printing(client, staff.owner)
    line = {"description": "Scan", "copies": 1, "colour_mode": "colour"}
    ok(client.post(ORDERS, json={"lines": [line]}, headers=staff.cashier.headers), 201)
    _downgrade(database, "0005")  # lines all have a colour mode: allowed
    apply_migrations(database.path)
    assert revision_of(database.path) == HEAD

    priced: dict[str, Any] = {
        "description": "Thesis",
        "copies": 1,
        "pricing": {"service_id": service["id"], "selections": a4(), "pages": 1, "sides": "single"},
    }
    ok(client.post(ORDERS, json={"lines": [priced]}, headers=staff.cashier.headers), 201)
    connection = sqlite3.connect(database.path)
    connection.execute("UPDATE order_lines SET colour_mode = NULL WHERE service_id IS NOT NULL")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="no colour mode"):
        _downgrade(database, "0005")
    assert revision_of(database.path) == HEAD


@pytest.mark.parametrize("trigger", sorted(ORDER_ADJUSTMENT_TRIGGERS))
def test_startup_refuses_a_database_without_an_adjustment_trigger(tmp_path: Path, trigger: str) -> None:
    db_path, backups = tmp_path / "data" / "printflow.db", tmp_path / "backups"
    prepare_database(db_path, backups, app_version="test").database.close()

    connection = sqlite3.connect(db_path)
    connection.execute(f"DROP TRIGGER {trigger}")
    connection.commit()
    connection.close()

    with pytest.raises(DatabaseStartupError, match="protection triggers are missing") as raised:
        prepare_database(db_path, backups, app_version="test")
    assert raised.value.exit_code == EXIT_DATABASE_UNUSABLE
