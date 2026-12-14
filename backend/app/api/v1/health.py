"""Authenticated health endpoint used by Tauri's startup check and by React.

"Healthy" means the API answers AND the database answers a real query. If the
database cannot be reached, the endpoint returns 503 with the standard error
format, so Tauri's startup check (which requires 200) will not report Ready.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from backend.app import __version__
from backend.app.auth.dependencies import public
from backend.app.db.session import Database

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    environment: str
    database: Literal["ok"]


def _database_answers(database: Database | None) -> bool:
    if database is None:
        return False
    try:
        with database.read() as session:
            return bool(session.execute(text("SELECT 1")).scalar_one() == 1)
    except Exception:
        logger.exception("Health check: database query failed")
        return False


@router.get("/health", response_model=HealthResponse, dependencies=[public()])
def health(request: Request) -> HealthResponse:
    if not _database_answers(request.app.state.database):
        raise HTTPException(status_code=503, detail="The database is not available")
    settings = request.app.state.settings
    return HealthResponse(status="ok", version=__version__, environment=settings.environment, database="ok")
