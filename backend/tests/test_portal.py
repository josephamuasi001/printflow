"""Phase 7 M3: the customer upload portal (backend)."""

from __future__ import annotations

import hashlib
import logging
import socket
import sqlite3
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.portal.app import create_portal_app
from backend.app.portal.server import PortalServer
from backend.app.services.documents import storage
from backend.app.services.portal import requests as portal_requests
from backend.app.services.portal import settings as portal_settings
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows
from backend.tests.order_helpers import Staff, error_code, new_customer, staff  # noqa: F401
from backend.tests.pricing_helpers import a4, ok, published_printing

HOST, PORT = "192.168.1.20", 8380
STAFF_PORTAL = "/api/v1/portal"
NAME, PHONE = "Abena Ofori", "024 555 1234"


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    service = published_printing(client, staff.owner)
    ok(client.put(f"{STAFF_PORTAL}/services/{service['id']}", json={"visible": True}, headers=staff.owner.headers))
    return service


@pytest.fixture
def key(client: TestClient, staff: Staff) -> str:  # noqa: F811
    body = ok(
        client.put(
            f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": HOST, "port": PORT}, headers=staff.owner.headers
        )
    )
    return str(body["url"]).split("/p/")[1].strip("/")


@pytest.fixture
def portal(settings: Settings, database: Database) -> Iterator[TestClient]:
    app = create_portal_app(settings, database, host=HOST, port=PORT)
    with TestClient(app, base_url=f"http://{HOST}:{PORT}", raise_server_exceptions=False) as test_client:
        yield test_client


def start(portal: TestClient, key: str, name: str = NAME, phone: str = PHONE) -> dict[str, Any]:
    return ok(portal.post(f"/p/{key}/api/requests", json={"full_name": name, "phone": phone}), 201)


def upload(portal: TestClient, key: str, token: str, name: str, data: bytes) -> Any:
    return portal.post(
        f"/p/{key}/api/request/files",
        content=data,
        headers={"X-File-Name": name, "X-Portal-Token": token, "Content-Type": "application/octet-stream"},
    )


def choose(portal: TestClient, key: str, token: str, item_id: str, **body: Any) -> Any:
    return portal.put(f"/p/{key}/api/request/files/{item_id}", json=body, headers={"X-Portal-Token": token})


def submitted(portal: TestClient, key: str, printing: dict[str, Any], copies: int = 3) -> tuple[str, dict[str, Any]]:
    """A submitted request: one 2-page PDF, A4 black and white single-sided."""
    draft = start(portal, key)
    token = draft["token"]
    item = ok(upload(portal, key, token, "Thesis chapter 1.pdf", h.pdf_bytes(2)), 201)["files"][0]
    body = ok(choose(portal, key, token, item["id"], service_id=printing["id"], selections=a4(), sides="single", copies=copies))
    assert body["files"][0]["estimate_pesewas"] == 70 * 2 * copies
    track = ok(portal.post(f"/p/{key}/api/request/submit", json={"message": "Please staple"}, headers={"X-Portal-Token": token}))
    return token, track


def staff_list(client: TestClient, staff: Staff) -> list[dict[str, Any]]:  # noqa: F811
    return list(ok(client.get(f"{STAFF_PORTAL}/requests", headers=staff.cashier.headers))["requests"])


# --- settings and isolation -----------------------------------------------------------------------


