"""Employee management: admin-only, sessions revoked, last-admin safeguard."""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.auth import passwords
from backend.app.auth.sessions import AuthContext, authenticate, context_for, create_session
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.employee import Employee
from backend.app.services import employees as employee_service
from backend.tests.auth_helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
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
from backend.tests.conftest import FrozenClock

TEMP = "Temporary-start-pass-8"


@pytest.fixture
def owner(client: TestClient) -> dict[str, Any]:
    body = setup_owner(client)
    return {"id": uuid.UUID(body["employee"]["id"]), "token": body["session_token"]}


def _h(owner: dict[str, Any]) -> dict[str, str]:
    return session_headers(owner["token"])


def _create(client: TestClient, owner: dict[str, Any], username: str = "ama", role: str = "cashier") -> Any:
    return client.post(
        "/api/v1/employees",
        json={"username": username, "full_name": "Ama Owusu", "role": role, "temporary_password": TEMP},
        headers=_h(owner),
    )


# --- create and list ----------------------------------------------------------------


def test_admin_creates_employee_who_must_change_password(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    response = _create(client, owner)
    assert response.status_code == 201
    body = response.json()
    assert body["username"] == "ama" and body["role"] == "cashier" and body["must_change_password"] is True
    assert set(body) == {
        "id", "username", "full_name", "role", "role_label", "is_active", "is_locked",
        "locked_until", "must_change_password", "last_login_at", "created_at", "archived_at", "photo_version",
    }  # never a hash or token

    token = login_token(client, "ama", TEMP)
    me = client.get("/api/v1/auth/me", headers=session_headers(token)).json()
    assert me["employee"]["must_change_password"] is True
    row = audit_rows(database, "employee.created")[-1]
    assert row.actor_employee_id == owner["id"] and details_of(row) == {"role": "cashier"}


def test_list_employees(client: TestClient, owner: dict[str, Any]) -> None:
    _create(client, owner, "ama")
    _create(client, owner, "kojo", role="operator")
    response = client.get("/api/v1/employees", headers=_h(owner))
    assert response.status_code == 200
    names = [e["username"] for e in response.json()["employees"]]
    assert sorted(names) == ["ama", "kojo", OWNER_USERNAME]
    assert "password_hash" not in response.text and "scrypt$" not in response.text


def test_usernames_stay_unique_including_deactivated(client: TestClient, owner: dict[str, Any]) -> None:
    created = _create(client, owner).json()
    client.post(f"/api/v1/employees/{created['id']}/deactivate", headers=_h(owner))
    response = _create(client, owner, "AMA")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "username_taken"


def test_temporary_password_must_follow_the_rules(client: TestClient, owner: dict[str, Any]) -> None:
    response = client.post(
        "/api/v1/employees",
        json={"username": "ama", "full_name": "Ama Owusu", "role": "cashier", "temporary_password": "basketball"},
        headers=_h(owner),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "weak_password"


def test_unknown_role_is_rejected(client: TestClient, owner: dict[str, Any]) -> None:
    response = _create(client, owner, role="manager")
    assert response.status_code == 422


# --- only admins ----------------------------------------------------------------------


@pytest.mark.parametrize("role", ["cashier", "operator"])
def test_non_admins_cannot_manage_employees(client: TestClient, database: Database, owner: dict[str, Any], role: str) -> None:
    add_employee(database, "staff1", role=role)
    token = login_token(client, "staff1", STAFF_PASSWORD)
    target = owner["id"]
    attempts = [
        client.get("/api/v1/employees", headers=session_headers(token)),
        client.post(
            "/api/v1/employees",
            json={"username": "x1x", "full_name": "X", "role": "admin", "temporary_password": TEMP},
            headers=session_headers(token),
        ),
        client.patch(f"/api/v1/employees/{target}", json={"role": "cashier"}, headers=session_headers(token)),
        client.post(f"/api/v1/employees/{target}/deactivate", headers=session_headers(token)),
        client.post(f"/api/v1/employees/{target}/reset-password", json={"temporary_password": TEMP}, headers=session_headers(token)),
        client.post(f"/api/v1/employees/{target}/unlock", headers=session_headers(token)),
        client.post(f"/api/v1/employees/{target}/reactivate", headers=session_headers(token)),
    ]
    assert [r.status_code for r in attempts] == [403] * 7
    assert get_employee(database, owner["id"]).role == "admin"


def test_actor_is_rechecked_inside_the_transaction(database: Database, owner: dict[str, Any]) -> None:
    """An admin demoted a moment ago cannot still act on a stale permission check."""
    second = add_employee(database, "admin2", role="admin")
    stale = authenticate_context(database, second)
    employee_service.update_employee(database, owner_context(database, owner), second, role="cashier")
    with pytest.raises(employee_service.NotPermittedError):
        employee_service.update_employee(database, stale, owner["id"], role="cashier")
    assert get_employee(database, owner["id"]).role == "admin"


# --- role changes ---------------------------------------------------------------------


def test_role_change_applies_on_the_next_request(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    created = _create(client, owner, "kojo", role="operator").json()
    token = login_token(client, "kojo", TEMP)
    perms = client.get("/api/v1/auth/me", headers=session_headers(token)).json()["employee"]["permissions"]
    assert "print_queue.manage" in perms and "payments.record" not in perms

    response = client.patch(f"/api/v1/employees/{created['id']}", json={"role": "cashier"}, headers=_h(owner))
    assert response.status_code == 200
    perms = client.get("/api/v1/auth/me", headers=session_headers(token)).json()["employee"]["permissions"]
    assert "payments.record" in perms and "print_queue.manage" not in perms
    row = audit_rows(database, "employee.updated")[-1]
    assert details_of(row) == {"from_role": "operator", "to_role": "cashier"}


def test_rename(client: TestClient, owner: dict[str, Any]) -> None:
    created = _create(client, owner).json()
    response = client.patch(f"/api/v1/employees/{created['id']}", json={"full_name": " Ama  Serwaa "}, headers=_h(owner))
    assert response.json()["full_name"] == "Ama Serwaa"


# --- last-admin safeguard ---------------------------------------------------------------


def test_last_admin_cannot_be_demoted(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    response = client.patch(f"/api/v1/employees/{owner['id']}", json={"role": "cashier"}, headers=_h(owner))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_admin"
    assert get_employee(database, owner["id"]).role == "admin"


def test_admin_can_be_demoted_when_another_admin_exists(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    second = _create(client, owner, "admin2", role="admin").json()
    response = client.patch(f"/api/v1/employees/{second['id']}", json={"role": "operator"}, headers=_h(owner))
    assert response.status_code == 200


def test_last_admin_cannot_be_deactivated(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    """With two admins, one may deactivate the other; the remaining admin is
    then the last one and cannot be demoted."""
    second_id = add_employee(database, "admin2", role="admin")
    second_token = login_token(client, "admin2", STAFF_PASSWORD)
    response = client.post(f"/api/v1/employees/{owner['id']}/deactivate", headers=session_headers(second_token))
    assert response.status_code == 200
    response = client.patch(f"/api/v1/employees/{second_id}", json={"role": "cashier"}, headers=session_headers(second_token))
    assert response.status_code == 409 and response.json()["error"]["code"] == "last_admin"


def test_deactivated_admins_do_not_count(database: Database, owner: dict[str, Any]) -> None:
    add_employee(database, "admin2", role="admin", archived=True)
    with pytest.raises(employee_service.LastAdminError):
        employee_service.update_employee(database, owner_context(database, owner), owner["id"], role="cashier")


def test_two_admins_demoting_each_other_at_once_leaves_one(database: Database, owner: dict[str, Any]) -> None:
    second = add_employee(database, "admin2", role="admin")
    owner_ctx = owner_context(database, owner)
    second_ctx = authenticate_context(database, second)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def demote(actor: AuthContext, target: uuid.UUID) -> None:
        barrier.wait()
        try:
            employee_service.update_employee(database, actor, target, role="cashier")
            result = "demoted"
        except (employee_service.LastAdminError, employee_service.NotPermittedError):
            result = "refused"
        with lock:
            outcomes.append(result)

    threads = [
        threading.Thread(target=demote, args=(owner_ctx, second)),
        threading.Thread(target=demote, args=(second_ctx, owner["id"])),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["demoted", "refused"]
    with database.read() as session:
        assert employee_service.active_admin_count(session) == 1


# --- deactivate, reactivate, reset, unlock -------------------------------------------------


def test_deactivation_signs_the_employee_out_immediately(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    created = _create(client, owner).json()
    token = login_token(client, "ama", TEMP)
    response = client.post(f"/api/v1/employees/{created['id']}/deactivate", headers=_h(owner))
    assert response.status_code == 200 and response.json()["is_active"] is False
    assert client.get("/api/v1/auth/me", headers=session_headers(token)).status_code == 401
    assert do_login(client, "ama", TEMP).status_code == 401
    assert details_of(audit_rows(database, "employee.deactivated")[-1]) == {"sessions_ended": 1}

    response = client.post(f"/api/v1/employees/{created['id']}/reactivate", headers=_h(owner))
    assert response.json()["is_active"] is True
    assert do_login(client, "ama", TEMP).status_code == 200


def test_cannot_deactivate_yourself(client: TestClient, owner: dict[str, Any]) -> None:
    response = client.post(f"/api/v1/employees/{owner['id']}/deactivate", headers=_h(owner))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cannot_deactivate_self"


def test_reset_password_revokes_sessions_and_forces_change(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    created = _create(client, owner).json()
    old_token = login_token(client, "ama", TEMP)
    new_temp = "Second-temporary-pass-3"
    response = client.post(
        f"/api/v1/employees/{created['id']}/reset-password", json={"temporary_password": new_temp}, headers=_h(owner)
    )
    assert response.status_code == 200
    assert "scrypt" not in response.text and new_temp not in response.text
    assert client.get("/api/v1/auth/me", headers=session_headers(old_token)).status_code == 401
    assert do_login(client, "ama", TEMP).status_code == 401
    login = do_login(client, "ama", new_temp)
    assert login.status_code == 200 and login.json()["employee"]["must_change_password"] is True
    assert passwords.verify_secret(new_temp, get_employee(database, uuid.UUID(created["id"])).password_hash)


def test_cannot_reset_your_own_password_here(client: TestClient, owner: dict[str, Any]) -> None:
    response = client.post(
        f"/api/v1/employees/{owner['id']}/reset-password", json={"temporary_password": TEMP}, headers=_h(owner)
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "use_change_password"


def test_admin_can_unlock_early(client: TestClient, database: Database, owner: dict[str, Any], frozen_clock: FrozenClock) -> None:
    created = _create(client, owner).json()
    for _ in range(5):
        do_login(client, "ama", "Wrong-password-entirely-1")
    listed = {e["username"]: e for e in client.get("/api/v1/employees", headers=_h(owner)).json()["employees"]}
    assert listed["ama"]["is_locked"] is True

    response = client.post(f"/api/v1/employees/{created['id']}/unlock", headers=_h(owner))
    assert response.status_code == 200 and response.json()["is_locked"] is False
    assert do_login(client, "ama", TEMP).status_code == 200
    assert details_of(audit_rows(database, "employee.unlocked")[-1]) == {"was_locked": True}


def test_unknown_employee_is_404(client: TestClient, owner: dict[str, Any]) -> None:
    missing = uuid.uuid7()
    assert client.post(f"/api/v1/employees/{missing}/unlock", headers=_h(owner)).status_code == 404
    assert client.post("/api/v1/employees/not-a-uuid/unlock", headers=_h(owner)).status_code == 422


def test_owner_still_signs_in(client: TestClient, owner: dict[str, Any]) -> None:
    assert do_login(client, OWNER_USERNAME, OWNER_PASSWORD).status_code == 200


# --- helpers -------------------------------------------------------------------------------


def owner_context(database: Database, owner: dict[str, Any]) -> AuthContext:
    return authenticate(database, owner["token"])


def authenticate_context(database: Database, employee_id: uuid.UUID) -> AuthContext:
    """A valid AuthContext for an employee, without going through HTTP."""
    with database.transaction() as session:
        employee = session.get(Employee, employee_id)
        assert employee is not None
        _token, row = create_session(session, employee, clock.utc_now())
        return context_for(employee, row)
