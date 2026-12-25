"""Backend entry point: ``python -m backend.app``.

Startup protocol with Tauri:

1. Tauri starts this process and writes the API token as the first line of
   stdin. (Not an argument or environment variable: those are easier for other
   programs to read and are inherited by child processes.)
2. The database is opened, checked, backed up if needed and migrated
   (backend/app/db/startup.py). If that fails we exit before binding a port.
3. We bind a socket to 127.0.0.1 port 0. Windows picks a free port and we hold
   it from that moment, so no other program can grab it before uvicorn starts.
4. Once uvicorn is listening, we print exactly one line to stdout:

       PRINTFLOW_READY {"port": 51234, "pid": 1234, "version": "0.1.0"}

   Nothing else is ever written to stdout; logs go to stderr and the log file.
   The handshake therefore also means "the database is ready".
5. Tauri keeps stdin open. When it closes, we shut down (see core/lifecycle.py)
   and checkpoint the database's WAL file.

Exit codes: 0 = normal shutdown, 1 = unexpected error,
2 = bad token/configuration, 3 = could not bind the socket,
4 = migration failed (rolled back), 5 = pre-migration backup failed,
6 = database unusable (damaged, newer than this app, or not PrintFlow's).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import sys

import uvicorn
from pydantic import ValidationError

from backend.app import __version__
from backend.app.core.config import LOOPBACK_HOST, Settings
from backend.app.core.lifecycle import start_stdin_watchdog
from backend.app.core.logging_config import setup_logging
from backend.app.core.security import is_valid_token_format
from backend.app.db.backup import BackupError
from backend.app.db.startup import EXIT_BACKUP_FAILED, EXIT_DATABASE_UNUSABLE, DatabaseStartupError, prepare_database
from backend.app.main import create_app
from backend.app.portal.server import OnlinePortalServer, PortalServer
from backend.app.portal.tunnel import TunnelManager
from backend.app.services import audit, backups
from backend.app.services.documents.checker import CHECK_FILE_FLAG
from backend.app.services.documents.preparation import PreparationWorker
from backend.app.services.documents.storage import clean_incoming, clean_work
from backend.app.services.print_watch.guard import WatchGuard
from backend.app.services.print_watch.watcher import PrintWatcher
from sqlalchemy.exc import SQLAlchemyError

HANDSHAKE_PREFIX = "PRINTFLOW_READY"
GRACEFUL_SHUTDOWN_SECONDS = 5

EXIT_OK = 0
EXIT_UNEXPECTED = 1
EXIT_CONFIG = 2
EXIT_BIND = 3

logger = logging.getLogger("printflow.startup")


class HandshakeServer(uvicorn.Server):
    """A uvicorn server that announces its port once it is listening."""

    def __init__(self, config: uvicorn.Config, port: int) -> None:
        super().__init__(config)
        self._port = port

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started and not self.should_exit:
            payload = {"port": self._port, "pid": os.getpid(), "version": __version__}
            sys.stdout.write(f"{HANDSHAKE_PREFIX} {json.dumps(payload)}\n")
            sys.stdout.flush()
            logger.info("Backend ready on %s:%d (pid %d)", LOOPBACK_HOST, self._port, os.getpid())


def _fail(message: str, code: int) -> int:
    # Logging may not be set up yet, so write straight to stderr.
    sys.stderr.write(f"PrintFlow backend: {message}\n")
    sys.stderr.flush()
    return code


def stage_restore_cli(args: list[str]) -> int:
    if len(args) != 1:
        return _fail("recovery requires exactly one backup identifier", EXIT_CONFIG)
    try:
        settings = Settings.from_env()
    except ValidationError as exc:
        return _fail(f"invalid recovery configuration: {exc}", EXIT_CONFIG)

    try:
        stage = backups.stage_restore(
            settings.backup_dir,
            backup_id=args[0],
            actor_employee_id=None,
        )
    except (BackupError, OSError) as error:
        return _fail(f"could not verify and stage the selected backup: {error}", EXIT_DATABASE_UNUSABLE)
    sys.stdout.write(json.dumps({"restore_id": stage.restore_id}) + "\n")
    sys.stdout.flush()
    return EXIT_OK


def shop_copy_cli(command: str, args: list[str]) -> int:
    """M3 helpers the desktop app runs while no backend is running.

    --list-shop-copies                    the shop copies on the Desktop and USB drives (JSON)
    --verify-shop-copy COPY SHOP_FOLDER   before removing a shop: the copy is whole and holds it all
    --import-shop-copy COPY NEW_FOLDER    bring a shop in from a copy into an empty folder

    COPY must be one of the copies --list-shop-copies finds.
    """
    from pathlib import Path

    from backend.app.services import shop_transfer

    def info(copy: shop_transfer.CopyInfo) -> dict[str, object]:
        return {"path": str(copy.path), "shopName": copy.shop_name, "createdAt": copy.created_at, "bytes": copy.bytes}

    try:
        if command == "--list-shop-copies" and not args:
            sys.stdout.write(json.dumps([info(copy) for copy in shop_transfer.list_copies()]) + "\n")
            return EXIT_OK
        if len(args) != 2:
            return _fail(f"{command} needs a copy folder and a shop folder", EXIT_CONFIG)
        copy_dir, shop_dir = Path(args[0]), Path(args[1])
        if not shop_transfer.is_listed_copy(copy_dir):
            return _fail("That folder is not a shop copy on the Desktop or a USB drive.", EXIT_CONFIG)
        if command == "--verify-shop-copy":
            shop_transfer.verify_against_shop(copy_dir, shop_dir)
            sys.stdout.write(json.dumps({"ok": True}) + "\n")
            return EXIT_OK
        if command == "--import-shop-copy":
            sys.stdout.write(json.dumps(info(shop_transfer.import_copy(copy_dir, shop_dir))) + "\n")
            return EXIT_OK
    except shop_transfer.ShopTransferError as error:
        return _fail(error.message, EXIT_DATABASE_UNUSABLE)
    except (OSError, sqlite3.Error) as error:
        return _fail(f"The shop copy could not be read: {error}", EXIT_DATABASE_UNUSABLE)
    return _fail(f"unknown shop copy command {command}", EXIT_CONFIG)


SHOP_COPY_COMMANDS = ("--list-shop-copies", "--verify-shop-copy", "--import-shop-copy")


def bind_loopback_socket() -> socket.socket:
    """Bind 127.0.0.1 on a port chosen by Windows and keep holding it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows-only: stops another program from binding the same port
            # with SO_REUSEADDR and stealing our connections.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((LOOPBACK_HOST, 0))
    except OSError:
        sock.close()
        raise
    return sock


