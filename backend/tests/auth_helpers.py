"""Helpers for authentication tests.

Milestone 1 has no employee-management API yet (Milestone 2), so tests add
cashiers and operators directly to the database here.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select

from backend.app.auth import passwords
from backend.app.auth.sessions import SESSION_HEADER
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.types import new_id
from backend.app.models.audit_log import AuditLog
from backend.app.models.employee import Employee
from backend.tests.conftest import AUTH_HEADERS

OWNER_USERNAME = "owner"
OWNER_NAME = "Abena Mensah"
OWNER_PASSWORD = "Kente-weaver-Accra-42"
STAFF_PASSWORD = "Bright-copier-Tema-77"


def session_headers(token: str) -> dict[str, str]:
    return {**AUTH_HEADERS, SESSION_HEADER: token}


def do_setup(client: TestClient, **overrides: str) -> Response:
    body = {"username": OWNER_USERNAME, "full_name": OWNER_NAME, "password": OWNER_PASSWORD, **overrides}
    return client.post("/api/v1/auth/setup", json=body, headers=AUTH_HEADERS)


def setup_owner(client: TestClient) -> dict[str, Any]:
    response = do_setup(client)
    assert response.status_code == 200, response.text
    return dict(response.json())


def do_login(client: TestClient, username: str, password: str) -> Response:
    return client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}, headers=AUTH_HEADERS
    )


def login_token(client: TestClient, username: str, password: str) -> str:
    response = do_login(client, username, password)
    assert response.status_code == 200, response.text
    return str(response.json()["session_token"])


def add_employee(
    database: Database,
    username: str,
    *,
    role: str = "cashier",
    password: str = STAFF_PASSWORD,
    full_name: str = "Kwame Boateng",
    must_change_password: bool = False,
    archived: bool = False,
    params: passwords.ScryptParams | None = None,
) -> uuid.UUID:
    password_hash = passwords.hash_secret(password, params)
    with database.transaction() as session:
        now = clock.utc_now()
        employee = Employee(
            id=new_id(),
            username=username,
            full_name=full_name,
            role=role,
            password_hash=password_hash,
            must_change_password=must_change_password,
            password_changed_at=now,
            archived_at=now if archived else None,
        )
        session.add(employee)
    return employee.id


def get_employee(database: Database, employee_id: uuid.UUID) -> Employee:
    with database.read() as session:
        employee = session.get(Employee, employee_id)
    assert employee is not None
    return employee


def audit_rows(database: Database, action: str | None = None) -> list[AuditLog]:
    with database.read() as session:
        query = select(AuditLog).order_by(AuditLog.occurred_at, AuditLog.id)
        if action is not None:
            query = query.where(AuditLog.action == action)
        return list(session.scalars(query))


def details_of(row: AuditLog) -> dict[str, Any]:
    return dict(json.loads(row.details)) if row.details else {}


def without_request_id(body: dict[str, Any]) -> dict[str, Any]:
    error = dict(body["error"])
    error.pop("request_id", None)
    return {"error": error}
