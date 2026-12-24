"""Order creation, the status workflow, cancellation and history."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.tests.order_helpers import (  # noqa: F401
    ORDERS,
    Staff,
    details,
    error_code,
    events,
    get,
    move,
    moved,
    new_customer,
    new_order,
    skip_complete_rule,
    staff,
)

# These tests are about status moves, not G5's "printed and fully paid" rule.
pytestmark = pytest.mark.usefixtures("skip_complete_rule")

# --- creating --------------------------------------------------------------------------------


def test_create_order_with_two_document_lines(client: TestClient, database: Database, staff: Staff) -> None:
    customer_id = new_customer(client, staff.cashier)
    response = client.post(
        ORDERS,
        json={
            "customer_id": customer_id,
            "customer_notes": "  Please staple each copy.  ",
            "is_urgent": True,
            "lines": [
                {"description": "  Document   A ", "copies": 2, "colour_mode": "black_white"},
                {"description": "Document B", "copies": 1, "colour_mode": "colour", "notes": "Print page 3 only"},
            ],
        },
        headers=staff.cashier.headers,
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    order = response.json()
    assert (order["status"], order["status_label"], order["version"]) == ("received", "Received", 1)
    assert order["is_urgent"] is True and order["due_date"] is None
    assert order["customer"] == {"id": customer_id, "full_name": "Ama Owusu", "phone": "024 123 4567", "is_active": True}
    assert order["walk_in_name"] is None
    assert order["customer_notes"] == "Please staple each copy."
    assert order["created_by"] == {"id": str(staff.cashier.id), "full_name": "Kofi Mensah"}
    lines = [(l["line_no"], l["description"], l["copies"], l["colour_mode"], l["colour_mode_label"], l["notes"]) for l in order["lines"]]
    assert lines == [
        (1, "Document A", 2, "black_white", "Black and white", None),
        (2, "Document B", 1, "colour", "Colour", "Print page 3 only"),
    ]
    assert order["allowed"] == {
        "edit": True,
        "edit_requires_reason": False,
        "cancel": False,  # T1: only the Owner/Admin cancels
        "statuses": [{"status": "in_progress", "label": "In progress", "reason_required": False}],
        "accept": False,
        "delete": False,  # T1: only the Owner/Admin deletes
        "lines_locked": False,
        "reject": False,
    }
    (created,) = events(database, order["id"])
    assert (created.event_type, created.to_status, created.employee_id) == ("created", "received", staff.cashier.id)
    assert details(created) == {"lines": 2, "priced_lines": 0, "walk_in": False, "is_urgent": True, "due_date": None}


def test_walk_in_orders(client: TestClient, staff: Staff) -> None:
    named = new_order(client, staff.cashier, walk_in_name="  Yaw  ")
    assert (named["customer"], named["walk_in_name"]) == (None, "Yaw")
    anonymous = new_order(client, staff.cashier)
    assert (anonymous["customer"], anonymous["walk_in_name"]) == (None, None)


def test_owner_can_create_orders_operator_cannot(client: TestClient, staff: Staff) -> None:
    assert new_order(client, staff.owner)["status"] == "received"
    refused = client.post(ORDERS, json={"lines": [{"description": "X", "copies": 1, "colour_mode": "colour"}]}, headers=staff.operator.headers)
    assert error_code(refused) == (403, "forbidden")


# --- the normal path ----------------------------------------------------------------------------


def test_received_to_collected(client: TestClient, database: Database, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    order = moved(client, staff.operator, order, "in_progress")
    assert order["allowed"]["statuses"] == [
        {"status": "ready_for_pickup", "label": "Ready for pickup", "reason_required": False},
        {"status": "received", "label": "Received", "reason_required": True},
    ]
    order = moved(client, staff.operator, order, "ready_for_pickup")
    assert order["collected_at"] is None
    order = moved(client, staff.cashier, order, "collected")
    assert (order["status"], order["version"]) == ("collected", 4)
    assert order["collected_at"] is not None
    # C2: this test order was never priced or paid, so it can still be deleted.
    assert order["allowed"] == {
        "edit": False,
        "edit_requires_reason": False,
        "cancel": False,
        "statuses": [],
        "accept": False,
        "delete": False,  # T1: a cashier's view; only the Owner/Admin deletes
        "lines_locked": False,
        "reject": False,
    }

    steps = [(e.event_type, e.from_status, e.to_status) for e in events(database, order["id"])]
    assert steps == [
        ("created", None, "received"),
        ("status_changed", "received", "in_progress"),
        ("status_changed", "in_progress", "ready_for_pickup"),
        ("status_changed", "ready_for_pickup", "collected"),
    ]


def test_operator_cannot_hand_over_or_cancel(client: TestClient, staff: Staff) -> None:
    order = moved(client, staff.operator, moved(client, staff.operator, new_order(client, staff.cashier), "in_progress"), "ready_for_pickup")
    assert {"status": "collected", "label": "Collected", "reason_required": False} not in order["allowed"]["statuses"]
    assert error_code(move(client, staff.operator, order, "collected")) == (403, "forbidden")
    cancel = client.post(f"{ORDERS}/{order['id']}/cancel", json={"version": order["version"], "reason": "No"}, headers=staff.operator.headers)
    assert error_code(cancel) == (403, "forbidden")


# --- going back needs a reason ----------------------------------------------------------------------


def test_moving_back_requires_a_reason(client: TestClient, database: Database, staff: Staff) -> None:
    order = moved(client, staff.operator, new_order(client, staff.cashier), "in_progress")
    assert error_code(move(client, staff.operator, order, "received")) == (422, "reason_required")
    assert error_code(move(client, staff.operator, order, "received", "  ")) == (422, "reason_required")
    assert error_code(move(client, staff.operator, order, "received", "no")) == (422, "invalid_reason")
    order = moved(client, staff.operator, order, "received", "Started   the wrong file")
    assert order["status"] == "received"

    order = moved(client, staff.operator, moved(client, staff.operator, order, "in_progress"), "ready_for_pickup")
    assert error_code(move(client, staff.operator, order, "in_progress")) == (422, "reason_required")
    order = moved(client, staff.operator, order, "in_progress", "Page 4 printed faintly, reprint")
    reasons = [e.reason for e in events(database, order["id"]) if e.reason]
    assert reasons == ["Started the wrong file", "Page 4 printed faintly, reprint"]


@pytest.mark.parametrize(
    "path, target",
    [
        ([], "ready_for_pickup"),
        ([], "collected"),
        ([], "received"),
        (["in_progress"], "collected"),
        (["in_progress"], "in_progress"),
    ],
)
def test_invalid_transitions(client: TestClient, staff: Staff, path: list[str], target: str) -> None:
    order = new_order(client, staff.cashier)
    for step in path:
        order = moved(client, staff.cashier, order, step)
    assert error_code(move(client, staff.owner, order, target, "trying anyway")) == (409, "invalid_transition")


def test_status_endpoint_cannot_cancel(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    response = move(client, staff.owner, order, "cancelled", "Customer left")
    assert error_code(response) == (409, "invalid_transition")
    assert "Cancel order" in response.json()["error"]["message"]


def test_unknown_status_is_rejected(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    response = move(client, staff.owner, order, "lost")
    assert error_code(response) == (422, "validation_error")


# --- undoing a collection -----------------------------------------------------------------------------


def _collected(client: TestClient, staff: Staff) -> dict[str, Any]:
    order = new_order(client, staff.cashier)
    for step in ("in_progress", "ready_for_pickup", "collected"):
        order = moved(client, staff.cashier, order, step)
    return order


def test_only_owner_can_undo_a_collection(client: TestClient, staff: Staff) -> None:
    order = _collected(client, staff)
    assert error_code(move(client, staff.cashier, order, "ready_for_pickup", "Marked by mistake")) == (403, "forbidden")
    owner_view = get(client, staff.owner, order).json()
    assert owner_view["allowed"]["statuses"] == [
        {"status": "ready_for_pickup", "label": "Ready for pickup", "reason_required": True}
    ]
    assert error_code(move(client, staff.owner, order, "ready_for_pickup")) == (422, "reason_required")
    undone = moved(client, staff.owner, order, "ready_for_pickup", "Marked collected by mistake")
    assert (undone["status"], undone["collected_at"]) == ("ready_for_pickup", None)


# --- cancelling ------------------------------------------------------------------------------------------


def _cancel(client: TestClient, who: Any, order: dict[str, Any], reason: Any = "Customer cancelled") -> Any:
    body: dict[str, Any] = {"version": order["version"]}
    if reason is not None:
        body["reason"] = reason
    return client.post(f"{ORDERS}/{order['id']}/cancel", json=body, headers=who.headers)


def test_cancel_requires_a_reason(client: TestClient, database: Database, staff: Staff) -> None:
    order = moved(client, staff.operator, new_order(client, staff.cashier), "in_progress")
    assert error_code(_cancel(client, staff.owner, order, None)) == (422, "validation_error")
    assert error_code(_cancel(client, staff.owner, order, "   ")) == (422, "reason_required")
    assert error_code(_cancel(client, staff.owner, order, "x")) == (422, "invalid_reason")

    response = _cancel(client, staff.owner, order, "Customer no longer needs it")
    assert response.status_code == 200
    cancelled = response.json()
    assert (cancelled["status"], cancelled["cancel_reason"]) == ("cancelled", "Customer no longer needs it")
    assert cancelled["cancelled_at"] is not None
    assert cancelled["allowed"] == {
        "edit": False,
        "edit_requires_reason": False,
        "cancel": False,
        "statuses": [],
        "accept": False,
        "delete": True,  # C2: a cancelled, unpaid order can be deleted (by the Owner/Admin)
        "lines_locked": False,
        "reject": False,
    }
    last = events(database, order["id"])[-1]
    assert (last.event_type, last.from_status, last.to_status, last.reason) == (
        "cancelled",
        "in_progress",
        "cancelled",
        "Customer no longer needs it",
    )


def test_cancelled_and_collected_orders_are_final(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    cancelled = _cancel(client, staff.owner, order).json()
    assert error_code(_cancel(client, staff.owner, cancelled)) == (409, "invalid_transition")
    for target in ("received", "in_progress", "ready_for_pickup", "collected"):
        assert error_code(move(client, staff.owner, cancelled, target, "reopen it")) == (409, "invalid_transition")
    collected = _collected(client, staff)
    assert error_code(_cancel(client, staff.owner, collected)) == (409, "invalid_transition")


def test_owner_can_cancel(client: TestClient, staff: Staff) -> None:
    assert _cancel(client, staff.owner, new_order(client, staff.cashier)).json()["status"] == "cancelled"


# --- two people at once ------------------------------------------------------------------------------------


def test_stale_version_is_refused(client: TestClient, staff: Staff) -> None:
    order = new_order(client, staff.cashier)
    moved(client, staff.operator, order, "in_progress")  # someone else moves it first
    assert error_code(move(client, staff.cashier, order, "in_progress")) == (409, "invalid_transition")
    current = get(client, staff.cashier, order).json()
    stale = dict(current, version=current["version"] - 1)
    assert error_code(move(client, staff.cashier, stale, "ready_for_pickup")) == (409, "order_changed")
    assert error_code(_cancel(client, staff.owner, stale)) == (409, "order_changed")
    assert get(client, staff.cashier, order).json()["status"] == "in_progress"


@pytest.mark.parametrize("version", [0, -1, "2", 1.5, None])
def test_bad_version_values(client: TestClient, staff: Staff, version: Any) -> None:
    order = new_order(client, staff.cashier)
    response = client.post(
        f"{ORDERS}/{order['id']}/status", json={"to_status": "in_progress", "version": version}, headers=staff.cashier.headers
    )
    assert error_code(response) == (422, "validation_error")


# --- history -------------------------------------------------------------------------------------------------


def test_history_lists_who_did_what(client: TestClient, staff: Staff) -> None:
    order = moved(client, staff.operator, new_order(client, staff.cashier), "in_progress")
    order = moved(client, staff.operator, order, "received", "Wrong document started")
    response = client.get(f"{ORDERS}/{order['id']}/history", headers=staff.operator.headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    history = response.json()["events"]
    assert [(e["event_type"], e["employee"]["full_name"], e["reason"]) for e in history] == [
        ("created", "Kofi Mensah", None),
        ("status_changed", "Esi Asante", None),
        ("status_changed", "Esi Asante", "Wrong document started"),
    ]
    assert history[0]["details"] == {"lines": 2, "priced_lines": 0, "walk_in": True, "is_urgent": False, "due_date": None}


def test_unknown_order(client: TestClient, staff: Staff) -> None:
    missing = {"id": str(uuid.uuid4()), "version": 1}
    assert error_code(get(client, staff.cashier, missing)) == (404, "not_found")
    assert error_code(move(client, staff.cashier, missing, "in_progress")) == (404, "not_found")
    assert error_code(client.get(f"{ORDERS}/{missing['id']}/history", headers=staff.cashier.headers)) == (404, "not_found")
    assert client.get(f"{ORDERS}/not-a-uuid", headers=staff.cashier.headers).status_code == 422
