"""Phase 7 M1: /api/v1/documents (upload, list, download, verify, remove).

Uploads go through the real separate checking process.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models import document as doc
from backend.app.services.documents import records, storage
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.db_helpers import raw_query
from backend.tests.order_helpers import (  # noqa: F401
    ORDERS,
    Person,
    Staff,
    error_code,
    moved,
    new_order,
    skip_complete_rule,
    staff,
)

DOCS = "/api/v1/documents"
SECRET_NAME = "Kwabena Owusu-Private CV.pdf"


def first_line_id(client: TestClient, who: Person, order_id: str) -> str:
    """The order's first active line (every new staff upload names a line, Phase 12 M5)."""
    response = client.get(f"/api/v1/orders/{order_id}", headers=who.headers)
    if response.status_code != 200:  # an order this person cannot see: any id
        return str(uuid.uuid4())
    return str(next(line["id"] for line in response.json()["lines"] if line["removed_at"] is None))


def upload(
    client: TestClient,
    who: Person,
    order_id: str,
    name: str | None,
    data: bytes,
    line_id: str | None = None,
    **headers: str,
) -> Response:
    sent = {**who.headers, **headers}
    if name is not None:
        sent["X-File-Name"] = quote(name)
    line = line_id if line_id is not None else first_line_id(client, who, order_id)
    return client.post(DOCS, params={"order_id": order_id, "order_line_id": line}, content=data, headers=sent)


def uploaded(
    client: TestClient, who: Person, order_id: str, name: str, data: bytes, line_id: str | None = None
) -> dict[str, Any]:
    response = upload(client, who, order_id, name, data, line_id)
    assert response.status_code == 201, response.text
    return dict(response.json())


def stored_files(settings: Settings) -> list[Path]:
    folder = settings.documents_dir / "originals"
    return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.exists() else []


def incoming_files(settings: Settings) -> list[Path]:
    folder = settings.documents_dir / "incoming"
    return sorted(folder.iterdir()) if folder.exists() else []


@pytest.fixture
def order(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return new_order(client, staff.cashier)


# --- uploading ------------------------------------------------------------------------------------


def test_operator_uploads_a_pdf(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, database: Database  # noqa: F811
) -> None:
    data = h.pdf_bytes(3)
    body = uploaded(client, staff.operator, order["id"], SECRET_NAME, data)
    digest = hashlib.sha256(data).hexdigest()
    assert body["name"] == SECRET_NAME
    assert body["order_id"] == order["id"]
    assert (body["type"], body["type_label"]) == ("pdf", "PDF")
    assert (body["status"], body["status_label"]) == ("ready", "Ready")
    assert (body["size_bytes"], body["sha256"], body["page_count"]) == (len(data), digest, 3)
    assert body["analysis"]["page_sizes"][0] == {"width_mm": 210, "height_mm": 297, "pages": 2}
    assert body["uploaded_by"] == {"id": str(staff.operator.id), "full_name": "Esi Asante"}
    assert body["removed"] is False

    # The original is stored unchanged, read-only, named only by its id.
    (path,) = stored_files(settings)
    assert path.read_bytes() == data
    assert path.name == uuid.UUID(body["id"]).hex
    assert path.parent.name == path.name[-2:]
    assert not os.stat(path).st_mode & stat.S_IWRITE
    assert incoming_files(settings) == []

    (row,) = audit_rows(database, "document.uploaded")
    assert row.actor_employee_id == staff.operator.id
    assert (row.target_type, row.target_id) == ("document", body["id"])
    assert details_of(row) == {
        "order_id": order["id"],
        "line_no": 1,
        "type": "pdf",
        "status": "ready",
        "size_bytes": len(data),
        "sha256": digest,
        "page_count": 3,
    }


@pytest.mark.parametrize(
    ("name", "data", "status", "page_count"),
    [
        ("photo.png", h.png_bytes(), "pending_conversion", None),
        ("photo.jpg", h.jpeg_bytes(), "pending_conversion", None),
        ("notes.txt", "Hello\n".encode(), "pending_conversion", None),
        ("letter.docx", h.ooxml_bytes("docx"), "needs_preparation", None),
        ("old.xls", h.xls_file(), "needs_preparation", None),
    ],
)
def test_each_type_gets_its_status(
    client: TestClient, staff: Staff, order: dict[str, Any], name: str, data: bytes, status: str, page_count: Any  # noqa: F811
) -> None:
    body = uploaded(client, staff.owner, order["id"], name, data)
    assert (body["status"], body["page_count"]) == (status, page_count)


def test_refused_file_is_not_kept_and_the_refusal_is_audited(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, database: Database  # noqa: F811
) -> None:
    program = b"MZ\x90\x00" + b"\x00" * 4000
    response = upload(client, staff.operator, order["id"], "invoice.pdf", program)
    assert error_code(response) == (422, "type_mismatch")
    assert "invoice" not in response.json()["error"]["message"]
    assert stored_files(settings) == [] and incoming_files(settings) == []
    assert raw_query(database.path, "SELECT count(*) FROM documents") == [(0,)]
    (row,) = audit_rows(database, "document.upload_refused")
    assert (row.outcome, row.target_type, row.target_id) == ("failure", "order", order["id"])
    assert details_of(row) == {
        "claimed_type": "pdf",
        "reason": "type_mismatch",
        "size_bytes": len(program),
        "sha256": hashlib.sha256(program).hexdigest(),
    }


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("letter.docx", h.ooxml_bytes("docx", main_type=h.DOCM_MAIN), "macros_not_allowed"),
        ("letter.docx", h.zip_bomb_docx(40), "zip_bomb"),
        ("old.doc", h.compound_file(h.stream("WordDocument", h.word_fib()), h.storage("Macros")), "macros_not_allowed"),
        ("locked.pdf", h.encrypted_pdf_bytes(), "encrypted_file"),
        ("photo.png", h.huge_png_header(), "image_too_large"),
    ],
)
def test_dangerous_files_are_refused_through_the_checking_process(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, name: str, data: bytes, code: str  # noqa: F811
) -> None:
    assert error_code(upload(client, staff.operator, order["id"], name, data)) == (422, code)
    assert stored_files(settings) == [] and incoming_files(settings) == []


