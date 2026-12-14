"""First-run setup: creates exactly one owner, once, and issues the recovery code once."""

from __future__ import annotations

import re
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app.auth import passwords, recovery
from backend.app.auth.roles import Permission
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.models.employee import Employee
from backend.app.services import auth as auth_service
from backend.tests.auth_helpers import (
    OWNER_NAME,
    OWNER_PASSWORD,
    OWNER_USERNAME,
    audit_rows,
    details_of,
    do_login,
    do_setup,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS

CODE_FORMAT = re.compile(r"^[0-9A-HJKMNP-TV-Z]{5}(-[0-9A-HJKMNP-TV-Z]{5}){3}$")


def _employee_count(database: Database) -> int:
    with database.read() as session:
        return int(session.scalar(select(func.count()).select_from(Employee)) or 0)


def _recovery_hash(database: Database) -> str | None:
    with database.read() as session:
        return session.scalar(select(AppMetadata.value).where(AppMetadata.key == recovery.RECOVERY_CODE_HASH_KEY))


def test_setup_status_before_and_after(client: TestClient) -> None:
    assert client.get("/api/v1/auth/setup-status", headers=AUTH_HEADERS).json() == {"needs_setup": True}
    setup_owner(client)
    assert client.get("/api/v1/auth/setup-status", headers=AUTH_HEADERS).json() == {"needs_setup": False}


def test_setup_creates_signed_in_owner(client: TestClient, database: Database) -> None:
    body = setup_owner(client)

    employee = body["employee"]
    assert employee["username"] == OWNER_USERNAME
    assert employee["full_name"] == OWNER_NAME
    assert employee["role"] == "admin"
    assert employee["role_label"] == "Owner/Admin"
    assert set(employee["permissions"]) == {p.value for p in Permission}
    assert employee["must_change_password"] is False
    assert re.fullmatch(r"[0-9a-f]{64}", body["session_token"])

    me = client.get("/api/v1/auth/me", headers=session_headers(body["session_token"]))
    assert me.status_code == 200
    assert me.json()["employee"]["id"] == employee["id"]
    assert _employee_count(database) == 1


def test_setup_normalises_username_and_name(client: TestClient) -> None:
    response = do_setup(client, username="  Owner.Main ", full_name="  Abena   Mensah ")
    assert response.status_code == 200
    assert response.json()["employee"]["username"] == "owner.main"
    assert response.json()["employee"]["full_name"] == "Abena Mensah"


def test_recovery_code_is_returned_once_and_stored_only_as_hash(client: TestClient, database: Database) -> None:
    body = setup_owner(client)
    code = body["recovery_code"]
    assert CODE_FORMAT.fullmatch(code)

    stored = _recovery_hash(database)
    assert stored is not None and stored.startswith("scrypt$")
    assert code not in stored and code.replace("-", "") not in stored
    assert passwords.verify_secret(recovery.normalise_code(code), stored)
    # Typing it in lower case or with look-alike letters still matches.
    assert passwords.verify_secret(recovery.normalise_code(code.lower().replace("-", " ")), stored)

    # No other route ever returns it.
    token = body["session_token"]
    others = [
        client.get("/api/v1/auth/setup-status", headers=AUTH_HEADERS),
        client.get("/api/v1/auth/me", headers=session_headers(token)),
        client.post("/api/v1/auth/session/heartbeat", headers=session_headers(token)),
        do_login(client, OWNER_USERNAME, OWNER_PASSWORD),
        do_setup(client),  # a second setup attempt
        client.get("/api/v1/health", headers=AUTH_HEADERS),
    ]
    for response in others:
        assert code not in response.text
        assert code.replace("-", "") not in response.text
        assert "recovery_code" not in response.text


def test_token_and_code_responses_are_not_cached(client: TestClient) -> None:
    response = do_setup(client)
    assert response.headers["cache-control"] == "no-store"
    assert do_login(client, OWNER_USERNAME, OWNER_PASSWORD).headers["cache-control"] == "no-store"


def test_second_setup_is_refused(client: TestClient, database: Database) -> None:
    setup_owner(client)
    before = _recovery_hash(database)

    response = do_setup(client, username="intruder", password="Another-strong-pass-1")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "setup_already_done"
    assert _employee_count(database) == 1
    assert _recovery_hash(database) == before  # recovery code not replaced


def test_after_setup_any_setup_request_gets_409(client: TestClient) -> None:
    """The endpoint is closed: even invalid input is not validated any more."""
    setup_owner(client)
    for overrides in ({"username": "x"}, {"password": "basketball"}, {"full_name": "  "}):
        response = do_setup(client, **overrides)
        assert response.status_code == 409, overrides
        assert response.json()["error"]["code"] == "setup_already_done"


def test_simultaneous_setups_create_exactly_one_owner(database: Database) -> None:
    barrier = threading.Barrier(4)
    outcomes: list[str] = []
    lock = threading.Lock()

    def attempt(index: int) -> None:
        barrier.wait()
        try:
            auth_service.setup_owner(
                database, username=f"owner{index}", full_name="Abena Mensah", password=OWNER_PASSWORD
            )
            result = "created"
        except auth_service.SetupAlreadyDoneError:
            result = "refused"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["created", "refused", "refused", "refused"]
    assert _employee_count(database) == 1
    assert len(audit_rows(database, "auth.setup_owner")) == 1


def test_weak_owner_password_is_rejected_with_reasons(client: TestClient, database: Database) -> None:
    response = do_setup(client, password="basketball")
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "weak_password"
    assert {item["code"] for item in error["details"]} >= {"common"}
    assert "basketball" not in response.text
    assert _employee_count(database) == 0


def test_password_containing_username_is_rejected(client: TestClient) -> None:
    response = do_setup(client, username="abena", password="abena-shop-2026!")
    assert response.status_code == 422
    assert "contains_personal_info" in {item["code"] for item in response.json()["error"]["details"]}


@pytest.mark.parametrize("username", ["ab", "has space", "bad/char", "x" * 33, "émile"])
def test_invalid_usernames_are_rejected(client: TestClient, database: Database, username: str) -> None:
    response = do_setup(client, username=username)
    assert response.status_code == 422
    assert response.json()["error"]["code"] in {"invalid_username", "validation_error"}
    assert _employee_count(database) == 0


def test_blank_full_name_is_rejected(client: TestClient) -> None:
    response = do_setup(client, full_name="   ")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_full_name"


def test_setup_is_audited_without_secrets(client: TestClient, database: Database) -> None:
    body = setup_owner(client)
    rows = audit_rows(database, "auth.setup_owner")
    assert len(rows) == 1
    row = rows[0]
    assert row.outcome == "success"
    assert str(row.actor_employee_id) == body["employee"]["id"]
    assert details_of(row) == {"role": "admin", "session_started": True}


def test_setup_needs_the_api_token(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/setup",
        json={"username": OWNER_USERNAME, "full_name": OWNER_NAME, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 401
