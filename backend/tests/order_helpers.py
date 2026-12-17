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
