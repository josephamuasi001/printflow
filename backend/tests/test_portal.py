"""The customer upload portal (Phase 7 M3, updated for Phase 12): settings,
isolation, files, limits, expiry, protection, privacy and the listener.

Phase 12 portal orders (prices, acceptance, tracking) are in
test_portal_orders.py.
"""

from __future__ import annotations

import logging
import socket
import sqlite3
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.portal.server import PortalServer
from backend.app.services.documents import storage
from backend.app.services.portal import requests as portal_requests
from backend.app.services.portal import settings as portal_settings
from backend.tests import document_helpers as h
from backend.tests.order_helpers import Staff, error_code, new_customer, staff  # noqa: F401
from backend.tests.portal_helpers import (  # noqa: F401
    HOST,
    NAME,
    PHONE,
    PORT,
    STAFF_PORTAL,
    choose,
    draft,
    key,
    make_legacy_submitted,
    one_file_request,
    portal,
    printing,
    send,
    start,
    submitted,
    track,
    upload,
)
from backend.tests.pricing_helpers import ok


def staff_list(client: TestClient, staff: Staff) -> list[dict[str, Any]]:  # noqa: F811
    return list(ok(client.get(f"{STAFF_PORTAL}/requests", headers=staff.cashier.headers))["requests"])


# --- settings and isolation -----------------------------------------------------------------------


def test_settings_status_qr_and_permissions(client: TestClient, staff: Staff, key: str) -> None:  # noqa: F811
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.cashier.headers))
    assert (status["enabled"], status["host"], status["port"]) == (True, HOST, PORT)
    assert status["url"] == f"http://{HOST}:{PORT}/p/{key}/" and len(key) == 16
    qr = client.get(f"{STAFF_PORTAL}/qr.svg", headers=staff.cashier.headers)
    assert qr.status_code == 200 and qr.headers["content-type"] == "image/svg+xml" and b"<svg" in qr.content

    # Cashiers review; only the Owner/Admin changes settings. Operators show
    # the QR code (and its status) but never see requests or change settings.
    assert error_code(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False}, headers=staff.cashier.headers))[0] == 403
    assert ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.operator.headers))["url"] == status["url"]
    assert client.get(f"{STAFF_PORTAL}/qr.svg", headers=staff.operator.headers).content == qr.content
    assert error_code(client.get(f"{STAFF_PORTAL}/requests", headers=staff.operator.headers))[0] == 403
    assert error_code(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False}, headers=staff.operator.headers))[0] == 403
    for bad in ("0.0.0.0", "127.0.0.1", "8.8.8.8", "169.254.1.1", "fe80::1", "nonsense"):
        response = client.put(f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": bad}, headers=staff.owner.headers)
        assert error_code(response) == (422, "invalid_host"), bad

    new = ok(client.post(f"{STAFF_PORTAL}/settings/new-key", headers=staff.owner.headers))
    assert new["url"] != status["url"]


def test_portal_app_is_separate_and_guarded(portal: TestClient, key: str, printing: dict[str, Any]) -> None:  # noqa: F811
    options = ok(portal.get(f"/p/{key}/api/options"))
    assert (options["available"], options["paper"], options["max_files"], options["max_request_mb"]) == (True, "A4", 20, 500)
    response = portal.get(f"/p/{key}/api/options")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"].startswith("default-src 'none'")

    assert portal.get("/p/wrong-key/api/options").status_code == 404
    # None of the employee API exists here.
    for path in ("/health", "/api/v1/orders", "/api/v1/auth/setup-status", "/api/v1/portal/status", "/docs"):
        assert portal.get(path).status_code == 404, path
    # The Host header must be the portal's own address.
    assert portal.get(f"/p/{key}/api/options", headers={"Host": "evil.example:8380"}).status_code == 400


def test_portal_off_or_printing_not_set_up(
    client: TestClient, staff: Staff, portal: TestClient, key: str  # noqa: F811
) -> None:
    # No printing service chosen yet: the page says so and no request can start.
    options = ok(portal.get(f"/p/{key}/api/options"))
    assert (options["available"], options["colours"], options["lamination"]) == (False, [], None)
    assert options["message"]
    assert error_code(portal.post(f"/p/{key}/api/requests", json={"full_name": NAME, "phone": PHONE})) == (503, "not_available")
    status = ok(client.get(f"{STAFF_PORTAL}/status", headers=staff.owner.headers))
    assert status["ordering_available"] is False and status["ordering_problem"]

    ok(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False, "host": HOST}, headers=staff.owner.headers))
    assert portal.get(f"/p/{key}/api/options").status_code == 404


