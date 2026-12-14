"""Local API access control.

Two checks run on every HTTP request before it reaches any endpoint:

1. Host check: the Host header must be ``127.0.0.1:<our port>``. This blocks
   "DNS rebinding", where a malicious website makes the browser send requests
   to 127.0.0.1 under its own domain name.
2. Token check: the request must carry ``Authorization: Bearer <token>`` with
   the per-launch token Tauri generated.

The token protects against casual local access (other programs, other users,
websites in a browser). It is NOT a defence against malware running as the same
Windows user, which could read the token from process memory. See
docs/phase-2-backend-foundation.md.

These are plain ASGI middleware rather than Starlette's BaseHTTPMiddleware,
which is slower and has known problems with streaming responses (needed for
document downloads in later phases).
"""

from __future__ import annotations

import logging
import re
import secrets

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.app.core.errors import error_response, request_id_from_scope

logger = logging.getLogger(__name__)

# 32 random bytes as lowercase hex, exactly what Tauri generates.
_TOKEN_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Paths that do not need the token. /health only answers "ok" and reveals no
# data; it is kept so simple liveness checks work without credentials.
PUBLIC_PATHS: frozenset[str] = frozenset({"/health"})


def is_valid_token_format(token: str) -> bool:
    return bool(_TOKEN_PATTERN.fullmatch(token))


class LocalAccessMiddleware:
    """Reject requests with a foreign Host header or a missing/wrong token.

    ``allowed_hosts`` are exact Host header values, e.g. ["127.0.0.1:51234"].
    """

    def __init__(self, app: ASGIApp, *, token: str, allowed_hosts: list[str]) -> None:
        if not is_valid_token_format(token):
            # Fail closed: never run with a weak or empty token.
            raise ValueError("API token has an invalid format")
        self.app = app
        self._expected = f"Bearer {token}".encode()
        self._allowed_hosts = set(allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = request_id_from_scope(scope)

        if headers.get("host", "") not in self._allowed_hosts:
            logger.warning("Rejected request with untrusted Host header (request_id=%s)", request_id)
            response = error_response(400, "Invalid host header", request_id, code="invalid_host")
            await response(scope, receive, send)
            return

        if scope["path"] in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        provided = headers.get("authorization", "").encode()
        # compare_digest takes the same time whether the first or last
        # character differs, so the token can't be guessed by timing responses.
        if not secrets.compare_digest(provided, self._expected):
            logger.warning("Rejected unauthenticated request (request_id=%s)", request_id)
            response = error_response(
                401,
                "Missing or invalid API token",
                request_id,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
