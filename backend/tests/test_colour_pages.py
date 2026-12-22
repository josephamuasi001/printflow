"""K1: some pages in colour (page lists, the engine's mixed charge, order lines).

ALL AMOUNTS ARE ILLUSTRATIVE (tests only; see pricing_helpers.py):
A4 black and white 0.70 per side, A4 colour 2.00 per side.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.app.services import page_sets
from backend.app.services.pricing import engine
from backend.tests.order_helpers import ORDERS, Staff, error_code, events, staff  # noqa: F401
from backend.tests.pricing_helpers import a4, calc, ok, published_printing
from backend.tests.test_order_pricing import create, priced_line

# --- page lists -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "pages", "stored", "shown"),
    [
        ("1, 3, 7-9", (1, 3, 7, 8, 9), "1,3,7-9", "1, 3, 7\u20139"),
        (" 9 ,8,7 ,3,1,3 ", (1, 3, 7, 8, 9), "1,3,7-9", "1, 3, 7\u20139"),
        ("2\u20134; 5", (2, 3, 4, 5), "2-5", "2\u20135"),
        ("12", (12,), "12", "12"),
    ],
)
def test_page_lists_are_read_and_saved_one_way(text: str, pages: tuple[int, ...], stored: str, shown: str) -> None:
    assert page_sets.parse(text) == pages
    assert page_sets.normalise(text) == stored
    assert page_sets.label(pages) == shown


@pytest.mark.parametrize("text", ["", " , ", "a", "1-", "0", "5-3", "1.5", "100001", "1" * 7, "1," * 101, "x" * 301])
def test_page_lists_refuse_what_is_not_a_page_list(text: str) -> None:
    with pytest.raises(page_sets.PageSetError):
        page_sets.parse(text)


def test_page_lists_must_fit_the_file() -> None:
    with pytest.raises(page_sets.PageSetError, match="page 9 does not exist"):
        page_sets.check_against((1, 9), 8)
    with pytest.raises(page_sets.PageSetError, match="choose Colour instead"):
        page_sets.check_against((1, 2, 3), 3)
    page_sets.check_against((1, 2), 3)


def test_double_sided_colour_jobs_take_whole_sheets() -> None:
    # 10 pages double-sided, page 3 in colour: sheet 2 (pages 3 and 4) is the colour job.
    assert page_sets.print_split((3,), 10, True) == ((3, 4), (1, 2, 5, 6, 7, 8, 9, 10))
    # Single-sided: only the colour pages.
    assert page_sets.print_split((3, 7), 10, False) == ((3, 7), (1, 2, 4, 5, 6, 8, 9, 10))
    # An odd last page has no back.
    assert page_sets.print_split((5,), 5, True) == ((5,), (1, 2, 3, 4))
    colour_job, plain_job = page_sets.print_split((2, 3), 6, True)
    assert colour_job == (1, 2, 3, 4) and plain_job == (5, 6)
    assert sorted(colour_job + plain_job) == list(range(1, 7))


# --- the engine ------------------------------------------------------------------------------------


def _printing_definition() -> tuple[engine.ServiceDefinition, engine.ServicePrices]:
    service = engine.ServiceDefinition(
        name="Document printing",
        method="printing",
        unit_label="page",
        options=(
            engine.Option("paper_size", "Paper size", (engine.Choice("a4", "A4"),)),
            engine.Option("colour", "Colour", (engine.Choice("black_white", "Black and white"), engine.Choice("colour", "Colour"))),
            engine.Option("paper_stock", "Paper", (engine.Choice("bond", "Bond", is_standard=True), engine.Choice("card", "Card"))),
        ),
    )
    prices = engine.ServicePrices(
        rates=(
            engine.Rate.of("side_rate", {"paper_size": "a4", "colour": "black_white"}, 70),
            engine.Rate.of("side_rate", {"paper_size": "a4", "colour": "colour"}, 200),
            engine.Rate.of("sheet_surcharge", {"paper_size": "a4", "paper_stock": "card"}, 50),
        )
    )
    return service, prices


def _request(**overrides: Any) -> engine.PriceRequest:
    values: dict[str, Any] = {
        "selections": {"paper_size": "a4", "colour": "colour", "paper_stock": "bond"},
        "quantity": Decimal(2),
        "pages": 20,
        "sides": "single",
        "colour_pages": 4,
    }
    values.update(overrides)
    return engine.PriceRequest(**values)


def test_the_engine_charges_colour_pages_at_colour_and_the_rest_at_black_and_white() -> None:
    service, prices = _printing_definition()
    result = engine.calculate(service, prices, _request())
    colour, plain = result.charges
    assert (colour.quantity, colour.unit_price_pesewas, colour.amount_pesewas) == (Decimal(8), 200, 1600)
    assert (plain.quantity, plain.unit_price_pesewas, plain.amount_pesewas) == (Decimal(32), 70, 2240)
    assert result.total_pesewas == 3840 and (result.printed_sides, result.sheets) == (40, 40)
    assert "Colour pages" in colour.label and "Black and white pages" in plain.label

    # Sheets (and paper surcharges) do not change with the colour.
    card = engine.calculate(
        service, prices, _request(sides="double", selections={"paper_size": "a4", "colour": "colour", "paper_stock": "card"})
    )
    assert card.sheets == 20 and card.charges[-1].amount_pesewas == 20 * 50


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"colour_pages": 0}, "invalid_colour_pages"),
        ({"colour_pages": 20}, "invalid_colour_pages"),
        ({"selections": {"paper_size": "a4", "colour": "black_white", "paper_stock": "bond"}}, "colour_pages_not_used"),
    ],
)
def test_the_engine_refuses_mixed_pages_that_make_no_sense(overrides: dict[str, Any], code: str) -> None:
    service, prices = _printing_definition()
    with pytest.raises(engine.PricingInputError) as caught:
        engine.calculate(service, prices, _request(**overrides))
    assert caught.value.code == code


def test_mixed_pages_need_a_black_and_white_price() -> None:
    service, prices = _printing_definition()
    colour_only = engine.ServicePrices(rates=tuple(r for r in prices.rates if ("colour", "black_white") not in r.selector))
    with pytest.raises(engine.NotOfferedError, match="black and white"):
        engine.calculate(service, colour_only, _request())


# --- order lines -----------------------------------------------------------------------------------


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return published_printing(client, staff.owner)


def test_an_order_line_can_have_some_pages_in_colour(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(
        client,
        staff.cashier,
        priced_line(printing["id"], copies=2, selections=a4("colour"), pages=20, colour_pages=" 9, 1, 3, 7-8 "),
    )
    line = order["lines"][0]
    # 5 colour pages x 2 copies x 2.00 + 15 black-and-white pages x 2 copies x 0.70
    assert line["price"]["subtotal_pesewas"] == 2000 + 2100
    assert line["price"]["inputs"]["colour_pages"] == "1,3,7-9"
    assert line["colour_mode"] == "colour"
    assert line["colour_mode_label"] == "Some pages in colour"
    assert line["colour_pages"] == "1, 3, 7\u20139" and line["page_count"] == 20
    expected = ok(
        calc(client, staff.cashier, printing["id"], selections=a4("colour"), pages=20, sides="single", quantity=2, colour_pages="1,3,7-9")
    )
    assert expected["subtotal_pesewas"] == 4100 and line["price"]["charges"] == expected["charges"]

    # Operators (no prices) still see which pages are in colour.
    seen = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.operator.headers))["lines"][0]
    assert "price" not in seen or seen["price"] is None
    assert seen["colour_pages"] == "1, 3, 7\u20139"


def test_changing_the_colour_pages_reprices_and_is_recorded(
    client: TestClient, database: Database, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], selections=a4("colour"), pages=10, colour_pages="1"))
    line = order["lines"][0]
    assert line["price"]["subtotal_pesewas"] == 200 + 9 * 70
    changed = ok(
        client.patch(
            f"{ORDERS}/{order['id']}/lines/{line['id']}",
            json={
                "version": order["version"],
                "pricing": {"service_id": printing["id"], "selections": a4("colour"), "pages": 10, "sides": "single", "colour_pages": "1-3"},
            },
            headers=staff.cashier.headers,
        )
    )
    assert changed["lines"][0]["price"]["subtotal_pesewas"] == 3 * 200 + 7 * 70
    change = [e for e in events(database, order["id"]) if e.event_type == "line_changed"][-1]
    recorded = json.loads(change.details)
    assert recorded["colour_pages"] == {"from": "1", "to": "1-3"}
    assert "pesewas" not in change.details


@pytest.mark.parametrize(
    ("pricing", "code"),
    [
        ({"selections": a4("colour"), "pages": 5, "colour_pages": "6"}, "colour_pages_out_of_range"),
        ({"selections": a4("colour"), "pages": 3, "colour_pages": "1-3"}, "colour_pages_all"),
        ({"selections": a4("black_white"), "pages": 5, "colour_pages": "1"}, "colour_pages_not_used"),
        ({"selections": a4("colour"), "pages": 5, "colour_pages": "one"}, "invalid_pages"),
    ],
)
def test_order_lines_refuse_colour_pages_that_do_not_fit(
    client: TestClient, staff: Staff, printing: dict[str, Any], pricing: dict[str, Any], code: str  # noqa: F811
) -> None:
    response = client.post(
        ORDERS, json={"lines": [priced_line(printing["id"], **pricing)]}, headers=staff.cashier.headers
    )
    assert error_code(response) == (422, code)


def test_the_price_check_shows_mixed_pages_too(
    client: TestClient, staff: Staff, printing: dict[str, Any]  # noqa: F811
) -> None:
    result = ok(
        calc(client, staff.cashier, printing["id"], selections=a4("colour"), pages=4, sides="double", colour_pages="4")
    )
    assert result["subtotal_pesewas"] == 200 + 3 * 70
    refused = calc(client, staff.cashier, printing["id"], selections=a4("colour"), pages=4, sides="double", colour_pages="5")
    assert error_code(refused) == (422, "colour_pages_out_of_range")


# --- K2: the customer portal ------------------------------------------------------------------------
# Portal prices (portal_helpers.py, tests only): black and white 0.50, colour 2.00 per side.

from backend.app.services.portal import requests as portal_requests  # noqa: E402
from backend.tests import document_helpers as h  # noqa: E402
from backend.tests.portal_helpers import (  # noqa: E402, F401
    choose,
    draft,
    key,
    one_file_request,
    portal,
    send,
    start,
    upload,
)
from backend.tests.portal_helpers import printing as portal_service  # noqa: E402, F401


def test_customers_can_choose_some_pages_in_colour(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_service: dict[str, Any],  # noqa: F811
) -> None:
    assert ok(portal.get(f"/p/{key}/api/options"))["mixed_colour"] is True
    token, body = one_file_request(portal, key, h.pdf_bytes(6), colour="colour", colour_pages="5, 2", copies=2)
    [file] = body["files"]
    # 2 colour pages x 2 copies x 2.00 + 4 black-and-white pages x 2 copies x 0.50
    assert file["price_pesewas"] == 800 + 400 and file["colour_pages"] == "2, 5" and file["colour"] == "colour"

    tracked = ok(send(portal, key, token, body["quote"]))
    assert tracked["total_pesewas"] == 1200
    order = ok(client.get(ORDERS, params={"source": "portal"}, headers=staff.owner.headers))["orders"][0]
    [line] = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))["lines"]
    assert line["colour_pages"] == "2, 5" and line["colour_mode_label"] == "Some pages in colour"
    assert line["price"]["inputs"]["colour_pages"] == "2,5" and line["price"]["subtotal_pesewas"] == 1200


@pytest.mark.parametrize(
    ("choices", "code"),
    [
        ({"colour": "colour", "colour_pages": "7"}, "colour_pages_out_of_range"),
        ({"colour": "colour", "colour_pages": "1-6"}, "colour_pages_all"),
        ({"colour": "black_white", "colour_pages": "1"}, "colour_pages_not_offered"),
        ({"colour": "colour", "colour_pages": "two"}, "invalid_pages"),
    ],
)
def test_the_portal_refuses_colour_pages_that_do_not_fit(
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_service: dict[str, Any],  # noqa: F811
    choices: dict[str, Any],
    code: str,
) -> None:
    token = start(portal, key)["token"]
    item = ok(upload(portal, key, token, "Notes.pdf", h.pdf_bytes(6)), 201)["files"][0]
    refused = choose(portal, key, token, item["id"], **choices)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == code
    # Nothing was changed for the customer.
    assert draft(portal, key, token)["files"][0]["colour_pages"] is None


def test_counted_office_files_keep_unfit_colour_pages_for_the_customer_to_fix(
    database: Database,
    settings: Any,
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    portal_service: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Word file's colour pages are checked once the shop PC has counted it."""
    from pathlib import Path

    from backend.app.services.documents import office
    from backend.app.services.portal import counting

    def convert(source: Path, kind: str, work: Path, **_: Any) -> dict[str, Any]:
        work.mkdir(parents=True, exist_ok=True)
        pdf = work / "office.pdf"
        pdf.write_bytes(h.pdf_bytes(4, landscape_last=False))
        return {"ok": True, "pdf": pdf}

    monkeypatch.setattr(office, "ENABLED", True)
    monkeypatch.setattr(office, "convert", convert)
    token = start(portal, key)["token"]
    [item] = ok(upload(portal, key, token, "Essay.docx", h.ooxml_bytes()), 201)["files"]
    # Pages unknown yet: only the list itself is checked.
    ok(choose(portal, key, token, item["id"], colour="colour", colour_pages="9"))
    counting.count_next(database, settings.documents_dir)
    [file] = draft(portal, key, token)["files"]
    assert file["page_count"] == 4 and file["price"] is None
    assert file["unpriced_reason"] == portal_requests.COLOUR_PAGES_UNFIT and file["colour_pages"] == "9"
    # The customer fixes it.
    fixed = ok(choose(portal, key, token, item["id"], colour="colour", colour_pages="4"))["files"][0]
    assert fixed["price_pesewas"] == 200 + 3 * 50


