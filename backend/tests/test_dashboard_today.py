"""UI revamp U2: GET /api/v1/dashboard/today, the daily overview.

Today's figures follow the permissions staff already have: operators see
open orders only and no money; the front desk and Owner/Admin also see the
money taken today (in four-hour blocks), order totals and collections."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from backend.app.services import dashboard
from backend.tests.order_helpers import ORDERS, Staff, new_order, staff  # noqa: F401
from backend.tests.pricing_helpers import ok
from backend.tests.test_payments import pay, printing, priced_order  # noqa: F401

TODAY = "/api/v1/dashboard/today"
WALK_IN = [{"description": "Flyer", "copies": 1, "colour_mode": "black_white"}]


def today(client: TestClient, who: Any) -> dict[str, Any]:
    response = client.get(TODAY, headers=who.headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def cancelled(client: TestClient, who: Any, order: dict[str, Any]) -> None:
    ok(client.post(f"{ORDERS}/{order['id']}/cancel", json={"version": order["version"], "reason": "Not needed"}, headers=who.headers))


def test_front_desk_sees_todays_orders_money_and_activity(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    walk_in = new_order(client, staff.cashier, lines=WALK_IN, walk_in_name="Yaw Boateng")
    assert pay(client, staff.cashier, priced_order["id"], "cash", "20.00").status_code == 201

    body = today(client, staff.cashier)
    now = datetime.now(UTC)
    assert body["day"] == now.date().isoformat()
    assert body["orders_today"] == 2
    assert body["status_counts"] == {"received": 2, "in_progress": 0, "ready_for_pickup": 0, "collected": 0, "cancelled": 0}
    assert body["collected_today"] == 0

    # Money: what was applied to orders today, in six four-hour blocks.
    assert body["revenue_pesewas"] == 2000
    assert body["block_hours"] == 4
    blocks = body["revenue_blocks"]
    assert len(blocks) == 6 and sum(blocks) == 2000 and blocks[now.hour // 4] == 2000
    assert body["payments_today"] == 1
    [payment] = body["payments"]
    assert payment["order_number"] == priced_order["order_number"]
    assert payment["applied_pesewas"] == 2000 and payment["method_label"] == "Cash"

    # Newest first, with the walk-in's name and the total (front desk sees prices).
    numbers = [o["order_number"] for o in body["recent_orders"]]
    assert numbers == [walk_in["order_number"], priced_order["order_number"]]
    assert body["recent_orders"][0]["customer_name"] == "Yaw Boateng"
    assert body["recent_orders"][1]["total_pesewas"] == 7000

    # Activity from the order history: who did what, never reasons or notes.
    assert [a["event_type"] for a in body["activity"]] == ["created", "created"]
    assert body["activity"][0]["employee_name"] == "Kofi Mensah"
    assert "reason" not in body["activity"][0]


def test_operators_get_open_orders_only_and_no_money(
    client: TestClient, staff: Staff, priced_order: dict[str, Any]  # noqa: F811
) -> None:
    gone = new_order(client, staff.cashier, lines=WALK_IN, walk_in_name="Yaw Boateng")
    cancelled(client, staff.owner, gone)  # T1: only the Owner/Admin cancels
    assert pay(client, staff.cashier, priced_order["id"], "cash", "20.00").status_code == 201

    body = today(client, staff.operator)
    assert body["revenue_pesewas"] is None
    assert body["revenue_blocks"] is None
    assert body["payments_today"] is None and body["payments"] is None
    assert body["collected_today"] is None
    # The cancelled order is hidden, as it is in the operator's Orders list.
    assert body["orders_today"] == 1
    assert body["status_counts"] == {"received": 1, "in_progress": 0, "ready_for_pickup": 0}
    assert [o["order_number"] for o in body["recent_orders"]] == [priced_order["order_number"]]
    assert body["recent_orders"][0]["total_pesewas"] is None
    assert {a["order_number"] for a in body["activity"]} == {priced_order["order_number"]}

    # The Owner sees the cancelled one too, and its cancellation in the activity.
    owner = today(client, staff.owner)
    assert owner["orders_today"] == 2 and owner["status_counts"]["cancelled"] == 1
    assert "cancelled" in [a["event_type"] for a in owner["activity"]]


def test_yesterdays_orders_are_not_today(client: TestClient, staff: Staff, monkeypatch) -> None:  # noqa: F811
    new_order(client, staff.cashier, lines=WALK_IN, walk_in_name="Yaw Boateng")
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    monkeypatch.setattr(dashboard, "clock", SimpleNamespace(utc_now=lambda: tomorrow))
    body = today(client, staff.cashier)
    assert body["day"] == tomorrow.date().isoformat()
    assert body["orders_today"] == 0 and body["recent_orders"] == [] and body["activity"] == []
    assert body["revenue_pesewas"] == 0 and body["revenue_blocks"] == [0] * 6


def test_signed_out_is_refused(client: TestClient, staff: Staff) -> None:  # noqa: F811
    assert client.get(TODAY).status_code == 401
