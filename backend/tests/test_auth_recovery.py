"""Owner recovery: with the one-time code, and with the local command."""

from __future__ import annotations

import re
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.auth import passwords
from backend.app.auth.sessions import AuthContext, authenticate
from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services import auth as auth_service
from backend.app.services import employees as employee_service
from backend.app.tools import recover_owner
from backend.tests.auth_helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    add_employee,
    audit_rows,
    details_of,
    do_login,
    get_employee,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS

NEW_PASSWORD = "Recovered-boss-Cape-31"


def _recover(client: TestClient, code: str, username: str = OWNER_USERNAME, new: str = NEW_PASSWORD) -> Any:
    return client.post(
        "/api/v1/auth/recover",
        json={"username": username, "recovery_code": code, "new_password": new},
        headers=AUTH_HEADERS,
    )


@pytest.fixture
def owner(client: TestClient) -> dict[str, Any]:
    body = setup_owner(client)
    return {"id": uuid.UUID(body["employee"]["id"]), "token": body["session_token"], "code": body["recovery_code"]}


# --- recovery with the code ------------------------------------------------------------


def test_recovery_sets_new_password_and_issues_new_code(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    response = _recover(client, owner["code"])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    new_code = response.json()["recovery_code"]
    assert new_code != owner["code"]

    assert client.get("/api/v1/auth/me", headers=session_headers(owner["token"])).status_code == 401  # signed out
    assert do_login(client, OWNER_USERNAME, OWNER_PASSWORD).status_code == 401
    assert do_login(client, OWNER_USERNAME, NEW_PASSWORD).status_code == 200

    # The old code is used up; the new one works.
    assert _recover(client, owner["code"], new="Another-recovery-pass-4").status_code == 401
    assert _recover(client, new_code, new="Another-recovery-pass-4").status_code == 200
    row = [r for r in audit_rows(database, "auth.owner_recovered") if r.outcome == "success"][0]
    assert details_of(row) == {
        "method": "recovery_code",
        "reactivated": False,
        "sessions_ended": 1,
        "new_recovery_issued": True,
    }


def test_code_is_accepted_in_lower_case_without_dashes(client: TestClient, owner: dict[str, Any]) -> None:
    assert _recover(client, owner["code"].lower().replace("-", " ")).status_code == 200


def test_recovery_unlocks_a_locked_owner(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    for _ in range(5):
        do_login(client, OWNER_USERNAME, "Wrong-password-entirely-1")
    assert _recover(client, owner["code"]).status_code == 200
    assert do_login(client, OWNER_USERNAME, NEW_PASSWORD).status_code == 200


def test_all_recovery_failures_look_the_same(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    add_employee(database, "ama", role="cashier")
    wrong_code = "ABCDE-FGHJK-MNPQR-STVWX"
    responses = [
        _recover(client, wrong_code),  # wrong code
        _recover(client, owner["code"], username="nobody"),  # right code, unknown user
        _recover(client, owner["code"], username="ama"),  # right code, not an admin
    ]
    bodies = []
    for response in responses:
        assert response.status_code == 401
        body = response.json()["error"]
        body.pop("request_id")
        bodies.append(body)
    assert bodies[0] == bodies[1] == bodies[2] == {
        "code": "recovery_failed",
        "message": "The username or recovery code is incorrect.",
    }
    assert passwords.verify_secret(OWNER_PASSWORD, get_employee(database, owner["id"]).password_hash)  # unchanged


def test_recovery_cannot_target_a_non_admin(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    ama = add_employee(database, "ama", role="cashier")
    _recover(client, owner["code"], username="ama")
    assert not passwords.verify_secret(NEW_PASSWORD, get_employee(database, ama).password_hash)


def test_weak_new_password_is_rejected_and_code_is_not_used_up(client: TestClient, owner: dict[str, Any]) -> None:
    response = _recover(client, owner["code"], new="basketball")
    assert response.status_code == 422
    assert _recover(client, owner["code"]).status_code == 200


def test_simultaneous_recoveries_with_one_code_succeed_once(database: Database, owner: dict[str, Any]) -> None:
    barrier = threading.Barrier(3)
    outcomes: list[str] = []
    lock = threading.Lock()

    def attempt(index: int) -> None:
        barrier.wait()
        try:
            auth_service.recover_with_code(
                database, username=OWNER_USERNAME, recovery_code=owner["code"], new_password=f"Parallel-recovery-{index}-zz"
            )
            result = "ok"
        except auth_service.RecoveryFailedError:
            result = "refused"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["ok", "refused", "refused"]


def test_recovery_failure_audit_has_no_typed_values(client: TestClient, database: Database, owner: dict[str, Any]) -> None:
    _recover(client, "ABCDE-FGHJK-MNPQR-STVWX", username="typed-name")
    row = [r for r in audit_rows(database, "auth.owner_recovered") if r.outcome == "failure"][-1]
    assert details_of(row) == {"method": "recovery_code", "reason": "wrong_code"}
    assert row.target_id is None
    assert "typed-name" not in (row.details or "") and "ABCDE" not in (row.details or "")


# --- the local recovery command -------------------------------------------------------------


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, list[str]]]:
    """Scripted answers for input() and getpass()."""
    script: dict[str, list[str]] = {"input": [], "getpass": []}
    monkeypatch.setattr("builtins.input", lambda _prompt="": script["input"].pop(0))
    monkeypatch.setattr(recover_owner.getpass, "getpass", lambda _prompt="": script["getpass"].pop(0))
    yield script


def _run_tool(settings: Settings, *extra: str) -> int:
    return recover_owner.main(["--data-dir", str(settings.data_dir), *extra])


def test_local_command_recovers_and_issues_new_code(
    client: TestClient,
    database: Database,
    settings: Settings,
    owner: dict[str, Any],
    answers: dict[str, list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers["input"] = [OWNER_USERNAME, "YES"]
    answers["getpass"] = [NEW_PASSWORD, NEW_PASSWORD]

    assert _run_tool(settings, "--new-recovery-code") == 0
    output = capsys.readouterr().out
    assert NEW_PASSWORD not in output  # passwords are never echoed
    new_code = _code_in(output)

    assert do_login(client, OWNER_USERNAME, NEW_PASSWORD).status_code == 200
    assert client.get("/api/v1/auth/me", headers=session_headers(owner["token"])).status_code == 401
    assert _recover(client, owner["code"], new="Another-recovery-pass-4").status_code == 401  # old code replaced
    assert _recover(client, new_code, new="Another-recovery-pass-4").status_code == 200
    row = [r for r in audit_rows(database, "auth.owner_recovered") if r.outcome == "success"][0]
    assert details_of(row)["method"] == "local_command"


def test_local_command_keeps_the_code_unless_asked(
    client: TestClient, settings: Settings, owner: dict[str, Any], answers: dict[str, list[str]]
) -> None:
    answers["input"] = [OWNER_USERNAME, "YES"]
    answers["getpass"] = [NEW_PASSWORD, NEW_PASSWORD]
    assert _run_tool(settings) == 0
    assert _recover(client, owner["code"], new="Another-recovery-pass-4").status_code == 200


def test_local_command_reactivates_a_deactivated_admin(
    client: TestClient, database: Database, settings: Settings, owner: dict[str, Any], answers: dict[str, list[str]]
) -> None:
    second = add_employee(database, "admin2", role="admin")
    employee_service.deactivate(database, _ctx(database, owner), second)
    answers["input"] = ["YES"]
    answers["getpass"] = [NEW_PASSWORD, NEW_PASSWORD]
    assert _run_tool(settings, "--username", "admin2") == 0
    assert get_employee(database, second).is_archived is False
    assert do_login(client, "admin2", NEW_PASSWORD).status_code == 200


@pytest.mark.parametrize(
    ("inputs", "secrets"),
    [
        (["owner", "no"], [NEW_PASSWORD, NEW_PASSWORD]),  # not confirmed
        (["ama"], []),  # not an admin
        (["owner"], ["a-b-c-d-e-f-1", "different-one-2"] * 3),  # never matched
        (["owner", "YES"], ["basketball", "basketball"]),  # rejected by the rules
    ],
)
def test_local_command_changes_nothing_when_cancelled_or_invalid(
    database: Database,
    settings: Settings,
    owner: dict[str, Any],
    answers: dict[str, list[str]],
    inputs: list[str],
    secrets: list[str],
) -> None:
    add_employee(database, "ama", role="cashier")
    answers["input"] = inputs
    answers["getpass"] = secrets
    before = get_employee(database, owner["id"]).password_hash
    assert _run_tool(settings) == recover_owner.EXIT_CANCELLED
    assert get_employee(database, owner["id"]).password_hash == before


def test_local_command_refuses_missing_or_outdated_database(tmp_path: Path, answers: dict[str, list[str]]) -> None:
    assert recover_owner.main(["--data-dir", str(tmp_path / "nothing")]) == recover_owner.EXIT_DATABASE


def test_local_command_handles_ctrl_c(
    settings: Settings, owner: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(_prompt: str = "") -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupted)
    assert _run_tool(settings) == recover_owner.EXIT_CANCELLED


# --- helpers -----------------------------------------------------------------------------------


def _code_in(output: str) -> str:
    match = re.search(r"\b[0-9A-Z]{5}(?:-[0-9A-Z]{5}){3}\b", output)
    assert match, "the new code must be printed"
    return match.group(0)


def _ctx(database: Database, owner: dict[str, Any]) -> AuthContext:
    return authenticate(database, owner["token"])
