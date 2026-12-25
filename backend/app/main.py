"""FastAPI application factory.

``create_app`` builds the app from explicit inputs (settings, token, port)
instead of reading globals at import time. That makes the app easy to test:
each test builds its own app with its own temporary settings.

Request flow (outermost first):

    RequestContextMiddleware  - request id + request log line
    CORSMiddleware            - only PrintFlow's own window origins
    LocalAccessMiddleware     - Host header + API token
    routes                    - /health, /api/v1/...; each route declares its
                                access rule (backend/app/auth/dependencies.py)
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app import __version__
from backend.app.api.v1 import router as api_v1_router
from backend.app.api.v1.documents import FILE_NAME_HEADER
from backend.app.auth.dependencies import public
from backend.app.auth.sessions import SESSION_HEADER
from backend.app.core.config import LOOPBACK_HOST, Settings
from backend.app.core.errors import register_error_handlers
from backend.app.core.request_logging import RequestContextMiddleware
from backend.app.core.security import LocalAccessMiddleware
from backend.app.db.session import Database


def create_app(settings: Settings, *, token: str, port: int, database: Database | None = None) -> FastAPI:
    """Build the API.

    ``database`` is opened, migrated and closed by backend/app/__main__.py;
    the app only borrows it (``app.state.database``). It is optional so that
    tests of the HTTP layer can run without one.
    """
    app = FastAPI(
        title="PrintFlow",
        version=__version__,
        # The interactive docs load JavaScript from a CDN, which breaks the
        # offline-first rule, and would expose the API schema. Disabled.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.database = database
    # Set by backend/app/__main__.py; absent in tests (they run the queue directly).
    app.state.preparation_worker = None
    # The customer upload portal's listener (Phase 7 M3); also set by __main__.
    app.state.portal_server = None
    app.state.online_server = None  # W-series
    app.state.tunnel = None  # W2
    app.state.print_watch = None  # V-series
    app.state.print_watch_guard = None  # V3

    register_error_handlers(app)

    @app.get("/health", include_in_schema=False, dependencies=[public()])
    def health() -> dict[str, str]:
        """Unauthenticated liveness check. Reveals nothing but "ok"."""
        return {"status": "ok"}

    app.include_router(api_v1_router)

    # add_middleware puts each new middleware OUTSIDE the previous ones, so
    # these are added innermost-first.
    app.add_middleware(
        LocalAccessMiddleware,
        token=token,
        allowed_hosts=[f"{LOOPBACK_HOST}:{port}"],
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        # X-File-Name: the uploaded file's name (Phase 7, /api/v1/documents).
        allow_headers=["Authorization", "Content-Type", SESSION_HEADER, FILE_NAME_HEADER],
        expose_headers=["X-Request-ID"],
        allow_credentials=False,
    )
    app.add_middleware(RequestContextMiddleware)
    return app