def main() -> int:
    token = sys.stdin.readline().strip()
    if not is_valid_token_format(token):
        return _fail("expected a 64-character hex API token on the first line of stdin", EXIT_CONFIG)

    try:
        settings = Settings.from_env()
    except ValidationError as exc:
        return _fail(f"invalid configuration: {exc}", EXIT_CONFIG)

    try:
        log_file = setup_logging(settings.log_dir, settings.log_level, secrets=[token])
    except OSError as exc:
        return _fail(f"cannot create log directory {settings.log_dir}: {exc}", EXIT_CONFIG)

    logger.info(
        "Starting PrintFlow backend %s (environment=%s, data_dir=%s, log_file=%s)",
        __version__,
        settings.environment,
        settings.data_dir,
        log_file,
    )

    try:
        ready = prepare_database(settings.database_path, settings.backup_dir, app_version=__version__)
    except DatabaseStartupError as error:
        logger.error("Database startup failed (exit code %d): %s", error.exit_code, error)
        return error.exit_code
    except Exception:
        logger.exception("Database startup failed unexpectedly")
        return EXIT_UNEXPECTED
    database = ready.database

    try:
        backups.record_restore_completions(database, settings.backup_dir)
        daily_backup = backups.create_daily_backup_if_due(
            database.path,
            settings.backup_dir,
            app_version=__version__,
        )
        if daily_backup is not None:
            with database.transaction() as session:
                audit.record(
                    session,
                    action="backup.created",
                    outcome="success",
                    target_type="backup",
                    target_id=daily_backup.sha256,
                    details={"kind": "daily"},
                )
    except (BackupError, OSError, SQLAlchemyError) as error:
        logger.exception("Required daily backup or restore audit step failed")
        database.close()
        return _fail(f"daily backup or restore completion could not be recorded: {error}", EXIT_BACKUP_FAILED)

    # Uploads that were still arriving when PrintFlow last stopped.
    try:
        clean_incoming(settings.documents_dir)
        clean_work(settings.documents_dir)
    except OSError:
        logger.exception("Could not prepare the documents folder")
        database.close()
        return EXIT_CONFIG

    try:
        sock = bind_loopback_socket()
    except OSError:
        logger.exception("Could not bind a loopback socket")
        database.close()
        return EXIT_BIND
    port = sock.getsockname()[1]

    try:
        app = create_app(settings, token=token, port=port, database=database)
        worker = PreparationWorker(database, settings.documents_dir)
        app.state.preparation_worker = worker
        worker.start()
        # The customer upload portal (Phase 7 M3): listens on the shop's
        # Wi-Fi only when the Owner/Admin has turned it on.
        portal = PortalServer(settings, database, wake_preparation=worker.wake)
        app.state.portal_server = portal
        portal.apply()
        # W-series: the online portal's listener (127.0.0.1 only), on while
        # online ordering is on; cloudflared (W2) is its only client.
        online = OnlinePortalServer(settings, database, wake_preparation=worker.wake)
        app.state.online_server = online
        online.apply()
        # W2: cloudflared, the online portal's only way in, watched and restarted.
        tunnel = TunnelManager(database, online.set_test_hostname)
        app.state.tunnel = tunnel
        tunnel.apply()
        # V-series: every print on this PC's queues is recorded, PrintFlow's
        # own and any other (the Owner/Admin sees the outside ones).
        print_watch = PrintWatcher(database)
        app.state.print_watch = print_watch
        print_watch.start()
        # V3: heartbeat and gaps, the one-time setup, interference, and prints
        # caught up from Windows' own print log.
        if print_watch.running:
            print_watch_guard = WatchGuard(
                database, print_watch, setup_result=settings.database_dir / "print-watch-setup.json"
            )
            app.state.print_watch_guard = print_watch_guard
            print_watch_guard.start()
        config = uvicorn.Config(
            app,
            log_config=None,  # keep our logging setup
            access_log=False,  # we log requests ourselves, without headers
            server_header=False,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
        )
        server = HandshakeServer(config, port)

        def request_shutdown() -> None:
            server.should_exit = True

        start_stdin_watchdog(sys.stdin, request_shutdown)
        server.run(sockets=[sock])
    except Exception:
        logger.exception("Backend stopped because of an unexpected error")
        return EXIT_UNEXPECTED
    finally:
        sock.close()
        # The guard first: "PrintFlow was closed" is recorded at once, well
        # within the time the desktop app gives the backend to stop.
        if "print_watch_guard" in locals():
            print_watch_guard.stop()
        if "print_watch" in locals():
            print_watch.stop()
        if "tunnel" in locals():
            tunnel.stop()
        if "online" in locals():
            online.stop()
        if "portal" in locals():
            portal.stop()
        if "worker" in locals():
            worker.stop()
        # Fold the WAL into the main file and close all connections.
        database.close()

    logger.info("Backend stopped")
    return EXIT_OK


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--stage-restore":
        sys.exit(stage_restore_cli(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in SHOP_COPY_COMMANDS:
        sys.exit(shop_copy_cli(sys.argv[1], sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--recover-owner":
        from backend.app.tools.recover_owner import main as recover_owner

        sys.exit(recover_owner(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--print-watch-setup":
        # V3: the desktop app starts the backend in this mode with Windows'
        # "run as administrator" prompt; it changes Windows' print settings
        # for the print watch and writes what it did to the given file.
        from backend.app.services.print_watch.setup import main as print_watch_setup

        sys.exit(print_watch_setup(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == CHECK_FILE_FLAG:
        # The packaged app checks uploaded files by starting itself again in
        # this mode (backend/app/services/documents/isolation.py). In
        # development the checker module is started directly instead.
        from backend.app.services.documents.checker import main as check_file

        sys.exit(check_file(sys.argv[2:]))
    sys.exit(main())
