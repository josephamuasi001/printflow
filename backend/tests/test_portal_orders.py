"""Phase 12 M2: a customer's portal request becomes a real order.

Prices are the owner's portal prices (test databases only): A4 black and
white GHS 0.50 and colour GHS 2.00 per printed side, lamination GHS 5.00
once per file.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.migrations import apply_migrations
from backend.app.db.session import Database
from backend.app.services import order_pricing
from backend.app.services.portal import print_options
from backend.app.services.portal import requests as portal_requests
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows
from backend.tests.db_helpers import HEAD, raw_query, revision_of
from backend.tests.order_helpers import ORDERS, Staff, details, error_code, events, move, new_customer, new_order, payment_body, staff  # noqa: F401
from backend.tests.portal_helpers import (  # noqa: F401
    NAME,
    PHONE,
    PORTAL_RATES,
    STAFF_PORTAL,
    choose,
    draft,
    key,
    one_file_request,
    portal,
    portal_printing,
    printing,
    send,
    set_print_options,
    start,
    submitted,
    track,
    upload,
)
from backend.tests.pricing_helpers import (
    SERVICES,
    new_service,
    ok,
    printing_service,
    publish,
    publish_with_old_taxes,
    set_prices,
    start_draft,
)
from backend.tests.test_order_pricing_database import _downgrade


def portal_orders(client: TestClient, staff: Staff, **query: Any) -> list[dict[str, Any]]:  # noqa: F811
    params = {"source": "portal", **query}
    return list(ok(client.get(ORDERS, params=params, headers=staff.cashier.headers))["orders"])


def the_order(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    [summary] = portal_orders(client, staff)
    return ok(client.get(f"{ORDERS}/{summary['id']}", headers=staff.cashier.headers))


def accept(client: TestClient, who: Any, order: dict[str, Any]) -> Any:
    return client.post(f"{ORDERS}/{order['id']}/accept", json={"version": order["version"]}, headers=who.headers)


# --- prices ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data", "choices", "total"),
    [
        ("Notes.pdf", h.pdf_bytes(5), {"colour": "black_white", "sides": "single", "copies": 2}, 500),
        ("Notes.pdf", h.pdf_bytes(5), {"colour": "black_white", "sides": "double", "copies": 2}, 500),
        ("Poster.pdf", h.pdf_bytes(3), {"colour": "colour", "sides": "double", "laminate": True}, 1100),
        ("Thesis.pdf", h.pdf_bytes(40), {"colour": "black_white", "sides": "single", "laminate": True}, 2500),
        ("Photo.jpg", h.jpeg_bytes(), {"colour": "colour", "sides": "single", "copies": 4, "laminate": True}, 1300),
    ],
)
def test_the_owners_price_examples(
    portal: TestClient, key: str, printing: dict[str, Any], name: str, data: bytes, choices: dict[str, Any], total: int  # noqa: F811
) -> None:
    _token, body = one_file_request(portal, key, data, name=name, **choices)
    [file] = body["files"]
    assert (file["price_pesewas"], body["quote"]["total_pesewas"], body["quote"]["complete"]) == (total, total, True)
    assert body["quote"]["total"] == f"GHS {total // 100}.{total % 100:02d}"


def test_options_show_what_customers_can_choose(portal: TestClient, key: str, printing: dict[str, Any]) -> None:  # noqa: F811
    options = ok(portal.get(f"/p/{key}/api/options"))
    assert options["available"] is True and options["message"] is None
    assert [c["key"] for c in options["colours"]] == ["black_white", "colour"]
    assert [s["key"] for s in options["sides"]] == ["single", "double"]
    assert options["lamination"] == {"label": "Lamination", "price_pesewas": 500, "price": "GHS 5.00"}
    assert options["accepted_extensions"] == [
        ".doc", ".docx", ".jpeg", ".jpg", ".pdf", ".png", ".ppt", ".pptx", ".rtf", ".txt", ".xls", ".xlsx",
    ]


def test_new_files_get_default_choices_and_bad_choices_are_refused(
    portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, body = one_file_request(portal, key, h.pdf_bytes(2))
    [file] = body["files"]
    assert (file["colour"], file["sides"], file["copies"], file["laminate"], file["price_pesewas"]) == (
        "black_white",
        "single",
        1,
        False,
        100,
    )
    for bad in (
        {"colour": "sepia"},
        {"copies": 0},
        {"copies": 10_001},
        {"sides": "triple"},
        {"paper_size": "a3"},  # extra fields are refused, not ignored
        {"laminate": "yes"},
    ):
        assert choose(portal, key, token, file["id"], **bad).status_code == 422, bad
    assert draft(portal, key, token)["files"][0]["price_pesewas"] == 100


def test_lamination_is_refused_when_not_offered(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    ok(set_print_options(client, staff.owner, printing["id"], lamination=None))
    assert ok(portal.get(f"/p/{key}/api/options"))["lamination"] is None
    token, body = one_file_request(portal, key, h.pdf_bytes(1))
    response = choose(portal, key, token, body["files"][0]["id"], laminate=True)
    assert response.status_code == 422


# --- sending a request creates an order --------------------------------------------------------------


def test_sending_creates_one_portal_walk_in_order(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    token, tracked = submitted(portal, key, h.pdf_bytes(3), colour="colour", sides="double", laminate=True)
    assert (tracked["status"], tracked["total_pesewas"], tracked["total"]) == ("ordered", 1100, "GHS 11.00")
    assert tracked["order_number"] and tracked["order_status"] == "Received, waiting for the shop to accept it"
    # Tracking shows no name, phone or file name.
    assert NAME not in str(tracked) and PHONE not in str(tracked) and "Thesis" not in str(tracked)
    assert not any((settings.documents_dir / "portal").iterdir())  # the file is a stored original now

    order = the_order(client, staff)
    assert (order["order_number"], order["status"], order["source"], order["created_by"], order["accepted_at"]) == (
        tracked["order_number"],
        "received",
        "portal",
        None,
        None,
    )
    assert (order["walk_in_name"], order["customer"], order["customer_notes"]) == (NAME, None, "Please staple")
    assert order["portal"]["reference"] == tracked["reference"]
    assert (order["portal"]["customer_name"], order["portal"]["phone"]) == (NAME, PHONE)
    assert order["pricing"]["total_pesewas"] == 1100 and order["allowed"]["accept"] is True
    [line] = order["lines"]
    assert (line["description"], line["copies"], line["colour_mode"]) == ("Thesis chapter 1.pdf", 1, "colour")
    assert line["price"]["inputs"]["selections"] == {"paper_size": "a4", "colour": "colour", "paper_stock": "bond"}
    assert (line["price"]["inputs"]["pages"], line["price"]["inputs"]["sides"]) == (3, "double")
    assert line["price"]["inputs"]["addons"] == [{"key": "lamination", "quantity": "1"}]
    assert line["price"]["subtotal_pesewas"] == 1100

    # Operators see the order and its file, but no phone and no prices.
    as_operator = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.operator.headers))
    assert as_operator["portal"]["phone"] is None and "pricing" not in as_operator
    docs = ok(client.get(f"/api/v1/documents?order_id={order['id']}", headers=staff.operator.headers))["documents"]
    assert [d["name"] for d in docs] == ["Thesis chapter 1.pdf"]

    [created] = events(database, order["id"])
    assert (created.event_type, created.employee_id, details(created)["source"]) == ("created", None, "portal")
    history = ok(client.get(f"{ORDERS}/{order['id']}/history", headers=staff.cashier.headers))
    assert history["events"][0]["employee"] is None

    # No customer record is made; staff link one later if they want.
    assert raw_query(database.path, "SELECT COUNT(*) FROM customers") == [(0,)]
    assert raw_query(database.path, "SELECT status FROM portal_submissions") == [("ordered",)]
    rows = [row for row in audit_rows(database) if row.action == "portal.order_submitted"]
    assert len(rows) == 1 and rows[0].actor_employee_id is None
    for row in audit_rows(database):
        text = row.details or ""
        assert NAME not in text and "555" not in text and "Thesis" not in text
    assert track(portal, token)["order_number"] == order["order_number"]


def test_a_changed_price_must_be_confirmed(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, body = one_file_request(portal, key, h.pdf_bytes(2))
    old_quote = body["quote"]
    assert old_quote["total_pesewas"] == 100

    start_draft(client, staff.owner)
    rates = [{**PORTAL_RATES[0], "amount": "0.60"}, *PORTAL_RATES[1:]]
    ok(set_prices(client, staff.owner, printing["id"], rates))
    publish(client, staff.owner)

    response = send(portal, key, token, old_quote)
    assert error_code(response) == (409, "price_changed")
    new_quote = response.json()["error"]["details"]["request"]["quote"]
    assert (new_quote["total_pesewas"], new_quote["price_list_version"]) == (120, old_quote["price_list_version"] + 1)
    assert portal_orders(client, staff) == []

    assert ok(send(portal, key, token, new_quote))["total_pesewas"] == 120
    assert the_order(client, staff)["pricing"]["total_pesewas"] == 120


def test_order_prices_stay_fixed_after_a_new_price_list(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(2))
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, printing["id"], [{**PORTAL_RATES[0], "amount": "0.90"}, *PORTAL_RATES[1:]]))
    publish(client, staff.owner)
    assert the_order(client, staff)["pricing"]["total_pesewas"] == 100


def test_an_empty_request_cannot_be_sent(portal: TestClient, key: str, printing: dict[str, Any]) -> None:  # noqa: F811
    token = start(portal, key)["token"]
    quote = draft(portal, key, token)["quote"]
    assert send(portal, key, token, quote).status_code in (409, 422)


# --- accepting a portal order -------------------------------------------------------------------------


def _reject(client: TestClient, who: Any, order: dict[str, Any], reason: str = "Files are unreadable") -> Any:
    return client.post(f"{ORDERS}/{order['id']}/reject", json={"version": order["version"], "reason": reason}, headers=who.headers)


def test_a_cashier_rejects_an_untouched_portal_order(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
) -> None:
    """Owner's decision after T1: cancelling is Owner/Admin only, but cashiers
    may still reject a customer's portal order nobody accepted yet."""
    token, _tracked = submitted(portal, key, h.pdf_bytes(1))
    order = the_order(client, staff)
    assert (order["allowed"]["cancel"], order["allowed"]["reject"]) == (False, True)
    assert error_code(_reject(client, staff.operator, order)) == (403, "forbidden")
    assert error_code(_reject(client, staff.cashier, order, "  ")) == (422, "reason_required")

    rejected = ok(_reject(client, staff.cashier, order))
    assert (rejected["status"], rejected["cancel_reason"]) == ("cancelled", "Files are unreadable")
    assert rejected["allowed"]["reject"] is False
    last = events(database, order["id"])[-1]
    assert (last.event_type, last.employee_id, details(last)) == ("cancelled", staff.cashier.id, {"rejected": True})
    assert track(portal, token)["order_status"] == "Cancelled"
    assert error_code(_reject(client, staff.cashier, rejected)) == (409, "not_rejectable")

    # An accepted portal order, or a desk order, is cancelled by the Owner/Admin only.
    submitted(portal, key, h.pdf_bytes(1))
    second = next(o for o in portal_orders(client, staff, awaiting_acceptance=True))
    second = ok(client.get(f"{ORDERS}/{second['id']}", headers=staff.cashier.headers))
    accepted = ok(accept(client, staff.cashier, second))
    assert accepted["allowed"]["reject"] is False
    assert error_code(_reject(client, staff.cashier, accepted)) == (409, "not_rejectable")
    desk = new_order(client, staff.cashier)
    assert desk["allowed"]["reject"] is False
    assert error_code(_reject(client, staff.cashier, desk)) == (409, "not_rejectable")


