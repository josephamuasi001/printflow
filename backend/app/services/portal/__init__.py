"""Customer upload portal (Phase 7 M3): settings, customer requests, staff review."""

from __future__ import annotations


class PortalError(Exception):
    """A portal rule refused the action (shown to the person as ``message``)."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
