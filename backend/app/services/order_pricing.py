"""Prices on orders (Phase 6, Milestone 2): line pricing and order totals.

Everything here runs INSIDE the caller's order transaction (BEGIN
IMMEDIATE), so a line, its price and the order's totals always change
together or not at all.

Owner's decisions:

- New work uses the latest published price list. A correction to a priced
  line (copies, pages, choices on the same service) keeps the line's ORIGINAL
  price list, even if prices changed since; choosing another service is new
  work and uses the latest list.
- A line may stay unpriced (orders from before Phase 6, or before prices
  are published). The order's totals are then empty: they are filled in
  only when every active line is priced.
- Each priced line stores a snapshot of its inputs and of the calculated
  breakdown, so later catalogue or price changes never alter it.
- Order totals: subtotal = sum of active lines; adjustments = surcharges
  minus discounts (percentage discounts are a share of the subtotal, not
  compounded); taxes (none by default) on subtotal + adjustments, using the
  taxes of the newest price list among the order's lines;
  total = subtotal + adjustments + tax, never below zero.

Order history (order_events) never receives amounts: operators can read the
history but must not see prices (owner's decision).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db import clock
from backend.app.models.order import Order
from backend.app.models.order_adjustment import AMOUNT_DISCOUNT, PERCENT_DISCOUNT, SURCHARGE, OrderAdjustment
from backend.app.models.order_line import OrderLine
from backend.app.models.price_list import PUBLISHED, PriceListServiceTerms, PriceListTax, PriceListVersion, PriceRate
from backend.app.models.service import COLOUR, PER_UNIT, PRINTING, Service
from backend.app.services import money, page_sets
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import NotFoundError, PricingRuleError, definition, load_service
from backend.app.services.pricing.price_lists import to_engine_rate

BREAKDOWN_SCHEMA = 1


class TotalBelowZeroError(Exception):
    """The change would make the order's total negative."""


@dataclass(frozen=True)
class LinePricingInput:
    """What staff chose for a line. ``quantity`` is for per-unit services only
    (pages scanned or typed, sheets laminated...); every other method uses the
    line's copies (copies of a print job, documents bound, banners, packages)."""

    service_id: uuid.UUID
    selections: dict[str, str] = field(default_factory=dict)
    pages: int | None = None
    sides: str | None = None
    width_mm: int | None = None
    height_mm: int | None = None
    quantity: Decimal | None = None
    addons: tuple[engine.AddonRequest, ...] = ()
    # K1 some pages in colour: the colour pages in canonical form ("1,3,7-9"),
    # with selections[colour] = "colour"; the other pages are black and white.
    colour_pages: str | None = None
    # O1 page orientation: "portrait" or "landscape"; None is Automatic (each
    # page as the file has it). Printing only, and free: it never changes the
    # price.
    orientation: str | None = None

    @property
    def colour_page_numbers(self) -> tuple[int, ...] | None:
        return None if self.colour_pages is None else page_sets.parse(self.colour_pages)


@dataclass(frozen=True)
class PricedLine:
    service: Service
    version: PriceListVersion
    inputs_json: str
    breakdown_json: str
    subtotal_pesewas: int
    colour_mode: str | None


# --- snapshots ------------------------------------------------------------------------------


