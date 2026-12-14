"""Sign-in: success, identical failures, equal scrypt work, lockout, hash upgrade."""

from __future__ import annotations

import hashlib
import re
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.auth import passwords, policy
from backend.app.auth.passwords import ScryptParams
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services import auth as auth_service
from backend.tests.auth_helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    do_login,
    get_employee,
    session_headers,
    setup_owner,
    without_request_id,
)
from backend.tests.conftest import FrozenClock

WRONG = "Wrong-password-entirely-1"


@pytest.fixture
def staff(client: TestClient, database: Database) -> dict[str, Any]:
    """An owner (via setup) plus an active cashier, a locked operator and an
    archived cashier."""
    setup_owner(client)
    ids = {
        "cashier": add_employee(database, "ama", role="cashier"),
        "locked": add_employee(database, "kojo", role="operator"),
        "archived": add_employee(database, "yaw", role="cashier", archived=True),
    }
    for _ in range(policy.MAX_FAILED_LOGINS):
        do_login(client, "kojo", WRONG)
    return ids


# --- success --------------------------------------------------------------------


def test_successful_login_returns_session_and_permissions(client: TestClient, staff: dict[str, Any]) -> None:
    response = do_login(client, "ama", STAFF_PASSWORD)
    assert response.status_code == 200
    body = response.json()
    assert re.fullmatch(r"[0-9a-f]{64}", body["session_token"])
    assert body["employee"]["username"] == "ama"
    assert body["employee"]["role"] == "cashier"
    assert body["employee"]["role_label"] == "Cashier/Front desk"
    assert "customers.manage" in body["employee"]["permissions"]
    assert "employees.manage" not in body["employee"]["permissions"]
    assert body["session"]["idle_timeout_seconds"] == 15 * 60

    me = client.get("/api/v1/auth/me", headers=session_headers(body["session_token"]))
    assert me.json()["employee"]["username"] == "ama"


def test_username_is_case_and_space_insensitive(client: TestClient, staff: dict[str, Any]) -> None:
    assert do_login(client, "  AMA ", STAFF_PASSWORD).status_code == 200


def test_success_records_last_login_and_audit(client: TestClient, database: Database, staff: dict[str, Any]) -> None:
    do_login(client, "ama", STAFF_PASSWORD)
    assert get_employee(database, staff["cashier"]).last_login_at is not None
    rows = [r for r in audit_rows(database, "auth.login") if r.outcome == "success"]
    assert rows[-1].actor_employee_id == staff["cashier"]


# --- failures are indistinguishable ---------------------------------------------------


def _failures(client: TestClient) -> dict[str, Any]:
    return {
        "unknown user": do_login(client, "nobody", STAFF_PASSWORD),
        "wrong password": do_login(client, "ama", WRONG),
        "locked (correct password)": do_login(client, "kojo", STAFF_PASSWORD),
        "archived (correct password)": do_login(client, "yaw", STAFF_PASSWORD),
        "invalid username format": do_login(client, "x", STAFF_PASSWORD),
    }


def test_all_failures_give_identical_responses(client: TestClient, staff: dict[str, Any]) -> None:
    responses = _failures(client)
    reference = responses["unknown user"]
    assert reference.status_code == 401
    assert without_request_id(reference.json()) == {
        "error": {"code": "invalid_credentials", "message": "Incorrect username or password."}
    }
    for name, response in responses.items():
        assert response.status_code == 401, name
        assert without_request_id(response.json()) == without_request_id(reference.json()), name
        headers = {k: v for k, v in response.headers.items() if k.lower() != "x-request-id"}
        reference_headers = {k: v for k, v in reference.headers.items() if k.lower() != "x-request-id"}
        assert headers == reference_headers, name


