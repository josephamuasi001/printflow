"""D1: a small picture of each file's first page on the customer's page.

Drawn in the separate checking process (never in the server), at upload for
PDFs and photos, and after the pages are counted for Office files (P5). Only
the customer with the request's private token can fetch their pictures, and
the pictures go when the file or the draft goes.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import office, storage
from backend.app.services.portal import counting
from backend.tests import document_helpers as h
from backend.tests.order_helpers import staff  # noqa: F401
from backend.tests.portal_helpers import draft, key, portal, printing, start, upload  # noqa: F401
from backend.tests.pricing_helpers import ok

PNG = b"\x89PNG\r\n\x1a\n"


def _thumb(portal: TestClient, key: str, token: str | None, item_id: str) -> Any:  # noqa: F811
    headers = {"X-Portal-Token": token} if token else {}
    return portal.get(f"/p/{key}/api/request/files/{item_id}/thumbnail", headers=headers)


def test_pdfs_and_photos_get_a_first_page_picture(
    portal: TestClient, key: str, printing: Any, settings: Settings  # noqa: F811
) -> None:
    token = start(portal, key)["token"]
    body = ok(upload(portal, key, token, "Thesis.pdf", h.pdf_bytes(3)), 201)
    body = ok(upload(portal, key, token, "Photo.jpg", h.jpeg_bytes(400, 300)), 201)
    assert all(file["has_thumbnail"] for file in body["files"])
    for file in body["files"]:
        picture = _thumb(portal, key, token, file["id"])
        assert picture.status_code == 200 and picture.headers["content-type"] == "image/png"
        assert picture.content.startswith(PNG) and len(picture.content) < 200_000

    # Only with the request's own token; never another request's file.
    pdf_id = body["files"][0]["id"]
    assert _thumb(portal, key, None, pdf_id).status_code in (401, 403, 404)
    other = start(portal, key)["token"]
    assert _thumb(portal, key, other, pdf_id).status_code == 404

    # Removing the file removes its picture.
    portal.delete(f"/p/{key}/api/request/files/{pdf_id}", headers={"X-Portal-Token": token})
    assert not (settings.documents_dir / storage.PORTAL_THUMBNAILS / f"{uuid.UUID(pdf_id).hex}.png").exists()


def test_office_files_get_their_picture_after_counting(
    portal: TestClient, key: str, printing: Any, database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def convert(source: Path, kind: str, work: Path, **_: Any) -> dict[str, Any]:
        work.mkdir(parents=True, exist_ok=True)
        (work / "office.pdf").write_bytes(h.pdf_bytes(2, landscape_last=False))
        return {"ok": True, "pdf": work / "office.pdf"}

    monkeypatch.setattr(office, "ENABLED", True)
    monkeypatch.setattr(office, "convert", convert)
    token = start(portal, key)["token"]
    body = ok(upload(portal, key, token, "Letter.docx", h.ooxml_bytes()), 201)
    assert body["files"][0]["has_thumbnail"] is False
    counting.count_next(database, settings.documents_dir)
    (file,) = draft(portal, key, token)["files"]
    assert file["has_thumbnail"] is True
    assert _thumb(portal, key, token, file["id"]).content.startswith(PNG)


def test_the_page_may_show_pictures_it_fetched_itself() -> None:
    from backend.app.portal.app import PAGE_CSP

    assert "img-src 'self' blob:;" in PAGE_CSP
    assert "unsafe-inline" not in PAGE_CSP and "data:" not in PAGE_CSP and "http" not in PAGE_CSP
