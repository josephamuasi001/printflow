"""Phase 12 M5: every file is linked to its order line, and staff confirm the
printer settings before a print attempt exists (migration 0014)."""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.migrations import apply_migrations
from backend.app.db.session import Database
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.db_helpers import HEAD, raw_query, revision_of
from backend.tests.order_helpers import ORDERS, Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.portal_helpers import (  # noqa: F401
    NAME,
    PHONE,
    key,
    portal,
    printing,
    submitted,
)
from backend.tests.pricing_helpers import ok
from backend.tests.test_documents_api import DOCS, stored_files, upload, uploaded
from backend.tests.test_order_pricing_database import _downgrade
from backend.tests.test_print_jobs import JOBS, attempt_body

TRIGGERS = {
    "trg_documents_no_delete",
    "trg_documents_facts_fixed",
    "trg_documents_line_same_order_insert",
    "trg_documents_line_same_order_update",
}


@pytest.fixture
def order(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return new_order(client, staff.cashier)  # line 1: 2 copies black and white; line 2: 1 copy colour


def lines(order: dict[str, Any]) -> list[str]:
    return [line["id"] for line in order["lines"]]


def fresh(client: TestClient, staff: Staff, order: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    return ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers))


def remove_line(client: TestClient, staff: Staff, order: dict[str, Any], line_id: str) -> dict[str, Any]:  # noqa: F811
    current = fresh(client, staff, order)
    return ok(
        client.post(
            f"{ORDERS}/{order['id']}/lines/{line_id}/remove",
            json={"version": current["version"], "reason": "Customer changed their mind"},
            headers=staff.cashier.headers,
        )
    )


def link(client: TestClient, who: Any, document_id: str, line_id: str) -> Any:
    return client.post(f"{DOCS}/{document_id}/line", json={"order_line_id": line_id}, headers=who.headers)


def settings_of(client: TestClient, who: Any, document_id: str) -> dict[str, Any]:
    return ok(client.get(f"{JOBS}/settings/{document_id}", headers=who.headers))


def prepared(client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings, line_id: str | None = None) -> dict[str, Any]:  # noqa: F811
    document = uploaded(client, staff.operator, order["id"], "job.pdf", h.pdf_bytes(2), line_id)
    while preparation.prepare_next(database, settings.documents_dir) is not None:
        pass
    return document


def run(database: Database, sql: str, *params: Any) -> None:
    connection = sqlite3.connect(database.path)
    try:
        connection.execute(sql, params)
        connection.commit()
    finally:
        connection.close()


# --- migration 0014 ------------------------------------------------------------------------------------


