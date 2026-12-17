"""Helpers for customer portal tests (Phase 12): the portal printing set-up,
the portal test client and the customer's steps.

The prices are the owner's Phase 12 portal prices (A4 black and white
GHS 0.50 and colour GHS 2.00 per printed side, lamination GHS 5.00 once per
file). They exist only in temporary test databases.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.portal.app import create_portal_app
from backend.tests.order_helpers import Person, Staff, staff  # noqa: F401
from backend.tests.pricing_helpers import SERVICES, ok, printing_service, publish, set_prices, start_draft

HOST, PORT = "192.168.1.20", 8380
STAFF_PORTAL = "/api/v1/portal"
NAME, PHONE = "Abena Ofori", "024 555 1234"

PORTAL_RATES: list[dict[str, Any]] = [
    {"component": "side_rate", "selector": {"paper_size": "a4", "colour": "black_white"}, "amount": "0.50"},
    {"component": "side_rate", "selector": {"paper_size": "a4", "colour": "colour"}, "amount": "2.00"},
    {"component": "addon", "addon_key": "lamination", "amount": "5.00"},
]


def portal_printing(client: TestClient, who: Person, rates: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A printing service with a flat Lamination extra, priced and published."""
    service = printing_service(client, who)
    service = ok(
        client.post(f"{SERVICES}/{service['id']}/addons", json={"label": "Lamination", "basis": "flat"}, headers=who.headers),
        201,
    )
    start_draft(client, who)
    ok(set_prices(client, who, service["id"], PORTAL_RATES if rates is None else rates))
    publish(client, who)
    return service


def set_print_options(client: TestClient, who: Person, service_id: str | None, lamination: str | None = "lamination") -> Any:
    return client.put(
        f"{STAFF_PORTAL}/print-options", json={"service_id": service_id, "lamination_addon": lamination}, headers=who.headers
    )


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    service = portal_printing(client, staff.owner)
    ok(set_print_options(client, staff.owner, service["id"]))
    return service


@pytest.fixture
def key(client: TestClient, staff: Staff) -> str:  # noqa: F811
    body = ok(
        client.put(f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": HOST, "port": PORT}, headers=staff.owner.headers)
    )
    return str(body["url"]).split("/p/")[1].strip("/")


@pytest.fixture
def portal(settings: Settings, database: Database) -> Iterator[TestClient]:
    app = create_portal_app(settings, database, host=HOST, port=PORT)
    with TestClient(app, base_url=f"http://{HOST}:{PORT}", raise_server_exceptions=False) as test_client:
        yield test_client


def start(portal: TestClient, key: str, name: str = NAME, phone: str = PHONE) -> dict[str, Any]:
    return ok(portal.post(f"/p/{key}/api/requests", json={"full_name": name, "phone": phone}), 201)


def upload(portal: TestClient, key: str, token: str, name: str, data: bytes) -> Any:
    return portal.post(
        f"/p/{key}/api/request/files",
        content=data,
        headers={"X-File-Name": name, "X-Portal-Token": token, "Content-Type": "application/octet-stream"},
    )


def choose(portal: TestClient, key: str, token: str, item_id: str, **body: Any) -> Any:
    payload = {"colour": "black_white", "sides": "single", **body}
    return portal.put(f"/p/{key}/api/request/files/{item_id}", json=payload, headers={"X-Portal-Token": token})


def draft(portal: TestClient, key: str, token: str) -> dict[str, Any]:
    return ok(portal.get(f"/p/{key}/api/request", headers={"X-Portal-Token": token}))


def send(portal: TestClient, key: str, token: str, quote: dict[str, Any], message: str | None = None) -> Any:
    body = {"message": message, "quoted_total_pesewas": quote["total_pesewas"], "price_list_version": quote["price_list_version"]}
    return portal.post(f"/p/{key}/api/request/submit", json=body, headers={"X-Portal-Token": token})


def track(portal: TestClient, token: str) -> dict[str, Any]:
    return ok(portal.get("/api/track", headers={"X-Portal-Token": token}))


def one_file_request(
    portal: TestClient, key: str, data: bytes, name: str = "Thesis chapter 1.pdf", **choices: Any
) -> tuple[str, dict[str, Any]]:
    """A draft with one file and the given choices: (token, draft)."""
    token = start(portal, key)["token"]
    item = ok(upload(portal, key, token, name, data), 201)["files"][0]
    body = ok(choose(portal, key, token, item["id"], **choices)) if choices else draft(portal, key, token)
    return token, body


def submitted(
    portal: TestClient, key: str, data: bytes, message: str | None = "Please staple", **choices: Any
) -> tuple[str, dict[str, Any]]:
    """A sent request (a new portal order): (token, tracking view)."""
    token, body = one_file_request(portal, key, data, **choices)
    return token, ok(send(portal, key, token, body["quote"], message))


def make_legacy_submitted(database_path: Path, token_draft_reference: str) -> None:
    """Turn a draft into a Phase 7 style 'submitted' request (no order yet),
    as one sent before the Phase 12 upgrade would be."""
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE portal_submissions SET status = 'submitted', submitted_at = created_at, "
            "estimate_pesewas = 0, unpriced_items = 0 WHERE reference = ?",
            (token_draft_reference,),
        )
