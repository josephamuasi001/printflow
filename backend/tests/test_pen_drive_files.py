"""T3 (owner's decision, anti-theft): a customer's files (pen drive, this
PC) go through PrintFlow. Cashiers may attach them to desk orders they made,
and a line is priced with the pages counted from its files, never typed.

ALL AMOUNTS ARE ILLUSTRATIVE (tests only; see pricing_helpers.py)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.order_helpers import ORDERS, Person, Staff, details, error_code, events, new_order, staff  # noqa: F401
from backend.tests.pricing_helpers import a4, ok
from backend.tests.test_documents_api import DOCS, upload, uploaded
from backend.tests.test_payments import printing  # noqa: F401
from backend.tests.test_print_jobs import JOBS, attempt_body

ONE_FILE_LINE = [{"description": "From pen drive", "copies": 2, "colour_mode": "black_white"}]


def _walk_in(client: TestClient, who: Person) -> dict[str, Any]:
    return new_order(client, who, lines=ONE_FILE_LINE, walk_in_name="Yaw Boateng")


def _price(client: TestClient, who: Person, order: dict[str, Any], service_id: str, **pricing: Any) -> Any:
    line = order["lines"][0]
    body = {"version": order["version"], "pricing": {"service_id": service_id, "selections": a4(), "sides": "single", **pricing}}
    return client.post(f"{ORDERS}/{order['id']}/lines/{line['id']}/price-from-files", json=body, headers=who.headers)


def _fresh(client: TestClient, who: Person, order: dict[str, Any]) -> dict[str, Any]:
    return ok(client.get(f"{ORDERS}/{order['id']}", headers=who.headers))


def test_a_cashier_attaches_pen_drive_files_and_the_pages_are_counted(
    client: TestClient, staff: Staff, printing: dict[str, Any], database: Database  # noqa: F811
) -> None:
    order = _walk_in(client, staff.cashier)
    uploaded(client, staff.cashier, order["id"], "thesis.pdf", h.pdf_bytes(3))
    uploaded(client, staff.cashier, order["id"], "cover.png", h.png_bytes())  # a picture: one page
    order = _fresh(client, staff.cashier, order)

    # Pages typed by staff are ignored: they always come from the files.
    priced = ok(_price(client, staff.cashier, order, printing["id"], pages=99))
    line = priced["lines"][0]
    assert line["price"]["inputs"]["pages"] == 4
    # 4 pages x 2 copies x 0.70 (illustrative) = 5.60
    assert line["price"]["subtotal_pesewas"] == 560
    assert line["copies"] == 2 and line["colour_mode"] == "black_white"

    last = events(database, order["id"])[-1]
    assert last.event_type == "line_changed" and last.employee_id == staff.cashier.id
    assert details(last)["pages_from_files"] is True and details(last)["priced"] is True


def test_a_cashier_attaches_only_to_desk_orders_they_made_and_removes_nothing(
    client: TestClient, staff: Staff  # noqa: F811
) -> None:
    owners = _walk_in(client, staff.owner)
    assert error_code(upload(client, staff.cashier, owners["id"], "a.pdf", h.pdf_bytes(1))) == (403, "forbidden")
    # The Owner/Admin and operators (documents.manage) attach to any open order.
    mine = _walk_in(client, staff.cashier)
    uploaded(client, staff.operator, mine["id"], "b.pdf", h.pdf_bytes(1))
    document = uploaded(client, staff.cashier, mine["id"], "c.pdf", h.pdf_bytes(1))
    removed = client.post(
        f"{DOCS}/{document['id']}/remove", json={"reason": "Wrong file"}, headers=staff.cashier.headers
    )
    assert error_code(removed) == (403, "forbidden")


def test_pricing_from_files_needs_counted_files(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = _walk_in(client, staff.cashier)
    assert error_code(_price(client, staff.cashier, order, printing["id"])) == (409, "no_files")

    uploaded(client, staff.cashier, order["id"], "letter.docx", h.ooxml_bytes("docx"))
    order = _fresh(client, staff.cashier, order)
    # Word files are counted when they are prepared (converted to PDF).
    assert error_code(_price(client, staff.cashier, order, printing["id"])) == (409, "pages_not_counted")
    assert _fresh(client, staff.cashier, order)["lines"][0]["price"] is None


def test_operators_cannot_price_and_printed_lines_stay_locked(
    client: TestClient, staff: Staff, printing: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    order = _walk_in(client, staff.cashier)
    document = uploaded(client, staff.cashier, order["id"], "job.pdf", h.pdf_bytes(2))
    order = _fresh(client, staff.cashier, order)
    assert error_code(_price(client, staff.operator, order, printing["id"]))[0] == 403

    assert preparation.prepare_next(database, settings.documents_dir) is not None
    attempt = ok(client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers), 201)
    ok(client.post(f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": "P"}, headers=staff.operator.headers))
    order = _fresh(client, staff.cashier, order)
    assert error_code(_price(client, staff.cashier, order, printing["id"])) == (409, "printed_locks_lines")