def test_settings_status_qr_and_permissions(client: TestClient, staff: Staff, key: str) -> None:  # noqa: F811
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.cashier.headers))
    assert (status["enabled"], status["host"], status["port"]) == (True, HOST, PORT)
    assert status["url"] == f"http://{HOST}:{PORT}/p/{key}/" and len(key) == 16
    qr = client.get(f"{STAFF_PORTAL}/qr.svg", headers=staff.cashier.headers)
    assert qr.status_code == 200 and qr.headers["content-type"] == "image/svg+xml" and b"<svg" in qr.content

    # Cashiers review; only the Owner/Admin changes settings. Operators: neither.
    assert error_code(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False}, headers=staff.cashier.headers))[0] == 403
    assert error_code(client.get(f"{STAFF_PORTAL}/status", headers=staff.operator.headers))[0] == 403
    for bad in ("0.0.0.0", "127.0.0.1", "8.8.8.8", "169.254.1.1", "fe80::1", "nonsense"):
        response = client.put(f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": bad}, headers=staff.owner.headers)
        assert error_code(response) == (422, "invalid_host"), bad

    new = ok(client.post(f"{STAFF_PORTAL}/settings/new-key", headers=staff.owner.headers))
    assert new["url"] != status["url"]


def test_portal_app_is_separate_and_guarded(portal: TestClient, key: str, printing: dict[str, Any]) -> None:
    catalogue = ok(portal.get(f"/p/{key}/api/catalogue"))
    assert [s["name"] for s in catalogue["services"]] == ["Document printing"]
    assert catalogue["max_files"] == 20 and catalogue["max_request_mb"] == 500
    response = portal.get(f"/p/{key}/api/catalogue")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"].startswith("default-src 'none'")

    assert portal.get("/p/wrong-key/api/catalogue").status_code == 404
    # None of the employee API exists here.
    for path in ("/health", "/api/v1/orders", "/api/v1/auth/setup-status", "/api/v1/portal/status", "/docs"):
        assert portal.get(path).status_code == 404, path
    # The Host header must be the portal's own address.
    assert portal.get(f"/p/{key}/api/catalogue", headers={"Host": "evil.example:8380"}).status_code == 400


def test_portal_off_or_service_not_ticked(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    ok(client.put(f"{STAFF_PORTAL}/services/{printing['id']}", json={"visible": False}, headers=staff.owner.headers))
    assert ok(portal.get(f"/p/{key}/api/catalogue"))["services"] == []
    token = start(portal, key)["token"]
    item = ok(upload(portal, key, token, "a.pdf", h.pdf_bytes(1)), 201)["files"][0]
    assert error_code(choose(portal, key, token, item["id"], service_id=printing["id"], selections=a4(), sides="single")) == (
        422,
        "unknown_service",
    )
    assert error_code(client.put(f"{STAFF_PORTAL}/services/{printing['id']}", json={"visible": True}, headers=staff.cashier.headers))[0] == 403

    ok(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False, "host": HOST}, headers=staff.owner.headers))
    assert portal.get(f"/p/{key}/api/catalogue").status_code == 404


# --- the customer's request ----------------------------------------------------------------------------


