"""Focused Phase 11 tests for audit access and backup safety."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from backend.app.__main__ import stage_restore_cli
from backend.app.services.backups import create_backup, create_daily_backup_if_due, record_restore_completions
from backend.tests.auth_helpers import (
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    do_login,
    login_token,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS


def _owner_headers(client: TestClient) -> dict[str, str]:
    setup_owner(client)
    return session_headers(login_token(client, "owner", "Kente-weaver-Accra-42"))


def test_audit_history_is_paginated_filtered_and_admin_only(
    client: TestClient, database, settings
) -> None:
    headers = _owner_headers(client)
    response = client.get(
        "/api/v1/audit",
        params={"action": "auth.setup_owner", "limit": 1},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert len(body["entries"]) == 1
    assert body["entries"][0]["action"] == "auth.setup_owner"
    assert body["entries"][0]["actor_full_name"] == "Abena Mensah"
    assert client.get("/api/v1/audit", headers=AUTH_HEADERS).status_code == 401

    add_employee(database, "phase11-cashier", password=STAFF_PASSWORD)
    cashier_token = login_token(client, "phase11-cashier", STAFF_PASSWORD)
    assert client.get("/api/v1/audit", headers=session_headers(cashier_token)).status_code == 403
    assert client.get("/api/v1/backups", headers=session_headers(cashier_token)).status_code == 403


def test_manual_backup_and_restore_staging_are_verified_and_audited(
    client: TestClient, database, settings
) -> None:
    headers = _owner_headers(client)
    created = client.post("/api/v1/backups", headers=headers)
    assert created.status_code == 201, created.text
    backup = created.json()
    assert backup["kind"] == "manual"
    assert len(backup["id"]) == 64

    listed = client.get("/api/v1/backups", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == backup["id"] and item["restorable"] for item in listed.json()["backups"])

    staged = client.post("/api/v1/backups/restore", json={"backup_id": backup["id"]}, headers=headers)
    assert staged.status_code == 202, staged.text
    restore_id = staged.json()["restore_id"]
    stage_dir = settings.backup_dir / "restore-staging"
    assert (stage_dir / f"{restore_id}.db").is_file()
    marker = json.loads((stage_dir / f"{restore_id}.json").read_text(encoding="utf-8"))
    assert marker["restore_id"] == restore_id
    assert marker["backup_id"] == backup["id"]
    assert list((settings.backup_dir / "before-restore").glob("*.db"))
    assert [row.action for row in audit_rows(database, "backup.restore_requested")] == ["backup.restore_requested"]


def test_restore_refuses_a_backup_changed_after_creation(client: TestClient, settings) -> None:
    headers = _owner_headers(client)
    created = client.post("/api/v1/backups", headers=headers)
    assert created.status_code == 201, created.text
    record = created.json()
    backup_path = settings.backup_dir / "manual" / record["name"]
    with backup_path.open("ab") as file:
        file.write(b"tampered")

    response = client.post(
        "/api/v1/backups/restore",
        json={"backup_id": record["id"]},
        headers=headers,
    )
    assert response.status_code == 503
    assert not list((settings.backup_dir / "restore-staging").glob("*.db"))


def test_daily_backup_is_created_once_per_utc_day(database, settings) -> None:
    now = datetime.now(UTC)
    first = create_daily_backup_if_due(
        database.path,
        settings.backup_dir,
        app_version="test",
        now=now,
    )
    assert first is not None
    assert create_daily_backup_if_due(
        database.path,
        settings.backup_dir,
        app_version="test",
        now=now + timedelta(hours=1),
    ) is None

    next_day = create_daily_backup_if_due(
        database.path,
        settings.backup_dir,
        app_version="test",
        now=now + timedelta(days=1),
    )
    assert next_day is not None
    assert next_day.path != first.path


def test_audit_date_filter_uses_utc_boundaries(client: TestClient, frozen_clock) -> None:
    headers = _owner_headers(client)
    response = client.get(
        "/api/v1/audit",
        params={"date_from": frozen_clock.now.date().isoformat(), "date_to": frozen_clock.now.date().isoformat()},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["total"] >= 1
    assert all(
        datetime.fromisoformat(entry["occurred_at"].replace("Z", "+00:00")).date() == frozen_clock.now.date()
        for entry in response.json()["entries"]
    )


def test_restore_completion_is_audited_once(database, settings, client: TestClient) -> None:
    _owner_headers(client)
    actor_id = audit_rows(database, "auth.setup_owner")[0].actor_employee_id
    assert actor_id is not None
    restore_id = str(uuid.uuid4())
    staging_dir = settings.backup_dir / "restore-staging"
    staging_dir.mkdir(parents=True)
    marker = staging_dir / f"{restore_id}.applied.json"
    marker.write_text(
        json.dumps(
            {
                "restore_id": restore_id,
                "backup_id": "a" * 64,
                "actor_employee_id": str(actor_id),
            }
        ),
        encoding="utf-8",
    )

    record_restore_completions(database, settings.backup_dir)
    record_restore_completions(database, settings.backup_dir)

    completed = audit_rows(database, "backup.restore_completed")
    assert len(completed) == 1
    assert completed[0].target_id == restore_id
    assert not marker.exists()


def test_local_recovery_helper_stages_only_a_verified_backup(
    database, settings, monkeypatch, capsys
) -> None:
    backup = create_backup(database.path, settings.backup_dir, app_version="test", kind="manual")
    monkeypatch.setenv("PRINTFLOW_DATA_DIR", str(settings.data_dir))

    assert stage_restore_cli([backup.sha256]) == 0
    result = json.loads(capsys.readouterr().out)
    restore_id = result["restore_id"]
    marker = json.loads(
        (settings.backup_dir / "restore-staging" / f"{restore_id}.json").read_text(encoding="utf-8")
    )
    assert marker["actor_employee_id"] is None
