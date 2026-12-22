"""P7: edit a customer's Word file, then update the price with one click.

The whole flow on a phone order: the Word file is counted before sending
(P5, 3 pages), staff open it in Word, save an edit, press Done editing (the
edited copy becomes the line's new file, the old one is kept as removed),
Word converts it again (4 pages), staff see old and new price and press
Update price, and the customer's tracking page shows the change. Office is a
stand-in here.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import office, preparation, storage
from backend.app.services.portal import counting
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import ORDERS, Staff, error_code, staff  # noqa: F401
from backend.tests.portal_helpers import draft, key, portal, printing, send, start, track, upload  # noqa: F401
from backend.tests.pricing_helpers import ok

DOCS = "/api/v1/documents"


@pytest.fixture
def word(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"pages": 3}

    def convert(source: Path, kind: str, work: Path, **_: Any) -> dict[str, Any]:
        work.mkdir(parents=True, exist_ok=True)
        pdf = work / "office.pdf"
        pdf.write_bytes(h.pdf_bytes(state["pages"], landscape_last=False))
        return {"ok": True, "pdf": pdf}

    monkeypatch.setattr(office, "ENABLED", True)
    monkeypatch.setattr(office, "convert", convert)
    return state


def _phone_order(portal: TestClient, key: str, database: Database, settings: Settings, client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    token = start(portal, key)["token"]
    ok(upload(portal, key, token, "Essay.docx", h.ooxml_bytes()), 201)
    counting.count_next(database, settings.documents_dir)
    ok(send(portal, key, token, draft(portal, key, token)["quote"]))
    [summary] = ok(client.get(ORDERS, params={"source": "portal", "status": []}, headers=staff.owner.headers))["orders"]
    order = ok(client.get(f"{ORDERS}/{summary['id']}", headers=staff.owner.headers))
    order = ok(client.post(f"{ORDERS}/{order['id']}/accept", json={"version": order["version"]}, headers=staff.owner.headers))
    preparation.prepare_next(database, settings.documents_dir)  # Word converts the original (R2)
    return {"token": token, "order": order}


def _documents(client: TestClient, who: Any, order_id: str) -> list[dict[str, Any]]:
    return ok(client.get(DOCS, params={"order_id": order_id, "include_removed": "true"}, headers=who.headers))["documents"]


def _edit_in_word(client: TestClient, who: Any, document_id: str, settings: Settings) -> None:
    ok(client.post(f"{DOCS}/{document_id}/working-copy", headers=who.headers))
    copy = storage.existing_working_copy(settings.documents_dir, uuid.UUID(document_id))
    assert copy is not None
    copy.write_bytes(h.ooxml_bytes(extra={"word/edited.xml": b"<edited/>"}))  # staff saved a change in Word


def test_edit_in_word_then_update_the_price(
    portal: TestClient, key: str, printing: Any, word: dict[str, Any], database: Database, settings: Settings,  # noqa: F811
    client: TestClient, staff: Staff,  # noqa: F811
) -> None:
    placed = _phone_order(portal, key, database, settings, client, staff)
    order = placed["order"]
    [original] = _documents(client, staff.owner, order["id"])
    assert original["status"] == "ready" and original["page_count"] == 3
    assert ok(client.get(f"{DOCS}/{original['id']}/price-check", headers=staff.owner.headers))["needed"] is False

    # Done editing before saving anything: nothing happens.
    ok(client.post(f"{DOCS}/{original['id']}/working-copy", headers=staff.owner.headers))
    assert error_code(client.post(f"{DOCS}/{original['id']}/use-edited-copy", headers=staff.owner.headers)) == (409, "no_changes")

    _edit_in_word(client, staff.owner, original["id"], settings)
    edited = ok(client.post(f"{DOCS}/{original['id']}/use-edited-copy", headers=staff.owner.headers), 201)
    assert edited["name"] == "Essay (edited).docx"
    word["pages"] = 4
    preparation.prepare_next(database, settings.documents_dir)  # Word converts the edited copy

    files = {d["id"]: d for d in _documents(client, staff.owner, order["id"])}
    assert files[original["id"]]["removed_at"] is not None, "the customer's original is kept, marked removed"
    assert files[edited["id"]]["page_count"] == 4 and files[edited["id"]]["removed_at"] is None

    check = ok(client.get(f"{DOCS}/{edited['id']}/price-check", headers=staff.owner.headers))
    assert (check["needed"], check["pages_before"], check["pages_after"]) == (True, 3, 4)
    assert (check["subtotal_before_pesewas"], check["subtotal_after_pesewas"]) == (150, 200)

    order = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    updated = ok(client.post(f"{DOCS}/{edited['id']}/update-price", json={"version": order["version"]}, headers=staff.owner.headers))
    order = ok(client.get(f"{ORDERS}/{updated['order_id']}", headers=staff.owner.headers))
    assert order["pricing"]["total_pesewas"] == 200
    assert ok(client.get(f"{DOCS}/{edited['id']}/price-check", headers=staff.owner.headers))["needed"] is False
    (row,) = audit_rows(database, "orders.price_updated_after_edit")
    assert details_of(row)["before_pesewas"] == 150 and details_of(row)["after_pesewas"] == 200
    assert len(audit_rows(database, "document.edited_copy_used")) == 1

    # The customer sees it on their phone.
    assert track(portal, placed["token"])["price_update"] == {"before": "GHS 1.50", "after": "GHS 2.00"}


def test_a_paid_order_keeps_its_price(
    portal: TestClient, key: str, printing: Any, word: dict[str, Any], database: Database, settings: Settings,  # noqa: F811
    client: TestClient, staff: Staff,  # noqa: F811
) -> None:
    from backend.tests.test_payments import pay

    placed = _phone_order(portal, key, database, settings, client, staff)
    order = placed["order"]
    assert pay(client, staff.owner, order["id"], "cash", "1.50").status_code == 201
    [original] = _documents(client, staff.owner, order["id"])
    _edit_in_word(client, staff.owner, original["id"], settings)
    edited = ok(client.post(f"{DOCS}/{original['id']}/use-edited-copy", headers=staff.owner.headers), 201)
    word["pages"] = 5
    preparation.prepare_next(database, settings.documents_dir)
    check = ok(client.get(f"{DOCS}/{edited['id']}/price-check", headers=staff.owner.headers))
    assert check["needed"] is True and check["locked"] is True
    order = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    refused = client.post(f"{DOCS}/{edited['id']}/update-price", json={"version": order["version"]}, headers=staff.owner.headers)
    assert error_code(refused) == (409, "order_paid")
    assert track(portal, placed["token"]).get("price_update") is None
