"""What a customer can order from the portal (Phase 12, owner's decisions).

The portal offers one thing: printing on A4 standard paper, with four
choices per uploaded file:

- colour       black and white, or colour (the service's colour choices),
               or some pages in colour (K2: colour chosen plus a page list
               such as "1, 3, 7-9"; offered when the service has both the
               black_white and colour choices)
- sides        single-sided or double-sided
- copies       1 to 10,000
- lamination   yes or no: one flat-fee extra, charged ONCE per file whatever
               its pages or copies (owner's decision: GHS 5.00 for now, set
               in the price list, never here)

The Owner/Admin chooses which printing service and which of its extras the
portal uses (portal settings). The backend builds the pricing inputs from
those choices; the customer never sends a service, a paper size or a price.
Every amount comes from the pricing engine and the current published price
list, exactly as for desk orders. Double-sided does not lower the charge per
printed side (it is the engine's per-side rule).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from backend.app.models.service import ADDON_FLAT, COLOUR, PAPER_SIZE, PAPER_STOCK, PRINTING
from backend.app.services import order_pricing, page_sets
from backend.app.services.portal import PortalError
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import NotFoundError, ServiceRows, load_service

A4_MM = {(210, 297), (297, 210)}
SIDES = (engine.SINGLE, engine.DOUBLE)
SIDE_LABELS = {engine.SINGLE: "Single-sided", engine.DOUBLE: "Double-sided"}

NOT_AVAILABLE = "Ordering from your phone is not available right now. Please ask at the counter."


@dataclass(frozen=True)
class Colour:
    key: str
    label: str


@dataclass(frozen=True)
class PrintSetup:
    """The printing service, its A4 and standard-paper choices, and the
    lamination extra (if the Owner/Admin chose one)."""

    service_id: uuid.UUID
    service_name: str
    size_key: str
    stock_key: str
    colours: tuple[Colour, ...]
    lamination_key: str | None
    lamination_label: str | None

    @property
    def mixed_offered(self) -> bool:
        """Some pages in colour needs both a colour and a black-and-white choice."""
        keys = {c.key for c in self.colours}
        return engine.COLOUR_CHOICE in keys and engine.BLACK_WHITE_CHOICE in keys

    def inputs(
        self,
        *,
        pages: int | None,
        colour: str,
        sides: str,
        laminate: bool,
        colour_pages: str | None = None,
        orientation: str | None = None,
    ) -> order_pricing.LinePricingInput:
        """The engine's input for one file (the line's copies are separate).
        ``colour_pages`` is checked against ``pages`` when they are known
        (Office files are checked again once the shop PC has counted them)."""
        if colour not in {c.key for c in self.colours}:
            raise PortalError("invalid_colour", "Choose black and white or colour.")
        if colour_pages is not None:
            if not self.mixed_offered or colour != engine.COLOUR_CHOICE:
                raise PortalError("colour_pages_not_offered", "Some pages in colour is not available right now.")
            try:
                numbers = page_sets.parse(colour_pages)
                if pages is not None:
                    page_sets.check_against(numbers, pages)
            except page_sets.PageSetError as error:
                raise PortalError(error.code, error.message) from None
            colour_pages = page_sets.canonical(numbers)
        if sides not in SIDES:
            raise PortalError("invalid_sides", "Choose single-sided or double-sided.")
        if orientation is not None and orientation not in order_pricing.ORIENTATIONS:
            raise PortalError("invalid_orientation", "Choose automatic, portrait or landscape.")
        if laminate and self.lamination_key is None:
            raise PortalError("lamination_not_offered", "Lamination is not available right now.")
        addons = (engine.AddonRequest(key=self.lamination_key, quantity=Decimal(1)),) if laminate else ()
        return order_pricing.LinePricingInput(
            service_id=self.service_id,
            selections={PAPER_SIZE: self.size_key, COLOUR: colour, PAPER_STOCK: self.stock_key},
            pages=pages,
            sides=sides,
            addons=addons,  # type: ignore[arg-type]
            colour_pages=colour_pages,
            orientation=orientation,
        )


@dataclass(frozen=True)
class CustomerChoices:
    """The four choices, read back from a file's stored pricing inputs."""

    colour: str
    sides: str
    laminate: bool
    colour_pages: str | None = None  # canonical ("1,3,7-9"): some pages in colour
    orientation: str | None = None  # O1: "portrait" / "landscape"; None = Automatic


def choices_of(inputs: order_pricing.LinePricingInput) -> CustomerChoices:
    return CustomerChoices(
        colour=inputs.selections.get(COLOUR, ""),
        sides=inputs.sides or engine.SINGLE,
        laminate=bool(inputs.addons),
        colour_pages=inputs.colour_pages,
        orientation=inputs.orientation,
    )


def _fail(message: str) -> PortalError:
    return PortalError("print_setup_invalid", message, 422)


def resolve(session: Session, service_id: uuid.UUID, lamination_key: str | None) -> PrintSetup:
    """Check that a service can be the portal's printing service. Raises
    PortalError (code print_setup_invalid) with the reason."""
    try:
        rows: ServiceRows = load_service(session, service_id)
    except NotFoundError:
        raise _fail("That service does not exist.") from None
    service = rows.service
    if service.is_archived:
        raise _fail("That service is archived.")
    if service.pricing_method != PRINTING:
        raise _fail("Choose a service that uses the Printing pricing method.")
    options = {entry.option.key: entry for entry in rows.options if not entry.option.is_archived}

    sizes = options.get(PAPER_SIZE)
    size = next(
        (
            c
            for c in (sizes.choices if sizes else [])
            if not c.is_archived
            and not c.is_custom_size
            and (c.key == "a4" or (c.width_mm, c.height_mm) in A4_MM)
        ),
        None,
    )
    if size is None:
        raise _fail("The service needs an A4 paper size choice.")
    stocks = options.get(PAPER_STOCK)
    stock = next((c for c in (stocks.choices if stocks else []) if not c.is_archived and c.is_standard), None)
    if stock is None:
        raise _fail("The service needs a standard paper stock (for example Bond, marked as standard).")
    colour_option = options.get(COLOUR)
    colours = tuple(
        Colour(c.key, c.label) for c in (colour_option.choices if colour_option else []) if not c.is_archived
    )
    if not colours:
        raise _fail("The service has no colour choices.")

    lamination_label = None
    if lamination_key is not None:
        addon = next((a for a in rows.addons if a.key == lamination_key), None)
        if addon is None or addon.is_archived:
            raise _fail("Choose one of this service's extras for lamination.")
        if addon.basis != ADDON_FLAT:
            raise _fail("Lamination must be a flat-fee extra (charged once per file).")
        lamination_label = addon.label
    return PrintSetup(
        service_id=service.id,
        service_name=service.name,
        size_key=size.key,
        stock_key=stock.key,
        colours=colours,
        lamination_key=lamination_key,
        lamination_label=lamination_label,
    )


def current(session: Session) -> PrintSetup:
    """The portal's printing setup now. Raises PortalError ``not_available``
    (shown to customers) when the Owner/Admin has not set it up or it no
    longer fits (service archived, A4 choice archived...)."""
    from backend.app.services.portal import settings as portal_settings

    configured = portal_settings.read(session)
    if configured.print_service_id is None:
        raise PortalError("not_available", NOT_AVAILABLE, 503)
    try:
        return resolve(session, configured.print_service_id, configured.lamination_addon)
    except PortalError:
        raise PortalError("not_available", NOT_AVAILABLE, 503) from None
