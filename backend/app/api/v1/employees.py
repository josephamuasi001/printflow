"""Employee management routes: /api/v1/employees/... (Owner/Admin only).

Every route requires ``employees.manage``. The service layer checks the
acting admin again inside each transaction (see services/employees.py).
Responses never contain password hashes, tokens or recovery codes.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, SecretStr

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth import policy
from backend.app.auth.dependencies import require
from backend.app.auth.roles import ROLE_LABELS, Permission, Role
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services import employees as employee_service

router = APIRouter(prefix="/employees", tags=["employees"])

RoleName = Literal["admin", "cashier", "operator"]
Password = Annotated[SecretStr, Field(min_length=1, max_length=policy.PASSWORD_MAX_LENGTH)]


class EmployeeAdminOut(BaseModel):
    id: uuid.UUID
    username: str
    full_name: str
    role: str
    role_label: str
    is_active: bool
    is_locked: bool
    locked_until: datetime | None
    must_change_password: bool
    last_login_at: datetime | None
    created_at: datetime
    archived_at: datetime | None


class EmployeeListResponse(BaseModel):
    employees: list[EmployeeAdminOut]


class CreateEmployeeRequest(BaseModel):
    username: Annotated[str, Field(min_length=1, max_length=64)]
    full_name: Annotated[str, Field(min_length=1, max_length=200)]
    role: RoleName
    temporary_password: Password


class UpdateEmployeeRequest(BaseModel):
    full_name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    role: RoleName | None = None


class ResetPasswordRequest(BaseModel):
    temporary_password: Password


def _out(employee: Employee) -> EmployeeAdminOut:
    now = clock.utc_now()
    return EmployeeAdminOut(
        id=employee.id,
        username=employee.username,
        full_name=employee.full_name,
        role=employee.role,
        role_label=ROLE_LABELS.get(Role(employee.role), employee.role),
        is_active=not employee.is_archived,
        is_locked=employee.is_locked(now),
        locked_until=employee.locked_until if employee.is_locked(now) else None,
        must_change_password=employee.must_change_password,
        last_login_at=employee.last_login_at,
        created_at=employee.created_at,
        archived_at=employee.archived_at,
    )


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


MANAGE = Permission.EMPLOYEES_MANAGE


@router.get("", response_model=EmployeeListResponse)
def list_employees(request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeListResponse:
    return EmployeeListResponse(employees=[_out(e) for e in employee_service.list_employees(_database(request))])


@router.post("", response_model=EmployeeAdminOut, status_code=201)
def create_employee(
    body: CreateEmployeeRequest, request: Request, auth: AuthContext = require(MANAGE)
) -> EmployeeAdminOut:
    with translate_service_errors():
        employee = employee_service.create_employee(
            _database(request),
            auth,
            username=body.username,
            full_name=body.full_name,
            role=body.role,
            temporary_password=body.temporary_password.get_secret_value(),
        )
    return _out(employee)


@router.patch("/{employee_id}", response_model=EmployeeAdminOut)
def update_employee(
    employee_id: uuid.UUID, body: UpdateEmployeeRequest, request: Request, auth: AuthContext = require(MANAGE)
) -> EmployeeAdminOut:
    with translate_service_errors():
        employee = employee_service.update_employee(
            _database(request), auth, employee_id, full_name=body.full_name, role=body.role
        )
    return _out(employee)


@router.post("/{employee_id}/reset-password", response_model=EmployeeAdminOut)
def reset_password(
    employee_id: uuid.UUID, body: ResetPasswordRequest, request: Request, auth: AuthContext = require(MANAGE)
) -> EmployeeAdminOut:
    with translate_service_errors():
        employee = employee_service.reset_password(
            _database(request), auth, employee_id, temporary_password=body.temporary_password.get_secret_value()
        )
    return _out(employee)


@router.post("/{employee_id}/deactivate", response_model=EmployeeAdminOut)
def deactivate(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    with translate_service_errors():
        return _out(employee_service.deactivate(_database(request), auth, employee_id))


@router.post("/{employee_id}/reactivate", response_model=EmployeeAdminOut)
def reactivate(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    with translate_service_errors():
        return _out(employee_service.reactivate(_database(request), auth, employee_id))


@router.post("/{employee_id}/unlock", response_model=EmployeeAdminOut)
def unlock(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    with translate_service_errors():
        return _out(employee_service.unlock(_database(request), auth, employee_id))
