"""S2: "Create your shop" at first-run setup.

Any print shop installs PrintFlow. The first screen creates the shop (its name,
contacts, Mobile Money number, its own four-letter order code and, if wanted,
common service and paper names with no prices) together with the owner's
account, in one transaction: either all of it is saved or none of it.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.models.employee import Employee
from backend.app.models.price_list import PriceListVersion, PriceRate
from backend.app.models.service import Service
from backend.tests.auth_helpers import audit_rows, details_of, do_setup, session_headers
from backend.tests.conftest import AUTH_HEADERS
from backend.tests.pricing_helpers import DRAFT, SERVICES, ok

SHOP = {
    "name": "  Kumasi   Copy Centre ",
    "phone": "024 555 0101",
    "location": "Adum, near the post office",
    "momo_number": "024 555 0102",
    "momo_name": "Kumasi Copy Centre",
    "order_code": " kcca ",  # lower case and spaces on purpose
    "starter_catalogue": True,
}


def _shop(**overrides: Any) -> dict[str, Any]:
    return {**SHOP, **overrides}


def _count(database: Database, model: Any) -> int:
    with database.read() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _metadata(database: Database, key: str) -> str | None:
    with database.read() as session:
        return session.scalar(select(AppMetadata.value).where(AppMetadata.key == key))


def _nothing_saved(client: TestClient, database: Database) -> None:
    assert client.get("/api/v1/auth/setup-status", headers=AUTH_HEADERS).json() == {"needs_setup": True}
    assert _count(database, Employee) == 0
    assert _count(database, Service) == 0
    assert _count(database, PriceListVersion) == 0
    assert _metadata(database, "shop.name") is None
    assert _metadata(database, "order_number_code") is None


def test_setup_creates_the_shop_with_the_owner(client: TestClient, database: Database) -> None:
    response = do_setup(client, shop=_shop())  # type: ignore[arg-type]
    body = ok(response)
    headers = session_headers(body["session_token"])

    shop = ok(client.get("/api/v1/settings/shop", headers=headers))
    assert shop["name"] == "Kumasi Copy Centre"
    assert shop["phone"] == "024 555 0101"
    assert shop["location"] == "Adum, near the post office"
    assert shop["momo_number"] == "024 555 0102"
    assert shop["momo_name"] == "Kumasi Copy Centre"
    assert shop["receipt_footer"] is None
    assert shop["set_up"] is True
    assert client.get("/api/v1/settings/shop-name", headers=AUTH_HEADERS).json() == {"name": "Kumasi Copy Centre"}

    code = ok(client.get("/api/v1/settings/order-number-code", headers=headers))
    assert code["code"] == "KCCA"

    (profile_row,) = audit_rows(database, "settings.shop_profile_changed")
    assert details_of(profile_row) == {"changed": "name,phone,location,momo_number,momo_name", "first_time": True}
    assert str(profile_row.actor_employee_id) == body["employee"]["id"]
    (code_row,) = audit_rows(database, "settings.order_number_code_changed")
    assert details_of(code_row) == {"previous": "FAYA", "new": "KCCA"}


def test_starter_catalogue_has_paper_names_but_no_prices(client: TestClient, database: Database) -> None:
    body = ok(do_setup(client, shop=_shop()))  # type: ignore[arg-type]
    headers = session_headers(body["session_token"])

    services = ok(client.get(SERVICES, headers=headers))["services"]
    printing = next(service for service in services if service["name"] == "Document printing")
    sizes = next(option for option in printing["options"] if option["key"] == "paper_size")
    assert [choice["label"] for choice in sizes["choices"]] == ["A4", "A3", "A2"]
    stocks = next(option for option in printing["options"] if option["key"] == "paper_stock")
    assert [choice["label"] for choice in stocks["choices"]][0] == "Bond"

    assert _count(database, PriceRate) == 0
    draft = ok(client.get(DRAFT, headers=headers))
    assert draft["can_publish"] is False
    assert all(entry["rates"] == [] for entry in draft["services"])
    assert len(audit_rows(database, "pricing.service_created")) == len(services)


def test_starter_catalogue_is_optional(client: TestClient, database: Database) -> None:
    ok(do_setup(client, shop=_shop(starter_catalogue=False)))  # type: ignore[arg-type]
    assert _count(database, Service) == 0
    assert _count(database, PriceListVersion) == 0
    assert _metadata(database, "shop.name") == "Kumasi Copy Centre"


def test_bad_shop_details_save_nothing(client: TestClient, database: Database) -> None:
    for shop, code in (
        (_shop(name="  "), "name_required"),
        (_shop(phone="12"), "invalid_phone"),
        (_shop(momo_number="", momo_name="Someone"), "momo_number_required"),
        (_shop(order_code="KC1A"), "invalid_order_number_code"),
        (_shop(order_code="ABC"), "invalid_order_number_code"),
    ):
        response = do_setup(client, shop=shop)  # type: ignore[arg-type]
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == code
        _nothing_saved(client, database)


def test_bad_owner_details_save_no_shop(client: TestClient, database: Database) -> None:
    response = do_setup(client, password="short", shop=_shop())  # type: ignore[arg-type]
    assert response.status_code == 422, response.text
    _nothing_saved(client, database)


def test_unknown_shop_fields_are_refused(client: TestClient, database: Database) -> None:
    response = do_setup(client, shop=_shop(receipt_price="5"))  # type: ignore[arg-type]
    assert response.status_code == 422
    _nothing_saved(client, database)


def test_shop_cannot_be_created_twice(client: TestClient, database: Database) -> None:
    ok(do_setup(client, shop=_shop()))  # type: ignore[arg-type]
    services = _count(database, Service)

    again = do_setup(client, username="second.owner", shop=_shop(name="  ", order_code="ZZZZ"))  # type: ignore[arg-type]
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "setup_already_done"
    assert _count(database, Employee) == 1
    assert _count(database, Service) == services
    assert _metadata(database, "order_number_code") == "KCCA"
    assert _metadata(database, "shop.name") == "Kumasi Copy Centre"
