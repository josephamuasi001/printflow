"""Settings routes: /api/v1/settings/...

- GET  /settings/order-number-code   orders.manage   (the front desk sees which code numbers use)
- PUT  /settings/order-number-code   settings.manage (Owner/Admin only)
- GET  /settings/pricing             pricing.view    (Phase 6: cashiers see their discount limit)
- PUT  /settings/pricing             pricing.manage  (Owner/Admin only)
- GET  /settings/shop-name           public          (S1: the sign-in screen shows the shop's name)
- GET  /settings/shop                authenticated   (S1: any signed-in employee; receipts, MoMo number)
- PUT  /settings/shop                settings.manage (S1: Owner/Admin only)
- GET  /settings/getting-started     settings.manage (S4: the owner's checklist on the dashboard)
- PUT  /settings/getting-started     settings.manage (S4: hide or show that checklist)
- GET  /settings/move-off/destinations settings.manage (M3: the Desktop and USB drives a shop copy can go to)
- POST /settings/move-off            settings.manage (M3: make the checked copy before the shop leaves this PC)

The code is the letters in PF-2026-ACME-000001, chosen by the shop.
It can be changed only while the current year has no orders, so one year's
numbers never mix two codes.

Pricing settings hold the cashier discount limit (owner's decision: 10 % by
default). Percentages travel as text ("10", "12.5"), never as floats.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import authenticated, public, require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.services import getting_started, money, order_numbers, shop_transfer
from backend.app.services import shop as shop_service
from backend.app.services import orders as order_service
from backend.app.services.pricing import settings as pricing_settings

router = APIRouter(prefix="/settings", tags=["settings"])


class OrderNumberCodeOut(BaseModel):
    code: str
    year: int
    # True once this year has orders: the code can no longer be changed this year.
    locked: bool
    example: str


class OrderNumberCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Annotated[str, Field(min_length=1, max_length=20)]


def _out(status: order_numbers.CodeStatus) -> OrderNumberCodeOut:
    return OrderNumberCodeOut(
        code=status.code,
        year=status.year,
        locked=status.locked,
        example=order_numbers.format_number(status.year, status.code, 1),
    )


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


@router.get("/order-number-code", response_model=OrderNumberCodeOut)
def get_order_number_code(request: Request, auth: AuthContext = require(Permission.ORDERS_MANAGE)) -> OrderNumberCodeOut:
    return _out(order_service.get_number_code(_database(request)))


@router.put("/order-number-code", response_model=OrderNumberCodeOut)
def set_order_number_code(
    body: OrderNumberCodeRequest, request: Request, auth: AuthContext = require(Permission.SETTINGS_MANAGE)
) -> OrderNumberCodeOut:
    with translate_service_errors():
        return _out(order_service.set_number_code(_database(request), auth, body.code))


# --- pricing (Phase 6) ---------------------------------------------------------------------


class PricingSettingsOut(BaseModel):
    cashier_discount_limit_basis_points: int
    cashier_discount_limit_percent: str


class PricingSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cashier_discount_limit_percent: Annotated[str, Field(max_length=30)]


def _pricing_out(values: pricing_settings.PricingSettings) -> PricingSettingsOut:
    return PricingSettingsOut(
        cashier_discount_limit_basis_points=values.cashier_discount_limit_bp,
        cashier_discount_limit_percent=money.format_percent(values.cashier_discount_limit_bp),
    )


@router.get("/pricing", response_model=PricingSettingsOut)
def get_pricing_settings(request: Request, auth: AuthContext = require(Permission.PRICING_VIEW)) -> PricingSettingsOut:
    return _pricing_out(pricing_settings.get_settings(_database(request)))


@router.put("/pricing", response_model=PricingSettingsOut)
def set_pricing_settings(
    body: PricingSettingsRequest, request: Request, auth: AuthContext = require(Permission.PRICING_MANAGE)
) -> PricingSettingsOut:
    with translate_service_errors():
        basis_points = money.parse_percent(body.cashier_discount_limit_percent, what="discount limit")
        return _pricing_out(pricing_settings.set_cashier_discount_limit(_database(request), auth, basis_points))


# --- the shop's details (S1) ---------------------------------------------------------------


class ShopNameOut(BaseModel):
    name: str | None


class ShopProfileOut(BaseModel):
    name: str | None
    phone: str | None
    location: str | None
    momo_number: str | None
    momo_name: str | None
    receipt_footer: str | None
    portal_colour: str | None  # D2: the customer page's colour ("#RRGGBB"; null: PrintFlow orange)
    # False until the owner has given the shop's name.
    set_up: bool


class ShopProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(max_length=200)]
    phone: Annotated[str | None, Field(max_length=200)] = None
    location: Annotated[str | None, Field(max_length=400)] = None
    momo_number: Annotated[str | None, Field(max_length=200)] = None
    momo_name: Annotated[str | None, Field(max_length=200)] = None
    receipt_footer: Annotated[str | None, Field(max_length=600)] = None
    portal_colour: Annotated[str | None, Field(max_length=20)] = None


def _shop_out(profile: shop_service.ShopProfile) -> ShopProfileOut:
    return ShopProfileOut(
        name=profile.name,
        phone=profile.phone,
        location=profile.location,
        momo_number=profile.momo_number,
        momo_name=profile.momo_name,
        receipt_footer=profile.receipt_footer,
        portal_colour=profile.portal_colour,
        set_up=profile.is_set_up,
    )


@router.get("/shop-name", response_model=ShopNameOut, dependencies=[public()])
def get_shop_name(request: Request) -> ShopNameOut:
    """Before anyone signs in: only the name, for the sign-in screen."""
    return ShopNameOut(name=shop_service.get_profile(_database(request)).name)


@router.get("/shop", response_model=ShopProfileOut)
def get_shop(request: Request, auth: AuthContext = authenticated()) -> ShopProfileOut:
    return _shop_out(shop_service.get_profile(_database(request)))


@router.put("/shop", response_model=ShopProfileOut)
def set_shop(body: ShopProfileRequest, request: Request, auth: AuthContext = require(Permission.SETTINGS_MANAGE)) -> ShopProfileOut:
    with translate_service_errors():
        profile = shop_service.clean_profile(**body.model_dump())
        return _shop_out(shop_service.update_profile(_database(request), auth, profile))


# --- the owner's getting-started list (S4) ------------------------------------------------


class GettingStartedStepOut(BaseModel):
    key: str
    done: bool
    optional: bool


class GettingStartedOut(BaseModel):
    steps: list[GettingStartedStepOut]
    hidden: bool
    complete: bool
    prices_drafted: bool


class GettingStartedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hidden: StrictBool


def _getting_started_out(status: getting_started.GettingStarted) -> GettingStartedOut:
    return GettingStartedOut(
        steps=[GettingStartedStepOut(key=step.key, done=step.done, optional=step.optional) for step in status.steps],
        hidden=status.hidden,
        complete=status.complete,
        prices_drafted=status.prices_drafted,
    )


@router.get("/getting-started", response_model=GettingStartedOut)
def get_getting_started(request: Request, auth: AuthContext = require(Permission.SETTINGS_MANAGE)) -> GettingStartedOut:
    return _getting_started_out(getting_started.get_status(_database(request)))


@router.put("/getting-started", response_model=GettingStartedOut)
def set_getting_started(
    body: GettingStartedRequest, request: Request, auth: AuthContext = require(Permission.SETTINGS_MANAGE)
) -> GettingStartedOut:
    with translate_service_errors():
        return _getting_started_out(getting_started.set_hidden(_database(request), auth, body.hidden))


# --- moving the shop off this PC (M3) -----------------------------------------------------


class DestinationOut(BaseModel):
    id: str
    label: str


class DestinationsOut(BaseModel):
    destinations: list[DestinationOut]


class MoveOffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: Annotated[str, Field(min_length=1, max_length=20)]
    password: Annotated[SecretStr, Field(min_length=1, max_length=1024)]
    confirm_name: Annotated[str, Field(max_length=200)]


class MoveOffOut(BaseModel):
    # Where the copy is: the desktop app checks it again and removes the shop.
    copy_path: str
    files: int
    bytes: int


@router.get("/move-off/destinations", response_model=DestinationsOut)
def move_off_destinations(request: Request, auth: AuthContext = require(Permission.SETTINGS_MANAGE)) -> DestinationsOut:
    return DestinationsOut(
        destinations=[DestinationOut(id=d.id, label=d.label) for d in shop_transfer.destinations()]
    )


@router.post("/move-off", response_model=MoveOffOut)
def move_off(body: MoveOffRequest, request: Request, auth: AuthContext = require(Permission.SETTINGS_MANAGE)) -> MoveOffOut:
    with translate_service_errors():
        result = shop_transfer.export_copy(
            request.app.state.settings,
            _database(request),
            auth,
            destination_id=body.destination,
            password=body.password.get_secret_value(),
            confirm_name=body.confirm_name,
        )
    return MoveOffOut(copy_path=str(result.path), files=result.files, bytes=result.bytes)
