"""Shared pieces of the pricing services: errors, actor checks, keys, loading."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission, has_permission
from backend.app.auth.sessions import AuthContext
from backend.app.models.employee import Employee
from backend.app.models.service import KEY_MAX_LENGTH, Service, ServiceAddon, ServiceChoice, ServiceOption
from backend.app.services.pricing import engine

# --- errors -----------------------------------------------------------------------------


class NotPermittedError(Exception):
    """The acting employee no longer has permission (changed meanwhile)."""


class NotFoundError(Exception):
    def __init__(self, what: str) -> None:
        super().__init__(what)
        self.what = what


class PricingRuleError(Exception):
    """A request breaks a pricing rule. ``status`` is 409 (state) or 422 (input)."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class PriceProblemsError(Exception):
    """Prices that cannot be saved or published; ``problems`` explains each."""

    def __init__(self, code: str, message: str, problems: list[engine.Problem]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.problems = problems


# --- acting employee ------------------------------------------------------------------------


def fresh_actor(session: Session, actor: AuthContext, needed: Permission) -> Employee:
    """Reload the acting employee inside the transaction (they may have been
    demoted or deactivated a moment ago) and check ``needed``."""
    employee = session.get(Employee, actor.employee_id, populate_existing=True)
    if employee is None or employee.is_archived or not has_permission(employee.role, needed):
        raise NotPermittedError()
    return employee


# --- text and keys ----------------------------------------------------------------------------


def clean_text(value: str, *, what: str, max_length: int, required: bool = True) -> str | None:
    """Trim; refuse blank (if required), too long, or control characters."""
    text = value.strip()
    if not text:
        if required:
            raise PricingRuleError("invalid_text", f"Enter the {what}.")
        return None
    if len(text) > max_length:
        raise PricingRuleError("invalid_text", f"The {what} can be at most {max_length} characters.")
    if any(unicodedata.category(character) == "Cc" for character in text):
        raise PricingRuleError("invalid_text", f"The {what} contains characters that are not allowed.")
    return text


def compare_key(text: str) -> str:
    """Case- and spacing-insensitive form used to detect duplicate names."""
    return " ".join(text.split()).casefold()


_NOT_KEY = re.compile(r"[^a-z0-9]+")


def make_key(label: str, taken: Collection[str]) -> str:
    """A stable internal key from a label: "Glossy art" -> "glossy_art".

    Keys are generated once and never change (a trigger enforces it), so
    renaming a choice later does not disturb old price lists.
    """
    ascii_text = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii").lower()
    base = _NOT_KEY.sub("_", ascii_text).strip("_")[: KEY_MAX_LENGTH - 4] or "item"
    key, n = base, 2
    while key in taken:
        key = f"{base}_{n}"
        n += 1
    return key


# --- loading the catalogue for the engine -----------------------------------------------------


@dataclass(frozen=True)
class OptionRows:
    option: ServiceOption
    choices: list[ServiceChoice]


@dataclass(frozen=True)
class ServiceRows:
    service: Service
    options: list[OptionRows]
    addons: list[ServiceAddon]


def load_service(session: Session, service_id: uuid.UUID, *, fresh: bool = False) -> ServiceRows:
    service = session.get(Service, service_id, populate_existing=fresh)
    if service is None:
        raise NotFoundError("service")
    options = list(
        session.scalars(
            select(ServiceOption)
            .where(ServiceOption.service_id == service.id)
            .order_by(ServiceOption.sort_order, ServiceOption.created_at, ServiceOption.id)
        )
    )
    choices = list(
        session.scalars(
            select(ServiceChoice)
            .where(ServiceChoice.option_id.in_([option.id for option in options]))
            .order_by(ServiceChoice.sort_order, ServiceChoice.created_at, ServiceChoice.id)
        )
    )
    addons = list(
        session.scalars(
            select(ServiceAddon)
            .where(ServiceAddon.service_id == service.id)
            .order_by(ServiceAddon.sort_order, ServiceAddon.created_at, ServiceAddon.id)
        )
    )
    return ServiceRows(
        service=service,
        options=[OptionRows(option, [c for c in choices if c.option_id == option.id]) for option in options],
        addons=addons,
    )


def components_of(choice: ServiceChoice) -> tuple[str, ...]:
    return tuple(json.loads(choice.components)) if choice.components else ()


def definition(rows: ServiceRows) -> engine.ServiceDefinition:
    """The engine's view of a service (archived items included and marked)."""
    service = rows.service
    return engine.ServiceDefinition(
        name=service.name,
        method=service.pricing_method,
        unit_label=service.unit_label,
        quantity_decimals=service.quantity_decimals,
        options=tuple(
            engine.Option(
                key=entry.option.key,
                label=entry.option.label,
                archived=entry.option.is_archived,
                choices=tuple(
                    engine.Choice(
                        key=choice.key,
                        label=choice.label,
                        archived=choice.is_archived,
                        is_custom_size=choice.is_custom_size,
                        width_mm=choice.width_mm,
                        height_mm=choice.height_mm,
                        is_standard=choice.is_standard,
                        components=components_of(choice),
                    )
                    for choice in entry.choices
                ),
            )
            for entry in rows.options
        ),
        addons=tuple(
            engine.Addon(key=addon.key, label=addon.label, basis=addon.basis, archived=addon.is_archived)
            for addon in rows.addons
        ),
    )