def test_a_portal_order_must_be_accepted_before_work_starts(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
) -> None:
    token, _tracked = submitted(portal, key, h.pdf_bytes(1))
    order = the_order(client, staff)
    assert (order["allowed"]["statuses"], order["allowed"]["cancel"]) == ([], False)  # T1: a cashier's view
    assert error_code(move(client, staff.cashier, order, "in_progress")) == (409, "invalid_transition")
    assert [o["id"] for o in portal_orders(client, staff, awaiting_acceptance=True)] == [order["id"]]

    stale = {**order, "version": order["version"] + 5}
    assert error_code(accept(client, staff.cashier, stale)) == (409, "order_changed")
    accepted = ok(accept(client, staff.cashier, order))
    assert accepted["accepted_by"]["id"] == str(staff.cashier.id) and accepted["accepted_at"]
    assert (accepted["status"], accepted["version"], accepted["allowed"]["accept"]) == ("received", order["version"] + 1, False)
    assert "in_progress" in [s["status"] for s in accepted["allowed"]["statuses"]]
    assert error_code(accept(client, staff.owner, accepted)) == (409, "invalid_transition")
    assert portal_orders(client, staff, awaiting_acceptance=True) == []

    assert track(portal, token)["order_status"] == "Accepted by the shop"
    started = ok(move(client, staff.operator, accepted, "in_progress"))
    assert track(portal, token)["order_status"] == "Being printed"

    kinds = [(e.event_type, e.employee_id) for e in events(database, order["id"])]
    assert kinds == [("created", None), ("accepted", staff.cashier.id), ("status_changed", staff.operator.id)]
    assert "orders.portal_order_accepted" in {row.action for row in audit_rows(database)}
    assert started["status"] == "in_progress"


