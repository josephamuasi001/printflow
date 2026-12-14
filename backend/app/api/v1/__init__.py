"""Version 1 of the PrintFlow local API (mounted at /api/v1)."""

from fastapi import APIRouter

from backend.app.api.v1 import health

router = APIRouter(prefix="/api/v1")
router.include_router(health.router)
