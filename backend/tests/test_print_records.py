"""T2 (owner's decision, anti-theft): every print job records what it was
for, and reprints are free but always recorded, with a reason.

The service decides what is a reprint (the same file, or the same part of
it, was already sent to a printer); staff never choose. The record is fixed
by a database trigger (migration 0017)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models.print_attempt import PrintAttempt
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import Person, Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.test_documents_api import uploaded
from backend.tests.test_order_pricing_database import _downgrade
from backend.tests.test_payments import printing, priced_order  # noqa: F401
from backend.tests.test_print_jobs import JOBS, attempt_body


def _file(client: TestClient, staff: Staff, database: Database, settings: Settings, order: dict[str, Any]) -> str:  # noqa: F811
    document = uploaded(client, staff.operator, order["id"], "job.pdf", h.pdf_bytes(2))
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    return str(document["id"])


def _start(client: TestClient, who: Person, document_id: str, reason: str | None = None) -> Any:
    body = attempt_body(client, who, document_id)
    if reason is not None:
        body["reprint_reason"] = reason
    return client.post(JOBS, json=body, headers=who.headers)


def _sent(client: TestClient, who: Person, attempt_id: str) -> dict[str, Any]:
    response = client.post(f"{JOBS}/{attempt_id}/submitted", json={"printer_name": "Office printer"}, headers=who.headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _already_sent(client: TestClient, who: Person, document_id: str) -> list[str]:
    return list(client.get(f"{JOBS}/settings/{document_id}", headers=who.headers).json()["already_sent"])


def _row(database: Database, attempt_id: str) -> PrintAttempt:
    with database.read() as session:
        row = session.scalar(select(PrintAttempt).where(PrintAttempt.id == uuid.UUID(attempt_id)))
        assert row is not None
        session.expunge(row)
        return row


def test_the_first_print_records_line_pages_copies_and_the_line_price(
    client: TestClient, staff: Staff, database: Database, settings: Settings, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, priced_order)
    assert _already_sent(client, staff.operator, document_id) == []

    created = _start(client, staff.operator, document_id)
    assert created.status_code == 201, created.text
    assert (created.json()["print_kind"], created.json()["pages"], created.json()["copies"]) == (None, 2, 1)
    sent = _sent(client, staff.operator, created.json()["id"])
    assert sent["print_kind"] == "order" and sent["reprint_reason"] is None
    assert "line_value_pesewas" not in sent, "no prices on the print-jobs API"

    row = _row(database, sent["id"])
    line = priced_order["lines"][0]
    assert str(row.order_line_id) == line["id"]
    assert row.line_value_pesewas == line["price"]["subtotal_pesewas"]
    assert _already_sent(client, staff.operator, document_id) == ["file"]


def test_an_unpriced_line_records_no_value(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, new_order(client, staff.cashier))
    sent = _sent(client, staff.operator, _start(client, staff.operator, document_id).json()["id"])
    row = _row(database, sent["id"])
    assert (row.print_kind, row.line_value_pesewas) == ("order", None)


def test_printing_again_is_a_free_reprint_and_needs_a_reason(
    client: TestClient, staff: Staff, database: Database, settings: Settings, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, priced_order)
    first = _sent(client, staff.operator, _start(client, staff.operator, document_id).json()["id"])
    client.post(f"{JOBS}/{first['id']}/confirm", json={"outcome": "failed", "reason": "Paper jam"}, headers=staff.operator.headers)

    assert error_code(_start(client, staff.operator, document_id)) == (422, "reprint_reason_required")
    assert error_code(_start(client, staff.operator, document_id, "  ")) == (422, "reprint_reason_required")
    assert error_code(_start(client, staff.operator, document_id, "ok")) == (422, "invalid_reprint_reason")

    again = _start(client, staff.cashier, document_id, "  Paper   jam on page 2 ")
    assert again.status_code == 201, again.text
    assert again.json()["reprint_reason"] == "Paper jam on page 2"
    sent = _sent(client, staff.cashier, again.json()["id"])
    assert sent["print_kind"] == "reprint"
    row = _row(database, sent["id"])
    assert (row.line_value_pesewas, str(row.employee_id)) == (None, str(staff.cashier.id)), "reprints are free"

    (started,) = [r for r in audit_rows(database, "print_job.started") if r.target_id == sent["id"]]
    assert details_of(started)["reprint"] is True
    assert details_of(started)["reprint_reason"] == "Paper jam on page 2"
    submitted = [r for r in audit_rows(database, "print_job.submitted") if r.target_id == sent["id"]]
    assert details_of(submitted[0])["print_kind"] == "reprint"


def test_an_attempt_never_sent_does_not_make_the_next_one_a_reprint(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, new_order(client, staff.cashier))
    abandoned = _start(client, staff.operator, document_id).json()
    client.post(f"{JOBS}/{abandoned['id']}/confirm", json={"outcome": "cancelled"}, headers=staff.operator.headers)
    assert _already_sent(client, staff.operator, document_id) == []
    sent = _sent(client, staff.operator, _start(client, staff.operator, document_id).json()["id"])
    assert sent["print_kind"] == "order"


def test_two_attempts_started_together_count_the_order_once(
    client: TestClient, staff: Staff, database: Database, settings: Settings, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, priced_order)
    one = _start(client, staff.operator, document_id).json()
    two = _start(client, staff.cashier, document_id).json()
    assert _sent(client, staff.operator, one["id"])["print_kind"] == "order"
    late = _sent(client, staff.cashier, two["id"])
    assert (late["print_kind"], late["reprint_reason"]) == ("reprint", None), "shown to the owner as a reprint without a reason"
    assert _row(database, late["id"]).line_value_pesewas is None


def test_the_database_keeps_print_records_fixed(
    client: TestClient, staff: Staff, database: Database, settings: Settings, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, priced_order)
    pending = _start(client, staff.operator, document_id).json()
    key = pending["id"].replace("-", "")
    fixed = "a print record cannot change"
    # Each change rides on a move the older state trigger allows, so only the T2 trigger refuses it.
    send = "outcome = 'submitted', submitted_at = created_at"
    for change in ("pages = 1", "copies = 5", "reprint_reason = 'covering up'", "order_line_id = NULL"):
        with database.engine.begin() as connection, pytest.raises(Exception, match=fixed):
            connection.execute(text(f"UPDATE print_attempts SET {change}, {send} WHERE id = :id"), {"id": key})
    # The kind and value are written only with the move to 'submitted'.
    with database.engine.begin() as connection, pytest.raises(Exception, match=fixed):
        connection.execute(
            text("UPDATE print_attempts SET print_kind = 'order', outcome = 'cancelled', confirmed_at = created_at WHERE id = :id"),
            {"id": key},
        )

    _sent(client, staff.operator, pending["id"])
    for change in ("print_kind = 'reprint'", "line_value_pesewas = 0", "line_value_pesewas = NULL", "pages = 3"):
        with database.engine.begin() as connection, pytest.raises(Exception, match=fixed):
            connection.execute(
                text(f"UPDATE print_attempts SET {change}, outcome = 'printed', confirmed_at = submitted_at WHERE id = :id"),
                {"id": key},
            )
    with database.engine.begin() as connection, pytest.raises(Exception, match="permanent"):
        connection.execute(text("DELETE FROM print_attempts WHERE id = :id"), {"id": key})


def test_migration_keeps_old_attempts_and_refuses_to_downgrade_once_used(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    document_id = _file(client, staff, database, settings, new_order(client, staff.cashier))
    query = text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'print_attempts'")
    _downgrade(database, "0016")
    with database.engine.begin() as connection:
        old = {name: sql for name, sql in connection.execute(query)}
    assert set(old) == {"trg_print_attempts_no_delete", "trg_print_attempts_state"}
    assert "requested_settings" in old["trg_print_attempts_state"], "0014's version (settings fixed)"
    from backend.app.db.migrations import apply_migrations

    apply_migrations(settings.database_path)
    with database.engine.begin() as connection:
        new = {name: sql for name, sql in connection.execute(query)}
    assert set(new) == set(old) | {"trg_print_attempts_record_fixed"}
    assert {name: new[name] for name in old} == old, "the older triggers come back word for word"

    _sent(client, staff.operator, _start(client, staff.operator, document_id).json()["id"])
    with pytest.raises(Exception, match="refusing to downgrade"):
        _downgrade(database, "0016")