def test_desk_orders_are_never_accepted_and_filters_work(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    desk = new_order(client, staff.cashier)
    assert desk["source"] == "desk" and desk["allowed"]["accept"] is False
    assert error_code(accept(client, staff.cashier, desk)) == (409, "invalid_transition")
    submitted(portal, key, h.pdf_bytes(1))
    every = ok(client.get(ORDERS, headers=staff.cashier.headers))["orders"]
    assert sorted(o["source"] for o in every) == ["desk", "portal"]
    [desk_only] = ok(client.get(ORDERS, params={"source": "desk"}, headers=staff.cashier.headers))["orders"]
    assert desk_only["id"] == desk["id"] and desk_only["awaiting_acceptance"] is False
    [waiting] = portal_orders(client, staff, awaiting_acceptance=True)
    assert waiting["awaiting_acceptance"] is True
    assert client.get(ORDERS, params={"source": "web"}, headers=staff.cashier.headers).status_code == 422


def test_cancelling_shows_a_plain_message_and_a_customer_can_be_linked(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, _tracked = submitted(portal, key, h.pdf_bytes(1))
    order = the_order(client, staff)
    customer = new_customer(client, staff.cashier, NAME, PHONE)
    edited = ok(
        client.patch(
            f"{ORDERS}/{order['id']}",
            json={"version": order["version"], "customer_id": customer},
            headers=staff.cashier.headers,
        )
    )
    assert edited["customer"]["id"] == customer and edited["source"] == "portal"
    cancelled = ok(
        client.post(
            f"{ORDERS}/{order['id']}/cancel",
            json={"version": edited["version"], "reason": "Customer phoned to cancel"},
            headers=staff.owner.headers,  # T1: only the Owner/Admin cancels
        )
    )
    tracked = track(portal, token)
    assert (tracked["order_status"], tracked["message"]) == ("Cancelled", "This order was cancelled. Please ask at the counter.")
    assert "phoned" not in str(tracked) and cancelled["status"] == "cancelled"


def test_unaccepted_orders_count_towards_the_pending_limit(
    portal: TestClient, key: str, printing: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from backend.app.services.portal import requests as portal_requests

    token, body = one_file_request(portal, key, h.pdf_bytes(1))
    submitted(portal, key, h.pdf_bytes(1))
    monkeypatch.setattr(portal_requests, "MAX_PENDING", 1)
    assert error_code(send(portal, key, token, body["quote"])) == (503, "too_many_pending")


# --- the owner's portal print options ----------------------------------------------------------------


def test_print_options_are_checked_and_only_for_the_owner(
    client: TestClient, staff: Staff, database: Database  # noqa: F811
) -> None:
    service = portal_printing(client, staff.owner)
    assert set_print_options(client, staff.cashier, service["id"]).status_code == 403
    scanning = new_service(client, staff.owner)
    assert error_code(set_print_options(client, staff.owner, scanning["id"])) == (422, "print_setup_invalid")
    assert error_code(set_print_options(client, staff.owner, service["id"], lamination="gold_leaf")) == (
        422,
        "print_setup_invalid",
    )
    status = ok(set_print_options(client, staff.owner, service["id"]))
    assert (status["print_service_id"], status["lamination_addon"], status["ordering_available"]) == (
        service["id"],
        "lamination",
        True,
    )
    assert status["ordering_problem"] is None
    assert "settings.portal_print_options_changed" in {row.action for row in audit_rows(database)}


def test_staff_are_told_what_is_missing(client: TestClient, staff: Staff) -> None:  # noqa: F811
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))
    assert status["ordering_problem"] == "Choose the printing service customers order with."
    # Set up but not yet priced: publishing comes first.
    service = printing_service(client, staff.owner)
    ok(client.post(f"{SERVICES}/{service['id']}/addons", json={"label": "Lamination", "basis": "flat"}, headers=staff.owner.headers), 201)
    status = ok(set_print_options(client, staff.owner, service["id"]))
    assert (status["ordering_available"], status["ordering_problem"]) == (False, "Publish a price list first.")
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, service["id"], PORTAL_RATES))
    publish(client, staff.owner)
    assert ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))["ordering_available"] is True


