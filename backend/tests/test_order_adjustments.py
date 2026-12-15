"""Phase 6 M2: discounts and surcharges, the cashier limit and Owner/Admin approval.

ALL AMOUNTS ARE ILLUSTRATIVE (tests only; see pricing_helpers.py).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.auth import policy
from backend.app.db.session import Database
from backend.tests.auth_helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    get_employee,
)
from backend.tests.order_helpers import ORDERS, Person, Staff, error_code, events, get, moved, staff  # noqa: F401
from backend.tests.pricing_helpers import a4, ok, published_printing, set_prices, start_draft, publish

OWNER_APPROVAL = {"username": OWNER_USERNAME, "password": OWNER_PASSWORD}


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
    assert adjustment["created_by"]["full_name"] == "Kofi Mensah" and adjustment["approved_by"] is None
    assert updated["version"] == order["version"] + 1

    (row,) = audit_rows(database, "orders.adjustment_added")
    assert row.actor_employee_id == staff.cashier.id and row.target_id == str(uuid.UUID(order["id"]))
    assert details_of(row) == {
        "adjustment_id": adjustment["id"],
        "kind": "percent_discount",
        "basis_points": 1000,
        "amount_pesewas": None,
        "approved_by_employee_id": None,
    }
    # Operators read the order history: adjustments are not in it.
    assert [e.event_type for e in events(database, order["id"])] == ["created"]


def test_above_the_limit_needs_an_owner_approval(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    response = adjust(client, staff.cashier, order, "percent_discount", "15")
    assert error_code(response) == (403, "approval_required")
    assert "10 %" in response.json()["error"]["message"]
    assert ok(get(client, staff.cashier, order))["version"] == order["version"]  # nothing saved

    approved = ok(adjust(client, staff.cashier, order, "percent_discount", "15", approval=OWNER_APPROVAL))
    (adjustment,) = approved["pricing"]["adjustments"]
    assert adjustment["approved_by"] == {"id": str(staff.owner.id), "full_name": "Abena Mensah"}
    assert adjustment["created_by"]["id"] == str(staff.cashier.id)
    assert approved["pricing"]["total_pesewas"] == 5950
    (row,) = audit_rows(database, "orders.adjustment_added")
    assert details_of(row)["approved_by_employee_id"] == str(staff.owner.id)


def test_all_discounts_together_count_towards_the_limit(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "6"))
    assert error_code(adjust(client, staff.cashier, order, "percent_discount", "5")) == (403, "approval_required")
    order = ok(adjust(client, staff.cashier, order, "percent_discount", "4"))  # exactly 10 % in total
    assert order["pricing"]["total_pesewas"] == 6300


def test_limit_follows_the_pricing_setting(client: TestClient, staff: Staff, order: dict[str, Any]) -> None:  # noqa: F811
    ok(client.put("/api/v1/settings/pricing", json={"cashier_discount_limit_percent": "5"}, headers=staff.owner.headers))
    assert error_code(adjust(client, staff.cashier, order, "percent_discount", "6")) == (403, "approval_required")
    ok(adjust(client, staff.cashier, order, "percent_discount", "5"))


def test_cashiers_need_approval_for_fixed_amounts_and_surcharges(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    assert error_code(adjust(client, staff.cashier, order, "amount_discount", "1.00")) == (403, "approval_required")
    assert error_code(adjust(client, staff.cashier, order, "surcharge", "5.00")) == (403, "approval_required")
    order = ok(adjust(client, staff.cashier, order, "surcharge", "5.00", approval=OWNER_APPROVAL))
    order = ok(adjust(client, staff.cashier, order, "amount_discount", "2.50", approval=OWNER_APPROVAL))
    assert order["pricing"]["adjustments_pesewas"] == 500 - 250
    assert order["pricing"]["total_pesewas"] == 7250


def test_owner_needs_no_approval(client: TestClient, staff: Staff, order: dict[str, Any]) -> None:  # noqa: F811
    order = ok(adjust(client, staff.owner, order, "percent_discount", "50"))
    order = ok(adjust(client, staff.owner, order, "surcharge", "3.00"))
    order = ok(adjust(client, staff.owner, order, "amount_discount", "1.00"))
    assert order["pricing"]["total_pesewas"] == 3500 + 300 - 100
    assert order["pricing"]["adjust_unlimited"] is True
    assert all(a["approved_by"] is None for a in order["pricing"]["adjustments"])


# --- approval sign-in ---------------------------------------------------------------------------------


def test_wrong_approval_password_is_refused_audited_and_counted(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any], caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    caplog.set_level(logging.DEBUG)
    wrong = {"username": OWNER_USERNAME, "password": "Not-the-password-99"}
    response = adjust(client, staff.cashier, order, "percent_discount", "20", approval=wrong)
    assert error_code(response) == (403, "approval_failed")
    assert get_employee(database, staff.owner.id).failed_login_count == 1
    (row,) = audit_rows(database, "orders.adjustment_approval")
    assert row.outcome == "failure" and row.actor_employee_id == staff.cashier.id
    assert details_of(row) == {"reason": "wrong_password", "failed_attempts": 1}
    assert not audit_rows(database, "orders.adjustment_added")
    # Neither password nor typed username is logged or audited.
    everything = caplog.text + json.dumps([r.details for r in audit_rows(database)])
    assert "Not-the-password-99" not in everything and OWNER_PASSWORD not in everything

    # The lockout applies, as at sign-in.
    for _ in range(policy.MAX_FAILED_LOGINS - 1):
        adjust(client, staff.cashier, order, "percent_discount", "20", approval=wrong)
    assert get_employee(database, staff.owner.id).locked_until is not None
    locked = adjust(client, staff.cashier, order, "percent_discount", "20", approval=OWNER_APPROVAL)
    assert error_code(locked) == (403, "approval_failed")


def test_unknown_or_unprivileged_approvers_are_refused(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    add_employee(database, "abena2", role="cashier", full_name="Second Cashier")
    for approval in (
        {"username": "nobody", "password": "Whatever-pass-12"},
        {"username": "abena2", "password": STAFF_PASSWORD},  # a cashier cannot approve
        {"username": "esi", "password": STAFF_PASSWORD},  # nor an operator
    ):
        response = adjust(client, staff.cashier, order, "percent_discount", "20", approval=approval)
        assert error_code(response) == (403, "approval_failed")
    reasons = [details_of(r)["reason"] for r in audit_rows(database, "orders.adjustment_approval")]
    assert reasons == ["unknown_account", "not_permitted", "not_permitted"]
    assert "nobody" not in json.dumps([r.details for r in audit_rows(database)])


def test_owner_acting_ignores_an_approval_field(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    wrong = {"username": OWNER_USERNAME, "password": "Not-the-password-99"}
    assert ok(adjust(client, staff.owner, order, "surcharge", "1.00", approval=wrong))["pricing"]["total_pesewas"] == 7100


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
    assert voided["effect_pesewas"] is None and voided["void_approved_by"] is None
    assert order["pricing"]["total_pesewas"] == 7200
    assert error_code(void(client, staff.cashier, order, discount["id"])) == (409, "adjustment_voided")

    # Removing a surcharge lowers the price: Owner/Admin approval.
    assert error_code(void(client, staff.cashier, order, surcharge["id"])) == (403, "approval_required")
    order = ok(void(client, staff.cashier, order, surcharge["id"], approval=OWNER_APPROVAL))
    assert order["pricing"]["adjustments"][1]["void_approved_by"]["id"] == str(staff.owner.id)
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


def test_cashier_cannot_approve_after_demotion_race(
    client: TestClient, database: Database, staff: Staff, order: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The approver is checked again inside the change's transaction."""
    from sqlalchemy import update

    from backend.app.models.employee import Employee
    from backend.app.services import adjustments

    real = adjustments.verify_approval

    def verify_then_demote(*args: Any, **kwargs: Any) -> uuid.UUID:
        approver = real(*args, **kwargs)
        with database.transaction() as session:
            session.execute(update(Employee).where(Employee.id == approver).values(role="cashier"))
        return approver

    monkeypatch.setattr(adjustments, "verify_approval", verify_then_demote)
    response = adjust(client, staff.cashier, order, "percent_discount", "20", approval=OWNER_APPROVAL)
    assert error_code(response) == (403, "approval_failed")
