"""Authentication routes: /api/v1/auth/...

All handlers are plain ``def`` functions on purpose: FastAPI runs them in a
worker thread, so the slow scrypt work never blocks the event loop (and
backend/app/auth/passwords.py refuses to run on the event loop at all).

Responses that carry a session token or a recovery code are marked
``Cache-Control: no-store``. A recovery code appears in exactly two
responses: first-run setup, and a successful recovery (which uses up the old
code and issues a new one). No other route can return it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth import policy
from backend.app.auth.dependencies import authenticated, public
from backend.app.auth.roles import ROLE_LABELS, Role
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.services import auth as auth_service
from backend.app.services import employee_photos
from backend.app.services import order_numbers
from backend.app.services import shop as shop_service

router = APIRouter(prefix="/auth", tags=["auth"])

# Request size limits (technical, not business rules). Anything longer is a
# 422 that reveals nothing about accounts.
_USERNAME_INPUT_MAX = 64
_NAME_INPUT_MAX = 200

Password = Annotated[SecretStr, Field(min_length=1, max_length=policy.PASSWORD_MAX_LENGTH)]


# --- Request and response models ------------------------------------------------


class ShopSetupRequest(BaseModel):
    """The "Create your shop" steps. The same limits as Settings -> Shop details."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(max_length=200)]
    phone: Annotated[str | None, Field(max_length=200)] = None
    location: Annotated[str | None, Field(max_length=400)] = None
    momo_number: Annotated[str | None, Field(max_length=200)] = None
    momo_name: Annotated[str | None, Field(max_length=200)] = None
    order_code: Annotated[str, Field(max_length=20)]
    starter_catalogue: bool = False


class SetupRequest(BaseModel):
    username: Annotated[str, Field(min_length=1, max_length=_USERNAME_INPUT_MAX)]
    full_name: Annotated[str, Field(min_length=1, max_length=_NAME_INPUT_MAX)]
    password: Password
    # Sent by the setup screen. Optional so an install can still be set up
    # without it; the owner then adds the details in Settings.
    shop: ShopSetupRequest | None = None


class LoginRequest(BaseModel):
    username: Annotated[str, Field(min_length=1, max_length=_USERNAME_INPUT_MAX)]
    password: Password


class ChangePasswordRequest(BaseModel):
    current_password: Password
    new_password: Password


class ChangePasswordResponse(BaseModel):
    other_sessions_ended: int


class RecoverRequest(BaseModel):
    username: Annotated[str, Field(min_length=1, max_length=_USERNAME_INPUT_MAX)]
    recovery_code: Annotated[SecretStr, Field(min_length=1, max_length=64)]
    new_password: Password


class RecoverResponse(BaseModel):
    recovery_code: str


class SetupStatusResponse(BaseModel):
    needs_setup: bool


class EmployeeOut(BaseModel):
    id: uuid.UUID
    username: str
    full_name: str
    role: str
    role_label: str
    permissions: list[str]
    must_change_password: bool
    # I2: a short fingerprint of the picture the Owner/Admin set (null: initials).
    photo_version: str | None = None


class SessionInfo(BaseModel):
    expires_at: datetime
    idle_expires_at: datetime
    idle_timeout_seconds: int


class MeResponse(BaseModel):
    employee: EmployeeOut
    session: SessionInfo


class SignInResponse(MeResponse):
    session_token: str


class SetupResponse(SignInResponse):
    recovery_code: str


def _employee_out(context: AuthContext, database: Database | None = None) -> EmployeeOut:
    try:
        label = ROLE_LABELS[Role(context.role)]
    except ValueError:
        label = context.role
    return EmployeeOut(
        id=context.employee_id,
        username=context.username,
        full_name=context.full_name,
        role=context.role,
        role_label=label,
        permissions=sorted(p.value for p in context.permissions),
        must_change_password=context.must_change_password,
        photo_version=_photo_version(database, context) if database is not None else None,
    )


def _photo_version(database: Database, context: AuthContext) -> str | None:
    with database.read() as session:
        return employee_photos.photo_version(session, context.employee_id)