# --- database ---------------------------------------------------------------------------------------


def test_portal_order_rules_are_enforced_by_the_database(
    portal: TestClient, key: str, printing: dict[str, Any], settings: Settings  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(1))
    with sqlite3.connect(settings.database_path) as connection:
        for statement in (
            "UPDATE orders SET source = 'desk'",  # a desk order needs its employee
            "UPDATE orders SET source = 'web'",
            "UPDATE orders SET accepted_at = '2026-01-01T00:00:00.000000'",  # without who accepted it
            "UPDATE portal_submissions SET order_id = NULL",
            "DELETE FROM order_events",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)


def test_upgrade_from_0012_keeps_orders_as_desk_orders(
    client: TestClient, staff: Staff, database: Database  # noqa: F811
) -> None:
    order = new_order(client, staff.cashier)
    _downgrade(database, "0012")
    assert revision_of(database.path) == "0012"
    columns = {row[1] for row in raw_query(database.path, "PRAGMA table_info(orders)")}
    assert "source" not in columns
    database.close()
    apply_migrations(database.path)
    assert revision_of(database.path) == HEAD
    rows = raw_query(database.path, "SELECT order_number, source, accepted_at FROM orders")
    assert rows == [(order["order_number"], "desk", None)]
    triggers = {row[0] for row in raw_query(database.path, "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert {"trg_order_events_no_update", "trg_portal_submissions_fixed", "trg_portal_items_draft_only_update"} <= triggers
    assert ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers))["source"] == "desk"


