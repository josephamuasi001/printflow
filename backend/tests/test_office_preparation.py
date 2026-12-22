"""Portal P3: staff prepare Office files themselves.

"Open in Word" makes (once) an editable working copy named after the order
and line, never the customer's file name; the original is never changed and
later calls never overwrite staff's edits. "Attach edited PDF" stores the PDF
staff saved as the file's print-ready PDF (once), counts its pages and prices
a portal file's line from the customer's saved choices, when the employee may
price. The desktop app opens the copy; the backend never opens or prints."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.services.documents import preparation, records
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import ORDERS, Person, Staff, staff  # noqa: F401
from backend.tests.portal_helpers import (  # noqa: F401
    draft,  # noqa: F401
    choose,
    key,
    portal,
    printing,
    send,
    start,
    track,
    upload,
)
from backend.tests.pricing_helpers import ok
from backend.tests.test_portal_orders import the_order

DOCS = "/api/v1/documents"


def office_order(
    client: TestClient, staff: Staff, portal: TestClient, key: str, *, copies: int = 1  # noqa: F811
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """A portal request with one Word file (black and white, single-sided):
    the tracking token, the staff view of the order and of the document."""
    token = start(portal, key)["token"]
    body = ok(upload(portal, key, token, "Ama Mensah CV.docx", h.ooxml_bytes()), 201)
    if body["files"][0]["unpriced_reason"] == "counting_pages":
        # These tests are about converting AFTER sending (R2): as when the count
        # before sending (P5) did not work, the file is left for the shop.
        import uuid

        from backend.app.services.portal import counting as _counting  # noqa: F401
        from backend.app.services.portal import requests as portal_requests

        portal_requests.finish_counting(client.app.state.database, uuid.UUID(body["files"][0]["id"]), None)
        body = draft(portal, key, token)
    if copies != 1:
        body = ok(choose(portal, key, token, body["files"][0]["id"], colour="black_white", sides="single", copies=copies))
    ok(send(portal, key, token, body["quote"], None))
    order = the_order(client, staff)
    [document] = ok(client.get(DOCS, params={"order_id": order["id"]}, headers=staff.owner.headers))["documents"]
    return token, order, document


def working_copy(client: TestClient, who: Person, document: dict[str, Any]) -> Any:
    return client.post(f"{DOCS}/{document['id']}/working-copy", headers=who.headers)


def attach(client: TestClient, who: Person, document: dict[str, Any], data: bytes, name: str = "edited.pdf") -> Any:
    return client.post(
        f"{DOCS}/{document['id']}/prepared-pdf", content=data, headers={**who.headers, "X-File-Name": name}
    )


def test_the_working_copy_is_made_once_and_the_original_never_changes(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    settings: Settings,
    database: Database,
) -> None:
    _token, order, document = office_order(client, staff, portal, key)
    original = client.get(f"{DOCS}/{document['id']}/file", headers=staff.owner.headers).content

    made = ok(working_copy(client, staff.owner, document))
    assert made == {"document_id": document["id"], "file_name": f"{order['order_number']}-line1.docx", "new_copy": True}
    path: Path = settings.documents_dir / "working" / document["id"].replace("-", "") / made["file_name"]
    assert path.read_bytes() == original
    assert os.access(path, os.W_OK)  # an ordinary file staff can save in Word

    # Staff's edits are kept: asking again returns the same file, unchanged.
    path.write_bytes(b"staff edits")
    again = ok(working_copy(client, staff.owner, document))
    assert again == {**made, "new_copy": False}
    assert path.read_bytes() == b"staff edits"

    # The original is untouched and still matches its fingerprint.
    assert ok(client.post(f"{DOCS}/{document['id']}/verify", headers=staff.owner.headers))["ok"] is True
    rows = audit_rows(database, "document.working_copy_opened")
    assert [details_of(r)["new_copy"] for r in rows] == [True, False]
    assert all("Mensah" not in (r.details or "") and ".docx" not in (r.details or "") for r in rows)


def test_attaching_the_saved_pdf_makes_the_file_ready_and_prices_its_line(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    token, order, document = office_order(client, staff, portal, key, copies=2)
    assert order["pricing"]["total_pesewas"] is None
    pdf = h.pdf_bytes(3)

    body = ok(attach(client, staff.owner, document, pdf))
    ready = body["document"]
    assert (ready["status"], ready["page_count"], ready["prepared_sha256"]) == (
        "ready",
        3,
        hashlib.sha256(pdf).hexdigest(),
    )
    assert ready["preview_pages"] >= 1
    assert (body["pricing"], body["line_no"]) == ("priced", 1)
    assert body["message"] == "Ready to print. Line 1 is priced from the customer's choices (3 pages)."

    # 3 pages, black and white, single-sided, 2 copies at the published GHS 0.50 a page.
    after = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    [line] = after["lines"]
    assert line["price"]["subtotal_pesewas"] == 300
    assert after["pricing"]["total_pesewas"] == 300
    tracked = track(portal, token)
    assert (tracked["counter_files"], tracked["total_pesewas"]) == (0, 300)

    # The print file is the attached PDF, byte for byte; the original is unchanged.
    assert client.get(f"{DOCS}/{document['id']}/prepared", headers=staff.owner.headers).content == pdf
    assert ok(client.post(f"{DOCS}/{document['id']}/verify", headers=staff.owner.headers))["ok"] is True
    assert client.get(f"{DOCS}/{document['id']}/previews/1", headers=staff.owner.headers).status_code == 200
    # The background queue leaves it alone (it would try to convert the Office original).
    assert preparation.prepare_next(database, settings.documents_dir) is None

    # Once only: no second PDF.
    second = attach(client, staff.owner, document, h.pdf_bytes(1))
    assert (second.status_code, second.json()["error"]["code"]) == (409, "already_prepared")
    # P7: editing in Word is allowed after the PDF exists (Done editing then
    # adds the edited copy as a new file); attaching a second PDF is not.
    assert working_copy(client, staff.owner, document).status_code == 200

    [row] = audit_rows(database, "document.prepared_by_staff")
    assert details_of(row)["page_count"] == 3 and "Mensah" not in (row.details or "")


def test_only_a_real_pdf_is_attached(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
) -> None:
    _token, _order, document = office_order(client, staff, portal, key)

    wrong_name = attach(client, staff.owner, document, h.pdf_bytes(1), name="edited.docx")
    assert (wrong_name.status_code, wrong_name.json()["error"]["code"]) == (422, "pdf_required")

    disguised = attach(client, staff.owner, document, h.ooxml_bytes(), name="edited.pdf")
    assert disguised.status_code == 422
    assert len(audit_rows(database, "document.prepared_pdf_refused")) == 1

    still = ok(client.get(f"{DOCS}/{document['id']}", headers=staff.owner.headers))
    assert (still["status"], still["prepared_sha256"], still["page_count"]) == ("needs_preparation", None, None)


def test_a_pdf_is_not_prepared_this_way(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
) -> None:
    token = start(portal, key)["token"]
    body = ok(upload(portal, key, token, "Notes.pdf", h.pdf_bytes(1)), 201)
    ok(send(portal, key, token, body["quote"], None))
    order = the_order(client, staff)
    [document] = ok(client.get(DOCS, params={"order_id": order["id"]}, headers=staff.owner.headers))["documents"]
    refused = working_copy(client, staff.owner, document)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "not_editable")
    assert attach(client, staff.owner, document, h.pdf_bytes(1)).status_code == 409


def test_permissions_are_unchanged(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
) -> None:
    _token, order, document = office_order(client, staff, portal, key)

    # Cashiers do not manage documents.
    assert working_copy(client, staff.cashier, document).status_code == 403
    assert attach(client, staff.cashier, document, h.pdf_bytes(1)).status_code == 403

    # Operators prepare files but do not set prices: the line stays for someone who may.
    assert ok(working_copy(client, staff.operator, document))["new_copy"] is True
    body = ok(attach(client, staff.operator, document, h.pdf_bytes(2)))
    assert (body["document"]["status"], body["pricing"]) == ("ready", "not_permitted")
    after = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    assert after["lines"][0]["price"] is None


def test_a_preview_failure_keeps_the_pdf_and_stays_out_of_the_queue(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token, _order, document = office_order(client, staff, portal, key)

    def broken(*_args: object) -> None:
        raise OSError("disk trouble")

    monkeypatch.setattr(records.storage, "replace_previews", broken)
    body = ok(attach(client, staff.owner, document, h.pdf_bytes(2)))
    assert (body["document"]["status"], body["document"]["page_count"], body["document"]["preview_pages"]) == ("ready", 2, 0)
    assert preparation.prepare_next(database, settings.documents_dir) is None
    still = ok(client.get(f"{DOCS}/{document['id']}", headers=staff.owner.headers))
    assert (still["status"], still["preparation_error"]) == ("ready", None)
