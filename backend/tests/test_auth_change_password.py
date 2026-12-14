"""Changing your own password, including the forced change after a reset."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.auth import passwords, policy
from backend.app.db.session import Database
from backend.tests.auth_helpers import (
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    do_login,
    get_employee,
    login_token,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS, FrozenClock

NEW_PASSWORD = "Fresh-ledger-Kumasi-19"


def _change(client: TestClient, token: str, current: str, new: str) -> Any:
    return client.post(
        "/api/v1/auth/password",
        json={"current_password": current, "new_password": new},
        headers=session_headers(token),
    )


@pytest.fixture
def ama(client: TestClient, database: Database) -> dict[str, Any]:
    setup_owner(client)
    employee_id = add_employee(database, "ama")
    return {"id": employee_id, "token": login_token(client, "ama", STAFF_PASSWORD)}


def test_change_password_works_and_keeps_this_session(client: TestClient, database: Database, ama: dict[str, Any]) -> None:
    other = login_token(client, "ama", STAFF_PASSWORD)
    response = _change(client, ama["token"], STAFF_PASSWORD, NEW_PASSWORD)
    assert response.status_code == 200
    assert response.json() == {"other_sessions_ended": 1}

    assert client.get("/api/v1/auth/me", headers=session_headers(ama["token"])).status_code == 200
    assert client.get("/api/v1/auth/me", headers=session_headers(other)).status_code == 401  # revoked now
    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 401
    assert do_login(client, "ama", NEW_PASSWORD).status_code == 200

    employee = get_employee(database, ama["id"])
    assert passwords.verify_secret(NEW_PASSWORD, employee.password_hash)
    row = audit_rows(database, "auth.password_change")[-1]
    assert row.outcome == "success"
    assert details_of(row) == {"was_required": False, "other_sessions_ended": 1}


def test_wrong_current_password_is_refused_and_counted(
    client: TestClient, database: Database, ama: dict[str, Any]
) -> None:
    response = _change(client, ama["token"], "Not-my-password-12", NEW_PASSWORD)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "current_password_incorrect"
    assert get_employee(database, ama["id"]).failed_login_count == 1
    assert passwords.verify_secret(STAFF_PASSWORD, get_employee(database, ama["id"]).password_hash)


def test_guessing_current_password_locks_the_account(
    client: TestClient, database: Database, ama: dict[str, Any], frozen_clock: FrozenClock
) -> None:
    for _ in range(policy.MAX_FAILED_LOGINS):
        _change(client, ama["token"], "Not-my-password-12", NEW_PASSWORD)
    assert get_employee(database, ama["id"]).is_locked(frozen_clock.now)

    # Even the right current password is refused while locked.
    response = _change(client, ama["token"], STAFF_PASSWORD, NEW_PASSWORD)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_locked"
    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 401  # sign-in locked too


def test_new_password_must_follow_the_rules(client: TestClient, ama: dict[str, Any]) -> None:
    for new, code in (
        ("short1", "too_short"),
        ("basketball", "common"),
        ("ama-at-the-shop-1", "contains_personal_info"),
        (STAFF_PASSWORD, "same_as_current"),
    ):
        response = _change(client, ama["token"], STAFF_PASSWORD, new)
        assert response.status_code == 422, new
        assert code in {d["code"] for d in response.json()["error"]["details"]}, new


def test_forced_change_clears_the_flag_and_unblocks_routes(client: TestClient, database: Database) -> None:
    setup_owner(client)
    employee_id = add_employee(database, "esi", must_change_password=True)
    token = login_token(client, "esi", STAFF_PASSWORD)
    me = client.get("/api/v1/auth/me", headers=session_headers(token)).json()
    assert me["employee"]["must_change_password"] is True

    assert _change(client, token, STAFF_PASSWORD, NEW_PASSWORD).status_code == 200
    me = client.get("/api/v1/auth/me", headers=session_headers(token)).json()
    assert me["employee"]["must_change_password"] is False
    assert get_employee(database, employee_id).must_change_password is False
    assert details_of(audit_rows(database, "auth.password_change")[-1])["was_required"] is True


def test_change_password_needs_a_session(client: TestClient, ama: dict[str, Any]) -> None:
    response = client.post(
        "/api/v1/auth/password",
        json={"current_password": STAFF_PASSWORD, "new_password": NEW_PASSWORD},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 401
