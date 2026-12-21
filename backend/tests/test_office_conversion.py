"""R2: Office files become PDFs automatically.

The preparation queue converts Word, Excel, PowerPoint and RTF files of open
orders with the installed Microsoft Office (office.py), checks the PDF Office
made like any PDF, stores it as the print-ready PDF and prices a portal
file's line from the customer's choices, with no employee. A failure keeps
the file for staff to prepare by hand (P3), with the reason, and is not
retried until staff ask. Most tests replace Office with a stand-in; the last
one uses the real Word on this PC when it is installed."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models.order_event import OrderEvent
from backend.app.services.documents import office, preparation
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import ORDERS, Staff, new_order, staff  # noqa: F401
from backend.tests.portal_helpers import key, portal, printing, track  # noqa: F401
from backend.tests.pricing_helpers import ok
from backend.tests.test_documents_api import uploaded
from backend.tests.test_office_preparation import DOCS, attach, office_order

pytestmark = pytest.mark.office


def office_makes(pdf: bytes, calls: list[Path] | None = None) -> Any:
    """A stand-in for Office that 'converts' any file into ``pdf``."""

    def convert(source: Path, kind: str, work: Path, **_: object) -> dict[str, Any]:
        if calls is not None:
            calls.append(source)
        work.mkdir(parents=True, exist_ok=True)
        made = work / "office.pdf"
        made.write_bytes(pdf)
        return {"ok": True, "pdf": made}

    return convert


def office_fails(code: str) -> Any:
    def convert(source: Path, kind: str, work: Path, **_: object) -> dict[str, Any]:
        return {"ok": False, "code": code, "message": office.MESSAGES[code]}

    return convert


def drain(database: Database, settings: Settings) -> list[Any]:
    done = []
    while (one := preparation.prepare_next(database, settings.documents_dir)) is not None:
        done.append(one)
    return done


def test_a_portal_word_file_is_converted_counted_and_priced(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token, order, document = office_order(client, staff, portal, key, copies=2)
    assert order["pricing"]["total_pesewas"] is None
    pdf = h.pdf_bytes(3)
    calls: list[Path] = []
    monkeypatch.setattr(office, "convert", office_makes(pdf, calls))

    assert len(drain(database, settings)) == 1
    # Office is given the verified original's path; the converter copies it.
    [source] = calls
    assert source.read_bytes() == client.get(f"{DOCS}/{document['id']}/file", headers=staff.owner.headers).content

    ready = ok(client.get(f"{DOCS}/{document['id']}", headers=staff.owner.headers))
    assert (ready["status"], ready["page_count"], ready["prepared_sha256"], ready["preparation_error"]) == (
        "ready",
        3,
        hashlib.sha256(pdf).hexdigest(),
        None,
    )
    assert ready["preview_pages"] >= 1
    assert client.get(f"{DOCS}/{document['id']}/prepared", headers=staff.owner.headers).content == pdf
    assert ok(client.post(f"{DOCS}/{document['id']}/verify", headers=staff.owner.headers))["ok"] is True

    # The queue never prices (the order history always names an employee):
    # the staff app asks as soon as someone who may price has the order open.
    unpriced = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    assert unpriced["lines"][0]["price"] is None
    price = f"{DOCS}/{document['id']}/price-from-choices"
    operator = client.post(price, headers=staff.operator.headers)
    assert operator.status_code == 403 or operator.json()["pricing"] == "not_permitted"
    body = ok(client.post(price, headers=staff.cashier.headers))
    assert (body["pricing"], body["line_no"]) == ("priced", 1)
    assert body["message"] == "Ready to print. Line 1 is priced from the customer's choices (3 pages)."
    assert ok(client.post(price, headers=staff.owner.headers))["pricing"] == "already_priced"

    # 3 pages x 2 copies, black and white, at the published GHS 0.50 a page.
    after = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    assert after["lines"][0]["price"]["subtotal_pesewas"] == 300
    assert after["pricing"]["total_pesewas"] == 300
    assert track(portal, token)["total_pesewas"] == 300
    with database.read() as session:
        [event] = session.scalars(select(OrderEvent).where(OrderEvent.event_type == "line_changed")).all()
    assert str(event.employee_id) == str(staff.cashier.id)

    [row] = audit_rows(database, "document.prepared")
    assert details_of(row)["converted_by"] == "office" and details_of(row)["page_count"] == 3
    assert "Mensah" not in (row.details or "")

    # Done once: the queue does not take it again, and staff cannot attach another.
    assert preparation.prepare_next(database, settings.documents_dir) is None
    assert attach(client, staff.owner, ready, h.pdf_bytes(1)).status_code == 409


def test_a_failed_conversion_is_left_for_staff_and_retried_only_on_request(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token, order, document = office_order(client, staff, portal, key)
    monkeypatch.setattr(office, "convert", office_fails("office_open_failed"))
    assert len(drain(database, settings)) == 1

    failed = ok(client.get(f"{DOCS}/{document['id']}", headers=staff.owner.headers))
    assert (failed["status"], failed["preparation_error"], failed["prepared_sha256"]) == (
        "needs_preparation",
        "office_open_failed",
        None,
    )
    assert preparation.prepare_next(database, settings.documents_dir) is None  # not retried in a loop
    after = ok(client.get(f"{ORDERS}/{order['id']}", headers=staff.owner.headers))
    assert after["lines"][0]["price"] is None

    # Staff can still prepare it by hand (P3) ...
    # ... or ask PrintFlow to try again.
    ok(client.post(f"{DOCS}/{document['id']}/prepare", headers=staff.owner.headers))
    monkeypatch.setattr(office, "convert", office_makes(h.pdf_bytes(2)))
    assert len(drain(database, settings)) == 1
    again = ok(client.get(f"{DOCS}/{document['id']}", headers=staff.owner.headers))
    assert (again["status"], again["page_count"]) == ("ready", 2)


def test_staff_can_attach_by_hand_after_a_failure(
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
    monkeypatch.setattr(office, "convert", office_fails("office_timeout"))
    drain(database, settings)
    body = ok(attach(client, staff.owner, document, h.pdf_bytes(4)))
    assert (body["document"]["status"], body["document"]["page_count"], body["pricing"]) == ("ready", 4, "priced")
    assert body["document"]["preparation_error"] is None


def test_a_pdf_attached_by_hand_during_the_conversion_wins(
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
    by_hand = h.pdf_bytes(5)
    converted = office_makes(h.pdf_bytes(1))

    def slow_office(source: Path, kind: str, work: Path, **extra: object) -> dict[str, Any]:
        ok(attach(client, staff.owner, document, by_hand))  # staff were quicker
        return converted(source, kind, work, **extra)

    monkeypatch.setattr(office, "convert", slow_office)
    drain(database, settings)
    kept = ok(client.get(f"{DOCS}/{document['id']}", headers=staff.owner.headers))
    assert (kept["page_count"], kept["prepared_sha256"]) == (5, hashlib.sha256(by_hand).hexdigest())
    assert client.get(f"{DOCS}/{document['id']}/prepared", headers=staff.owner.headers).content == by_hand


def test_files_of_closed_orders_are_never_opened(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _token, order, _document = office_order(client, staff, portal, key)
    ok(client.post(f"{ORDERS}/{order['id']}/cancel", json={"version": order["version"], "reason": "Not needed"}, headers=staff.owner.headers))
    calls: list[Path] = []
    monkeypatch.setattr(office, "convert", office_makes(h.pdf_bytes(1), calls))
    assert drain(database, settings) == [] and calls == []


def test_a_desk_upload_is_converted_but_priced_by_staff(
    client: TestClient,
    staff: Staff,  # noqa: F811
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = new_order(client, staff.owner)
    body = uploaded(client, staff.owner, order["id"], "Letter.docx", h.ooxml_bytes("docx"))
    monkeypatch.setattr(office, "convert", office_makes(h.pdf_bytes(2)))
    assert len(drain(database, settings)) == 1
    ready = ok(client.get(f"{DOCS}/{body['id']}", headers=staff.owner.headers))
    assert (ready["status"], ready["page_count"]) == ("ready", 2)
    with database.read() as session:
        assert session.scalars(select(OrderEvent).where(OrderEvent.event_type == "line_changed")).all() == []


@pytest.mark.skipif(sys.platform != "win32", reason="Microsoft Office runs on Windows")
def test_real_word_converts_an_rtf_file(
    client: TestClient,
    staff: Staff,  # noqa: F811
    database: Database,
    settings: Settings,
) -> None:
    """End to end with the Word installed on this PC (skipped without it)."""
    order = new_order(client, staff.owner)
    rtf = b"{\\rtf1\\ansi{\\fonttbl{\\f0 Arial;}}\\f0\\fs48 First page\\page Second page\\par}"
    body = uploaded(client, staff.owner, order["id"], "Two pages.rtf", rtf)
    assert body["status"] == "needs_preparation"
    assert len(drain(database, settings)) == 1
    done = ok(client.get(f"{DOCS}/{body['id']}", headers=staff.owner.headers))
    if done["preparation_error"] == "office_not_installed":
        pytest.skip("Microsoft Word is not installed")
    assert (done["status"], done["page_count"], done["preparation_error"]) == ("ready", 2, None)
    prepared = client.get(f"{DOCS}/{body['id']}/prepared", headers=staff.owner.headers).content
    assert prepared.startswith(b"%PDF-")
