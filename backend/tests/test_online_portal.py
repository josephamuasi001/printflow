"""W1: the online portal (reached only through the Cloudflare tunnel)."""

from __future__ import annotations

import socket
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models.order import Order
from backend.app.models.portal import PortalSubmission
from backend.app.portal.server import OnlinePortalServer
from backend.app.services import orders as order_service
from backend.app.services.portal import PortalError
from backend.app.services.portal import online as online_settings
from backend.app.services.portal import requests as portal_requests
from backend.tests import document_helpers as h
from backend.tests.order_helpers import ORDERS, Staff, staff  # noqa: F401
from backend.tests.portal_helpers import NAME, PHONE, STAFF_PORTAL, key, portal, portal_printing, set_print_options  # noqa: F401
from backend.tests.portal_helpers import start as wifi_start
from backend.tests.pricing_helpers import ok

HOSTNAME = "order.myshop.com"


def set_online(database: Database, *, enabled: bool = True, mode: str = "live", hostname: str = HOSTNAME, port: int = 8381) -> None:
    with database.transaction() as session:
        online_settings._put(session, online_settings.ENABLED_KEY, "1" if enabled else "0")
        online_settings._put(session, online_settings.MODE_KEY, mode)
        online_settings._put(session, online_settings.HOSTNAME_KEY, hostname)
        online_settings._put(session, online_settings.PORT_KEY, str(port))


@pytest.fixture
def printing(client: TestClient, staff: Staff) -> dict[str, Any]:  # noqa: F811
    """Phone ordering set up, with the shop's MoMo details (online orders are paid by MoMo)."""
    service = portal_printing(client, staff.owner)
    ok(set_print_options(client, staff.owner, service["id"]))
    body = {"momo_number": "0241234567", "momo_name": "Test Print Shop"}
    ok(client.put(f"{STAFF_PORTAL}/payment-details", json=body, headers=staff.owner.headers))
    return service


@pytest.fixture
def server(settings: Settings, database: Database) -> Iterator[OnlinePortalServer]:
    online = OnlinePortalServer(settings, database)
    yield online
    online.stop()


@pytest.fixture
def web(server: OnlinePortalServer) -> Iterator[TestClient]:
    """The online portal as Cloudflare reaches it: Host = the shop's online address."""
    with TestClient(server._make_app("127.0.0.1", 8381), base_url=f"https://{HOSTNAME}", raise_server_exceptions=False) as client:
        yield client


def ip(address: str) -> dict[str, str]:
    return {"CF-Connecting-IP": address}


def start(web: TestClient, address: str = "41.66.1.1") -> Any:
    return web.post("/o/api/requests", json={"full_name": NAME, "phone": PHONE}, headers=ip(address))


def sent_online_order(web: TestClient, address: str = "41.66.1.1") -> str:
    token = ok(start(web, address), 201)["token"]
    headers = {"X-Portal-Token": token}
    item = ok(
        web.post(
            "/o/api/request/files",
            content=h.pdf_bytes(2),
            headers={**headers, "X-File-Name": "cv.pdf", "Content-Type": "application/octet-stream"},
        ),
        201,
    )["files"][0]
    ok(web.put(f"/o/api/request/files/{item['id']}", json={"colour": "black_white", "sides": "single"}, headers=headers))
    quote = ok(web.get("/o/api/request", headers=headers))["quote"]
    body = {"message": None, "quoted_total_pesewas": quote["total_pesewas"], "price_list_version": quote["price_list_version"]}
    ok(web.post("/o/api/request/submit", json=body, headers=headers))
    return token


