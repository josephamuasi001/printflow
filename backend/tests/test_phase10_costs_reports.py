"""Phase 10: direct-cost snapshots, uncosted history and separate reports."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.db.session import Database
from backend.app.models.cost_list import CostListVersion
from backend.app.models.order_line import OrderLine
from backend.tests.auth_helpers import audit_rows
from backend.tests.order_helpers import ORDERS, Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.pricing_helpers import new_service, ok, publish, set_prices, start_draft

COST_LISTS = "/api/v1/cost-lists"
REPORTS = "/api/v1/reports"
PAYMENTS = "/api/v1/payments"


def _service_and_price(client: TestClient, who: Any) -> dict[str, Any]:
    service = new_service(
        client,
        who,
        name="Scanning",
        category="scanning",
        pricing_method="per_unit",
        unit_label="page",
    )
    start_draft(client, who)
    response = set_prices(
        client,
        who,
        service["id"],
        [{"component": "unit_rate", "selector": {}, "amount": "1.00"}],
    )
    assert response.status_code == 200, response.text
    publish(client, who)
    return service


def _priced_order(client: TestClient, who: Any, service_id: str) -> dict[str, Any]:
    return ok(
        client.post(
            ORDERS,
            json={
                "lines": [
                    {
                        "description": "Scanned pages",
                        "copies": 1,
                        "pricing": {"service_id": service_id, "quantity": "10"},
                    }
                ]
            },
            headers=who.headers,
        ),
        201,
    )


def _publish_cost(client: TestClient, who: Any, service_id: str, amount: str) -> dict[str, Any]:
    draft_response = client.post(f"{COST_LISTS}/draft", json={}, headers=who.headers)
    assert draft_response.status_code == 201, draft_response.text
    response = client.put(
        f"{COST_LISTS}/draft/services/{service_id}",
        json={"rates": [{"component": "unit_rate", "selector": {}, "amount": amount}]},
        headers=who.headers,
    )
    assert response.status_code == 200, response.text
    draft = response.json()
    published = client.post(
        f"{COST_LISTS}/draft/publish",
        json={"revision": draft["revision"]},
        headers=who.headers,
    )
    assert published.status_code == 200, published.text
    return published.json()


def test_cost_snapshots_are_versioned_and_existing_uncosted_lines_stay_uncosted(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    service = _service_and_price(client, staff.owner)
    historic = _priced_order(client, staff.owner, service["id"])
    cost_v1 = _publish_cost(client, staff.owner, service["id"], "0.25")
    assert error_code(client.get(f"{COST_LISTS}/current", headers=staff.cashier.headers)) == (403, "forbidden")
    current = _priced_order(client, staff.owner, service["id"])
    assert all(not key.startswith("cost_") for key in current["lines"][0])

    with database.read() as session:
        old_line = session.scalar(select(OrderLine).where(OrderLine.order_id == uuid.UUID(historic["id"])))
        new_line = session.scalar(select(OrderLine).where(OrderLine.order_id == uuid.UUID(current["id"])))
        assert old_line is not None and new_line is not None
        assert old_line.cost_list_version_id is None
        assert old_line.cost_subtotal_pesewas is None
        assert new_line.cost_list_version_id == uuid.UUID(cost_v1["id"])
        assert new_line.cost_subtotal_pesewas == 250

    cost_v2 = _publish_cost(client, staff.owner, service["id"], "0.30")
    corrected = client.patch(
        f"{ORDERS}/{current['id']}/lines/{current['lines'][0]['id']}",
        json={
            "version": current["version"],
            "pricing": {"service_id": service["id"], "quantity": "20"},
        },
        headers=staff.owner.headers,
    )
    assert corrected.status_code == 200, corrected.text
    newer = _priced_order(client, staff.owner, service["id"])
    with database.read() as session:
        old_snapshot = session.scalar(select(OrderLine).where(OrderLine.order_id == uuid.UUID(current["id"])))
        new_snapshot = session.scalar(select(OrderLine).where(OrderLine.order_id == uuid.UUID(newer["id"])))
        assert old_snapshot is not None and old_snapshot.cost_list_version_id == uuid.UUID(cost_v1["id"])
        assert old_snapshot.cost_subtotal_pesewas == 500
        assert new_snapshot is not None and new_snapshot.cost_list_version_id == uuid.UUID(cost_v2["id"])
        assert new_snapshot.cost_subtotal_pesewas == 300

    with pytest.raises(IntegrityError):
        with database.transaction() as session:
            version = session.get(CostListVersion, uuid.UUID(cost_v1["id"]))
            assert version is not None
            version.note = "cannot mutate a published cost list"
            session.flush()

    assert [row.action for row in audit_rows(database) if row.action.startswith("costs.")] == [
        "costs.draft_created",
        "costs.draft_service_costs_set",
        "costs.cost_list_published",
        "costs.draft_created",
        "costs.draft_service_costs_set",
        "costs.cost_list_published",
    ]


def test_reports_separate_order_profit_from_cash_and_enforce_admin_permission(
    client: TestClient, staff: Staff  # noqa: F811
) -> None:
    service = _service_and_price(client, staff.owner)
    uncosted = _priced_order(client, staff.owner, service["id"])
    _publish_cost(client, staff.owner, service["id"], "0.25")
    active = _priced_order(client, staff.owner, service["id"])
    cancelled = _priced_order(client, staff.owner, service["id"])

    start = date.today().replace(day=1).isoformat()
    end = date.today().isoformat()
    query = f"?date_from={start}&date_to={end}"
    for who in (staff.cashier, staff.operator):
        assert error_code(client.get(f"{REPORTS}/orders" + query, headers=who.headers)) == (403, "forbidden")
        assert error_code(client.get(f"{REPORTS}/cash" + query, headers=who.headers)) == (403, "forbidden")

    for order in (active, cancelled):
        payment = client.post(
            f"{PAYMENTS}/orders/{order['id']}",
            json={"method": "cash", "amount": "3.00", "idempotency_key": str(uuid.uuid4())},
            headers=staff.owner.headers,
        )
        assert payment.status_code == 201, payment.text
    cancelled_response = client.post(
        f"{ORDERS}/{cancelled['id']}/cancel",
        json={"version": cancelled["version"], "reason": "Customer cancelled"},
        headers=staff.owner.headers,
    )
    assert cancelled_response.status_code == 200, cancelled_response.text

    order_report = ok(client.get(f"{REPORTS}/orders{query}", headers=staff.owner.headers))
    assert (order_report["revenue_pesewas"], order_report["costed_revenue_pesewas"]) == (2000, 1000)
    assert (order_report["direct_cost_pesewas"], order_report["gross_profit_pesewas"]) == (250, 750)
    assert (order_report["costed_orders"], order_report["uncosted_orders"], order_report["cancelled_orders"]) == (1, 1, 1)
    uncosted_row = next(row for row in order_report["orders"] if row["order_id"] == uncosted["id"])
    assert uncosted_row["uncosted_lines"] == 1

    cash_report = ok(client.get(f"{REPORTS}/cash{query}", headers=staff.owner.headers))
    assert (cash_report["received_pesewas"], cash_report["applied_pesewas"]) == (600, 600)
    assert cash_report["cancelled_order_applied_pesewas"] == 300
    assert cash_report["rows"][0]["method"] == "cash"
