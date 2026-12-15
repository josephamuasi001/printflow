"""Portal settings, stored in app_metadata (Phase 7 M3).

- ``portal_enabled``    "1" or "0". Off until the Owner/Admin turns it on.
- ``portal_host``       the PC's address on the shop's Wi-Fi that the portal
                        listens on (never 0.0.0.0: one network only).
- ``portal_port``       default 8380.
- ``portal_access_key`` the random part of the portal's address, printed in
                        the QR code at the counter. Not a password: it stops
                        people who merely scan the network from finding the
                        upload page. Changed only by hand (owner's decision);
                        old tracking links keep working (they need no key).

Owner's decisions: same password-protected Wi-Fi as the PC (WPA2/WPA3, no
guest isolation), plain HTTP accepted on that network.
"""

from __future__ import annotations

import ipaddress
import secrets
import socket
from dataclasses import dataclass

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.services import audit
from backend.app.services import orders as order_service
from backend.app.services.portal import PortalError

ENABLED_KEY = "portal_enabled"
HOST_KEY = "portal_host"
PORT_KEY = "portal_port"
ACCESS_KEY_KEY = "portal_access_key"

DEFAULT_PORT = 8380
MIN_PORT = 1024
MAX_PORT = 65535
ACCESS_KEY_BYTES = 12  # 16 URL-safe characters


@dataclass(frozen=True)
class PortalSettings:
    enabled: bool
    host: str | None
    port: int
    access_key: str | None

    def url(self) -> str | None:
        if self.host is None or self.access_key is None:
            return None
        return f"http://{self.host}:{self.port}/p/{self.access_key}/"


def _get(session: Session, key: str) -> str | None:
    row = session.get(AppMetadata, key)
    return row.value if row is not None else None


def _put(session: Session, key: str, value: str) -> None:
    now = clock.utc_now()
    session.execute(
        sqlite_insert(AppMetadata)
        .values(key=key, value=value, created_at=now, updated_at=now)
        .on_conflict_do_update(index_elements=["key"], set_={"value": value, "updated_at": now})
    )


def is_valid_access_key(value: str | None) -> bool:
    return bool(value) and len(value) <= 64 and all(c.isascii() and (c.isalnum() or c in "-_") for c in value)  # type: ignore[union-attr]


def read(session: Session) -> PortalSettings:
    """Damaged values fall back to safe ones (portal off, no address)."""
    host = _get(session, HOST_KEY)
    try:
        host = check_host(host) if host else None
    except PortalError:
        host = None
    try:
        port = int(_get(session, PORT_KEY) or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    if not MIN_PORT <= port <= MAX_PORT:
        port = DEFAULT_PORT
    key = _get(session, ACCESS_KEY_KEY)
    if not is_valid_access_key(key):
        key = None
    enabled = _get(session, ENABLED_KEY) == "1" and host is not None and key is not None
    return PortalSettings(enabled=enabled, host=host, port=port, access_key=key)


def get_settings(database: Database) -> PortalSettings:
    with database.read() as session:
        return read(session)


def check_host(raw: str) -> str:
    """A private IPv4 address of this PC's network (not loopback, not 0.0.0.0)."""
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        raise PortalError("invalid_host", "Choose this PC's address on the shop's Wi-Fi (e.g. 192.168.1.20).") from None
    if (
        address.version != 4
        or not address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
    ):
        raise PortalError("invalid_host", "Choose this PC's address on the shop's Wi-Fi (e.g. 192.168.1.20).")
    return str(address)


def local_addresses() -> list[str]:
    """This PC's private IPv4 addresses (the choices offered to staff)."""
    found: set[str] = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        try:
            found.add(check_host(str(info[4][0])))
        except PortalError:
            continue
    return sorted(found, key=ipaddress.ip_address)


def new_access_key() -> str:
    return secrets.token_urlsafe(ACCESS_KEY_BYTES)


def _audit(session: Session, employee_id: object, action: str, details: dict[str, object]) -> None:
    audit.record(
        session,
        action=action,
        outcome="success",
        actor_employee_id=employee_id,  # type: ignore[arg-type]
        target_type="setting",
        target_id="portal",
        details=details,  # type: ignore[arg-type]
    )


def update_settings(
    database: Database, actor: AuthContext, *, enabled: bool, host: str | None, port: int
) -> PortalSettings:
    if not isinstance(enabled, bool):
        raise PortalError("invalid_enabled", "On must be true or false.")
    clean_host = check_host(host) if host else None
    if isinstance(port, bool) or not MIN_PORT <= port <= MAX_PORT:
        raise PortalError("invalid_port", f"The port must be from {MIN_PORT} to {MAX_PORT}.")
    if enabled and clean_host is None:
        raise PortalError("host_required", "Choose the address the portal listens on before turning it on.")
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_MANAGE)
        before = read(session)
        if clean_host is not None:
            _put(session, HOST_KEY, clean_host)
        _put(session, PORT_KEY, str(port))
        if before.access_key is None:
            _put(session, ACCESS_KEY_KEY, new_access_key())
        _put(session, ENABLED_KEY, "1" if enabled else "0")
        after = read(session)
        _audit(
            session,
            employee.id,
            "settings.portal_changed",
            {"enabled": after.enabled, "host": after.host, "port": after.port, "was_enabled": before.enabled},
        )
        return after


def rotate_access_key(database: Database, actor: AuthContext) -> PortalSettings:
    """A new access key: the old QR code and address stop working."""
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_MANAGE)
        _put(session, ACCESS_KEY_KEY, new_access_key())
        _audit(session, employee.id, "settings.portal_key_changed", {})
        return read(session)
