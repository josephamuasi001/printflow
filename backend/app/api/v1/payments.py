"""Staff payment recording and receipt issuance (Phase 9)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from backend.app.api.v1.documents import EmployeeRef, _database, _no_store
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.models.payment import Payment
from backend.app.services import payments
from backend.app.services.money import format_amount

router = APIRouter(prefix="/payments", tags=["payments"])

PaymentMethod = Literal["cash", "mobile_money", "bank_transfer"]
METHOD_LABELS = {
    "cash": "Cash",
    "mobile_money": "Mobile Money",
    "bank_transfer": "Bank transfer",
}


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PaymentOrderOut(_Out):
    order_id: uuid.UUID
    order_number: str
    status: str
    customer_name: str | None
    total_pesewas: int | None
    paid_pesewas: int
    balance_due_pesewas: int | None


class PaymentEntryOut(_Out):
    id: uuid.UUID
    method: PaymentMethod
    method_label: str
    received_pesewas: int
    received: str
    change_pesewas: int
    change: str
    applied_pesewas: int
    applied: str
    balance_after_pesewas: int
    balance_after: str
    receipt_number: str
    employee: EmployeeRef
    created_at: datetime
    # T4: the Mobile Money transaction ID (or bank reference); null for cash
    # and for payments recorded before 0.7.0.
    transaction_id: str | None = None
    # A1: checked / not_found / awaiting_check / not_handed_over.
    money_state: Literal["checked", "not_found", "awaiting_check", "not_handed_over"] = "checked"


class PaymentHistoryOut(_Out):
    order: PaymentOrderOut
    payments: list[PaymentEntryOut]
    # A1: paid money is confirmed only when the Owner/Admin has checked it.
    money_state: Literal["checked", "not_found", "awaiting_check"] | None = None


class PaymentPageOut(_Out):
    orders: list[PaymentOrderOut]
    total: int
    limit: int
    offset: int


class RecordPaymentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: PaymentMethod
    amount: Annotated[StrictStr, Field(min_length=1, max_length=12)]
    idempotency_key: uuid.UUID
    # G5: the balance the screen showed; a different current balance gives 409.
    expected_balance_pesewas: Annotated[int, Field(strict=True, ge=0, le=10**12)] | None = None
    # T4: required for Mobile Money (from the MoMo message), optional for bank transfers.
    transaction_id: Annotated[str, Field(max_length=60)] | None = None


class ReceiptOut(_Out):
    receipt_number: str
    order_number: str
    order_status: str
    customer_name: str | None
    employee_name: str
    method: PaymentMethod
    method_label: str
    received_pesewas: int
    received: str
    change_pesewas: int
    change: str
    applied_pesewas: int
    applied: str
    total_pesewas: int
    total: str
    balance_before_pesewas: int
    balance_before: str
    balance_after_pesewas: int
    balance_after: str
    # T4: the MoMo transaction ID (or bank reference), so the customer can match it.
    transaction_id: str | None = None
    created_at: datetime


def _entry_out(entry: payments.PaymentEntry) -> PaymentEntryOut:
    payment = entry.payment
    return PaymentEntryOut(
        id=payment.id,
        method=payment.method,
        method_label=METHOD_LABELS[payment.method],
        received_pesewas=payment.received_pesewas,
        received=format_amount(payment.received_pesewas),
        change_pesewas=payment.change_pesewas,
        change=format_amount(payment.change_pesewas),
        applied_pesewas=payment.applied_pesewas,
        applied=format_amount(payment.applied_pesewas),
        balance_after_pesewas=payment.balance_after_pesewas,
        balance_after=format_amount(payment.balance_after_pesewas),
        receipt_number=payment.receipt_number,
        employee=EmployeeRef(id=payment.employee_id, full_name=entry.employee_name),
        transaction_id=payment.transaction_id,
        created_at=payment.created_at,
        money_state=entry.money_state,  # type: ignore[arg-type]
    )


def _history_out(history: payments.PaymentHistory) -> PaymentHistoryOut:
    return PaymentHistoryOut(
        order=PaymentOrderOut.model_validate(history.order),
        payments=[_entry_out(entry) for entry in history.payments],
        money_state=history.money_state,  # type: ignore[arg-type]
    )


@router.get("/orders", response_model=PaymentPageOut)
def list_orders_due(
    request: Request,
    response: Response,
    q: Annotated[str | None, Query(max_length=payments.SEARCH_MAX_LENGTH)] = None,
    limit: Annotated[int, Query(ge=1, le=payments.MAX_PAGE_SIZE)] = payments.DEFAULT_PAGE_SIZE,
    offset: Annotated[int, Query(ge=0)] = 0,
    auth: AuthContext = require(Permission.PAYMENTS_RECORD),
) -> PaymentPageOut:
    _no_store(response)
    with translate_service_errors():
        page = payments.list_orders_due(_database(request), auth, query=q, limit=limit, offset=offset)
    return PaymentPageOut(
        orders=[PaymentOrderOut.model_validate(order) for order in page.orders],
        total=page.total,
        limit=limit,
        offset=offset,
    )


@router.get("/orders/{order_id}", response_model=PaymentHistoryOut)
def get_order_payments(
    order_id: Annotated[uuid.UUID, Path_()],
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PAYMENTS_RECORD),
) -> PaymentHistoryOut:
    _no_store(response)
    with translate_service_errors():
        result = payments.get_order_payments(_database(request), auth, order_id)
    return _history_out(result)


@router.post("/orders/{order_id}", response_model=PaymentHistoryOut, status_code=201)
def record_payment(
    order_id: Annotated[uuid.UUID, Path_()],
    body: RecordPaymentBody,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PAYMENTS_RECORD),
) -> PaymentHistoryOut:
    _no_store(response)
    with translate_service_errors():
        result = payments.record_payment(
            _database(request),
            auth,
            order_id,
            method=body.method,
            amount=body.amount,
            idempotency_key=body.idempotency_key,
            expected_balance_pesewas=body.expected_balance_pesewas,
            transaction_id=body.transaction_id,
        )
    return _history_out(result)


@router.post("/{payment_id}/receipt", response_model=ReceiptOut)
def issue_receipt(
    payment_id: Annotated[uuid.UUID, Path_()],
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.RECEIPTS_ISSUE),
) -> ReceiptOut:
    _no_store(response)
    with translate_service_errors():
        receipt = payments.issue_receipt(_database(request), auth, payment_id)
    payment = receipt.payment
    applied_before = payment.balance_after_pesewas + payment.applied_pesewas
    return ReceiptOut(
        receipt_number=payment.receipt_number,
        order_number=receipt.order.order_number,
        order_status=receipt.order.status,
        customer_name=receipt.customer_name,
        employee_name=receipt.employee_name,
        method=payment.method,
        method_label=METHOD_LABELS[payment.method],
        received_pesewas=payment.received_pesewas,
        received=format_amount(payment.received_pesewas),
        change_pesewas=payment.change_pesewas,
        change=format_amount(payment.change_pesewas),
        applied_pesewas=payment.applied_pesewas,
        applied=format_amount(payment.applied_pesewas),
        total_pesewas=receipt.order.total_pesewas or 0,
        total=format_amount(receipt.order.total_pesewas or 0),
        balance_before_pesewas=applied_before,
        balance_before=format_amount(applied_before),
        balance_after_pesewas=payment.balance_after_pesewas,
        balance_after=format_amount(payment.balance_after_pesewas),
        transaction_id=payment.transaction_id,
        created_at=payment.created_at,
    )
