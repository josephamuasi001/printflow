"""Phase 9: partial payments, cash change, receipts and financial locks."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from backend.app.db.session import Database
from backend.app.models.payment import Payment
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import (  # noqa: F401
    ORDERS,
    Staff,
    error_code,
    move,
    moved,
    new_order,
    open_shift,
    payment_body,
    staff,
)
from backend.tests.pricing_helpers import a4, ok, published_printing

PAYMENTS = "/api/v1/payments"


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return published_printing(client, staff.owner)


@pytest.fixture
def priced_order(client: TestClient, staff: Staff, printing: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    line = {
        "description": "Thesis",
        "copies": 1,
        "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 100, "sides": "single"},
    }
    return ok(client.post(ORDERS, json={"lines": [line]}, headers=staff.cashier.headers), 201)


def pay(client: TestClient, who: Any, order_id: str, method: str, amount: str):
    return client.post(
        f"{PAYMENTS}/orders/{order_id}",
        json=payment_body(client, who, method, amount),
        headers=who.headers,
    )


def test_partial_payment_cash_change_collection_and_receipt(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order = priced_order
    first = pay(client, staff.cashier, order["id"], "mobile_money", "20.00")
    assert first.status_code == 201, first.text
    first_data = first.json()
    assert first_data["order"]["balance_due_pesewas"] == 5000
    assert first_data["payments"][0]["applied_pesewas"] == 2000

    # G5 (owner's decision A): an order with a balance cannot be completed.
    order = moved(client, staff.cashier, order, "in_progress")
    refused = move(client, staff.cashier, order, "ready_for_pickup")
    assert error_code(refused) == (409, "not_ready_to_complete")
    assert "full payment" in refused.json()["error"]["message"]
    due = client.get(f"{PAYMENTS}/orders", headers=staff.cashier.headers)
    assert due.status_code == 200
    row = next(item for item in due.json()["orders"] if item["order_id"] == order["id"])
    assert row["balance_due_pesewas"] == 5000

    assert error_code(pay(client, staff.cashier, order["id"], "bank_transfer", "60.00")) == (
        409,
        "noncash_overpayment",
    )
    second = pay(client, staff.cashier, order["id"], "cash", "60.00")
    assert second.status_code == 201, second.text
    history = second.json()
    assert history["order"]["balance_due_pesewas"] == 0
    assert [payment["applied_pesewas"] for payment in history["payments"]] == [2000, 5000]
    cash = history["payments"][1]
    assert (cash["received_pesewas"], cash["change_pesewas"], cash["balance_after_pesewas"]) == (6000, 1000, 0)

    receipt_response = client.post(f"{PAYMENTS}/{cash['id']}/receipt", headers=staff.cashier.headers)
    assert receipt_response.status_code == 200, receipt_response.text
    receipt = receipt_response.json()
    assert receipt["order_number"] == order["order_number"]
    assert (receipt["received"], receipt["change"], receipt["applied"]) == ("60.00", "10.00", "50.00")
    assert (receipt["balance_before"], receipt["balance_after"]) == ("50.00", "0.00")
    assert receipt["total"] == "70.00"
    assert [row.action for row in audit_rows(database) if row.action in {"payment.recorded", "receipt.issued"}] == [
        "payment.recorded",
        "payment.recorded",
        "receipt.issued",
    ]
    assert details_of(audit_rows(database, "payment.recorded")[0])["method"] == "mobile_money"

    # Fully paid (and nothing to print): now it can be completed and collected.
    order = moved(client, staff.cashier, ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers)), "ready_for_pickup")
    assert moved(client, staff.cashier, order, "collected")["status"] == "collected"


def test_payment_locks_total_edits_and_cancellation_keeps_history(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order = priced_order
    assert pay(client, staff.cashier, order["id"], "cash", "5.00").status_code == 201
    line = order["lines"][0]
    changed = client.patch(
        f"{ORDERS}/{order['id']}/lines/{line['id']}",
        json={"version": order["version"], "copies": 2},
        headers=staff.cashier.headers,
    )
    assert error_code(changed) == (409, "payment_locks_price")
    adjustment = client.post(
        f"{ORDERS}/{order['id']}/adjustments",
        json={"version": order["version"], "kind": "percent_discount", "percent": "5", "reason": "Correction"},
        headers=staff.owner.headers,  # T1: Owner/Admin only
    )
    assert error_code(adjustment) == (409, "payment_locks_price")

    cancelled = client.post(
        f"{ORDERS}/{order['id']}/cancel",
        json={"version": order["version"], "reason": "Customer cancelled"},
        headers=staff.owner.headers,  # T1: Owner/Admin only
    )
    assert cancelled.status_code == 200, cancelled.text
    history = client.get(f"{PAYMENTS}/orders/{order['id']}", headers=staff.cashier.headers)
    assert history.status_code == 200
    assert len(history.json()["payments"]) == 1
    assert history.json()["order"]["status"] == "cancelled"


def test_payment_routes_require_cashier_payment_and_receipt_permissions(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order = priced_order
    assert error_code(client.get(f"{PAYMENTS}/orders", headers=staff.operator.headers)) == (403, "forbidden")
    assert error_code(pay(client, staff.operator, order["id"], "cash", "1.00")) == (403, "forbidden")

    created = pay(client, staff.cashier, order["id"], "cash", "1.00")
    assert created.status_code == 201
    payment_id = created.json()["payments"][0]["id"]
    assert error_code(
        client.post(f"{PAYMENTS}/{payment_id}/receipt", headers=staff.operator.headers)
    ) == (403, "forbidden")


def test_retried_payment_request_is_idempotent(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    key = str(uuid.uuid4())
    body = {"method": "cash", "amount": "5.00", "idempotency_key": key}
    open_shift(client, staff.cashier)
    path = f"{PAYMENTS}/orders/{priced_order['id']}"
    first = client.post(path, json=body, headers=staff.cashier.headers)
    retry = client.post(path, json=body, headers=staff.cashier.headers)
    assert first.status_code == retry.status_code == 201
    assert first.json()["payments"][0]["id"] == retry.json()["payments"][0]["id"]
    assert len(retry.json()["payments"]) == 1
    assert len(audit_rows(database, "payment.recorded")) == 1

    conflict = client.post(path, json={**body, "amount": "6.00"}, headers=staff.cashier.headers)
    assert error_code(conflict) == (409, "idempotency_conflict")


def test_unpriced_orders_and_immutable_payment_history(
    client: TestClient, database: Database, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    unpriced = new_order(client, staff.cashier)
    assert error_code(pay(client, staff.cashier, unpriced["id"], "cash", "1.00")) == (409, "order_not_priced")

    created = pay(client, staff.cashier, priced_order["id"], "cash", "1.00")
    assert created.status_code == 201
    payment_id = created.json()["payments"][0]["id"]
    with pytest.raises(IntegrityError):
        with database.transaction() as session:
            session.execute(update(Payment).where(Payment.id == uuid.UUID(payment_id)).values(received_pesewas=200))
    with pytest.raises(IntegrityError):
        with database.transaction() as session:
            session.execute(delete(Payment).where(Payment.id == uuid.UUID(payment_id)))