def test_submit_review_accept_walk_in(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,
    key: str,
    printing: dict[str, Any],
    database: Database,
    settings: Settings,
) -> None:
    token, track = submitted(portal, key, printing)
    assert (track["status"], track["estimate_pesewas"], track["estimate"], track["estimate_is_final"]) == (
        "submitted",
        420,
        "GHS 4.20",
        False,
    )
    # Tracking shows no name, phone or file name.
    assert NAME not in str(track) and PHONE not in str(track) and "Thesis" not in str(track)
    # The draft folder is empty: the file is now a stored original.
    assert not any((settings.documents_dir / "portal").iterdir())

    [listed] = staff_list(client, staff)
    assert (listed["reference"], listed["customer_name"], listed["phone"]) == (track["reference"], NAME, PHONE)
    detail = ok(client.get(f"{STAFF_PORTAL}/requests/{listed['id']}", headers=staff.cashier.headers))
    [item] = detail["items"]
    assert (item["name"], item["page_count"], item["estimate_pesewas"], item["document_status"]) == (
        "Thesis chapter 1.pdf",
        2,
        420,
        "ready",
    )
    # Reviewers can open the file before acceptance; operators cannot see it yet.
    stored = ok(client.get(f"/api/v1/documents/{item['document_id']}", headers=staff.cashier.headers))
    assert (stored["order_id"], stored["uploaded_by"]) == (None, None)
    file = client.get(f"/api/v1/documents/{item['document_id']}/file", headers=staff.cashier.headers)
    assert hashlib.sha256(file.content).hexdigest() == stored["sha256"]
    assert client.get(f"/api/v1/documents/{item['document_id']}", headers=staff.operator.headers).status_code == 404

    assert ok(client.post(f"{STAFF_PORTAL}/requests/{listed['id']}/review", headers=staff.cashier.headers))["status"] == "under_review"
    assert ok(portal.get("/api/track", headers={"X-Portal-Token": token}))["status"] == "under_review"

    accepted = ok(
        client.post(f"{STAFF_PORTAL}/requests/{listed['id']}/accept", json={"customer": "walk_in"}, headers=staff.cashier.headers)
    )
    assert accepted["status"] == "accepted" and accepted["order_number"]
    order = ok(client.get(f"/api/v1/orders/{accepted['order_id']}", headers=staff.cashier.headers))
    assert (order["walk_in_name"], order["customer_notes"], order["pricing"]["total_pesewas"]) == (NAME, "Please staple", 420)
    docs = ok(client.get(f"/api/v1/documents?order_id={order['id']}", headers=staff.operator.headers))["documents"]
    assert [d["id"] for d in docs] == [item["document_id"]]

    track = ok(portal.get("/api/track", headers={"X-Portal-Token": token}))
    assert (track["status"], track["order_number"], track["order_status"]) == ("accepted", order["order_number"], "Received")
    # A decision is final.
    again = client.post(f"{STAFF_PORTAL}/requests/{listed['id']}/reject", json={"message": "Too late"}, headers=staff.owner.headers)
    assert error_code(again) == (409, "already_decided")

    rows = audit_rows(database)
    assert {"portal.submitted", "portal.review_started", "portal.accepted"} <= {row.action for row in rows}
    for row in rows:
        details = row.details or ""
        assert NAME not in details and "555" not in details and "Thesis" not in details


