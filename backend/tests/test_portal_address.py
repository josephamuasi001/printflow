"""P4: one printed QR code that keeps working.

The address in the printed QR code is the saved portal address. If the router
gives the PC a new address on the SAME Wi-Fi, the portal follows it (so it
keeps starting) and staff are told the printed code is out of date. It never
moves to another network. A fixed address in the router avoids all of this.
"""

from __future__ import annotations

import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.portal.server import PortalServer
from backend.app.services.portal import settings as portal_settings
from backend.app.services.portal.settings import effective_host


def test_the_saved_address_is_used_while_the_pc_has_it() -> None:
    assert effective_host("192.168.1.20", ["192.168.1.20", "10.0.0.5"]) == "192.168.1.20"


def test_a_new_address_on_the_same_wifi_is_followed() -> None:
    assert effective_host("192.168.1.20", ["192.168.1.35"]) == "192.168.1.35"
    assert effective_host("192.168.1.20", ["10.0.0.5", "192.168.1.35"]) == "192.168.1.35"


def test_never_another_network_and_never_a_guess() -> None:
    assert effective_host("192.168.1.20", ["192.168.0.20"]) is None, "another network"
    assert effective_host("192.168.1.20", ["192.168.1.35", "192.168.1.36"]) is None, "two choices: no guessing"
    assert effective_host("192.168.1.20", []) is None
    assert effective_host(None, ["192.168.1.20"]) is None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_the_server_follows_and_reports_a_gone_address(
    settings: Settings, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loopback stands in for the Wi-Fi (127.0.0.x are all this PC)."""
    port = _free_port()
    current = portal_settings.PortalSettings(enabled=True, host="127.0.0.9", port=port, access_key="k" * 16)
    monkeypatch.setattr(portal_settings, "get_settings", lambda _database: current)
    monkeypatch.setattr(portal_settings, "same_network", lambda a, b: a.startswith("127.") and b.startswith("127."))
    addresses = ["127.0.0.1"]
    monkeypatch.setattr(portal_settings, "local_addresses", lambda: list(addresses))
    server = PortalServer(settings, database)
    try:
        status = server.apply()
        assert (status.running, status.host) == (True, "127.0.0.1"), "followed the PC to its new address"
        assert httpx.get(f"http://127.0.0.1:{port}/p/{'k' * 16}/api/options", timeout=10).status_code == 200

        addresses.clear()  # the PC left the Wi-Fi
        status = server.apply()
        assert (status.running, status.error) == (False, "address_gone")
    finally:
        server.stop()


class _Server:
    def __init__(self, host: str | None) -> None:
        self.host = host

    def status(self) -> object:
        from backend.app.portal.server import PortalStatus

        return PortalStatus(running=self.host is not None, host=self.host, port=8380, error=None)


def test_staff_see_that_the_printed_code_is_out_of_date(
    app: object, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.tests.order_helpers import Staff  # noqa: F401
    from backend.tests.portal_helpers import STAFF_PORTAL

    staff_headers = _owner(client)
    ok_settings = client.put(
        f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": "192.168.1.20", "port": 8380}, headers=staff_headers
    )
    assert ok_settings.status_code == 200, ok_settings.text

    app.state.portal_server = _Server("192.168.1.35")  # type: ignore[attr-defined]
    status = client.get(f"{STAFF_PORTAL}/status", headers=staff_headers).json()
    assert status["qr_outdated"] is True
    assert status["listening_host"] == "192.168.1.35"
    assert status["url"].startswith("http://192.168.1.35:8380/p/"), "the QR to print now holds the new address"
    assert client.get(f"{STAFF_PORTAL}/qr.svg", headers=staff_headers).status_code == 200

    # "Use this address from now on": save the new address, and the warning goes.
    client.put(f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": "192.168.1.35", "port": 8380}, headers=staff_headers)
    assert client.get(f"{STAFF_PORTAL}/status", headers=staff_headers).json()["qr_outdated"] is False


def _owner(client: TestClient) -> dict[str, str]:
    from backend.tests.auth_helpers import session_headers, setup_owner

    return session_headers(setup_owner(client)["session_token"])


def test_staff_are_warned_when_windows_treats_the_wifi_as_public(
    app: object, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.services.portal import network
    from backend.tests.portal_helpers import STAFF_PORTAL

    headers = _owner(client)
    client.put(f"{STAFF_PORTAL}/settings", json={"enabled": True, "host": "192.168.43.183", "port": 8380}, headers=headers)
    app.state.portal_server = _Server("192.168.43.183")  # type: ignore[attr-defined]

    asked: list[str | None] = []

    def public(host: str | None) -> network.NetworkProfile:
        asked.append(host)
        return network.NetworkProfile(category="Public", name="TECNO CAMON 12")

    monkeypatch.setattr(network, "profile_for", public)
    status = client.get(f"{STAFF_PORTAL}/status", headers=headers).json()
    assert (status["network_public"], status["network_name"]) == (True, "TECNO CAMON 12")
    assert asked == ["192.168.43.183"], "the address the portal really listens on"

    monkeypatch.setattr(network, "profile_for", lambda host: network.NetworkProfile(category="Private", name="Shop Wi-Fi"))
    assert client.get(f"{STAFF_PORTAL}/status", headers=headers).json()["network_public"] is False


def test_the_network_check_only_reads_private_addresses_of_this_pc() -> None:
    from backend.app.services.portal import network

    for unsafe in (None, "8.8.8.8", "127.0.0.1", "not-an-address", "192.168.1.1'; Remove-Item x; '"):
        assert network.profile_for(unsafe) is None
