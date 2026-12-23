"""What a file should be printed with, and staff's confirmation (Phase 12 M5).

Where the settings come from (never guessed):

- ``order_line``      the order line the file is linked to (migration 0014):
                      paper, colour, sides and copies as staff or the
                      customer chose them, and extras such as lamination.
- ``portal_request``  a customer's file from before 0014 that is not linked
                      yet: the choices stored with that exact file when the
                      customer sent it.
- nothing             a staff upload from before 0014 that is not linked:
                      staff must choose its line first (``line_required``).

A file whose line was removed cannot be printed until it is linked to
another line (``line_removed``).

A setting the line does not record (for example the sides of an unpriced
line) is ``None``: staff must choose it, and the attempt records that they
did. Extras (lamination...) are manual jobs, shown separately, never a
printer setting.

PrintFlow cannot see or change what the Windows print dialog uses: the
confirmation records that staff checked the printer, not what it did.

K4 some pages in colour: such a file is printed as two separate jobs, each
started by staff ("parts"): the colour pages in colour, and the rest in black
and white. Double-sided, a whole sheet goes to the colour job when either of
its sides is a colour page (its black-and-white side is drawn in greys), so
the two stacks interleave by sheet (owner's decision). The parts need the
file to have exactly the pages the order line was priced for
(``pages_mismatch`` otherwise: correct the line first).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models.document import Document
from backend.app.models.order_line import COLOUR_MODES, OrderLine
from backend.app.models.portal import PortalSubmissionItem
from backend.app.models.service import COLOUR, PAPER_SIZE, PAPER_STOCK, ServiceAddon, ServiceChoice, ServiceOption
from backend.app.services import order_pricing, page_sets
from backend.app.services.pricing import engine

SIDES = (engine.SINGLE, engine.DOUBLE)
PAPER_MAX_LENGTH = 60

# Where the settings came from.
FROM_LINE = "order_line"
FROM_PORTAL = "portal_request"

# Whether the file can be prepared for printing.
READY = "ready"
LINE_REQUIRED = "line_required"
LINE_REMOVED = "line_removed"
PAGES_MISMATCH = "pages_mismatch"

# K4: the two jobs of a file with some pages in colour.
COLOUR_PART = "colour"
BLACK_WHITE_PART = "black_white"
PART_LABELS = {COLOUR_PART: "Colour pages", BLACK_WHITE_PART: "Black and white pages"}

SETTING_FIELDS = ("paper", "colour", "sides", "copies")


class PrintSettingsError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Settings:
    """Printer settings (``None``: not recorded, staff choose) and manual extras."""

    paper: str | None
    colour: str | None
    sides: str | None
    copies: int
    extras: tuple[str, ...] = ()
    # K4: some pages in colour (pages from 1) and the pages per copy priced.
    colour_pages: tuple[int, ...] | None = None
    page_count: int | None = None
    # O1: "portrait" / "landscape"; None = Automatic (each page as the file has it).
    orientation: str | None = None


@dataclass(frozen=True)
class Part:
    """One of the two print jobs of a file with some pages in colour."""

    key: str  # COLOUR_PART or BLACK_WHITE_PART
    colour: str  # the printer's colour setting for this job
    pages: tuple[int, ...]  # pages from 1, in printing order
    grey_pages: tuple[int, ...] = ()  # colour job: black-and-white backs, drawn in greys

    @property
    def label(self) -> str:
        return PART_LABELS[self.key]


def parts_of(settings: Settings) -> tuple[Part, ...]:
    """The two jobs, or () for an ordinary file."""
    if not settings.colour_pages or not settings.page_count:
        return ()
    double = settings.sides == engine.DOUBLE
    colour_job, plain_job = page_sets.print_split(settings.colour_pages, settings.page_count, double)
    chosen = set(settings.colour_pages)
    parts = [Part(COLOUR_PART, COLOUR_PART, colour_job, tuple(p for p in colour_job if p not in chosen))]
    if plain_job:
        parts.append(Part(BLACK_WHITE_PART, BLACK_WHITE_PART, plain_job))
    return tuple(parts)


@dataclass(frozen=True)
class LineRef:
    id: uuid.UUID
    line_no: int
    description: str
    removed: bool


@dataclass(frozen=True)
class Requested:
    state: str  # READY, LINE_REQUIRED or LINE_REMOVED
    source: str | None  # FROM_LINE, FROM_PORTAL or None
    line: LineRef | None
    settings: Settings | None

    @property
    def missing(self) -> list[str]:
        if self.settings is None:
            return []
        return [name for name in SETTING_FIELDS if getattr(self.settings, name) is None]

    @property
    def parts(self) -> tuple[Part, ...]:
        return parts_of(self.settings) if self.settings is not None else ()


@dataclass(frozen=True)
class Confirmed:
    """What staff ticked (and chose, where the request had no value)."""

    paper: str | None
    colour: str | None
    sides: str | None
    copies: int | None
    chosen_by_staff: list[str] = field(default_factory=list)
    part: str | None = None  # K4: which job of a file with some pages in colour


# --- reading a line's settings ---------------------------------------------------------------------


def _labels(session: Session, service_id: uuid.UUID) -> tuple[dict[str, str], dict[tuple[str, str], str], dict[str, str]]:
    options = {o.id: o for o in session.scalars(select(ServiceOption).where(ServiceOption.service_id == service_id))}
    choices = {
        (options[c.option_id].key, c.key): c.label
        for c in session.scalars(select(ServiceChoice).where(ServiceChoice.option_id.in_(options)))
    }
    addons = {a.key: a.label for a in session.scalars(select(ServiceAddon).where(ServiceAddon.service_id == service_id))}
    return {o.key: o.label for o in options.values()}, choices, addons


def _from_inputs(session: Session, inputs: order_pricing.LinePricingInput, copies: int) -> Settings:
    _options, choices, addons = _labels(session, inputs.service_id)
    paper_parts: list[str] = []
    size = inputs.selections.get(PAPER_SIZE)
    if inputs.width_mm and inputs.height_mm:
        paper_parts.append(f"{inputs.width_mm} × {inputs.height_mm} mm")
    elif size is not None:
        paper_parts.append(choices.get((PAPER_SIZE, size), size))
    stock = inputs.selections.get(PAPER_STOCK)
    if stock is not None:
        paper_parts.append(choices.get((PAPER_STOCK, stock), stock))
    colour = inputs.selections.get(COLOUR)
    return Settings(
        paper=" · ".join(paper_parts)[:PAPER_MAX_LENGTH] or None,
        colour=colour if colour in COLOUR_MODES else None,
        sides=inputs.sides if inputs.sides in SIDES else None,
        copies=copies,
        extras=tuple(addons.get(a.key, a.key) for a in inputs.addons),
        colour_pages=inputs.colour_page_numbers,
        page_count=inputs.pages,
        orientation=inputs.orientation if inputs.orientation in order_pricing.ORIENTATIONS else None,
    )


def line_settings(session: Session, line: OrderLine) -> Settings:
    if line.pricing_inputs is None:
        # An unpriced line records only its copies and colour.
        return Settings(paper=None, colour=line.colour_mode, sides=None, copies=line.copies)
    settings = _from_inputs(session, order_pricing.inputs_from_json(line.pricing_inputs), line.copies)
    if settings.colour is None and line.colour_mode in COLOUR_MODES:
        settings = replace(settings, colour=line.colour_mode)
    return settings


def line_ref(line: OrderLine) -> LineRef:
    return LineRef(line.id, line.line_no, line.description, line.is_removed)


def requested_for(session: Session, document: Document) -> Requested:
    if document.order_line_id is not None:
        line = session.get(OrderLine, document.order_line_id)
        if line is None or line.order_id != document.order_id:  # the database forbids this
            return Requested(LINE_REQUIRED, None, None, None)
        if line.is_removed:
            return Requested(LINE_REMOVED, FROM_LINE, line_ref(line), None)
        return _checked(document, Requested(READY, FROM_LINE, line_ref(line), line_settings(session, line)))
    item = session.scalar(select(PortalSubmissionItem).where(PortalSubmissionItem.document_id == document.id))
    if item is not None and item.pricing_inputs is not None:
        inputs = order_pricing.inputs_from_json(item.pricing_inputs)
        return _checked(document, Requested(READY, FROM_PORTAL, None, _from_inputs(session, inputs, item.copies)))
    return Requested(LINE_REQUIRED, None, None, None)


def _checked(document: Document, requested: Requested) -> Requested:
    """K4: colour pages name pages of the file the line was priced for; if
    the file now has other pages (edited, another file linked), they are not
    guessed: the line must be corrected first."""
    settings = requested.settings
    if settings is not None and settings.colour_pages and document.page_count != settings.page_count:
        return replace(requested, state=PAGES_MISMATCH)
    return requested


# --- checking staff's confirmation ------------------------------------------------------------------


def _clean_paper(value: str | None) -> str | None:
    if value is None:
        return None
    paper = " ".join(value.split())
    if not paper or len(paper) > PAPER_MAX_LENGTH or any(ord(char) < 32 for char in paper):
        raise PrintSettingsError("invalid_settings", f"Give the paper in at most {PAPER_MAX_LENGTH} characters.", 422)
    return paper


def check_confirmation(requested: Requested, confirmed: Confirmed) -> dict[str, Any]:
    """The settings to save on the attempt, or an error. Every value the
    request has must be confirmed exactly; every value it lacks must be chosen."""
    if requested.state == LINE_REQUIRED:
        raise PrintSettingsError("line_required", "Choose the order line this file is printed for first.")
    if requested.state == LINE_REMOVED:
        raise PrintSettingsError(
            "line_removed", "The order line of this file was removed. Choose another line before printing."
        )
    if requested.state == PAGES_MISMATCH:
        raise PrintSettingsError(
            "pages_mismatch",
            "This file's pages differ from its order line's pages, so its colour pages cannot be printed. "
            "Correct the order line first.",
        )
    assert requested.settings is not None
    wanted = requested.settings
    parts = {part.key: part for part in requested.parts}
    part = None
    if parts:
        if confirmed.part not in parts:
            raise PrintSettingsError(
                "part_required", "Choose which pages to print now: the colour pages or the black and white pages.", 422
            )
        part = parts[confirmed.part]
        # Each job has its own colour; the customer's choice is the pair.
        wanted = replace(wanted, colour=part.colour)
    elif confirmed.part is not None:
        raise PrintSettingsError("settings_changed", "The order changed while you were checking. Check the settings again.")
    given = {
        "paper": _clean_paper(confirmed.paper),
        "colour": confirmed.colour,
        "sides": confirmed.sides,
        "copies": confirmed.copies,
    }
    if given["colour"] is not None and given["colour"] not in COLOUR_MODES:
        raise PrintSettingsError("invalid_settings", "Choose black and white or colour.", 422)
    if given["sides"] is not None and given["sides"] not in SIDES:
        raise PrintSettingsError("invalid_settings", "Choose single-sided or double-sided.", 422)
    if given["copies"] is not None and (isinstance(given["copies"], bool) or not 1 <= given["copies"] <= 10_000):
        raise PrintSettingsError("invalid_settings", "Copies must be from 1 to 10,000.", 422)

    chosen: list[str] = []
    final: dict[str, Any] = {}
    for name in SETTING_FIELDS:
        expected, value = getattr(wanted, name), given[name]
        if value is None:
            raise PrintSettingsError("settings_not_confirmed", "Confirm every printer setting before printing.", 422)
        if expected is None:
            chosen.append(name)
        elif value != expected:
            raise PrintSettingsError(
                "settings_changed", "The order changed while you were checking. Check the settings again."
            )
        final[name] = value
    if sorted(chosen) != sorted(confirmed.chosen_by_staff):
        raise PrintSettingsError(
            "settings_changed", "The order changed while you were checking. Check the settings again."
        )
    saved: dict[str, Any] = {
        "source": requested.source,
        "line_no": requested.line.line_no if requested.line else None,
        **final,
        "extras": list(wanted.extras),
        "chosen_by_staff": chosen,
    }
    if wanted.orientation is not None:
        # O3: the customer's orientation travels with the attempt to the
        # printer (saved only when chosen, like the colour pages).
        saved["orientation"] = wanted.orientation
    if part is not None:
        assert wanted.colour_pages is not None
        saved.update(
            parts=[p.key for p in requested.parts],
            part=part.key,
            pages=page_sets.canonical(part.pages),
            grey_pages=page_sets.canonical(part.grey_pages) if part.grey_pages else None,
            colour_pages=page_sets.canonical(wanted.colour_pages),
        )
    return saved


def to_json(settings: dict[str, Any]) -> str:
    return json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def from_json(text: str | None) -> dict[str, Any] | None:
    return dict(json.loads(text)) if text else None