# --- files ------------------------------------------------------------------------------------------


def test_office_files_join_and_dangerous_files_never_join(
    portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    """P2: Word, Excel, PowerPoint, RTF and text files are accepted like PDFs
    and photos (with the same safety checks); other kinds never are."""
    token = start(portal, key)["token"]
    for name, data in (("Letter.docx", h.ooxml_bytes()), ("notes.txt", b"hello"), ("photo.png", h.png_bytes())):
        assert upload(portal, key, token, name, data).status_code == 201, name
    # Refused before any checks: a kind of file PrintFlow never takes.
    assert error_code(upload(portal, key, token, "setup.exe", b"MZ" + b"\x00" * 100))[1] == "unsupported_type"
    # Refused by the checks: dangerous content, and Office files with macros.
    assert upload(portal, key, token, "run.pdf", b"MZ\x90\x00" + b"\x00" * 100).status_code == 422
    assert error_code(upload(portal, key, token, "Macro.docx", h.ooxml_bytes(main_type=h.DOCM_MAIN))) == (
        422,
        "macros_not_allowed",
    )
    assert [f["name"] for f in draft(portal, key, token)["files"]] == ["Letter.docx", "notes.txt", "photo.png"]


# --- Phase 7 requests sent before the upgrade -----------------------------------------------------


def legacy_request(portal: TestClient, key: str, settings: Settings, copies: int = 3) -> str:  # noqa: F811
    token, body = one_file_request(portal, key, h.pdf_bytes(2), copies=copies)
    make_legacy_submitted(settings.database_path, body["reference"])
    return token


def test_legacy_requests_can_still_be_accepted_or_rejected(
    client: TestClient,
    staff: Staff,  # noqa: F811
    portal: TestClient,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    settings: Settings,
) -> None:
    existing = new_customer(client, staff.cashier, "Abena O.", "+233 24 555 1234")
    first_token = legacy_request(portal, key, settings)
    second_token = legacy_request(portal, key, settings, copies=1)
    assert track(portal, first_token)["status"] == "submitted"
    newest, oldest = staff_list(client, staff)
    detail = ok(client.get(f"{STAFF_PORTAL}/requests/{newest['id']}", headers=staff.cashier.headers))
    assert [c["id"] for c in detail["same_phone_customers"]] == [existing]
    assert ok(client.post(f"{STAFF_PORTAL}/requests/{newest['id']}/review", headers=staff.cashier.headers))["status"] == (
        "under_review"
    )

    url = f"{STAFF_PORTAL}/requests/{newest['id']}/accept"
    assert error_code(client.post(url, json={"customer": "existing"}, headers=staff.cashier.headers)) == (422, "customer_required")
    done = ok(client.post(url, json={"customer": "existing", "customer_id": existing}, headers=staff.cashier.headers))
    order = ok(client.get(f"/api/v1/orders/{done['order_id']}", headers=staff.cashier.headers))
    # A legacy acceptance is an ordinary desk order made by the employee.
    assert (order["customer"]["id"], order["source"], order["created_by"]["id"]) == (existing, "desk", str(staff.cashier.id))
    assert order["pricing"]["total_pesewas"] == 100  # 2 pages x 1 copy x GHS 0.50
    assert track(portal, second_token)["status"] == "accepted"
    again = client.post(f"{url}", json={"customer": "walk_in"}, headers=staff.owner.headers)
    assert error_code(again) == (409, "already_decided")

    reject_url = f"{STAFF_PORTAL}/requests/{oldest['id']}/reject"
    assert error_code(client.post(reject_url, json={"message": " "}, headers=staff.cashier.headers)) == (422, "message_required")
    ok(client.post(reject_url, json={"message": "The file is password protected."}, headers=staff.cashier.headers))
    assert (track(portal, first_token)["status"], track(portal, first_token)["message"]) == (
        "rejected",
        "The file is password protected.",
    )
    assert staff_list(client, staff) == []  # no longer waiting


def test_new_requests_never_wait_in_the_review_list(
    client: TestClient, staff: Staff, portal: TestClient, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(1))
    assert staff_list(client, staff) == []


# --- limits and expiry ----------------------------------------------------------------------------------


def test_limits(portal: TestClient, key: str, printing: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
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
    quote = draft(portal, key, token)["quote"]
    assert error_code(send(portal, key, token, quote)) == (503, "too_many_pending")
    assert error_code(send(portal, key, "nope", quote))[0] == 404


def test_drafts_expire_and_their_files_are_deleted(
    portal: TestClient, key: str, printing: dict[str, Any], database: Database, settings: Settings  # noqa: F811
) -> None:
    token = start(portal, key)["token"]
    ok(upload(portal, key, token, "a.pdf", h.pdf_bytes(1)), 201)
    assert len(list((settings.documents_dir / "portal").iterdir())) == 1
    with sqlite3.connect(settings.database_path) as connection:
        connection.execute("UPDATE portal_submissions SET expires_at = '2000-01-01T00:00:00.000000'")
    assert error_code(upload(portal, key, token, "b.pdf", h.pdf_bytes(1))) == (410, "expired")
    assert portal_requests.expire_drafts(database, settings.documents_dir) == 1
    assert list((settings.documents_dir / "portal").iterdir()) == []
    assert track(portal, token)["status"] == "expired"


# --- database protection --------------------------------------------------------------------------------


def test_triggers_protect_sent_requests(
    portal: TestClient, key: str, printing: dict[str, Any], settings: Settings  # noqa: F811
) -> None:
    submitted(portal, key, h.pdf_bytes(1))
    with sqlite3.connect(settings.database_path) as connection:
        for statement in (
            "DELETE FROM portal_submissions",
            "DELETE FROM portal_submission_items",
            "UPDATE portal_submission_items SET copies = 99",
            "UPDATE portal_submissions SET phone = '000'",
            "UPDATE portal_submissions SET status = 'rejected'",
            "UPDATE portal_submissions SET order_id = NULL",
            "UPDATE documents SET submission_id = NULL",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(statement)


# --- privacy and the real listener ---------------------------------------------------------------------


def test_logs_never_contain_the_key_token_name_or_file_name(
    portal: TestClient, key: str, printing: dict[str, Any], caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    with caplog.at_level(logging.DEBUG):
        token, _track = submitted(portal, key, h.pdf_bytes(1))
        track(portal, token)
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
    monkeypatch.setattr(portal_settings, "local_addresses", lambda: ["127.0.0.1"])
    server = PortalServer(settings, database)
    try:
        status = server.apply()
        assert (status.running, status.port, status.error) == (True, port, None)
        response = httpx.get(f"http://127.0.0.1:{port}/p/{'k' * 16}/api/options", timeout=10)
        assert response.status_code == 200 and response.json()["available"] is False
        assert httpx.get(f"http://127.0.0.1:{port}/api/v1/orders", timeout=10).status_code == 404
    finally:
        server.stop()
    assert server.status().running is False
    # Windows retries a refused connection for about 2 s: refused or timed out.
    with pytest.raises((httpx.ConnectError, httpx.ConnectTimeout)):
        httpx.get(f"http://127.0.0.1:{port}/p/{'k' * 16}/api/options", timeout=2)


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
        assert 'class="shop-name' in html  # filled with the shop's name (S3)
        # No inline scripts, styles or event handlers (the CSP would block them anyway).
        assert " style=" not in html and " onclick=" not in html and "<style" not in html
        assert html.count("<script") == html.count('<script src="/static/')
        for name in STATIC_FILES:
            if f"/static/{name}" in html:
                assert portal.get(f"/static/{name}").status_code == 200
    asset = portal.get("/static/portal.js")
    assert asset.headers["content-type"].startswith("text/javascript")
    scripts = "".join((STATIC_DIR / n).read_text(encoding="utf-8") for n in STATIC_FILES)
    assert "innerHTML" not in scripts and "insertAdjacentHTML" not in scripts and "eval(" not in scripts
    # Nothing is kept in the browser; the pages use the Phase 12 routes only.
    assert "localStorage" not in scripts and "sessionStorage" not in scripts and "document.cookie" not in scripts
    assert '"/options"' in scripts and "/catalogue" not in scripts
    # The pages never work out prices: the quote they send is the server's.
    assert "draft.quote.total_pesewas" in scripts and "price_pesewas *" not in scripts
    for bad in ("/static/portal.html", "/static/..%2Fapp.py", "/static/nothing.js", "/p/wrong/"):
        assert portal.get(bad).status_code == 404, bad
    assert portal.get(f"/p/{key}/api/options").headers["content-security-policy"].startswith("default-src 'none';")

    ok(client.put(f"{STAFF_PORTAL}/settings", json={"enabled": False, "host": HOST}, headers=staff.owner.headers))
    assert portal.get(f"/p/{key}/").status_code == 404  # off: no upload page
