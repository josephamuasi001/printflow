"""Customer routes: /api/v1/customers/... (Phase 5).

Viewing needs ``customers.view``; changes need ``customers.manage``. Both are
held by Owner/Admin and Cashier/Front desk; operators have neither, so every
route here answers 403 for them.

Customer names and phone numbers are personal data:
- responses are marked ``Cache-Control: no-store``;
- the search text travels in the query string, which the request log never
  records (core/request_logging.py);
- validation errors never echo submitted values (core/errors.py).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.orders import OrderListResponse, list_response
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.models.customer import FULL_NAME_MAX_LENGTH, PHONE_MAX_LENGTH, Customer
from backend.app.services import customers as customer_service
from backend.app.services import orders as order_service

router = APIRouter(prefix="/customers", tags=["customers"])

VIEW = Permission.CUSTOMERS_VIEW
MANAGE = Permission.CUSTOMERS_MANAGE

# Generous transport limits; the service applies the exact rules with clear messages.
NameField = Annotated[str, Field(min_length=1, max_length=FULL_NAME_MAX_LENGTH * 2)]
PhoneField = Annotated[str, Field(min_length=1, max_length=PHONE_MAX_LENGTH * 2)]


class CustomerOut(BaseModel):
    id: uuid.UUID
    full_name: str
    phone: str
    is_active: bool
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class SamePhoneCustomer(BaseModel):
    id: uuid.UUID
    full_name: str
    phone: str


class CustomerListResponse(BaseModel):
    customers: list[CustomerOut]
    total: int
    limit: int
    offset: int


class CustomerSaveResponse(BaseModel):
    customer: CustomerOut
    # Other active customers with the same number. A hint, never an error:
    # different customers may share a phone number.
    same_phone: list[SamePhoneCustomer]


class CreateCustomerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: NameField
    phone: PhoneField


class UpdateCustomerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: NameField | None = None
    phone: PhoneField | None = None


def _out(customer: Customer) -> CustomerOut:
    return CustomerOut(
        id=customer.id,
        full_name=customer.full_name,
        phone=customer.phone,
        is_active=not customer.is_archived,
        archived_at=customer.archived_at,
        created_at=customer.created_at,
        updated_at=customer.updated_at,
    )


def _saved(customer: Customer, same_phone: list[Customer]) -> CustomerSaveResponse:
    return CustomerSaveResponse(
        customer=_out(customer),
        same_phone=[SamePhoneCustomer(id=c.id, full_name=c.full_name, phone=c.phone) for c in same_phone],
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


@router.get("", response_model=CustomerListResponse)
def list_customers(
    request: Request,
    response: Response,
    q: Annotated[str | None, Query(max_length=customer_service.SEARCH_MAX_LENGTH)] = None,
    include_archived: bool = False,
    limit: Annotated[int, Query(ge=1, le=customer_service.MAX_PAGE_SIZE)] = customer_service.DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    auth: AuthContext = require(VIEW),
) -> CustomerListResponse:
    _no_store(response)
    page = customer_service.search_customers(
        _database(request), query=q, include_archived=include_archived, limit=limit, offset=offset
    )
    return CustomerListResponse(
        customers=[_out(c) for c in page.customers], total=page.total, limit=limit, offset=offset
    )


@router.post("", response_model=CustomerSaveResponse, status_code=201)
def create_customer(
    body: CreateCustomerRequest, request: Request, response: Response, auth: AuthContext = require(MANAGE)
) -> CustomerSaveResponse:
    _no_store(response)
    with translate_service_errors():
        customer, same = customer_service.create_customer(
            _database(request), auth, full_name=body.full_name, phone=body.phone
        )
    return _saved(customer, same)


@router.get("/{customer_id}", response_model=CustomerOut)
def get_customer(
    customer_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(VIEW)
) -> CustomerOut:
    _no_store(response)
    with translate_service_errors():
        return _out(customer_service.get_customer(_database(request), customer_id))


@router.patch("/{customer_id}", response_model=CustomerSaveResponse)
def update_customer(
    customer_id: uuid.UUID,
    body: UpdateCustomerRequest,
    request: Request,
    response: Response,
    auth: AuthContext = require(MANAGE),
) -> CustomerSaveResponse:
    _no_store(response)
    with translate_service_errors():
        customer, same = customer_service.update_customer(
            _database(request), auth, customer_id, full_name=body.full_name, phone=body.phone
        )
    return _saved(customer, same)


@router.post("/{customer_id}/archive", response_model=CustomerOut)
def archive_customer(
    customer_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(MANAGE)
) -> CustomerOut:
    _no_store(response)
    with translate_service_errors():
        return _out(customer_service.archive_customer(_database(request), auth, customer_id))


@router.post("/{customer_id}/unarchive", response_model=CustomerOut)
def unarchive_customer(
    customer_id: uuid.UUID, request: Request, response: Response, auth: AuthContext = require(MANAGE)
) -> CustomerOut:
    _no_store(response)
    with translate_service_errors():
        return _out(customer_service.unarchive_customer(_database(request), auth, customer_id))


@router.get("/{customer_id}/orders", response_model=OrderListResponse, response_model_exclude_unset=True)
def customer_orders(
    customer_id: uuid.UUID,
    request: Request,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=order_service.MAX_PAGE_SIZE)] = order_service.DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    auth: AuthContext = require(Permission.ORDERS_VIEW_ALL),
) -> OrderListResponse:
    """A customer's order history, newest first (all statuses)."""
    _no_store(response)
    database = _database(request)
    with translate_service_errors():
        order_service.ensure_customer_exists(database, customer_id)
        page = order_service.list_orders(
            database, auth.permissions, customer_id=customer_id, limit=limit, offset=offset
        )
    return list_response(page, auth.permissions, limit, offset)
