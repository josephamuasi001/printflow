"""Employee management routes: /api/v1/employees/... (Owner/Admin only).

Every route requires ``employees.manage``. The service layer checks the
acting admin again inside each transaction (see services/employees.py).
Responses never contain password hashes, tokens or recovery codes.

I2 pictures: the Owner/Admin sets, shows and removes anyone's picture
(PUT/GET/DELETE /employees/{id}/picture). The upload is the raw PNG or
JPEG (Content-Length required, at most 5 MB); it is redrawn as a 256 x 256
PNG and never stored as sent. Employees see their own picture through
/auth/me/picture.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, SecretStr
from starlette.requests import ClientDisconnect

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth import policy
from backend.app.auth.dependencies import require
from backend.app.auth.roles import ROLE_LABELS, Permission, Role
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services import employee_photos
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
    # I2: a short fingerprint of the picture (null: no picture, initials shown).
    photo_version: str | None = None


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


def _out(employee: Employee, photo_version: str | None = None) -> EmployeeAdminOut:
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
        photo_version=photo_version,
    )


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


MANAGE = Permission.EMPLOYEES_MANAGE


@router.get("", response_model=EmployeeListResponse)
def list_employees(request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeListResponse:
    database = _database(request)
    versions = employee_photos.photo_versions(database)
    return EmployeeListResponse(employees=[_out(e, versions.get(e.id)) for e in employee_service.list_employees(database)])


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
    return _with_version(_database(request), employee)


@router.patch("/{employee_id}", response_model=EmployeeAdminOut)
def update_employee(
    employee_id: uuid.UUID, body: UpdateEmployeeRequest, request: Request, auth: AuthContext = require(MANAGE)
) -> EmployeeAdminOut:
    with translate_service_errors():
        employee = employee_service.update_employee(
            _database(request), auth, employee_id, full_name=body.full_name, role=body.role
        )
    return _with_version(_database(request), employee)


@router.post("/{employee_id}/reset-password", response_model=EmployeeAdminOut)
def reset_password(
    employee_id: uuid.UUID, body: ResetPasswordRequest, request: Request, auth: AuthContext = require(MANAGE)
) -> EmployeeAdminOut:
    with translate_service_errors():
        employee = employee_service.reset_password(
            _database(request), auth, employee_id, temporary_password=body.temporary_password.get_secret_value()
        )
    return _with_version(_database(request), employee)


@router.post("/{employee_id}/deactivate", response_model=EmployeeAdminOut)
def deactivate(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    with translate_service_errors():
        return _with_version(_database(request), employee_service.deactivate(_database(request), auth, employee_id))


@router.post("/{employee_id}/reactivate", response_model=EmployeeAdminOut)
def reactivate(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    with translate_service_errors():
        return _with_version(_database(request), employee_service.reactivate(_database(request), auth, employee_id))


@router.post("/{employee_id}/unlock", response_model=EmployeeAdminOut)
def unlock(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    with translate_service_errors():
        return _with_version(_database(request), employee_service.unlock(_database(request), auth, employee_id))


# --- I2: pictures ---------------------------------------------------------------------------------


async def _picture_body(request: Request) -> bytes:
    """The raw picture, at most 5 MB, with its exact size announced."""
    raw = request.headers.get("content-length")
    if "transfer-encoding" in request.headers or raw is None or not raw.isascii() or not raw.isdigit():
        raise ApiError(411, "Send the picture with its exact size (Content-Length).", code="length_required")
    size = int(raw)
    if size == 0:
        raise ApiError(422, "The picture is empty.", code="empty_file")
    if size > employee_photos.UPLOAD_MAX_BYTES:
        raise ApiError(413, "The picture is larger than 5 MB.", code="file_too_large")
    body = bytearray()
    try:
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > size:
                raise ApiError(400, "The picture is larger than announced.", code="size_mismatch")
    except ClientDisconnect:
        raise ApiError(400, "The upload was interrupted.", code="upload_interrupted") from None
    if len(body) != size:
        raise ApiError(400, "The upload was incomplete.", code="upload_interrupted")
    return bytes(body)


def _picture_response(png: bytes | None) -> Response:
    if png is None:
        raise ApiError(404, "No picture.", code="not_found")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


def _with_version(database: Database, employee: Employee) -> EmployeeAdminOut:
    with database.read() as session:
        return _out(employee, employee_photos.photo_version(session, employee.id))


@router.put("/{employee_id}/picture", response_model=EmployeeAdminOut)
async def set_picture(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    data = await _picture_body(request)
    database = _database(request)
    with translate_service_errors():
        # Redrawing the picture takes a moment: off the event loop.
        employee = await anyio.to_thread.run_sync(employee_photos.set_photo, database, auth, employee_id, data)
    return _with_version(database, employee)


@router.get("/{employee_id}/picture")
def get_picture(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> Response:
    return _picture_response(employee_photos.read_photo(_database(request), employee_id))


@router.delete("/{employee_id}/picture", response_model=EmployeeAdminOut)
def remove_picture(employee_id: uuid.UUID, request: Request, auth: AuthContext = require(MANAGE)) -> EmployeeAdminOut:
    database = _database(request)
    with translate_service_errors():
        employee = employee_photos.remove_photo(database, auth, employee_id)
    return _with_version(database, employee)
