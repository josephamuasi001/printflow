"""Employee sessions: hashed tokens, idle and absolute expiry, revocation."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.auth import policy
from backend.app.auth.sessions import SESSION_HEADER
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.models.employee_session import EmployeeSession
from backend.tests.auth_helpers import (
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    login_token,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS, FrozenClock


def _session_row(database: Database, token: str) -> EmployeeSession:
    digest = hashlib.sha256(token.encode()).hexdigest()
    with database.read() as session:
        row = session.scalar(select(EmployeeSession).where(EmployeeSession.token_hash == digest))
    assert row is not None
    return row


def _me(client: TestClient, token: str) -> int:
    return client.get("/api/v1/auth/me", headers=session_headers(token)).status_code


def _heartbeat(client: TestClient, token: str) -> int:
    return client.post("/api/v1/auth/session/heartbeat", headers=session_headers(token)).status_code


@pytest.fixture
def token(client: TestClient, database: Database, frozen_clock: FrozenClock) -> str:
    setup_owner(client)
    add_employee(database, "ama")
    return login_token(client, "ama", STAFF_PASSWORD)


# --- storage ---------------------------------------------------------------------------


def test_only_the_sha256_of_the_token_is_stored(database: Database, token: str, settings: object) -> None:
    row = _session_row(database, token)
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert row.token_hash != token

    database.checkpoint()
    path = Path(database.path)
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        dump = "\n".join(connection.iterdump())
    finally:
        connection.close()
    assert token not in dump
    assert token not in path.read_bytes().decode("latin-1")


def test_session_times(database: Database, token: str, frozen_clock: FrozenClock) -> None:
    row = _session_row(database, token)
    assert row.created_at == row.last_seen_at == frozen_clock.now
    assert row.expires_at == frozen_clock.now + policy.SESSION_ABSOLUTE_LIFETIME


# --- idle limit (15 minutes) -----------------------------------------------------------


def test_session_survives_just_under_the_idle_limit(client: TestClient, token: str, frozen_clock: FrozenClock) -> None:
    frozen_clock.advance(minutes=14, seconds=59)
    assert _me(client, token) == 200


def test_idle_session_is_revoked_by_the_backend(
    client: TestClient, database: Database, token: str, frozen_clock: FrozenClock
) -> None:
    frozen_clock.advance(minutes=15)
    response = client.get("/api/v1/auth/me", headers=session_headers(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "session_invalid"

    row = _session_row(database, token)
    assert row.revoke_reason == "idle_timeout"
    assert row.revoked_at == frozen_clock.now
    ended = audit_rows(database, "auth.session_ended")
    assert details_of(ended[-1]) == {"reason": "idle_timeout"}


def test_idle_check_happens_before_last_seen_is_refreshed(
    client: TestClient, database: Database, token: str, frozen_clock: FrozenClock
) -> None:
    """A request after a long pause must not revive the session."""
    last_seen = _session_row(database, token).last_seen_at
    frozen_clock.advance(minutes=16)
    assert _heartbeat(client, token) == 401
    assert _session_row(database, token).last_seen_at == last_seen  # not refreshed
    frozen_clock.advance(seconds=1)
    assert _me(client, token) == 401  # stays dead


def test_activity_keeps_the_session_alive(client: TestClient, token: str, frozen_clock: FrozenClock) -> None:
    for _ in range(6):  # an hour of activity every 10 minutes
        frozen_clock.advance(minutes=10)
        assert _heartbeat(client, token) == 200


def test_last_seen_is_written_at_most_once_a_minute(
    client: TestClient, database: Database, token: str, frozen_clock: FrozenClock
) -> None:
    start = _session_row(database, token).last_seen_at
    frozen_clock.advance(seconds=30)
    assert _me(client, token) == 200
    assert _session_row(database, token).last_seen_at == start  # no write

    frozen_clock.advance(seconds=31)  # 61 s since the last write
    assert _me(client, token) == 200
    assert _session_row(database, token).last_seen_at == frozen_clock.now


def test_heartbeat_reports_idle_deadline(client: TestClient, token: str, frozen_clock: FrozenClock) -> None:
    frozen_clock.advance(minutes=5)
    body = client.post("/api/v1/auth/session/heartbeat", headers=session_headers(token)).json()
    assert body["idle_timeout_seconds"] == 900
    assert body["idle_expires_at"].startswith("2026-12-14T09:20:00")
    assert body["expires_at"].startswith("2026-12-14T21:00:00")


# --- absolute limit (12 hours) -----------------------------------------------------------


def test_absolute_limit_is_never_extended(
    client: TestClient, database: Database, token: str, frozen_clock: FrozenClock
) -> None:
    expires_at = _session_row(database, token).expires_at
    for _ in range(71):  # every 10 minutes for 11 h 50 min
        frozen_clock.advance(minutes=10)
        assert _heartbeat(client, token) == 200
    assert _session_row(database, token).expires_at == expires_at

    frozen_clock.advance(minutes=9, seconds=59)
    assert _heartbeat(client, token) == 200  # 11:59:59
    frozen_clock.advance(seconds=1)
    assert _heartbeat(client, token) == 401  # exactly 12 h
    row = _session_row(database, token)
    assert row.revoke_reason == "expired"
    assert row.expires_at == expires_at


# --- revocation --------------------------------------------------------------------------


def test_logout_revokes_immediately(client: TestClient, database: Database, token: str) -> None:
    response = client.post("/api/v1/auth/logout", headers=session_headers(token))
    assert response.status_code == 204
    assert _me(client, token) == 401
    row = _session_row(database, token)
    assert row.revoke_reason == "logout"
    assert audit_rows(database, "auth.logout")[-1].target_id == str(row.id)


def test_logout_only_ends_that_session(client: TestClient, database: Database, token: str) -> None:
    other = login_token(client, "ama", STAFF_PASSWORD)
    client.post("/api/v1/auth/logout", headers=session_headers(token))
    assert _me(client, other) == 200


def test_deactivated_employee_session_stops_working(
    client: TestClient, database: Database, token: str, frozen_clock: FrozenClock
) -> None:
    """Milestone 2 revokes sessions when deactivating; this is the backstop."""
    with database.transaction() as session:
        employee = session.scalar(select(Employee).where(Employee.username == "ama"))
        assert employee is not None
        employee.archive()
    assert _me(client, token) == 401
    assert _session_row(database, token).revoke_reason == "deactivated"


@pytest.mark.parametrize(
    "value",
    [None, "", "not-a-token", "0" * 64, "A" * 64, "f" * 63, "f" * 65],
)
def test_missing_or_invalid_session_is_401(client: TestClient, token: str, value: str | None) -> None:
    headers = dict(AUTH_HEADERS)
    if value is not None:
        headers[SESSION_HEADER] = value
    response = client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "session_invalid"


def test_session_token_alone_is_not_enough(client: TestClient, token: str) -> None:
    """The per-launch API token is still required on top of the session."""
    response = client.get("/api/v1/auth/me", headers={SESSION_HEADER: token})
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Missing or invalid API token"


def test_session_header_is_allowed_by_cors(client: TestClient) -> None:
    response = client.options(
        "/api/v1/auth/me",
        headers={
            "Origin": "http://tauri.localhost",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization, x-printflow-session",
        },
    )
    assert response.status_code == 200
    assert "x-printflow-session" in response.headers["access-control-allow-headers"].lower()