def test_accept_with_new_or_existing_customer(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    existing = new_customer(client, staff.cashier, "Abena O.", "+233 24 555 1234")
    submitted(portal, key, printing)
    submitted(portal, key, printing, copies=1)
    first, second = staff_list(client, staff)  # newest first: 1 copy, then 3 copies
    detail = ok(client.get(f"{STAFF_PORTAL}/requests/{first['id']}", headers=staff.cashier.headers))
    assert [c["id"] for c in detail["same_phone_customers"]] == [existing]  # same last 9 digits

    url = f"{STAFF_PORTAL}/requests/{first['id']}/accept"
    assert error_code(client.post(url, json={"customer": "existing"}, headers=staff.cashier.headers)) == (422, "customer_required")
    done = ok(client.post(url, json={"customer": "existing", "customer_id": existing}, headers=staff.cashier.headers))
    assert ok(client.get(f"/api/v1/orders/{done['order_id']}", headers=staff.cashier.headers))["customer"]["id"] == existing

    done = ok(client.post(f"{STAFF_PORTAL}/requests/{second['id']}/accept", json={"customer": "new"}, headers=staff.owner.headers))
    order = ok(client.get(f"/api/v1/orders/{done['order_id']}", headers=staff.owner.headers))
    assert (order["customer"]["full_name"], order["pricing"]["total_pesewas"]) == (NAME, 420)
    assert order["customer"]["id"] != existing


def test_reject_needs_a_message_shown_to_the_customer(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    token, _track = submitted(portal, key, printing)
    [listed] = staff_list(client, staff)
    url = f"{STAFF_PORTAL}/requests/{listed['id']}/reject"
    assert error_code(client.post(url, json={"message": " "}, headers=staff.cashier.headers)) == (422, "message_required")
    ok(client.post(url, json={"message": "The file is password protected."}, headers=staff.cashier.headers))
    track = ok(portal.get("/api/track", headers={"X-Portal-Token": token}))
    assert (track["status"], track["message"]) == ("rejected", "The file is password protected.")
    assert staff_list(client, staff) == []  # no longer waiting


def test_office_file_waits_for_pages_and_bad_choices_are_refused(
    portal: TestClient, key: str, printing: dict[str, Any]
) -> None:
    token = start(portal, key)["token"]
    item = ok(upload(portal, key, token, "Letter.docx", h.ooxml_bytes()), 201)["files"][0]
    assert item["page_count"] is None
    body = ok(choose(portal, key, token, item["id"], service_id=printing["id"], selections=a4(), sides="single"))
    assert (body["files"][0]["unpriced_reason"], body["estimate"]["complete"]) == ("pages_unknown", False)
    body = ok(choose(portal, key, token, item["id"], service_id=printing["id"], selections=a4(), sides="single", pages=4))
    assert body["files"][0]["estimate_pesewas"] == 280 and body["estimate"]["complete"] is True
    bad = choose(portal, key, token, item["id"], service_id=printing["id"], selections={**a4(), "paper_size": "a9"}, sides="single", pages=1)
    assert bad.status_code == 422
    # A refused (dangerous) file never joins the request.
    assert upload(portal, key, token, "run.pdf", b"MZ\x90\x00" + b"\x00" * 100).status_code == 422
    assert len(ok(portal.get(f"/p/{key}/api/request", headers={"X-Portal-Token": token}))["files"]) == 1


# --- limits and expiry ----------------------------------------------------------------------------------


def test_limits(portal: TestClient, key: str, printing: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    token = start(portal, key)["token"]
    monkeypatch.setattr(portal_requests, "MAX_FILES", 1)
    ok(upload(portal, key, token, "a.pdf", h.pdf_bytes(1)), 201)
    assert error_code(upload(portal, key, token, "b.pdf", h.pdf_bytes(1))) == (409, "too_many_files")
    for _ in range(4):
        start(portal, key)
    assert error_code(portal.post(f"/p/{key}/api/requests", json={"full_name": NAME, "phone": PHONE})) == (
        429,
        "too_many_requests",
    )
    # The portal stops at its own disk floor (5 GB), before staff uploads do.
    monkeypatch.setattr(storage, "PORTAL_MIN_FREE_BYTES", 1 << 62)
    monkeypatch.setattr(portal_requests, "MAX_FILES", 5)
    assert error_code(upload(portal, key, token, "c.pdf", h.pdf_bytes(1))) == (507, "disk_full")
    monkeypatch.setattr(portal_requests, "MAX_PENDING", 0)
    response = portal.post(f"/p/{key}/api/request/submit", json={}, headers={"X-Portal-Token": token})
    assert error_code(response) == (503, "too_many_pending")
    assert error_code(portal.post(f"/p/{key}/api/request/submit", json={}, headers={"X-Portal-Token": "nope"}))[0] == 404


def test_drafts_expire_and_their_files_are_deleted(
    portal: TestClient, key: str, printing: dict[str, Any], database: Database, settings: Settings
) -> None:
    token = start(portal, key)["token"]
    ok(upload(portal, key, token, "a.pdf", h.pdf_bytes(1)), 201)
    assert len(list((settings.documents_dir / "portal").iterdir())) == 1
    with sqlite3.connect(settings.database_path) as connection:
        connection.execute("UPDATE portal_submissions SET expires_at = '2000-01-01T00:00:00.000000'")
    assert error_code(upload(portal, key, token, "b.pdf", h.pdf_bytes(1))) == (410, "expired")
    assert portal_requests.expire_drafts(database, settings.documents_dir) == 1
    assert list((settings.documents_dir / "portal").iterdir()) == []
    assert ok(portal.get("/api/track", headers={"X-Portal-Token": token}))["status"] == "expired"


# --- database protection --------------------------------------------------------------------------------


def test_triggers_protect_submitted_requests(
    portal: TestClient, key: str, printing: dict[str, Any], settings: Settings
) -> None:
    submitted(portal, key, printing)
    with sqlite3.connect(settings.database_path) as connection:
        for statement in (
            "DELETE FROM portal_submissions",
            "DELETE FROM portal_submission_items",
            "UPDATE portal_submission_items SET copies = 99",
            "UPDATE portal_submissions SET phone = '000'",
            "UPDATE documents SET submission_id = NULL",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)


# --- privacy and the real listener ---------------------------------------------------------------------


def test_logs_never_contain_the_key_token_name_or_file_name(
    portal: TestClient, key: str, printing: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        token, _track = submitted(portal, key, printing)
        portal.get("/api/track", headers={"X-Portal-Token": token})
    # Only PrintFlow's own log lines (the test client's httpx logs full URLs).
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("printflow"))
    assert "portal POST /p/{key}/api/request/submit -> 200" in text
    for secret in (key, token, NAME, PHONE, "Thesis"):
        assert secret not in text


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_listener_starts_serves_and_stops(settings: Settings, database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """Smoke test of the real server thread. Loopback stands in for the Wi-Fi
    address (a LAN address could make Windows show a firewall prompt)."""
    port = _free_port()
    current = portal_settings.PortalSettings(enabled=True, host="127.0.0.1", port=port, access_key="k" * 16)
    monkeypatch.setattr(portal_settings, "get_settings", lambda _database: current)
    server = PortalServer(settings, database)
    try:
        status = server.apply()
        assert (status.running, status.port, status.error) == (True, port, None)
        response = httpx.get(f"http://127.0.0.1:{port}/p/{'k' * 16}/api/catalogue", timeout=10)
        assert response.status_code == 200 and response.json()["services"] == []
        assert httpx.get(f"http://127.0.0.1:{port}/api/v1/orders", timeout=10).status_code == 404
    finally:
        server.stop()
    assert server.status().running is False
    # Windows retries a refused connection for about 2 s: refused or timed out.
    with pytest.raises((httpx.ConnectError, httpx.ConnectTimeout)):
        httpx.get(f"http://127.0.0.1:{port}/p/{'k' * 16}/api/catalogue", timeout=2)


# --- the customer pages (M4) ----------------------------------------------------------------------


def test_pages_and_assets_are_served_with_a_strict_policy(
    client: TestClient, staff: Staff, portal: TestClient, key: str  # noqa: F811
) -> None:
    from backend.app.portal.app import PAGE_CSP, STATIC_DIR, STATIC_FILES

    for path in (f"/p/{key}/", "/t/"):
        page = portal.get(path)
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert page.headers["content-security-policy"] == PAGE_CSP
        assert "unsafe-inline" not in PAGE_CSP and "http" not in PAGE_CSP
        html = page.text
        assert "Faya Consult" in html
        # No inline scripts, styles or event handlers (the CSP would block them anyway).
        assert " style=" not in html and " onclick=" not in html and "<style" not in html
        assert html.count("<script") == html.count('<script src="/static/')
        for name in STATIC_FILES:
            if f"/static/{name}" in html:
                assert portal.get(f"/static/{name}").status_code == 200
    asset = portal.get("/static/portal.js")
    assert asset.headers["content-type"].startswith("text/javascript")
    assert "innerHTML" not in "".join((STATIC_DIR / n).read_text(encoding="utf-8") for n in STATIC_FILES)
    for bad in ("/static/portal.html", "/static/..%2Fapp.py", "/static/nothing.js", "/p/wrong/"):
        assert portal.get(bad).status_code == 404, bad
    assert portal.get(f"/p/{key}/api/catalogue").headers["content-security-policy"].startswith("default-src 'none';")

    ok(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False, "host": HOST}, headers=staff.owner.headers))
    assert portal.get(f"/p/{key}/").status_code == 404  # off: no upload page
