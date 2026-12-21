"""S4: the owner's getting-started list on the dashboard.

Every tick comes from the shop's real data; the owner can hide the list
(kept, audited) and show it again. Only settings.manage sees or changes it.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.tests.auth_helpers import audit_rows, details_of, session_headers, setup_owner
from backend.tests.order_helpers import Staff, error_code, staff  # noqa: F401
from backend.tests.portal_helpers import key, printing  # noqa: F401
from backend.tests.pricing_helpers import ok, printing_service, published_printing, start_draft

URL = "/api/v1/settings/getting-started"


def _done(body: dict[str, Any]) -> dict[str, bool]:
    return {step["key"]: step["done"] for step in body["steps"]}


def test_a_new_shop_starts_with_nothing_done(client: TestClient) -> None:
    owner = setup_owner(client)
    body = ok(client.get(URL, headers=session_headers(owner["session_token"])))
    assert [(step["key"], step["optional"]) for step in body["steps"]] == [
        ("shop", False),
        ("prices", False),
        ("momo", True),
        ("staff", True),
        ("portal", True),
    ]
    assert _done(body) == {"shop": False, "prices": False, "momo": False, "staff": False, "portal": False}
    assert (body["hidden"], body["complete"], body["prices_drafted"]) == (False, False, False)


def test_steps_tick_from_the_shops_real_data(client: TestClient, staff: Staff) -> None:  # noqa: F811
    headers = staff.owner.headers
    assert _done(ok(client.get(URL, headers=headers)))["staff"] is True  # the owner plus two employees

    ok(client.put("/api/v1/settings/shop", json={"name": "Ho Print Point"}, headers=headers))
    assert _done(ok(client.get(URL, headers=headers)))["shop"] is True

    ok(
        client.put(
            "/api/v1/settings/shop",
            json={"name": "Ho Print Point", "momo_number": "024 555 0102"},
            headers=headers,
        )
    )
    assert _done(ok(client.get(URL, headers=headers)))["momo"] is False  # customers need the name too
    ok(
        client.put(
            "/api/v1/settings/shop",
            json={"name": "Ho Print Point", "momo_number": "024 555 0102", "momo_name": "Ho Print Point"},
            headers=headers,
        )
    )
    assert _done(ok(client.get(URL, headers=headers)))["momo"] is True

    printing_service(client, staff.owner)
    start_draft(client, staff.owner)
    body = ok(client.get(URL, headers=headers))
    assert (_done(body)["prices"], body["prices_drafted"]) == (False, True)


def test_prices_tick_once_published(client: TestClient, staff: Staff) -> None:  # noqa: F811
    published_printing(client, staff.owner)
    body = ok(client.get(URL, headers=staff.owner.headers))
    assert (_done(body)["prices"], body["prices_drafted"]) == (True, False)


def test_portal_ticks_when_customers_can_order(
    client: TestClient, staff: Staff, printing: dict[str, Any], key: str  # noqa: F811
) -> None:
    assert _done(ok(client.get(URL, headers=staff.owner.headers)))["portal"] is True


def test_hide_and_show_again_is_kept_and_audited(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    assert ok(client.put(URL, json={"hidden": True}, headers=staff.owner.headers))["hidden"] is True
    assert ok(client.get(URL, headers=staff.owner.headers))["hidden"] is True
    ok(client.put(URL, json={"hidden": True}, headers=staff.owner.headers))  # no change: not audited again
    assert ok(client.put(URL, json={"hidden": False}, headers=staff.owner.headers))["hidden"] is False
    rows = audit_rows(database, "settings.getting_started_hidden")
    assert [details_of(row) for row in rows] == [{"hidden": True}, {"hidden": False}]
    assert client.put(URL, json={"hidden": "yes"}, headers=staff.owner.headers).status_code == 422


def test_only_the_owner_sees_the_list(client: TestClient, staff: Staff) -> None:  # noqa: F811
    for person in (staff.cashier, staff.operator):
        assert error_code(client.get(URL, headers=person.headers))[0] == 403
        assert error_code(client.put(URL, json={"hidden": True}, headers=person.headers))[0] == 403