def test_upgrade_keeps_older_files_unlinked_until_staff_choose_a_line(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    document = prepared(client, staff, order, database, settings)
    # Make it a file from before 0014: no line (the guard is set aside for the setup only).
    run(database, "DROP TRIGGER trg_documents_facts_fixed")
    run(database, "UPDATE documents SET order_line_id = NULL")
    _downgrade(database, "0013")
    assert revision_of(database.path) == "0013"
    assert "order_line_id" not in {row[1] for row in raw_query(database.path, "PRAGMA table_info(documents)")}
    database.close()
    apply_migrations(database.path)
    assert revision_of(database.path) == HEAD
    names = {row[0] for row in raw_query(database.path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert TRIGGERS | {"trg_print_attempts_state"} <= names
    assert raw_query(database.path, "SELECT count(*), count(order_line_id) FROM documents") == [(1, 0)]

    # Nothing is guessed: the file must be linked before it can be printed.
    requested = settings_of(client, staff.operator, document["id"])
    assert (requested["state"], requested["source"], requested["settings"]) == ("line_required", None, None)
    body = attempt_body(client, staff.operator, document["id"])
    assert error_code(client.post(JOBS, json=body, headers=staff.operator.headers)) == (409, "line_required")
    linked = ok(link(client, staff.operator, document["id"], lines(order)[1]))
    assert linked["print_settings"]["state"] == "ready" and linked["print_settings"]["line"]["line_no"] == 2


def test_downgrade_refuses_while_files_are_linked(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))
    with pytest.raises(RuntimeError, match="documents are linked"):
        _downgrade(database, "0013")
    assert revision_of(database.path) == HEAD


def test_the_database_keeps_links_inside_one_order(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    other = new_order(client, staff.cashier)
    document = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1), lines(order)[0])
    doc_hex, other_line = uuid.UUID(document["id"]).hex, uuid.UUID(lines(other)[0]).hex
    for sql, params in (
        ("UPDATE documents SET order_line_id = ? WHERE id = ?", (other_line, doc_hex)),  # another order's line
        ("UPDATE documents SET order_line_id = ? WHERE id = ?", (uuid.uuid4().hex, doc_hex)),  # no such line
        ("UPDATE documents SET order_line_id = NULL WHERE id = ?", (doc_hex,)),  # a link is never cleared
    ):
        with pytest.raises(sqlite3.IntegrityError):
            run(database, sql, *params)
    line_1, line_2 = (uuid.UUID(line).hex for line in lines(order))
    run(database, "UPDATE documents SET order_line_id = ? WHERE id = ?", line_2, doc_hex)  # same order: allowed
    run(database, "UPDATE documents SET order_line_id = ? WHERE id = ?", line_1, doc_hex)
    # A removed file's link never changes.
    removed = uploaded(client, staff.operator, order["id"], "b.pdf", h.pdf_bytes(1), lines(order)[0])
    ok(client.post(f"{DOCS}/{removed['id']}/remove", json={"reason": "Wrong file"}, headers=staff.operator.headers))
    with pytest.raises(sqlite3.IntegrityError):
        run(database, "UPDATE documents SET order_line_id = ? WHERE id = ?", line_2, uuid.UUID(removed["id"]).hex)
    # A new link to a removed line is refused; a file already on it keeps its link.
    on_line_2 = uploaded(client, staff.operator, order["id"], "c.pdf", h.pdf_bytes(1), lines(order)[1])
    remove_line(client, staff, order, lines(order)[1])
    with pytest.raises(sqlite3.IntegrityError):
        run(database, "UPDATE documents SET order_line_id = ? WHERE id = ?", line_2, doc_hex)
    still = raw_query(database.path, f"SELECT order_line_id FROM documents WHERE id = '{uuid.UUID(on_line_2['id']).hex}'")
    assert still == [(line_2,)]


# --- uploading and linking ---------------------------------------------------------------------------


def test_every_upload_names_a_line_of_its_own_order(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, database: Database  # noqa: F811
) -> None:
    other = new_order(client, staff.cashier)
    pdf = h.pdf_bytes(1)
    no_line = client.post(
        DOCS, params={"order_id": order["id"]}, content=pdf, headers={**staff.operator.headers, "X-File-Name": "a.pdf"}
    )
    assert error_code(no_line) == (422, "validation_error")
    assert error_code(upload(client, staff.operator, order["id"], "a.pdf", pdf, lines(other)[0])) == (
        422,
        "line_not_in_order",
    )
    assert error_code(upload(client, staff.operator, order["id"], "a.pdf", pdf, str(uuid.uuid4()))) == (
        422,
        "line_not_in_order",
    )
    remove_line(client, staff, order, lines(order)[1])
    assert error_code(upload(client, staff.operator, order["id"], "a.pdf", pdf, lines(order)[1])) == (409, "line_removed")
    assert stored_files(settings) == []  # refused before anything was kept

    body = uploaded(client, staff.operator, order["id"], "Ama's notes.pdf", pdf, lines(order)[0])
    assert body["order_line_id"] == lines(order)[0]
    shown = body["print_settings"]
    assert (shown["state"], shown["source"], shown["line"]["line_no"]) == ("ready", "order_line", 1)
    # An unpriced line records copies and colour only: staff choose the rest.
    assert shown["settings"] == {
        "paper": None,
        "colour": "black_white",
        "sides": None,
        "copies": 2,
        "extras": [],
        "colour_pages": None,
        "page_count": None,
        "orientation": None,
    }
    assert shown["missing"] == ["paper", "sides"]


def test_staff_move_a_file_to_another_line_and_it_is_audited(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    other = new_order(client, staff.cashier)
    document = uploaded(client, staff.operator, order["id"], "Kofi Mensah CV.pdf", h.pdf_bytes(1), lines(order)[0])
    moved = ok(link(client, staff.operator, document["id"], lines(order)[1]))
    assert moved["order_line_id"] == lines(order)[1]
    assert moved["print_settings"]["settings"]["colour"] == "colour"
    ok(link(client, staff.operator, document["id"], lines(order)[1]))  # same line again: nothing to record
    [row] = audit_rows(database, "document.line_linked")
    assert details_of(row) == {"order_id": order["id"], "from_line_no": 1, "to_line_no": 2}
    assert "Kofi" not in (row.details or "")

    assert error_code(link(client, staff.operator, document["id"], lines(other)[0])) == (422, "line_not_in_order")
    assert error_code(link(client, staff.cashier, document["id"], lines(order)[0])) == (403, "forbidden")
    remove_line(client, staff, order, lines(order)[0])
    assert error_code(link(client, staff.operator, document["id"], lines(order)[0])) == (409, "line_removed")

    ok(client.post(f"{DOCS}/{document['id']}/remove", json={"reason": "Wrong file"}, headers=staff.operator.headers))
    assert error_code(link(client, staff.operator, document["id"], lines(order)[1])) == (409, "document_removed")


def test_files_of_a_closed_order_cannot_be_relinked(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    document = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1), lines(order)[0])
    current = fresh(client, staff, order)
    ok(client.post(f"{ORDERS}/{order['id']}/cancel", json={"version": current["version"], "reason": "Not needed"}, headers=staff.owner.headers))
    assert error_code(link(client, staff.owner, document["id"], lines(order)[1])) == (409, "order_closed")


def test_each_phone_order_file_is_linked_to_its_own_line(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(3), colour="colour", sides="double", laminate=True, copies=2)
    [summary] = ok(client.get(ORDERS, params={"source": "portal"}, headers=staff.cashier.headers))["orders"]
    order = ok(client.get(f"{ORDERS}/{summary['id']}", headers=staff.operator.headers))
    [document] = ok(client.get(DOCS, params={"order_id": order["id"]}, headers=staff.operator.headers))["documents"]
    assert document["order_line_id"] == order["lines"][0]["id"]
    shown = document["print_settings"]
    assert (shown["state"], shown["source"], shown["missing"]) == ("ready", "order_line", [])
    assert shown["settings"] == {
        "paper": "A4 · Bond",
        "colour": "colour",
        "sides": "double",
        "copies": 2,
        "extras": ["Lamination"],
        "colour_pages": None,
        "page_count": 3,
        "orientation": None,
    }
    # Operators see the settings, never prices.
    text = str(document)
    assert "pesewas" not in text and "price" not in text.replace("print_settings", "")
    assert NAME not in text and PHONE not in text


def test_older_phone_order_files_use_the_customers_stored_choices(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any], database: Database  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(2), colour="black_white", sides="single", copies=3)
    run(database, "DROP TRIGGER trg_documents_facts_fixed")
    run(database, "UPDATE documents SET order_line_id = NULL")  # as before 0014
    [document_id] = [uuid.UUID(row[0]) for row in raw_query(database.path, "SELECT id FROM documents")]
    shown = settings_of(client, staff.operator, str(document_id))
    assert (shown["state"], shown["source"], shown["line"]) == ("ready", "portal_request", None)
    assert shown["settings"] == {
        "paper": "A4 · Bond",
        "colour": "black_white",
        "sides": "single",
        "copies": 3,
        "extras": [],
        "colour_pages": None,
        "page_count": 2,
        "orientation": None,
    }


