"""The service catalogue (Phase 6): services, options, choices and extras.

Only Owner/Admin (``pricing.manage``) changes the catalogue; cashiers can
read it (``pricing.view``) to price work. Every change runs in one
BEGIN IMMEDIATE transaction that re-checks the acting employee and writes the
audit entry with the change. Audit details hold only flags, kinds and keys:
no prices (they are in the price list itself) and nothing personal.

Structure rules:

- Printing services get three fixed options when created: paper size,
  colour (black and white / colour, matching order lines) and paper stock.
  Their structure is fixed; the owner adds paper sizes (standard or custom
  with dimensions) and paper stocks (one or more marked standard: no
  surcharge).
- Package services get one fixed "Package" option; each package choice
  lists its components or milestones.
- Other services: the owner adds any options (complexity, binding method,
  material, pouch size...).
- Nothing is deleted: services, options, choices and extras are archived.
  Keys, a service's pricing method, an extra's basis and a choice's size or
  standard flag never change (create a new choice instead).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.service import (
    ADDON_BASES,
    CATEGORIES,
    COLOUR,
    COLOUR_CHOICES,
    DESCRIPTION_MAX_LENGTH,
    LABEL_MAX_LENGTH,
    MAX_DIMENSION_MM,
    MAX_QUANTITY_DECIMALS,
    MIN_DIMENSION_MM,
    NAME_MAX_LENGTH,
    PACKAGE,
    PACKAGE_OPTION,
    PAPER_SIZE,
    PAPER_STOCK,
    PER_UNIT,
    PRICING_METHODS,
    PRINTING,
    UNIT_LABEL_MAX_LENGTH,
    Service,
    ServiceAddon,
    ServiceChoice,
    ServiceOption,
)
from backend.app.services import audit
from backend.app.services.pricing.common import (
    NotFoundError,
    PricingRuleError,
    ServiceRows,
    clean_text,
    compare_key,
    fresh_actor,
    load_service,
    make_key,
)

MAX_COMPONENTS = 30
COMPONENT_MAX_LENGTH = 100
MAX_SORT_ORDER = 10_000

SYSTEM_OPTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    PRINTING: ((PAPER_SIZE, "Paper size"), (COLOUR, "Colour"), (PAPER_STOCK, "Paper stock")),
    PACKAGE: ((PACKAGE_OPTION, "Package"),),
}


@dataclass(frozen=True)
class Change:
    """Fields to change; ``None`` means "leave as it is"."""

    name: str | None = None
    category: str | None = None
    unit_label: str | None = None
    quantity_decimals: int | None = None
    description: str | None = None
    clear_description: bool = False
    sort_order: int | None = None


# --- reading ----------------------------------------------------------------------------


def list_services(database: Database, *, include_archived: bool = False) -> list[ServiceRows]:
    with database.read() as session:
        query = select(Service.id).order_by(Service.sort_order, func.lower(Service.name), Service.id)
        if not include_archived:
            query = query.where(Service.active())
        return [load_service(session, service_id) for service_id in session.scalars(query)]


def get_service(database: Database, service_id: uuid.UUID) -> ServiceRows:
    with database.read() as session:
        return load_service(session, service_id)


# --- helpers -----------------------------------------------------------------------------


def _record(
    session: Session, actor: Employee, action: str, target_type: str, target_id: uuid.UUID, **details: object
) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor.id,
        target_type=target_type,
        target_id=target_id,
        details={key: value for key, value in details.items()} or None,  # type: ignore[misc]
    )


def _sort_order(value: int | None) -> int:
    if value is None:
        return 0
    if not 0 <= value <= MAX_SORT_ORDER:
        raise PricingRuleError("invalid_sort_order", f"The display order must be from 0 to {MAX_SORT_ORDER}.")
    return value


def _check_name_free(session: Session, name: str, exclude: uuid.UUID | None = None) -> str:
    key = compare_key(name)
    query = select(Service.id).where(Service.name_key == key)
    if exclude is not None:
        query = query.where(Service.id != exclude)
    if session.scalar(query) is not None:
        raise PricingRuleError("name_taken", "Another service already has this name.", status=409)
    return key


def _service(session: Session, service_id: uuid.UUID) -> Service:
    service = session.get(Service, service_id, populate_existing=True)
    if service is None:
        raise NotFoundError("service")
    return service


def _editable_service(session: Session, service_id: uuid.UUID) -> Service:
    service = _service(session, service_id)
    if service.is_archived:
        raise PricingRuleError(
            "service_archived", "This service is archived. Restore it before changing it.", status=409
        )
    return service


def _labels_in_use(labels: Sequence[str], label: str, what: str) -> None:
    if compare_key(label) in {compare_key(existing) for existing in labels}:
        raise PricingRuleError("label_taken", f"There is already a {what} called {label}.", status=409)


def _components(values: Sequence[str] | None) -> str | None:
    if values is None:
        return None
    cleaned = []
    for value in values:
        text = clean_text(value, what="component name", max_length=COMPONENT_MAX_LENGTH)
        assert text is not None
        cleaned.append(text)
    if len(cleaned) > MAX_COMPONENTS:
        raise PricingRuleError("invalid_components", f"A package can list at most {MAX_COMPONENTS} components.")
    if len({compare_key(c) for c in cleaned}) != len(cleaned):
        raise PricingRuleError("invalid_components", "Each component can be listed only once.")
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")) if cleaned else None


# --- services ------------------------------------------------------------------------------


def create_service(
    database: Database,
    actor: AuthContext,
    *,
    name: str,
    category: str,
    pricing_method: str,
    unit_label: str,
    quantity_decimals: int = 0,
    description: str | None = None,
    sort_order: int | None = None,
) -> ServiceRows:
    clean_name = clean_text(name, what="service name", max_length=NAME_MAX_LENGTH)
    clean_unit = clean_text(unit_label, what="unit", max_length=UNIT_LABEL_MAX_LENGTH)
    clean_description = clean_text(
        description or "", what="description", max_length=DESCRIPTION_MAX_LENGTH, required=False
    )
    assert clean_name is not None and clean_unit is not None
    if category not in CATEGORIES:
        raise PricingRuleError("invalid_category", "Choose one of the listed categories.")
    if pricing_method not in PRICING_METHODS:
        raise PricingRuleError("invalid_pricing_method", "Choose one of the listed pricing methods.")
    _check_decimals(pricing_method, quantity_decimals)
    order = _sort_order(sort_order)

    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        name_key = _check_name_free(session, clean_name)
        service = Service(
            name=clean_name,
            name_key=name_key,
            category=category,
            pricing_method=pricing_method,
            unit_label=clean_unit,
            quantity_decimals=quantity_decimals,
            description=clean_description,
            sort_order=order,
            created_by_employee_id=employee.id,
        )
        session.add(service)
        session.flush()
        for position, (key, label) in enumerate(SYSTEM_OPTIONS.get(pricing_method, ())):
            option = ServiceOption(service_id=service.id, key=key, label=label, is_system=True, sort_order=position)
            session.add(option)
            session.flush()
            if key == COLOUR:
                for index, (choice_key, choice_label) in enumerate(COLOUR_CHOICES):
                    session.add(
                        ServiceChoice(
                            option_id=option.id, key=choice_key, label=choice_label, is_system=True, sort_order=index
                        )
                    )
        session.flush()
        _record(
            session,
            employee,
            "pricing.service_created",
            "service",
            service.id,
            pricing_method=pricing_method,
            category=category,
        )
        return load_service(session, service.id)


def _check_decimals(pricing_method: str, quantity_decimals: int) -> None:
    if not 0 <= quantity_decimals <= MAX_QUANTITY_DECIMALS:
        raise PricingRuleError("invalid_quantity_decimals", "Decimal places must be 0, 1 or 2.")
    if quantity_decimals and pricing_method != PER_UNIT:
        raise PricingRuleError(
            "invalid_quantity_decimals", "Only services priced per unit can have quantities with decimals."
        )


def update_service(database: Database, actor: AuthContext, service_id: uuid.UUID, change: Change) -> ServiceRows:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        service = _editable_service(session, service_id)
        changed: dict[str, object] = {}
        if change.name is not None:
            name = clean_text(change.name, what="service name", max_length=NAME_MAX_LENGTH)
            assert name is not None
            if name != service.name:
                service.name_key = _check_name_free(session, name, exclude=service.id)
                service.name = name
                changed["name_changed"] = True
        if change.category is not None and change.category != service.category:
            if change.category not in CATEGORIES:
                raise PricingRuleError("invalid_category", "Choose one of the listed categories.")
            changed["previous_category"] = service.category
            changed["category"] = change.category
            service.category = change.category
        if change.unit_label is not None:
            unit = clean_text(change.unit_label, what="unit", max_length=UNIT_LABEL_MAX_LENGTH)
            if unit != service.unit_label:
                service.unit_label = unit  # type: ignore[assignment]
                changed["unit_changed"] = True
        if change.quantity_decimals is not None and change.quantity_decimals != service.quantity_decimals:
            _check_decimals(service.pricing_method, change.quantity_decimals)
            changed["quantity_decimals"] = change.quantity_decimals
            service.quantity_decimals = change.quantity_decimals
        if change.clear_description or change.description is not None:
            description = clean_text(
                change.description or "", what="description", max_length=DESCRIPTION_MAX_LENGTH, required=False
            )
            if description != service.description:
                service.description = description
                changed["description_changed"] = True
        if change.sort_order is not None and change.sort_order != service.sort_order:
            service.sort_order = _sort_order(change.sort_order)
            changed["sort_order_changed"] = True
        if changed:
            session.flush()
            _record(session, employee, "pricing.service_updated", "service", service.id, **changed)
        return load_service(session, service.id)


def set_service_archived(
    database: Database, actor: AuthContext, service_id: uuid.UUID, archived: bool
) -> ServiceRows:
    """Archived services cannot be priced for new work and are left out of new drafts."""
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        service = _service(session, service_id)
        if archived and not service.is_archived:
            service.archive()
            _record(session, employee, "pricing.service_archived", "service", service.id)
        elif not archived and service.is_archived:
            # Another active service may have taken the name meanwhile.
            _check_name_free(session, service.name, exclude=service.id)
            service.unarchive()
            _record(session, employee, "pricing.service_unarchived", "service", service.id)
        session.flush()
        return load_service(session, service.id)


# --- options --------------------------------------------------------------------------------


def add_option(
    database: Database, actor: AuthContext, service_id: uuid.UUID, *, label: str, sort_order: int | None = None
) -> ServiceRows:
    clean_label = clean_text(label, what="option name", max_length=LABEL_MAX_LENGTH)
    assert clean_label is not None
    order = _sort_order(sort_order)
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        service = _editable_service(session, service_id)
        if service.pricing_method in SYSTEM_OPTIONS:
            raise PricingRuleError(
                "options_fixed", "The options of this kind of service are fixed. Add choices instead.", status=409
            )
        existing = list(session.scalars(select(ServiceOption).where(ServiceOption.service_id == service.id)))
        _labels_in_use([o.label for o in existing if not o.is_archived], clean_label, "option")
        option = ServiceOption(
            service_id=service.id,
            key=make_key(clean_label, {o.key for o in existing}),
            label=clean_label,
            sort_order=order,
        )
        session.add(option)
        session.flush()
        _record(session, employee, "pricing.option_added", "service", service.id, option_key=option.key)
        return load_service(session, service.id)


def update_option(
    database: Database,
    actor: AuthContext,
    option_id: uuid.UUID,
    *,
    label: str | None = None,
    sort_order: int | None = None,
    archived: bool | None = None,
) -> ServiceRows:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        option = session.get(ServiceOption, option_id, populate_existing=True)
        if option is None:
            raise NotFoundError("option")
        service = _editable_service(session, option.service_id)
        changed: dict[str, object] = {}
        if label is not None:
            clean_label = clean_text(label, what="option name", max_length=LABEL_MAX_LENGTH)
            assert clean_label is not None
            if clean_label != option.label:
                others = session.scalars(
                    select(ServiceOption.label).where(
                        ServiceOption.service_id == service.id, ServiceOption.id != option.id, ServiceOption.active()
                    )
                )
                _labels_in_use(list(others), clean_label, "option")
                option.label = clean_label
                changed["label_changed"] = True
        if sort_order is not None and sort_order != option.sort_order:
            option.sort_order = _sort_order(sort_order)
            changed["sort_order_changed"] = True
        if archived is not None and archived != option.is_archived:
            if option.is_system:
                raise PricingRuleError("system_option", "This option is required and cannot be archived.", status=409)
            if archived:
                option.archive()
            else:
                option.unarchive()
            changed["archived"] = archived
        if changed:
            session.flush()
            _record(
                session, employee, "pricing.option_updated", "service", service.id, option_key=option.key, **changed
            )
        return load_service(session, service.id)


# --- choices --------------------------------------------------------------------------------


def add_choice(
    database: Database,
    actor: AuthContext,
    option_id: uuid.UUID,
    *,
    label: str,
    sort_order: int | None = None,
    is_custom_size: bool = False,
    width_mm: int | None = None,
    height_mm: int | None = None,
    is_standard: bool = False,
    components: Sequence[str] | None = None,
) -> ServiceRows:
    clean_label = clean_text(label, what="choice name", max_length=LABEL_MAX_LENGTH)
    assert clean_label is not None
    order = _sort_order(sort_order)
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        option = session.get(ServiceOption, option_id, populate_existing=True)
        if option is None:
            raise NotFoundError("option")
        service = _editable_service(session, option.service_id)
        if option.is_archived:
            raise PricingRuleError("option_archived", "This option is archived.", status=409)
        printing = service.pricing_method == PRINTING
        if printing and option.key == COLOUR:
            raise PricingRuleError("choices_fixed", "The colour choices are fixed.", status=409)

        size_option = printing and option.key == PAPER_SIZE
        if is_custom_size or width_mm is not None or height_mm is not None:
            if not size_option:
                raise PricingRuleError("not_a_paper_size", "Only paper sizes of a printing service have dimensions.")
            if not is_custom_size or width_mm is None or height_mm is None:
                raise PricingRuleError(
                    "dimensions_required", "A custom paper size needs both its width and height in millimetres."
                )
            for dimension in (width_mm, height_mm):
                if not MIN_DIMENSION_MM <= dimension <= MAX_DIMENSION_MM:
                    raise PricingRuleError(
                        "invalid_dimensions",
                        f"Width and height must be from {MIN_DIMENSION_MM} to {MAX_DIMENSION_MM} millimetres.",
                    )
        if is_standard and not (printing and option.key == PAPER_STOCK):
            raise PricingRuleError("not_a_paper_stock", "Only paper stocks can be marked as the standard paper.")
        is_package = service.pricing_method == PACKAGE and option.key == PACKAGE_OPTION
        if components and not is_package:
            raise PricingRuleError("not_a_package", "Only packages list components.")

        existing = list(session.scalars(select(ServiceChoice).where(ServiceChoice.option_id == option.id)))
        _labels_in_use([c.label for c in existing if not c.is_archived], clean_label, "choice")
        choice = ServiceChoice(
            option_id=option.id,
            key=make_key(clean_label, {c.key for c in existing}),
            label=clean_label,
            sort_order=order,
            is_custom_size=is_custom_size,
            width_mm=width_mm if is_custom_size else None,
            height_mm=height_mm if is_custom_size else None,
            is_standard=is_standard,
            components=_components(components) if is_package else None,
        )
        session.add(choice)
        session.flush()
        _record(
            session,
            employee,
            "pricing.choice_added",
            "service",
            service.id,
            option_key=option.key,
            choice_key=choice.key,
            is_custom_size=is_custom_size,
            is_standard=is_standard,
        )
        return load_service(session, service.id)


def update_choice(
    database: Database,
    actor: AuthContext,
    choice_id: uuid.UUID,
    *,
    label: str | None = None,
    sort_order: int | None = None,
    components: Sequence[str] | None = None,
    archived: bool | None = None,
) -> ServiceRows:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        choice = session.get(ServiceChoice, choice_id, populate_existing=True)
        if choice is None:
            raise NotFoundError("choice")
        option = session.get(ServiceOption, choice.option_id)
        assert option is not None
        service = _editable_service(session, option.service_id)
        changed: dict[str, object] = {}
        if label is not None:
            clean_label = clean_text(label, what="choice name", max_length=LABEL_MAX_LENGTH)
            assert clean_label is not None
            if clean_label != choice.label:
                others = session.scalars(
                    select(ServiceChoice.label).where(
                        ServiceChoice.option_id == option.id, ServiceChoice.id != choice.id, ServiceChoice.active()
                    )
                )
                _labels_in_use(list(others), clean_label, "choice")
                choice.label = clean_label
                changed["label_changed"] = True
        if sort_order is not None and sort_order != choice.sort_order:
            choice.sort_order = _sort_order(sort_order)
            changed["sort_order_changed"] = True
        if components is not None:
            if not (service.pricing_method == PACKAGE and option.key == PACKAGE_OPTION):
                raise PricingRuleError("not_a_package", "Only packages list components.")
            encoded = _components(components)
            if encoded != choice.components:
                choice.components = encoded
                changed["components_changed"] = True
        if archived is not None and archived != choice.is_archived:
            if choice.is_system:
                raise PricingRuleError("system_choice", "This choice is required and cannot be archived.", status=409)
            if archived:
                choice.archive()
            else:
                choice.unarchive()
            changed["archived"] = archived
        if changed:
            session.flush()
            _record(
                session,
                employee,
                "pricing.choice_updated",
                "service",
                service.id,
                option_key=option.key,
                choice_key=choice.key,
                **changed,
            )
        return load_service(session, service.id)


# --- extras (add-ons) ------------------------------------------------------------------------


def add_addon(
    database: Database,
    actor: AuthContext,
    service_id: uuid.UUID,
    *,
    label: str,
    basis: str,
    sort_order: int | None = None,
) -> ServiceRows:
    clean_label = clean_text(label, what="extra's name", max_length=LABEL_MAX_LENGTH)
    assert clean_label is not None
    if basis not in ADDON_BASES:
        raise PricingRuleError("invalid_basis", "Choose how the extra is charged: flat fee, per item or per metre.")
    order = _sort_order(sort_order)
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        service = _editable_service(session, service_id)
        existing = list(session.scalars(select(ServiceAddon).where(ServiceAddon.service_id == service.id)))
        _labels_in_use([a.label for a in existing if not a.is_archived], clean_label, "extra")
        addon = ServiceAddon(
            service_id=service.id,
            key=make_key(clean_label, {a.key for a in existing}),
            label=clean_label,
            basis=basis,
            sort_order=order,
        )
        session.add(addon)
        session.flush()
        _record(session, employee, "pricing.addon_added", "service", service.id, addon_key=addon.key, basis=basis)
        return load_service(session, service.id)


def update_addon(
    database: Database,
    actor: AuthContext,
    addon_id: uuid.UUID,
    *,
    label: str | None = None,
    sort_order: int | None = None,
    archived: bool | None = None,
) -> ServiceRows:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        addon = session.get(ServiceAddon, addon_id, populate_existing=True)
        if addon is None:
            raise NotFoundError("addon")
        service = _editable_service(session, addon.service_id)
        changed: dict[str, object] = {}
        if label is not None:
            clean_label = clean_text(label, what="extra's name", max_length=LABEL_MAX_LENGTH)
            assert clean_label is not None
            if clean_label != addon.label:
                others = session.scalars(
                    select(ServiceAddon.label).where(
                        ServiceAddon.service_id == service.id, ServiceAddon.id != addon.id, ServiceAddon.active()
                    )
                )
                _labels_in_use(list(others), clean_label, "extra")
                addon.label = clean_label
                changed["label_changed"] = True
        if sort_order is not None and sort_order != addon.sort_order:
            addon.sort_order = _sort_order(sort_order)
            changed["sort_order_changed"] = True
        if archived is not None and archived != addon.is_archived:
            if archived:
                addon.archive()
            else:
                addon.unarchive()
            changed["archived"] = archived
        if changed:
            session.flush()
            _record(
                session, employee, "pricing.addon_updated", "service", service.id, addon_key=addon.key, **changed
            )
        return load_service(session, service.id)
