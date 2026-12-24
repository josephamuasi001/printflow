"""Phase 8: explicit prepared-PDF handoff, per-attempt history and permissions."""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.migrations import apply_migrations
from backend.app.db.session import Database
from backend.app.models.document import Document
from backend.app.services.documents import preparation, storage
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows
from backend.tests.order_helpers import Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.test_documents_api import DOCS, uploaded
from backend.tests.test_order_pricing_database import _downgrade

JOBS = "/api/v1/print-jobs"


def attempt_body(client: TestClient, who: Any, document_id: str) -> dict[str, Any]:
    """Confirm what the file's line asks for, choosing what it does not say
    (as the print dialog does, Phase 12 M5)."""
    requested = client.get(f"{JOBS}/settings/{document_id}", headers=who.headers).json()
    wanted = requested.get("settings") or {}
    defaults = {"paper": "A4", "colour": "black_white", "sides": "single", "copies": 1}
    confirmed = {name: wanted.get(name) or default for name, default in defaults.items()}
    return {
        "document_id": document_id,
        "confirmed": {**confirmed, "chosen_by_staff": requested.get("missing", [])},
    }


@pytest.fixture
def order(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return new_order(client, staff.cashier)


@pytest.fixture
def prepared_pdf(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    database: Database,
    settings: Settings,
) -> tuple[dict[str, Any], bytes]:
    data = h.pdf_bytes(2)
    document = uploaded(client, staff.operator, order["id"], "job.pdf", data)
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    return document, data


def test_submission_is_not_printed_until_staff_confirms(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    prepared_pdf: tuple[dict[str, Any], bytes],
    database: Database,
) -> None:
    document, pdf = prepared_pdf
    created = client.post(JOBS, json=attempt_body(client, staff.cashier, document["id"]), headers=staff.cashier.headers)
    assert created.status_code == 201, created.text
    attempt = created.json()
    assert attempt["outcome"] == "pending"

    handoff = client.get(f"{JOBS}/{attempt['id']}/file", headers=staff.cashier.headers)
    assert handoff.status_code == 200
    assert handoff.headers["content-type"] == "application/pdf"
    assert handoff.headers["cache-control"] == "no-store"
    assert handoff.content == pdf

    submitted = client.post(
        f"{JOBS}/{attempt['id']}/submitted",
        json={"printer_name": "Microsoft Print to PDF"},
        headers=staff.cashier.headers,
    )
    assert submitted.status_code == 200
    assert submitted.json()["outcome"] == "submitted"
    assert submitted.json()["submitted_at"] is not None

    printed = client.post(
        f"{JOBS}/{attempt['id']}/confirm",
        json={"outcome": "printed"},
        headers=staff.cashier.headers,
    )
    assert printed.status_code == 200
    assert printed.json()["outcome"] == "printed"
    assert error_code(
        client.post(
            f"{JOBS}/{attempt['id']}/confirm",
            json={"outcome": "failed", "reason": "late report"},
            headers=staff.cashier.headers,
        )
    ) == (409, "print_attempt_closed")

    queue = client.get(JOBS, headers=staff.cashier.headers)
    assert queue.status_code == 200
    item = next(row for row in queue.json()["documents"] if row["document"]["id"] == document["id"])
    assert item["order_number"] == order["order_number"]
    assert item["attempts"][0]["outcome"] == "printed"
    assert [row.action for row in audit_rows(database) if row.action.startswith("print_job.")] == [
        "print_job.started",
        "print_job.file_verified",
        "print_job.submitted",
        "print_job.outcome_confirmed",
    ]


def test_cancelled_attempt_can_be_retried_without_reupload(
    client: TestClient,
    staff: Staff,  # noqa: F811
    prepared_pdf: tuple[dict[str, Any], bytes],
) -> None:
    document, _pdf = prepared_pdf
    first = client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers).json()
    assert error_code(
        client.post(
            f"{JOBS}/{first['id']}/confirm",
            json={"outcome": "printed"},
            headers=staff.operator.headers,
        )
    ) == (409, "submission_required")
    cancelled = client.post(
        f"{JOBS}/{first['id']}/confirm",
        json={"outcome": "cancelled", "reason": "Wrong printer selected"},
        headers=staff.operator.headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["outcome"] == "cancelled"
    assert cancelled.json()["reason"] == "Wrong printer selected"

    second = client.post(JOBS, json=attempt_body(client, staff.operator, document["id"]), headers=staff.operator.headers)
    assert second.status_code == 201
    assert second.json()["id"] != first["id"]
    submitted = client.post(
        f"{JOBS}/{second.json()['id']}/submitted",
        json={"printer_name": "Office Printer"},
        headers=staff.operator.headers,
    )
    assert submitted.status_code == 200
    failed = client.post(
        f"{JOBS}/{second.json()['id']}/confirm",
        json={"outcome": "failed", "reason": "Printer reported a paper jam"},
        headers=staff.operator.headers,
    )
    assert failed.status_code == 200
    assert failed.json()["reason"] == "Printer reported a paper jam"

    # T2: it was sent to the printer once, so printing again is a reprint and needs a reason.
    retry_body = {**attempt_body(client, staff.operator, document["id"]), "reprint_reason": "Paper jam, printing again"}
    retry = client.post(JOBS, json=retry_body, headers=staff.operator.headers)
    assert retry.status_code == 201
    assert retry.json()["id"] not in {first["id"], second.json()["id"]}
    queue = client.get(JOBS, headers=staff.operator.headers).json()["documents"]
    item = next(row for row in queue if row["document"]["id"] == document["id"])
    assert [row["outcome"] for row in item["attempts"]] == ["pending", "failed", "cancelled"]


def test_unprepared_or_changed_documents_cannot_be_printed(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    settings: Settings,
    database: Database,
) -> None:
    pending = uploaded(client, staff.operator, order["id"], "pending.pdf", h.pdf_bytes())
    assert error_code(
        client.post(JOBS, json=attempt_body(client, staff.operator, pending["id"]), headers=staff.operator.headers)
    ) == (409, "not_prepared")
    assert client.get(f"{DOCS}/{pending['id']}/prepared", headers=staff.operator.headers).status_code == 409

    document = uploaded(client, staff.operator, order["id"], "changed.pdf", h.pdf_bytes())
    while preparation.prepare_next(database, settings.documents_dir) is not None:
        pass
    started = client.post(JOBS, json=attempt_body(client, staff.cashier, document["id"]), headers=staff.cashier.headers)
    assert started.status_code == 201
    attempt_id = started.json()["id"]
    with database.read() as session:
        row = session.get(Document, uuid.UUID(document["id"]))
        assert row is not None
        prepared_path = storage.path_of(settings.documents_dir, row.prepared_key or "")
    os.chmod(prepared_path, 0o600)
    prepared_path.write_bytes(prepared_path.read_bytes() + b"% changed")

    handoff = client.get(f"{JOBS}/{attempt_id}/file", headers=staff.cashier.headers)
    assert error_code(handoff) == (409, "file_integrity_failed")
    assert audit_rows(database, "document.integrity_checked")[-1].outcome == "failure"
    queue = client.get(JOBS, headers=staff.cashier.headers).json()["documents"]
    item = next(row for row in queue if row["document"]["id"] == document["id"])
    assert item["attempts"][0]["outcome"] == "failed"


def test_cashier_can_print_but_cannot_upload_to_others_orders_or_remove(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
) -> None:
    document = uploaded(client, staff.operator, order["id"], "staff.pdf", h.pdf_bytes())
    # T3: cashiers attach files only to desk orders they made; not to an order someone else made.
    owners = new_order(client, staff.owner)
    response = client.post(
        f"{DOCS}?order_id={owners['id']}&order_line_id={owners['lines'][0]['id']}",
        content=h.pdf_bytes(),
        headers={**staff.cashier.headers, "X-File-Name": "cashier.pdf"},
    )
    assert error_code(response) == (403, "forbidden")
    assert error_code(
        client.post(
            f"{DOCS}/{document['id']}/remove",
            json={"reason": "Not allowed"},
            headers=staff.cashier.headers,
        )
    ) == (403, "forbidden")


def test_migration_requeues_existing_pdf_documents(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    database: Database,
) -> None:
    # Upload with today's app, then go back to 0009 (foreign keys off while
    # tables with rows are rebuilt, as the app does) and give the document
    # its old state in plain SQL: the current models expect today's schema.
    document = uploaded(client, staff.operator, order["id"], "legacy.pdf", h.pdf_bytes())
    # A file from before migration 0014 had no line (0014 refuses to go back
    # once files are linked): clear it with the guarding trigger set aside.
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_documents_facts_fixed")
        connection.exec_driver_sql("UPDATE documents SET order_line_id = NULL")
    _downgrade(database, "0009")
    with database.engine.begin() as connection:
        result = connection.exec_driver_sql(
            "UPDATE documents SET preview_pages = 2, preparation_error = 'old_preview_failure' WHERE id = ?",
            (uuid.UUID(document["id"]).hex,),
        )
        assert result.rowcount == 1

    apply_migrations(database.path)
    with database.read() as session:
        row = session.get(Document, uuid.UUID(document["id"]))
        assert row is not None
        assert row.preview_pages is None
        assert row.preparation_error is None
