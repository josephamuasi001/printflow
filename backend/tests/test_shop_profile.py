"""S1: the shop's own details.

Any print shop installs PrintFlow; each installation is one shop. The owner
saves the shop's name, phone, location, Mobile Money number and account name
and a receipt message. Only the name is shown before sign-in; every signed-in
employee can read the rest (receipts, the MoMo number at payment); only an
Owner/Admin changes them, audited by field name, never by value."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.app.models.app_metadata import DATABASE_CREATED_AT_KEY, INSTALLATION_ID_KEY, AppMetadata
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.conftest import AUTH_HEADERS
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.pricing_helpers import ok

SHOP = "/api/v1/settings/shop"
SHOP_NAME = "/api/v1/settings/shop-name"

FULL = {
    "name": "  Accra   Print  Hub ",
    "phone": "024 555 0101",
    "location": "Osu, Oxford Street",
    "momo_number": "+233 24 555 0102",
    "momo_name": "Accra Print Hub Ltd",
    "receipt_footer": "Thank you for printing with us!",
}


def put(client: TestClient, who: Any, body: dict[str, Any]) -> Any:
    return client.put(SHOP, json=body, headers=who.headers)


def error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def test_a_new_installation_has_no_shop_yet(client: TestClient, staff: Staff) -> None:  # noqa: F811
    assert ok(client.get(SHOP_NAME, headers=AUTH_HEADERS)) == {"name": None}
    assert ok(client.get(SHOP, headers=staff.owner.headers)) == {
        "name": None,
        "phone": None,
        "location": None,
        "momo_number": None,
        "momo_name": None,
        "receipt_footer": None,
        "portal_colour": None,
        "set_up": False,
    }


def test_the_owner_saves_the_shop_details(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    with database.read() as session:
        identity = {k: session.get(AppMetadata, k).value for k in (INSTALLATION_ID_KEY, DATABASE_CREATED_AT_KEY)}

    saved = ok(put(client, staff.owner, FULL))
    assert saved == {
        "name": "Accra Print Hub",  # one line, single spaces
        "phone": "024 555 0101",
        "location": "Osu, Oxford Street",
        "momo_number": "+233 24 555 0102",
        "momo_name": "Accra Print Hub Ltd",
        "receipt_footer": "Thank you for printing with us!",
        "portal_colour": None,
        "set_up": True,
    }
    # Before sign-in only the name; signed-in staff read everything.
    assert ok(client.get(SHOP_NAME, headers=AUTH_HEADERS)) == {"name": "Accra Print Hub"}
    assert ok(client.get(SHOP, headers=staff.cashier.headers)) == saved
    assert ok(client.get(SHOP, headers=staff.operator.headers))["momo_number"] == "+233 24 555 0102"

    [row] = audit_rows(database, "settings.shop_profile_changed")
    assert details_of(row) == {
        "changed": "name,phone,location,momo_number,momo_name,receipt_footer",
        "first_time": True,
    }
    assert "Accra" not in (row.details or "") and "555" not in (row.details or "")

    # Saving the same again changes nothing and is not audited.
    ok(put(client, staff.owner, FULL))
    assert len(audit_rows(database, "settings.shop_profile_changed")) == 1

    # Clearing an optional detail removes it; only that field is recorded.
    cleared = ok(put(client, staff.owner, {**FULL, "receipt_footer": ""}))
    assert cleared["receipt_footer"] is None
    assert details_of(audit_rows(database, "settings.shop_profile_changed")[-1]) == {
        "changed": "receipt_footer",
        "first_time": False,
    }
    # The installation's identity rows are untouched (and still protected).
    with database.read() as session:
        assert {k: session.get(AppMetadata, k).value for k in identity} == identity


def test_only_an_owner_changes_them(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    for who in (staff.cashier, staff.operator):
        assert error(put(client, who, FULL)) == (403, "forbidden")
    assert client.get(SHOP).status_code == 401  # no app token at all
    assert ok(client.get(SHOP_NAME, headers=AUTH_HEADERS)) == {"name": None}
    assert audit_rows(database, "settings.shop_profile_changed") == []


def test_details_are_checked(client: TestClient, staff: Staff) -> None:  # noqa: F811
    owner = staff.owner
    assert error(put(client, owner, {**FULL, "name": "   "})) == (422, "name_required")
    assert error(put(client, owner, {**FULL, "name": "A"})) == (422, "invalid_name")
    assert error(put(client, owner, {**FULL, "name": "x" * 81})) == (422, "invalid_name")
    assert error(put(client, owner, {**FULL, "phone": "call me"})) == (422, "invalid_phone")
    assert error(put(client, owner, {**FULL, "momo_number": "12"})) == (422, "invalid_momo_number")
    assert error(put(client, owner, {**FULL, "momo_number": "", "momo_name": "Someone"})) == (422, "momo_number_required")
    assert error(put(client, owner, {**FULL, "receipt_footer": "y" * 201})) == (422, "invalid_receipt_footer")
    assert put(client, owner, {**FULL, "colour": "blue"}).status_code == 422  # unknown fields refused
    # Only the name is needed.
    assert ok(put(client, owner, {"name": "Kumasi Copies"}))["phone"] is None


def test_the_customer_page_colour(client: TestClient, staff: Staff) -> None:  # noqa: F811
    """D2: the shop's own colour on the customer pages; too pale for white writing is refused."""
    owner = staff.owner
    saved = ok(put(client, owner, {**FULL, "portal_colour": "#2563eb"}))
    assert saved["portal_colour"] == "#2563EB"
    assert error(put(client, owner, {**FULL, "portal_colour": "#F59E0B"})) == (422, "portal_colour_too_pale")
    assert error(put(client, owner, {**FULL, "portal_colour": "blue"})) == (422, "invalid_portal_colour")
    assert error(put(client, owner, {**FULL, "portal_colour": "#12345"})) == (422, "invalid_portal_colour")
    assert ok(put(client, owner, {**FULL, "portal_colour": ""}))["portal_colour"] is None  # back to orange