def test_requests_refused_before_any_bytes_are_kept(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, database: Database  # noqa: F811
) -> None:
    pdf = h.pdf_bytes(1)
    assert error_code(upload(client, staff.operator, order["id"], None, pdf)) == (422, "invalid_file_name")
    assert error_code(upload(client, staff.operator, order["id"], "setup.exe", pdf)) == (422, "unsupported_type")
    assert error_code(upload(client, staff.operator, order["id"], "macro.docm", pdf)) == (422, "unsupported_type")
    assert error_code(upload(client, staff.operator, order["id"], "", pdf)) == (422, "invalid_file_name")
    bad_encoding = {**staff.operator.headers, "X-File-Name": "%FF%FE.pdf"}
    line = first_line_id(client, staff.operator, order["id"])
    response = client.post(DOCS, params={"order_id": order["id"], "order_line_id": line}, content=pdf, headers=bad_encoding)
    assert error_code(response) == (422, "invalid_file_name")
    assert error_code(upload(client, staff.operator, order["id"], "empty.pdf", b"")) == (422, "empty_file")

    def chunks() -> Iterator[bytes]:
        yield pdf

    response = client.post(
        DOCS,
        params={"order_id": order["id"], "order_line_id": line},
        content=chunks(),
        headers={**staff.operator.headers, "X-File-Name": "a.pdf"},
    )
    assert error_code(response) == (411, "length_required")
    assert error_code(upload(client, staff.operator, str(uuid.uuid4()), "a.pdf", pdf)) == (404, "not_found")
    assert stored_files(settings) == [] and incoming_files(settings) == []
    assert audit_rows(database, "document.upload_refused") == []


def test_size_limit_is_enforced_before_reading(
    client: TestClient, staff: Staff, order: dict[str, Any], monkeypatch: pytest.MonkeyPatch, settings: Settings  # noqa: F811
) -> None:
    monkeypatch.setattr(doc, "MAX_FILE_BYTES", 1000)
    response = upload(client, staff.operator, order["id"], "notes.txt", b"a" * 1001)
    assert error_code(response) == (413, "file_too_large")
    assert uploaded(client, staff.operator, order["id"], "notes.txt", b"a" * 1000)["size_bytes"] == 1000


def test_body_must_match_the_announced_size(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings  # noqa: F811
) -> None:
    longer = upload(client, staff.operator, order["id"], "notes.txt", b"a" * 50, **{"Content-Length": "10"})
    assert error_code(longer) == (400, "size_mismatch")
    shorter = upload(client, staff.operator, order["id"], "notes.txt", b"a" * 10, **{"Content-Length": "50"})
    assert error_code(shorter) == (400, "upload_interrupted")
    assert stored_files(settings) == [] and incoming_files(settings) == []


