"""Consistent JSON error responses.

Every error the API returns has the same shape, so the frontend needs only one
piece of code to display errors:

    {"error": {"code": "not_found", "message": "...", "request_id": "..."}}

``request_id`` matches the id in the log file, which makes it easy to find the
log lines for a problem a user reports.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Scope

logger = logging.getLogger(__name__)

# Short machine-readable codes for common HTTP statuses.
_STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    500: "internal_error",
    503: "service_unavailable",
}


class ApiError(StarletteHTTPException):
    """An HTTP error with a specific machine-readable ``code``.

    Use when the frontend must react to the exact reason, e.g.
    ``password_change_required`` versus a plain ``forbidden``.
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: str,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=message, headers=headers)
        self.code = code
        self.details = details


def request_id_from_scope(scope: Scope) -> str | None:
    return scope.get("state", {}).get("request_id")


def error_body(
    status_code: int,
    message: str,
    request_id: str | None,
    code: str | None = None,
    details: Any = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code or _STATUS_CODES.get(status_code, "error"),
        "message": message,
        "request_id": request_id,
    }
    if details is not None:
        error["details"] = details
    return {"error": error}


def error_response(
    status_code: int,
    message: str,
    request_id: str | None,
    code: str | None = None,
    details: Any = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        error_body(status_code, message, request_id, code, details),
        status_code=status_code,
        headers=headers,
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    return error_response(
        exc.status_code,
        message,
        request_id_from_scope(request.scope),
        code=getattr(exc, "code", None),
        details=getattr(exc, "details", None),
        headers=getattr(exc, "headers", None),
    )


async def _validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # Only report where and why validation failed. The submitted values
    # ("input") are left out because later phases will validate customer data.
    details = [
        {"location": list(err.get("loc", ())), "message": err.get("msg", "")}
        for err in exc.errors()
    ]
    return error_response(
        422, "Request validation failed", request_id_from_scope(request.scope), details=details
    )


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = request_id_from_scope(request.scope)
    # Full details go to the log; the client only gets a generic message so
    # internal paths or data are never revealed in a response.
    logger.exception("Unhandled error (request_id=%s)", request_id)
    return error_response(500, "An unexpected error occurred", request_id)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
