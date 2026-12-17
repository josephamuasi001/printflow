"""Pricing API: catalogue, drafts and publishing, calculation, permissions, audit.

All rates are illustrative test values (see pricing_helpers.py).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from backend.app.auth.sessions import authenticate
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services.pricing import catalogue, common, price_lists
from backend.app.services.pricing import settings as pricing_settings
from backend.tests.auth_helpers import OWNER_PASSWORD, OWNER_USERNAME, audit_rows, details_of, login_token
from backend.tests.db_helpers import raw_query
from backend.tests.order_helpers import Staff, error_code, staff  # noqa: F401
from backend.tests.pricing_helpers import (
    DRAFT,
    PRICING,
    PRINTING_RATES,
    SERVICES,
    a4,
    add_choice,
    calc,
    new_service,
    ok,
    option,
    printing_service,
    publish,
    publish_with_old_taxes,
    published_printing,
    set_prices,
    start_draft,
)

SETTINGS = "/api/v1/settings/pricing"


# --- catalogue -------------------------------------------------------------------------------------------


def test_printing_service_gets_its_fixed_options(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner, name="Printing", category="printing", pricing_method="printing", unit_label="side")
    assert [(o["key"], o["is_system"]) for o in service["options"]] == [
        ("paper_size", True),
        ("colour", True),
        ("paper_stock", True),
    ]
    assert [c["key"] for c in option(service, "colour")["choices"]] == ["black_white", "colour"]
    assert option(service, "paper_size")["choices"] == []  # sizes and stocks are the owner's to enter
    (row,) = audit_rows(database, "pricing.service_created")
    assert details_of(row) == {"pricing_method": "printing", "category": "printing"}
    assert row.target_id == service["id"]


def test_starter_catalogue_creates_only_confirmed_rates(client: TestClient, staff: Staff) -> None:  # noqa: F811
    response = client.post(f"{PRICING}/starter-catalogue", headers=staff.owner.headers)
    seeded = ok(response, 201)
    assert seeded == {"services_created": 12, "rates_seeded": 5, "status": "draft"}

    services = ok(client.get(SERVICES, headers=staff.owner.headers))["services"]
    assert len(services) == seeded["services_created"]
    assert {service["name"] for service in services} == {
        "Document printing",
        "Document scanning",
        "Plain text typing",
        "Tables and formatting",
        "Complex equations, diagrams and layouts",
        "Minor proofreading",
        "Formatting and layout correction",
        "Structural editing and reformatting",
        "Binding",
        "Lamination",
        "Banner printing",
        "Academic packages",
    }
    printing = next(service for service in services if service["name"] == "Document printing")
    assert [choice["key"] for choice in option(printing, "paper_size")["choices"]] == ["a4", "a3", "a2"]
    assert [
        (choice["label"], choice["is_standard"]) for choice in option(printing, "paper_stock")["choices"]
    ] == [
        ("Bond", True),
        ("Matte art paper", False),
        ("Glossy art paper", False),
        ("Card paper", False),
        ("Specialty paper", False),
    ]
    banner = next(service for service in services if service["name"] == "Banner printing")
    assert [choice["label"] for choice in option(banner, "material")["choices"]] == [
        "Flex",
        "PVC",
        "Vinyl",
        "Mesh",
        "Satin",
    ]
    assert {addon["label"]: addon["basis"] for addon in banner["addons"]} == {
        "Eyelets": "per_item",
        "Hemming": "per_metre",
        "Graphic design": "flat",
    }

    draft = ok(client.get(DRAFT, headers=staff.owner.headers))
    print_prices = next(entry for entry in draft["services"] if entry["service_name"] == "Document printing")
    assert {
        (rate["selector"]["paper_size"], rate["selector"]["colour"]): rate["amount_pesewas"]
        for rate in print_prices["rates"]
    } == {
        ("a4", "black_white"): 70,
        ("a4", "colour"): 200,
        ("a3", "black_white"): 100,
        ("a3", "colour"): 400,
        ("a2", "black_white"): 150,
    }
    banner_prices = next(entry for entry in draft["services"] if entry["service_name"] == "Banner printing")
    assert banner_prices["minimum_area_m2"] == "0.5"
    assert draft["taxes"] == []
    assert draft["can_publish"] is False
    assert error_code(client.get(f"{PRICING}/price-lists/current", headers=staff.owner.headers)) == (
        404,
        "no_published_price_list",
    )

    duplicate = client.post(f"{PRICING}/starter-catalogue", headers=staff.owner.headers)
    assert error_code(duplicate) == (409, "starter_seed_requires_empty_pricing")
    assert len(ok(client.get(SERVICES, headers=staff.owner.headers))["services"]) == seeded["services_created"]


def test_starter_catalogue_is_owner_only(client: TestClient, staff: Staff) -> None:  # noqa: F811
    response = client.post(f"{PRICING}/starter-catalogue", headers=staff.cashier.headers)
    assert error_code(response) == (403, "forbidden")
    assert ok(client.get(SERVICES, headers=staff.owner.headers))["services"] == []


def test_service_names_are_unique_ignoring_case_and_spacing(client: TestClient, staff: Staff) -> None:  # noqa: F811
    new_service(client, staff.owner, name="Scanning")
    response = client.post(
        SERVICES,
        json={"name": "  SCANNING ", "category": "scanning", "pricing_method": "per_unit", "unit_label": "page"},
        headers=staff.owner.headers,
    )
    assert error_code(response) == (409, "name_taken")


def test_structure_rules(client: TestClient, staff: Staff) -> None:  # noqa: F811
    owner = staff.owner.headers
    printing = new_service(client, staff.owner, name="Printing", category="printing", pricing_method="printing", unit_label="side")
    sizes, colours, stocks = (option(printing, k)["id"] for k in ("paper_size", "colour", "paper_stock"))
    # Printing structure is fixed; colours are fixed.
    assert error_code(client.post(f"{SERVICES}/{printing['id']}/options", json={"label": "Finish"}, headers=owner)) == (409, "options_fixed")
    assert error_code(client.post(f"{PRICING}/options/{colours}/choices", json={"label": "Sepia"}, headers=owner)) == (409, "choices_fixed")
    assert error_code(client.patch(f"{PRICING}/options/{sizes}", json={"archived": True}, headers=owner)) == (409, "system_option")
    colour_choice = option(printing, "colour")["choices"][0]["id"]
    assert error_code(client.patch(f"{PRICING}/choices/{colour_choice}", json={"archived": True}, headers=owner)) == (409, "system_choice")
    # Custom sizes need both dimensions, and only paper sizes have them.
    for body, code in [
        ({"label": "Poster", "is_custom_size": True, "width_mm": 500}, "dimensions_required"),
        ({"label": "Poster", "is_custom_size": True, "width_mm": 5, "height_mm": 700}, "invalid_dimensions"),
        ({"label": "Poster", "width_mm": 500, "height_mm": 700}, "dimensions_required"),
        ({"label": "Bond", "is_standard": True}, "not_a_paper_stock"),
    ]:
        assert error_code(client.post(f"{PRICING}/options/{sizes}/choices", json=body, headers=owner)) == (422, code)
    assert error_code(
        client.post(f"{PRICING}/options/{stocks}/choices", json={"label": "Card", "width_mm": 1, "height_mm": 1, "is_custom_size": True}, headers=owner)
    ) == (422, "not_a_paper_size")
    # Labels are unique per option, ignoring case.
    add_choice(client, staff.owner, sizes, "A4")
    assert error_code(client.post(f"{PRICING}/options/{sizes}/choices", json={"label": "a4"}, headers=owner)) == (409, "label_taken")
    # Decimal quantities only for per-unit services.
    response = client.post(
        SERVICES,
        json={"name": "Binding", "category": "binding", "pricing_method": "tiered", "unit_label": "document", "quantity_decimals": 1},
        headers=owner,
    )
    assert error_code(response) == (422, "invalid_quantity_decimals")


def test_keys_come_from_labels_and_never_change(client: TestClient, staff: Staff) -> None:  # noqa: F811
    typing = new_service(client, staff.owner, name="Typing", category="typing")
    typing = ok(client.post(f"{SERVICES}/{typing['id']}/options", json={"label": "Complexity"}, headers=staff.owner.headers), 201)
    complexity = option(typing, "complexity")["id"]
    service = add_choice(client, staff.owner, complexity, "Text with tables & formatting")
    service = add_choice(client, staff.owner, complexity, "Text with tables / formatting")
    keys = [c["key"] for c in option(service, "complexity")["choices"]]
    assert keys == ["text_with_tables_formatting", "text_with_tables_formatting_2"]
    choice_id = option(service, "complexity")["choices"][0]["id"]
    renamed = ok(client.patch(f"{PRICING}/choices/{choice_id}", json={"label": "Tables and formatting"}, headers=staff.owner.headers))
    choice = option(renamed, "complexity")["choices"][0]
    assert (choice["key"], choice["label"]) == ("text_with_tables_formatting", "Tables and formatting")


def test_packages_list_components(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner, name="Thesis package", category="academic", pricing_method="package", unit_label="package")
    packages = option(service, "package")["id"]
    service = add_choice(client, staff.owner, packages, "Full thesis", components=["Proposal", "Chapters 1-5", "Formatting"])
    choice = option(service, "package")["choices"][0]
    assert choice["components"] == ["Proposal", "Chapters 1-5", "Formatting"]
    response = client.patch(f"{PRICING}/choices/{choice['id']}", json={"components": ["A", "a"]}, headers=staff.owner.headers)
    assert error_code(response) == (422, "invalid_components")


def test_archived_service_is_read_only_until_restored(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    archived = ok(client.post(f"{SERVICES}/{service['id']}/archive", headers=staff.owner.headers))
    assert archived["archived"] is True
    assert error_code(client.patch(f"{SERVICES}/{service['id']}", json={"name": "X"}, headers=staff.owner.headers)) == (409, "service_archived")
    listed = ok(client.get(SERVICES, headers=staff.owner.headers))["services"]
    assert listed == []
    assert len(ok(client.get(SERVICES, params={"include_archived": True}, headers=staff.owner.headers))["services"]) == 1
    restored = ok(client.post(f"{SERVICES}/{service['id']}/unarchive", headers=staff.owner.headers))
    assert restored["archived"] is False


def test_update_service_fields(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner, description="Per page")
    updated = ok(
        client.patch(
            f"{SERVICES}/{service['id']}",
            json={"name": "Scanning (colour)", "description": None, "sort_order": 3},
            headers=staff.owner.headers,
        )
    )
    assert (updated["name"], updated["description"], updated["sort_order"]) == ("Scanning (colour)", None, 3)
    (row,) = audit_rows(database, "pricing.service_updated")
    assert details_of(row) == {"name_changed": True, "description_changed": True, "sort_order_changed": True}


# --- drafts and publishing ---------------------------------------------------------------------------------


def test_nothing_is_published_at_first(client: TestClient, staff: Staff) -> None:  # noqa: F811
    assert error_code(client.get(f"{PRICING}/price-lists/current", headers=staff.cashier.headers)) == (404, "no_published_price_list")
    service = new_service(client, staff.owner)
    assert error_code(calc(client, staff.cashier, service["id"], quantity="1")) == (404, "no_published_price_list")
    assert error_code(client.get(DRAFT, headers=staff.owner.headers)) == (404, "not_found")


def test_only_one_draft(client: TestClient, staff: Staff) -> None:  # noqa: F811
    draft = start_draft(client, staff.owner, note="December prices")
    assert (draft["status"], draft["version_no"], draft["revision"], draft["note"]) == ("draft", None, 1, "December prices")
    assert error_code(client.post(DRAFT, json={}, headers=staff.owner.headers)) == (409, "draft_exists")


def test_prices_are_entered_as_text_and_returned_in_pesewas(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = printing_service(client, staff.owner)
    start_draft(client, staff.owner)
    draft = ok(set_prices(client, staff.owner, service["id"], PRINTING_RATES))
    (entry,) = draft["services"]
    a4_bw = next(r for r in entry["rates"] if r["selector"] == {"colour": "black_white", "paper_size": "a4"})
    assert (a4_bw["amount_pesewas"], a4_bw["amount"]) == (70, "0.70")
    assert draft["revision"] == 2


@pytest.mark.parametrize(
    ("amount", "status", "code"),
    [
        (0.7, 422, "validation_error"),  # a float: refused by the request schema
        (1, 422, "validation_error"),
        ("0.705", 422, "invalid_amount"),
        ("-1", 422, "invalid_amount"),
        ("1,000", 422, "invalid_amount"),
    ],
)
def test_bad_amounts_are_refused(client: TestClient, staff: Staff, amount: object, status: int, code: str) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    start_draft(client, staff.owner)
    response = set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": amount}])
    assert error_code(response) == (status, code)


def test_invalid_rates_are_refused_with_every_problem_listed(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = printing_service(client, staff.owner)
    start_draft(client, staff.owner)
    rates = [
        {"component": "side_rate", "selector": {"paper_size": "a4"}, "amount": "1.00"},
        {"component": "sheet_surcharge", "selector": {"paper_size": "a4", "paper_stock": "bond"}, "amount": "0.10"},
        {"component": "side_rate", "selector": {"paper_size": "a3", "colour": "colour"}, "amount": "4.00"},
        {"component": "side_rate", "selector": {"paper_size": "a3", "colour": "colour"}, "amount": "4.50"},
    ]
    response = set_prices(client, staff.owner, service["id"], rates)
    assert error_code(response) == (422, "invalid_prices")
    messages = [d["message"] for d in response.json()["error"]["details"]]
    assert len(messages) == 3
    assert messages[0].startswith("Price 1:") and "standard paper" in messages[1] and "repeats" in messages[2]
    assert ok(client.get(DRAFT, headers=staff.owner.headers))["services"] == []  # nothing saved


def test_incomplete_draft_cannot_be_published(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    printing = printing_service(client, staff.owner)
    scanning = new_service(client, staff.owner)
    draft = start_draft(client, staff.owner)
    draft = ok(set_prices(client, staff.owner, printing["id"], PRINTING_RATES))
    assert draft["can_publish"] is False
    errors = [p for p in draft["problems"] if p["level"] == "error"]
    assert [p["code"] for p in errors] == ["no_prices"] and "Scanning" in errors[0]["message"]
    warnings = [p for p in draft["problems"] if p["level"] == "warning"]
    assert warnings and "A2 Colour" in warnings[0]["message"]

    response = client.post(f"{DRAFT}/publish", json={"revision": draft["revision"]}, headers=staff.owner.headers)
    assert error_code(response) == (422, "price_list_invalid")
    assert response.json()["error"]["details"] == [{"code": "no_prices", "message": errors[0]["message"]}]
    assert audit_rows(database, "pricing.price_list_published") == []

    # Archiving the unpriced service (or pricing it) makes the draft publishable.
    ok(client.post(f"{SERVICES}/{scanning['id']}/archive", headers=staff.owner.headers))
    published = publish(client, staff.owner)
    assert (published["status"], published["version_no"], published["published_by_name"]) == ("published", 1, "Abena Mensah")
    (row,) = audit_rows(database, "pricing.price_list_published")
    assert details_of(row) == {"version_no": 1, "services": 1, "rates": len(PRINTING_RATES), "taxes": 0, "warnings": 1}


def test_publishing_needs_the_reviewed_revision(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    draft = start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": "0.50"}]))
    response = client.post(f"{DRAFT}/publish", json={"revision": draft["revision"]}, headers=staff.owner.headers)
    assert error_code(response) == (409, "draft_changed")
    publish(client, staff.owner)


def test_empty_catalogue_cannot_be_published(client: TestClient, staff: Staff) -> None:  # noqa: F811
    draft = start_draft(client, staff.owner)
    response = client.post(f"{DRAFT}/publish", json={"revision": draft["revision"]}, headers=staff.owner.headers)
    assert error_code(response) == (422, "price_list_invalid")
    assert response.json()["error"]["details"][0]["code"] == "no_services"


def test_new_version_copies_the_current_one_and_old_versions_stay_unchanged(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    service = published_printing(client, staff.owner)
    v1 = ok(client.get(f"{PRICING}/price-lists/current", headers=staff.cashier.headers))
    draft = start_draft(client, staff.owner)
    assert draft["based_on_version_id"] == v1["id"]
    assert len(draft["services"][0]["rates"]) == len(PRINTING_RATES)
    row = audit_rows(database, "pricing.draft_created")[-1]
    assert details_of(row)["rates_copied"] == len(PRINTING_RATES) and details_of(row)["based_on_version"] == 1

    rates = [dict(r, amount="0.80") if r["selector"] == {"paper_size": "a4", "colour": "black_white"} else r for r in PRINTING_RATES]
    ok(set_prices(client, staff.owner, service["id"], rates))
    v2 = publish(client, staff.owner)
    assert v2["version_no"] == 2

    result = ok(calc(client, staff.cashier, service["id"], selections=a4(), pages=5, sides="double"))
    assert (result["version_no"], result["total_pesewas"]) == (2, 5 * 80)
    old = ok(client.get(f"{PRICING}/price-lists/{v1['id']}", headers=staff.owner.headers))
    old_rate = next(r for r in old["services"][0]["rates"] if r["selector"] == {"colour": "black_white", "paper_size": "a4"})
    assert old_rate["amount_pesewas"] == 70  # version 1 still explains past prices
    listing = ok(client.get(f"{PRICING}/price-lists", headers=staff.owner.headers))["price_lists"]
    assert [(p["version_no"], p["status"]) for p in listing] == [(2, "published"), (1, "published")]


def test_new_draft_leaves_out_archived_services_and_choices(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    printing = published_printing(client, staff.owner)
    scanning = new_service(client, staff.owner)
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, scanning["id"], [{"component": "unit_rate", "amount": "0.50"}]))
    publish(client, staff.owner)
    # Archive the A3 size and the scanning service, then start version 3.
    a3 = next(c for c in option(printing, "paper_size")["choices"] if c["key"] == "a3")
    ok(client.patch(f"{PRICING}/choices/{a3['id']}", json={"archived": True}, headers=staff.owner.headers))
    ok(client.post(f"{SERVICES}/{scanning['id']}/archive", headers=staff.owner.headers))
    draft = start_draft(client, staff.owner)
    assert [s["service_name"] for s in draft["services"]] == ["Document printing"]
    assert not any(r["selector"].get("paper_size") == "a3" for r in draft["services"][0]["rates"])
    row = audit_rows(database, "pricing.draft_created")[-1]
    assert details_of(row)["rates_left_out"] == 2 + 1  # A3 B&W, A3 colour, scanning
    assert draft["can_publish"] is True


def test_discard_draft(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": "0.50"}]))
    assert client.delete(DRAFT, headers=staff.owner.headers).status_code == 204
    assert error_code(client.get(DRAFT, headers=staff.owner.headers)) == (404, "not_found")
    assert len(audit_rows(database, "pricing.draft_discarded")) == 1
    start_draft(client, staff.owner)  # a new one can start


def test_removing_a_service_from_the_draft(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": "0.50"}]))
    assert ok(set_prices(client, staff.owner, service["id"], []))["services"] == []


def test_minimum_area_only_for_area_services(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = new_service(client, staff.owner)
    start_draft(client, staff.owner)
    response = set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": "0.50"}], minimum_area_m2="0.5")
    assert error_code(response) == (422, "minimum_area_not_used")


# --- calculation through the API -------------------------------------------------------------------------------


def test_cashier_calculates_with_the_published_list(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = published_printing(client, staff.owner)
    result = ok(calc(client, staff.cashier, service["id"], selections=a4(), pages=5, sides="double", quantity=1))
    assert (result["printed_sides"], result["sheets"], result["total_pesewas"], result["total"]) == (5, 3, 350, "3.50")
    assert result["is_draft"] is False and result["taxes"] == []
    (charge,) = result["charges"]
    assert (charge["quantity"], charge["unit"], charge["unit_price_pesewas"]) == ("5", "side", 70)

    glossy = ok(calc(client, staff.cashier, service["id"], selections=a4("colour", "glossy_art"), pages=5, sides="double"))
    assert [(c["kind"], c["amount_pesewas"]) for c in glossy["charges"]] == [("base", 1000), ("paper_stock_surcharge", 150)]

    poster = ok(
        calc(
            client,
            staff.cashier,
            service["id"],
            selections={"paper_size": "poster_500_x_700_mm", "colour": "colour", "paper_stock": "bond"},
            pages=1,
            sides="single",
        )
    )
    assert (poster["charges"][0]["unit_price_pesewas"], poster["area_m2"]) == (1167, "0.35")


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"selections": {"paper_size": "a2", "colour": "colour", "paper_stock": "bond"}, "pages": 1, "sides": "single"}, 422, "not_offered"),
        ({"selections": a4(), "pages": 1}, 422, "sides_required"),
        ({"selections": a4(), "pages": 1, "sides": "single", "quantity": "1.5"}, 422, "invalid_quantity"),
        ({"selections": a4(), "pages": 1, "sides": "single", "quantity": 1.5}, 422, "validation_error"),
        ({"selections": {"paper_size": "a4"}, "pages": 1, "sides": "single"}, 422, "choice_required"),
        ({"selections": a4(), "pages": 1, "sides": "single", "width_m": "1"}, 422, "size_not_used"),
        ({"selections": a4(), "pages": 1, "sides": "single", "width_m": "1.0001", "height_m": "1"}, 422, "invalid_amount"),
    ],
)
def test_calculation_errors(client: TestClient, staff: Staff, body: dict[str, Any], status: int, code: str) -> None:  # noqa: F811
    service = published_printing(client, staff.owner)
    assert error_code(calc(client, staff.cashier, service["id"], **body)) == (status, code)


def test_banner_calculation_with_minimum_area_and_extras(client: TestClient, staff: Staff) -> None:  # noqa: F811
    owner = staff.owner
    banner = new_service(client, owner, name="Banner", category="banner", pricing_method="area", unit_label="banner")
    banner = ok(client.post(f"{SERVICES}/{banner['id']}/options", json={"label": "Material"}, headers=owner.headers), 201)
    add_choice(client, owner, option(banner, "material")["id"], "Flex/PVC")
    for label, basis in (("Eyelets", "per_item"), ("Hemming", "per_metre"), ("Graphic design", "flat")):
        ok(client.post(f"{SERVICES}/{banner['id']}/addons", json={"label": label, "basis": basis}, headers=owner.headers), 201)
    start_draft(client, owner)
    rates = [
        {"component": "area_rate_m2", "selector": {"material": "flex_pvc"}, "amount": "25.00"},
        {"component": "addon", "addon_key": "eyelets", "amount": "0.50"},
        {"component": "addon", "addon_key": "hemming", "amount": "2.00"},
        {"component": "addon", "addon_key": "graphic_design", "amount": "50.00"},
    ]
    draft = ok(set_prices(client, owner, banner["id"], rates, minimum_area_m2="0.5", minimum_charge="30.00"))
    assert draft["services"][0]["minimum_area_m2"] == "0.5"

    # The owner can try the draft before publishing; cashiers cannot.
    body = {"service_id": banner["id"], "selections": {"material": "flex_pvc"}, "width_m": "0.5", "height_m": "0.5"}
    tried = ok(client.post(f"{DRAFT}/calculate", json=body, headers=owner.headers))
    assert tried["is_draft"] is True
    assert error_code(client.post(f"{DRAFT}/calculate", json=body, headers=staff.cashier.headers)) == (403, "forbidden")
    assert [(c["kind"], c["amount_pesewas"]) for c in tried["charges"]] == [("base", 1250), ("minimum_charge", 1750)]
    assert (tried["area_m2"], tried["billable_area_m2"]) == ("0.25", "0.5")

    publish(client, owner)
    result = ok(
        calc(
            client,
            staff.cashier,
            banner["id"],
            selections={"material": "flex_pvc"},
            width_m="2",
            height_m="1",
            addons=[{"key": "eyelets", "quantity": 8}, {"key": "hemming", "quantity": "6.5"}, {"key": "graphic_design"}],
        )
    )
    assert [c["amount_pesewas"] for c in result["charges"]] == [5000, 400, 1300, 5000]
    assert result["total"] == "117.00"


def test_taxes_are_stored_on_drafts_but_none_by_default(
    client: TestClient, database: Database, staff: Staff, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    service = new_service(client, staff.owner)
    draft = start_draft(client, staff.owner)
    assert draft["taxes"] == []
    ok(set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": "10.00"}]))
    draft = ok(client.put(f"{DRAFT}/taxes", json={"taxes": [{"name": "Test levy", "rate_percent": "2.5"}]}, headers=staff.owner.headers))
    assert draft["taxes"] == [{"name": "Test levy", "rate_basis_points": 250, "rate_percent": "2.5"}]
    assert error_code(
        client.put(f"{DRAFT}/taxes", json={"taxes": [{"name": "A", "rate_percent": "1"}, {"name": "a", "rate_percent": "2"}]}, headers=staff.owner.headers)
    ) == (422, "duplicate_tax")
    publish_with_old_taxes(client, staff.owner, monkeypatch)  # as list 3 was, before taxes were blocked
    result = ok(calc(client, staff.cashier, service["id"], quantity="3"))
    assert (result["subtotal_pesewas"], result["taxes"][0]["amount_pesewas"], result["total_pesewas"]) == (3000, 75, 3075)
    assert details_of(audit_rows(database, "pricing.draft_taxes_set")[-1]) == {"taxes": 1}


def test_a_draft_with_taxes_cannot_be_published(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    """Taxes are off at Faya Consult (Phase 6): the draft shows the problem at
    once, publishing is refused, and the tax rows are kept, not deleted."""
    service = new_service(client, staff.owner)
    start_draft(client, staff.owner)
    ok(set_prices(client, staff.owner, service["id"], [{"component": "unit_rate", "amount": "10.00"}]))
    draft = ok(client.put(f"{DRAFT}/taxes", json={"taxes": [{"name": "Joe", "rate_percent": "1"}]}, headers=staff.owner.headers))
    assert {"level": "error", "code": "taxes_off"} in [{"level": p["level"], "code": p["code"]} for p in draft["problems"]]
    response = client.post(f"{DRAFT}/publish", json={"revision": draft["revision"]}, headers=staff.owner.headers)
    assert response.status_code == 422, response.text
    body = response.json()["error"]
    assert body["code"] == "price_list_invalid"
    assert "Taxes are off" in response.text
    assert raw_query(database.path, "SELECT count(*) FROM price_list_versions WHERE status = 'published'") == [(0,)]
    assert raw_query(database.path, "SELECT name, rate_basis_points FROM price_list_taxes") == [("Joe", 100)]
    # Without the tax the same draft publishes.
    draft = ok(client.put(f"{DRAFT}/taxes", json={"taxes": []}, headers=staff.owner.headers))
    assert "taxes_off" not in [p["code"] for p in draft["problems"]]
    assert publish(client, staff.owner)["version_no"] == 1


def test_archived_or_unpriced_services_cannot_be_calculated(client: TestClient, staff: Staff) -> None:  # noqa: F811
    printing = published_printing(client, staff.owner)
    scanning = new_service(client, staff.owner)
    assert error_code(calc(client, staff.cashier, scanning["id"], quantity="1")) == (409, "service_not_priced")
    ok(client.post(f"{SERVICES}/{printing['id']}/archive", headers=staff.owner.headers))
    response = calc(client, staff.cashier, printing["id"], selections=a4(), pages=1, sides="single")
    assert error_code(response) == (409, "service_archived")
    assert error_code(calc(client, staff.cashier, str(uuid.uuid4()), quantity="1")) == (404, "not_found")


# --- permissions ---------------------------------------------------------------------------------------------------


def test_cashier_can_view_and_calculate_but_not_change(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    service = published_printing(client, staff.owner)
    cashier = staff.cashier.headers
    assert client.get(SERVICES, headers=cashier).status_code == 200
    assert client.get(f"{SERVICES}/{service['id']}", headers=cashier).status_code == 200
    assert client.get(f"{PRICING}/price-lists/current", headers=cashier).status_code == 200
    assert client.get(SETTINGS, headers=cashier).status_code == 200
    refused = [
        ("POST", SERVICES, {"name": "X", "category": "other", "pricing_method": "per_unit", "unit_label": "x"}),
        ("PATCH", f"{SERVICES}/{service['id']}", {"name": "X"}),
        ("POST", f"{SERVICES}/{service['id']}/archive", None),
        ("POST", DRAFT, {}),
        ("GET", DRAFT, None),
        ("GET", f"{PRICING}/price-lists", None),
        ("PUT", f"{DRAFT}/services/{service['id']}", {"rates": []}),
        ("POST", f"{DRAFT}/publish", {"revision": 1}),
        ("PUT", SETTINGS, {"cashier_discount_limit_percent": "50"}),
    ]
    for method, url, body in refused:
        assert error_code(client.request(method, url, json=body, headers=cashier)) == (403, "forbidden"), url
    denied = audit_rows(database, "auth.permission_denied")
    assert len(denied) == len(refused)
    assert {details_of(r)["permission"] for r in denied} == {"pricing.manage"}
    assert len(ok(client.get(f"{PRICING}/price-lists", headers=staff.owner.headers))["price_lists"]) == 1


def test_operator_cannot_see_prices(client: TestClient, staff: Staff) -> None:  # noqa: F811
    service = published_printing(client, staff.owner)
    operator = staff.operator.headers
    for method, url, body in [
        ("GET", SERVICES, None),
        ("GET", f"{PRICING}/price-lists/current", None),
        ("POST", f"{PRICING}/calculate", {"service_id": service["id"]}),
        ("GET", SETTINGS, None),
    ]:
        assert error_code(client.request(method, url, json=body, headers=operator)) == (403, "forbidden"), url


def test_signed_out_requests_are_refused(client: TestClient, staff: Staff) -> None:  # noqa: F811
    from backend.tests.conftest import AUTH_HEADERS

    assert client.get(SERVICES, headers=AUTH_HEADERS).status_code == 401
    assert client.post(DRAFT, json={}, headers=AUTH_HEADERS).status_code == 401


def test_demoted_owner_is_refused_inside_the_transaction(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    """The route checked the permission; the role changed before the write."""
    service = new_service(client, staff.owner)
    context = authenticate(database, login_token(client, OWNER_USERNAME, OWNER_PASSWORD))
    with database.transaction() as session:
        session.execute(update(Employee).where(Employee.id == staff.owner.id).values(role="cashier"))
    service_id = uuid.UUID(service["id"])
    attempts = [
        lambda: catalogue.create_service(database, context, name="X", category="other", pricing_method="per_unit", unit_label="x"),
        lambda: catalogue.set_service_archived(database, context, service_id, True),
        lambda: price_lists.create_draft(database, context),
        lambda: pricing_settings.set_cashier_discount_limit(database, context, 5000),
    ]
    for attempt in attempts:
        with pytest.raises(common.NotPermittedError):
            attempt()
    assert pricing_settings.get_settings(database).cashier_discount_limit_bp == 1000


# --- pricing settings ----------------------------------------------------------------------------------------------


def test_cashier_discount_limit_defaults_to_ten_percent_and_can_change(
    client: TestClient, database: Database, staff: Staff  # noqa: F811
) -> None:
    assert ok(client.get(SETTINGS, headers=staff.cashier.headers)) == {
        "cashier_discount_limit_basis_points": 1000,
        "cashier_discount_limit_percent": "10",
    }
    changed = ok(client.put(SETTINGS, json={"cashier_discount_limit_percent": "12.5"}, headers=staff.owner.headers))
    assert changed == {"cashier_discount_limit_basis_points": 1250, "cashier_discount_limit_percent": "12.5"}
    (row,) = audit_rows(database, "settings.pricing_changed")
    assert details_of(row) == {"previous_basis_points": 1000, "new_basis_points": 1250}
    for bad, code in (("101", "invalid_amount"), ("-1", "invalid_amount"), (10, "validation_error"), (10.5, "validation_error")):
        response = client.put(SETTINGS, json={"cashier_discount_limit_percent": bad}, headers=staff.owner.headers)
        assert error_code(response) == (422, code)
    assert ok(client.get(SETTINGS, headers=staff.cashier.headers))["cashier_discount_limit_basis_points"] == 1250


# --- audit privacy -----------------------------------------------------------------------------------------------


def test_pricing_audit_entries_hold_no_amounts(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    published_printing(client, staff.owner)
    rows = [r for r in audit_rows(database) if r.action.startswith("pricing.")]
    assert {r.action for r in rows} >= {
        "pricing.service_created",
        "pricing.choice_added",
        "pricing.draft_created",
        "pricing.draft_service_prices_set",
        "pricing.price_list_published",
    }
    for row in rows:
        text = json.dumps(details_of(row))
        assert "0.70" not in text and "amount" not in text and "33.33" not in text