def test_not_enough_disk_space(
    client: TestClient, staff: Staff, order: dict[str, Any], monkeypatch: pytest.MonkeyPatch, settings: Settings  # noqa: F811
) -> None:
    monkeypatch.setattr(storage, "MIN_FREE_BYTES_AFTER_UPLOAD", 1 << 62)
    assert error_code(upload(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))) == (507, "disk_full")
    assert stored_files(settings) == [] and incoming_files(settings) == []


def test_file_is_not_kept_when_recording_fails(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    database: Database,
) -> None:
    """The order is cancelled while the file is being checked: the upload is
    refused at the last step and the already-stored original is deleted."""
    cancel = client.post(
        f"{ORDERS}/{order['id']}/cancel",
        json={"reason": "Customer changed their mind", "version": order["version"]},
        headers=staff.owner.headers,  # T1: only the Owner/Admin cancels
    )
    assert cancel.status_code == 200, cancel.text
    monkeypatch.setattr(records, "check_upload_allowed", lambda *args: None)
    assert error_code(upload(client, staff.owner, order["id"], "a.pdf", h.pdf_bytes(1))) == (409, "order_closed")
    assert stored_files(settings) == [] and incoming_files(settings) == []
    assert raw_query(database.path, "SELECT count(*) FROM documents") == [(0,)]


# --- permissions and visibility ----------------------------------------------------------------------


def test_cashiers_view_but_cannot_upload_to_others_orders_or_remove(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    # T3: a cashier may attach files only to desk orders they made (see
    # test_pen_drive_files.py); an order someone else made stays closed to them.
    owners = new_order(client, staff.owner)
    response = upload(client, staff.cashier, owners["id"], "a.pdf", h.pdf_bytes(1))
    assert error_code(response) == (403, "forbidden")

    body = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))
    listed = client.get(DOCS, params={"order_id": order["id"]}, headers=staff.cashier.headers)
    assert [d["id"] for d in listed.json()["documents"]] == [body["id"]]
    assert client.get(f"{DOCS}/{body['id']}", headers=staff.cashier.headers).status_code == 200
    assert client.get(f"{DOCS}/{body['id']}/file", headers=staff.cashier.headers).status_code == 200
    removal = client.post(f"{DOCS}/{body['id']}/remove", json={"reason": "wrong file"}, headers=staff.cashier.headers)
    assert error_code(removal) == (403, "forbidden")


def test_signing_in_is_required(client: TestClient, staff: Staff, order: dict[str, Any]) -> None:  # noqa: F811
    from backend.tests.conftest import AUTH_HEADERS

    response = client.post(
        DOCS, params={"order_id": order["id"]}, content=b"%PDF-", headers={**AUTH_HEADERS, "X-File-Name": "a.pdf"}
    )
    assert error_code(response) == (401, "session_invalid")
    assert error_code(client.get(DOCS, params={"order_id": order["id"]}, headers=AUTH_HEADERS)) == (401, "session_invalid")


@pytest.mark.usefixtures("skip_complete_rule")
def test_documents_follow_their_orders_visibility(
    client: TestClient, staff: Staff, order: dict[str, Any]  # noqa: F811
) -> None:
    body = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))
    current = moved(client, staff.cashier, order, "in_progress")
    current = moved(client, staff.cashier, current, "ready_for_pickup")
    moved(client, staff.cashier, current, "collected")

    # Operators see open orders only, so the collected order's document is gone for them.
    for path in (f"{DOCS}/{body['id']}", f"{DOCS}/{body['id']}/file"):
        assert error_code(client.get(path, headers=staff.operator.headers)) == (404, "not_found")
    assert error_code(client.post(f"{DOCS}/{body['id']}/verify", headers=staff.operator.headers)) == (404, "not_found")
    listing = client.get(DOCS, params={"order_id": order["id"]}, headers=staff.operator.headers)
    assert error_code(listing) == (404, "not_found")
    # Cashiers (orders.view_all) still see it; nobody can add to or remove from a closed order.
    assert client.get(f"{DOCS}/{body['id']}", headers=staff.cashier.headers).status_code == 200
    assert error_code(upload(client, staff.owner, order["id"], "b.pdf", h.pdf_bytes(1))) == (409, "order_closed")
    assert error_code(upload(client, staff.operator, order["id"], "b.pdf", h.pdf_bytes(1))) == (404, "not_found")
    removal = client.post(f"{DOCS}/{body['id']}/remove", json={"reason": "wrong file"}, headers=staff.owner.headers)
    assert error_code(removal) == (409, "order_closed")


# --- download, integrity, removal -------------------------------------------------------------------


