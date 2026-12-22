"""Versioned direct unit costs and immutable order-line cost snapshots."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.cost_list import (
    DRAFT,
    PUBLISHED,
    CostListServiceTerms,
    CostListVersion,
    CostRate,
)
from backend.app.models.employee import Employee
from backend.app.models.order_line import OrderLine
from backend.app.models.service import AREA, Service
from backend.app.services import audit
from backend.app.services.order_pricing import LinePricingInput, PricedLine
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import (
    NotFoundError,
    PriceProblemsError,
    PricingRuleError,
    ServiceRows,
    clean_text,
    definition,
    fresh_actor,
    load_service,
)

MAX_RATES_PER_SERVICE = 2_000
MAX_MINIMUM_AREA_MM2 = 100_000_000


@dataclass(frozen=True)
class RateInput:
    component: str
    selector: dict[str, str]
    amount_pesewas: int
    addon_key: str | None = None
    tier_min: int | None = None
    tier_max: int | None = None


@dataclass(frozen=True)
class ServiceEntry:
    service: Service
    terms: CostListServiceTerms
    rates: list[CostRate]


@dataclass(frozen=True)
class CostListView:
    version: CostListVersion
    entries: list[ServiceEntry]
    created_by_name: str | None
    published_by_name: str | None


@dataclass(frozen=True)
class DraftView:
    cost_list: CostListView
    problems: list[engine.Problem]


def _employee_name(session: Session, employee_id: uuid.UUID | None) -> str | None:
    employee = session.get(Employee, employee_id) if employee_id is not None else None
    return employee.full_name if employee is not None else None


def _view(session: Session, version: CostListVersion) -> CostListView:
    terms = list(session.scalars(select(CostListServiceTerms).where(CostListServiceTerms.version_id == version.id)))
    service_ids = [entry.service_id for entry in terms]
    services = {
        service.id: service for service in session.scalars(select(Service).where(Service.id.in_(service_ids)))
    } if service_ids else {}
    rates = list(
        session.scalars(
            select(CostRate)
            .where(CostRate.version_id == version.id)
            .order_by(CostRate.component, CostRate.addon_key, CostRate.selector, CostRate.tier_min, CostRate.id)
        )
    )
    entries = [ServiceEntry(services[item.service_id], item, [rate for rate in rates if rate.service_id == item.service_id]) for item in terms]
    entries.sort(key=lambda item: (item.service.sort_order, item.service.name.casefold(), item.service.id))
    return CostListView(
        version=version,
        entries=entries,
        created_by_name=_employee_name(session, version.created_by_employee_id),
        published_by_name=_employee_name(session, version.published_by_employee_id),
    )


def _current(session: Session) -> CostListVersion | None:
    return session.scalar(
        select(CostListVersion)
        .where(CostListVersion.status == PUBLISHED)
        .order_by(CostListVersion.version_no.desc())
        .limit(1)
    )


def _draft(session: Session, *, fresh: bool = False) -> CostListVersion | None:
    draft = session.scalar(select(CostListVersion).where(CostListVersion.status == DRAFT))
    if draft is not None and fresh:
        session.refresh(draft)
    return draft


def _require_draft(session: Session) -> CostListVersion:
    draft = _draft(session, fresh=True)
    if draft is None:
        raise NotFoundError("cost_draft")
    return draft


def to_engine_rate(rate: CostRate) -> engine.Rate:
    return engine.Rate.of(
        rate.component,
        json.loads(rate.selector),
        rate.amount_pesewas,
        addon_key=rate.addon_key,
        tier_min=rate.tier_min,
        tier_max=rate.tier_max,
    )


def _service_prices(
    terms: CostListServiceTerms | None, rates: Sequence[CostRate]
) -> engine.ServicePrices:
    return engine.ServicePrices(
        rates=tuple(to_engine_rate(rate) for rate in rates),
        minimum_charge_pesewas=terms.minimum_charge_pesewas if terms else 0,
        minimum_area_mm2=terms.minimum_area_mm2 if terms else 0,
    )


def current_version(session: Session) -> CostListVersion | None:
    return _current(session)


def _record(session: Session, actor: Employee, action: str, target_id: uuid.UUID, **details: object) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor.id,
        target_type="cost_list",
        target_id=target_id,
        details=dict(details) or None,  # type: ignore[arg-type]
    )


def _check_draft(session: Session, draft: CostListVersion) -> list[engine.Problem]:
    problems: list[engine.Problem] = []
    terms = {
        item.service_id: item
        for item in session.scalars(select(CostListServiceTerms).where(CostListServiceTerms.version_id == draft.id))
    }
    rates = list(session.scalars(select(CostRate).where(CostRate.version_id == draft.id)))
    if not terms:
        problems.append(engine.Problem("error", "no_costs", "Add direct costs for at least one service before publishing."))
    for service in session.scalars(select(Service).order_by(Service.sort_order, func.lower(Service.name))):
        if service.id not in terms:
            continue
        if service.is_archived:
            problems.append(engine.Problem("error", "service_archived", f"{service.name}: restore the service or remove its costs."))
            continue
        rows = load_service(session, service.id)
        service_rates = [rate for rate in rates if rate.service_id == service.id]
        problems.extend(engine.validate(definition(rows), _service_prices(terms[service.id], service_rates)))
    problems.sort(key=lambda item: item.level != "error")
    return problems


def get_current(database: Database) -> CostListView:
    with database.read() as session:
        version = _current(session)
        if version is None:
            raise NotFoundError("cost_current")
        return _view(session, version)


def get_draft(database: Database) -> DraftView:
    with database.read() as session:
        draft = _draft(session)
        if draft is None:
            raise NotFoundError("cost_draft")
        return DraftView(_view(session, draft), _check_draft(session, draft))


def list_versions(database: Database) -> list[CostListView]:
    with database.read() as session:
        versions = session.scalars(
            select(CostListVersion).where(CostListVersion.status == PUBLISHED).order_by(CostListVersion.version_no.desc())
        )
        return [_view(session, version) for version in versions]


def get_version(database: Database, version_id: uuid.UUID) -> CostListView:
    with database.read() as session:
        version = session.get(CostListVersion, version_id)
        if version is None or version.status != PUBLISHED:
            raise NotFoundError("cost_list")
        return _view(session, version)


def create_draft(database: Database, actor: AuthContext, *, note: str | None = None) -> DraftView:
    clean_note = clean_text(note or "", what="note", max_length=500, required=False)
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        if _draft(session) is not None:
            raise PricingRuleError("cost_draft_exists", "A draft cost list already exists. Continue it or discard it first.", status=409)
        current = _current(session)
        draft = CostListVersion(
            status=DRAFT,
            note=clean_note,
            based_on_version_id=current.id if current else None,
            created_by_employee_id=employee.id,
        )
        session.add(draft)
        session.flush()
        if current is not None:
            copied_rates = session.scalars(select(CostRate).where(CostRate.version_id == current.id)).all()
            copied_terms = session.scalars(
                select(CostListServiceTerms).where(CostListServiceTerms.version_id == current.id)
            ).all()
            for terms in copied_terms:
                service = session.get(Service, terms.service_id)
                if service is None or service.is_archived:
                    continue
                session.add(
                    CostListServiceTerms(
                        version_id=draft.id,
                        service_id=terms.service_id,
                        minimum_charge_pesewas=terms.minimum_charge_pesewas,
                        minimum_area_mm2=terms.minimum_area_mm2,
                    )
                )
            for rate in copied_rates:
                service = session.get(Service, rate.service_id)
                if service is None or service.is_archived:
                    continue
                session.add(
                    CostRate(
                        version_id=draft.id,
                        service_id=rate.service_id,
                        component=rate.component,
                        selector=rate.selector,
                        addon_key=rate.addon_key,
                        tier_min=rate.tier_min,
                        tier_max=rate.tier_max,
                        amount_pesewas=rate.amount_pesewas,
                        rate_key=rate.rate_key,
                    )
                )
        session.flush()
        _record(session, employee, "costs.draft_created", draft.id, based_on_version=current.version_no if current else None)
        return DraftView(_view(session, draft), _check_draft(session, draft))


def set_service_costs(
    database: Database,
    actor: AuthContext,
    service_id: uuid.UUID,
    *,
    rates: Sequence[RateInput],
    minimum_charge_pesewas: int = 0,
    minimum_area_mm2: int = 0,
) -> DraftView:
    if len(rates) > MAX_RATES_PER_SERVICE:
        raise PricingRuleError("too_many_rates", f"A service can have at most {MAX_RATES_PER_SERVICE:,} cost rates.")
    if not 0 <= minimum_area_mm2 <= MAX_MINIMUM_AREA_MM2:
        raise PricingRuleError("invalid_minimum_area", "The minimum area must be from 0 to 100 square metres.")
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        rows: ServiceRows = load_service(session, service_id, fresh=True)
        if rows.service.is_archived:
            raise PricingRuleError("service_archived", "This service is archived. Restore it before editing its costs.", status=409)
        if minimum_area_mm2 and rows.service.pricing_method != AREA:
            raise PricingRuleError("minimum_area_not_used", "Only services priced by size have a minimum billable area.")
        service = definition(rows)
        engine_rates = [
            engine.Rate.of(
                rate.component,
                rate.selector,
                rate.amount_pesewas,
                addon_key=rate.addon_key,
                tier_min=rate.tier_min,
                tier_max=rate.tier_max,
            )
            for rate in rates
        ]
        problems: list[engine.Problem] = []
        seen: set[str] = set()
        for position, rate in enumerate(engine_rates, start=1):
            problems.extend(
                engine.Problem("error", "invalid_rate", f"Cost {position}: {message}")
                for message in engine.rate_problems(service, rate)
            )
            if rate.key in seen:
                problems.append(engine.Problem("error", "duplicate_rate", f"Cost {position} repeats an earlier cost."))
            seen.add(rate.key)
        if problems:
            raise PriceProblemsError("invalid_costs", "Some direct costs cannot be saved.", problems)

        session.execute(delete(CostRate).where(CostRate.version_id == draft.id, CostRate.service_id == service_id))
        session.execute(
            delete(CostListServiceTerms).where(
                CostListServiceTerms.version_id == draft.id, CostListServiceTerms.service_id == service_id
            )
        )
        removed = not engine_rates and not minimum_charge_pesewas and not minimum_area_mm2
        if not removed:
            session.add(
                CostListServiceTerms(
                    version_id=draft.id,
                    service_id=service_id,
                    minimum_charge_pesewas=minimum_charge_pesewas,
                    minimum_area_mm2=minimum_area_mm2,
                )
            )
            for rate in engine_rates:
                session.add(
                    CostRate(
                        version_id=draft.id,
                        service_id=service_id,
                        component=rate.component,
                        selector=engine.selector_json(rate.selector),
                        addon_key=rate.addon_key,
                        tier_min=rate.tier_min,
                        tier_max=rate.tier_max,
                        amount_pesewas=rate.amount_pesewas,
                        rate_key=rate.key,
                    )
                )
        draft.revision += 1
        session.flush()
        _record(session, employee, "costs.draft_service_costs_set", draft.id, service_id=str(service_id), rates=len(engine_rates), removed=removed)
        return DraftView(_view(session, draft), _check_draft(session, draft))


def discard_draft(database: Database, actor: AuthContext) -> None:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        session.execute(delete(CostRate).where(CostRate.version_id == draft.id))
        session.execute(delete(CostListServiceTerms).where(CostListServiceTerms.version_id == draft.id))
        target_id = draft.id
        session.delete(draft)
        session.flush()
        _record(session, employee, "costs.draft_discarded", target_id)


def publish(database: Database, actor: AuthContext, *, revision: int) -> CostListView:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        if draft.revision != revision:
            raise PricingRuleError("draft_changed", "The draft changed after you loaded it. Review it again before publishing.", status=409)
        problems = _check_draft(session, draft)
        errors = [problem for problem in problems if problem.level == "error"]
        if errors:
            raise PriceProblemsError("cost_list_invalid", "The draft cannot be published until these problems are fixed.", errors)
        latest = session.scalar(select(func.max(CostListVersion.version_no))) or 0
        draft.status = PUBLISHED
        draft.version_no = latest + 1
        draft.published_at = clock.utc_now()
        draft.published_by_employee_id = employee.id
        session.flush()
        view = _view(session, draft)
        _record(session, employee, "costs.cost_list_published", draft.id, version_no=draft.version_no, services=len(view.entries))
        return view


def calculate_snapshot(
    session: Session,
    line: OrderLine,
    priced: PricedLine,
    inputs: LinePricingInput,
    copies: int,
    *,
    version: CostListVersion | None = None,
) -> None:
    """Attach current direct costs, or clear them when no valid cost exists.

    A caller may pass the line's existing version for an ordinary correction.
    An uncosted historical line is never backfilled by this function.
    """
    selected_version = version if version is not None else _current(session)
    if selected_version is None:
        _clear_snapshot(line)
        return
    terms = session.get(CostListServiceTerms, (selected_version.id, priced.service.id))
    if terms is None:
        _clear_snapshot(line)
        return
    rates = list(
        session.scalars(
            select(CostRate).where(
                CostRate.version_id == selected_version.id,
                CostRate.service_id == priced.service.id,
            )
        )
    )
    service_rows = load_service(session, priced.service.id)
    service = definition(service_rows)
    quantity = inputs.quantity if priced.service.pricing_method == "per_unit" else Decimal(copies)
    if quantity is None:
        _clear_snapshot(line)
        return
    request = engine.PriceRequest(
        selections=inputs.selections,
        quantity=quantity,
        pages=inputs.pages,
        sides=inputs.sides,
        width_mm=inputs.width_mm,
        height_mm=inputs.height_mm,
        addons=inputs.addons,
        colour_pages=None if inputs.colour_pages is None else len(inputs.colour_page_numbers or ()),
    )
    try:
        result = engine.calculate(service, _service_prices(terms, rates), request, allow_archived=True)
    except (engine.NotOfferedError, engine.PricingInputError):
        _clear_snapshot(line)
        return
    breakdown = json.dumps(
        {
            "schema": 1,
            "service_name": priced.service.name,
            "cost_list_version_no": selected_version.version_no,
            "charges": [
                {
                    "kind": charge.kind,
                    "label": charge.label,
                    "quantity": format(charge.quantity, "f"),
                    "unit": charge.unit,
                    "unit_price_pesewas": charge.unit_price_pesewas,
                    "amount_pesewas": charge.amount_pesewas,
                    "includes": list(charge.includes),
                }
                for charge in result.charges
            ],
            "total_pesewas": result.total_pesewas,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    line.cost_list_version_id = selected_version.id
    line.cost_breakdown = breakdown
    line.cost_subtotal_pesewas = result.total_pesewas
    line.costed_at = clock.utc_now()


def _clear_snapshot(line: OrderLine) -> None:
    line.cost_list_version_id = None
    line.cost_breakdown = None
    line.cost_subtotal_pesewas = None
    line.costed_at = None
