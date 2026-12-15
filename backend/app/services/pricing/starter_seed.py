"""Opt-in starter catalogue for an empty installation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db.session import Database
from backend.app.models.price_list import PriceListServiceTerms, PriceListVersion, PriceRate
from backend.app.models.service import (
    AREA,
    COLOUR,
    COLOUR_CHOICES,
    PACKAGE,
    PER_UNIT,
    PRINTING,
    TIERED,
    Service,
    ServiceAddon,
    ServiceChoice,
    ServiceOption,
)
from backend.app.services import audit
from backend.app.services.pricing import catalogue, engine
from backend.app.services.pricing.common import PricingRuleError, compare_key, fresh_actor, make_key

STARTER_NOTE = "Starter price list - complete and review before publishing"


@dataclass(frozen=True)
class ChoiceSeed:
    label: str
    is_standard: bool = False


@dataclass(frozen=True)
class OptionSeed:
    label: str
    choices: tuple[ChoiceSeed, ...] = ()


@dataclass(frozen=True)
class AddonSeed:
    label: str
    basis: str


@dataclass(frozen=True)
class ServiceSeed:
    name: str
    category: str
    method: str
    unit: str
    description: str
    options: tuple[OptionSeed, ...] = ()
    addons: tuple[AddonSeed, ...] = ()


SERVICE_SEEDS = (
    ServiceSeed(
        "Document printing",
        "printing",
        PRINTING,
        "side",
        "Charged per printed side. Paper surcharges are charged per physical sheet. Bond is included.",
        options=(
            OptionSeed("Paper size", (ChoiceSeed("A4"), ChoiceSeed("A3"), ChoiceSeed("A2"))),
            OptionSeed(
                "Paper stock",
                (
                    ChoiceSeed("Bond", is_standard=True),
                    ChoiceSeed("Matte art paper"),
                    ChoiceSeed("Glossy art paper"),
                    ChoiceSeed("Card paper"),
                    ChoiceSeed("Specialty paper"),
                ),
            ),
        ),
    ),
    ServiceSeed("Document scanning", "scanning", PER_UNIT, "page", "Document scanning, charged per page."),
    ServiceSeed("Plain text typing", "typing", PER_UNIT, "page", "Plain text typing, charged per page."),
    ServiceSeed("Tables and formatting", "typing", PER_UNIT, "page", "Typing with tables and formatting, charged per page."),
    ServiceSeed(
        "Complex equations, diagrams and layouts",
        "typing",
        PER_UNIT,
        "page",
        "Complex typing with equations, diagrams or layouts, charged per page.",
    ),
    ServiceSeed("Minor proofreading", "editing", PER_UNIT, "page", "Minor proofreading, charged per page."),
    ServiceSeed(
        "Formatting and layout correction",
        "editing",
        PER_UNIT,
        "page",
        "Formatting and layout correction, charged per page.",
    ),
    ServiceSeed(
        "Structural editing and reformatting",
        "editing",
        PER_UNIT,
        "page",
        "Structural editing and reformatting, charged per page.",
    ),
    ServiceSeed(
        "Binding",
        "binding",
        TIERED,
        "document",
        "Configure binding methods and page-count tiers before pricing.",
        options=(OptionSeed("Binding method"),),
    ),
    ServiceSeed(
        "Lamination",
        "lamination",
        PER_UNIT,
        "sheet",
        "Charged per sheet. Configure sheet sizes and pouch sizes before pricing.",
        options=(OptionSeed("Sheet size"), OptionSeed("Pouch size")),
    ),
    ServiceSeed(
        "Banner printing",
        "banner",
        AREA,
        "banner",
        "Charged per square metre with a configurable minimum billable area.",
        options=(
            OptionSeed(
                "Material",
                tuple(ChoiceSeed(name) for name in ("Flex", "PVC", "Vinyl", "Mesh", "Satin")),
            ),
        ),
        addons=(
            AddonSeed("Eyelets", "per_item"),
            AddonSeed("Hemming", "per_metre"),
            AddonSeed("Graphic design", "flat"),
        ),
    ),
    ServiceSeed(
        "Academic packages",
        "academic",
        PACKAGE,
        "package",
        "Configure package names, components and prices before offering them.",
    ),
)

PRINT_RATES = (
    engine.Rate.of(engine.SIDE_RATE, {"paper_size": "a4", "colour": "black_white"}, 70),
    engine.Rate.of(engine.SIDE_RATE, {"paper_size": "a4", "colour": "colour"}, 200),
    engine.Rate.of(engine.SIDE_RATE, {"paper_size": "a3", "colour": "black_white"}, 100),
    engine.Rate.of(engine.SIDE_RATE, {"paper_size": "a3", "colour": "colour"}, 400),
    engine.Rate.of(engine.SIDE_RATE, {"paper_size": "a2", "colour": "black_white"}, 150),
)


@dataclass(frozen=True)
class SeedResult:
    services_created: int
    rates_seeded: int


def _record(
    session: Session,
    actor_id: uuid.UUID,
    action: str,
    target_type: str,
    target_id: uuid.UUID,
    details: dict[str, str | int] | None = None,
) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor_id,
        target_type=target_type,
        target_id=target_id,
        details=details,
    )


def _add_choice(session: Session, option: ServiceOption, spec: ChoiceSeed, sort_order: int) -> ServiceChoice:
    choice = ServiceChoice(
        option_id=option.id,
        key=make_key(spec.label, ()),
        label=spec.label,
        sort_order=sort_order,
        is_standard=spec.is_standard,
    )
    session.add(choice)
    session.flush()
    return choice


def _create_service(session: Session, actor_id: uuid.UUID, spec: ServiceSeed, sort_order: int) -> Service:
    service = Service(
        name=spec.name,
        name_key=compare_key(spec.name),
        category=spec.category,
        pricing_method=spec.method,
        unit_label=spec.unit,
        description=spec.description,
        sort_order=sort_order,
        created_by_employee_id=actor_id,
    )
    session.add(service)
    session.flush()
    _record(
        session,
        actor_id,
        "pricing.service_created",
        "service",
        service.id,
        {"pricing_method": spec.method, "category": spec.category},
    )

    system_labels = {label for options in catalogue.SYSTEM_OPTIONS.values() for _, label in options}
    for position, (key, label) in enumerate(catalogue.SYSTEM_OPTIONS.get(spec.method, ())):
        option = ServiceOption(service_id=service.id, key=key, label=label, is_system=True, sort_order=position)
        session.add(option)
        session.flush()
        if key == COLOUR:
            for index, (choice_key, choice_label) in enumerate(COLOUR_CHOICES):
                session.add(
                    ServiceChoice(
                        option_id=option.id,
                        key=choice_key,
                        label=choice_label,
                        is_system=True,
                        sort_order=index,
                    )
                )
        for option_seed in spec.options:
            if option_seed.label == label:
                for index, choice_seed in enumerate(option_seed.choices):
                    choice = _add_choice(session, option, choice_seed, index)
                    _record(
                        session,
                        actor_id,
                        "pricing.choice_added",
                        "service",
                        service.id,
                        {"option_key": key, "choice_key": choice.key},
                    )

    for index, option_seed in enumerate(spec.options):
        if option_seed.label in system_labels:
            continue
        key = make_key(option_seed.label, set())
        option = ServiceOption(service_id=service.id, key=key, label=option_seed.label, sort_order=index)
        session.add(option)
        session.flush()
        _record(session, actor_id, "pricing.option_added", "service", service.id, {"option_key": key})
        for choice_index, choice_seed in enumerate(option_seed.choices):
            choice = _add_choice(session, option, choice_seed, choice_index)
            _record(
                session,
                actor_id,
                "pricing.choice_added",
                "service",
                service.id,
                {"option_key": key, "choice_key": choice.key},
            )

    for index, addon_seed in enumerate(spec.addons):
        key = make_key(addon_seed.label, ())
        addon = ServiceAddon(
            service_id=service.id,
            key=key,
            label=addon_seed.label,
            basis=addon_seed.basis,
            sort_order=index,
        )
        session.add(addon)
        session.flush()
        _record(
            session,
            actor_id,
            "pricing.addon_added",
            "service",
            service.id,
            {"addon_key": key, "basis": addon_seed.basis},
        )

    return service


def seed_starter_catalogue(database: Database, actor: AuthContext) -> SeedResult:
    """Create the starter catalogue and confirmed rates only on a blank pricing setup."""
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        if session.scalar(select(Service.id).limit(1)) is not None or session.scalar(
            select(PriceListVersion.id).limit(1)
        ) is not None:
            raise PricingRuleError(
                "starter_seed_requires_empty_pricing",
                "The starter catalogue can only be added before any services or price lists exist.",
                status=409,
            )

        services = [
            _create_service(session, employee.id, spec, position * 10)
            for position, spec in enumerate(SERVICE_SEEDS, start=1)
        ]
        printing = next(service for service in services if service.pricing_method == PRINTING)
        banner = next(service for service in services if service.pricing_method == AREA)

        draft = PriceListVersion(status="draft", note=STARTER_NOTE, created_by_employee_id=employee.id)
        session.add(draft)
        session.flush()
        session.add_all(
            (
                PriceListServiceTerms(version_id=draft.id, service_id=printing.id),
                PriceListServiceTerms(version_id=draft.id, service_id=banner.id, minimum_area_mm2=500_000),
            )
        )
        for rate in PRINT_RATES:
            session.add(
                PriceRate(
                    version_id=draft.id,
                    service_id=printing.id,
                    component=rate.component,
                    selector=engine.selector_json(rate.selector),
                    amount_pesewas=rate.amount_pesewas,
                    rate_key=rate.key,
                )
            )
        session.flush()

        _record(
            session,
            employee.id,
            "pricing.draft_created",
            "price_list",
            draft.id,
            {"rates_copied": 0, "rates_left_out": 0},
        )
        audit.record(
            session,
            action="pricing.draft_service_prices_set",
            outcome="success",
            actor_employee_id=employee.id,
            target_type="service",
            target_id=printing.id,
            details={"price_list_id": str(draft.id), "rates": len(PRINT_RATES), "removed": False},
        )
        return SeedResult(services_created=len(services), rates_seeded=len(PRINT_RATES))