def test_downgrade_refuses_while_portal_orders_exist(
    database: Database, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(1))
    # 0014 refuses first (the order's files are linked to its lines), then 0013 would.
    with pytest.raises(RuntimeError, match="refusing to downgrade"):
        _downgrade(database, "0012")
    assert revision_of(database.path) == HEAD


def test_upload_type_is_checked_before_the_file_is_received(portal: TestClient, key: str, printing: dict[str, Any]) -> None:  # noqa: F811
    token = start(portal, key)["token"]
    assert error_code(upload(portal, key, token, "Budget.xlsm", b"PK\x03\x04"))[1] == "unsupported_type"


# --- paying a portal order (cash or MoMo; staff record the payment) -----------------------------


def choose_payment(portal: TestClient, token: str, method: str) -> Any:  # noqa: F811
    return portal.post("/api/track/payment", json={"method": method}, headers={"X-Portal-Token": token})


def set_momo(client: TestClient, who: Any, number: str | None, name: str | None) -> Any:
    return client.put(f"{STAFF_PORTAL}/payment-details", json={"momo_number": number, "momo_name": name}, headers=who.headers)


def record_payment(client: TestClient, who: Any, order_id: str, amount: str, method: str = "cash") -> Any:
    body = payment_body(client, who, method, amount)
    return client.post(f"/api/v1/payments/orders/{order_id}", json=body, headers=who.headers)


