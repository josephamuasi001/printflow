"""The audit log: same-transaction writes, append-only triggers, no secrets."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import exc, select, text

from backend.app.db.migrations import MigrationError, apply_migrations
from backend.app.db.session import Database
from backend.app.db.startup import EXIT_DATABASE_UNUSABLE, DatabaseStartupError, prepare_database
from backend.app.models.audit_log import AUDIT_LOG_TRIGGERS, AuditLog
from backend.app.services import audit
from backend.app.services.audit import AuditDetailsError
from backend.tests.auth_helpers import audit_rows, details_of, do_login, setup_owner
from backend.tests.db_helpers import HEAD, TEST_REVISION, migrations_copy, raw_query, revision_of, revision_source


def _add_entry(database: Database, action: str = "test.action") -> None:
    with database.transaction() as session:
        audit.record(session, action=action, outcome="success", details={"note": "x"})


# --- written with the action ---------------------------------------------------------


def test_entry_is_saved_with_its_transaction(database: Database) -> None:
    _add_entry(database)
    rows = audit_rows(database, "test.action")
    assert len(rows) == 1
    assert details_of(rows[0]) == {"note": "x"}


def test_rolled_back_action_leaves_no_audit_entry(database: Database) -> None:
    with pytest.raises(RuntimeError), database.transaction() as session:
        audit.record(session, action="test.rolled_back", outcome="success")
        raise RuntimeError("the action failed")
    assert audit_rows(database, "test.rolled_back") == []


# --- append-only ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET outcome = 'failure'",
        "UPDATE audit_log SET details = NULL",
        "DELETE FROM audit_log",
        "DELETE FROM audit_log WHERE action = 'test.action'",
    ],
)
def test_triggers_block_update_and_delete(database: Database, statement: str) -> None:
    _add_entry(database)
    with pytest.raises(exc.DBAPIError, match="append-only"), database.transaction() as session:
        session.execute(text(statement))
    assert len(audit_rows(database, "test.action")) == 1


def test_orm_changes_are_blocked_too(database: Database) -> None:
    _add_entry(database)
    with pytest.raises(exc.DBAPIError, match="append-only"), database.transaction() as session:
        row = session.scalar(select(AuditLog).where(AuditLog.action == "test.action"))
        assert row is not None
        row.outcome = "failure"  # flushed at commit -> trigger aborts


def test_details_must_be_valid_json(database: Database) -> None:
    with pytest.raises(exc.IntegrityError), database.transaction() as session:
        session.execute(
            text(
                "INSERT INTO audit_log (id, occurred_at, action, outcome, details) "
                "VALUES ('00000000000000000000000000000001', '2026-12-14 09:00:00.000000', 'x', 'success', 'not json')"
            )
        )


# --- secrets are refused ----------------------------------------------------------------


@pytest.mark.parametrize(
    "key", ["password", "new_password", "session_token", "token", "password_hash", "recovery_code", "username", "Secret"]
)
def test_secret_looking_keys_are_rejected(database: Database, key: str) -> None:
    with pytest.raises(AuditDetailsError), database.transaction() as session:
        audit.record(session, action="test.secret", outcome="success", details={key: "value"})
    assert audit_rows(database, "test.secret") == []


@pytest.mark.parametrize("value", [{"nested": 1}, ["a"], 1.5, "x" * 201])
def test_only_short_plain_values_are_accepted(database: Database, value: object) -> None:
    with pytest.raises(AuditDetailsError), database.transaction() as session:
        audit.record(session, action="test.value", outcome="success", details={"note": value})  # type: ignore[dict-item]


def test_unknown_username_is_not_recorded(client: TestClient, database: Database) -> None:
    """People sometimes type their password into the username box."""
    setup_owner(client)
    typed = "my-real-password-99"
    do_login(client, typed, "whatever-else-123")
    row = audit_rows(database, "auth.login")[-1]
    assert details_of(row) == {"reason": "unknown_account"}
    assert row.actor_employee_id is None and row.target_id is None
    everything = repr([(r.action, r.target_type, r.target_id, r.details) for r in audit_rows(database)])
    assert typed not in everything


# --- trigger protection is checked by migrations and at startup ---------------------------

REBUILD_AUDIT_FORGETTING_TRIGGERS = revision_source(
    TEST_REVISION,
    HEAD,
    "with op.batch_alter_table('audit_log', recreate='always') as batch:\n"
    "    batch.add_column(sa.Column('note', sa.String(50), nullable=True))",
)


def test_migration_that_drops_audit_triggers_is_rolled_back(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "printflow.db"
    apply_migrations(db_path)
    scripts = migrations_copy(tmp_path, {"t001_rebuild.py": REBUILD_AUDIT_FORGETTING_TRIGGERS})

    with pytest.raises(MigrationError, match="audit_log protection triggers"):
        apply_migrations(db_path, scripts)

    assert revision_of(db_path) == HEAD
    triggers = {row[0] for row in raw_query(db_path, "SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert AUDIT_LOG_TRIGGERS <= triggers


def test_startup_refuses_a_database_without_audit_triggers(tmp_path: Path) -> None:
    db_path, backups = tmp_path / "data" / "printflow.db", tmp_path / "backups"
    prepare_database(db_path, backups, app_version="test").database.close()

    connection = sqlite3.connect(db_path)
    connection.execute("DROP TRIGGER trg_audit_log_no_delete")
    connection.commit()
    connection.close()

    with pytest.raises(DatabaseStartupError, match="audit_log protection triggers") as raised:
        prepare_database(db_path, backups, app_version="test")
    assert raised.value.exit_code == EXIT_DATABASE_UNUSABLE
