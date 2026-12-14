"""Shut the backend down when Tauri goes away.

Tauri keeps the backend's stdin pipe open for as long as PrintFlow runs. When
PrintFlow closes (normally or by crashing) the pipe closes and reading stdin
returns end-of-file. This watchdog notices that and asks the server to stop.

This is the backend's own safety net. The main guarantee comes from the Windows
Job Object that Tauri puts the backend in (Milestone 2), which kills the
backend even if this Python code is stuck.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from typing import TextIO

logger = logging.getLogger(__name__)

# If a graceful shutdown hangs, force the process to exit after this long.
FORCED_EXIT_AFTER_SECONDS = 10.0


def _force_exit_later(delay: float) -> None:
    def _exit() -> None:
        logger.error("Graceful shutdown took longer than %.0fs; forcing exit", delay)
        logging.shutdown()
        os._exit(1)

    timer = threading.Timer(delay, _exit)
    timer.daemon = True
    timer.start()


def start_stdin_watchdog(
    stream: TextIO,
    request_shutdown: Callable[[], None],
    forced_exit_after: float = FORCED_EXIT_AFTER_SECONDS,
) -> threading.Thread:
    """Start a background thread that calls ``request_shutdown`` on stdin EOF."""

    def _watch() -> None:
        try:
            # Anything else Tauri writes is ignored; we only wait for EOF.
            while stream.readline():
                pass
        except (OSError, ValueError):
            # A broken or closed pipe means the same thing as EOF.
            pass
        logger.info("Parent process closed stdin; shutting down")
        request_shutdown()
        _force_exit_later(forced_exit_after)

    thread = threading.Thread(target=_watch, name="stdin-watchdog", daemon=True)
    thread.start()
    return thread
