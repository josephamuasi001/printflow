"""Settings routes: /api/v1/settings/...

- GET  /settings/order-number-code   orders.manage   (the front desk sees which code numbers use)
- PUT  /settings/order-number-code   settings.manage (Owner/Admin only)
- GET  /settings/pricing             pricing.view    (Phase 6: cashiers see their discount limit)
- PUT  /settings/pricing             pricing.manage  (Owner/Admin only)

The code is the four letters in PF-2026-FAYA-000001 (owner's choice: FAYA).
It can be changed only while the current year has no orders, so one year's
numbers never mix two codes.

Pricing settings hold the cashier discount limit (owner's decision: 10 % by
default). Percentages travel as text ("10", "12.5"), never as floats.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.services import money, order_numbers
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
