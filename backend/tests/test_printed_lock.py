"""T1 (owner's decision, anti-theft): printing locks the money.

Only the Owner/Admin may discount, cancel or delete an order. Once a file of
an order was sent to a printer, staff can no longer change or remove its
lines; the Owner/Admin still can, always with a reason, recorded in the
order history."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.order_helpers import ORDERS, Person, Staff, details, error_code, events, get, new_order, staff  # noqa: F401
from backend.tests.test_documents_api import uploaded
from backend.tests.test_print_jobs import JOBS, attempt_body


def _send_to_printer(client: TestClient, who: Person, document_id: str) -> dict[str, Any]:
    created = client.post(JOBS, json=attempt_body(client, who, document_id), headers=who.headers)
    assert created.status_code == 201, created.text
    attempt = created.json()
    submitted = client.post(
        f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": "Microsoft Print to PDF"}, headers=who.headers
    )
    assert submitted.status_code == 200, submitted.text
    return dict(submitted.json())


def _order_with_file(client: TestClient, staff: Staff, database: Database, settings: Settings) -> tuple[dict[str, Any], str]:  # noqa: F811
    order = new_order(client, staff.cashier)
    document = uploaded(client, staff.operator, order["id"], "job.pdf", h.pdf_bytes(2))
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    return order, str(document["id"])


def _fresh(client: TestClient, who: Person, order: dict[str, Any]) -> dict[str, Any]:
    response = get(client, who, order)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _edit_copies(client: TestClient, who: Person, order: dict[str, Any], copies: int, reason: str | None) -> Any:
    line = next(line for line in order["lines"] if line["removed_at"] is None)
    body: dict[str, Any] = {"version": order["version"], "copies": copies}
    if reason is not None:
        body["reason"] = reason
    return client.patch(f"{ORDERS}/{order['id']}/lines/{line['id']}", json=body, headers=who.headers)


def _remove_line(client: TestClient, who: Person, order: dict[str, Any], reason: str | None) -> Any:
    line = [line for line in order["lines"] if line["removed_at"] is None][-1]
    body: dict[str, Any] = {"version": order["version"]}
    if reason is not None:
        body["reason"] = reason
    return client.post(f"{ORDERS}/{order['id']}/lines/{line['id']}/remove", json=body, headers=who.headers)


def test_cashier_cannot_discount_cancel_or_delete(client: TestClient, staff: Staff) -> None:  # noqa: F811
    order = new_order(client, staff.cashier)
    assert order["allowed"]["cancel"] is False
    assert order["allowed"].get("delete") is False
    version = {"version": order["version"]}
    reason = {"reason": "Customer changed their mind"}
    cancel = client.post(f"{ORDERS}/{order['id']}/cancel", json={**version, **reason}, headers=staff.cashier.headers)
    assert error_code(cancel) == (403, "forbidden")
    delete = client.post(f"{ORDERS}/{order['id']}/delete", json={**version, **reason}, headers=staff.cashier.headers)
    assert error_code(delete) == (403, "forbidden")
    discount = client.post(
        f"{ORDERS}/{order['id']}/adjustments",
        json={**version, "kind": "percent_discount", "percent": "5", "reason": "Loyal customer"},
        headers=staff.cashier.headers,
    )
    assert error_code(discount) == (403, "forbidden")
    # The Owner/Admin still can.
    owner_view = _fresh(client, staff.owner, order)
    assert owner_view["allowed"]["cancel"] is True
    assert owner_view["allowed"]["delete"] is True


def test_before_printing_cashier_can_still_change_lines(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    order, _ = _order_with_file(client, staff, database, settings)
    order = _fresh(client, staff.cashier, order)
    assert order["allowed"]["lines_locked"] is False
    changed = _edit_copies(client, staff.cashier, order, 3, None)
    assert changed.status_code == 200, changed.text


def test_after_printing_cashier_cannot_change_or_remove_lines(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    order, document_id = _order_with_file(client, staff, database, settings)
    _send_to_printer(client, staff.operator, document_id)
    order = _fresh(client, staff.cashier, order)
    assert order["allowed"]["lines_locked"] is True

    refused = _edit_copies(client, staff.cashier, order, 5, "Customer wants more")
    assert error_code(refused) == (409, "printed_locks_lines")
    refused = _remove_line(client, staff.cashier, order, "Customer wants less")
    assert error_code(refused) == (409, "printed_locks_lines")

    # Changes that do not touch the money stay open (a note on a line).
    line = order["lines"][0]
    note = client.patch(
        f"{ORDERS}/{order['id']}/lines/{line['id']}",
        json={"version": order["version"], "notes": "Staple top left", "reason": "Customer asked"},
        headers=staff.cashier.headers,
    )
    assert note.status_code == 200, note.text

    after = _fresh(client, staff.owner, order)
    assert [line["copies"] for line in after["lines"]] == [2, 1]
    assert all(line["removed_at"] is None for line in after["lines"])


def test_a_print_attempt_that_never_reached_the_printer_does_not_lock(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    order, document_id = _order_with_file(client, staff, database, settings)
    created = client.post(JOBS, json=attempt_body(client, staff.operator, document_id), headers=staff.operator.headers)
    assert created.status_code == 201, created.text  # pending: not sent to Windows yet
    order = _fresh(client, staff.cashier, order)
    assert order["allowed"]["lines_locked"] is False


def test_owner_corrects_a_printed_order_only_with_a_reason(
    client: TestClient, staff: Staff, database: Database, settings: Settings  # noqa: F811
) -> None:
    order, document_id = _order_with_file(client, staff, database, settings)
    _send_to_printer(client, staff.operator, document_id)
    order = _fresh(client, staff.owner, order)
    assert order["allowed"]["lines_locked"] is False
    assert order["allowed"]["edit_requires_reason"] is True

    assert error_code(_edit_copies(client, staff.owner, order, 4, None)) == (422, "reason_required")
    corrected = _edit_copies(client, staff.owner, order, 4, "Printed four, customer agreed")
    assert corrected.status_code == 200, corrected.text
    corrected_order = corrected.json()
    assert corrected_order["lines"][0]["copies"] == 4

    removed = _remove_line(client, staff.owner, corrected_order, "Second file not wanted")
    assert removed.status_code == 200, removed.text

    history = [e for e in events(database, order["id"]) if e.event_type in ("line_changed", "line_removed")]
    assert [(e.event_type, e.employee_id, e.reason) for e in history] == [
        ("line_changed", staff.owner.id, "Printed four, customer agreed"),
        ("line_removed", staff.owner.id, "Second file not wanted"),
    ]
    assert details(history[0])["copies"] == {"from": 2, "to": 4}
