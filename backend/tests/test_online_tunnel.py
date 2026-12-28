"""W2: the tunnel manager, the encrypted token and the staff routes for online ordering.

cloudflared is replaced by a small fake program (no internet): it prints
lines like the real one and records its arguments and TUNNEL_TOKEN.
"""

from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.models.audit_log import AuditLog
from backend.app.portal import tunnel as tunnel_module
from backend.app.portal.tunnel import TunnelManager
from backend.app.services.portal import PortalError
from backend.app.services.portal import online as online_settings
from backend.tests.order_helpers import Staff, staff  # noqa: F401
from backend.tests.pricing_helpers import ok
from backend.tests.test_online_portal import set_online

ONLINE = "/api/v1/online"
TOKEN = base64.b64encode(json.dumps({"a": "acct" * 8, "t": str(uuid.uuid4()), "s": "c2VjcmV0" * 6}).encode()).decode()

FAKE = r'''
import json, os, sys, time
out = sys.argv[1]
with open(out, "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": sys.argv[2:], "token": os.environ.get("TUNNEL_TOKEN"), "leak": sorted(k for k in os.environ if k.startswith("PRINTFLOW_"))}) + "\n")
behaviour = os.environ.get("FAKE_BEHAVIOUR", "")
if behaviour == "refuse":
    sys.stderr.write("ERR Register tunnel error from server side error=\"Unauthorized: Invalid tunnel secret\"\n"); sys.stderr.flush()
    sys.exit(1)
if "--url" in sys.argv:
    sys.stderr.write("INF |  https://calm-river-tiger.trycloudflare.com                                |\n")
sys.stderr.write("INF Registered tunnel connection connIndex=0 location=los01 protocol=quic\n"); sys.stderr.flush()
if behaviour == "crash":
    time.sleep(0.5); sys.exit(3)
time.sleep(120)
'''


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Path]:
    script = tmp_path / "fake_cloudflared.py"
    script.write_text(FAKE, encoding="utf-8")
    record = tmp_path / "runs.jsonl"
    monkeypatch.setenv("PRINTFLOW_SECRET_LIKE", "must-not-pass")
    return [sys.executable, "-I", str(script), str(record)], record


@pytest.fixture
def addresses() -> list[str | None]:
    return []


@pytest.fixture
def manager(database: Database, fake: tuple[list[str], Path], addresses: list[str | None]) -> Iterator[TunnelManager]:
    tunnel = TunnelManager(database, addresses.append, program=fake[0])
    yield tunnel
    tunnel.stop()


def wait_for(check: Any, seconds: float = 20.0) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


def runs(record: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()] if record.exists() else []


def save_token(database: Database, token: str = TOKEN) -> None:
    from backend.app.core import dpapi

    with database.transaction() as session:
        online_settings._put(session, online_settings.TOKEN_KEY, base64.b64encode(dpapi.protect(token.encode())).decode())


def test_test_mode_runs_a_quick_tunnel_and_passes_its_address_on(
    manager: TunnelManager, database: Database, fake: tuple[list[str], Path], addresses: list[str | None]
) -> None:
    assert manager.apply().state == tunnel_module.OFF  # online ordering is off
    set_online(database, mode="test", hostname="", port=8399)
    manager.apply()
    status = wait_for(lambda: (s := manager.status()).state == tunnel_module.CONNECTED and s)
    assert status.test_hostname == "calm-river-tiger.trycloudflare.com"
    assert "calm-river-tiger.trycloudflare.com" in addresses
    (run,) = runs(fake[1])
    assert run["args"] == ["tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8399"]
    assert run["token"] is None and run["leak"] == []  # nothing of PrintFlow's environment

    set_online(database, enabled=False)
    assert manager.apply().state == tunnel_module.OFF
    assert addresses[-1] is None  # the old address is no longer accepted


def test_live_mode_gives_the_token_only_in_the_environment(
    manager: TunnelManager, database: Database, fake: tuple[list[str], Path]
) -> None:
    set_online(database)  # live, order.myshop.com
    assert wait_for(lambda: manager.apply().problem == "token_missing")
    save_token(database)
    manager.apply(restart=True)
    wait_for(lambda: manager.status().state == tunnel_module.CONNECTED)
    (run,) = runs(fake[1])
    assert run["args"] == ["tunnel", "--no-autoupdate", "run"]
    assert TOKEN not in " ".join(run["args"]) and run["token"] == TOKEN
    assert manager.status().test_hostname is None


