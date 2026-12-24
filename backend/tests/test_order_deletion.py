"""C2: unwanted, unpaid orders can be deleted, and the audit log shows it.

Deleting marks the order (who, when, why): it leaves the orders list, the
dashboard, the reports and the payments list, but nothing is erased. Only
orders with no payment may be deleted (owner's decision), by the Owner/Admin
only (T1, owner's decision). The database itself refuses deleting a paid order, changing a
deletion, and taking a payment on a deleted order.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import ORDERS, Staff, error_code, events, new_order, staff  # noqa: F401
from backend.tests.pricing_helpers import ok
from backend.tests.test_payments import pay, printing, priced_order  # noqa: F401


def _delete(client: TestClient, who: Any, order: dict[str, Any], reason: str | None = "Customer never came back") -> Any:
    return client.post(f"{ORDERS}/{order['id']}/delete", json={"version": order["version"], "reason": reason}, headers=who.headers)


def _listed(client: TestClient, who: Any, **params: Any) -> list[str]:
    return [o["id"] for o in ok(client.get(ORDERS, params={"status": [], **params}, headers=who.headers))["orders"]]


def test_an_unwanted_order_is_deleted_and_logged(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    order = new_order(client, staff.cashier, walk_in_name="Yaw")
    assert order["allowed"]["delete"] is False, "T1: a cashier may not delete"
    owner_view = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    assert owner_view["allowed"]["delete"] is True
    deleted = ok(_delete(client, staff.owner, order))
    assert deleted["status"] == "cancelled", "an open order is cancelled with the same reason"
    assert deleted["deleted"]["reason"] == "Customer never came back"
    assert deleted["deleted"]["deleted_by"]["full_name"]
    assert deleted["allowed"]["delete"] is False

    (row,) = audit_rows(database, "orders.order_deleted")
    assert details_of(row) == {
        "order_number": order["order_number"],
        "status_before": "received",
        "reason": "Customer never came back",
    }
    assert [e.event_type for e in events(database, order["id"])] == ["created", "cancelled"], "history kept"

    # Hidden from the lists; the Owner can still find it.
    assert order["id"] not in _listed(client, staff.cashier)
    assert order["id"] not in _listed(client, staff.owner)
    assert order["id"] in _listed(client, staff.owner, include_deleted="true")
    assert order["id"] not in _listed(client, staff.cashier, include_deleted="true"), "only the Owner sees deleted orders"
    summary = ok(client.get(ORDERS, params={"status": [], "include_deleted": "true"}, headers=staff.owner.headers))["orders"][0]
    assert summary["deleted"] is True
    today = ok(client.get("/api/v1/dashboard/today", headers=staff.owner.headers))
    assert all(o["order_id"] != order["id"] for o in today["recent_orders"])


def test_a_paid_order_is_never_deleted(
    client: TestClient, staff: Staff, priced_order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    assert pay(client, staff.cashier, priced_order["id"], "cash", "1.00").status_code == 201
    order = ok(client.get(f"{ORDERS}/{priced_order['id']}", headers=staff.cashier.headers))
    assert order["allowed"]["delete"] is False
    assert error_code(_delete(client, staff.owner, order)) == (409, "order_has_payments")
    assert audit_rows(database, "orders.order_deleted") == []

    # Even straight in the database.
    with sqlite3.connect(settings.database_path) as connection, pytest.raises(sqlite3.IntegrityError, match="payment"):
        connection.execute(
            "UPDATE orders SET deleted_at = '2026-12-21T10:00:00.000000', delete_reason = 'x', "
            "deleted_by_employee_id = created_by_employee_id WHERE id = ?",
            (priced_order["id"].replace("-", ""),),
        )


def test_deletion_rules_held_by_the_database(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    order = new_order(client, staff.cashier)
    ok(_delete(client, staff.owner, order))
    key = order["id"].replace("-", "")
    with database.engine.begin() as connection:
        with pytest.raises(Exception, match="stays deleted"):
            connection.execute(text("UPDATE orders SET delete_reason = 'changed' WHERE id = :id"), {"id": key})
    with database.engine.begin() as connection:
        with pytest.raises(Exception, match="stays deleted"):
            connection.execute(text("UPDATE orders SET deleted_at = NULL, deleted_by_employee_id = NULL, delete_reason = NULL WHERE id = :id"), {"id": key})


def test_deleting_needs_a_reason_and_the_right_person(client: TestClient, staff: Staff) -> None:  # noqa: F811
    order = new_order(client, staff.cashier)
    assert error_code(_delete(client, staff.owner, order, reason="  "))[0] == 422
    assert error_code(_delete(client, staff.operator, order))[0] == 403
    assert error_code(_delete(client, staff.cashier, order))[0] == 403  # T1
    deleted = ok(_delete(client, staff.owner, order))
    assert error_code(_delete(client, staff.owner, deleted))[0] in (409, 422)


def test_a_deleted_order_takes_no_payment(client: TestClient, staff: Staff, priced_order: dict[str, Any]) -> None:  # noqa: F811
    ok(_delete(client, staff.owner, priced_order))
    response = pay(client, staff.cashier, priced_order["id"], "cash", "1.00")
    assert response.status_code in (409, 422) and response.json()["error"]["code"] == "order_deleted"