# --- confirming before printing ------------------------------------------------------------------------


def test_an_attempt_needs_a_confirmation_that_matches_the_line(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    document = prepared(client, staff, order, database, settings, lines(order)[0])
    body = attempt_body(client, staff.operator, document["id"])
    assert body["confirmed"] == {"paper": "A4", "colour": "black_white", "sides": "single", "copies": 2, "chosen_by_staff": ["paper", "sides"]}

    missing = client.post(JOBS, json={"document_id": document["id"]}, headers=staff.operator.headers)
    assert error_code(missing) == (422, "validation_error")
    for change in ({"copies": 1}, {"colour": "colour"}, {"chosen_by_staff": ["paper"]}):
        wrong = {**body, "confirmed": {**body["confirmed"], **change}}
        assert error_code(client.post(JOBS, json=wrong, headers=staff.operator.headers)) == (409, "settings_changed")
    assert raw_query(database.path, "SELECT count(*) FROM print_attempts") == [(0,)]

    created = ok(client.post(JOBS, json=body, headers=staff.operator.headers), 201)
    assert created["settings"] == {
        "source": "order_line",
        "line_no": 1,
        "paper": "A4",
        "colour": "black_white",
        "sides": "single",
        "copies": 2,
        "extras": [],
        "chosen_by_staff": ["paper", "sides"],
        "part": None,
        "pages": None,
        "grey_pages": None,
        "orientation": None,
    }
    assert created["settings_confirmed_at"] is not None
    [row] = audit_rows(database, "print_job.started")
    assert details_of(row)["copies"] == 2 and details_of(row)["chosen_by_staff"] == "paper, sides"
    assert "job.pdf" not in (row.details or "")


def test_a_changed_line_needs_a_new_check_and_old_attempts_keep_theirs(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    document = prepared(client, staff, order, database, settings, lines(order)[0])
    first_body = attempt_body(client, staff.operator, document["id"])
    first = ok(client.post(JOBS, json=first_body, headers=staff.operator.headers), 201)
    ok(client.post(f"{JOBS}/{first['id']}/confirm", json={"outcome": "cancelled", "reason": "Paper ran out"}, headers=staff.operator.headers))

    current = fresh(client, staff, order)
    ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{lines(order)[0]}",
            json={"version": current["version"], "copies": 5},
            headers=staff.cashier.headers,
        )
    )
    # The old confirmation no longer matches: staff must check again.
    assert error_code(client.post(JOBS, json=first_body, headers=staff.operator.headers)) == (409, "settings_changed")
    second = ok(client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers), 201)
    assert second["settings"]["copies"] == 5
    queue = ok(client.get(JOBS, headers=staff.operator.headers))["documents"]
    item = next(row for row in queue if row["document"]["id"] == document["id"])
    assert [a["settings"]["copies"] for a in item["attempts"]] == [5, 2]

    # The saved confirmation never changes, even with an outcome change.
    attempt_hex = uuid.UUID(second["id"]).hex
    for sql in (
        "UPDATE print_attempts SET requested_settings = '{}', outcome = 'cancelled', reason = 'abc' WHERE id = ?",
        "UPDATE print_attempts SET settings_confirmed_at = NULL, outcome = 'cancelled', reason = 'abc' WHERE id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            run(database, sql, attempt_hex)


def test_a_file_on_a_removed_line_cannot_be_printed_until_relinked(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    document = prepared(client, staff, order, database, settings, lines(order)[1])
    body = attempt_body(client, staff.operator, document["id"])
    remove_line(client, staff, order, lines(order)[1])
    shown = settings_of(client, staff.operator, document["id"])
    assert (shown["state"], shown["line"]["removed"], shown["settings"]) == ("line_removed", True, None)
    assert error_code(client.post(JOBS, json=body, headers=staff.operator.headers)) == (409, "line_removed")
    ok(link(client, staff.operator, document["id"], lines(order)[0]))
    ok(client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers), 201)


def test_older_attempts_show_no_settings(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    document = prepared(client, staff, order, database, settings, lines(order)[0])
    ok(client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers), 201)
    run(database, "DROP TRIGGER trg_print_attempts_state")
    run(database, "UPDATE print_attempts SET requested_settings = NULL, settings_confirmed_at = NULL")  # as before M5
    queue = ok(client.get(JOBS, headers=staff.operator.headers))["documents"]
    [attempt] = next(row for row in queue if row["document"]["id"] == document["id"])["attempts"]
    assert (attempt["settings"], attempt["settings_confirmed_at"]) == (None, None)


def test_settings_are_read_only_with_printing_permission(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    document = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1), lines(order)[0])
    assert client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers).status_code == 200
    assert error_code(client.get(f"{JOBS}/settings/{uuid.uuid4()}", headers=staff.operator.headers)) == (404, "not_found")
