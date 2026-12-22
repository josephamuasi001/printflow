"""Pricing routes: /api/v1/pricing/... (Phase 6, Milestone 1).

| Route                                              | Permission     |
|----------------------------------------------------|----------------|
| GET    /pricing/services                           | pricing.view   |
| POST   /pricing/services                           | pricing.manage |
| POST   /pricing/starter-catalogue                  | pricing.manage |
| GET    /pricing/services/{id}                      | pricing.view   |
| PATCH  /pricing/services/{id}                      | pricing.manage |
| POST   /pricing/services/{id}/archive              | pricing.manage |
| POST   /pricing/services/{id}/unarchive            | pricing.manage |
| POST   /pricing/services/{id}/options              | pricing.manage |
| PATCH  /pricing/options/{id}                       | pricing.manage |
| POST   /pricing/options/{id}/choices               | pricing.manage |
| PATCH  /pricing/choices/{id}                       | pricing.manage |
| POST   /pricing/services/{id}/addons               | pricing.manage |
| PATCH  /pricing/addons/{id}                        | pricing.manage |
| GET    /pricing/price-lists                        | pricing.manage |
| GET    /pricing/price-lists/current                | pricing.view   |
| POST   /pricing/price-lists/draft                  | pricing.manage |
| GET    /pricing/price-lists/draft                  | pricing.manage |
| PATCH  /pricing/price-lists/draft                  | pricing.manage |
| DELETE /pricing/price-lists/draft                  | pricing.manage |
| PUT    /pricing/price-lists/draft/services/{id}    | pricing.manage |
| PUT    /pricing/price-lists/draft/taxes            | pricing.manage |
| POST   /pricing/price-lists/draft/publish          | pricing.manage |
| POST   /pricing/price-lists/draft/calculate        | pricing.manage |
| GET    /pricing/price-lists/{id}                   | pricing.manage |
| POST   /pricing/calculate                          | pricing.view   |

Money travels as TEXT in cedis ("0.70") in requests; JSON numbers with a
fraction are refused, because floats cannot hold amounts exactly. Responses
give whole pesewas (``amount_pesewas``: 70) and the same amount as text
(``amount``: "0.70"). All arithmetic happens in the backend
(services/pricing/engine.py); the frontend only displays results.

The service layer re-checks the acting employee's permission inside every
write transaction.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.services import money, page_sets
from backend.app.services.pricing import catalogue, engine, price_lists, starter_seed
from backend.app.services.pricing.common import ServiceRows, components_of

router = APIRouter(prefix="/pricing", tags=["pricing"])

Category = Literal["printing", "scanning", "typing", "editing", "binding", "lamination", "banner", "academic", "other"]
PricingMethod = Literal["printing", "per_unit", "tiered", "area", "package"]
AddonBasis = Literal["flat", "per_item", "per_metre"]
# Generous transport limits; the services apply the exact rules with clear messages.
ShortText = Annotated[str, Field(max_length=1000)]
NumberText = Annotated[str, Field(max_length=30)]
KeyText = Annotated[str, Field(max_length=100)]
SortOrder = Annotated[StrictInt, Field(ge=0, le=10_000)]

M2_DECIMALS = 4  # minimum billable area: 0.0001 m² == 100 mm²
METRE_DECIMALS = 3  # widths, heights and hemming: to the millimetre
MAX_SIZE_METRES = Decimal(100)
MAX_MINIMUM_AREA_M2 = Decimal(100)


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


# --- requests ---------------------------------------------------------------------------------


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateServiceRequest(_Request):
    name: ShortText
    category: Category
    pricing_method: PricingMethod
    unit_label: ShortText
    quantity_decimals: Annotated[StrictInt, Field(ge=0, le=2)] = 0
    description: ShortText | None = None
    sort_order: SortOrder | None = None


class UpdateServiceRequest(_Request):
    """Only the fields sent change; send description: null to clear it."""

    name: ShortText | None = None
    category: Category | None = None
    unit_label: ShortText | None = None
    quantity_decimals: Annotated[StrictInt, Field(ge=0, le=2)] | None = None
    description: ShortText | None = None
    sort_order: SortOrder | None = None


class AddOptionRequest(_Request):
    label: ShortText
    sort_order: SortOrder | None = None


class UpdateOptionRequest(_Request):
    label: ShortText | None = None
    sort_order: SortOrder | None = None
    archived: StrictBool | None = None


class AddChoiceRequest(_Request):
    label: ShortText
    sort_order: SortOrder | None = None
    is_custom_size: StrictBool = False
    width_mm: StrictInt | None = None
    height_mm: StrictInt | None = None
    is_standard: StrictBool = False
    components: Annotated[list[ShortText], Field(max_length=100)] | None = None


class UpdateChoiceRequest(_Request):
    label: ShortText | None = None
    sort_order: SortOrder | None = None
    components: Annotated[list[ShortText], Field(max_length=100)] | None = None
    archived: StrictBool | None = None


class AddAddonRequest(_Request):
    label: ShortText
    basis: AddonBasis
    sort_order: SortOrder | None = None


class UpdateAddonRequest(_Request):
    label: ShortText | None = None
    sort_order: SortOrder | None = None
    archived: StrictBool | None = None


class DraftRequest(_Request):
    note: ShortText | None = None


class RateIn(_Request):
    component: KeyText
    selector: Annotated[dict[KeyText, KeyText], Field(max_length=20)] = {}
    addon_key: KeyText | None = None
    tier_min: StrictInt | None = None
    tier_max: StrictInt | None = None
    amount: NumberText


class ServicePricesRequest(_Request):
    rates: Annotated[list[RateIn], Field(max_length=price_lists.MAX_RATES_PER_SERVICE)]
    minimum_charge: NumberText = "0"
    minimum_area_m2: NumberText | None = None


class TaxIn(_Request):
    name: ShortText
    rate_percent: NumberText


class TaxesRequest(_Request):
    taxes: Annotated[list[TaxIn], Field(max_length=price_lists.MAX_TAXES)]


class PublishRequest(_Request):
    revision: Annotated[StrictInt, Field(ge=1)]


class AddonChoiceIn(_Request):
    key: KeyText
    quantity: NumberText | StrictInt = 1


class CalculateRequest(_Request):
    service_id: uuid.UUID
    selections: Annotated[dict[KeyText, KeyText], Field(max_length=20)] = {}
    quantity: NumberText | StrictInt = 1
    pages: StrictInt | None = None
    sides: Literal["single", "double"] | None = None
    width_m: NumberText | None = None
    height_m: NumberText | None = None
    addons: Annotated[list[AddonChoiceIn], Field(max_length=20)] = []
    # Some pages in colour (printing, colour chosen): e.g. "1, 3, 7-9".
    colour_pages: Annotated[str, Field(max_length=page_sets.TEXT_MAX_LENGTH)] | None = None


# --- responses -------------------------------------------------------------------------------


class ChoiceOut(BaseModel):
    id: uuid.UUID
    key: str
    label: str
    is_system: bool
    sort_order: int
    archived: bool
    is_custom_size: bool
    width_mm: int | None
    height_mm: int | None
    is_standard: bool
    components: list[str]


class OptionOut(BaseModel):
    id: uuid.UUID
    key: str
    label: str
    is_system: bool
    sort_order: int
    archived: bool
    choices: list[ChoiceOut]


class AddonOut(BaseModel):
    id: uuid.UUID
    key: str
    label: str
    basis: str
    sort_order: int
    archived: bool


class ServiceOut(BaseModel):
    id: uuid.UUID
    name: str
    category: str
    pricing_method: str
    unit_label: str
    quantity_decimals: int
    description: str | None
    sort_order: int
    archived: bool
    # Phase 7 M3: offered on the customer upload portal (set by portal.manage).
    portal_visible: bool
    options: list[OptionOut]
    addons: list[AddonOut]


class ServiceListOut(BaseModel):
    services: list[ServiceOut]


class StarterSeedOut(BaseModel):
    services_created: int
    rates_seeded: int
    status: Literal["draft"]


class RateOut(BaseModel):
    component: str
    selector: dict[str, str]
    addon_key: str | None
    tier_min: int | None
    tier_max: int | None
    amount_pesewas: int
    amount: str


class ServicePricesOut(BaseModel):
    service_id: uuid.UUID
    service_name: str
    pricing_method: str
    service_archived: bool
    minimum_charge_pesewas: int
    minimum_charge: str
    minimum_area_m2: str
    rates: list[RateOut]


class TaxOut(BaseModel):
    name: str
    rate_basis_points: int
    rate_percent: str


class PriceListOut(BaseModel):
    id: uuid.UUID
    status: str
    version_no: int | None
    note: str | None
    revision: int
    based_on_version_id: uuid.UUID | None
    created_at: datetime
    created_by_name: str | None
    published_at: datetime | None
    published_by_name: str | None
    services: list[ServicePricesOut]
    taxes: list[TaxOut]


class ProblemOut(BaseModel):
    level: Literal["error", "warning"]
    code: str
    message: str


class DraftOut(PriceListOut):
    can_publish: bool
    problems: list[ProblemOut]


class VersionSummaryOut(BaseModel):
    id: uuid.UUID
    status: str
    version_no: int | None
    note: str | None
    created_at: datetime
    published_at: datetime | None
    published_by_name: str | None
    services: int
    rates: int


class VersionListOut(BaseModel):
    price_lists: list[VersionSummaryOut]


class ChargeOut(BaseModel):
    kind: str
    label: str
    quantity: str
    unit: str
    unit_price_pesewas: int | None
    amount_pesewas: int
    amount: str
    includes: list[str]


class TaxAmountOut(BaseModel):
    name: str
    rate_basis_points: int
    amount_pesewas: int
    amount: str


class CalculationOut(BaseModel):
    price_list_id: uuid.UUID
    version_no: int | None
    is_draft: bool
    service_id: uuid.UUID
    service_name: str
    charges: list[ChargeOut]
    subtotal_pesewas: int
    subtotal: str
    taxes: list[TaxAmountOut]
    total_pesewas: int
    total: str
    printed_sides: int | None
    sheets: int | None
    area_m2: str | None
    billable_area_m2: str | None


# --- conversion ----------------------------------------------------------------------------------


def _m2(mm2: int) -> str:
    return _plain(Decimal(mm2) / engine.MM2_PER_M2)


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _service_out(rows: ServiceRows) -> ServiceOut:
    service = rows.service
    return ServiceOut(
        id=service.id,
        name=service.name,
        category=service.category,
        pricing_method=service.pricing_method,
        unit_label=service.unit_label,
        quantity_decimals=service.quantity_decimals,
        description=service.description,
        sort_order=service.sort_order,
        archived=service.is_archived,
        portal_visible=service.portal_visible,
        options=[
            OptionOut(
                id=entry.option.id,
                key=entry.option.key,
                label=entry.option.label,
                is_system=entry.option.is_system,
                sort_order=entry.option.sort_order,
                archived=entry.option.is_archived,
                choices=[
                    ChoiceOut(
                        id=choice.id,
                        key=choice.key,
                        label=choice.label,
                        is_system=choice.is_system,
                        sort_order=choice.sort_order,
                        archived=choice.is_archived,
                        is_custom_size=choice.is_custom_size,
                        width_mm=choice.width_mm,
                        height_mm=choice.height_mm,
                        is_standard=choice.is_standard,
                        components=list(components_of(choice)),
                    )
                    for choice in entry.choices
                ],
            )
            for entry in rows.options
        ],
        addons=[
            AddonOut(
                id=addon.id,
                key=addon.key,
                label=addon.label,
                basis=addon.basis,
                sort_order=addon.sort_order,
                archived=addon.is_archived,
            )
            for addon in rows.addons
        ],
    )


def _price_list_fields(view: price_lists.PriceListView) -> dict[str, object]:
    version = view.version
    return {
        "id": version.id,
        "status": version.status,
        "version_no": version.version_no,
        "note": version.note,
        "revision": version.revision,
        "based_on_version_id": version.based_on_version_id,
        "created_at": version.created_at,
        "created_by_name": view.created_by_name,
        "published_at": version.published_at,
        "published_by_name": view.published_by_name,
        "services": [
            ServicePricesOut(
                service_id=entry.service.id,
                service_name=entry.service.name,
                pricing_method=entry.service.pricing_method,
                service_archived=entry.service.is_archived,
                minimum_charge_pesewas=entry.terms.minimum_charge_pesewas,
                minimum_charge=money.format_amount(entry.terms.minimum_charge_pesewas),
                minimum_area_m2=_m2(entry.terms.minimum_area_mm2),
                rates=[
                    RateOut(
                        component=rate.component,
                        selector=dict(engine_rate.selector),
                        addon_key=rate.addon_key,
                        tier_min=rate.tier_min,
                        tier_max=rate.tier_max,
                        amount_pesewas=rate.amount_pesewas,
                        amount=money.format_amount(rate.amount_pesewas),
                    )
                    for rate in entry.rates
                    for engine_rate in (price_lists.to_engine_rate(rate),)
                ],
            )
            for entry in view.entries
        ],
        "taxes": [
            TaxOut(name=t.name, rate_basis_points=t.rate_basis_points, rate_percent=money.format_percent(t.rate_basis_points))
            for t in view.taxes
        ],
    }


def _price_list_out(view: price_lists.PriceListView) -> PriceListOut:
    return PriceListOut(**_price_list_fields(view))  # type: ignore[arg-type]


def _draft_out(draft: price_lists.DraftView) -> DraftOut:
    return DraftOut(
        **_price_list_fields(draft.price_list),  # type: ignore[arg-type]
        can_publish=not any(p.level == "error" for p in draft.problems),
        problems=[ProblemOut(level=p.level, code=p.code, message=p.message) for p in draft.problems],
    )


def _amount(text: str, what: str) -> int:
    return money.parse_amount(text, what=what)


def _rates(body: ServicePricesRequest) -> list[price_lists.RateInput]:
    return [
        price_lists.RateInput(
            component=rate.component,
            selector=dict(rate.selector),
            addon_key=rate.addon_key,
            tier_min=rate.tier_min,
            tier_max=rate.tier_max,
            amount_pesewas=_amount(rate.amount, f"price {position}"),
        )
        for position, rate in enumerate(body.rates, start=1)
    ]


def _metres_to_mm(value: str | None, what: str) -> int | None:
    if value is None:
        return None
    metres = money.parse_decimal(
        value, what=what, max_decimals=METRE_DECIMALS, minimum=Decimal("0.001"), maximum=MAX_SIZE_METRES
    )
    return int(metres * 1000)


def _price_request(body: CalculateRequest) -> engine.PriceRequest:
    quantity = money.parse_decimal(
        body.quantity, what="quantity", max_decimals=2, minimum=Decimal("0.01"), maximum=Decimal(engine.MAX_QUANTITY)
    )
    addons = tuple(
        engine.AddonRequest(
            key=addon.key,
            quantity=money.parse_decimal(
                addon.quantity,
                what="quantity of the extra",
                max_decimals=METRE_DECIMALS,
                minimum=Decimal("0.001"),
                maximum=engine.MAX_ADDON_METRES * 10,
            ),
        )
        for addon in body.addons
    )
    colour_count = None
    if body.colour_pages is not None:
        colour_pages = page_sets.parse(body.colour_pages)
        if body.pages is not None:
            page_sets.check_against(colour_pages, body.pages)
        colour_count = len(colour_pages)
    return engine.PriceRequest(
        selections=dict(body.selections),
        quantity=quantity,
        pages=body.pages,
        sides=body.sides,
        width_mm=_metres_to_mm(body.width_m, "width"),
        height_mm=_metres_to_mm(body.height_m, "height"),
        addons=addons,
        colour_pages=colour_count,
    )


def _calculation_out(calculation: price_lists.Calculation) -> CalculationOut:
    result = calculation.result
    total = calculation.total_with_taxes_pesewas
    return CalculationOut(
        price_list_id=calculation.version.id,
        version_no=calculation.version.version_no,
        is_draft=calculation.version.version_no is None,
        service_id=calculation.service.id,
        service_name=calculation.service.name,
        charges=[
            ChargeOut(
                kind=charge.kind,
                label=charge.label,
                quantity=_plain(charge.quantity),
                unit=charge.unit,
                unit_price_pesewas=charge.unit_price_pesewas,
                amount_pesewas=charge.amount_pesewas,
                amount=money.format_amount(charge.amount_pesewas),
                includes=list(charge.includes),
            )
            for charge in result.charges
        ],
        subtotal_pesewas=result.total_pesewas,
        subtotal=money.format_amount(result.total_pesewas),
        taxes=[
            TaxAmountOut(
                name=tax.name,
                rate_basis_points=tax.rate_basis_points,
                amount_pesewas=tax.amount_pesewas,
                amount=money.format_amount(tax.amount_pesewas),
            )
            for tax in calculation.taxes
        ],
        total_pesewas=total,
        total=money.format_amount(total),
        printed_sides=result.printed_sides,
        sheets=result.sheets,
        area_m2=None if result.area_mm2 is None else _m2(result.area_mm2),
        billable_area_m2=None if result.billable_area_mm2 is None else _m2(result.billable_area_mm2),
    )


# --- services -------------------------------------------------------------------------------------


@router.post("/starter-catalogue", response_model=StarterSeedOut, status_code=201)
def seed_starter_catalogue(
    request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> StarterSeedOut:
    with translate_service_errors():
        result = starter_seed.seed_starter_catalogue(_database(request), auth)
    return StarterSeedOut(
        services_created=result.services_created,
        rates_seeded=result.rates_seeded,
        status="draft",
    )


@router.get("/services", response_model=ServiceListOut)
def list_services(
    request: Request, include_archived: bool = False, auth: AuthContext = require(Permission.PRICING_VIEW)
) -> ServiceListOut:
    services = catalogue.list_services(_database(request), include_archived=include_archived)
    return ServiceListOut(services=[_service_out(rows) for rows in services])


@router.post("/services", response_model=ServiceOut, status_code=201)
def create_service(
    body: CreateServiceRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.create_service(
            _database(request),
            auth,
            name=body.name,
            category=body.category,
            pricing_method=body.pricing_method,
            unit_label=body.unit_label,
            quantity_decimals=body.quantity_decimals,
            description=body.description,
            sort_order=body.sort_order,
        )
    return _service_out(rows)


@router.get("/services/{service_id}", response_model=ServiceOut)
def get_service(
    service_id: uuid.UUID, request: Request, auth: AuthContext = require(Permission.PRICING_VIEW)
) -> ServiceOut:
    with translate_service_errors():
        return _service_out(catalogue.get_service(_database(request), service_id))


@router.patch("/services/{service_id}", response_model=ServiceOut)
def update_service(
    service_id: uuid.UUID,
    body: UpdateServiceRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    sent = body.model_fields_set
    change = catalogue.Change(
        name=body.name,
        category=body.category,
        unit_label=body.unit_label,
        quantity_decimals=body.quantity_decimals,
        description=body.description,
        clear_description="description" in sent and body.description is None,
        sort_order=body.sort_order,
    )
    with translate_service_errors():
        return _service_out(catalogue.update_service(_database(request), auth, service_id, change))


@router.post("/services/{service_id}/archive", response_model=ServiceOut)
def archive_service(
    service_id: uuid.UUID, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> ServiceOut:
    with translate_service_errors():
        return _service_out(catalogue.set_service_archived(_database(request), auth, service_id, True))


@router.post("/services/{service_id}/unarchive", response_model=ServiceOut)
def unarchive_service(
    service_id: uuid.UUID, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> ServiceOut:
    with translate_service_errors():
        return _service_out(catalogue.set_service_archived(_database(request), auth, service_id, False))


@router.post("/services/{service_id}/options", response_model=ServiceOut, status_code=201)
def add_option(
    service_id: uuid.UUID,
    body: AddOptionRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.add_option(_database(request), auth, service_id, label=body.label, sort_order=body.sort_order)
    return _service_out(rows)


@router.patch("/options/{option_id}", response_model=ServiceOut)
def update_option(
    option_id: uuid.UUID,
    body: UpdateOptionRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.update_option(
            _database(request), auth, option_id, label=body.label, sort_order=body.sort_order, archived=body.archived
        )
    return _service_out(rows)


@router.post("/options/{option_id}/choices", response_model=ServiceOut, status_code=201)
def add_choice(
    option_id: uuid.UUID,
    body: AddChoiceRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.add_choice(
            _database(request),
            auth,
            option_id,
            label=body.label,
            sort_order=body.sort_order,
            is_custom_size=body.is_custom_size,
            width_mm=body.width_mm,
            height_mm=body.height_mm,
            is_standard=body.is_standard,
            components=body.components,
        )
    return _service_out(rows)


@router.patch("/choices/{choice_id}", response_model=ServiceOut)
def update_choice(
    choice_id: uuid.UUID,
    body: UpdateChoiceRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.update_choice(
            _database(request),
            auth,
            choice_id,
            label=body.label,
            sort_order=body.sort_order,
            components=body.components,
            archived=body.archived,
        )
    return _service_out(rows)


@router.post("/services/{service_id}/addons", response_model=ServiceOut, status_code=201)
def add_addon(
    service_id: uuid.UUID,
    body: AddAddonRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.add_addon(
            _database(request), auth, service_id, label=body.label, basis=body.basis, sort_order=body.sort_order
        )
    return _service_out(rows)


@router.patch("/addons/{addon_id}", response_model=ServiceOut)
def update_addon(
    addon_id: uuid.UUID,
    body: UpdateAddonRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> ServiceOut:
    with translate_service_errors():
        rows = catalogue.update_addon(
            _database(request), auth, addon_id, label=body.label, sort_order=body.sort_order, archived=body.archived
        )
    return _service_out(rows)


# --- price lists (fixed paths before /{version_id}) ------------------------------------------------


@router.get("/price-lists", response_model=VersionListOut)
def list_price_lists(request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)) -> VersionListOut:
    summaries = price_lists.list_versions(_database(request))
    return VersionListOut(
        price_lists=[
            VersionSummaryOut(
                id=s.version.id,
                status=s.version.status,
                version_no=s.version.version_no,
                note=s.version.note,
                created_at=s.version.created_at,
                published_at=s.version.published_at,
                published_by_name=s.published_by_name,
                services=s.services,
                rates=s.rates,
            )
            for s in summaries
        ]
    )


@router.get("/price-lists/current", response_model=PriceListOut)
def get_current_price_list(request: Request, auth: AuthContext = require(Permission.PRICING_VIEW)) -> PriceListOut:
    with translate_service_errors():
        return _price_list_out(price_lists.get_current(_database(request)))


@router.post("/price-lists/draft", response_model=DraftOut, status_code=201)
def create_draft(
    body: DraftRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> DraftOut:
    with translate_service_errors():
        return _draft_out(price_lists.create_draft(_database(request), auth, note=body.note))


@router.get("/price-lists/draft", response_model=DraftOut)
def get_draft(request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)) -> DraftOut:
    with translate_service_errors():
        return _draft_out(price_lists.get_draft(_database(request)))


@router.patch("/price-lists/draft", response_model=DraftOut)
def update_draft(
    body: DraftRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> DraftOut:
    with translate_service_errors():
        return _draft_out(price_lists.update_draft_note(_database(request), auth, note=body.note))


@router.delete("/price-lists/draft", status_code=204)
def discard_draft(request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)) -> Response:
    with translate_service_errors():
        price_lists.discard_draft(_database(request), auth)
    return Response(status_code=204)


@router.put("/price-lists/draft/services/{service_id}", response_model=DraftOut)
def set_draft_service_prices(
    service_id: uuid.UUID,
    body: ServicePricesRequest,
    request: Request,
    auth: AuthContext = require(Permission.PRICING_MANAGE),
) -> DraftOut:
    with translate_service_errors():
        minimum_area = Decimal(0)
        if body.minimum_area_m2 is not None:
            minimum_area = money.parse_decimal(
                body.minimum_area_m2,
                what="minimum area",
                max_decimals=M2_DECIMALS,
                minimum=Decimal(0),
                maximum=MAX_MINIMUM_AREA_M2,
            )
        view = price_lists.set_service_prices(
            _database(request),
            auth,
            service_id,
            rates=_rates(body),
            minimum_charge_pesewas=_amount(body.minimum_charge, "minimum charge"),
            minimum_area_mm2=int(minimum_area * engine.MM2_PER_M2),
        )
    return _draft_out(view)


@router.put("/price-lists/draft/taxes", response_model=DraftOut)
def set_draft_taxes(
    body: TaxesRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> DraftOut:
    with translate_service_errors():
        taxes = [(tax.name, money.parse_percent(tax.rate_percent, what="tax rate")) for tax in body.taxes]
        return _draft_out(price_lists.set_taxes(_database(request), auth, taxes))


@router.post("/price-lists/draft/publish", response_model=PriceListOut)
def publish_draft(
    body: PublishRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> PriceListOut:
    with translate_service_errors():
        return _price_list_out(price_lists.publish(_database(request), auth, revision=body.revision))


@router.post("/price-lists/draft/calculate", response_model=CalculationOut)
def calculate_with_draft(
    body: CalculateRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> CalculationOut:
    with translate_service_errors():
        calculation = price_lists.calculate(_database(request), body.service_id, _price_request(body), use_draft=True)
    return _calculation_out(calculation)


@router.get("/price-lists/{version_id}", response_model=PriceListOut)
def get_price_list(
    version_id: uuid.UUID, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> PriceListOut:
    with translate_service_errors():
        return _price_list_out(price_lists.get_version(_database(request), version_id))


# --- calculation ------------------------------------------------------------------------------------


@router.post("/calculate", response_model=CalculationOut)
def calculate(
    body: CalculateRequest, request: Request, auth: AuthContext = require(Permission.PRICING_VIEW)
) -> CalculationOut:
    """Price one piece of work with the current published price list."""
    with translate_service_errors():
        calculation = price_lists.calculate(_database(request), body.service_id, _price_request(body))
    return _calculation_out(calculation)