# --- K4: printing the colour pages and the black-and-white pages separately --------------------------

from backend.app.services.documents import preparation  # noqa: E402
from backend.tests.auth_helpers import audit_rows  # noqa: E402
from backend.tests.test_documents_api import uploaded  # noqa: E402

JOBS = "/api/v1/print-jobs"


def _mixed_file(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any], *, pages: int, sides: str  # noqa: F811
) -> tuple[dict[str, Any], dict[str, Any]]:
    order = create(
        client,
        staff.cashier,
        priced_line(printing["id"], copies=2, selections=a4("colour"), pages=pages, sides=sides, colour_pages="3"),
    )
    line = order["lines"][0]
    document = uploaded(client, staff.operator, order["id"], "Thesis.pdf", h.pdf_bytes(pages, landscape_last=False), line["id"])
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    return order, document


def _confirm(client: TestClient, who: Any, document_id: str, part: str | None, colour: str) -> Any:
    requested = ok(client.get(f"{JOBS}/settings/{document_id}", headers=who.headers))
    wanted = requested["settings"]
    body = {
        "document_id": document_id,
        "confirmed": {
            "paper": wanted["paper"],
            "colour": colour,
            "sides": wanted["sides"],
            "copies": wanted["copies"],
            "chosen_by_staff": requested["missing"],
            "part": part,
        },
    }
    return client.post(JOBS, json=body, headers=who.headers)


