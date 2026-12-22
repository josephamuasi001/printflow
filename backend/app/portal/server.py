"""Starting and stopping the portal's listener (Phase 7 M3).

The portal runs its own uvicorn server in a background thread, bound to ONE
address: the PC's address on the shop's Wi-Fi chosen by the Owner/Admin
(never 0.0.0.0, never the employee API's port). It starts with PrintFlow
when the portal is on, and staff settings changes restart it.

While it runs, a second small thread deletes expired drafts every
10 minutes. Nothing here touches the employee API.

Windows may ask once whether PrintFlow may accept connections on private
networks (Windows Defender Firewall); the portal needs "Allow".
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import uvicorn

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.portal.app import create_portal_app
from backend.app.services.portal import requests as portal_requests
from backend.app.services.portal import settings as portal_settings

logger = logging.getLogger("printflow.portal")

START_WAIT_SECONDS = 5
STOP_WAIT_SECONDS = 10
EXPIRY_INTERVAL_SECONDS = 600
# P4: how often the PC's address is checked while PrintFlow runs.
NETWORK_CHECK_SECONDS = 30
GRACEFUL_SHUTDOWN_SECONDS = 3
MAX_CONNECTIONS = 50


@dataclass(frozen=True)
class PortalStatus:
    running: bool
    host: str | None
    port: int | None
    error: str | None  # why it is not running although it is on


class PortalServer:
    def __init__(
        self, settings: Settings, database: Database, wake_preparation: Callable[[], None] | None = None
    ) -> None:
        self._settings = settings
        self._database = database
        self._wake = wake_preparation
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._stop_expiry = threading.Event()
        self._expiry: threading.Thread | None = None
        self._bound: tuple[str, int] | None = None
        self._error: str | None = None
        self._stop_watch = threading.Event()
        self._watch: threading.Thread | None = None

    # --- public -----------------------------------------------------------------------------

    def apply(self) -> PortalStatus:
        """Make the listener match the saved settings (start, restart or stop)."""
        with self._lock:
            current = portal_settings.get_settings(self._database)
            host = None
            if current.enabled and current.host:
                # P4: follow the PC to a new address on the same Wi-Fi.
                host = portal_settings.effective_host(current.host, portal_settings.local_addresses())
            wanted = (host, current.port) if host is not None else None
            if wanted == self._bound and (wanted is None or self._is_alive()):
                self._error = "address_gone" if current.enabled and current.host and host is None else self._error
                return self._status()
            if self._bound is not None and wanted is not None and wanted[0] != self._bound[0]:
                logger.warning("This PC's address on the shop's Wi-Fi changed; the portal follows it")
            self._stop_locked()
            self._error = None
            if wanted is not None:
                self._start_locked(*wanted)
            elif current.enabled and current.host:
                self._error = "address_gone"
            self._start_watch_locked(current.enabled)
            return self._status()

    def stop(self) -> None:
        with self._lock:
            self._stop_watch.set()
            self._stop_locked()

    def _start_watch_locked(self, enabled: bool) -> None:
        """While the portal is on, look at the PC's address every 30 s."""
        if not enabled or (self._watch is not None and self._watch.is_alive()):
            return
        self._stop_watch = threading.Event()
        self._watch = threading.Thread(target=self._watch_loop, args=(self._stop_watch,), name="printflow-portal-network", daemon=True)
        self._watch.start()

    def _watch_loop(self, stop: threading.Event) -> None:
        while not stop.wait(NETWORK_CHECK_SECONDS):
            try:
                self.apply()
            except Exception:
                logger.exception("Could not check the portal's address")

    def status(self) -> PortalStatus:
        with self._lock:
            return self._status()

    # --- internals ----------------------------------------------------------------------------

    def _is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _status(self) -> PortalStatus:
        running = self._bound is not None and self._is_alive()
        host, port = self._bound if self._bound else (None, None)
        return PortalStatus(running=running, host=host, port=port, error=None if running else self._error)

    def _start_locked(self, host: str, port: int) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((host, port))
        except OSError:
            sock.close()
            logger.warning("The portal could not listen on the chosen address and port")
            self._error = "cannot_listen"
            return
        app = create_portal_app(self._settings, self._database, host=host, port=port, wake_preparation=self._wake)
        config = uvicorn.Config(
            app,
            log_config=None,
            access_log=False,
            server_header=False,
            date_header=False,
            limit_concurrency=MAX_CONNECTIONS,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, name="printflow-portal", daemon=True
        )
        thread.start()
        deadline = time.monotonic() + START_WAIT_SECONDS
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not server.started:
            server.should_exit = True
            thread.join(STOP_WAIT_SECONDS)
            sock.close()
            logger.warning("The portal's server did not start")
            self._error = "did_not_start"
            return
        self._server, self._thread, self._sock, self._bound = server, thread, sock, (host, port)
        self._stop_expiry = threading.Event()
        self._expiry = threading.Thread(target=self._expire_loop, args=(self._stop_expiry,), name="printflow-portal-expiry", daemon=True)
        self._expiry.start()
        logger.info("Customer upload portal started on port %d", port)

    def _stop_locked(self) -> None:
        self._stop_expiry.set()
        if self._expiry is not None:
            self._expiry.join(STOP_WAIT_SECONDS)
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(STOP_WAIT_SECONDS)
        if self._sock is not None:
            self._sock.close()
        if self._bound is not None:
            logger.info("Customer upload portal stopped")
        self._server = self._thread = self._sock = self._expiry = None
        self._bound = None

    def _expire_loop(self, stop: threading.Event) -> None:
        while True:
            try:
                portal_requests.expire_drafts(self._database, self._settings.documents_dir)
            except Exception:
                logger.exception("Could not expire old portal drafts")
            if stop.wait(EXPIRY_INTERVAL_SECONDS):
                return
