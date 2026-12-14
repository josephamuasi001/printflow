"""Access markers: every API route must declare exactly one.

    @router.get("/thing", dependencies=[public()])              # no sign-in
    def thing(): ...

    @router.get("/me")
    def me(auth: AuthContext = authenticated()): ...            # signed in

    @router.post("/customers")
    def create(auth: AuthContext = require(Permission.CUSTOMERS_MANAGE)): ...

"Public" here still means the per-launch API token is required (enforced by
LocalAccessMiddleware for everything except /health); it only means no
employee needs to be signed in.

tests/test_auth_permissions.py walks every route of the app and fails if a
route has no marker or more than one, so a new route cannot be added
without deciding who may use it.

While an employee must change their password, only routes marked
``authenticated(allow_password_change_pending=True)`` work; everything else
answers 403 ``password_change_required``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import Depends, Request

from backend.app.auth.roles import Permission, has_permission
from backend.app.auth.sessions import SESSION_HEADER, AuthContext, SessionInvalidError, authenticate
from backend.app.core.errors import ApiError
from backend.app.services import audit

ACCESS_RULE_ATTRIBUTE = "__printflow_access_rule__"


@dataclass(frozen=True)
class AccessRule:
    kind: Literal["public", "authenticated", "permission"]
    permission: Permission | None = None
    allow_password_change_pending: bool = False


def _marked(function: Callable[..., Any], rule: AccessRule) -> Callable[..., Any]:
    setattr(function, ACCESS_RULE_ATTRIBUTE, rule)
    return function


def access_rule_of(function: Any) -> AccessRule | None:
    return getattr(function, ACCESS_RULE_ATTRIBUTE, None)


def _resolve(request: Request) -> AuthContext:
    database = request.app.state.database
    if database is None:
        raise ApiError(503, "The database is not available", code="service_unavailable")
    try:
        return authenticate(database, request.headers.get(SESSION_HEADER))
    except SessionInvalidError:
        raise ApiError(401, "Please sign in.", code="session_invalid") from None


def _password_change_required() -> ApiError:
    return ApiError(403, "You must change your password before continuing.", code="password_change_required")


def public() -> Any:
    def _public() -> None:
        return None

    return Depends(_marked(_public, AccessRule("public")))


def authenticated(*, allow_password_change_pending: bool = False) -> Any:
    def _authenticated(request: Request) -> AuthContext:
        context = _resolve(request)
        if context.must_change_password and not allow_password_change_pending:
            raise _password_change_required()
        return context

    rule = AccessRule("authenticated", allow_password_change_pending=allow_password_change_pending)
    return Depends(_marked(_authenticated, rule))


def require(permission: Permission) -> Any:
    def _require(request: Request) -> AuthContext:
        context = _resolve(request)
        if context.must_change_password:
            raise _password_change_required()
        if not has_permission(context.role, permission):
            route = request.scope.get("route")
            with request.app.state.database.transaction() as session:
                audit.record(
                    session,
                    action="auth.permission_denied",
                    outcome="denied",
                    actor_employee_id=context.employee_id,
                    details={"permission": permission.value, "route": getattr(route, "path", None)},
                )
            raise ApiError(403, "You do not have permission to do this.", code="forbidden")
        return context

    return Depends(_marked(_require, AccessRule("permission", permission=permission)))
