"""O1–O3: page orientation (Automatic, Portrait or Landscape), chosen per file.

Free: it never changes the price. Saved with the line's print choices only
when chosen, carried to the Print window and onto the print attempt.

ALL AMOUNTS ARE ILLUSTRATIVE (tests only; see pricing_helpers.py).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.app.services import order_pricing
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows
from backend.tests.order_helpers import ORDERS, Staff, error_code, events, staff  # noqa: F401
from backend.tests.portal_helpers import (  # noqa: F401
    choose,
    draft,
    key,
    one_file_request,
    portal,
    send,
    start,
    upload,
)
from backend.tests.portal_helpers import printing as portal_service  # noqa: F401
from backend.tests.pricing_helpers import a4, ok, published_printing
from backend.tests.test_documents_api import uploaded
from backend.tests.test_order_pricing import create, priced_line, scanning

JOBS = "/api/v1/print-jobs"


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return published_printing(client, staff.owner)


# --- O1: order lines -----------------------------------------------------------------------------


def test_orientation_is_saved_with_the_line_and_costs_nothing(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    plain = create(client, staff.cashier, priced_line(printing["id"], pages=4))["lines"][0]
    turned = create(client, staff.cashier, priced_line(printing["id"], pages=4, orientation="landscape"))["lines"][0]
    assert turned["orientation"] == "landscape" and turned["price"]["inputs"]["orientation"] == "landscape"
    assert turned["price"]["subtotal_pesewas"] == plain["price"]["subtotal_pesewas"]
    assert turned["price"]["charges"] == plain["price"]["charges"]
    # Automatic is the default and is not written into the snapshot.
    assert plain["orientation"] is None and plain["price"]["inputs"]["orientation"] is None


def test_snapshots_without_orientation_read_back_unchanged() -> None:
    import uuid

    inputs = order_pricing.LinePricingInput(service_id=uuid.uuid4(), selections={"colour": "colour"}, pages=2, sides="single")
    text = order_pricing.inputs_to_json(inputs)
    assert "orientation" not in json.loads(text)
    assert order_pricing.inputs_to_json(order_pricing.inputs_from_json(text)) == text
    turned = order_pricing.inputs_from_json(order_pricing.inputs_to_json(
        order_pricing.LinePricingInput(service_id=inputs.service_id, pages=2, sides="single", orientation="portrait")
    ))
    assert turned.orientation == "portrait"


def test_changing_the_orientation_is_recorded(
    client: TestClient, database: Database, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=3))
    line = order["lines"][0]
    changed = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{line['id']}",
            json={
                "version": order["version"],
                "pricing": {"service_id": printing["id"], "selections": a4(), "pages": 3, "sides": "single", "orientation": "portrait"},
            },
            headers=staff.cashier.headers,
        )
    )
    assert changed["lines"][0]["orientation"] == "portrait"
    assert changed["lines"][0]["price"]["subtotal_pesewas"] == line["price"]["subtotal_pesewas"]
    change = [e for e in events(database, order["id"]) if e.event_type == "line_changed"][-1]
    assert json.loads(change.details)["orientation"] == {"from": None, "to": "portrait"}


def test_orientation_is_only_for_printing_and_only_portrait_or_landscape(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    refused = client.post(
        ORDERS, json={"lines": [priced_line(printing["id"], pages=2, orientation="sideways")]}, headers=staff.cashier.headers
    )
    assert refused.status_code == 422
    service = scanning(client, staff.owner)
    response = client.post(
        ORDERS,
        json={"lines": [priced_line(service["id"], selections={}, quantity="3", orientation="portrait")]},
        headers=staff.cashier.headers,
    )
    assert error_code(response) == (422, "orientation_not_used")


# --- O1: the customer portal -----------------------------------------------------------------------


def test_customers_choose_the_orientation_and_it_reaches_the_order(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_service: dict[str, Any],  # noqa: F811
) -> None:
    token, body = one_file_request(portal, key, h.pdf_bytes(3), orientation="landscape")
    [file] = body["files"]
    assert file["orientation"] == "landscape"
    _token, plain = one_file_request(portal, key, h.pdf_bytes(3))
    assert file["price_pesewas"] == ok(choose(portal, key, _token, plain["files"][0]["id"]))["files"][0]["price_pesewas"]

    ok(send(portal, key, token, body["quote"]))
    order = ok(client.get(ORDERS, params={"source": "portal"}, headers=staff.owner.headers))["orders"][0]
    [line] = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))["lines"]
    assert line["orientation"] == "landscape"


def test_the_portal_refuses_an_unknown_orientation(
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_service: dict[str, Any],  # noqa: F811
) -> None:
    token = start(portal, key)["token"]
    item = ok(upload(portal, key, token, "Notes.pdf", h.pdf_bytes(2)), 201)["files"][0]
    assert choose(portal, key, token, item["id"], orientation="upside_down").status_code == 422
    assert draft(portal, key, token)["files"][0]["orientation"] is None


# --- O3: the Print window and the print attempt ----------------------------------------------------


def _confirm(client: TestClient, who: Any, document_id: str) -> Any:
    requested = ok(client.get(f"{JOBS}/settings/{document_id}", headers=who.headers))
    wanted = requested["settings"]
    body = {
        "document_id": document_id,
        "confirmed": {
            "paper": wanted["paper"],
            "colour": wanted["colour"],
            "sides": wanted["sides"],
            "copies": wanted["copies"],
            "chosen_by_staff": requested["missing"],
        },
    }
    return client.post(JOBS, json=body, headers=who.headers)


def test_the_orientation_travels_to_the_print_attempt(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    from backend.app.services.documents import preparation

    order = create(client, staff.cashier, priced_line(printing["id"], pages=2, sides="double", orientation="landscape"))
    line = order["lines"][0]
    document = uploaded(client, staff.operator, order["id"], "Slides.pdf", h.pdf_bytes(2), line["id"])
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    requested = ok(client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers))
    assert requested["settings"]["orientation"] == "landscape"
    attempt = ok(_confirm(client, staff.cashier, document["id"]), 201)
    assert attempt["settings"]["orientation"] == "landscape"
    [started] = [row for row in audit_rows(database) if row.action == "print_job.started"]
    assert json.loads(started.details or "{}")["orientation"] == "landscape"


def test_automatic_files_send_no_orientation(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    from backend.app.services.documents import preparation

    order = create(client, staff.cashier, priced_line(printing["id"], pages=2))
    document = uploaded(client, staff.operator, order["id"], "Plain.pdf", h.pdf_bytes(2), order["lines"][0]["id"])
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    assert ok(client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers))["settings"]["orientation"] is None
    attempt = ok(_confirm(client, staff.cashier, document["id"]), 201)
    assert attempt["settings"]["orientation"] is None