def test_the_shops_momo_details_are_checked_and_only_for_the_owner(
    client: TestClient, staff: Staff, database: Database  # noqa: F811
) -> None:
    assert set_momo(client, staff.cashier, "024 000 0000", "Faya Consult").status_code == 403
    assert error_code(set_momo(client, staff.owner, "024 000 0000", None)) == (422, "momo_details_incomplete")
    assert error_code(set_momo(client, staff.owner, "call me", "Faya Consult")) == (422, "invalid_momo_number")
    assert error_code(set_momo(client, staff.owner, "024 000 0000", "F")) == (422, "invalid_momo_name")
    status = ok(set_momo(client, staff.owner, " 024 000 0000 ", "  Faya   Consult "))
    assert (status["momo_number"], status["momo_name"]) == ("024 000 0000", "Faya Consult")
    status = ok(set_momo(client, staff.owner, "", ""))
    assert (status["momo_number"], status["momo_name"]) == (None, None)
    rows = [row for row in audit_rows(database) if row.action == "settings.portal_payment_details_changed"]
    assert len(rows) == 2 and "024" not in (rows[0].details or "")


def test_a_customer_chooses_how_to_pay_and_sees_it_paid(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
) -> None:
    token, tracked = submitted(portal, key, h.pdf_bytes(4))  # 4 sides x GHS 0.50
    assert tracked["payment"] == {
        "status": "unpaid",
        "choice": None,
        "total_pesewas": 200,
        "total": "GHS 2.00",
        "paid_pesewas": 0,
        "paid": "GHS 0.00",
        "balance_pesewas": 200,
        "balance": "GHS 2.00",
        "momo_number": None,
        "momo_name": None,
        "online": False,  # W3: a Wi-Fi order (paid at the counter or by MoMo)
        "momo_claim_id": None,
    }
    # MoMo is offered only once the Owner has entered the shop's details.
    assert error_code(choose_payment(portal, token, "mobile_money")) == (409, "momo_not_offered")
    assert choose_payment(portal, token, "bitcoin").status_code == 422
    ok(set_momo(client, staff.owner, "024 000 0000", "Faya Consult"))
    payment = ok(choose_payment(portal, token, "mobile_money"))["payment"]
    assert (payment["status"], payment["choice"], payment["momo_number"], payment["momo_name"]) == (
        "processing",
        "mobile_money",
        "024 000 0000",
        "Faya Consult",
    )
    assert ok(choose_payment(portal, token, "cash"))["payment"]["choice"] == "cash"

    order = the_order(client, staff)
    assert order["payment_choice"] == "cash" and order["version"] == 1  # staff edits are not disturbed
    choices = [row for row in audit_rows(database) if row.action == "portal.payment_choice_made"]
    assert [row.actor_employee_id for row in choices] == [None, None]

    # Operators still cannot see or record money (Phase 6 rule kept).
    assert record_payment(client, staff.operator, order["id"], "1.00").status_code == 403
    ok(record_payment(client, staff.cashier, order["id"], "0.50"), 201)
    payment = track(portal, token)["payment"]
    assert (payment["status"], payment["paid"], payment["balance"]) == ("processing", "GHS 0.50", "GHS 1.50")
    ok(record_payment(client, staff.owner, order["id"], "1.50", method="mobile_money"), 201)
    payment = track(portal, token)["payment"]
    assert (payment["status"], payment["paid"], payment["balance_pesewas"]) == ("paid", "GHS 2.00", 0)
    assert error_code(choose_payment(portal, token, "cash")) == (409, "already_paid")


