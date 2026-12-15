"""Phase 7 M2: the preparation queue, prepared PDFs and previews."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import isolation, preparation, storage
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows
from backend.tests.order_helpers import Staff, error_code, new_order, staff  # noqa: F401
from backend.tests.test_documents_api import DOCS, uploaded


@pytest.fixture
def order(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    return new_order(client, staff.cashier)


def run_queue(database: Database, settings: Settings) -> int:
    done = 0
    while preparation.prepare_next(database, settings.documents_dir) is not None:
        done += 1
    return done


def get(client: TestClient, staff: Staff, document: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    return dict(client.get(f"{DOCS}/{document['id']}", headers=staff.cashier.headers).json())


def test_image_becomes_an_a4_pdf_and_the_original_is_untouched(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    data = h.png_bytes(400, 300)
    body = uploaded(client, staff.operator, order["id"], "photo.png", data)
    assert body["status"] == "pending_conversion"
    assert run_queue(database, settings) == 1

    after = get(client, staff, body)
    assert (after["status"], after["page_count"], after["preview_pages"], after["preparation_error"]) == ("ready", 1, 1, None)
    pdf = client.get(f"{DOCS}/{body['id']}/prepared", headers=staff.cashier.headers)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert "photo.pdf" in pdf.headers["content-disposition"]
    assert hashlib.sha256(pdf.content).hexdigest() == after["prepared_sha256"]
    assert len(pdf.content) == after["prepared_size_bytes"]
    with pymupdf.open(stream=pdf.content, filetype="pdf") as document:
        assert (round(document[0].rect.width), round(document[0].rect.height)) == (842, 595)  # A4 landscape

    original = client.get(f"{DOCS}/{body['id']}/file", headers=staff.cashier.headers)
    assert original.content == data  # never changed
    prepared_files = list((settings.documents_dir / "prepared").rglob("*.pdf"))
    assert len(prepared_files) == 1 and not os.stat(prepared_files[0]).st_mode & stat.S_IWRITE
    preview = client.get(f"{DOCS}/{body['id']}/previews/1", headers=staff.operator.headers)
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    assert error_code(client.get(f"{DOCS}/{body['id']}/previews/2", headers=staff.operator.headers)) == (409, "not_prepared")
    assert [r.outcome for r in audit_rows(database, "document.prepared")] == ["success"]
    assert not any((settings.documents_dir / "work").iterdir())


def test_text_file_is_paginated(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    text = "\n".join(f"Line {n} " + "word " * 30 for n in range(70)) + "\fSecond part\n"
    body = uploaded(client, staff.operator, order["id"], "notes.txt", text.encode())
    run_queue(database, settings)
    after = get(client, staff, body)
    # 70 lines of ~155 characters wrap to 2 rows each: 140 rows -> 3 pages, plus 1 after the form feed.
    assert (after["status"], after["page_count"], after["preview_pages"]) == ("ready", 4, 4)


def test_pdf_gets_previews_and_is_its_own_print_file(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    data = h.pdf_bytes(3)
    body = uploaded(client, staff.operator, order["id"], "a.pdf", data)
    run_queue(database, settings)
    after = get(client, staff, body)
    assert (after["status"], after["preview_pages"], after["prepared_sha256"]) == ("ready", 3, hashlib.sha256(data).hexdigest())
    assert after["prepared_size_bytes"] == len(data)
    assert client.get(f"{DOCS}/{body['id']}/prepared", headers=staff.cashier.headers).content == data
    assert run_queue(database, settings) == 0  # done once, not repeated


def test_office_files_wait_for_staff(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    body = uploaded(client, staff.operator, order["id"], "letter.docx", h.ooxml_bytes("docx"))
    assert run_queue(database, settings) == 0
    assert get(client, staff, body)["status"] == "needs_preparation"
    assert error_code(client.get(f"{DOCS}/{body['id']}/prepared", headers=staff.cashier.headers)) == (409, "not_prepared")


def test_failure_is_recorded_and_can_be_retried(
    client: TestClient,
    staff: Staff,  # noqa: F811
    order: dict[str, Any],
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = uploaded(client, staff.operator, order["id"], "photo.png", h.png_bytes())
    real = isolation.run_preparation
    monkeypatch.setattr(isolation, "run_preparation", lambda *a, **k: dict(isolation.TIMEOUT_RESULT))
    assert run_queue(database, settings) == 1  # failed once, not retried in a loop
    failed = get(client, staff, body)
    assert (failed["status"], failed["preparation_error"]) == ("conversion_failed", "analysis_timeout")
    assert [r.outcome for r in audit_rows(database, "document.preparation_failed")] == ["failure"]

    url = f"{DOCS}/{body['id']}/prepare"
    assert error_code(client.post(url, headers=staff.cashier.headers)) == (403, "forbidden")
    assert client.post(url, headers=staff.operator.headers).json()["status"] == "pending_conversion"
    monkeypatch.setattr(isolation, "run_preparation", real)
    run_queue(database, settings)
    assert get(client, staff, body)["status"] == "ready"
    assert error_code(client.post(url, headers=staff.operator.headers)) == (409, "nothing_to_retry")


def test_real_timeout_kills_the_conversion(tmp_path: Path) -> None:
    import sys

    result = isolation.run_preparation(
        tmp_path / "x", "png", "", tmp_path, timeout=2, _command=[sys.executable, "-c", "import time; time.sleep(60)"]
    )
    assert result == isolation.TIMEOUT_RESULT


def test_changed_files_are_not_served_or_converted(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    body = uploaded(client, staff.operator, order["id"], "photo.png", h.png_bytes())
    run_queue(database, settings)
    (prepared,) = (settings.documents_dir / "prepared").rglob("*.pdf")
    os.chmod(prepared, stat.S_IREAD | stat.S_IWRITE)
    prepared.write_bytes(prepared.read_bytes() + b"%x")
    for path in ("previews/1", "prepared"):
        assert error_code(client.get(f"{DOCS}/{body['id']}/{path}", headers=staff.cashier.headers)) == (
            409,
            "file_integrity_failed",
        )

    second = uploaded(client, staff.operator, order["id"], "b.png", h.png_bytes())
    (original,) = [p for p in (settings.documents_dir / "originals").rglob("*") if p.name == second["id"].replace("-", "")]
    os.chmod(original, stat.S_IREAD | stat.S_IWRITE)
    original.write_bytes(b"\x89PNG changed")
    run_queue(database, settings)
    assert get(client, staff, second)["preparation_error"] == "original_changed"


def test_a_recorded_prepared_pdf_cannot_be_swapped(
    client: TestClient, staff: Staff, order: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    uploaded(client, staff.operator, order["id"], "photo.png", h.png_bytes())
    run_queue(database, settings)
    connection = sqlite3.connect(database.path)
    try:
        for change in ("prepared_sha256 = '{}'".format("0" * 64), "prepared_key = NULL", "prepared_size_bytes = 1"):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(f"UPDATE documents SET {change}")
        connection.execute("UPDATE documents SET preview_pages = 2")  # previews may be redone
    finally:
        connection.close()


def test_startup_clears_unfinished_work(tmp_path: Path) -> None:
    folder = storage.new_work_dir(tmp_path)
    (folder / "prepared.pdf").write_bytes(b"x")
    os.chmod(folder / "prepared.pdf", stat.S_IREAD)
    storage.clean_work(tmp_path)
    assert not (tmp_path / "work").exists()
