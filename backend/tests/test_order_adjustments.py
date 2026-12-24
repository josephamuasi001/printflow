"""Phase 6: discounts and surcharges and the cashier limit. Larger adjustments
are made by an Owner/Admin signed in on their own account (decision 13, M4):
there is no on-screen approval with an admin password.

ALL AMOUNTS ARE ILLUSTRATIVE (tests only; see pricing_helpers.py).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.tests.auth_helpers import OWNER_PASSWORD, OWNER_USERNAME, audit_rows, details_of
from backend.tests.order_helpers import ORDERS, Person, Staff, error_code, events, get, moved, staff  # noqa: F401
from backend.tests.pricing_helpers import a4, ok, published_printing, set_prices, start_draft, publish


@pytest.fixture(autouse=True)
def cashiers_may_discount(monkeypatch: pytest.MonkeyPatch) -> None:
    """T1 (owner's decision): by default cashiers may not discount or cancel.
    The cashier limit still works for a shop that gives cashiers
    orders.adjust again (ROLE_PERMISSIONS), so these tests grant it, with
    orders.cancel, as before T1. The default refusal is tested in
    test_printed_lock.py."""
    from backend.app.auth.roles import ROLE_PERMISSIONS, Permission, Role

    granted = ROLE_PERMISSIONS[Role.CASHIER] | {Permission.ORDERS_ADJUST, Permission.ORDERS_CANCEL}
    monkeypatch.setitem(ROLE_PERMISSIONS, Role.CASHIER, granted)


def priced_order(client: TestClient, who: Person, service_id: str, pages: int = 100) -> dict[str, Any]:
    """One A4 black-and-white line: ``pages`` x 0.70 (100 pages = 70.00)."""
    line = {
        "description": "Thesis",
        "copies": 1,
        "pricing": {"service_id": service_id, "selections": a4(), "pages": pages, "sides": "single"},
    }
    return ok(client.post(ORDERS, json={"lines": [line]}, headers=who.headers), 201)


def adjust(client: TestClient, who: Person, order: dict[str, Any], kind: str, value: str, **extra: Any) -> Any:
    body: dict[str, Any] = {"version": order["version"], "kind": kind, "reason": "Loyal customer", **extra}
    body["percent" if kind == "percent_discount" else "amount"] = value
    return client.post(f"{ORDERS}/{order['id']}/adjustments", json=body, headers=who.headers)


def void(client: TestClient, who: Person, order: dict[str, Any], adjustment_id: str, **extra: Any) -> Any:
    body = {"version": order["version"], "reason": "Entered by mistake", **extra}
    return client.post(f"{ORDERS}/{order['id']}/adjustments/{adjustment_id}/void", json=body, headers=who.headers)


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return published_printing(client, staff.owner)


@pytest.fixture
def order(client: TestClient, staff: Staff, printing: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    return priced_order(client, staff.cashier, printing["id"])


# --- the cashier limit ------------------------------------------------------------------------------


def test_cashier_percentage_discount_within_the_limit(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    updated = ok(adjust(client, staff.cashier, order, "percent_discount", "10"))
    pricing = updated["pricing"]
    assert (pricing["subtotal_pesewas"], pricing["adjustments_pesewas"], pricing["total_pesewas"]) == (7000, -700, 6300)
    assert pricing["total"] == "63.00" and pricing["adjustments_total"] == "-7.00"
    (adjustment,) = pricing["adjustments"]
    assert adjustment["kind"] == "percent_discount" and adjustment["kind_label"] == "Discount"
    assert (adjustment["basis_points"], adjustment["percent"], adjustment["amount_pesewas"]) == (1000, "10", None)
    assert (adjustment["effect_pesewas"], adjustment["effect"]) == (-700, "-7.00")
    assert adjustment["reason"] == "Loyal customer"
    assert adjustment["created_by"]["full_name"] == "Kofi Mensah"
    assert "approved_by" not in adjustment and "void_approved_by" not in adjustment
    assert updated["version"] == order["version"] + 1

    (row,) = audit_rows(database, "orders.adjustment_added")
    assert row.actor_employee_id == staff.cashier.id and row.target_id == str(uuid.UUID(order["id"]))
    assert details_of(row) == {
        "adjustment_id": adjustment["id"],
        "kind": "percent_discount",
        "basis_points": 1000,
        "amount_pesewas": None,
    }
    # Operators read the order history: adjustments are not in it.
    assert [e.event_type for e in events(database, order["id"])] == ["created"]


def test_above_the_limit_only_an_owner_admin_signed_in(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    response = adjust(client, staff.cashier, order, "percent_discount", "15")
    assert error_code(response) == (403, "owner_admin_required")
    message = response.json()["error"]["message"]
    assert "10 %" in message and "sign in on their own account" in message
    assert ok(get(client, staff.cashier, order))["version"] == order["version"]  # nothing saved
    assert not audit_rows(database, "orders.adjustment_added")

    # The Owner/Admin, signed in themselves, adds it.
    done = ok(adjust(client, staff.owner, order, "percent_discount", "15"))
    (adjustment,) = done["pricing"]["adjustments"]
    assert adjustment["created_by"]["id"] == str(staff.owner.id)
    assert done["pricing"]["total_pesewas"] == 5950
    (row,) = audit_rows(database, "orders.adjustment_added")
    assert row.actor_employee_id == staff.owner.id


def test_all_discounts_together_count_towards_the_limit(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "6"))
    assert error_code(adjust(client, staff.cashier, order, "percent_discount", "5")) == (403, "owner_admin_required")
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "4"))  # exactly 10 % in total
    assert order["pricing"]["total_pesewas"] == 6300


def test_limit_follows_the_pricing_setting(client: TestClient, staff: Staff, order: dict[str, Any]) -> None:  # noqa: F811
    ok(client.put("/api/v1/settings/pricing", json={"cashier_discount_limit_percent": "5"}, headers=staff.owner.headers))
    assert error_code(adjust(client, staff.cashier, order, "percent_discount", "6")) == (403, "owner_admin_required")
    ok(adjust(client, staff.cashier, order, "percent_discount", "5"))


def test_cashiers_cannot_add_fixed_amounts_or_surcharges(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    assert error_code(adjust(client, staff.cashier, order, "amount_discount", "1.00")) == (403, "owner_admin_required")
    assert error_code(adjust(client, staff.cashier, order, "surcharge", "5.00")) == (403, "owner_admin_required")
    order = ok(adjust(client, staff.owner, order, "surcharge", "5.00"))
    order = ok(adjust(client, staff.owner, order, "amount_discount", "2.50"))
    assert order["pricing"]["adjustments_pesewas"] == 500 - 250
    assert order["pricing"]["total_pesewas"] == 7250


def test_owner_admin_has_no_limit(client: TestClient, staff: Staff, order: dict[str, Any]) -> None:  # noqa: F811
    order = ok(adjust(client, staff.owner, order, "percent_discount", "50"))
    order = ok(adjust(client, staff.owner, order, "surcharge", "3.00"))
    order = ok(adjust(client, staff.owner, order, "amount_discount", "1.00"))
    assert order["pricing"]["total_pesewas"] == 3500 + 300 - 100
    assert order["pricing"]["adjust_unlimited"] is True


# --- no on-screen approval (decision 13) -----------------------------------------------------------


def test_admin_credentials_in_an_adjustment_are_refused(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    """The removed "approval" field is now an unknown field: refused before
    anything is checked, so an admin password typed there is never verified,
    counted, logged or stored."""
    approval = {"username": OWNER_USERNAME, "password": OWNER_PASSWORD}
    response = adjust(client, staff.cashier, order, "percent_discount", "20", approval=approval)
    assert error_code(response) == (422, "validation_error")
    assert OWNER_PASSWORD not in response.text
    # Not even an Owner/Admin may send it.
    assert error_code(adjust(client, staff.owner, order, "surcharge", "1.00", approval=approval)) == (422, "validation_error")
    assert error_code(void(client, staff.owner, order, str(uuid.uuid4()), approval=approval)) == (422, "validation_error")
    assert not audit_rows(database, "orders.adjustment_added")
    assert OWNER_PASSWORD not in json.dumps([r.details for r in audit_rows(database)])


# --- voiding ---------------------------------------------------------------------------------------------


def test_voiding_discounts_and_surcharges(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "10"))
    order = ok(adjust(client, staff.owner, order, "surcharge", "2.00"))
    discount, surcharge = order["pricing"]["adjustments"]

    order = ok(void(client, staff.cashier, order, discount["id"]))  # raising the price: no approval
    voided = order["pricing"]["adjustments"][0]
    assert voided["voided_by"]["id"] == str(staff.cashier.id) and voided["void_reason"] == "Entered by mistake"
    assert voided["effect_pesewas"] is None
    assert order["pricing"]["total_pesewas"] == 7200
    assert error_code(void(client, staff.cashier, order, discount["id"])) == (409, "adjustment_voided")

    # Removing a surcharge lowers the price: only an Owner/Admin.
    assert error_code(void(client, staff.cashier, order, surcharge["id"])) == (403, "owner_admin_required")
    order = ok(void(client, staff.owner, order, surcharge["id"]))
    assert order["pricing"]["adjustments"][1]["voided_by"]["id"] == str(staff.owner.id)
    assert order["pricing"]["total_pesewas"] == 7000
    assert len(audit_rows(database, "orders.adjustment_voided")) == 2
    assert error_code(void(client, staff.cashier, order, str(uuid.uuid4()))) == (404, "not_found")


def test_total_never_goes_below_zero(client: TestClient, staff: Staff, printing: dict[str, Any]) -> None:  # noqa: F811
    order = priced_order(client, staff.cashier, printing["id"], pages=10)  # 7.00
    assert error_code(adjust(client, staff.owner, order, "amount_discount", "7.01")) == (409, "total_below_zero")
    order = ok(adjust(client, staff.owner, order, "amount_discount", "7.00"))
    assert order["pricing"]["total_pesewas"] == 0
    # Adding a cheaper line is fine; removing the line that pays for the discount is not.
    order = ok(
        client.post(
            f"{ORDERS}/{order['id']}/lines",
            json={
                "version": order["version"],
                "description": "Cover",
                "copies": 1,
                "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 1, "sides": "single"},
            },
            headers=staff.cashier.headers,
        )
    )
    response = client.post(
        f"{ORDERS}/{order['id']}/lines/{order['lines'][0]['id']}/remove",
        json={"version": order["version"]},
        headers=staff.cashier.headers,
    )
    assert error_code(response) == (409, "total_below_zero")


def test_percentage_discounts_follow_the_subtotal(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = priced_order(client, staff.cashier, printing["id"], pages=10)
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "10"))
    order = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{order['lines'][0]['id']}",
            json={"version": order["version"], "copies": 3},
            headers=staff.cashier.headers,
        )
    )
    assert (order["pricing"]["subtotal_pesewas"], order["pricing"]["adjustments_pesewas"]) == (2100, -210)


# --- when adjustments are not possible ---------------------------------------------------------------


def test_adjustments_need_an_open_priced_order(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    unpriced = ok(
        client.post(ORDERS, json={"lines": [{"description": "X", "copies": 1, "colour_mode": "colour"}]}, headers=staff.cashier.headers),
        201,
    )
    assert error_code(adjust(client, staff.cashier, unpriced, "percent_discount", "5")) == (409, "order_not_priced")

    order = priced_order(client, staff.cashier, printing["id"])
    assert error_code(adjust(client, staff.operator, order, "percent_discount", "5")) == (403, "forbidden")
    stale = {**order, "version": order["version"] + 5}
    assert error_code(adjust(client, staff.cashier, stale, "percent_discount", "5")) == (409, "order_changed")

    cancelled = ok(
        client.post(f"{ORDERS}/{order['id']}/cancel", json={"version": order["version"], "reason": "Customer left"}, headers=staff.cashier.headers)
    )
    assert error_code(adjust(client, staff.cashier, cancelled, "percent_discount", "5")) == (409, "order_closed")
    assert cancelled["pricing"]["can_adjust"] is False


def test_adjustment_input_is_validated(client: TestClient, staff: Staff, order: dict[str, Any]) -> None:  # noqa: F811
    post = lambda body: client.post(f"{ORDERS}/{order['id']}/adjustments", json={"version": order["version"], **body}, headers=staff.owner.headers)  # noqa: E731
    assert error_code(post({"kind": "percent_discount", "percent": "10", "reason": "  "})) == (422, "invalid_reason")
    assert error_code(post({"kind": "percent_discount", "amount": "1.00", "reason": "Why not"})) == (422, "invalid_adjustment")
    assert error_code(post({"kind": "surcharge", "percent": "5", "reason": "Why not"})) == (422, "invalid_adjustment")
    assert error_code(post({"kind": "percent_discount", "percent": "0", "reason": "Why not"}))[0] == 422
    assert error_code(post({"kind": "percent_discount", "percent": "101", "reason": "Why not"})) == (422, "invalid_amount")
    assert error_code(post({"kind": "amount_discount", "amount": "0.00", "reason": "Why not"}))[0] == 422
    assert error_code(post({"kind": "surcharge", "amount": "1.005", "reason": "Why not"})) == (422, "invalid_amount")
    assert error_code(post({"kind": "gift", "amount": "1.00", "reason": "Why not"})) == (422, "validation_error")


# --- the customer's price summary -----------------------------------------------------------------------


def test_price_summary_has_no_reasons_notes_phone_or_staff(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    customer = ok(
        client.post("/api/v1/customers", json={"full_name": "Ama Owusu", "phone": "024 123 4567"}, headers=staff.cashier.headers),
        201,
    )["customer"]
    line = {
        "description": "Thesis",
        "copies": 2,
        "notes": "Private note about the job",
        "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 50, "sides": "double"},
    }
    order = ok(
        client.post(
            ORDERS,
            json={"customer_id": customer["id"], "customer_notes": "Secret instructions", "lines": [line]},
            headers=staff.cashier.headers,
        ),
        201,
    )
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "10", reason="Owner's cousin, keep quiet"))
    summary = ok(client.get(f"{ORDERS}/{order['id']}/price-summary", headers=staff.cashier.headers))
    assert summary["order_number"] == order["order_number"] and summary["customer_name"] == "Ama Owusu"
    assert summary["is_priced"] is True
    (summary_line,) = summary["lines"]
    assert (summary_line["service_name"], summary_line["subtotal"]) == ("Document printing", "70.00")
    assert summary_line["charges"][0]["unit_price"] == "0.70"
    assert summary["adjustments"] == [{"label": "Discount (10 %)", "amount": "-7.00"}]
    assert (summary["subtotal"], summary["total"]) == ("70.00", "63.00")
    text = json.dumps(summary)
    for private in ("cousin", "Private note", "Secret", "024", "Kofi", "Abena"):
        assert private not in text


# --- the database guards adjustments ------------------------------------------------------------------


def test_adjustments_can_only_be_voided_never_changed_or_deleted(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "10"))
    adjustment_id = uuid.UUID(order["pricing"]["adjustments"][0]["id"]).hex
    connection = sqlite3.connect(database.path)
    try:
        for statement in (
            "UPDATE order_adjustments SET reason = 'changed'",
            "UPDATE order_adjustments SET basis_points = 9000",
            "UPDATE order_adjustments SET approved_by_employee_id = employee_id",
            "DELETE FROM order_adjustments",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)
        # A cashier-limit check constraint example: reason must be given.
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE order_adjustments SET voided_at = '2026-12-15T10:00:00.000000Z', "
                "voided_by_employee_id = employee_id, void_reason = '' WHERE id = ?",
                (adjustment_id,),
            )
        # Voiding once is allowed; afterwards nothing changes.
        connection.execute(
            "UPDATE order_adjustments SET voided_at = '2026-12-15T10:00:00.000000Z', "
            "voided_by_employee_id = employee_id, void_reason = 'Mistake' WHERE id = ?",
            (adjustment_id,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE order_adjustments SET void_reason = 'Other reason'")
        connection.rollback()
    finally:
        connection.close()


def test_new_price_list_does_not_change_adjusted_totals(
    client: TestClient, staff: Staff, printing: dict[str, Any], order: dict[str, Any]  # noqa: F811
) -> None:
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "10"))
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, printing["id"], [{"component": "side_rate", "selector": {"paper_size": "a4", "colour": "black_white"}, "amount": "9.00"}]))
    publish(client, staff.owner)
    assert ok(get(client, staff.cashier, order))["pricing"]["total_pesewas"] == 6300


def test_approver_columns_stay_empty(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "5"))
    order = ok(adjust(client, staff.owner, order, "surcharge", "2.00"))
    order = ok(void(client, staff.owner, order, order["pricing"]["adjustments"][1]["id"]))
    connection = sqlite3.connect(database.path)
    try:
        rows = connection.execute(
            "SELECT approved_by_employee_id, void_approved_by_employee_id FROM order_adjustments"
        ).fetchall()
    finally:
        connection.close()
    assert rows == [(None, None), (None, None)]
