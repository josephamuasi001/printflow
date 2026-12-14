"""The single source of "now" for the backend.

All code (including model defaults) gets the current time from ``utc_now()``.
Tests can replace this one function to control time, e.g. to check that
``updated_at`` changes on an update.
"""

from __future__ import annotations

from datetime import UTC, datetime


def utc_now() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)
