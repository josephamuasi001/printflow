"""Phase 6 M2: prices on order lines, snapshots and order totals.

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
from backend.tests.order_helpers import (  # noqa: F401
    ORDERS,
    Person,
    Staff,
    details,
    error_code,
    events,
    get,
    moved,
    new_order,
    staff,
)
from backend.tests.pricing_helpers import (
    DRAFT,
    PRINTING_RATES,
    SERVICES,
    a4,
    calc,
    new_service,
    ok,
    publish,
    publish_with_old_taxes,
    published_printing,
    set_prices,
    start_draft,
)


def priced_line(service_id: str, description: str = "Thesis", copies: int = 1, **pricing: Any) -> dict[str, Any]:
    pricing.setdefault("selections", a4())
    if "pages" in pricing:
        pricing.setdefault("sides", "single")
    return {"description": description, "copies": copies, "pricing": {"service_id": service_id, **pricing}}


def create(client: TestClient, who: Person, *lines: dict[str, Any]) -> dict[str, Any]:
    return ok(client.post(ORDERS, json={"lines": list(lines)}, headers=who.headers), 201)


def scanning(client: TestClient, who: Person, rate: str = "0.50") -> dict[str, Any]:
    """A per-page scanning service, priced in a new published version."""
    service = new_service(client, who)
    start_draft(client, who)
    ok(set_prices(client, who, service["id"], [{"component": "unit_rate", "amount": rate}]))
    publish(client, who)
    return service


def active_lines(order: dict[str, Any]) -> list[dict[str, Any]]:
    return [line for line in order["lines"] if line["removed_at"] is None]


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return published_printing(client, staff.owner)


# --- pricing new lines ------------------------------------------------------------------------------


def test_priced_line_matches_the_calculator_and_fills_the_totals(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(
        client,
        staff.cashier,
        priced_line(printing["id"], copies=2, pages=5, sides="double"),
        priced_line(printing["id"], "Poster", selections=a4("colour"), pages=3, sides="single"),
    )
    first, second = order["lines"]
    expected = ok(calc(client, staff.cashier, printing["id"], selections=a4(), pages=5, sides="double", quantity=2))
    assert first["price"]["subtotal_pesewas"] == expected["subtotal_pesewas"] == 700  # 10 sides x 0.70
    assert first["price"]["charges"] == expected["charges"]
    assert (first["price"]["printed_sides"], first["price"]["sheets"]) == (10, 6)
    assert first["price"]["price_list_version_no"] == 1
    assert first["price"]["service_name"] == "Document printing"
    assert first["price"]["inputs"]["sides"] == "double" and first["price"]["inputs"]["pages"] == 5
    # Printing lines take their colour mode from the colour choice.
    assert (first["colour_mode"], second["colour_mode"]) == ("black_white", "colour")
    assert second["colour_mode_label"] == "Colour"
    assert second["price"]["subtotal_pesewas"] == 600  # 3 sides x 2.00

    pricing = order["pricing"]
    assert pricing["is_priced"] is True and pricing["unpriced_lines"] == 0
    assert (pricing["subtotal_pesewas"], pricing["adjustments_pesewas"], pricing["tax_pesewas"]) == (1300, 0, 0)
    assert (pricing["total_pesewas"], pricing["total"]) == (1300, "13.00")
    assert pricing["taxes"] == [] and pricing["adjustments"] == []
    assert pricing["can_adjust"] is False and pricing["adjust_unlimited"] is False  # T1: no staff discounts

    listed = ok(client.get(ORDERS, headers=staff.cashier.headers))["orders"][0]
    assert (listed["total_pesewas"], listed["total"]) == (1300, "13.00")


def test_unpriced_lines_leave_the_total_blank_until_every_line_is_priced(
    client: TestClient, database: Database, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(
        client,
        staff.cashier,
        priced_line(printing["id"], pages=2),
        {"description": "Unpriced for now", "copies": 1, "colour_mode": "black_white"},
    )
    pricing = order["pricing"]
    assert pricing["is_priced"] is False and pricing["unpriced_lines"] == 1
    assert pricing["subtotal_pesewas"] is None and pricing["total_pesewas"] is None and pricing["total"] is None
    assert order["lines"][1]["price"] is None
    assert pricing["can_adjust"] is False

    later = order["lines"][1]
    response = client.patch(
        f"{ORDERS}/{order['id']}/lines/{later['id']}",
        json={"version": order["version"], "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 4, "sides": "single"}},
        headers=staff.cashier.headers,
    )
    order = ok(response)
    assert order["pricing"]["is_priced"] is True
    assert order["pricing"]["total_pesewas"] == 140 + 280  # 2 + 4 sides x 0.70
    event = events(database, order["id"])[-1]
    assert details(event) == {"line_no": 2, "priced": True}  # flags only, never amounts


def test_phase_5_style_orders_stay_unpriced(client: TestClient, staff: Staff) -> None:  # noqa: F811
    order = new_order(client, staff.cashier)
    assert order["pricing"]["is_priced"] is False and order["pricing"]["unpriced_lines"] == 2
    assert all(line["price"] is None for line in order["lines"])


def test_unpriced_line_still_needs_a_colour_mode(client: TestClient, staff: Staff) -> None:  # noqa: F811
    response = client.post(ORDERS, json={"lines": [{"description": "X", "copies": 1}]}, headers=staff.cashier.headers)
    assert error_code(response) == (422, "invalid_colour_mode")


def test_no_published_price_list(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    response = client.post(ORDERS, json={"lines": [priced_line(service["id"], selections={})]}, headers=staff.cashier.headers)
    assert error_code(response) == (404, "no_published_price_list")


def test_service_rules(client: TestClient, staff: Staff, printing: dict[str, Any]) -> None:  # noqa: F811
    scan = scanning(client, staff.owner)
    post = lambda *lines: client.post(ORDERS, json={"lines": list(lines)}, headers=staff.cashier.headers)  # noqa: E731

    assert error_code(post(priced_line(str(uuid.uuid4()), selections={}))) == (422, "unknown_service")
    # Per-unit services take a quantity and copies stay at 1.
    assert error_code(post(priced_line(scan["id"], selections={}))) == (422, "quantity_required")
    assert error_code(post(priced_line(scan["id"], selections={}, copies=2, quantity="10"))) == (422, "copies_not_used")
    assert error_code(post(priced_line(printing["id"], pages=1, quantity="3"))) == (422, "quantity_not_used")
    order = ok(post(priced_line(scan["id"], "Scan", selections={}, quantity="12")), 201)
    assert order["lines"][0]["price"]["subtotal_pesewas"] == 600
    assert order["lines"][0]["colour_mode"] is None and order["lines"][0]["colour_mode_label"] is None
    # Colour belongs to printing only and must agree with the colour choice.
    line = priced_line(scan["id"], selections={}, quantity="1")
    assert error_code(post({**line, "colour_mode": "colour"})) == (422, "colour_mode_not_used")
    line = priced_line(printing["id"], pages=1)
    assert error_code(post({**line, "colour_mode": "colour"})) == (422, "colour_mode_mismatch")
    assert ok(post({**line, "colour_mode": "black_white"}), 201)["lines"][0]["colour_mode"] == "black_white"
    # Engine checks still apply (unknown choice, numbers as exact text).
    assert error_code(post(priced_line(printing["id"], selections=a4() | {"paper_size": "a9"}, pages=1)))[0] == 422
    bad = priced_line(scan["id"], selections={}, quantity="1.234")
    assert error_code(post(bad)) == (422, "invalid_amount")


def test_archived_service_cannot_be_used_for_new_work(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=2))
    ok(client.post(f"{SERVICES}/{printing['id']}/archive", headers=staff.owner.headers))
    response = client.post(ORDERS, json={"lines": [priced_line(printing["id"], pages=1)]}, headers=staff.cashier.headers)
    assert error_code(response) == (409, "service_archived")
    # A correction to a line already priced with it is still possible.
    line = order["lines"][0]
    response = client.patch(
        f"{ORDERS}/{order['id']}/lines/{line['id']}",
        json={"version": order["version"], "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 3, "sides": "single"}},
        headers=staff.cashier.headers,
    )
    assert ok(response)["lines"][0]["price"]["subtotal_pesewas"] == 210


# --- snapshots and price changes ---------------------------------------------------------------------


def _publish_new_a4_rate(client: TestClient, who: Person, service_id: str, amount: str) -> None:
    start_draft(client, who)
    rates = [dict(rate) for rate in PRINTING_RATES]
    rates[0] = {**rates[0], "amount": amount}  # A4 black and white per side
    ok(set_prices(client, who, service_id, rates))
    publish(client, who)


def test_price_change_keeps_saved_lines_and_corrections_keep_their_price_list(
    client: TestClient, database: Database, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=10))
    old_line = order["lines"][0]
    assert old_line["price"]["subtotal_pesewas"] == 700

    _publish_new_a4_rate(client, staff.owner, printing["id"], "1.00")  # version 2

    # Saved lines are not touched by the new price list.
    order = ok(get(client, staff.cashier, order))
    assert order["lines"][0]["price"] == old_line["price"]

    # A new line uses the latest published list.
    order = ok(
        client.post(
            f"{ORDERS}/{order['id']}/lines",
            json={"version": order["version"], **priced_line(printing["id"], "New", pages=10)},
            headers=staff.cashier.headers,
        )
    )
    new_line = order["lines"][1]
    assert (new_line["price"]["price_list_version_no"], new_line["price"]["subtotal_pesewas"]) == (2, 1000)

    # Correcting the old line (copies, or its choices on the same service)
    # keeps its ORIGINAL price list: still 0.70 a side.
    order = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{old_line['id']}",
            json={"version": order["version"], "copies": 2},
            headers=staff.cashier.headers,
        )
    )
    corrected = order["lines"][0]
    assert (corrected["price"]["price_list_version_no"], corrected["price"]["subtotal_pesewas"]) == (1, 1400)
    assert details(events(database, order["id"])[-1]) == {
        "line_no": 1,
        "copies": {"from": 1, "to": 2},
        "price_changed": True,
    }
    order = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{old_line['id']}",
            json={"version": order["version"], "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 5, "sides": "single"}},
            headers=staff.cashier.headers,
        )
    )
    assert order["lines"][0]["price"]["price_list_version_no"] == 1
    assert order["lines"][0]["price"]["subtotal_pesewas"] == 700  # 5 sides x 2 copies x 0.70
    assert order["pricing"]["total_pesewas"] == 700 + 1000

    # Choosing ANOTHER service is new work: the latest price list.
    scan = scanning(client, staff.owner)  # version 3
    order = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{old_line['id']}",
            json={
                "version": order["version"],
                "copies": 1,
                "pricing": {"service_id": scan["id"], "quantity": "4"},
            },
            headers=staff.cashier.headers,
        )
    )
    switched = order["lines"][0]
    assert (switched["price"]["price_list_version_no"], switched["price"]["subtotal_pesewas"]) == (3, 200)
    assert switched["colour_mode"] is None  # scanning has no colour mode
    assert details(events(database, order["id"])[-1]) == {
        "line_no": 1,
        "copies": {"from": 2, "to": 1},
        "colour_mode": {"from": "black_white", "to": None},
        "service_changed": True,
        "price_changed": True,
    }


def test_colour_of_a_priced_line_changes_through_its_choices(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=1))
    line = order["lines"][0]
    response = client.patch(
        f"{ORDERS}/{order['id']}/lines/{line['id']}",
        json={"version": order["version"], "colour_mode": "colour"},
        headers=staff.cashier.headers,
    )
    assert error_code(response) == (422, "colour_mode_priced")
    order = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{line['id']}",
            json={"version": order["version"], "pricing": {"service_id": printing["id"], "selections": a4("colour"), "pages": 1, "sides": "single"}},
            headers=staff.cashier.headers,
        )
    )
    assert order["lines"][0]["colour_mode"] == "colour" and order["lines"][0]["price"]["subtotal_pesewas"] == 200


def test_removing_a_line_updates_the_totals(client: TestClient, staff: Staff, printing: dict[str, Any]) -> None:  # noqa: F811
    order = create(client, staff.cashier, priced_line(printing["id"], pages=1), priced_line(printing["id"], pages=2))
    assert order["pricing"]["total_pesewas"] == 210
    removed = ok(
        client.post(
            f"{ORDERS}/{order['id']}/lines/{order['lines'][1]['id']}/remove",
            json={"version": order["version"]},
            headers=staff.cashier.headers,
        )
    )
    assert removed["pricing"]["total_pesewas"] == 70
    # The removed line keeps its price snapshot (history), but is not counted.
    assert removed["lines"][1]["removed_at"] is not None and removed["lines"][1]["price"]["subtotal_pesewas"] == 140

    # Removing the last unpriced line completes the total.
    mixed = create(
        client,
        staff.cashier,
        priced_line(printing["id"], pages=1),
        {"description": "Later", "copies": 1, "colour_mode": "colour"},
    )
    assert mixed["pricing"]["total_pesewas"] is None
    done = ok(
        client.post(
            f"{ORDERS}/{mixed['id']}/lines/{mixed['lines'][1]['id']}/remove",
            json={"version": mixed["version"]},
            headers=staff.cashier.headers,
        )
    )
    assert done["pricing"]["total_pesewas"] == 70


def test_taxes_of_an_old_price_list_are_added(
    client: TestClient, staff: Staff, printing: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Taxes are off and cannot be published now, but a list published with
    taxes before that (the real list 3) still prices orders consistently."""
    start_draft(client, staff.owner)
    ok(client.put(f"{DRAFT}/taxes", json={"taxes": [{"name": "Test tax", "rate_percent": "12.5"}]}, headers=staff.owner.headers))
    publish_with_old_taxes(client, staff.owner, monkeypatch)
    order = create(client, staff.cashier, priced_line(printing["id"], pages=3))  # 2.10
    pricing = order["pricing"]
    assert pricing["subtotal_pesewas"] == 210
    assert pricing["taxes"] == [{"name": "Test tax", "rate_basis_points": 1250, "amount_pesewas": 26, "amount": "0.26"}]
    assert (pricing["tax_pesewas"], pricing["total_pesewas"]) == (26, 236)  # 26.25 rounds half-up to 26


