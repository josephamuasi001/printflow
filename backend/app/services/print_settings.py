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
from backend.app.services import order_pricing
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


@dataclass(frozen=True)
class Confirmed:
    """What staff ticked (and chose, where the request had no value)."""

    paper: str | None
    colour: str | None
    sides: str | None
    copies: int | None
    chosen_by_staff: list[str] = field(default_factory=list)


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
        return Requested(READY, FROM_LINE, line_ref(line), line_settings(session, line))
    item = session.scalar(select(PortalSubmissionItem).where(PortalSubmissionItem.document_id == document.id))
    if item is not None and item.pricing_inputs is not None:
        inputs = order_pricing.inputs_from_json(item.pricing_inputs)
        return Requested(READY, FROM_PORTAL, None, _from_inputs(session, inputs, item.copies))
    return Requested(LINE_REQUIRED, None, None, None)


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
    assert requested.settings is not None
    wanted = requested.settings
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
    return {
        "source": requested.source,
        "line_no": requested.line.line_no if requested.line else None,
        **final,
        "extras": list(wanted.extras),
        "chosen_by_staff": chosen,
    }


def to_json(settings: dict[str, Any]) -> str:
    return json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def from_json(text: str | None) -> dict[str, Any] | None:
    return dict(json.loads(text)) if text else None
