"""S3: the shop's own name and details wherever PrintFlow speaks for the shop.

The customer pages ask the portal for the shop's name, phone and location.
The Mobile Money details customers pay to now live only in the shop's
details: the portal's MoMo form saves there too, and an older install's
portal-only MoMo details are shown until the shop's details are saved,
which moves them.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.portal.app import STATIC_DIR
from backend.app.services.pricing import price_lists
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.portal_helpers import STAFF_PORTAL, portal  # noqa: F401
from backend.tests.pricing_helpers import ok

SHOP = "/api/v1/settings/shop"


def _save_shop(client: TestClient, who: Any, **fields: Any) -> dict[str, Any]:
    return ok(client.put(SHOP, json={"name": "Tamale Prints", **fields}, headers=who.headers))


def _metadata(database: Database) -> dict[str, str]:
    with database.read() as session:
        return {row.key: row.value for row in session.scalars(select(AppMetadata))}


def _legacy_momo(database: Database, number: str, name: str) -> None:
    now = clock.utc_now()
    with database.transaction() as session:
        for key, value in (("portal_momo_number", number), ("portal_momo_name", name)):
            session.add(AppMetadata(key=key, value=value, created_at=now, updated_at=now))


def test_customer_pages_get_the_shops_name_and_contacts(
    client: TestClient, staff: Staff, portal: TestClient  # noqa: F811
) -> None:
    assert ok(portal.get("/api/shop")) == {"name": None, "phone": None, "location": None, "colour": "#EA580C"}
    _save_shop(client, staff.owner, phone="024 555 0101", location="Lamashegu", momo_number="024 555 0102", momo_name="Tamale Prints")
    # Name and contacts only: never the MoMo details (those come with an order's payment).
    assert ok(portal.get("/api/shop")) == {
        "name": "Tamale Prints",
        "phone": "024 555 0101",
        "location": "Lamashegu",
        "colour": "#EA580C",
    }


def test_customer_pages_never_say_faya() -> None:
    for page in ("portal.html", "track.html", "portal.js", "track.js", "common.js", "portal.css"):
        assert "faya" not in (STATIC_DIR / page).read_text(encoding="utf-8").lower(), page
    assert "Faya" not in price_lists.TAXES_OFF_MESSAGE


def test_portal_momo_form_saves_the_shops_details(
    client: TestClient, staff: Staff, database: Database  # noqa: F811
) -> None:
    _save_shop(client, staff.owner)
    status = ok(
        client.put(
            f"{STAFF_PORTAL}/payment-details",
            json={"momo_number": "024 000 0000", "momo_name": "Tamale  Prints"},
            headers=staff.owner.headers,
        )
    )
    assert (status["momo_number"], status["momo_name"]) == ("024 000 0000", "Tamale Prints")
    shop = ok(client.get(SHOP, headers=staff.owner.headers))
    assert (shop["momo_number"], shop["momo_name"], shop["name"]) == ("024 000 0000", "Tamale Prints", "Tamale Prints")
    assert details_of(audit_rows(database, "settings.shop_profile_changed")[-1]) == {
        "changed": "momo_number,momo_name",
        "first_time": False,
    }

    # And the other way round: Settings changes what customers see.
    _save_shop(client, staff.owner, momo_number="020 111 2222", momo_name="TP Ventures")
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))
    assert (status["momo_number"], status["momo_name"]) == ("020 111 2222", "TP Ventures")

    # A number without a name: kept for the shop, but not offered to customers.
    _save_shop(client, staff.owner, momo_number="020 111 2222")
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))
    assert (status["momo_number"], status["momo_name"]) == (None, None)


def test_older_installs_portal_momo_is_kept_then_moved(
    client: TestClient, staff: Staff, database: Database  # noqa: F811
) -> None:
    _legacy_momo(database, "024 999 8888", "Old Shop Ltd")

    shop = ok(client.get(SHOP, headers=staff.owner.headers))
    assert (shop["momo_number"], shop["momo_name"]) == ("024 999 8888", "Old Shop Ltd")
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))
    assert (status["momo_number"], status["momo_name"]) == ("024 999 8888", "Old Shop Ltd")

    # The first save (here: only the name added) moves them into the shop's details.
    saved = _save_shop(client, staff.owner, momo_number="024 999 8888", momo_name="Old Shop Ltd")
    assert (saved["momo_number"], saved["momo_name"]) == ("024 999 8888", "Old Shop Ltd")
    stored = _metadata(database)
    assert "portal_momo_number" not in stored and "portal_momo_name" not in stored
    assert (stored["shop.momo_number"], stored["shop.momo_name"]) == ("024 999 8888", "Old Shop Ltd")
    assert details_of(audit_rows(database, "settings.shop_profile_changed")[-1]) == {
        "changed": "name",
        "first_time": True,
    }

    # Clearing them now really clears them: the old values do not come back.
    _save_shop(client, staff.owner)
    shop = ok(client.get(SHOP, headers=staff.owner.headers))
    assert (shop["momo_number"], shop["momo_name"]) == (None, None)
