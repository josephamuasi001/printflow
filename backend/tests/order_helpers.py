"""Helpers for order tests: staff of every role, customers and orders via the API."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select

from backend.app.db.session import Database
from backend.app.models.order_event import OrderEvent
from backend.tests.auth_helpers import STAFF_PASSWORD, add_employee, login_token, session_headers, setup_owner

ORDERS = "/api/v1/orders"
CUSTOMERS = "/api/v1/customers"

# Owner's example: Document A, 2 copies, B/W; Document B, 1 copy, colour.
TWO_LINES: list[dict[str, Any]] = [
    {"description": "Document A", "copies": 2, "colour_mode": "black_white"},
    {"description": "Document B", "copies": 1, "colour_mode": "colour"},
]


@dataclass
class Person:
    id: uuid.UUID
    headers: dict[str, str]


@dataclass
class Staff:
    owner: Person
    cashier: Person
    operator: Person


@pytest.fixture
def skip_complete_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """Switch off G5's "printed and fully paid" rule for Complete. Only for
    tests about status moves, history, editing or visibility, whose orders
    are unpriced on purpose. The rule itself is tested in test_order_checkout.py."""
    from backend.app.services import orders as order_service

    monkeypatch.setattr(order_service, "_check_complete", lambda session, order: None)


@pytest.fixture
def staff(client: TestClient, database: Database) -> Staff:
    body = setup_owner(client)
    owner = Person(uuid.UUID(body["employee"]["id"]), session_headers(body["session_token"]))
    cashier_id = add_employee(database, "kofi", role="cashier", full_name="Kofi Mensah")
    operator_id = add_employee(database, "esi", role="operator", full_name="Esi Asante")
    return Staff(
        owner=owner,
        cashier=Person(cashier_id, session_headers(login_token(client, "kofi", STAFF_PASSWORD))),
        operator=Person(operator_id, session_headers(login_token(client, "esi", STAFF_PASSWORD))),
    )


def new_customer(client: TestClient, who: Person, full_name: str = "Ama Owusu", phone: str = "024 123 4567") -> str:
    response = client.post(CUSTOMERS, json={"full_name": full_name, "phone": phone}, headers=who.headers)
    assert response.status_code == 201, response.text
    return str(response.json()["customer"]["id"])


def post_order(client: TestClient, who: Person, **body: Any) -> Response:
    payload: dict[str, Any] = {"lines": TWO_LINES, **body}
    return client.post(ORDERS, json=payload, headers=who.headers)


def new_order(client: TestClient, who: Person, **body: Any) -> dict[str, Any]:
    response = post_order(client, who, **body)
    assert response.status_code == 201, response.text
    return dict(response.json())


def move(client: TestClient, who: Person, order: dict[str, Any], to_status: str, reason: str | None = None) -> Response:
    body: dict[str, Any] = {"to_status": to_status, "version": order["version"]}
    if reason is not None:
        body["reason"] = reason
    return client.post(f"{ORDERS}/{order['id']}/status", json=body, headers=who.headers)


def moved(client: TestClient, who: Person, order: dict[str, Any], to_status: str, reason: str | None = None) -> dict[str, Any]:
    response = move(client, who, order, to_status, reason)
    assert response.status_code == 200, response.text
    return dict(response.json())


def get(client: TestClient, who: Person, order: dict[str, Any]) -> Response:
    return client.get(f"{ORDERS}/{order['id']}", headers=who.headers)


def error_code(response: Response) -> tuple[int, str]:
    return response.status_code, str(response.json()["error"]["code"])


def events(database: Database, order_id: str | None = None) -> list[OrderEvent]:
    with database.read() as session:
        query = select(OrderEvent).order_by(OrderEvent.occurred_at, OrderEvent.id)
        if order_id is not None:
            query = query.where(OrderEvent.order_id == uuid.UUID(order_id))
        return list(session.scalars(query))


def details(event: OrderEvent) -> dict[str, Any]:
    return dict(json.loads(event.details)) if event.details else {}


CASH_SHIFTS = "/api/v1/cash-shifts"


def open_shift(client: TestClient, who: Any, opening_float: str = "0.00") -> None:
    """T4: cash needs an open shift. Start one for ``who`` unless it is already open."""
    response = client.post(CASH_SHIFTS, json={"opening_float": opening_float}, headers=who.headers)
    if response.status_code == 409 and response.json()["error"]["code"] == "shift_open":
        return
    if response.status_code == 403:  # not allowed to take money: the payment itself will say so
        return
    assert response.status_code == 201, response.text


MONEY = "/api/v1/money"


def hand_over(client: TestClient, who: Any, employee_id: str | None = None) -> dict[str, Any]:
    """A1: ``who`` hands over their money (or, as Owner/Admin, someone else's)."""
    body = {} if employee_id is None else {"employee_id": employee_id}
    response = client.post(f"{MONEY}/handovers", json=body, headers=who.headers)
    assert response.status_code == 201, response.text
    return response.json()


def check_handover(
    client: TestClient,
    admin: Any,
    handover_id: str,
    counted_cash: str | None,
    *,
    not_found: tuple[str, ...] = (),
    note: str | None = None,
) -> Response:
    """A1: the admin's check. Every MoMo / bank payment is marked found unless in ``not_found``."""
    handover = client.get(f"{MONEY}/handovers/{handover_id}", headers=admin.headers)
    assert handover.status_code == 200, handover.text
    items = [
        {"payment_id": p["id"], "found": p["id"] not in not_found}
        for p in handover.json()["payments"]
        if p["method"] != "cash"
    ]
    body: dict[str, Any] = {"items": items}
    if counted_cash is not None:
        body["counted_cash"] = counted_cash
    if note is not None:
        body["note"] = note
    return client.post(f"{MONEY}/handovers/{handover_id}/check", json=body, headers=admin.headers)


def momo_id() -> str:
    """T4: a fresh MoMo transaction ID (required and unique)."""
    return "MM" + uuid.uuid4().hex[:12].upper()


def payment_body(client: TestClient, who: Any, method: str, amount: str, **extra: Any) -> dict[str, Any]:
    """A payment request as staff would send it: a shift for cash, an ID for MoMo."""
    body: dict[str, Any] = {"method": method, "amount": amount, "idempotency_key": str(uuid.uuid4()), **extra}
    if method == "cash":
        open_shift(client, who)
    elif method == "mobile_money":
        body.setdefault("transaction_id", momo_id())
    return body
