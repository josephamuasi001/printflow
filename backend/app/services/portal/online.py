"""Online ordering settings (W-series), stored in app_metadata.

Customers anywhere order through the shop's online address. Cloudflare's
cloudflared (W2) connects out from this PC and passes their requests to a
second portal listener that only this PC can reach (127.0.0.1). The staff
API is never connected to the tunnel; the Wi-Fi portal is unchanged.

- ``online_enabled``   "1" or "0". Off until the Owner turns it on.
- ``online_mode``      "test": a temporary trycloudflare.com address that
                       changes on every start (for trying it out), or
                       "live": the shop's own address (``online_hostname``).
- ``online_hostname``  the shop's online address in live mode, e.g.
                       order.myshop.com (lower case, no scheme, no port).
- ``online_port``      the local port of the online listener (127.0.0.1),
                       default 8381; in live mode the Cloudflare tunnel's
                       public hostname points to http://localhost:<port>.

- ``online_tunnel_token`` the live tunnel's token from Cloudflare (W2),
                       encrypted with Windows DPAPI (core/dpapi.py): only
                       this Windows user on this PC can read it. Never sent
                       back to the screen, never logged or audited; it reaches
                       cloudflared only through its TUNNEL_TOKEN variable.

Owner's decisions: online orders pay and print like Wi-Fi and phone orders
(cash or MoMo; the 0022 correction to W3's "MoMo before printing"); the
link has no secret part (plain address for flyers); online limits apart
from the Wi-Fi portal.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
import uuid
from dataclasses import dataclass

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.core import dpapi
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.services import audit
from backend.app.services import orders as order_service
from backend.app.services.portal import PortalError

ENABLED_KEY = "online_enabled"
MODE_KEY = "online_mode"
HOSTNAME_KEY = "online_hostname"
PORT_KEY = "online_port"
TOKEN_KEY = "online_tunnel_token"

TEST, LIVE = "test", "live"
MODES = (TEST, LIVE)
DEFAULT_PORT = 8381
MIN_PORT = 1024
MAX_PORT = 65535
LOCAL_HOST = "127.0.0.1"  # never anything else: only cloudflared on this PC reaches it
TEST_DOMAIN = "trycloudflare.com"

_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_TOKEN = re.compile(r"eyJ[A-Za-z0-9+/_=-]{40,4000}")


@dataclass(frozen=True)
class OnlineSettings:
    enabled: bool
    mode: str
    hostname: str | None
    port: int

    def live_url(self) -> str | None:
        return f"https://{self.hostname}/" if self.mode == LIVE and self.hostname else None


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


def check_hostname(raw: object) -> str:
    """The shop's online address: a domain name such as order.myshop.com."""
    text = raw.strip().lower().rstrip(".") if isinstance(raw, str) else ""
    for prefix in ("https://", "http://"):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    text = text.rstrip("/")
    labels = text.split(".")
    try:
        ipaddress.ip_address(text)
        is_ip = True
    except ValueError:
        is_ip = False
    if (
        is_ip
        or not 4 <= len(text) <= 253
        or len(labels) < 2
        or not all(_LABEL.fullmatch(label) for label in labels)
        or labels[-1].isdigit()
        or text.endswith("." + TEST_DOMAIN)
    ):
        raise PortalError(
            "invalid_hostname", "Type the shop's online address, for example order.myshop.com (no http://, no slash)."
        )
    return text


def is_test_hostname(host: str) -> bool:
    """A Quick Tunnel's address: <words>.trycloudflare.com."""
    labels = host.split(".")
    return len(labels) == 3 and host.endswith("." + TEST_DOMAIN) and bool(_LABEL.fullmatch(labels[0]))


def read(session: Session) -> OnlineSettings:
    port_text = _get(session, PORT_KEY)
    port = int(port_text) if port_text and port_text.isdigit() and MIN_PORT <= int(port_text) <= MAX_PORT else DEFAULT_PORT
    mode = _get(session, MODE_KEY)
    return OnlineSettings(
        enabled=_get(session, ENABLED_KEY) == "1",
        mode=mode if mode in MODES else TEST,
        hostname=_get(session, HOSTNAME_KEY) or None,
        port=port,
    )


def get_settings(database: Database) -> OnlineSettings:
    with database.read() as session:
        return read(session)


