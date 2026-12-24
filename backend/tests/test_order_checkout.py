"""Guided workflow G5: the one-tap "Paid" (exact balance, refused if the
balance changed), Complete only when every file is printed and the order is
fully paid, and the staff-sent "ready" SMS confirmation (audit log only)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import ORDERS, Staff, error_code, move, moved, new_customer, new_order, open_shift, staff  # noqa: F401
from backend.tests.portal_helpers import PHONE, key, portal, submitted  # noqa: F401
from backend.tests.portal_helpers import printing as portal_prices  # noqa: F401
from backend.tests.pricing_helpers import a4, ok
from backend.tests.test_documents_api import DOCS, uploaded
from backend.tests.test_order_progress import order_of, print_it
from backend.tests.test_payments import PAYMENTS, pay, printing, priced_order  # noqa: F401


def paid(client: TestClient, who: Any, order_id: str, expected: Any, amount: str = "70.00", request_key: str | None = None):
    open_shift(client, who)
    return client.post(
        f"{PAYMENTS}/orders/{order_id}",
        json={
            "method": "cash",
            "amount": amount,
            "idempotency_key": request_key or str(uuid.uuid4()),
            "expected_balance_pesewas": expected,
        },
        headers=who.headers,
    )


# --- Paid: exactly the balance the screen showed ------------------------------------------------------


def test_paid_records_exactly_the_balance_once(
    client: TestClient, staff: Staff, priced_order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    order_id = priced_order["id"]
    request_key = str(uuid.uuid4())
    first = paid(client, staff.cashier, order_id, 7000, request_key=request_key)
    assert first.status_code == 201, first.text
    # A double click (same request key) returns the same result: one payment.
    again = paid(client, staff.cashier, order_id, 7000, request_key=request_key)
    assert again.status_code == 201, again.text
    history = again.json()
    assert [p["applied_pesewas"] for p in history["payments"]] == [7000]
    assert history["order"]["balance_due_pesewas"] == 0
    assert len(audit_rows(database, "payment.recorded")) == 1


def test_paid_is_refused_when_the_balance_changed(
    client: TestClient, staff: Staff, priced_order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    order_id = priced_order["id"]
    # The screen showed 70.00, but someone took 30.00 meanwhile.
    assert pay(client, staff.cashier, order_id, "cash", "30.00").status_code == 201
    stale = paid(client, staff.cashier, order_id, 7000)
    assert error_code(stale) == (409, "balance_changed")
    assert len(audit_rows(database, "payment.recorded")) == 1
    fresh = paid(client, staff.cashier, order_id, 4000, amount="40.00")
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["order"]["balance_due_pesewas"] == 0


@pytest.mark.parametrize("expected", [-1, "7000", 70.0, True])
def test_expected_balance_must_be_whole_pesewas(
    client: TestClient, staff: Staff, priced_order: dict[str, Any], expected: Any  # noqa: F811
) -> None:
    assert paid(client, staff.cashier, priced_order["id"], expected).status_code == 422


def test_payments_without_an_expected_balance_work_as_before(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    assert pay(client, staff.cashier, priced_order["id"], "cash", "100.00").status_code == 201


# --- Complete: every file printed and fully paid ------------------------------------------------------


def test_complete_needs_every_file_printed_and_full_payment(
    client: TestClient,
    staff: Staff,  # noqa: F811
    priced_order: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    document = uploaded(client, staff.operator, priced_order["id"], "thesis.pdf", h.pdf_bytes(1))
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    order = moved(client, staff.cashier, order_of(client, staff.cashier, priced_order["id"]), "in_progress")

    # Nothing printed, nothing paid: the file comes first.
    refused = move(client, staff.operator, order, "ready_for_pickup")
    assert error_code(refused) == (409, "not_ready_to_complete")
    assert "0 of 1 printed" in refused.json()["error"]["message"]

    # Paid but not printed: still refused.
    assert pay(client, staff.cashier, order["id"], "cash", "70.00").status_code == 201
    order = order_of(client, staff.cashier, order["id"])
    assert error_code(move(client, staff.cashier, order, "ready_for_pickup")) == (409, "not_ready_to_complete")

    print_it(client, staff.operator, document["id"])
    order = order_of(client, staff.operator, order["id"])
    assert order["progress"]["stage"] == "complete"
    done = moved(client, staff.operator, order, "ready_for_pickup")
    assert done["progress"]["stage"] == "ready"

    # Going back for a reprint and completing again: the rule still holds and passes.
    back = moved(client, staff.cashier, done, "in_progress", "Customer wants a second look")
    assert moved(client, staff.cashier, back, "ready_for_pickup")["status"] == "ready_for_pickup"


def test_printed_but_unpaid_orders_cannot_be_completed(
    client: TestClient,
    staff: Staff,  # noqa: F811
    priced_order: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    document = uploaded(client, staff.operator, priced_order["id"], "a.pdf", h.pdf_bytes(1))
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    order = moved(client, staff.cashier, order_of(client, staff.cashier, priced_order["id"]), "in_progress")
    print_it(client, staff.operator, document["id"])
    assert pay(client, staff.cashier, order["id"], "cash", "69.99").status_code == 201
    order = order_of(client, staff.cashier, order["id"])
    refused = move(client, staff.cashier, order, "ready_for_pickup")
    assert error_code(refused) == (409, "not_ready_to_complete")
    assert "full payment" in refused.json()["error"]["message"]
    # Nothing changed: still in progress, same version.
    after = order_of(client, staff.cashier, order["id"])
    assert (after["status"], after["version"]) == ("in_progress", order["version"])


def test_unpriced_orders_cannot_be_completed(client: TestClient, staff: Staff) -> None:  # noqa: F811
    order = moved(client, staff.cashier, new_order(client, staff.cashier), "in_progress")
    refused = move(client, staff.cashier, order, "ready_for_pickup")
    assert error_code(refused) == (409, "not_ready_to_complete")
    assert "Price every line" in refused.json()["error"]["message"]


def test_removed_files_do_not_block_completion(
    client: TestClient,
    staff: Staff,  # noqa: F811
    priced_order: dict[str, Any],  # noqa: F811
) -> None:
    document = uploaded(client, staff.operator, priced_order["id"], "wrong.pdf", h.pdf_bytes(1))
    ok(client.post(f"{DOCS}/{document['id']}/remove", json={"reason": "wrong file"}, headers=staff.operator.headers))
    order = moved(client, staff.cashier, order_of(client, staff.cashier, priced_order["id"]), "in_progress")
    assert paid(client, staff.cashier, order["id"], 7000).status_code == 201
    order = order_of(client, staff.cashier, order["id"])
    assert moved(client, staff.cashier, order, "ready_for_pickup")["status"] == "ready_for_pickup"


# --- telling the customer: staff send the SMS, PrintFlow records it ----------------------------------


@pytest.fixture
def ready_customer_order(client: TestClient, staff: Staff, printing: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """A priced order for a customer with a phone, paid and ready for pickup."""
    line = {
        "description": "Letter",
        "copies": 1,
        "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 2, "sides": "single"},
    }
    customer_id = new_customer(client, staff.cashier)
    order = ok(client.post(ORDERS, json={"lines": [line], "customer_id": customer_id}, headers=staff.cashier.headers), 201)
    order = moved(client, staff.cashier, order, "in_progress")
    balance = order_of(client, staff.cashier, order["id"])["progress"]["balance_pesewas"]
    assert paid(client, staff.cashier, order["id"], balance, amount=f"{balance // 100}.{balance % 100:02d}").status_code == 201
    return moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "ready_for_pickup")


def notify(client: TestClient, who: Any, order_id: str, method: str = "sms"):
    return client.post(f"{ORDERS}/{order_id}/customer-notified", json={"method": method}, headers=who.headers)


def test_staff_record_that_they_sent_the_sms(
    client: TestClient, staff: Staff, ready_customer_order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    order = ready_customer_order
    assert order["notification"] is None
    response = notify(client, staff.cashier, order["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["notification"]["method"] == "sms"
    assert body["notification"]["sent_by"] == "Kofi Mensah"
    # The order itself does not change.
    assert (body["status"], body["version"]) == ("ready_for_pickup", order["version"])
    # Recorded once: a second confirmation (or a double click) is refused.
    assert error_code(notify(client, staff.cashier, order["id"])) == (409, "already_notified")
    [row] = audit_rows(database, "orders.customer_notified")
    assert details_of(row) == {"method": "sms"}  # never the phone number or the message
    assert row.target_id == order["id"]
    # Everyone who can see the order sees that the customer was told.
    assert order_of(client, staff.operator, order["id"])["notification"]["sent_by"] == "Kofi Mensah"


def test_a_reprint_needs_a_new_message(
    client: TestClient, staff: Staff, ready_customer_order: dict[str, Any]  # noqa: F811
) -> None:
    order = ready_customer_order
    assert notify(client, staff.cashier, order["id"]).status_code == 200
    back = moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "in_progress", "Pages out of order")
    assert back["notification"] is None
    again = moved(client, staff.cashier, back, "ready_for_pickup")
    assert again["notification"] is None
    assert notify(client, staff.cashier, order["id"]).status_code == 200
    # Collected orders keep showing the last message.
    collected = moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "collected")
    assert collected["notification"] is not None


def test_who_may_confirm_and_when(
    client: TestClient, staff: Staff, ready_customer_order: dict[str, Any], priced_order: dict[str, Any]  # noqa: F811
) -> None:
    # Operators never see phone numbers, so they cannot send the SMS.
    assert error_code(notify(client, staff.operator, ready_customer_order["id"])) == (403, "forbidden")
    # Only orders that are ready for pickup.
    assert error_code(notify(client, staff.cashier, priced_order["id"])) == (409, "invalid_transition")
    # Only SMS for now (no online service).
    assert notify(client, staff.cashier, ready_customer_order["id"], "email").status_code == 422


def test_walk_ins_without_a_phone_cannot_be_messaged(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    order = moved(client, staff.cashier, priced_order, "in_progress")
    assert paid(client, staff.cashier, order["id"], 7000).status_code == 201
    order = moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "ready_for_pickup")
    assert error_code(notify(client, staff.cashier, order["id"])) == (409, "no_phone")


def test_portal_orders_use_the_phone_the_customer_typed(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_prices: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    submitted(portal, key, h.pdf_bytes(1))
    [summary] = ok(client.get(ORDERS, params={"source": "portal"}, headers=staff.cashier.headers))["orders"]
    order = order_of(client, staff.cashier, summary["id"])
    assert order["portal"]["phone"] == PHONE
    order = ok(client.post(f"{ORDERS}/{order['id']}/accept", json={"version": order["version"]}, headers=staff.cashier.headers))
    order = moved(client, staff.cashier, order, "in_progress")
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    [document] = ok(client.get(DOCS, params={"order_id": order["id"]}, headers=staff.cashier.headers))["documents"]
    print_it(client, staff.cashier, document["id"])
    balance = order_of(client, staff.cashier, order["id"])["progress"]["balance_pesewas"]
    assert paid(client, staff.cashier, order["id"], balance, amount=f"{balance // 100}.{balance % 100:02d}").status_code == 201
    moved(client, staff.cashier, order_of(client, staff.cashier, order["id"]), "ready_for_pickup")
    assert notify(client, staff.cashier, order["id"]).status_code == 200
