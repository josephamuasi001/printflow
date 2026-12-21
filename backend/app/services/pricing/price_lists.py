"""Versioned price lists (Phase 6): drafts, publishing and calculation.

Workflow (owner's decisions):

1. An Owner/Admin starts a DRAFT. It is a copy of the current published
   list (empty if none has been published yet), minus services that have
   been archived and prices for choices or extras that have been archived.
   At most one draft exists at a time.
2. They enter or change prices in the draft: per service, the full set of
   rates plus the minimum charge (and, for size-priced services, the minimum
   billable area); and the taxes (none by default). Taxes are OFF in
   PrintFlow for now (Phase 6): a draft holding any tax cannot be published.
3. PUBLISH checks the whole draft. Any error (a service without prices, a
   price for something archived, overlapping page ranges, an extra without a
   price...) blocks publishing and every problem is listed. Missing
   combinations are only warnings: they are simply not offered. Publishing
   names the draft revision that was reviewed, so later edits are not
   published unseen.
4. The published version gets the next version number and can never change
   again (database triggers). New work always uses the latest published
   version.

All amounts are whole pesewas; they arrive here already converted by
backend/app/services/money.py.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.price_list import (
    DRAFT,
    NOTE_MAX_LENGTH,
    PUBLISHED,
    TAX_NAME_MAX_LENGTH,
    PriceListServiceTerms,
    PriceListTax,
    PriceListVersion,
    PriceRate,
)
from backend.app.models.service import AREA, Service
from backend.app.services import audit
from backend.app.services.pricing import engine
from backend.app.services.pricing.common import (
    NotFoundError,
    PriceProblemsError,
    PricingRuleError,
    ServiceRows,
    clean_text,
    compare_key,
    definition,
    fresh_actor,
    load_service,
)

MAX_RATES_PER_SERVICE = 2_000
MAX_TAXES = 10
MAX_MINIMUM_AREA_MM2 = 100_000_000  # 100 m²


# --- views ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ServiceEntry:
    service: Service
    terms: PriceListServiceTerms
    rates: list[PriceRate]


@dataclass(frozen=True)
class PriceListView:
    version: PriceListVersion
    entries: list[ServiceEntry]
    taxes: list[PriceListTax]
    created_by_name: str | None
    published_by_name: str | None


@dataclass(frozen=True)
class DraftView:
    price_list: PriceListView
    problems: list[engine.Problem]


@dataclass(frozen=True)
class VersionSummary:
    version: PriceListVersion
    services: int
    rates: int
    published_by_name: str | None


@dataclass(frozen=True)
class Calculation:
    version: PriceListVersion
    service: Service
    result: engine.PriceResult
    taxes: list[engine.TaxAmount]

    @property
    def total_with_taxes_pesewas(self) -> int:
        return self.result.total_pesewas + sum(tax.amount_pesewas for tax in self.taxes)


@dataclass(frozen=True)
class RateInput:
    component: str
    selector: dict[str, str]
    amount_pesewas: int
    addon_key: str | None = None
    tier_min: int | None = None
    tier_max: int | None = None


# --- loading ------------------------------------------------------------------------------------


def _employee_name(session: Session, employee_id: uuid.UUID | None) -> str | None:
    if employee_id is None:
        return None
    employee = session.get(Employee, employee_id)
    return employee.full_name if employee is not None else None


def _view(session: Session, version: PriceListVersion) -> PriceListView:
    terms = list(session.scalars(select(PriceListServiceTerms).where(PriceListServiceTerms.version_id == version.id)))
    rates = list(
        session.scalars(
            select(PriceRate)
            .where(PriceRate.version_id == version.id)
            .order_by(PriceRate.component, PriceRate.addon_key, PriceRate.selector, PriceRate.tier_min, PriceRate.id)
        )
    )
    services = {
        service.id: service
        for service in session.scalars(select(Service).where(Service.id.in_([t.service_id for t in terms])))
    }
    entries = [
        ServiceEntry(services[t.service_id], t, [r for r in rates if r.service_id == t.service_id]) for t in terms
    ]
    entries.sort(key=lambda e: (e.service.sort_order, e.service.name.casefold(), e.service.id))
    taxes = list(
        session.scalars(
            select(PriceListTax)
            .where(PriceListTax.version_id == version.id)
            .order_by(PriceListTax.sort_order, PriceListTax.name)
        )
    )
    return PriceListView(
        version=version,
        entries=entries,
        taxes=taxes,
        created_by_name=_employee_name(session, version.created_by_employee_id),
        published_by_name=_employee_name(session, version.published_by_employee_id),
    )


def _current(session: Session) -> PriceListVersion | None:
    return session.scalar(
        select(PriceListVersion)
        .where(PriceListVersion.status == PUBLISHED)
        .order_by(PriceListVersion.version_no.desc())
        .limit(1)
    )


def _draft(session: Session, *, fresh: bool = False) -> PriceListVersion | None:
    draft = session.scalar(select(PriceListVersion).where(PriceListVersion.status == DRAFT))
    if draft is not None and fresh:
        session.refresh(draft)
    return draft


def _require_draft(session: Session) -> PriceListVersion:
    draft = _draft(session, fresh=True)
    if draft is None:
        raise NotFoundError("draft")
    return draft


def to_engine_rate(rate: PriceRate) -> engine.Rate:
    return engine.Rate.of(
        rate.component,
        json.loads(rate.selector),
        rate.amount_pesewas,
        addon_key=rate.addon_key,
        tier_min=rate.tier_min,
        tier_max=rate.tier_max,
    )


def _prices(terms: PriceListServiceTerms | None, rates: Sequence[PriceRate]) -> engine.ServicePrices:
    return engine.ServicePrices(
        rates=tuple(to_engine_rate(rate) for rate in rates),
        minimum_charge_pesewas=terms.minimum_charge_pesewas if terms else 0,
        minimum_area_mm2=terms.minimum_area_mm2 if terms else 0,
    )


# --- reading ------------------------------------------------------------------------------------


def list_versions(database: Database) -> list[VersionSummary]:
    with database.read() as session:
        versions = list(
            session.scalars(
                select(PriceListVersion).order_by(
                    PriceListVersion.version_no.is_(None).desc(), PriceListVersion.version_no.desc()
                )
            )
        )
        service_counts: dict[uuid.UUID, int] = {
            version_id: count
            for version_id, count in session.execute(
                select(PriceListServiceTerms.version_id, func.count()).group_by(PriceListServiceTerms.version_id)
            )
        }
        rate_counts: dict[uuid.UUID, int] = {
            version_id: count
            for version_id, count in session.execute(
                select(PriceRate.version_id, func.count()).group_by(PriceRate.version_id)
            )
        }
        return [
            VersionSummary(
                version=version,
                services=service_counts.get(version.id, 0),
                rates=rate_counts.get(version.id, 0),
                published_by_name=_employee_name(session, version.published_by_employee_id),
            )
            for version in versions
        ]


def get_current(database: Database) -> PriceListView:
    with database.read() as session:
        current = _current(session)
        if current is None:
            raise NotFoundError("current")
        return _view(session, current)


def get_version(database: Database, version_id: uuid.UUID) -> PriceListView:
    with database.read() as session:
        version = session.get(PriceListVersion, version_id)
        if version is None:
            raise NotFoundError("price_list")
        return _view(session, version)


def get_draft(database: Database) -> DraftView:
    with database.read() as session:
        draft = _draft(session)
        if draft is None:
            raise NotFoundError("draft")
        return DraftView(_view(session, draft), _check_draft(session, draft))


# --- validation -----------------------------------------------------------------------------------


TAXES_OFF_MESSAGE = "Taxes are off in PrintFlow for now: remove the taxes before publishing."


def _check_draft(session: Session, draft: PriceListVersion) -> list[engine.Problem]:
    """Every problem with the draft: errors first, then warnings."""
    problems: list[engine.Problem] = []
    terms = {t.service_id: t for t in session.scalars(
        select(PriceListServiceTerms).where(PriceListServiceTerms.version_id == draft.id)
    )}
    rates = list(session.scalars(select(PriceRate).where(PriceRate.version_id == draft.id)))
    services = list(session.scalars(select(Service).order_by(Service.sort_order, func.lower(Service.name))))
    active = [s for s in services if not s.is_archived]
    if not active:
        problems.append(engine.Problem("error", "no_services", "Add at least one service before publishing."))
    for service in services:
        if service.is_archived:
            if service.id in terms:
                problems.append(
                    engine.Problem(
                        "error",
                        "service_archived",
                        f"{service.name}: the service is archived. Remove its prices from the draft or restore it.",
                    )
                )
            continue
        rows = load_service(session, service.id)
        service_rates = [r for r in rates if r.service_id == service.id]
        problems.extend(engine.validate(definition(rows), _prices(terms.get(service.id), service_rates)))
    # Taxes are off in PrintFlow for now (Phase 6). Tax rows stay stored, but a
    # list holding any cannot be published: order totals would include them
    # while prices shown elsewhere (the customer portal) do not.
    if session.scalar(select(func.count()).select_from(PriceListTax).where(PriceListTax.version_id == draft.id)):
        problems.append(engine.Problem("error", "taxes_off", TAXES_OFF_MESSAGE))
    problems.sort(key=lambda p: p.level != "error")
    return problems


# --- draft changes ------------------------------------------------------------------------------


def _touch(draft: PriceListVersion) -> None:
    draft.revision += 1


def _record(session: Session, actor: Employee, action: str, target_id: uuid.UUID, **details: object) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=actor.id,
        target_type="price_list",
        target_id=target_id,
        details=dict(details) or None,  # type: ignore[arg-type]
    )


def _clean_note(note: str | None) -> str | None:
    return clean_text(note or "", what="note", max_length=NOTE_MAX_LENGTH, required=False)


def create_draft(database: Database, actor: AuthContext, *, note: str | None = None) -> DraftView:
    clean_note = _clean_note(note)
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        if _draft(session) is not None:
            raise PricingRuleError(
                "draft_exists", "A draft price list already exists. Continue it or discard it first.", status=409
            )
        current = _current(session)
        draft = PriceListVersion(
            status=DRAFT,
            note=clean_note,
            based_on_version_id=current.id if current else None,
            created_by_employee_id=employee.id,
        )
        session.add(draft)
        session.flush()
        copied = left_out = 0
        if current is not None:
            copied, left_out = _copy_into(session, current, draft)
        _record(
            session,
            employee,
            "pricing.draft_created",
            draft.id,
            based_on_version=current.version_no if current else None,
            rates_copied=copied,
            rates_left_out=left_out,
        )
        return DraftView(_view(session, draft), _check_draft(session, draft))


def _copy_into(session: Session, source: PriceListVersion, draft: PriceListVersion) -> tuple[int, int]:
    """Copy the source's prices for active services; leave out prices that
    refer to archived choices or extras. Returns (copied, left out)."""
    copied = left_out = 0
    for terms in session.scalars(select(PriceListServiceTerms).where(PriceListServiceTerms.version_id == source.id)):
        rates = list(
            session.scalars(
                select(PriceRate).where(PriceRate.version_id == source.id, PriceRate.service_id == terms.service_id)
            )
        )
        rows = load_service(session, terms.service_id)
        if rows.service.is_archived:
            left_out += len(rates)
            continue
        service = definition(rows)
        session.add(
            PriceListServiceTerms(
                version_id=draft.id,
                service_id=terms.service_id,
                minimum_charge_pesewas=terms.minimum_charge_pesewas,
                minimum_area_mm2=terms.minimum_area_mm2,
            )
        )
        for rate in rates:
            if engine.rate_problems(service, to_engine_rate(rate)):
                left_out += 1
                continue
            session.add(
                PriceRate(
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
            copied += 1
    for tax in session.scalars(select(PriceListTax).where(PriceListTax.version_id == source.id)):
        session.add(
            PriceListTax(
                version_id=draft.id, name=tax.name, rate_basis_points=tax.rate_basis_points, sort_order=tax.sort_order
            )
        )
    session.flush()
    return copied, left_out


def update_draft_note(database: Database, actor: AuthContext, *, note: str | None) -> DraftView:
    clean_note = _clean_note(note)
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        if clean_note != draft.note:
            draft.note = clean_note
            _touch(draft)
            session.flush()
            _record(session, employee, "pricing.draft_updated", draft.id, note_changed=True)
        return DraftView(_view(session, draft), _check_draft(session, draft))


def discard_draft(database: Database, actor: AuthContext) -> None:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        session.execute(delete(PriceRate).where(PriceRate.version_id == draft.id))
        session.execute(delete(PriceListServiceTerms).where(PriceListServiceTerms.version_id == draft.id))
        session.execute(delete(PriceListTax).where(PriceListTax.version_id == draft.id))
        draft_id = draft.id
        session.delete(draft)
        session.flush()
        _record(session, employee, "pricing.draft_discarded", draft_id)


def set_service_prices(
    database: Database,
    actor: AuthContext,
    service_id: uuid.UUID,
    *,
    rates: Sequence[RateInput],
    minimum_charge_pesewas: int = 0,
    minimum_area_mm2: int = 0,
) -> DraftView:
    """Replace ALL of one service's prices in the draft. An empty list (and no
    minimums) removes the service from the draft."""
    if len(rates) > MAX_RATES_PER_SERVICE:
        raise PricingRuleError("too_many_rates", f"A service can have at most {MAX_RATES_PER_SERVICE:,} prices.")
    if not 0 <= minimum_area_mm2 <= MAX_MINIMUM_AREA_MM2:
        raise PricingRuleError("invalid_minimum_area", "The minimum area must be from 0 to 100 square metres.")
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        rows: ServiceRows = load_service(session, service_id, fresh=True)
        if rows.service.is_archived:
            raise PricingRuleError(
                "service_archived", "This service is archived. Restore it before pricing it.", status=409
            )
        if minimum_area_mm2 and rows.service.pricing_method != AREA:
            raise PricingRuleError(
                "minimum_area_not_used", "Only services priced by size have a minimum billable area."
            )
        service = definition(rows)
        engine_rates = [
            engine.Rate.of(
                r.component, r.selector, r.amount_pesewas, addon_key=r.addon_key, tier_min=r.tier_min, tier_max=r.tier_max
            )
            for r in rates
        ]
        problems: list[engine.Problem] = []
        seen: set[str] = set()
        for position, rate in enumerate(engine_rates, start=1):
            for message in engine.rate_problems(service, rate):
                problems.append(engine.Problem("error", "invalid_rate", f"Price {position}: {message}"))
            if rate.key in seen:
                problems.append(engine.Problem("error", "duplicate_rate", f"Price {position} repeats an earlier price."))
            seen.add(rate.key)
        if problems:
            raise PriceProblemsError("invalid_prices", "Some prices cannot be saved.", problems)

        session.execute(delete(PriceRate).where(PriceRate.version_id == draft.id, PriceRate.service_id == service_id))
        session.execute(
            delete(PriceListServiceTerms).where(
                PriceListServiceTerms.version_id == draft.id, PriceListServiceTerms.service_id == service_id
            )
        )
        removed = not engine_rates and not minimum_charge_pesewas and not minimum_area_mm2
        if not removed:
            session.add(
                PriceListServiceTerms(
                    version_id=draft.id,
                    service_id=service_id,
                    minimum_charge_pesewas=minimum_charge_pesewas,
                    minimum_area_mm2=minimum_area_mm2,
                )
            )
            for rate in engine_rates:
                session.add(
                    PriceRate(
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
        _touch(draft)
        session.flush()
        audit.record(
            session,
            action="pricing.draft_service_prices_set",
            outcome="success",
            actor_employee_id=employee.id,
            target_type="service",
            target_id=service_id,
            details={"price_list_id": str(draft.id), "rates": len(engine_rates), "removed": removed},
        )
        return DraftView(_view(session, draft), _check_draft(session, draft))


def set_taxes(database: Database, actor: AuthContext, taxes: Sequence[tuple[str, int]]) -> DraftView:
    """Replace the draft's taxes. Each: (name, rate in basis points, 1-10000)."""
    if len(taxes) > MAX_TAXES:
        raise PricingRuleError("too_many_taxes", f"At most {MAX_TAXES} taxes.")
    cleaned: list[tuple[str, int]] = []
    for name, basis_points in taxes:
        clean_name = clean_text(name, what="tax name", max_length=TAX_NAME_MAX_LENGTH)
        assert clean_name is not None
        if not 1 <= basis_points <= 10_000:
            raise PricingRuleError("invalid_tax_rate", "A tax rate must be more than 0 and at most 100 percent.")
        cleaned.append((clean_name, basis_points))
    if len({compare_key(name) for name, _ in cleaned}) != len(cleaned):
        raise PricingRuleError("duplicate_tax", "Each tax can be listed only once.")
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        session.execute(delete(PriceListTax).where(PriceListTax.version_id == draft.id))
        for position, (name, basis_points) in enumerate(cleaned):
            session.add(PriceListTax(version_id=draft.id, name=name, rate_basis_points=basis_points, sort_order=position))
        _touch(draft)
        session.flush()
        _record(session, employee, "pricing.draft_taxes_set", draft.id, taxes=len(cleaned))
        return DraftView(_view(session, draft), _check_draft(session, draft))