def test_a_mixed_file_is_printed_as_two_separate_jobs(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    _order, document = _mixed_file(client, staff, database, settings, printing, pages=6, sides="double")
    requested = ok(client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers))
    assert requested["state"] == "ready"
    assert requested["settings"]["colour_pages"] == "3" and requested["settings"]["page_count"] == 6
    colour, plain = requested["parts"]
    # Double-sided: page 3 shares its sheet with page 4, so both go to the colour job (4 in greys).
    assert (colour["key"], colour["colour"], colour["pages"], colour["grey_pages"]) == ("colour", "colour", "3-4", "4")
    assert (plain["key"], plain["colour"], plain["pages"], plain["grey_pages"]) == ("black_white", "black_white", "1-2,5-6", None)
    assert colour["label"] == "Colour pages" and plain["page_total"] == 4

    # The job must be named, and its colour must be the job's colour.
    assert error_code(_confirm(client, staff.cashier, document["id"], None, "colour")) == (422, "part_required")
    assert error_code(_confirm(client, staff.cashier, document["id"], "black_white", "colour"))[1] == "settings_changed"

    first = ok(_confirm(client, staff.cashier, document["id"], "colour", "colour"), 201)
    second = ok(_confirm(client, staff.cashier, document["id"], "black_white", "black_white"), 201)
    assert (first["settings"]["part"], first["settings"]["pages"], first["settings"]["grey_pages"]) == ("colour", "3-4", "4")
    assert (second["settings"]["part"], second["settings"]["pages"], second["settings"]["colour"]) == ("black_white", "1-2,5-6", "black_white")
    started = [row for row in audit_rows(database) if row.action == "print_job.started"]
    assert [json.loads(row.details or "{}").get("pages") for row in started] == ["3-4", "1-2,5-6"]


