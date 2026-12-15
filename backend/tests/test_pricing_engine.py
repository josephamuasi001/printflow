"""The pricing engine on its own: every method, rounding, minimums, validation.

ALL RATES IN THIS FILE ARE ILLUSTRATIVE AND PROVISIONAL (owner's decision):
they exist only to test the arithmetic and are never written to a real
database. The printing rates follow the owner's provisional examples (A4 B&W
0.70 / colour 2.00 per side, A3 1.00 / 4.00, A2 1.50 B&W, A2 colour not set);
everything else is invented for testing.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from backend.app.services.pricing import engine
from backend.app.services.pricing.engine import (
    AddonRequest,
    Choice,
    NotOfferedError,
    Option,
    PriceRequest,
    PricingInputError,
    Rate,
    ServiceDefinition,
    ServicePrices,
    calculate,
    compute_taxes,
    validate,
)

# --- illustrative catalogue (tests only) -----------------------------------------------------------

POSTER = Choice("poster", "Poster 500 x 700 mm", is_custom_size=True, width_mm=500, height_mm=700)  # 0.35 m²
PRINTING = ServiceDefinition(
    name="Document printing",
    method="printing",
    unit_label="side",
    options=(
        Option(
            "paper_size",
            "Paper size",
            (Choice("a4", "A4"), Choice("a3", "A3"), Choice("a2", "A2"), POSTER, Choice("a5", "A5", archived=True)),
        ),
        Option("colour", "Colour", (Choice("black_white", "Black and white"), Choice("colour", "Colour"))),
        Option(
            "paper_stock",
            "Paper stock",
            (
                Choice("bond", "Bond", is_standard=True),
                Choice("glossy_art", "Glossy art"),
                Choice("matte_art", "Matte art"),
                Choice("card", "Card"),
            ),
        ),
    ),
)
PRINTING_PRICES = ServicePrices(
    rates=(
        Rate.of("side_rate", {"paper_size": "a4", "colour": "black_white"}, 70),
        Rate.of("side_rate", {"paper_size": "a4", "colour": "colour"}, 200),
        Rate.of("side_rate", {"paper_size": "a3", "colour": "black_white"}, 100),
        Rate.of("side_rate", {"paper_size": "a3", "colour": "colour"}, 400),
        Rate.of("side_rate", {"paper_size": "a2", "colour": "black_white"}, 150),
        # A2 colour: deliberately not set.
        Rate.of("sheet_surcharge", {"paper_size": "a4", "paper_stock": "glossy_art"}, 50),
        Rate.of("sheet_surcharge", {"paper_size": "a4", "paper_stock": "card"}, 80),
        Rate.of("sheet_surcharge", {"paper_size": "a3", "paper_stock": "glossy_art"}, 100),
        Rate.of("custom_side_rate_m2", {"colour": "black_white"}, 1000),
        Rate.of("custom_side_rate_m2", {"colour": "colour"}, 3333),
        Rate.of("custom_sheet_surcharge_m2", {"paper_stock": "glossy_art"}, 500),
    )
)


def printing(size: str = "a4", colour: str = "black_white", stock: str = "bond", **kwargs: object) -> PriceRequest:
    values: dict[str, object] = {"pages": 5, "sides": "double", "quantity": Decimal(1), **kwargs}
    return PriceRequest(selections={"paper_size": size, "colour": colour, "paper_stock": stock}, **values)  # type: ignore[arg-type]


TYPING = ServiceDefinition(
    name="Typing",
    method="per_unit",
    unit_label="page",
    options=(
        Option(
            "complexity",
            "Complexity",
            (
                Choice("plain", "Plain text"),
                Choice("tables", "Text with tables and formatting"),
                Choice("complex", "Complex (equations, diagrams)"),
            ),
        ),
    ),
)
TYPING_PRICES = ServicePrices(
    rates=(
        Rate.of("unit_rate", {"complexity": "plain"}, 300),
        Rate.of("unit_rate", {"complexity": "tables"}, 500),
        Rate.of("unit_rate", {"complexity": "complex"}, 800),
    )
)
SCANNING = ServiceDefinition(name="Scanning", method="per_unit", unit_label="page")
SCANNING_PRICES = ServicePrices(rates=(Rate.of("unit_rate", {}, 50),))
HOURLY = ServiceDefinition(name="Hourly work", method="per_unit", unit_label="hour", quantity_decimals=2)
HOURLY_PRICES = ServicePrices(rates=(Rate.of("unit_rate", {}, 333),))

BINDING = ServiceDefinition(
    name="Binding",
    method="tiered",
    unit_label="document",
    options=(Option("method", "Method", (Choice("comb", "Comb"), Choice("spiral", "Spiral"))),),
)
BINDING_PRICES = ServicePrices(
    rates=(
        Rate.of("tier_rate", {"method": "comb"}, 500, tier_min=1, tier_max=50),
        Rate.of("tier_rate", {"method": "comb"}, 800, tier_min=51, tier_max=100),
        Rate.of("tier_rate", {"method": "comb"}, 1200, tier_min=101),
        Rate.of("tier_rate", {"method": "spiral"}, 700, tier_min=1, tier_max=100),
    )
)

BANNER = ServiceDefinition(
    name="Banner",
    method="area",
    unit_label="banner",
    options=(Option("material", "Material", (Choice("flex", "Flex/PVC"), Choice("vinyl", "Vinyl"))),),
    addons=(
        engine.Addon("eyelets", "Eyelets", "per_item"),
        engine.Addon("hemming", "Hemming", "per_metre"),
        engine.Addon("design", "Graphic design", "flat"),
    ),
)
BANNER_PRICES = ServicePrices(
    rates=(
        Rate.of("area_rate_m2", {"material": "flex"}, 2500),
        Rate.of("area_rate_m2", {"material": "vinyl"}, 4000),
        Rate.of("addon", {}, 50, addon_key="eyelets"),
        Rate.of("addon", {}, 200, addon_key="hemming"),
        Rate.of("addon", {}, 5000, addon_key="design"),
    ),
    minimum_area_mm2=500_000,  # 0.5 m²
)


def banner(width_mm: int, height_mm: int, material: str = "flex", **kwargs: object) -> PriceRequest:
    return PriceRequest(selections={"material": material}, width_mm=width_mm, height_mm=height_mm, **kwargs)  # type: ignore[arg-type]


PACKAGES = ServiceDefinition(
    name="Academic package",
    method="package",
    unit_label="package",
    options=(
        Option(
            "package",
            "Package",
            (Choice("thesis", "Thesis support", components=("Proposal", "Chapters 1-5", "Final formatting")),),
        ),
    ),
)
PACKAGE_PRICES = ServicePrices(rates=(Rate.of("package_price", {"package": "thesis"}, 150_000),))


def kinds(result: engine.PriceResult) -> list[tuple[str, int]]:
    return [(charge.kind, charge.amount_pesewas) for charge in result.charges]


# --- printing: printed sides versus physical sheets ----------------------------------------------------


def test_five_pages_double_sided_are_five_sides_on_three_sheets() -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing(pages=5, sides="double"))
    assert (result.printed_sides, result.sheets) == (5, 3)
    assert result.total_pesewas == 5 * 70
    (charge,) = result.charges
    assert (charge.unit, charge.quantity, charge.unit_price_pesewas) == ("side", Decimal(5), 70)


def test_single_sided_uses_one_sheet_per_page() -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing(pages=5, sides="single"))
    assert (result.printed_sides, result.sheets) == (5, 5)
    assert result.total_pesewas == 350  # same printed sides, same printing charge


def test_double_sided_sheet_costs_twice_a_single_side() -> None:
    one_sheet_double = calculate(PRINTING, PRINTING_PRICES, printing(pages=2, sides="double"))
    one_sheet_single = calculate(PRINTING, PRINTING_PRICES, printing(pages=1, sides="single"))
    assert one_sheet_double.sheets == one_sheet_single.sheets == 1
    assert one_sheet_double.total_pesewas == 2 * one_sheet_single.total_pesewas


def test_copies_multiply_sides_and_sheets() -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing(pages=5, sides="double", quantity=Decimal(3)))
    assert (result.printed_sides, result.sheets) == (15, 9)
    assert result.total_pesewas == 15 * 70


@pytest.mark.parametrize(
    ("size", "colour", "per_side"),
    [("a4", "black_white", 70), ("a4", "colour", 200), ("a3", "black_white", 100), ("a3", "colour", 400), ("a2", "black_white", 150)],
)
def test_side_rates_by_size_and_colour(size: str, colour: str, per_side: int) -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing(size, colour, pages=1, sides="single"))
    assert result.total_pesewas == per_side


def test_a2_colour_is_not_offered_until_priced() -> None:
    with pytest.raises(NotOfferedError, match="A2 colour"):
        calculate(PRINTING, PRINTING_PRICES, printing("a2", "colour"))


# --- printing: paper-stock surcharges --------------------------------------------------------------------


def test_stock_surcharge_is_per_physical_sheet() -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing("a4", "colour", "glossy_art", pages=5, sides="double"))
    assert kinds(result) == [("base", 5 * 200), ("paper_stock_surcharge", 3 * 50)]
    surcharge = result.charges[1]
    assert (surcharge.unit, surcharge.quantity, surcharge.unit_price_pesewas) == ("sheet", Decimal(3), 50)
    assert result.total_pesewas == 1150


def test_surcharge_depends_on_size() -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing("a3", "black_white", "glossy_art", pages=1, sides="single"))
    assert kinds(result) == [("base", 100), ("paper_stock_surcharge", 100)]


def test_standard_bond_has_no_surcharge() -> None:
    result = calculate(PRINTING, PRINTING_PRICES, printing(stock="bond"))
    assert [c.kind for c in result.charges] == ["base"]


def test_stock_without_a_surcharge_is_not_offered() -> None:
    with pytest.raises(NotOfferedError, match="Matte art"):
        calculate(PRINTING, PRINTING_PRICES, printing(stock="matte_art"))


# --- printing: custom paper sizes priced by area ---------------------------------------------------------


def test_custom_size_is_priced_by_area_per_side_with_half_up_rounding() -> None:
    # 0.35 m² x GH₵33.33/m² = GH₵11.6655 per side -> 1166.55 pesewas -> 1167.
    result = calculate(PRINTING, PRINTING_PRICES, printing("poster", "colour", pages=1, sides="single", quantity=Decimal(2)))
    (charge,) = result.charges
    assert charge.unit_price_pesewas == 1167
    assert result.total_pesewas == 2 * 1167
    assert result.area_mm2 == 350_000


def test_custom_size_stock_surcharge_by_area_per_sheet() -> None:
    result = calculate(
        PRINTING, PRINTING_PRICES, printing("poster", "black_white", "glossy_art", pages=2, sides="double")
    )
    # Side: 0.35 x 1000 = 350 per side, 2 sides; surcharge 0.35 x 500 = 175 per sheet, 1 sheet.
    assert kinds(result) == [("base", 700), ("paper_stock_surcharge", 175)]


def test_custom_size_without_area_rate_for_the_stock_is_not_offered() -> None:
    with pytest.raises(NotOfferedError):
        calculate(PRINTING, PRINTING_PRICES, printing("poster", "colour", "card"))


# --- printing: input checks ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        (printing(pages=None), "pages_required"),
        (printing(pages=0), "pages_required"),
        (printing(sides=None), "sides_required"),
        (printing(sides="triple"), "sides_required"),
        (printing(quantity=Decimal("1.5")), "invalid_quantity"),
        (printing(quantity=Decimal(0)), "invalid_quantity"),
        (printing(size="a5"), "unknown_choice"),  # archived
        (printing(size="letter"), "unknown_choice"),
        (printing(width_mm=1000, height_mm=1000), "size_not_used"),
        (PriceRequest(selections={"paper_size": "a4", "colour": "colour"}, pages=1, sides="single"), "choice_required"),
        (
            PriceRequest(
                selections={"paper_size": "a4", "colour": "colour", "paper_stock": "bond", "finish": "x"},
                pages=1,
                sides="single",
            ),
            "unknown_option",
        ),
    ],
)
def test_printing_input_errors(request_: PriceRequest, code: str) -> None:
    with pytest.raises(PricingInputError) as error:
        calculate(PRINTING, PRINTING_PRICES, request_)
    assert error.value.code == code


# --- per unit ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("complexity", "rate"), [("plain", 300), ("tables", 500), ("complex", 800)])
def test_typing_per_page_by_complexity(complexity: str, rate: int) -> None:
    result = calculate(TYPING, TYPING_PRICES, PriceRequest(selections={"complexity": complexity}, quantity=Decimal(10)))
    assert result.total_pesewas == 10 * rate


def test_scanning_per_page_without_options_or_discounts() -> None:
    result = calculate(SCANNING, SCANNING_PRICES, PriceRequest(quantity=Decimal(1000)))
    assert result.total_pesewas == 1000 * 50  # no batch discount (owner's decision)


def test_decimal_quantity_rounds_half_up() -> None:
    # 1.5 x 3.33 = 4.995 -> 5.00 (half-up)
    result = calculate(HOURLY, HOURLY_PRICES, PriceRequest(quantity=Decimal("1.5")))
    assert result.total_pesewas == 500
    assert calculate(HOURLY, HOURLY_PRICES, PriceRequest(quantity=Decimal("1.50"))).total_pesewas == 500


def test_decimal_quantity_limited_to_the_services_places() -> None:
    with pytest.raises(PricingInputError):
        calculate(HOURLY, HOURLY_PRICES, PriceRequest(quantity=Decimal("1.555")))
    with pytest.raises(PricingInputError):
        calculate(SCANNING, SCANNING_PRICES, PriceRequest(quantity=Decimal("1.5")))


def test_per_unit_refuses_printing_inputs() -> None:
    with pytest.raises(PricingInputError, match="printing"):
        calculate(SCANNING, SCANNING_PRICES, PriceRequest(quantity=Decimal(1), sides="double"))
    with pytest.raises(PricingInputError):
        calculate(SCANNING, SCANNING_PRICES, PriceRequest(quantity=Decimal(1), pages=4))


# --- tiers ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("pages", "rate"), [(1, 500), (50, 500), (51, 800), (100, 800), (101, 1200), (5000, 1200)])
def test_tier_boundaries_are_inclusive(pages: int, rate: int) -> None:
    result = calculate(BINDING, BINDING_PRICES, PriceRequest(selections={"method": "comb"}, pages=pages, quantity=Decimal(2)))
    assert result.total_pesewas == 2 * rate
    assert result.charges[0].unit == "document"


def test_page_count_outside_every_tier_is_not_offered() -> None:
    with pytest.raises(NotOfferedError, match="150 pages"):
        calculate(BINDING, BINDING_PRICES, PriceRequest(selections={"method": "spiral"}, pages=150))


def test_tiered_needs_pages() -> None:
    with pytest.raises(PricingInputError):
        calculate(BINDING, BINDING_PRICES, PriceRequest(selections={"method": "comb"}))


# --- area (banners) ---------------------------------------------------------------------------------------------------


def test_banner_area_is_width_times_height() -> None:
    result = calculate(BANNER, BANNER_PRICES, banner(2000, 1000))
    assert (result.area_mm2, result.billable_area_mm2) == (2_000_000, 2_000_000)
    assert result.total_pesewas == 5000  # 2 m² x GH₵25


def test_small_banner_is_charged_the_minimum_billable_area() -> None:
    result = calculate(BANNER, BANNER_PRICES, banner(500, 500))  # 0.25 m²
    assert (result.area_mm2, result.billable_area_mm2) == (250_000, 500_000)
    assert result.total_pesewas == 1250  # 0.5 m² x GH₵25


def test_area_rounding_half_up() -> None:
    # 1.234 m x 0.789 m = 0.973626 m² x 2500 = 2434.065 -> 2434
    assert calculate(BANNER, BANNER_PRICES, banner(1234, 789)).total_pesewas == 2434
    # 0.7 m x 1.0 m vinyl = 0.7 x 4000 = 2800 exactly
    assert calculate(BANNER, BANNER_PRICES, banner(700, 1000, "vinyl")).total_pesewas == 2800


def test_area_quantity_multiplies_rounded_piece_price() -> None:
    result = calculate(BANNER, BANNER_PRICES, banner(1234, 789, quantity=Decimal(3)))
    assert result.total_pesewas == 3 * 2434


def test_banner_extras() -> None:
    request = banner(
        2000,
        1000,
        addons=(
            AddonRequest("eyelets", Decimal(8)),
            AddonRequest("hemming", Decimal("6.5")),
            AddonRequest("design"),
        ),
    )
    result = calculate(BANNER, BANNER_PRICES, request)
    assert kinds(result) == [("base", 5000), ("addon", 400), ("addon", 1300), ("addon", 5000)]
    assert result.total_pesewas == 11700


@pytest.mark.parametrize(
    "addons",
    [
        (AddonRequest("eyelets", Decimal("2.5")),),
        (AddonRequest("hemming", Decimal("1.2345")),),
        (AddonRequest("design", Decimal(2)),),
        (AddonRequest("glitter"),),
        (AddonRequest("design"), AddonRequest("design")),
    ],
)
def test_bad_extras_are_refused(addons: tuple[AddonRequest, ...]) -> None:
    with pytest.raises(PricingInputError):
        calculate(BANNER, BANNER_PRICES, banner(1000, 1000, addons=addons))


def test_area_needs_both_dimensions() -> None:
    with pytest.raises(PricingInputError):
        calculate(BANNER, BANNER_PRICES, PriceRequest(selections={"material": "flex"}, width_mm=1000))


# --- packages --------------------------------------------------------------------------------------------------


def test_package_price_and_components() -> None:
    result = calculate(PACKAGES, PACKAGE_PRICES, PriceRequest(selections={"package": "thesis"}))
    assert result.total_pesewas == 150_000
    assert result.charges[0].includes == ("Proposal", "Chapters 1-5", "Final formatting")


# --- service minimum charge ----------------------------------------------------------------------------------


def test_minimum_charge_tops_up_the_service_total() -> None:
    prices = ServicePrices(rates=BANNER_PRICES.rates, minimum_area_mm2=500_000, minimum_charge_pesewas=3000)
    result = calculate(BANNER, prices, banner(500, 500))
    assert kinds(result) == [("base", 1250), ("minimum_charge", 1750)]
    assert result.total_pesewas == 3000


def test_minimum_charge_not_added_when_total_is_higher() -> None:
    prices = ServicePrices(rates=SCANNING_PRICES.rates, minimum_charge_pesewas=200)
    assert kinds(calculate(SCANNING, prices, PriceRequest(quantity=Decimal(10)))) == [("base", 500)]
    assert kinds(calculate(SCANNING, prices, PriceRequest(quantity=Decimal(2)))) == [("base", 100), ("minimum_charge", 100)]


def test_absurd_totals_are_refused() -> None:
    prices = ServicePrices(rates=(Rate.of("unit_rate", {}, 999_999_999),))
    with pytest.raises(PricingInputError, match="too large"):
        calculate(SCANNING, prices, PriceRequest(quantity=Decimal(100_000)))


# --- taxes (configurable, none enabled by default) --------------------------------------------------------------


def test_taxes_are_exclusive_not_compounded_and_rounded_half_up() -> None:
    taxes = compute_taxes(10_000, [("Tax A", 1500), ("Tax B", 250)])
    assert [(t.name, t.amount_pesewas) for t in taxes] == [("Tax A", 1500), ("Tax B", 250)]
    assert compute_taxes(1255, [("Tax", 1250)])[0].amount_pesewas == 157  # 156.875 -> 157
    assert compute_taxes(10_000, []) == []


# --- validation ------------------------------------------------------------------------------------------------------


def codes(problems: list[engine.Problem], level: str = "error") -> list[str]:
    return [p.code for p in problems if p.level == level]


@pytest.mark.parametrize(
    ("service", "prices"),
    [
        (PRINTING, PRINTING_PRICES),
        (TYPING, TYPING_PRICES),
        (SCANNING, SCANNING_PRICES),
        (BINDING, BINDING_PRICES),
        (BANNER, BANNER_PRICES),
        (PACKAGES, PACKAGE_PRICES),
    ],
)
def test_illustrative_price_lists_are_valid(service: ServiceDefinition, prices: ServicePrices) -> None:
    assert codes(validate(service, prices)) == []


def test_missing_combinations_are_warnings_not_errors() -> None:
    problems = validate(PRINTING, PRINTING_PRICES)
    (warning,) = [p for p in problems if p.level == "warning"]
    assert warning.code == "not_offered"
    assert "A2 Colour" in warning.message


def test_a_service_without_prices_cannot_be_published() -> None:
    assert codes(validate(TYPING, ServicePrices())) == ["no_prices"]


def with_rates(prices: ServicePrices, *extra: Rate, **terms: int) -> ServicePrices:
    return ServicePrices(rates=prices.rates + extra, **terms)


@pytest.mark.parametrize(
    "bad",
    [
        Rate.of("side_rate", {"paper_size": "poster", "colour": "colour"}, 100),  # custom size needs per-m² rate
        Rate.of("sheet_surcharge", {"paper_size": "a4", "paper_stock": "bond"}, 10),  # standard stock: no surcharge
        Rate.of("side_rate", {"paper_size": "a4"}, 10),  # missing colour
        Rate.of("side_rate", {"paper_size": "a4", "colour": "red"}, 10),  # unknown choice
        Rate.of("side_rate", {"paper_size": "a5", "colour": "colour"}, 10),  # archived choice
        Rate.of("unit_rate", {}, 10),  # not a printing component
        Rate.of("side_rate", {"paper_size": "a4", "colour": "colour"}, 10, tier_min=1),  # tiers only for tiered
        Rate.of("addon", {}, 10, addon_key="lamination"),  # unknown extra
    ],
)
def test_invalid_rates_are_errors(bad: Rate) -> None:
    assert "invalid_rate" in codes(validate(PRINTING, with_rates(PRINTING_PRICES, bad)))


def test_duplicate_rate_is_an_error() -> None:
    duplicate = Rate.of("side_rate", {"paper_size": "a4", "colour": "colour"}, 999)
    assert "duplicate_rate" in codes(validate(PRINTING, with_rates(PRINTING_PRICES, duplicate)))


def test_overlapping_tiers_are_an_error_and_gaps_a_warning() -> None:
    overlap = with_rates(BINDING_PRICES, Rate.of("tier_rate", {"method": "spiral"}, 900, tier_min=100, tier_max=200))
    assert "tiers_overlap" in codes(validate(BINDING, overlap))
    gap = with_rates(BINDING_PRICES, Rate.of("tier_rate", {"method": "spiral"}, 900, tier_min=150))
    problems = validate(BINDING, gap)
    assert codes(problems) == []
    assert "tier_gap" in codes(problems, "warning")


def test_extra_without_price_is_an_error() -> None:
    prices = ServicePrices(rates=BANNER_PRICES.rates[:3])  # eyelets priced; hemming and design not
    problems = [p for p in validate(BANNER, prices) if p.code == "addon_unpriced"]
    assert len(problems) == 2
    assert "Hemming" in problems[0].message and "Graphic design" in problems[1].message


def test_minimum_area_only_for_area_services() -> None:
    assert "minimum_area_not_used" in codes(validate(TYPING, with_rates(TYPING_PRICES, minimum_area_mm2=1)))


def test_option_without_choices_is_an_error() -> None:
    empty = ServiceDefinition(name="Lamination", method="per_unit", unit_label="sheet", options=(Option("pouch", "Pouch"),))
    assert "option_without_choices" in codes(validate(empty, ServicePrices(rates=(Rate.of("unit_rate", {}, 10),))))


def test_rate_keys_are_canonical() -> None:
    a = Rate.of("side_rate", {"paper_size": "a4", "colour": "colour"}, 1)
    b = Rate.of("side_rate", {"colour": "colour", "paper_size": "a4"}, 2)
    assert a.key == b.key == 'side_rate|{"colour":"colour","paper_size":"a4"}||'