def publish(database: Database, actor: AuthContext, *, revision: int) -> PriceListView:
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        draft = _require_draft(session)
        if draft.revision != revision:
            raise PricingRuleError(
                "draft_changed",
                "The draft was changed after you loaded it. Review it again before publishing.",
                status=409,
            )
        problems = _check_draft(session, draft)
        errors = [p for p in problems if p.level == "error"]
        if errors:
            raise PriceProblemsError(
                "price_list_invalid", "The draft cannot be published until these problems are fixed.", errors
            )
        last = session.scalar(select(func.max(PriceListVersion.version_no))) or 0
        draft.status = PUBLISHED
        draft.version_no = last + 1
        draft.published_at = clock.utc_now()
        draft.published_by_employee_id = employee.id
        session.flush()
        view = _view(session, draft)
        _record(
            session,
            employee,
            "pricing.price_list_published",
            draft.id,
            version_no=draft.version_no,
            services=len(view.entries),
            rates=sum(len(entry.rates) for entry in view.entries),
            taxes=len(view.taxes),
            warnings=len(problems),
        )
        return view


# --- calculation -------------------------------------------------------------------------------------


def calculate(
    database: Database, service_id: uuid.UUID, request: engine.PriceRequest, *, use_draft: bool = False
) -> Calculation:
    """Price one piece of work with the current published list (or, for the
    owner checking prices before publishing, with the draft)."""
    with database.read() as session:
        version = _draft(session) if use_draft else _current(session)
        if version is None:
            raise NotFoundError("draft" if use_draft else "current")
        rows = load_service(session, service_id)
        if rows.service.is_archived:
            raise PricingRuleError("service_archived", "This service is archived and cannot be priced.", status=409)
        terms = session.get(PriceListServiceTerms, (version.id, service_id))
        if terms is None:
            raise PricingRuleError(
                "service_not_priced", "This service has no prices in the price list yet.", status=409
            )
        rates = list(
            session.scalars(select(PriceRate).where(PriceRate.version_id == version.id, PriceRate.service_id == service_id))
        )
        result = engine.calculate(definition(rows), _prices(terms, rates), request)
        taxes = list(
            session.scalars(
                select(PriceListTax)
                .where(PriceListTax.version_id == version.id)
                .order_by(PriceListTax.sort_order, PriceListTax.name)
            )
        )
        return Calculation(
            version=version,
            service=rows.service,
            result=result,
            taxes=engine.compute_taxes(result.total_pesewas, [(t.name, t.rate_basis_points) for t in taxes]),
        )
