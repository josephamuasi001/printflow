"""Settings routes: /api/v1/settings/... (Phase 5: the order-number shop code).

- GET  /settings/order-number-code   orders.manage   (the front desk sees which code numbers use)
- PUT  /settings/order-number-code   settings.manage (Owner/Admin only)

The code is the four letters in PF-2026-FAYA-000001 (owner's choice: FAYA).
It can be changed only while the current year has no orders, so one year's
numbers never mix two codes.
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
from backend.app.services import order_numbers
from backend.app.services import orders as order_service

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