def _session_info(context: AuthContext) -> SessionInfo:
    return SessionInfo(
        expires_at=context.session_expires_at,
        idle_expires_at=context.idle_expires_at,
        idle_timeout_seconds=int(policy.SESSION_IDLE_TIMEOUT.total_seconds()),
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


# --- Routes --------------------------------------------------------------------


@router.get("/setup-status", response_model=SetupStatusResponse, dependencies=[public()])
def setup_status(request: Request) -> SetupStatusResponse:
    return SetupStatusResponse(needs_setup=auth_service.needs_setup(_database(request)))


@router.post("/setup", response_model=SetupResponse, dependencies=[public()])
def setup(body: SetupRequest, request: Request, response: Response) -> SetupResponse:
    """Create the first Owner/Admin and, with ``shop``, the shop itself. Only works while there are no employees."""
    _no_store(response)
    database = _database(request)
    with translate_service_errors():
        shop = None
        if body.shop is not None:
            # Once set up, answer 409 before looking at the shop details at all.
            if not auth_service.needs_setup(database):
                raise auth_service.SetupAlreadyDoneError()
            shop = auth_service.ShopSetup(
                profile=shop_service.clean_profile(
                    name=body.shop.name,
                    phone=body.shop.phone,
                    location=body.shop.location,
                    momo_number=body.shop.momo_number,
                    momo_name=body.shop.momo_name,
                ),
                order_code=order_numbers.validate_code(body.shop.order_code),
                starter_catalogue=body.shop.starter_catalogue,
            )
        result = auth_service.setup_owner(
            database,
            username=body.username,
            full_name=body.full_name,
            password=body.password.get_secret_value(),
            shop=shop,
        )
    context = result.signed_in.context
    return SetupResponse(
        session_token=result.signed_in.token,
        employee=_employee_out(context),
        session=_session_info(context),
        recovery_code=result.recovery_code,
    )


@router.post("/login", response_model=SignInResponse, dependencies=[public()])
def login(body: LoginRequest, request: Request, response: Response) -> SignInResponse:
    _no_store(response)
    with translate_service_errors():
        signed_in = auth_service.login(
            _database(request), username=body.username, password=body.password.get_secret_value()
        )
    return SignInResponse(
        session_token=signed_in.token,
        employee=_employee_out(signed_in.context, _database(request)),
        session=_session_info(signed_in.context),
    )


@router.post("/logout", status_code=204)
def logout(request: Request, auth: AuthContext = authenticated(allow_password_change_pending=True)) -> Response:
    auth_service.logout(_database(request), auth)
    return Response(status_code=204)


@router.get("/me", response_model=MeResponse)
def me(
    request: Request, response: Response, auth: AuthContext = authenticated(allow_password_change_pending=True)
) -> MeResponse:
    _no_store(response)
    return MeResponse(employee=_employee_out(auth, _database(request)), session=_session_info(auth))


@router.get("/me/picture")
def my_picture(request: Request, auth: AuthContext = authenticated(allow_password_change_pending=True)) -> Response:
    """I2: your own picture (only the Owner/Admin can change it)."""
    png = employee_photos.read_photo(_database(request), auth.employee_id)
    if png is None:
        raise ApiError(404, "No picture.", code="not_found")
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/session/heartbeat", response_model=SessionInfo)
def heartbeat(auth: AuthContext = authenticated(allow_password_change_pending=True)) -> SessionInfo:
    """Called by the UI while the person is active; keeps the idle timer fresh.

    The work happens in the access check itself (``last_seen_at`` is
    refreshed there, after the idle check). The 12-hour limit never moves.
    """
    return _session_info(auth)


@router.post("/password", response_model=ChangePasswordResponse)
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    auth: AuthContext = authenticated(allow_password_change_pending=True),
) -> ChangePasswordResponse:
    """Change your own password (also the way out of a forced change).
    Your other sessions end; this one stays signed in."""
    with translate_service_errors():
        ended = auth_service.change_password(
            _database(request),
            auth,
            current_password=body.current_password.get_secret_value(),
            new_password=body.new_password.get_secret_value(),
        )
    return ChangePasswordResponse(other_sessions_ended=ended)


@router.post("/recover", response_model=RecoverResponse, dependencies=[public()])
def recover(body: RecoverRequest, request: Request, response: Response) -> RecoverResponse:
    """Owner/Admin recovery with the one-time recovery code. Returns the NEW
    recovery code, which replaces the one just used."""
    _no_store(response)
    with translate_service_errors():
        new_code = auth_service.recover_with_code(
            _database(request),
            username=body.username,
            recovery_code=body.recovery_code.get_secret_value(),
            new_password=body.new_password.get_secret_value(),
        )
    return RecoverResponse(recovery_code=new_code)
