"""Secrets never appear in logs, audit entries or error responses.

Runs a full flow at DEBUG log level (the most verbose setting), then searches
the log file, every audit row and every error response for each secret.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import select

from backend.app.auth import recovery
from backend.app.core.config import Settings
from backend.app.core.logging_config import REDACTED, setup_logging
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.models.employee import Employee
from backend.tests.auth_helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    do_login,
    do_setup,
    session_headers,
)
from backend.tests.conftest import AUTH_HEADERS, TEST_TOKEN


@pytest.fixture
def log_file(settings: Settings) -> Iterator[Path]:
    path = setup_logging(settings.log_dir, "DEBUG", secrets=[TEST_TOKEN])
    yield path
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()


def _read(path: Path) -> str:
    for handler in logging.getLogger().handlers:
        handler.flush()
    return path.read_text(encoding="utf-8")


def test_no_secret_reaches_logs_audit_or_errors(client: TestClient, database: Database, log_file: Path) -> None:
    errors: list[Response] = []
    weak = "basketball"
    password_as_username = "Typed-into-wrong-box-55"

    errors.append(do_setup(client, password=weak))  # 422 weak password
    setup = do_setup(client)
    assert setup.status_code == 200
    owner_token = setup.json()["session_token"]
    code = setup.json()["recovery_code"]

    add_employee(database, "ama")
    errors.append(do_login(client, "ama", "Wrong-guess-for-ama-1"))
    errors.append(do_login(client, password_as_username, STAFF_PASSWORD))
    errors.append(do_login(client, OWNER_USERNAME, "S" * 500))  # 422, too long
    staff_token = do_login(client, "ama", STAFF_PASSWORD).json()["session_token"]
    client.get("/api/v1/auth/me", headers=session_headers(staff_token))
    client.post("/api/v1/auth/session/heartbeat", headers=session_headers(staff_token))
    client.post("/api/v1/auth/logout", headers=session_headers(staff_token))
    errors.append(client.get("/api/v1/auth/me", headers=session_headers(staff_token)))  # 401 revoked
    errors.append(do_setup(client))  # 409

    with database.read() as session:
        password_hashes = list(session.scalars(select(Employee.password_hash)))
        recovery_hash = session.scalar(
            select(AppMetadata.value).where(AppMetadata.key == recovery.RECOVERY_CODE_HASH_KEY)
        )
    assert recovery_hash is not None

    secrets = {
        "owner password": OWNER_PASSWORD,
        "staff password": STAFF_PASSWORD,
        "rejected weak password": weak,
        "password typed as username": password_as_username,
        "wrong password": "Wrong-guess-for-ama-1",
        "recovery code": code,
        "recovery code (compact)": code.replace("-", ""),
        "recovery code hash": recovery_hash,
        "owner session token": owner_token,
        "staff session token": staff_token,
        "owner token hash": hashlib.sha256(owner_token.encode()).hexdigest(),
        "staff token hash": hashlib.sha256(staff_token.encode()).hexdigest(),
        "API token": TEST_TOKEN,
        **{f"password hash {i}": h for i, h in enumerate(password_hashes)},
    }

    log_text = _read(log_file)
    assert "POST /api/v1/auth/login -> 401" in log_text  # the log did record the activity
    audit_text = "\n".join(
        f"{r.action} {r.outcome} {r.actor_employee_id} {r.target_type} {r.target_id} {r.details}"
        for r in audit_rows(database)
    )
    error_text = "\n".join(response.text for response in errors)
    assert all(response.status_code >= 400 for response in errors)

    for name, secret in secrets.items():
        assert secret not in log_text, f"{name} found in backend.log"
        assert secret not in audit_text, f"{name} found in the audit log"
        assert secret not in error_text, f"{name} found in an error response"

    # The log must not contain SQL statements (which would carry parameters).
    assert "SELECT" not in log_text and "INSERT" not in log_text


def test_redaction_catches_secret_shapes_even_if_logged_by_mistake(log_file: Path) -> None:
    session_token = "ab" * 32
    stored_hash = "scrypt$17$8$1$c2FsdHNhbHRzYWx0c2FsdA$aGFzaGhhc2hoYXNoaGFzaGhhc2hoYXNoaGFzaGhhc2g"
    code = recovery.new_code()
    logger = logging.getLogger("test.mistake")
    logger.warning("token=%s hash=%s code=%s", session_token, stored_hash, code)
    try:
        raise ValueError(f"failed with {session_token} and {code}")
    except ValueError:
        logger.exception("oops")

    text = _read(log_file)
    for secret in (session_token, stored_hash, code):
        assert secret not in text
    assert text.count(REDACTED) >= 5


def test_ordinary_ids_are_not_redacted(log_file: Path) -> None:
    """UUIDs (32 hex characters) stay readable in logs."""
    logging.getLogger("test.ids").warning("employee 0193b7c2a1f07d4e8b5a2c3d4e5f6a7b and 01a27515-c950-7557-8297-171157cc4860")
    text = _read(log_file)
    assert "0193b7c2a1f07d4e8b5a2c3d4e5f6a7b" in text
    assert "01a27515-c950-7557-8297-171157cc4860" in text


def test_sqlalchemy_loggers_are_capped_at_warning(log_file: Path) -> None:
    for name in ("sqlalchemy.engine", "sqlalchemy.pool", "sqlalchemy.orm"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_api_token_still_required_and_not_echoed(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={"username": "x", "password": "y"})
    assert response.status_code == 401
    assert TEST_TOKEN not in response.text
    assert AUTH_HEADERS["Authorization"] not in response.text


def test_milestone_2_flows_leak_no_secrets(client: TestClient, database: Database, log_file: Path) -> None:
    setup = do_setup(client).json()
    owner = session_headers(setup["session_token"])
    first_code = setup["recovery_code"]
    temp, staff_new, owner_new = "Temporary-start-pass-8", "Staff-chosen-pass-Ho-5", "Boss-recovered-Tamale-6"
    second_temp = "Second-temporary-pass-3"
    responses: list[Response] = []

    created = client.post(
        "/api/v1/employees",
        json={"username": "ama", "full_name": "Ama Owusu", "role": "cashier", "temporary_password": temp},
        headers=owner,
    )
    responses.append(created)
    staff_token = do_login(client, "ama", temp).json()["session_token"]
    responses.append(client.post(
        "/api/v1/auth/password",
        json={"current_password": "Wrong-guess-for-ama-1", "new_password": staff_new},
        headers=session_headers(staff_token),
    ))
    responses.append(client.post(
        "/api/v1/auth/password",
        json={"current_password": temp, "new_password": staff_new},
        headers=session_headers(staff_token),
    ))
    responses.append(client.post(
        f"/api/v1/employees/{created.json()['id']}/reset-password",
        json={"temporary_password": second_temp},
        headers=owner,
    ))
    responses.append(client.get("/api/v1/employees", headers=owner))
    responses.append(client.post(
        "/api/v1/auth/recover",
        json={"username": OWNER_USERNAME, "recovery_code": "ABCDE-FGHJK-MNPQR-STVWX", "new_password": owner_new},
        headers=AUTH_HEADERS,
    ))
    recovered = client.post(
        "/api/v1/auth/recover",
        json={"username": OWNER_USERNAME, "recovery_code": first_code, "new_password": owner_new},
        headers=AUTH_HEADERS,
    )
    assert recovered.status_code == 200
    second_code = recovered.json()["recovery_code"]

    with database.read() as session:
        hashes = list(session.scalars(select(Employee.password_hash)))
        recovery_hash = session.scalar(
            select(AppMetadata.value).where(AppMetadata.key == recovery.RECOVERY_CODE_HASH_KEY)
        )
    secrets = [temp, staff_new, owner_new, second_temp, first_code, second_code, staff_token,
               setup["session_token"], recovery_hash, *hashes]

    log_text = _read(log_file)
    audit_text = "\n".join(f"{r.action} {r.target_id} {r.details}" for r in audit_rows(database))
    other_responses = "\n".join(r.text for r in responses)
    for secret in secrets:
        assert secret and secret not in log_text
        assert secret not in audit_text
        assert secret not in other_responses
    # The recovery code appears only in the setup and recovery responses.
    assert "recovery_code" not in other_responses