# --- who sees prices -------------------------------------------------------------------------------


def test_operators_see_no_prices_anywhere(
    client: TestClient, database: Database, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=4))
    seen = ok(get(client, staff.operator, order))
    assert "pricing" not in seen
    assert all("price" not in line for line in seen["lines"])
    listed = ok(client.get(ORDERS, headers=staff.operator.headers))["orders"]
    assert listed and all("total" not in o and "total_pesewas" not in o for o in listed)
    moved_order = moved(client, staff.operator, order, "in_progress")
    assert "pricing" not in moved_order and all("price" not in line for line in moved_order["lines"])
    assert error_code(client.get(f"{ORDERS}/{order['id']}/price-summary", headers=staff.operator.headers)) == (
        403,
        "forbidden",
    )
    # History, which operators can read, carries no amounts.
    history = ok(client.get(f"{ORDERS}/{order['id']}/history", headers=staff.operator.headers))["events"]
    text = json.dumps(history)
    assert "pesewas" not in text and "280" not in text and "2.80" not in text


def test_customer_order_list_shows_totals_to_pricing_viewers(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    customer = ok(
        client.post("/api/v1/customers", json={"full_name": "Ama Owusu", "phone": "024 123 4567"}, headers=staff.cashier.headers),
        201,
    )["customer"]
    ok(client.post(ORDERS, json={"customer_id": customer["id"], "lines": [priced_line(printing["id"], pages=1)]}, headers=staff.cashier.headers), 201)
    listed = ok(client.get(f"/api/v1/customers/{customer['id']}/orders", headers=staff.cashier.headers))["orders"]
    assert listed[0]["total"] == "0.70"


# --- the database guards the totals -----------------------------------------------------------------


def test_database_refuses_totals_that_do_not_add_up(
    client: TestClient, database: Database, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=1))
    connection = sqlite3.connect(database.path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE orders SET total_pesewas = 999 WHERE id = ?", (uuid.UUID(order["id"]).hex,))
        with pytest.raises(sqlite3.IntegrityError):
            # Half a price: the six price fields go together.
            connection.execute("UPDATE order_lines SET priced_at = NULL")
        with pytest.raises(sqlite3.IntegrityError):
            # A line needs a service or a colour mode.
            connection.execute("UPDATE order_lines SET colour_mode = NULL, service_id = NULL")
    finally:
        connection.close()
