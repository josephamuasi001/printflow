"""Staff routes for online ordering (W2): /api/v1/online/...

| Route                    | Permission      |
|--------------------------|-----------------|
| GET    /online/status    | portal.qr       |
| GET    /online/qr.svg    | portal.qr       |
| PUT    /online/settings  | settings.manage |
| PUT    /online/token     | settings.manage |
| DELETE /online/token     | settings.manage |
| POST   /online/restart   | settings.manage |

Owner's decision: only the Owner/Admin sets online ordering up; staff who
show the Wi-Fi QR code may also see and show the online link. The tunnel
token is write-only: no route ever returns it (status says only whether
one is saved).
"""

from __future__ import annotations

import io
from typing import Annotated, Literal

import segno
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core.errors import ApiError
from backend.app.db.session import Database
from backend.app.portal import tunnel as tunnel_module
from backend.app.services.portal import online as online_settings

router = APIRouter(prefix="/online", tags=["online"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsRequest(_Body):
    enabled: StrictBool
    mode: Literal["test", "live"]
    hostname: Annotated[str, Field(max_length=260)] | None = None
    port: StrictInt | None = None


class TokenRequest(_Body):
    token: Annotated[str, Field(min_length=1, max_length=8000)]


class StatusOut(BaseModel):
    enabled: bool
    mode: str
    hostname: str | None
    port: int
    has_token: bool
    listening: bool  # the online portal on 127.0.0.1 runs
    listen_error: str | None
    tunnel_state: str  # off / starting / connected / retrying / failed
    tunnel_problem: str | None
    tunnel_restarts: int
    program_found: bool
    url: str | None  # the address customers use now (None while there is none)


def _database(request: Request) -> Database:
    database: Database | None = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    return database


def _status(request: Request) -> StatusOut:
    database = _database(request)
    current = online_settings.get_settings(database)
    with database.read() as session:
        has_token = online_settings.has_token(session)
    server = getattr(request.app.state, "online_server", None)
    listen = server.status() if server is not None else None
    tunnel = getattr(request.app.state, "tunnel", None)
    state = tunnel.status() if tunnel is not None else tunnel_module.TunnelStatus(tunnel_module.OFF, None, None, 0)
    if not current.enabled:
        url = None
    elif current.mode == online_settings.LIVE:
        url = current.live_url()
    else:
        url = f"https://{state.test_hostname}/" if state.test_hostname else None
    return StatusOut(
        enabled=current.enabled,
        mode=current.mode,
        hostname=current.hostname,
        port=current.port,
        has_token=has_token,
        listening=bool(listen and listen.running),
        listen_error=listen.error if listen else None,
        tunnel_state=state.state,
        tunnel_problem=state.problem,
        tunnel_restarts=state.restarts,
        program_found=tunnel_module.find_program() is not None,
        url=url,
    )


def _apply(request: Request, *, restart: bool = False) -> None:
    server = getattr(request.app.state, "online_server", None)
    if server is not None:
        server.apply()
    tunnel = getattr(request.app.state, "tunnel", None)
    if tunnel is not None:
        tunnel.apply(restart=restart)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/status", response_model=StatusOut)
def get_status(request: Request, response: Response, auth: AuthContext = require(Permission.PORTAL_QR)) -> StatusOut:
    _no_store(response)
    return _status(request)


@router.get("/qr.svg")
def get_qr(request: Request, auth: AuthContext = require(Permission.PORTAL_QR)) -> Response:
    """The online address as a QR code (SVG), for flyers and the shop window."""
    url = _status(request).url
    if url is None:
        raise ApiError(409, "Online ordering has no address yet.", code="online_not_ready")
    out = io.BytesIO()
    segno.make_qr(url, error="m").save(out, kind="svg", scale=8, border=4, xmldecl=False)
    return Response(content=out.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.put("/settings", response_model=StatusOut)
def update_settings(
    body: SettingsRequest, request: Request, response: Response, auth: AuthContext = require(Permission.SETTINGS_MANAGE)
) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        online_settings.update_settings(
            _database(request), auth, enabled=body.enabled, mode=body.mode, hostname=body.hostname, port=body.port
        )
    _apply(request)
    return _status(request)


@router.put("/token", response_model=StatusOut)
def save_token(
    body: TokenRequest, request: Request, response: Response, auth: AuthContext = require(Permission.SETTINGS_MANAGE)
) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        online_settings.save_token(_database(request), auth, body.token)
    _apply(request, restart=online_settings.get_settings(_database(request)).mode == online_settings.LIVE)
    return _status(request)


@router.delete("/token", response_model=StatusOut)
def remove_token(request: Request, response: Response, auth: AuthContext = require(Permission.SETTINGS_MANAGE)) -> StatusOut:
    _no_store(response)
    with translate_service_errors():
        online_settings.clear_token(_database(request), auth)
    _apply(request, restart=online_settings.get_settings(_database(request)).mode == online_settings.LIVE)
    return _status(request)


@router.post("/restart", response_model=StatusOut)
def restart(request: Request, response: Response, auth: AuthContext = require(Permission.SETTINGS_MANAGE)) -> StatusOut:
    _no_store(response)
    _apply(request, restart=True)
    return _status(request)