def test_the_online_portal_answers_only_its_own_address_and_only_when_on(
    web: TestClient, portal: TestClient, database: Database, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    assert web.get("/o/").status_code == 400  # online ordering is off: no address is accepted
    set_online(database)
    home = web.get("/", follow_redirects=False)
    assert (home.status_code, home.headers["location"]) == (302, "/o/")
    page = web.get("/o/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "script-src 'self'" in page.headers["content-security-policy"]  # the page policy, not the API one
    options = ok(web.get("/o/api/options"))
    assert options["max_file_mb"] == 90  # Cloudflare's free plan refuses uploads over 100 MB

    # Any other address is refused, and the Wi-Fi portal's keyed pages do not exist online.
    for host in ("evil.example.com", "192.168.1.20:8380", "127.0.0.1:8381", f"{HOSTNAME}.evil.com"):
        assert web.get("/o/", headers={"host": host}).status_code == 400, host
    assert web.get(f"/p/{key}/").status_code == 404
    assert web.get(f"/p/{key}/api/options").status_code == 404
    # The Wi-Fi portal has no plain online address.
    assert portal.get("/o/").status_code == 404
    assert portal.get("/o/api/options").status_code == 404

    set_online(database, enabled=False)
    assert web.get("/o/").status_code == 400


def test_online_orders_are_marked_and_limited_apart_from_the_wifi_portal(
    client: TestClient,
    web: TestClient,
    portal: TestClient,  # noqa: F811
    database: Database,
    staff: Staff,  # noqa: F811
    key: str,  # noqa: F811
    printing: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_online(database)
    # Three new requests an hour per customer address (Cloudflare's CF-Connecting-IP) online.
    for _ in range(3):
        ok(start(web, "41.66.1.1"), 201)
    assert (start(web, "41.66.1.1").status_code, start(web, "41.66.1.1").json()["error"]["code"]) == (429, "too_many_requests")
    ok(start(web, "41.66.2.2"), 201)  # another customer
    assert wifi_start(portal, key)["token"]  # the shop's Wi-Fi is not affected

    token = sent_online_order(web, "41.66.3.3")
    with database.read() as session:
        submission = session.query(PortalSubmission).filter(PortalSubmission.online.is_(True), PortalSubmission.order_id.is_not(None)).one()
        assert submission.client_address == "41.66.3.3"
        order_id = submission.order_id
    order = ok(client.get(f"{ORDERS}/{order_id}", headers=staff.cashier.headers))
    assert (order["source"], order["online"]) == ("portal", True)
    listed = ok(client.get(ORDERS, params={"source": "portal"}, headers=staff.cashier.headers))["orders"]
    assert [row["online"] for row in listed if row["id"] == str(order_id)] == [True]
    assert ok(web.get("/api/track", headers={"X-Portal-Token": token}))["order_number"]

    # Waiting online orders have their own cap; the Wi-Fi portal keeps working.
    monkeypatch.setattr(portal_requests, "MAX_PENDING_ONLINE", 1)
    refused = start(web, "41.66.4.4")
    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "too_many_pending")
    assert wifi_start(portal, key)["token"]


def test_online_files_are_smaller_than_cloudflares_limit(
    web: TestClient, portal: TestClient, database: Database, key: str, printing: dict[str, Any], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    set_online(database)
    data = h.pdf_bytes(2)
    monkeypatch.setattr(portal_requests, "ONLINE_MAX_FILE_BYTES", len(data) - 1)
    token = ok(start(web), 201)["token"]
    refused = web.post(
        "/o/api/request/files",
        content=data,
        headers={"X-Portal-Token": token, "X-File-Name": "big.pdf", "Content-Type": "application/octet-stream"},
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (413, "file_too_large")
    wifi_token = wifi_start(portal, key)["token"]
    accepted = portal.post(
        f"/p/{key}/api/request/files",
        content=data,
        headers={"X-Portal-Token": wifi_token, "X-File-Name": "big.pdf", "Content-Type": "application/octet-stream"},
    )
    assert accepted.status_code == 201


def test_test_mode_accepts_only_the_current_quick_tunnel_address(server: OnlinePortalServer, database: Database) -> None:
    set_online(database, mode="test", hostname="")
    assert not server.allows_host("anything.trycloudflare.com")  # no tunnel address known yet
    server.set_test_hostname("calm-river-tiger.trycloudflare.com")
    assert server.allows_host("calm-river-tiger.trycloudflare.com")
    assert server.allows_host("Calm-River-Tiger.trycloudflare.com:443")
    assert not server.allows_host("other-words-here.trycloudflare.com")
    assert not server.allows_host(HOSTNAME)
    server.set_test_hostname("evil.example.com")  # not a Quick Tunnel address: ignored
    assert not server.allows_host("evil.example.com")
    server.set_test_hostname("calm-river-tiger.trycloudflare.com")
    set_online(database, mode="live")
    assert server.allows_host(HOSTNAME) and not server.allows_host("calm-river-tiger.trycloudflare.com")


@pytest.mark.parametrize(
    ("raw", "clean"),
    [("order.myshop.com", "order.myshop.com"), ("https://Order.MyShop.com/", "order.myshop.com"), ("shop.com.gh.", "shop.com.gh")],
)
def test_the_shops_online_address_is_cleaned(raw: str, clean: str) -> None:
    assert online_settings.check_hostname(raw) == clean


@pytest.mark.parametrize(
    "raw", ["", "localhost", "192.168.1.5", "my shop.com", "-bad.com", "a.b.c.trycloudflare.com", "x.trycloudflare.com", "shop.123", "a" * 64 + ".com"]
)
def test_bad_online_addresses_are_refused(raw: str) -> None:
    with pytest.raises(PortalError):
        online_settings.check_hostname(raw)


def test_the_online_flag_never_changes(
    web: TestClient, database: Database, key: str, printing: dict[str, Any]  # noqa: F811
) -> None:
    set_online(database)
    sent_online_order(web)
    with database.read() as session:
        order_id = session.query(Order.id).filter(Order.online.is_(True)).scalar()
        submission_id = session.query(PortalSubmission.id).filter(PortalSubmission.online.is_(True)).scalar()
    for statement in (
        update(Order).where(Order.id == order_id).values(online=False),
        update(PortalSubmission).where(PortalSubmission.id == submission_id).values(online=False),
    ):
        with pytest.raises(IntegrityError):
            with database.transaction() as session:
                session.execute(statement)
    with pytest.raises(ValueError):
        with database.transaction() as session:
            order_service.insert_order(session, None, (), order_service.prepare_order(lines=[], walk_in_name="X"), source="desk", online=True)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_the_online_listener_runs_on_this_pc_only_while_online_ordering_is_on(
    server: OnlinePortalServer, database: Database
) -> None:
    port = _free_port()
    set_online(database, enabled=False, port=port)
    assert server.apply().running is False
    set_online(database, port=port)
    status = server.apply()
    assert (status.running, status.host, status.port) == (True, "127.0.0.1", port)
    request = urllib.request.Request(f"http://127.0.0.1:{port}/o/", headers={"Host": HOSTNAME})
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 200
    set_online(database, enabled=False, port=port)
    assert server.apply().running is False
    with pytest.raises(OSError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/o/", timeout=3)


def test_a_port_already_in_use_is_reported_and_another_port_works(server: OnlinePortalServer, database: Database) -> None:
    """Two shops (or two PrintFlows) on one PC: the second needs its own port."""
    with socket.socket() as other:  # another shop's online portal, say
        other.bind(("127.0.0.1", 0))
        other.listen()
        busy = int(other.getsockname()[1])
        set_online(database, port=busy)
        status = server.apply()
        assert (status.running, status.error) == (False, "cannot_listen")
        free = _free_port()
        set_online(database, port=free)
        status = server.apply()
        assert (status.running, status.port, status.error) == (True, free, None)
    set_online(database, enabled=False, port=free)
    server.apply()