def test_download_returns_the_original_unchanged(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database  # noqa: F811
) -> None:
    data = h.ooxml_bytes("docx")
    body = uploaded(client, staff.operator, order["id"], "Lettre d'Amélie.docx", data)
    response = client.get(f"{DOCS}/{body['id']}/file", headers=staff.cashier.headers)
    assert response.status_code == 200
    assert response.content == data
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert response.headers["content-disposition"].startswith("attachment; filename*=utf-8''Lettre%20d%27Am%C3%A9lie.docx")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    (row,) = audit_rows(database, "document.downloaded")
    assert (row.actor_employee_id, row.target_id) == (staff.cashier.id, body["id"])


def test_integrity_check_finds_changed_and_missing_files(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, database: Database  # noqa: F811
) -> None:
    body = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))
    verify = client.post(f"{DOCS}/{body['id']}/verify", headers=staff.cashier.headers)
    assert verify.json() == {"document_id": body["id"], "ok": True, "result": "ok"}

    (path,) = stored_files(settings)
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    path.write_bytes(path.read_bytes() + b"%tampered")
    verify = client.post(f"{DOCS}/{body['id']}/verify", headers=staff.cashier.headers)
    assert verify.json() == {"document_id": body["id"], "ok": False, "result": "changed"}
    download = client.get(f"{DOCS}/{body['id']}/file", headers=staff.cashier.headers)
    assert error_code(download) == (409, "file_integrity_failed")

    path.unlink()
    verify = client.post(f"{DOCS}/{body['id']}/verify", headers=staff.cashier.headers)
    assert verify.json()["result"] == "missing"

    results = [(r.outcome, details_of(r)["result"]) for r in audit_rows(database, "document.integrity_checked")]
    assert results == [("success", "ok"), ("failure", "changed"), ("failure", "changed"), ("failure", "missing")]
    assert audit_rows(database, "document.downloaded") == []


def test_removal_needs_a_reason_and_keeps_the_file(
    client: TestClient, staff: Staff, order: dict[str, Any], settings: Settings, database: Database  # noqa: F811
) -> None:
    body = uploaded(client, staff.operator, order["id"], "a.pdf", h.pdf_bytes(1))
    url = f"{DOCS}/{body['id']}/remove"
    assert error_code(client.post(url, json={"reason": " x "}, headers=staff.operator.headers)) == (422, "reason_required")
    assert error_code(client.post(url, json={"reason": "x" * 501}, headers=staff.operator.headers)) == (422, "invalid_reason")
    assert client.post(url, json={}, headers=staff.operator.headers).status_code == 422

    removed = client.post(url, json={"reason": "  Customer sent  the wrong file "}, headers=staff.operator.headers)
    assert removed.status_code == 200, removed.text
    out = removed.json()
    assert out["removed"] is True
    assert out["removal_reason"] == "Customer sent the wrong file"
    assert out["removed_by"] == {"id": str(staff.operator.id), "full_name": "Esi Asante"}

    listing = client.get(DOCS, params={"order_id": order["id"]}, headers=staff.operator.headers).json()
    assert listing["documents"] == []
    listing = client.get(
        DOCS, params={"order_id": order["id"], "include_removed": "true"}, headers=staff.operator.headers
    ).json()
    assert [d["id"] for d in listing["documents"]] == [body["id"]]

    assert error_code(client.post(url, json={"reason": "again"}, headers=staff.operator.headers)) == (409, "document_removed")
    assert error_code(client.get(f"{DOCS}/{body['id']}/file", headers=staff.owner.headers)) == (409, "document_removed")
    assert len(stored_files(settings)) == 1  # retention is an open decision: the file stays
    (row,) = audit_rows(database, "document.removed")
    assert details_of(row) == {"order_id": order["id"]}


# --- privacy ------------------------------------------------------------------------------------------


def test_file_names_never_reach_logs_or_the_audit_log(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    body = uploaded(client, staff.operator, order["id"], SECRET_NAME, h.pdf_bytes(1))
    upload(client, staff.operator, order["id"], "Kwabena Owusu-Private CV.docx", h.pdf_bytes(1))  # refused
    client.get(f"{DOCS}/{body['id']}/file", headers=staff.operator.headers)
    client.post(f"{DOCS}/{body['id']}/verify", headers=staff.operator.headers)
    client.post(f"{DOCS}/{body['id']}/remove", json={"reason": "duplicate"}, headers=staff.operator.headers)

    assert "Kwabena" not in caplog.text and "Private CV" not in caplog.text
    everything = json.dumps(raw_query(database.path, "SELECT * FROM audit_log"), default=str)
    assert "Kwabena" not in everything and "Private" not in everything
