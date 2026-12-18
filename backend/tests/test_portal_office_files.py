"""P2: customers send Word, Excel, PowerPoint, RTF and text files from the
portal. Their pages cannot be counted before staff prepare them, so they are
"priced by the shop": the customer's choices are kept, the order line stays
unpriced with the choices in its notes, the order has no total until staff
price it, and the tracking page says so. PDFs and photos in the same request
are priced as before."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows
from backend.tests.order_helpers import ORDERS, Staff, staff  # noqa: F401
from backend.tests.portal_helpers import (  # noqa: F401
    NAME,
    choose,
    key,
    portal,
    printing,
    send,
    start,
    track,
    upload,
)
from backend.tests.pricing_helpers import ok
from backend.tests.pricing_helpers import a4
from backend.tests.test_portal_orders import accept, the_order

COUNTER = "priced_by_shop"


def office_draft(portal: TestClient, key: str) -> tuple[str, dict[str, Any]]:  # noqa: F811
    token = start(portal, key)["token"]
    body = ok(upload(portal, key, token, "Project report.docx", h.ooxml_bytes()), 201)
    return token, body


def test_an_office_file_is_priced_by_the_shop_and_keeps_the_choices(
    portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, body = office_draft(portal, key)
    [file] = body["files"]
    assert (file["type_label"], file["page_count"], file["price_pesewas"], file["unpriced_reason"]) == (
        "Word document",
        None,
        None,
        COUNTER,
    )
    assert (file["colour"], file["sides"], file["copies"]) == ("black_white", "single", 1)
    quote = body["quote"]
    assert (quote["total_pesewas"], quote["priced_files"], quote["unpriced_files"], quote["counter_files"]) == (0, 0, 0, 1)
    assert quote["complete"] is True  # it can be sent

    # The customer's choices are checked and kept, and it stays priced by the shop.
    body = ok(choose(portal, key, token, file["id"], colour="colour", sides="double", copies=3, laminate=True))
    [file] = body["files"]
    assert (file["colour"], file["sides"], file["copies"], file["laminate"]) == ("colour", "double", 3, True)
    assert (file["price_pesewas"], file["unpriced_reason"], body["quote"]["counter_files"]) == (None, COUNTER, 1)
    assert choose(portal, key, token, file["id"], colour="purple").status_code == 422


def test_a_mixed_request_becomes_one_order_waiting_for_the_shops_price(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
) -> None:
    token = start(portal, key)["token"]
    ok(upload(portal, key, token, "Thesis chapter 1.pdf", h.pdf_bytes(1)), 201)
    body = ok(upload(portal, key, token, "Budget.xlsx", h.ooxml_bytes("xlsx")), 201)
    office = next(f for f in body["files"] if f["name"] == "Budget.xlsx")
    body = ok(choose(portal, key, token, office["id"], colour="colour", sides="double", copies=2, laminate=True, note="Landscape"))
    quote = body["quote"]
    assert (quote["total_pesewas"], quote["priced_files"], quote["counter_files"], quote["complete"]) == (50, 1, 1, True)

    tracked = ok(send(portal, key, token, quote, "Please staple"))
    assert (tracked["status"], tracked["total_pesewas"], tracked["counter_files"]) == ("ordered", 50, 1)
    assert tracked["payment"] is None  # nothing to pay until the shop prices it
    assert "Budget" not in str(tracked) and NAME not in str(tracked)

    order = the_order(client, staff)
    assert order["source"] == "portal" and order["pricing"]["total_pesewas"] is None
    pdf_line, office_line = order["lines"]
    assert pdf_line["price"]["subtotal_pesewas"] == 50
    assert office_line["price"] is None
    assert (office_line["description"], office_line["copies"], office_line["colour_mode"]) == ("Budget.xlsx", 2, "colour")
    assert office_line["notes"] == (
        "Price at the counter (pages counted after preparing the file). "
        "Customer chose: Colour, double-sided, lamination.\nLandscape"
    )

    # The file is stored, linked to its own line, waiting for staff to prepare it.
    docs = ok(client.get(f"/api/v1/documents?order_id={order['id']}", headers=staff.cashier.headers))["documents"]
    by_name = {d["name"]: d for d in docs}
    assert by_name["Budget.xlsx"]["status"] == "needs_preparation"
    assert str(by_name["Budget.xlsx"]["order_line_id"]) == office_line["id"]
    assert by_name["Budget.xlsx"]["page_count"] is None

    [row] = [r for r in audit_rows(database) if r.action == "portal.order_submitted"]
    assert json.loads(row.details or "{}")["priced_by_shop"] == 1 and "Budget" not in (row.details or "")

    # Staff accept it, prepare the file and price the line: the customer then sees the total and can pay.
    order = ok(accept(client, staff.cashier, order))
    line = order["lines"][1]
    priced = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{line['id']}",
            json={
                "version": order["version"],
                "pricing": {"service_id": printing["id"], "selections": a4(colour="colour"), "pages": 4, "sides": "double"},
            },
            headers=staff.cashier.headers,
        )
    )
    assert priced["pricing"]["total_pesewas"] is not None
    after = track(portal, token)
    assert after["counter_files"] == 0
    assert after["total_pesewas"] == priced["pricing"]["total_pesewas"]
    assert after["payment"] is not None and after["payment"]["total_pesewas"] == priced["pricing"]["total_pesewas"]


def test_an_office_only_request_can_be_sent_without_a_price(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
) -> None:
    token, body = office_draft(portal, key)
    tracked = ok(send(portal, key, token, body["quote"], None))
    assert (tracked["status"], tracked["counter_files"], tracked["payment"]) == ("ordered", 1, None)
    order = the_order(client, staff)
    [line] = order["lines"]
    assert line["price"] is None and line["colour_mode"] == "black_white"
    assert line["notes"] == "Price at the counter (pages counted after preparing the file). Customer chose: Black and white, single-sided."


def test_text_and_rtf_files_are_priced_by_the_shop_too(
    portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token = start(portal, key)["token"]
    ok(upload(portal, key, token, "notes.txt", b"Hello from the customer"), 201)
    body = ok(upload(portal, key, token, "letter.rtf", b"{\\rtf1\\ansi Hello}"), 201)
    assert [f["unpriced_reason"] for f in body["files"]] == [COUNTER, COUNTER]
    assert body["quote"]["counter_files"] == 2 and body["quote"]["complete"] is True