def test_a_stopped_tunnel_is_started_again(
    manager: TunnelManager, database: Database, fake: tuple[list[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BEHAVIOUR", "crash")
    monkeypatch.setattr(tunnel_module, "FIRST_RETRY_SECONDS", 0.2)
    set_online(database, mode="test", hostname="")
    manager.apply()
    wait_for(lambda: len(runs(fake[1])) >= 2)
    assert manager.status().restarts >= 1


def test_a_refused_token_is_reported(
    manager: TunnelManager, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_BEHAVIOUR", "refuse")
    set_online(database)
    save_token(database)
    manager.apply()
    status = wait_for(lambda: (s := manager.status()).state == tunnel_module.RETRYING and s)
    assert status.problem == "token_refused"


def test_a_missing_cloudflared_is_reported(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tunnel_module, "find_program", lambda: None)
    tunnel = TunnelManager(database, lambda _h: None)
    try:
        set_online(database, mode="test", hostname="")
        tunnel.apply()
        assert wait_for(lambda: tunnel.status().problem == "cloudflared_missing")
    finally:
        tunnel.stop()


def test_the_token_is_checked_and_can_be_pasted_inside_the_install_command() -> None:
    assert online_settings.check_token(TOKEN) == TOKEN
    assert online_settings.check_token(f"cloudflared.exe service install {TOKEN}") == TOKEN
    for bad in ("", "hello", "eyJ" + "A" * 60, f"{TOKEN} {TOKEN}", base64.b64encode(b'{"a":"x","t":"not-a-uuid","s":"y"}').decode()):
        with pytest.raises(PortalError):
            online_settings.check_token(bad)


def test_staff_routes_keep_the_token_secret(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    status = ok(client.get(f"{ONLINE}/status", headers=staff.owner.headers))
    assert (status["enabled"], status["mode"], status["has_token"], status["url"]) == (False, "test", False, None)
    # Only the Owner/Admin sets it up.
    body = {"enabled": True, "mode": "live", "hostname": "https://Order.MyShop.com/"}
    assert client.put(f"{ONLINE}/settings", json=body, headers=staff.cashier.headers).status_code == 403
    assert client.put(f"{ONLINE}/token", json={"token": TOKEN}, headers=staff.cashier.headers).status_code == 403
    status = ok(client.put(f"{ONLINE}/settings", json=body, headers=staff.owner.headers))
    assert (status["enabled"], status["hostname"], status["url"]) == (True, "order.myshop.com", "https://order.myshop.com/")
    refused = client.put(f"{ONLINE}/token", json={"token": "not a token"}, headers=staff.owner.headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "invalid_token")

    status = ok(client.put(f"{ONLINE}/token", json={"token": f"cloudflared.exe service install {TOKEN}"}, headers=staff.owner.headers))
    assert status["has_token"] is True and TOKEN not in json.dumps(status)
    with database.read() as session:
        stored = session.get(AppMetadata, online_settings.TOKEN_KEY).value
        assert TOKEN not in stored and TOKEN[:20] not in stored  # encrypted, not just encoded
        audits = session.query(AuditLog).filter(AuditLog.action.like("online.%")).all()
        assert {row.action for row in audits} == {"online.settings_changed", "online.token_saved"}
        assert all(TOKEN not in (row.details or "") for row in audits)
    assert online_settings.load_token(database) == TOKEN

    qr = client.get(f"{ONLINE}/qr.svg", headers=staff.cashier.headers)
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml")
    status = ok(client.delete(f"{ONLINE}/token", headers=staff.owner.headers))
    assert status["has_token"] is False and online_settings.load_token(database) is None
    ok(client.post(f"{ONLINE}/restart", headers=staff.owner.headers))


def test_the_owner_chooses_the_online_port(client: TestClient, staff: Staff, database: Database) -> None:  # noqa: F811
    """Each shop on a PC needs its own online port; never the Wi-Fi portal's."""
    body = {"enabled": False, "mode": "test", "hostname": None, "port": 8391}
    assert client.put(f"{ONLINE}/settings", json=body, headers=staff.cashier.headers).status_code == 403
    assert ok(client.put(f"{ONLINE}/settings", json=body, headers=staff.owner.headers))["port"] == 8391
    assert online_settings.get_settings(database).port == 8391
    # Left out: kept.
    kept = ok(client.put(f"{ONLINE}/settings", json={"enabled": False, "mode": "test"}, headers=staff.owner.headers))
    assert kept["port"] == 8391

    for port, code in ((80, "invalid_port"), (8380, "port_used_by_wifi_portal")):
        refused = client.put(f"{ONLINE}/settings", json={**body, "port": port}, headers=staff.owner.headers)
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, code)
    assert online_settings.get_settings(database).port == 8391

    # And the Wi-Fi portal cannot take the online port.
    refused = client.put("/api/v1/portal/settings", json={"enabled": False, "port": 8391}, headers=staff.owner.headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "port_used_by_online_ordering")
    ok(client.put("/api/v1/portal/settings", json={"enabled": False, "port": 8390}, headers=staff.owner.headers))
