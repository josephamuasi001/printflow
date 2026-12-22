"""P5: Word, Excel and PowerPoint files are counted before the customer sends.

The shop PC's Office converts a copy and the pages are counted, so the file is
priced with the customer's choices before they press Send. Office is replaced
here by a stand-in that "converts" to a PDF with a known number of pages.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import office
from backend.app.services.portal import counting
from backend.tests import document_helpers as h
from backend.tests.order_helpers import ORDERS, Staff, staff  # noqa: F401
from backend.tests.portal_helpers import choose, draft, key, portal, printing, send, start, upload  # noqa: F401
from backend.tests.pricing_helpers import ok


@pytest.fixture
def word(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Office present; the stand-in makes a PDF with `pages` pages (or fails)."""
    state: dict[str, Any] = {"pages": 3, "fail": False, "calls": 0}

    def convert(source: Path, kind: str, work: Path, **_: Any) -> dict[str, Any]:
        state["calls"] += 1
        assert source.is_file() and kind == "docx"
        if state["fail"]:
            return {"ok": False, "code": "office_not_installed", "message": "Office is not installed."}
        work.mkdir(parents=True, exist_ok=True)
        pdf = work / "office.pdf"
        pdf.write_bytes(h.pdf_bytes(state["pages"], landscape_last=False))
        return {"ok": True, "pdf": pdf}

    monkeypatch.setattr(office, "ENABLED", True)
    monkeypatch.setattr(office, "convert", convert)
    return state


def _new(portal: TestClient, key: str) -> str:  # noqa: F811
    return start(portal, key)["token"]


def _word_file(portal: TestClient, key: str, token: str, name: str = "Report.docx") -> dict[str, Any]:  # noqa: F811
    return ok(upload(portal, key, token, name, h.ooxml_bytes()), 201)


def test_an_office_file_is_priced_before_sending(
    portal: TestClient, key: str, printing: Any, word: dict[str, Any], database: Database, settings: Settings,  # noqa: F811
    client: TestClient, staff: Staff,  # noqa: F811
) -> None:
    token = _new(portal, key)
    body = _word_file(portal, key, token)
    (file,) = body["files"]
    assert file["unpriced_reason"] == "counting_pages"
    assert body["quote"]["counting_files"] == 1 and body["quote"]["complete"] is False

    # Sending now is refused: the price is not known yet.
    refused = send(portal, key, token, body["quote"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "still_counting"

    assert counting.count_next(database, settings.documents_dir) == uuid_of(file)
    body = draft(portal, key, token)
    (file,) = body["files"]
    assert file["page_count"] == 3 and file["price"] == "GHS 1.50"  # 3 sides x GHS 0.50
    assert body["quote"]["counting_files"] == 0 and body["quote"]["complete"] is True
    assert word["calls"] == 1

    # The customer changes the choices: priced at once, no new count.
    body = ok(choose(portal, key, token, file["id"], copies=2))
    assert body["files"][0]["price"] == "GHS 3.00"

    # Sent: the order has a priced line and a total, like a PDF order.
    ok(send(portal, key, token, body["quote"]))
    orders = ok(client.get(ORDERS, params={"source": "portal", "status": []}, headers=staff.owner.headers))["orders"]
    assert orders[0]["total_pesewas"] == 300
    assert counting.count_next(database, settings.documents_dir) is None


def uuid_of(file: dict[str, Any]) -> Any:
    import uuid

    return uuid.UUID(file["id"])


def test_a_failed_count_is_priced_by_the_shop(
    portal: TestClient, key: str, printing: Any, word: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    word["fail"] = True
    token = _new(portal, key)
    _word_file(portal, key, token)
    counting.count_next(database, settings.documents_dir)
    body = draft(portal, key, token)
    assert body["files"][0]["unpriced_reason"] == "priced_by_shop"
    assert body["quote"]["complete"] is True, "it can still be sent; the shop prices it"


def test_at_most_ten_files_are_counted(
    portal: TestClient, key: str, printing: Any, word: dict[str, Any]  # noqa: F811
) -> None:
    token = _new(portal, key)
    for number in range(11):
        body = _word_file(portal, key, token, f"Chapter {number + 1}.docx")
    reasons = [f["unpriced_reason"] for f in body["files"]]
    assert reasons.count("counting_pages") == 10
    assert reasons.count("priced_by_shop") == 1


def test_without_office_nothing_waits(portal: TestClient, key: str, printing: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(office, "ENABLED", False)
    token = _new(portal, key)
    body = _word_file(portal, key, token)
    assert body["files"][0]["unpriced_reason"] == "priced_by_shop"
    assert body["quote"]["counting_files"] == 0


@pytest.mark.office
@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Microsoft Office runs on Windows")
def test_real_word_counts_a_customers_file(
    portal: TestClient, key: str, printing: Any, database: Database, settings: Settings  # noqa: F811
) -> None:
    """End to end with the Word installed on this PC (skipped without it)."""
    token = _new(portal, key)
    rtf = b"{\\rtf1\\ansi{\\fonttbl{\\f0 Arial;}}\\f0\\fs48 One\\page Two\\page Three\\par}"
    body = ok(upload(portal, key, token, "Three pages.rtf", rtf), 201)
    assert body["files"][0]["unpriced_reason"] == "counting_pages"
    counting.count_next(database, settings.documents_dir)
    (file,) = draft(portal, key, token)["files"]
    if file["unpriced_reason"] == "priced_by_shop":
        pytest.skip("Microsoft Word is not installed or could not convert here")
    assert (file["page_count"], file["price"]) == (3, "GHS 1.50")
