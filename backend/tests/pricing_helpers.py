"""Helpers for pricing API tests: build a catalogue and a draft through the API.

ALL AMOUNTS HERE ARE ILLUSTRATIVE AND PROVISIONAL (owner's decision: no
real or provisional prices in the production database). They exist only in
temporary test databases.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.services.pricing import price_lists
from backend.tests.order_helpers import Person

PRICING = "/api/v1/pricing"
SERVICES = f"{PRICING}/services"
DRAFT = f"{PRICING}/price-lists/draft"


def ok(response: Any, status: int = 200) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return dict(response.json())


def new_service(client: TestClient, who: Person, **overrides: Any) -> dict[str, Any]:
    body = {"name": "Scanning", "category": "scanning", "pricing_method": "per_unit", "unit_label": "page", **overrides}
    return ok(client.post(SERVICES, json=body, headers=who.headers), 201)


def option(service: dict[str, Any], key: str) -> dict[str, Any]:
    return next(o for o in service["options"] if o["key"] == key)


def add_choice(client: TestClient, who: Person, option_id: str, label: str, **extra: Any) -> dict[str, Any]:
    return ok(client.post(f"{PRICING}/options/{option_id}/choices", json={"label": label, **extra}, headers=who.headers), 201)


def printing_service(client: TestClient, who: Person) -> dict[str, Any]:
    """A printing service with A4, A3, A2, a custom poster size, bond and glossy art."""
    service = new_service(client, who, name="Document printing", category="printing", pricing_method="printing", unit_label="side")
    sizes = option(service, "paper_size")["id"]
    for label in ("A4", "A3", "A2"):
        add_choice(client, who, sizes, label)
    add_choice(client, who, sizes, "Poster 500 x 700 mm", is_custom_size=True, width_mm=500, height_mm=700)
    stocks = option(service, "paper_stock")["id"]
    add_choice(client, who, stocks, "Bond", is_standard=True)
    return add_choice(client, who, stocks, "Glossy art")


PRINTING_RATES: list[dict[str, Any]] = [
    {"component": "side_rate", "selector": {"paper_size": "a4", "colour": "black_white"}, "amount": "0.70"},
    {"component": "side_rate", "selector": {"paper_size": "a4", "colour": "colour"}, "amount": "2.00"},
    {"component": "side_rate", "selector": {"paper_size": "a3", "colour": "black_white"}, "amount": "1.00"},
    {"component": "side_rate", "selector": {"paper_size": "a3", "colour": "colour"}, "amount": "4.00"},
    {"component": "side_rate", "selector": {"paper_size": "a2", "colour": "black_white"}, "amount": "1.50"},
    {"component": "sheet_surcharge", "selector": {"paper_size": "a4", "paper_stock": "glossy_art"}, "amount": "0.50"},
    {"component": "custom_side_rate_m2", "selector": {"colour": "colour"}, "amount": "33.33"},
]


def start_draft(client: TestClient, who: Person, note: str | None = None) -> dict[str, Any]:
    return ok(client.post(DRAFT, json={"note": note} if note else {}, headers=who.headers), 201)


def set_prices(client: TestClient, who: Person, service_id: str, rates: list[dict[str, Any]], **terms: Any) -> Any:
    return client.put(f"{DRAFT}/services/{service_id}", json={"rates": rates, **terms}, headers=who.headers)


def publish(client: TestClient, who: Person) -> dict[str, Any]:
    draft = ok(client.get(DRAFT, headers=who.headers))
    return ok(client.post(f"{DRAFT}/publish", json={"revision": draft["revision"]}, headers=who.headers))


def publish_with_old_taxes(client: TestClient, who: Person, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Publish a draft that holds taxes, as was possible before taxes were
    blocked at publishing (the real list 3 has a 1% tax). Only for tests of
    what happens with such a list; normal publishing refuses it."""
    check = price_lists._check_draft
    with monkeypatch.context() as patch:
        patch.setattr(price_lists, "_check_draft", lambda session, draft: [p for p in check(session, draft) if p.code != "taxes_off"])
        return publish(client, who)


def published_printing(client: TestClient, who: Person) -> dict[str, Any]:
    """Printing service priced with the illustrative rates and published (version 1)."""
    service = printing_service(client, who)
    start_draft(client, who)
    ok(set_prices(client, who, service["id"], PRINTING_RATES))
    publish(client, who)
    return service


def calc(client: TestClient, who: Person, service_id: str, **body: Any) -> Any:
    return client.post(f"{PRICING}/calculate", json={"service_id": service_id, **body}, headers=who.headers)


def a4(colour: str = "black_white", stock: str = "bond") -> dict[str, str]:
    return {"paper_size": "a4", "colour": colour, "paper_stock": stock}