def inputs_to_json(inputs: LinePricingInput) -> str:
    # colour_pages is written only when set, so snapshots saved before K1
    # read and write back exactly as they were.
    # orientation (O1) likewise.
    extra: dict[str, str] = {}
    if inputs.colour_pages is not None:
        extra["colour_pages"] = inputs.colour_pages
    if inputs.orientation is not None:
        extra["orientation"] = inputs.orientation
    return json.dumps(
        {
            **extra,
            "service_id": str(inputs.service_id),
            "selections": dict(sorted(inputs.selections.items())),
            "pages": inputs.pages,
            "sides": inputs.sides,
            "width_mm": inputs.width_mm,
            "height_mm": inputs.height_mm,
            "quantity": None if inputs.quantity is None else str(inputs.quantity),
            "addons": [{"key": a.key, "quantity": str(a.quantity)} for a in inputs.addons],
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def inputs_from_json(text: str) -> LinePricingInput:
    data = json.loads(text)
    return LinePricingInput(
        service_id=uuid.UUID(data["service_id"]),
        selections=dict(data["selections"]),
        pages=data["pages"],
        sides=data["sides"],
        width_mm=data["width_mm"],
        height_mm=data["height_mm"],
        quantity=None if data["quantity"] is None else Decimal(data["quantity"]),
        addons=tuple(engine.AddonRequest(a["key"], Decimal(a["quantity"])) for a in data["addons"]),
        colour_pages=data.get("colour_pages"),
        orientation=data.get("orientation"),
    )


def _breakdown_json(service: Service, version: PriceListVersion, result: engine.PriceResult) -> str:
    return json.dumps(
        {
            "schema": BREAKDOWN_SCHEMA,
            "service_name": service.name,
            "pricing_method": service.pricing_method,
            "price_list_version_no": version.version_no,
            "charges": [
                {
                    "kind": c.kind,
                    "label": c.label,
                    "quantity": format(c.quantity, "f"),
                    "unit": c.unit,
                    "unit_price_pesewas": c.unit_price_pesewas,
                    "amount_pesewas": c.amount_pesewas,
                    "includes": list(c.includes),
                }
                for c in result.charges
            ],
            "printed_sides": result.printed_sides,
            "sheets": result.sheets,
            "area_mm2": result.area_mm2,
            "billable_area_mm2": result.billable_area_mm2,
            "total_pesewas": result.total_pesewas,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def breakdown_of(line: OrderLine) -> dict[str, Any] | None:
    return json.loads(line.price_breakdown) if line.price_breakdown else None


# --- pricing one line ---------------------------------------------------------------------------


def current_version(session: Session) -> PriceListVersion:
    version = session.scalar(
        select(PriceListVersion)
        .where(PriceListVersion.status == PUBLISHED)
        .order_by(PriceListVersion.version_no.desc())
        .limit(1)
    )
    if version is None:
        raise NotFoundError("current")
    return version


def price_line(
    session: Session,
    inputs: LinePricingInput,
    copies: int,
    *,
    version: PriceListVersion,
    correction: bool,
) -> PricedLine:
    """Calculate one line with ``version``. ``correction=True`` (same service,
    original price list) also accepts a service, choices or extras archived
    since the line was first priced."""
    try:
        rows = load_service(session, inputs.service_id)
    except NotFoundError:
        raise PricingRuleError("unknown_service", "That service does not exist.") from None
    service = rows.service
    if service.is_archived and not correction:
        raise PricingRuleError("service_archived", "This service is archived and cannot be priced.", status=409)
    terms = session.get(PriceListServiceTerms, (version.id, service.id))
    if terms is None:
        raise PricingRuleError(
            "service_not_priced", f"{service.name} has no prices in price list {version.version_no}.", status=409
        )
    rates = list(
        session.scalars(select(PriceRate).where(PriceRate.version_id == version.id, PriceRate.service_id == service.id))
    )
    if service.pricing_method == PER_UNIT:
        if inputs.quantity is None:
            raise PricingRuleError("quantity_required", f"Enter the quantity ({service.unit_label}s).")
        if copies != 1:
            raise PricingRuleError(
                "copies_not_used", f"For {service.name}, enter the total quantity and leave copies at 1."
            )
        quantity = inputs.quantity
    else:
        if inputs.quantity is not None:
            raise PricingRuleError("quantity_not_used", f"For {service.name}, use the number of copies.")
        quantity = Decimal(copies)
    colour_count = _colour_page_count(service, inputs)
    _check_orientation(service, inputs)
    if inputs.colour_pages is not None:
        # Always saved in the same form, whatever was typed.
        inputs = replace(inputs, colour_pages=page_sets.normalise(inputs.colour_pages))
    prices = engine.ServicePrices(
        rates=tuple(to_engine_rate(rate) for rate in rates),
        minimum_charge_pesewas=terms.minimum_charge_pesewas,
        minimum_area_mm2=terms.minimum_area_mm2,
    )
    request = engine.PriceRequest(
        selections=inputs.selections,
        quantity=quantity,
        pages=inputs.pages,
        sides=inputs.sides,
        width_mm=inputs.width_mm,
        height_mm=inputs.height_mm,
        addons=inputs.addons,
        colour_pages=colour_count,
    )
    result = engine.calculate(definition(rows), prices, request, allow_archived=correction)
    colour = inputs.selections.get(COLOUR) if service.pricing_method == PRINTING else None
    return PricedLine(
        service=service,
        version=version,
        inputs_json=inputs_to_json(inputs),
        breakdown_json=_breakdown_json(service, version, result),
        subtotal_pesewas=result.total_pesewas,
        colour_mode=colour,
    )


ORIENTATIONS = ("portrait", "landscape")


def _check_orientation(service: Service, inputs: LinePricingInput) -> None:
    """Portrait or Landscape (O1) is a printing choice; it costs nothing."""
    if inputs.orientation is None:
        return
    if inputs.orientation not in ORIENTATIONS:
        raise PricingRuleError("invalid_orientation", "Orientation must be Automatic, Portrait or Landscape.")
    if service.pricing_method != PRINTING:
        raise PricingRuleError("orientation_not_used", f"{service.name} is not printing: it has no page orientation.")


def _colour_page_count(service: Service, inputs: LinePricingInput) -> int | None:
    """Check "some pages in colour" against the line's pages. Raises
    PricingRuleError (422) with a message for people."""
    if inputs.colour_pages is None:
        return None
    if service.pricing_method != PRINTING:
        raise PricingRuleError("colour_pages_not_used", f"{service.name} is not printing: it has no colour pages.")
    if inputs.selections.get(COLOUR) != engine.COLOUR_CHOICE:
        raise PricingRuleError("colour_pages_not_used", "Colour pages apply only when colour is chosen.")
    if inputs.pages is None:
        raise PricingRuleError("pages_required", "Enter the number of pages first.")
    try:
        pages = page_sets.parse(inputs.colour_pages)
        page_sets.check_against(pages, inputs.pages)
    except page_sets.PageSetError as error:
        raise PricingRuleError(error.code, error.message) from None
    return len(pages)


def apply_price(line: OrderLine, priced: PricedLine) -> None:
    line.service_id = priced.service.id
    line.price_list_version_id = priced.version.id
    line.pricing_inputs = priced.inputs_json
    line.price_breakdown = priced.breakdown_json
    line.subtotal_pesewas = priced.subtotal_pesewas
    line.priced_at = clock.utc_now()


def reprice_correction(session: Session, line: OrderLine, inputs: LinePricingInput, copies: int) -> PricedLine:
    """Correction of a priced line: same service, ORIGINAL price list."""
    assert line.price_list_version_id is not None
    version = session.get(PriceListVersion, line.price_list_version_id)
    assert version is not None
    return price_line(session, inputs, copies, version=version, correction=True)


# --- order totals --------------------------------------------------------------------------------


def active_adjustments(session: Session, order_id: uuid.UUID) -> list[OrderAdjustment]:
    return list(
        session.scalars(
            select(OrderAdjustment)
            .where(OrderAdjustment.order_id == order_id, OrderAdjustment.voided_at.is_(None))
            .order_by(OrderAdjustment.created_at, OrderAdjustment.id)
        )
    )


def adjustment_amount(adjustment: OrderAdjustment, subtotal: int) -> int:
    """Signed effect on the order: discounts negative, surcharges positive."""
    if adjustment.kind == PERCENT_DISCOUNT:
        assert adjustment.basis_points is not None
        return -money.percentage_of(subtotal, adjustment.basis_points)
    assert adjustment.amount_pesewas is not None
    if adjustment.kind == AMOUNT_DISCOUNT:
        return -adjustment.amount_pesewas
    if adjustment.kind == SURCHARGE:
        return adjustment.amount_pesewas
    raise ValueError(f"unknown adjustment kind {adjustment.kind!r}")  # pragma: no cover - CHECK constraint


def version_taxes(session: Session, version: PriceListVersion) -> list[PriceListTax]:
    """The taxes stored on a price list, in order. PrintFlow keeps taxes
    off (Phase 6): publishing refuses a draft with taxes, and the customer
    portal refuses a published list that has any (e.g. one published before
    that check existed). Order totals still apply what a list holds."""
    return list(
        session.scalars(
            select(PriceListTax).where(PriceListTax.version_id == version.id).order_by(PriceListTax.sort_order, PriceListTax.name)
        )
    )


def refresh_totals(session: Session, order: Order) -> None:
    """Recalculate the order's totals from its active lines and adjustments.
    Raises TotalBelowZeroError instead of saving a negative total."""
    session.flush()
    lines = list(session.scalars(select(OrderLine).where(OrderLine.order_id == order.id, OrderLine.removed_at.is_(None))))
    if not lines or any(not line.is_priced for line in lines):
        order.subtotal_pesewas = order.adjustments_pesewas = order.tax_pesewas = order.total_pesewas = None
        order.tax_breakdown = None
        return
    subtotal = sum(line.subtotal_pesewas or 0 for line in lines)
    adjustments = sum(adjustment_amount(a, subtotal) for a in active_adjustments(session, order.id))
    base = subtotal + adjustments
    if base < 0:
        raise TotalBelowZeroError()
    # Taxes of the newest price list used by the order (none by default).
    versions = [session.get(PriceListVersion, line.price_list_version_id) for line in lines]
    newest = max((v for v in versions if v is not None), key=lambda v: v.version_no or 0)
    tax_rows = version_taxes(session, newest)
    taxes = engine.compute_taxes(base, [(t.name, t.rate_basis_points) for t in tax_rows])
    order.subtotal_pesewas = subtotal
    order.adjustments_pesewas = adjustments
    order.tax_pesewas = sum(t.amount_pesewas for t in taxes)
    order.total_pesewas = base + order.tax_pesewas
    order.tax_breakdown = (
        json.dumps(
            [{"name": t.name, "rate_basis_points": t.rate_basis_points, "amount_pesewas": t.amount_pesewas} for t in taxes],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if taxes
        else None
    )


def discounts_total(session: Session, order: Order) -> int:
    """All active discounts on the order, as a positive number of pesewas."""
    subtotal = order.subtotal_pesewas or 0
    return -sum(
        adjustment_amount(a, subtotal) for a in active_adjustments(session, order.id) if a.kind != SURCHARGE
    )