def test_every_failure_path_does_exactly_one_scrypt_at_current_cost(
    client: TestClient, staff: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timing equivalence comes from equal work, which we can count exactly
    (wall-clock comparisons are unreliable on a busy test machine)."""
    calls: list[int] = []
    real = hashlib.scrypt

    def counting(*args: Any, **kwargs: Any) -> bytes:
        calls.append(kwargs["n"])
        return real(*args, **kwargs)

    monkeypatch.setattr(passwords.hashlib, "scrypt", counting)
    for name, attempt in {
        "unknown user": lambda: do_login(client, "nobody", STAFF_PASSWORD),
        "wrong password": lambda: do_login(client, "ama", WRONG),
        "locked": lambda: do_login(client, "kojo", STAFF_PASSWORD),
        "archived": lambda: do_login(client, "yaw", STAFF_PASSWORD),
        "invalid username format": lambda: do_login(client, "x", STAFF_PASSWORD),
    }.items():
        calls.clear()
        assert attempt().status_code == 401
        assert calls == [passwords.CURRENT.n], name


def test_every_failure_path_writes_one_audit_row(client: TestClient, database: Database, staff: dict[str, Any]) -> None:
    before = len(audit_rows(database))
    _failures(client)
    assert len(audit_rows(database)) == before + 5


# --- lockout ----------------------------------------------------------------------


def test_five_failures_lock_the_account_for_fifteen_minutes(
    client: TestClient, database: Database, frozen_clock: FrozenClock
) -> None:
    setup_owner(client)
    employee_id = add_employee(database, "ama")
    for _ in range(4):
        assert do_login(client, "ama", WRONG).status_code == 401
    assert get_employee(database, employee_id).locked_until is None

    locked_at = frozen_clock.now
    assert do_login(client, "ama", WRONG).status_code == 401  # 5th
    employee = get_employee(database, employee_id)
    assert employee.locked_until == locked_at + policy.LOCKOUT_DURATION
    assert len(audit_rows(database, "auth.account_locked")) == 1

    # The correct password is refused while locked...
    frozen_clock.advance(minutes=14, seconds=59)
    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 401
    denied = [r for r in audit_rows(database, "auth.login") if r.outcome == "denied"]
    assert details_of(denied[-1]) == {"reason": "account_locked"}

    # ...and accepted once 15 minutes have passed.
    frozen_clock.advance(seconds=1)
    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 200
    employee = get_employee(database, employee_id)
    assert employee.locked_until is None and employee.failed_login_count == 0


def test_attempts_during_a_lock_do_not_extend_it(client: TestClient, database: Database, frozen_clock: FrozenClock) -> None:
    setup_owner(client)
    employee_id = add_employee(database, "ama")
    for _ in range(policy.MAX_FAILED_LOGINS):
        do_login(client, "ama", WRONG)
    locked_until = get_employee(database, employee_id).locked_until

    for _ in range(3):  # attempts at +4, +8 and +12 minutes
        frozen_clock.advance(minutes=4)
        do_login(client, "ama", WRONG)
        do_login(client, "ama", STAFF_PASSWORD)
    assert get_employee(database, employee_id).locked_until == locked_until

    frozen_clock.advance(minutes=3)  # 15 minutes after locking
    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 200


def test_success_resets_the_failure_count(client: TestClient, database: Database) -> None:
    setup_owner(client)
    employee_id = add_employee(database, "ama")
    for _ in range(4):
        do_login(client, "ama", WRONG)
    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 200
    for _ in range(4):
        do_login(client, "ama", WRONG)
    employee = get_employee(database, employee_id)
    assert employee.locked_until is None and employee.failed_login_count == 4


def test_simultaneous_failures_are_all_counted(database: Database) -> None:
    add_employee(database, "ama")
    barrier = threading.Barrier(4)

    def attempt() -> None:
        barrier.wait()
        with pytest.raises(auth_service.InvalidCredentialsError):
            auth_service.login(database, username="ama", password=WRONG)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with database.read() as session:
        employee = session.scalar(select(Employee).where(Employee.username == "ama"))
    assert employee is not None and employee.failed_login_count == 4


# --- parameter upgrade ------------------------------------------------------------------


def test_outdated_hash_is_upgraded_on_successful_login(
    client: TestClient, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_owner(client)
    employee_id = add_employee(database, "ama", params=ScryptParams(14, 8, 1))
    monkeypatch.setattr(passwords, "CURRENT", ScryptParams(15, 8, 1))

    assert do_login(client, "ama", WRONG).status_code == 401
    assert get_employee(database, employee_id).password_hash.startswith("scrypt$14$")  # not on failure

    assert do_login(client, "ama", STAFF_PASSWORD).status_code == 200
    upgraded = get_employee(database, employee_id).password_hash
    assert upgraded.startswith("scrypt$15$8$1$")
    assert passwords.verify_secret(STAFF_PASSWORD, upgraded)
    success = [r for r in audit_rows(database, "auth.login") if r.outcome == "success"]
    assert details_of(success[-1]) == {"credential_upgraded": True}


# --- input limits -------------------------------------------------------------------


def test_oversized_input_is_rejected_without_echoing_it(client: TestClient) -> None:
    secret = "S3cret-" + "x" * 200
    response = do_login(client, OWNER_USERNAME, secret)
    assert response.status_code == 422
    assert secret not in response.text and "xxxxxxxx" not in response.text


def test_owner_can_sign_in_after_setup(client: TestClient) -> None:
    setup_owner(client)
    assert do_login(client, OWNER_USERNAME, OWNER_PASSWORD).status_code == 200
