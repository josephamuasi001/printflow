"""UI revamp U3: GET /api/v1/reports/summary, the Reports & Analytics figures.

Owner/Admin only. Money is what payments applied to orders in the period,
summed in the backend in whole pesewas and split into time buckets whose
size follows the period's length."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from backend.tests.order_helpers import Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.test_payments import pay, printing, priced_order  # noqa: F401

SUMMARY = "/api/v1/reports/summary"
WALK_IN = [{"description": "Flyer", "copies": 3, "colour_mode": "black_white"}]


def summary(client: TestClient, who: Any, query: str) -> dict[str, Any]:
    response = client.get(f"{SUMMARY}?{query}", headers=who.headers)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def today() -> date:
    return datetime.now(UTC).date()


def test_one_day_in_four_hour_blocks_with_orders_methods_and_services(
    client: TestClient, staff: Staff, priced_order: dict[str, Any], printing: dict[str, Any]  # noqa: F811
) -> None:
    new_order(client, staff.cashier, lines=WALK_IN, walk_in_name="Yaw Boateng")
    assert pay(client, staff.cashier, priced_order["id"], "mobile_money", "20.00").status_code == 201
    assert pay(client, staff.cashier, priced_order["id"], "cash", "5.00").status_code == 201

    day = today().isoformat()
    body = summary(client, staff.owner, f"date_from={day}&date_to={day}")
    assert body["granularity"] == "hour_block"
    assert [b["key"] for b in body["buckets"]] == ["00", "04", "08", "12", "16", "20"]
    assert body["revenue_pesewas"] == 2500 and body["payments"] == 2
    assert sum(b["applied_pesewas"] for b in body["buckets"]) == 2500
    assert body["buckets"][datetime.now(UTC).hour // 4]["applied_pesewas"] == 2500

    assert body["orders"] == 2
    assert body["status_counts"]["received"] == 2 and body["collected"] == 0
    # Largest amount first, with the label the screens use.
    assert [(m["method_label"], m["payments"], m["applied_pesewas"]) for m in body["methods"]] == [
        ("Mobile Money", 1, 2000),
        ("Cash", 1, 500),
    ]
    # The priced line counts for its service; the walk-in flyer is not from the price list.
    kinds = {s["kind"]: s for s in body["services"]}
    assert kinds["service"]["service_id"] == printing["id"] and kinds["service"]["name"] == printing["name"]
    assert (kinds["unpriced"]["lines"], kinds["unpriced"]["copies"]) == (1, 3)


def test_bucket_size_follows_the_period(client: TestClient, staff: Staff) -> None:  # noqa: F811
    end = today()
    week = summary(client, staff.owner, f"date_from={end - timedelta(days=6)}&date_to={end}")
    assert week["granularity"] == "day" and len(week["buckets"]) == 7
    assert week["buckets"][-1]["key"] == end.isoformat()

    month = summary(client, staff.owner, f"date_from={end - timedelta(days=29)}&date_to={end}")
    assert month["granularity"] == "week" and len(month["buckets"]) == 5

    year = summary(client, staff.owner, f"date_from={end - timedelta(days=364)}&date_to={end}")
    assert year["granularity"] == "month" and len(year["buckets"]) in (12, 13)
    assert year["buckets"][0]["key"] == (end - timedelta(days=364)).isoformat()


def test_all_time_starts_at_the_first_record(client: TestClient, staff: Staff) -> None:  # noqa: F811
    end = today()
    empty = summary(client, staff.owner, f"date_to={end}")
    assert empty["date_from"] == end.isoformat() and empty["orders"] == 0 and empty["revenue_pesewas"] == 0

    new_order(client, staff.cashier, lines=WALK_IN, walk_in_name="Yaw Boateng")
    body = summary(client, staff.owner, f"date_to={end}")
    assert body["date_from"] == end.isoformat() and body["orders"] == 1


def test_only_owner_admin_and_valid_ranges(client: TestClient, staff: Staff) -> None:  # noqa: F811
    day = today()
    for who in (staff.cashier, staff.operator):
        assert client.get(f"{SUMMARY}?date_to={day}", headers=who.headers).status_code == 403
    backwards = client.get(f"{SUMMARY}?date_from={day}&date_to={day - timedelta(days=1)}", headers=staff.owner.headers)
    assert error_code(backwards) == (422, "invalid_date_range")
