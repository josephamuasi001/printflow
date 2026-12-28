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
- ``portal_print_service_id``   (Phase 12) the printing service customers
                        order (A4, standard paper; see print_options.py).
- ``portal_lamination_addon``   (Phase 12) the key of that service's
                        flat-fee extra used for lamination; empty: none.
- The Mobile Money number and account name shown to customers who choose
  MoMo come from the shop's details (S3, services/shop.py); both are
  needed, otherwise MoMo is not offered on the customer's page. Before S3
  they were kept here as ``portal_momo_number`` / ``portal_momo_name``;
  shop.py reads those until the shop's details are saved, which moves them.

Owner's decisions: same password-protected Wi-Fi as the PC (WPA2/WPA3, no
guest isolation), plain HTTP accepted on that network.
"""

from __future__ import annotations

import ipaddress
import secrets
import socket
import uuid
from dataclasses import dataclass, replace

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.services import audit
from backend.app.services import orders as order_service
from backend.app.services import shop as shop_service
from backend.app.services.portal import PortalError

ENABLED_KEY = "portal_enabled"
HOST_KEY = "portal_host"
PORT_KEY = "portal_port"
ACCESS_KEY_KEY = "portal_access_key"
PRINT_SERVICE_KEY = "portal_print_service_id"
LAMINATION_KEY = "portal_lamination_addon"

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
    print_service_id: uuid.UUID | None = None
    lamination_addon: str | None = None
    momo_number: str | None = None
    momo_name: str | None = None

    def url(self) -> str | None:
        return self.url_for(self.host)

    def url_for(self, host: str | None) -> str | None:
        if host is None or self.access_key is None:
            return None
        return f"http://{host}:{self.port}/p/{self.access_key}/"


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
    try:
        service_id = uuid.UUID(_get(session, PRINT_SERVICE_KEY) or "")
    except ValueError:
        service_id = None
    lamination = _get(session, LAMINATION_KEY) or None
    shop = shop_service.read_profile(session)
    momo_number, momo_name = shop.momo_number, shop.momo_name
    if momo_number is None or momo_name is None:
        momo_number = momo_name = None  # offered only with both
    return PortalSettings(
        enabled=enabled,
        host=host,
        port=port,
        access_key=key,
        print_service_id=service_id,
        lamination_addon=lamination if service_id is not None else None,
        momo_number=momo_number,
        momo_name=momo_name,
    )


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


def same_network(a: str, b: str) -> bool:
    """Two addresses on the same shop Wi-Fi: the same first three numbers
    (192.168.1.20 and 192.168.1.35), as home and shop routers hand them out."""
    return ipaddress.ip_network(f"{a}/24", strict=False) == ipaddress.ip_network(f"{b}/24", strict=False)


def effective_host(saved: str | None, addresses: list[str]) -> str | None:
    """P4: the address the portal listens on now. The saved one (the address in
    the printed QR code) while the PC still has it; if the router gave the PC a
    new address on the SAME network, that one (only when there is exactly one,
    so the portal never moves to another network); otherwise none."""
    if saved is None:
        return None
    if saved in addresses:
        return saved
    candidates = [address for address in addresses if same_network(address, saved)]
    return candidates[0] if len(candidates) == 1 else None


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
        if port != before.port:
            from backend.app.services.portal import online as online_settings

            if port == online_settings.read(session).port:
                raise PortalError(
                    "port_used_by_online_ordering",
                    f"Port {port} is used by online ordering. Choose another port for the Wi-Fi portal.",
                )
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


def update_print_options(
    database: Database, actor: AuthContext, *, service_id: uuid.UUID | None, lamination_addon: str | None
) -> PortalSettings:
    """Choose the printing service (and its lamination extra) the portal
    offers. None turns ordering from phones off. Checked against the
    catalogue now; checked again on every customer request."""
    from backend.app.services.portal import print_options

    if service_id is None and lamination_addon is not None:
        raise PortalError("print_setup_invalid", "Choose the printing service before its lamination extra.")
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_MANAGE)
        if service_id is not None:
            print_options.resolve(session, service_id, lamination_addon)
        _put(session, PRINT_SERVICE_KEY, str(service_id) if service_id is not None else "")
        _put(session, LAMINATION_KEY, lamination_addon or "")
        _audit(
            session,
            employee.id,
            "settings.portal_print_options_changed",
            {
                "service_id": str(service_id) if service_id is not None else None,
                "lamination_addon": lamination_addon,
            },
        )
        return read(session)


def update_payment_details(
    database: Database, actor: AuthContext, *, momo_number: str | None, momo_name: str | None
) -> PortalSettings:
    """The shop's Mobile Money number and account name shown to portal
    customers who choose MoMo. Both empty: MoMo is not offered. Saved in the
    shop's details, the same values as Settings -> Shop details."""
    number = (momo_number or "").strip()
    name = " ".join((momo_name or "").split())
    if bool(number) != bool(name):
        raise PortalError("momo_details_incomplete", "Enter both the MoMo number and the account name, or neither.")
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_MANAGE)
        previous = shop_service.read_profile(session)
        try:
            checked_number, checked_name = shop_service.clean_momo(number, name)
        except shop_service.ShopInputError as error:
            raise PortalError(error.code, error.message) from error
        changed = shop_service.write_profile(
            session, replace(previous, momo_number=checked_number, momo_name=checked_name), previous
        )
        _audit(session, employee.id, "settings.portal_payment_details_changed", {"momo_offered": bool(number)})
        if changed:
            audit.record(
                session,
                action="settings.shop_profile_changed",
                outcome="success",
                actor_employee_id=employee.id,
                target_type="setting",
                target_id="shop",
                details={"changed": ",".join(changed), "first_time": False},
            )
        return read(session)