def test_cancelled_orders_and_legacy_requests_have_no_payment(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, _tracked = submitted(portal, key, h.pdf_bytes(1))
    order = the_order(client, staff)
    ok(
        client.post(
            f"{ORDERS}/{order['id']}/cancel",
            json={"version": order["version"], "reason": "Customer phoned to cancel"},
            headers=staff.owner.headers,  # T1: only the Owner/Admin cancels
        )
    )
    assert track(portal, token)["payment"] is None
    assert error_code(choose_payment(portal, token, "cash")) == (409, "not_payable")
    draft_token = start(portal, key)["token"]
    assert error_code(choose_payment(portal, draft_token, "cash")) == (409, "not_ordered")
    assert choose_payment(portal, "nope", "cash").status_code == 404


def test_only_portal_orders_record_a_payment_choice(client: TestClient, staff: Staff, settings: Settings) -> None:  # noqa: F811
    new_order(client, staff.cashier)
    with sqlite3.connect(settings.database_path) as connection:
        for statement in (
            "UPDATE orders SET payment_choice = 'cash', payment_choice_at = '2026-01-01T00:00:00.000000'",
            "UPDATE orders SET payment_choice = 'cash'",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)


# --- prices stay consistent: quote, order and tracking (FCP-Y9H regression) ----------------------------------
# A customer's order failed with "An unexpected error occurred" because the
# published list held a 1% tax: the order's total included it, the price the
# customer confirmed did not. Taxes are off; these keep every total in step.

TWO_FILES_PESEWAS = 2 * 200 + 12 * 50 * 15  # 2 colour sides, plus 12 B&W sides x 15 copies = GHS 94.00


def two_file_request(portal: TestClient, key: str) -> tuple[str, dict[str, Any]]:  # noqa: F811
    """A draft like FCP-Y9H, with made-up files: (token, draft)."""
    token = start(portal, key)["token"]
    first = ok(upload(portal, key, token, "Transcript.pdf", h.pdf_bytes(2, landscape_last=False)), 201)["files"][0]
    ok(choose(portal, key, token, first["id"], colour="colour"))
    files = ok(upload(portal, key, token, "Group work.pdf", h.pdf_bytes(12, landscape_last=False)), 201)["files"]
    [second] = [f for f in files if f["id"] != first["id"]]
    return token, ok(choose(portal, key, token, second["id"], copies=15))


def draft_files(settings: Settings) -> list[str]:
    folder = settings.documents_dir / "portal"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def nothing_was_created(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    assert portal_orders(client, staff) == []
    for table in ("orders", "order_lines", "order_events", "documents"):
        assert raw_query(database.path, f"SELECT count(*) FROM {table}") == [(0,)], table
    assert raw_query(database.path, "SELECT status, order_id FROM portal_submissions") == [("draft", None)]
    assert audit_rows(database, "portal.order_submitted") == []


def test_pages_and_copies_give_the_same_total_everywhere(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, body = two_file_request(portal, key)
    assert [f["price_pesewas"] for f in body["files"]] == [400, 9000]
    assert body["quote"]["total_pesewas"] == TWO_FILES_PESEWAS
    tracked = ok(send(portal, key, token, body["quote"]))
    assert tracked["total_pesewas"] == TWO_FILES_PESEWAS
    order = the_order(client, staff)
    assert sum(line["price"]["subtotal_pesewas"] for line in order["lines"]) == TWO_FILES_PESEWAS
    assert (order["pricing"]["tax_pesewas"], order["pricing"]["total_pesewas"]) == (0, TWO_FILES_PESEWAS)
    assert track(portal, token)["payment"]["total_pesewas"] == TWO_FILES_PESEWAS


def test_a_changed_price_with_copies_is_confirmed_then_matches(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, body = two_file_request(portal, key)
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, printing["id"], [{**PORTAL_RATES[0], "amount": "0.60"}, *PORTAL_RATES[1:]]))
    publish(client, staff.owner)

    response = send(portal, key, token, body["quote"])
    assert error_code(response) == (409, "price_changed")
    new_quote = response.json()["error"]["details"]["request"]["quote"]
    assert new_quote["total_pesewas"] == 2 * 200 + 12 * 60 * 15
    assert portal_orders(client, staff) == []

    assert ok(send(portal, key, token, new_quote))["total_pesewas"] == new_quote["total_pesewas"]
    assert the_order(client, staff)["pricing"]["total_pesewas"] == new_quote["total_pesewas"]
    assert track(portal, token)["payment"]["total_pesewas"] == new_quote["total_pesewas"]


def test_a_price_list_with_taxes_stops_phone_orders_safely(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    settings: Settings,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token, body = two_file_request(portal, key)
    files = draft_files(settings)
    assert len(files) == 2

    # Like the real list 3: published with a 1% tax before taxes were blocked.
    start_draft(client, staff.owner)
    ok(client.put("/api/v1/pricing/price-lists/draft/taxes", json={"taxes": [{"name": "Joe", "rate_percent": "1"}]}, headers=staff.owner.headers))
    publish_with_old_taxes(client, staff.owner, monkeypatch)

    options = ok(portal.get(f"/p/{key}/api/options"))
    assert (options["available"], options["message"]) == (False, print_options.NOT_AVAILABLE)
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))
    assert status["ordering_available"] is False
    assert "has taxes (Joe)" in status["ordering_problem"]

    response = send(portal, key, token, body["quote"])
    assert error_code(response) == (503, "not_available")
    assert response.json()["error"]["message"] == print_options.NOT_AVAILABLE
    nothing_was_created(client, staff, database)
    assert draft_files(settings) == files

    # A new list without the tax: the same draft goes through at the same price.
    start_draft(client, staff.owner)
    ok(client.put("/api/v1/pricing/price-lists/draft/taxes", json={"taxes": []}, headers=staff.owner.headers))
    publish(client, staff.owner)
    assert ok(portal.get(f"/p/{key}/api/options"))["available"] is True
    response = send(portal, key, token, body["quote"])
    assert error_code(response) == (409, "price_changed")  # a newer price list: confirm again
    new_quote = response.json()["error"]["details"]["request"]["quote"]
    assert new_quote["total_pesewas"] == TWO_FILES_PESEWAS
    assert ok(send(portal, key, token, new_quote))["total_pesewas"] == TWO_FILES_PESEWAS
    assert the_order(client, staff)["pricing"]["total_pesewas"] == TWO_FILES_PESEWAS


def test_a_failed_price_check_answers_plainly_and_changes_nothing(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    settings: Settings,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    token, body = two_file_request(portal, key)
    files = draft_files(settings)
    refresh = order_pricing.refresh_totals

    def off_by_one(session: Any, order: Any) -> None:  # forces the "must never happen" case
        refresh(session, order)
        if order.total_pesewas is not None:  # as an unexpected tax would (totals must still add up)
            order.tax_pesewas += 1
            order.total_pesewas += 1

    with monkeypatch.context() as patch:
        patch.setattr(order_pricing, "refresh_totals", off_by_one)
        response = send(portal, key, token, body["quote"])
    assert error_code(response) == (409, "price_check_failed")
    assert response.json()["error"]["message"] == portal_requests.PRICE_CHECK_FAILED
    nothing_was_created(client, staff, database)
    assert draft_files(settings) == files
    logged = caplog.text
    assert "differs from the confirmed price" in logged
    assert NAME not in logged and PHONE not in logged and "Group work" not in logged

    # Nothing was lost: the same request sends normally afterwards.
    assert ok(send(portal, key, token, body["quote"]))["total_pesewas"] == TWO_FILES_PESEWAS
