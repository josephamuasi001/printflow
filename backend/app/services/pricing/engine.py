"""The pricing calculation engine (Phase 6). Pure: no database, no I/O.

Everything here works on plain frozen dataclasses, so it can be tested on its
own with illustrative numbers. The services in catalogue.py and
price_lists.py load the real catalogue and price list and call this module;
the frontend never calculates prices (owner's safeguard).

Money is whole pesewas (int). Wherever a rate is multiplied by something
that is not a whole number (square metres, metres of hemming, hours), the
exact ``Decimal`` result is rounded half-up to the pesewa
(``money.round_pesewas``). Floats are never used.

Pricing methods and the rates (``component``) each one uses:

printing   (system options: paper_size, colour, paper_stock)
  side_rate                  {paper_size, colour}  per printed side
  sheet_surcharge            {paper_size, paper_stock}  per physical sheet,
                             only for non-standard stocks (bond: none)
  custom_side_rate_m2        {colour}  per m² of a custom paper size, per side
  custom_sheet_surcharge_m2  {paper_stock}  per m² of a custom size, per sheet
  Printed sides = pages x copies. Sheets = pages (single-sided) or
  pages / 2 rounded up (double-sided), x copies. So 5 pages double-sided are
  5 printed sides on 3 sheets, and double-sided costs twice a single side
  per sheet (owner's decisions).
  Some pages in colour (K1): ``colour_pages`` of the pages are charged at
  the colour side rate and the rest at the black-and-white side rate (the
  colour option's ``black_white`` choice); sheets are unchanged.
per_unit   unit_rate  {every option}  x quantity (may have decimals, e.g. hours)
tiered     tier_rate  {every option} + page range (tier_min..tier_max)
           per document x quantity (binding by method and page count)
area       area_rate_m2  {every option}  x billable m² per piece x quantity;
           billable area = max(width x height, the minimum billable area)
package    package_price  {every option (the package)}  x quantity
any        addon  (no options)  flat / per item / per metre extras

A service's minimum charge (per service, not per order) raises the line's
total to the minimum with a separate "minimum charge" entry.

A combination without a rate is simply not offered (for example A2 colour
until the owner prices it): calculating it raises ``NotOfferedError``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import product
from typing import Literal

from backend.app.models.service import (
    ADDON_FLAT,
    ADDON_PER_ITEM,
    ADDON_PER_METRE,
    AREA,
    COLOUR,
    PACKAGE,
    PAPER_SIZE,
    PAPER_STOCK,
    PER_UNIT,
    PRINTING,
    TIERED,
)
from backend.app.services.money import MAX_AMOUNT_PESEWAS, percentage_of, round_pesewas

# --- rate components --------------------------------------------------------------------
SIDE_RATE = "side_rate"
SHEET_SURCHARGE = "sheet_surcharge"
CUSTOM_SIDE_RATE_M2 = "custom_side_rate_m2"
CUSTOM_SHEET_SURCHARGE_M2 = "custom_sheet_surcharge_m2"
UNIT_RATE = "unit_rate"
TIER_RATE = "tier_rate"
AREA_RATE_M2 = "area_rate_m2"
PACKAGE_PRICE = "package_price"
ADDON = "addon"

BLACK_WHITE_CHOICE = "black_white"
COLOUR_CHOICE = "colour"

ALL_OPTIONS = "*"  # the selector must name every active option of the service

COMPONENTS: dict[str, dict[str, tuple[str, ...]]] = {
    PRINTING: {
        SIDE_RATE: (PAPER_SIZE, COLOUR),
        SHEET_SURCHARGE: (PAPER_SIZE, PAPER_STOCK),
        CUSTOM_SIDE_RATE_M2: (COLOUR,),
        CUSTOM_SHEET_SURCHARGE_M2: (PAPER_STOCK,),
        ADDON: (),
    },
    PER_UNIT: {UNIT_RATE: (ALL_OPTIONS,), ADDON: ()},
    TIERED: {TIER_RATE: (ALL_OPTIONS,), ADDON: ()},
    AREA: {AREA_RATE_M2: (ALL_OPTIONS,), ADDON: ()},
    PACKAGE: {PACKAGE_PRICE: (ALL_OPTIONS,), ADDON: ()},
}
# The components that make a service sellable at all.
BASE_COMPONENTS: dict[str, tuple[str, ...]] = {
    PRINTING: (SIDE_RATE, CUSTOM_SIDE_RATE_M2),
    PER_UNIT: (UNIT_RATE,),
    TIERED: (TIER_RATE,),
    AREA: (AREA_RATE_M2,),
    PACKAGE: (PACKAGE_PRICE,),
}

SINGLE = "single"
DOUBLE = "double"
SIDES = (SINGLE, DOUBLE)

MM2_PER_M2 = 1_000_000
MAX_PAGES = 100_000
MAX_QUANTITY = 100_000
MAX_ADDON_ITEMS = 100_000
MAX_ADDON_METRES = Decimal(10_000)
# GH₵1,000,000,000.00: refuses absurd totals long before SQLite's 64-bit limit.
MAX_TOTAL_PESEWAS = 100_000_000_000
# Missing-combination warnings: how many combinations to check and to name.
MAX_COMBINATIONS_CHECKED = 2_000
MAX_EXAMPLES = 5


# --- errors -------------------------------------------------------------------------------


class PricingInputError(ValueError):
    """The request cannot be priced as given (missing or unknown choice...)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class NotOfferedError(Exception):
    """No price is set for this combination in the price list."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# --- catalogue and price list (inputs) ------------------------------------------------------


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    archived: bool = False
    is_custom_size: bool = False
    width_mm: int | None = None
    height_mm: int | None = None
    is_standard: bool = False
    components: tuple[str, ...] = ()

    @property
    def area_mm2(self) -> int:
        if self.width_mm is None or self.height_mm is None:
            raise ValueError("not a custom size")
        return self.width_mm * self.height_mm


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    choices: tuple[Choice, ...] = ()
    archived: bool = False

    def choice(self, key: str) -> Choice | None:
        return next((choice for choice in self.choices if choice.key == key), None)

    @property
    def active_choices(self) -> tuple[Choice, ...]:
        return tuple(choice for choice in self.choices if not choice.archived)


@dataclass(frozen=True)
class Addon:
    key: str
    label: str
    basis: str
    archived: bool = False


@dataclass(frozen=True)
class ServiceDefinition:
    name: str
    method: str
    unit_label: str
    quantity_decimals: int = 0
    options: tuple[Option, ...] = ()
    addons: tuple[Addon, ...] = ()

    def option(self, key: str) -> Option | None:
        return next((option for option in self.options if option.key == key), None)

    def addon(self, key: str) -> Addon | None:
        return next((addon for addon in self.addons if addon.key == key), None)

    @property
    def active_options(self) -> tuple[Option, ...]:
        return tuple(option for option in self.options if not option.archived)

    @property
    def active_addons(self) -> tuple[Addon, ...]:
        return tuple(addon for addon in self.addons if not addon.archived)


Selector = tuple[tuple[str, str], ...]


def make_selector(values: Mapping[str, str]) -> Selector:
    return tuple(sorted(values.items()))


@dataclass(frozen=True)
class Rate:
    component: str
    selector: Selector
    amount_pesewas: int
    addon_key: str | None = None
    tier_min: int | None = None
    tier_max: int | None = None

    @staticmethod
    def of(
        component: str,
        selector: Mapping[str, str] | None,
        amount_pesewas: int,
        *,
        addon_key: str | None = None,
        tier_min: int | None = None,
        tier_max: int | None = None,
    ) -> Rate:
        return Rate(component, make_selector(selector or {}), amount_pesewas, addon_key, tier_min, tier_max)

    @property
    def key(self) -> str:
        return rate_key(self.component, self.selector, self.addon_key, self.tier_min)


@dataclass(frozen=True)
class ServicePrices:
    rates: tuple[Rate, ...] = ()
    minimum_charge_pesewas: int = 0
    minimum_area_mm2: int = 0


def selector_json(selector: Selector | Mapping[str, str]) -> str:
    """Canonical JSON text for a selector: sorted keys, no spaces."""
    return json.dumps(dict(selector), sort_keys=True, separators=(",", ":"))


def rate_key(component: str, selector: Selector, addon_key: str | None, tier_min: int | None) -> str:
    """One price per (component, selector, add-on, tier start) in a price list."""
    return "|".join((component, selector_json(selector), addon_key or "", "" if tier_min is None else str(tier_min)))


# --- requests and results --------------------------------------------------------------------


@dataclass(frozen=True)
class AddonRequest:
    key: str
    quantity: Decimal = Decimal(1)


@dataclass(frozen=True)
class PriceRequest:
    selections: Mapping[str, str] = field(default_factory=dict)
    quantity: Decimal = Decimal(1)
    pages: int | None = None
    sides: str | None = None
    width_mm: int | None = None
    height_mm: int | None = None
    addons: tuple[AddonRequest, ...] = ()
    # Printing only: how many of the pages are in colour (the rest black and
    # white). None: every page has the chosen colour.
    colour_pages: int | None = None


ChargeKind = Literal["base", "paper_stock_surcharge", "addon", "minimum_charge"]


@dataclass(frozen=True)
class Charge:
    kind: ChargeKind
    label: str
    quantity: Decimal
    unit: str
    unit_price_pesewas: int | None
    amount_pesewas: int
    includes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PriceResult:
    charges: tuple[Charge, ...]
    total_pesewas: int
    printed_sides: int | None = None
    sheets: int | None = None
    area_mm2: int | None = None
    billable_area_mm2: int | None = None


@dataclass(frozen=True)
class TaxAmount:
    name: str
    rate_basis_points: int
    amount_pesewas: int


# --- calculation ---------------------------------------------------------------------------


def _times(rate_pesewas: int, quantity: Decimal) -> int:
    return round_pesewas(Decimal(rate_pesewas) * quantity)


def _per_area(rate_per_m2: int, area_mm2: int) -> int:
    """Price of ``area_mm2`` at ``rate_per_m2``, rounded half-up to the pesewa."""
    return round_pesewas(Decimal(rate_per_m2) * Decimal(area_mm2) / MM2_PER_M2)


def _whole(quantity: Decimal, what: str, maximum: int) -> int:
    if quantity != quantity.to_integral_value() or not 1 <= quantity <= maximum:
        raise PricingInputError("invalid_quantity", f"The {what} must be a whole number from 1 to {maximum:,}.")
    return int(quantity)


def _selected(service: ServiceDefinition, request: PriceRequest, allow_archived: bool = False) -> dict[str, Choice]:
    """Check the selections: one active choice for every active option, nothing else.

    ``allow_archived`` is for correcting work that was already priced (owner's
    decision: a corrected line keeps its original price list): choices and
    options archived since then are still accepted.
    """
    active = {option.key: option for option in service.active_options}
    usable = {option.key: option for option in service.options} if allow_archived else active
    unknown = sorted(set(request.selections) - set(usable))
    if unknown:
        raise PricingInputError("unknown_option", f"{service.name} has no option called {unknown[0]!r}.")
    wanted = {**active, **{key: usable[key] for key in request.selections}}
    chosen: dict[str, Choice] = {}
    for key, option in wanted.items():
        choice_key = request.selections.get(key)
        if choice_key is None:
            raise PricingInputError("choice_required", f"Choose the {option.label.lower()}.")
        choice = option.choice(choice_key)
        if choice is None or (choice.archived and not allow_archived):
            raise PricingInputError("unknown_choice", f"That {option.label.lower()} is not available.")
        chosen[key] = choice
    return chosen


def _find(prices: ServicePrices, component: str, selector: Mapping[str, str], addon_key: str | None = None) -> Rate | None:
    wanted = make_selector(selector)
    for rate in prices.rates:
        if rate.component == component and rate.selector == wanted and rate.addon_key == addon_key:
            return rate
    return None


def _labels(chosen: Mapping[str, Choice], keys: Sequence[str]) -> str:
    return ", ".join(chosen[key].label for key in keys)


def _price_printing(
    service: ServiceDefinition,
    prices: ServicePrices,
    request: PriceRequest,
    chosen: dict[str, Choice],
    allow_archived: bool = False,
) -> tuple[list[Charge], dict[str, int]]:
    if request.pages is None or not 1 <= request.pages <= MAX_PAGES:
        raise PricingInputError("pages_required", f"Enter the number of pages (1 to {MAX_PAGES:,}).")
    if request.sides not in SIDES:
        raise PricingInputError("sides_required", "Choose single-sided or double-sided.")
    copies = _whole(request.quantity, "number of copies", MAX_QUANTITY)
    size, colour, stock = chosen[PAPER_SIZE], chosen[COLOUR], chosen[PAPER_STOCK]

    printed_sides = request.pages * copies
    sheets_per_copy = request.pages if request.sides == SINGLE else math.ceil(request.pages / 2)
    sheets = sheets_per_copy * copies
    facts = {"printed_sides": printed_sides, "sheets": sheets}

    if size.is_custom_size:
        facts["area_mm2"] = size.area_mm2

    def side_price(choice: Choice) -> int:
        if size.is_custom_size:
            rate = _find(prices, CUSTOM_SIDE_RATE_M2, {COLOUR: choice.key})
            price = None if rate is None else _per_area(rate.amount_pesewas, size.area_mm2)
        else:
            rate = _find(prices, SIDE_RATE, {PAPER_SIZE: size.key, COLOUR: choice.key})
            price = None if rate is None else rate.amount_pesewas
        if price is None:
            raise NotOfferedError(f"No price is set for {size.label} {choice.label.lower()} printing.")
        return price

    sides_label = "double-sided" if request.sides == DOUBLE else "single-sided"
    if request.colour_pages is None:
        price = side_price(colour)
        charges = [
            Charge(
                kind="base",
                label=f"{service.name}: {size.label}, {colour.label}, {sides_label}",
                quantity=Decimal(printed_sides),
                unit="side",
                unit_price_pesewas=price,
                amount_pesewas=price * printed_sides,
            )
        ]
    else:
        if colour.key != COLOUR_CHOICE:
            raise PricingInputError("colour_pages_not_used", "Colour pages apply only when colour is chosen.")
        if not 1 <= request.colour_pages < request.pages:
            raise PricingInputError(
                "invalid_colour_pages", "Some pages in colour needs at least one colour page and one black-and-white page."
            )
        option = service.option(COLOUR)
        black_white = option.choice(BLACK_WHITE_CHOICE) if option else None
        if black_white is None or (black_white.archived and not allow_archived):
            raise NotOfferedError(f"{service.name} has no black and white choice, so pages cannot be mixed.")
        colour_sides = request.colour_pages * copies
        plain_sides = printed_sides - colour_sides
        colour_price, plain_price = side_price(colour), side_price(black_white)
        charges = [
            Charge(
                kind="base",
                label=f"{service.name}: {size.label}, {colour.label} pages, {sides_label}",
                quantity=Decimal(colour_sides),
                unit="side",
                unit_price_pesewas=colour_price,
                amount_pesewas=colour_price * colour_sides,
            ),
            Charge(
                kind="base",
                label=f"{service.name}: {size.label}, {black_white.label} pages, {sides_label}",
                quantity=Decimal(plain_sides),
                unit="side",
                unit_price_pesewas=plain_price,
                amount_pesewas=plain_price * plain_sides,
            ),
        ]

    if not stock.is_standard:
        if size.is_custom_size:
            surcharge = _find(prices, CUSTOM_SHEET_SURCHARGE_M2, {PAPER_STOCK: stock.key})
            sheet_price = None if surcharge is None else _per_area(surcharge.amount_pesewas, size.area_mm2)
        else:
            surcharge = _find(prices, SHEET_SURCHARGE, {PAPER_SIZE: size.key, PAPER_STOCK: stock.key})
            sheet_price = None if surcharge is None else surcharge.amount_pesewas
        if sheet_price is None:
            raise NotOfferedError(f"No price is set for {stock.label} paper in {size.label}.")
        charges.append(
            Charge(
                kind="paper_stock_surcharge",
                label=f"{stock.label} paper ({size.label})",
                quantity=Decimal(sheets),
                unit="sheet",
                unit_price_pesewas=sheet_price,
                amount_pesewas=sheet_price * sheets,
            )
        )
    return charges, facts


def _option_keys(service: ServiceDefinition) -> list[str]:
    return [option.key for option in service.active_options]


def _base_label(service: ServiceDefinition, chosen: Mapping[str, Choice]) -> str:
    keys = [option.key for option in service.options if option.key in chosen]
    return f"{service.name}: {_labels(chosen, keys)}" if keys else service.name


def _price_other(
    service: ServiceDefinition, prices: ServicePrices, request: PriceRequest, chosen: dict[str, Choice]
) -> tuple[list[Charge], dict[str, int]]:
    selector = {key: choice.key for key, choice in chosen.items()}
    label = _base_label(service, chosen)
    facts: dict[str, int] = {}
    includes: tuple[str, ...] = ()

    if service.method == PER_UNIT:
        quantity = request.quantity
        exponent = quantity.normalize().as_tuple().exponent
        places = max(-exponent, 0) if isinstance(exponent, int) else 99
        if not 0 < quantity <= MAX_QUANTITY or places > service.quantity_decimals:
            raise PricingInputError(
                "invalid_quantity",
                f"The quantity must be more than 0, at most {MAX_QUANTITY:,}, "
                f"with at most {service.quantity_decimals} decimal places.",
            )
        rate = _find(prices, UNIT_RATE, selector)
        if rate is None:
            raise NotOfferedError(f"No price is set for {label}.")
        return [
            Charge("base", label, quantity, service.unit_label, rate.amount_pesewas, _times(rate.amount_pesewas, quantity))
        ], facts

    count = _whole(request.quantity, "quantity", MAX_QUANTITY)

    if service.method == TIERED:
        if request.pages is None or not 1 <= request.pages <= MAX_PAGES:
            raise PricingInputError("pages_required", f"Enter the number of pages (1 to {MAX_PAGES:,}).")
        wanted = make_selector(selector)
        rate = next(
            (
                r
                for r in prices.rates
                if r.component == TIER_RATE
                and r.selector == wanted
                and r.tier_min is not None
                and r.tier_min <= request.pages
                and (r.tier_max is None or request.pages <= r.tier_max)
            ),
            None,
        )
        if rate is None:
            raise NotOfferedError(f"No price is set for {label} with {request.pages} pages.")
        label = f"{label} ({request.pages} pages)"
        unit_price = rate.amount_pesewas
    elif service.method == AREA:
        if request.width_mm is None or request.height_mm is None:
            raise PricingInputError("size_required", "Enter the width and the height.")
        area = request.width_mm * request.height_mm
        billable = max(area, prices.minimum_area_mm2)
        facts = {"area_mm2": area, "billable_area_mm2": billable}
        rate = _find(prices, AREA_RATE_M2, selector)
        if rate is None:
            raise NotOfferedError(f"No price is set for {label}.")
        unit_price = _per_area(rate.amount_pesewas, billable)
        label = f"{label} ({_metres(request.width_mm)} m x {_metres(request.height_mm)} m)"
    elif service.method == PACKAGE:
        rate = _find(prices, PACKAGE_PRICE, selector)
        if rate is None:
            raise NotOfferedError(f"No price is set for {label}.")
        unit_price = rate.amount_pesewas
        includes = tuple(component for choice in chosen.values() for component in choice.components)
    else:  # pragma: no cover - the database CHECK allows only the known methods
        raise PricingInputError("unknown_method", f"Unknown pricing method {service.method!r}.")

    return [
        Charge("base", label, Decimal(count), service.unit_label, unit_price, unit_price * count, includes)
    ], facts


def _metres(millimetres: int) -> str:
    return format(Decimal(millimetres) / 1000, "f").rstrip("0").rstrip(".") if millimetres % 1000 else str(millimetres // 1000)


def _price_addons(
    service: ServiceDefinition, prices: ServicePrices, request: PriceRequest, allow_archived: bool = False
) -> list[Charge]:
    charges: list[Charge] = []
    seen: set[str] = set()
    for wanted in request.addons:
        if wanted.key in seen:
            raise PricingInputError("duplicate_addon", "Each extra can be added only once.")
        seen.add(wanted.key)
        addon = service.addon(wanted.key)
        if addon is None or (addon.archived and not allow_archived):
            raise PricingInputError("unknown_addon", "That extra is not available for this service.")
        rate = _find(prices, ADDON, {}, addon_key=addon.key)
        if rate is None:
            raise NotOfferedError(f"No price is set for {addon.label}.")
        quantity = wanted.quantity
        if addon.basis == ADDON_FLAT:
            if quantity != 1:
                raise PricingInputError("invalid_addon_quantity", f"{addon.label} is a single fixed charge.")
            charges.append(Charge("addon", addon.label, quantity, "fee", rate.amount_pesewas, rate.amount_pesewas))
        elif addon.basis == ADDON_PER_ITEM:
            count = _whole(quantity, f"number of {addon.label.lower()}", MAX_ADDON_ITEMS)
            charges.append(
                Charge("addon", addon.label, quantity, "item", rate.amount_pesewas, rate.amount_pesewas * count)
            )
        elif addon.basis == ADDON_PER_METRE:
            exponent = quantity.normalize().as_tuple().exponent
            if not isinstance(exponent, int) or exponent < -3 or not 0 < quantity <= MAX_ADDON_METRES:
                raise PricingInputError(
                    "invalid_addon_quantity",
                    f"Enter the metres of {addon.label.lower()} (more than 0, at most 3 decimal places).",
                )
            charges.append(
                Charge("addon", addon.label, quantity, "metre", rate.amount_pesewas, _times(rate.amount_pesewas, quantity))
            )
        else:  # pragma: no cover - CHECK constraint
            raise PricingInputError("unknown_addon", "Unknown kind of extra.")
    return charges


def calculate(
    service: ServiceDefinition, prices: ServicePrices, request: PriceRequest, *, allow_archived: bool = False
) -> PriceResult:
    """Price one piece of work. Raises PricingInputError or NotOfferedError.

    ``allow_archived=True`` only when correcting work already priced with an
    older price list (choices and extras archived since stay usable).
    """
    chosen = _selected(service, request, allow_archived)
    # Refuse inputs the method does not use, rather than silently ignoring them.
    if service.method != AREA and (request.width_mm is not None or request.height_mm is not None):
        raise PricingInputError(
            "size_not_used", f"{service.name} is not priced by a typed size (custom paper sizes are set up in advance)."
        )
    if service.method == PRINTING:
        charges, facts = _price_printing(service, prices, request, chosen, allow_archived)
    else:
        if request.colour_pages is not None:
            raise PricingInputError("colour_pages_not_used", "Colour pages apply to printing only.")
        if request.sides is not None:
            raise PricingInputError("sides_not_used", "Single- or double-sided applies to printing only.")
        if service.method != TIERED and request.pages is not None:
            raise PricingInputError("pages_not_used", f"{service.name} is not priced by page count.")
        charges, facts = _price_other(service, prices, request, chosen)
    charges.extend(_price_addons(service, prices, request, allow_archived))

    subtotal = sum(charge.amount_pesewas for charge in charges)
    if prices.minimum_charge_pesewas > subtotal:
        topup = prices.minimum_charge_pesewas - subtotal
        charges.append(Charge("minimum_charge", f"Minimum charge for {service.name}", Decimal(1), "fee", None, topup))
        subtotal = prices.minimum_charge_pesewas
    if subtotal > MAX_TOTAL_PESEWAS:
        raise PricingInputError("total_too_large", "This total is too large. Check the quantities.")
    return PriceResult(charges=tuple(charges), total_pesewas=subtotal, **facts)


def compute_taxes(subtotal_pesewas: int, taxes: Sequence[tuple[str, int]]) -> list[TaxAmount]:
    """Taxes added on top of a subtotal: each is a percentage of the SAME
    subtotal (not compounded), rounded half-up to the pesewa.

    No taxes are enabled by default (owner's decision: VAT, NHIL and GETFund
    are not assumed); this exists so the owner can configure them later.
    """
    return [TaxAmount(name, bp, percentage_of(subtotal_pesewas, bp)) for name, bp in taxes]


# --- validation of a price list for one service ---------------------------------------------


@dataclass(frozen=True)
class Problem:
    level: Literal["error", "warning"]
    code: str
    message: str


def rate_problems(service: ServiceDefinition, rate: Rate) -> list[str]:
    """What is wrong with one rate (structure only), as messages."""
    allowed = COMPONENTS[service.method]
    if rate.component not in allowed:
        return [f"{rate.component!r} is not a kind of price used by {service.name}."]
    if not 0 <= rate.amount_pesewas <= MAX_AMOUNT_PESEWAS:
        return ["A price must be between 0.00 and 9,999,999.99."]
    problems: list[str] = []
    selector = dict(rate.selector)

    if rate.component == ADDON:
        addon = service.addon(rate.addon_key or "")
        if rate.addon_key is None or addon is None:
            problems.append("A price for an extra must name one of the service's extras.")
        elif addon.archived:
            problems.append(f"The extra {addon.label} is archived.")
        if selector:
            problems.append("A price for an extra cannot depend on other choices.")
    elif rate.addon_key is not None:
        problems.append("Only prices for extras may name an extra.")

    if rate.component == TIER_RATE:
        if rate.tier_min is None:
            problems.append("A page-count price needs the first page count of its range.")
    elif rate.tier_min is not None or rate.tier_max is not None:
        problems.append("Only binding-style (tiered) prices have page ranges.")
    if rate.tier_min is not None and rate.tier_min < 1:
        problems.append("A page range must start at 1 or more.")
    if rate.tier_max is not None and (rate.tier_min is None or rate.tier_max < rate.tier_min):
        problems.append("A page range must end at or after its start.")

    if rate.component != ADDON:
        expected = allowed[rate.component]
        keys = tuple(_option_keys(service)) if expected == (ALL_OPTIONS,) else expected
        if set(selector) != set(keys):
            names = ", ".join(sorted(keys)) or "no options"
            problems.append(f"This price must name exactly: {names}.")
            return problems
        for option_key, choice_key in selector.items():
            option = service.option(option_key)
            choice = option.choice(choice_key) if option is not None else None
            if option is None or choice is None:
                problems.append(f"Unknown choice {choice_key!r} for {option_key!r}.")
                continue
            if option.archived or choice.archived:
                problems.append(f"{option.label} {choice.label} is archived.")
            if service.method == PRINTING:
                custom_component = rate.component in (CUSTOM_SIDE_RATE_M2, CUSTOM_SHEET_SURCHARGE_M2)
                if option_key == PAPER_SIZE and choice.is_custom_size and not custom_component:
                    problems.append(f"{choice.label} is a custom size: price it per square metre.")
                if option_key == PAPER_STOCK and choice.is_standard:
                    problems.append(f"{choice.label} is the standard paper and has no surcharge.")
    return problems


def _describe(service: ServiceDefinition, selector: Mapping[str, str]) -> str:
    parts = []
    for key, value in selector.items():
        option = service.option(key)
        choice = option.choice(value) if option else None
        parts.append(choice.label if choice else value)
    return " ".join(parts) or service.name


def _combinations(service: ServiceDefinition, keys: Sequence[str], skip: object = None) -> list[dict[str, str]]:
    pools = []
    for key in keys:
        option = service.option(key)
        choices = [c for c in option.active_choices] if option else []
        if skip is not None:
            choices = [c for c in choices if not skip(key, c)]  # type: ignore[operator]
        pools.append([(key, c.key) for c in choices])
    total = math.prod(len(pool) for pool in pools)
    if total > MAX_COMBINATIONS_CHECKED:
        return []
    return [dict(combo) for combo in product(*pools)]


def validate(service: ServiceDefinition, prices: ServicePrices) -> list[Problem]:
    """Problems with a service's prices: errors block publishing, warnings
    only inform (a combination without a price is simply not offered)."""
    errors: list[Problem] = []
    warnings: list[Problem] = []

    def error(code: str, message: str) -> None:
        errors.append(Problem("error", code, f"{service.name}: {message}"))

    for option in service.active_options:
        if not option.active_choices:
            error("option_without_choices", f"{option.label} has no choices.")

    seen: set[str] = set()
    for rate in prices.rates:
        for message in rate_problems(service, rate):
            error("invalid_rate", message)
        if rate.key in seen:
            error("duplicate_rate", f"{_describe(service, dict(rate.selector))} has two prices.")
        seen.add(rate.key)

    if prices.minimum_area_mm2 and service.method != AREA:
        error("minimum_area_not_used", "only size-priced services have a minimum billable area.")
    if not 0 <= prices.minimum_charge_pesewas <= MAX_AMOUNT_PESEWAS:
        error("invalid_minimum_charge", "the minimum charge is out of range.")

    base = [rate for rate in prices.rates if rate.component in BASE_COMPONENTS[service.method]]
    if not base:
        error("no_prices", "has no prices yet. Enter its prices, or archive the service.")

    priced_addons = {rate.addon_key for rate in prices.rates if rate.component == ADDON}
    for addon in service.active_addons:
        if addon.key not in priced_addons:
            error("addon_unpriced", f"the extra {addon.label} has no price.")

    if service.method == TIERED:
        by_selector: dict[Selector, list[Rate]] = {}
        for rate in base:
            if rate.tier_min is not None:
                by_selector.setdefault(rate.selector, []).append(rate)
        for selector, tiers in by_selector.items():
            tiers.sort(key=lambda r: r.tier_min or 0)
            name = _describe(service, dict(selector))
            for before, after in zip(tiers, tiers[1:]):
                if before.tier_max is None or (after.tier_min or 0) <= before.tier_max:
                    error("tiers_overlap", f"the page ranges of {name} overlap.")
                elif (after.tier_min or 0) > before.tier_max + 1:
                    warnings.append(
                        Problem(
                            "warning",
                            "tier_gap",
                            f"{service.name}: {name} has no price for "
                            f"{before.tier_max + 1}-{(after.tier_min or 0) - 1} pages.",
                        )
                    )
            if tiers[0].tier_min and tiers[0].tier_min > 1:
                warnings.append(
                    Problem("warning", "tier_gap", f"{service.name}: {name} has no price below {tiers[0].tier_min} pages.")
                )

    if not errors:
        warnings.extend(_missing_combinations(service, prices))
    return errors + warnings


def _missing_combinations(service: ServiceDefinition, prices: ServicePrices) -> list[Problem]:
    priced = {(rate.component, rate.selector) for rate in prices.rates}
    missing: list[str] = []

    def check(component: str, keys: Sequence[str], skip: object = None) -> None:
        for combo in _combinations(service, keys, skip):
            if (component, make_selector(combo)) not in priced:
                missing.append(_describe(service, combo))

    if service.method == PRINTING:
        size = service.option(PAPER_SIZE)
        sizes = size.active_choices if size else ()
        has_custom = any(choice.is_custom_size for choice in sizes)
        check(SIDE_RATE, (PAPER_SIZE, COLOUR), lambda key, c: key == PAPER_SIZE and c.is_custom_size)
        check(
            SHEET_SURCHARGE,
            (PAPER_SIZE, PAPER_STOCK),
            lambda key, c: (key == PAPER_SIZE and c.is_custom_size) or (key == PAPER_STOCK and c.is_standard),
        )
        if has_custom:
            check(CUSTOM_SIDE_RATE_M2, (COLOUR,))
            check(CUSTOM_SHEET_SURCHARGE_M2, (PAPER_STOCK,), lambda key, c: c.is_standard)
    else:
        component = BASE_COMPONENTS[service.method][0]
        if service.method == TIERED:
            priced = {(rate.component, rate.selector) for rate in prices.rates if rate.tier_min is not None}
        check(component, _option_keys(service))

    if not missing:
        return []
    examples = "; ".join(missing[:MAX_EXAMPLES]) + ("..." if len(missing) > MAX_EXAMPLES else "")
    count = len(missing)
    noun = "combination has" if count == 1 else "combinations have"
    return [
        Problem(
            "warning",
            "not_offered",
            f"{service.name}: {count} {noun} no price and cannot be sold: {examples}.",
        )
    ]