def ordering_problem(database: Database) -> str | None:
    """Why customers cannot order from their phones now (for staff), or
    None when everything needed is in place: the printing service, a
    published price list without taxes (taxes are off) with A4 prices for
    each colour, and a price for the lamination extra when one is chosen."""
    from backend.app.services import order_pricing
    from backend.app.services.portal import print_options
    from backend.app.services.pricing import engine
    from backend.app.services.pricing.common import NotFoundError, PricingRuleError

    with database.read() as session:
        configured = read(session)
        if configured.print_service_id is None:
            return "Choose the printing service customers order with."
        try:
            setup = print_options.resolve(session, configured.print_service_id, configured.lamination_addon)
        except PortalError as error:
            return error.message
        try:
            version = order_pricing.current_version(session)
        except NotFoundError:
            return "Publish a price list first."
        taxes = order_pricing.version_taxes(session, version)
        if taxes:
            names = ", ".join(tax.name for tax in taxes)
            return f"The published price list has taxes ({names}). Taxes are off: publish a price list without taxes."

        def priced(colour: str, laminate: bool) -> bool:
            inputs = setup.inputs(pages=1, colour=colour, sides=engine.SINGLE, laminate=laminate)
            try:
                order_pricing.price_line(session, inputs, 1, version=version, correction=False)
            except (engine.PricingInputError, engine.NotOfferedError, PricingRuleError):
                return False
            return True

        missing = [c.label for c in setup.colours if not priced(c.key, False)]
        if missing:
            return f"The published price list has no A4 price for: {', '.join(missing)}."
        if setup.lamination_key is not None and not priced(setup.colours[0].key, True):
            return f"The published price list has no price for {setup.lamination_label}."
        return None


def rotate_access_key(database: Database, actor: AuthContext) -> PortalSettings:
    """A new access key: the old QR code and address stop working."""
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.PORTAL_MANAGE)
        _put(session, ACCESS_KEY_KEY, new_access_key())
        _audit(session, employee.id, "settings.portal_key_changed", {})
        return read(session)