def test_single_sided_mixed_files_split_by_page(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    _order, document = _mixed_file(client, staff, database, settings, printing, pages=5, sides="single")
    colour, plain = ok(client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers))["parts"]
    assert (colour["pages"], colour["grey_pages"], plain["pages"]) == ("3", None, "1-2,4-5")


def test_colour_pages_are_not_printed_when_the_file_has_other_pages(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(
        client, staff.cashier, priced_line(printing["id"], selections=a4("colour"), pages=8, colour_pages="3")
    )
    line = order["lines"][0]
    document = uploaded(client, staff.operator, order["id"], "Other.pdf", h.pdf_bytes(5, landscape_last=False), line["id"])
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    requested = ok(client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers))
    assert requested["state"] == "pages_mismatch"
    assert error_code(_confirm(client, staff.cashier, document["id"], "colour", "colour")) == (409, "pages_mismatch")


def test_ordinary_files_have_no_parts(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    order = create(client, staff.cashier, priced_line(printing["id"], pages=2))
    document = uploaded(client, staff.operator, order["id"], "Plain.pdf", h.pdf_bytes(2), order["lines"][0]["id"])
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    assert ok(client.get(f"{JOBS}/settings/{document['id']}", headers=staff.cashier.headers))["parts"] == []
    assert error_code(_confirm(client, staff.cashier, document["id"], "colour", "black_white"))[1] == "settings_changed"
    ok(_confirm(client, staff.cashier, document["id"], None, "black_white"), 201)


def _print_and_confirm(client: TestClient, who: Any, document_id: str, part: str, colour: str) -> None:
    attempt = ok(_confirm(client, who, document_id, part, colour), 201)
    ok(client.post(f"{JOBS}/{attempt['id']}/submitted", json={"printer_name": "Microsoft Print to PDF"}, headers=who.headers))
    ok(client.post(f"{JOBS}/{attempt['id']}/confirm", json={"outcome": "printed"}, headers=who.headers))


def test_a_mixed_file_counts_as_printed_only_when_both_parts_are(
    client: TestClient, staff: Staff, database: Database, settings: Any, printing: dict[str, Any]  # noqa: F811
) -> None:
    order, document = _mixed_file(client, staff, database, settings, printing, pages=6, sides="single")

    def printed() -> int:
        return int(ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.cashier.headers))["progress"]["files_printed"])

    assert printed() == 0
    _print_and_confirm(client, staff.cashier, document["id"], "colour", "colour")
    assert printed() == 0  # the black and white pages are still to print
    _print_and_confirm(client, staff.cashier, document["id"], "black_white", "black_white")
    assert printed() == 1