def update_settings(
    database: Database,
    actor: AuthContext,
    *,
    enabled: bool,
    mode: str,
    hostname: str | None,
    port: int | None = None,
) -> OnlineSettings:
    """Owner/Admin (settings.manage). Live mode needs the shop's address."""
    if mode not in MODES:
        raise PortalError("invalid_mode", "Choose test or live.")
    clean_host = check_hostname(hostname) if hostname else None
    if mode == LIVE and clean_host is None:
        raise PortalError("hostname_required", "Type the shop's online address before going live.")
    if port is not None and (isinstance(port, bool) or not MIN_PORT <= port <= MAX_PORT):
        raise PortalError("invalid_port", f"The port must be from {MIN_PORT} to {MAX_PORT}.")
    with database.transaction() as session:
        acting, _permissions = order_service._fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        before = read(session)
        if port is not None and port != before.port:
            from backend.app.services.portal import settings as wifi_settings

            if port == wifi_settings.read(session).port:
                raise PortalError(
                    "port_used_by_wifi_portal",
                    f"Port {port} is the Wi-Fi portal's port. Choose another port for online ordering.",
                )
        _put(session, ENABLED_KEY, "1" if enabled else "0")
        _put(session, MODE_KEY, mode)
        _put(session, HOSTNAME_KEY, clean_host or "")
        if port is not None:
            _put(session, PORT_KEY, str(port))
        after = read(session)
        audit.record(
            session,
            action="online.settings_changed",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="settings",
            target_id="online",
            details={
                "enabled": after.enabled,
                "was_enabled": before.enabled,
                "mode": after.mode,
                "hostname": after.hostname or "",
                "port": after.port,
            },
        )
        return after


# --- the live tunnel's token (W2) -------------------------------------------------------------------


def check_token(raw: object) -> str:
    """A Cloudflare tunnel token. Cloudflare shows it inside a command such
    as ``cloudflared.exe service install eyJ...``: the whole command may be
    pasted; only the token is kept. It is base64 JSON with the account
    ("a"), tunnel id ("t") and secret ("s")."""
    found = _TOKEN.findall(raw) if isinstance(raw, str) and len(raw) <= 8000 else []
    if len(found) == 1:
        token = found[0]
        try:
            data = json.loads(base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_" if "-" in token or "_" in token else None))
            uuid.UUID(str(data["t"]))
            if isinstance(data, dict) and all(isinstance(data.get(k), str) and data[k] for k in ("a", "t", "s")):
                return token
        except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
            pass
    raise PortalError(
        "invalid_token", "Paste the tunnel token from Cloudflare (the long text starting with eyJ, or the whole install command)."
    )


def has_token(session: Session) -> bool:
    return bool(_get(session, TOKEN_KEY))


def load_token(database: Database) -> str | None:
    """The token for cloudflared, or None. Raises DpapiError when it was
    saved by another Windows user or on another PC (paste it again)."""
    with database.read() as session:
        stored = _get(session, TOKEN_KEY)
    if not stored:
        return None
    return dpapi.unprotect(base64.b64decode(stored)).decode("ascii")


def save_token(database: Database, actor: AuthContext, raw: object) -> None:
    """Owner/Admin (settings.manage): keep the live tunnel's token, encrypted."""
    token = check_token(raw)
    try:
        stored = base64.b64encode(dpapi.protect(token.encode("ascii"))).decode("ascii")
    except dpapi.DpapiError:
        raise PortalError("token_not_saved", "Windows could not protect the token on this PC.", 500) from None
    with database.transaction() as session:
        acting, _permissions = order_service._fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        replaced = has_token(session)
        _put(session, TOKEN_KEY, stored)
        audit.record(
            session,
            action="online.token_saved",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="settings",
            target_id="online",
            details={"replaced": replaced},
        )


def clear_token(database: Database, actor: AuthContext) -> None:
    """Owner/Admin (settings.manage): forget the token (e.g. after deleting the tunnel at Cloudflare)."""
    with database.transaction() as session:
        acting, _permissions = order_service._fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        had = has_token(session)
        _put(session, TOKEN_KEY, "")
        audit.record(
            session,
            action="online.token_removed",
            outcome="success",
            actor_employee_id=acting.id,
            target_type="settings",
            target_id="online",
            details={"was_saved": had},
        )
