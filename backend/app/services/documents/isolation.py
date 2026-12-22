"""Run the content checks of one file in a separate, time-limited process.

Why a separate process: PyMuPDF (MuPDF is written in C) and the other
parsers read bytes chosen by whoever made the file. A deliberately broken
file could crash a parser, loop forever or use huge amounts of memory. In
a separate process that only ends that process: the backend waits at most
``ANALYSIS_TIMEOUT_SECONDS``, then kills it and refuses the file.

How the process is started (checker.py), and why:

- A plain ``subprocess`` with EXPLICIT standard handles: stdin and stderr
  are the null device, stdout is a private pipe for the verdict. Python's
  ``multiprocessing`` cannot do this, and on Windows its children hang at
  start-up while the backend's stdin watchdog (core/lifecycle.py) is
  reading the stdin pipe Tauri gave us: they inherit that pipe.
- It inherits no open files, sockets or database connections and is never
  given the API token. Its command line holds only the random temporary
  file path, never the uploaded file's name.
- In a virtual environment the real interpreter is started directly (as
  ``multiprocessing`` does), not the venv's ``python.exe`` launcher, which
  would start a second process that killing the first does not stop.
- ``CREATE_NO_WINDOW`` (no console window flashes up in the packaged app)
  and below-normal priority (the screen stays responsive during a check).
- The verdict is read as at most ``MAX_RESULT_BYTES`` of JSON and checked
  for the exact expected shape; it is never unpickled or executed.
- At most ``MAX_PARALLEL`` checks run at once.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from backend.app.services.documents.checker import CHECK_FILE_FLAG, PREPARE_FLAG, THUMBNAIL_FLAG

logger = logging.getLogger("printflow.documents")

ANALYSIS_TIMEOUT_SECONDS = 60.0
PREPARATION_TIMEOUT_SECONDS = 180.0
MAX_PARALLEL = 2
MAX_RESULT_BYTES = 64 * 1024

# The folder that contains the ``backend`` package (the project root in
# development), so ``-m backend.app...`` resolves in the checking process.
_IMPORT_ROOT = Path(__file__).resolve().parents[4]

_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
)

_slots = threading.BoundedSemaphore(MAX_PARALLEL)

TIMEOUT_RESULT: dict[str, Any] = {
    "ok": False,
    "code": "analysis_timeout",
    "message": "Checking the file took too long, so it was not accepted. Ask for a simpler copy or a PDF.",
}
FAILED_RESULT: dict[str, Any] = {
    "ok": False,
    "code": "analysis_failed",
    "message": "The file could not be checked safely, so it was not accepted. Ask for a PDF.",
}


def _checker_prefix() -> tuple[list[str], dict[str, str]]:
    environment = dict(os.environ)
    if getattr(sys, "frozen", False):  # the packaged backend (PyInstaller, Phase 11)
        return [sys.executable, CHECK_FILE_FLAG], environment
    executable = sys.executable
    base = getattr(sys, "_base_executable", executable)
    if os.path.normcase(base) != os.path.normcase(executable):
        # Inside a venv: run the real interpreter and tell it which venv to use.
        environment["__PYVENV_LAUNCHER__"] = executable
        executable = base
    return [executable, "-m", "backend.app.services.documents.checker"], environment


def checker_command(path: Path, expected_type: str) -> tuple[list[str], dict[str, str]]:
    """The command line and environment that start the checking process."""
    prefix, environment = _checker_prefix()
    return [*prefix, str(path), expected_type], environment


def run_preparation(
    source: Path, kind: str, encoding: str, out_dir: Path, *, timeout: float | None = None,
    _command: list[str] | None = None,
) -> dict[str, Any]:
    """Make the prepared PDF and previews in a separate process (convert.py)."""
    prefix, environment = _checker_prefix()
    command = _command or [*prefix, PREPARE_FLAG, str(source), kind, encoding or "-", str(out_dir)]
    limit = PREPARATION_TIMEOUT_SECONDS if timeout is None else timeout
    return _run(command, environment, limit, _validated_preparation)


THUMBNAIL_TIMEOUT_SECONDS = 30.0


def run_thumbnail(source: Path, kind: str, out_file: Path, *, timeout: float = THUMBNAIL_TIMEOUT_SECONDS) -> bool:
    """D1: draw the first page of ``source`` (PDF or picture) into ``out_file``
    in the separate checking process. True when the picture was made."""
    prefix, environment = _checker_prefix()
    result = _run([*prefix, THUMBNAIL_FLAG, str(source), kind, str(out_file)], environment, timeout, _validated_thumbnail)
    return bool(result.get("ok")) and out_file.is_file()


def _validated_thumbnail(raw: bytes) -> dict[str, Any]:
    """Accept only ``{"ok": true}``; anything else means no picture."""
    try:
        result = json.loads(raw)
    except ValueError:
        return {"ok": False}
    return {"ok": True} if isinstance(result, dict) and result.get("ok") is True else {"ok": False}


def run_checks(
    path: Path, expected_type: str, *, timeout: float | None = None, _command: list[str] | None = None
) -> dict[str, Any]:
    """Check ``path`` in a separate process; return analysis.analyse's dict.

    ``_command`` replaces the checking process in tests only (to simulate a
    checker that crashes, hangs or answers nonsense)."""
    limit = ANALYSIS_TIMEOUT_SECONDS if timeout is None else timeout
    command, environment = checker_command(path, expected_type)
    if _command is not None:
        command = _command
    return _run(command, environment, limit, _validated)


def _run(
    command: list[str], environment: dict[str, str], limit: float, validate: Any
) -> dict[str, Any]:
    with _slots:
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=_IMPORT_ROOT,
                env=environment,
                creationflags=_CREATION_FLAGS,
                close_fds=True,
            )
        except OSError:
            logger.exception("Could not start the file-checking process")
            return dict(FAILED_RESULT)
        try:
            return _collect(process, limit, started, validate)
        finally:
            if process.poll() is None:
                process.kill()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                logger.error("A file-checking process could not be stopped")
            if process.stdout is not None:
                process.stdout.close()


def _collect(process: subprocess.Popen[bytes], limit: float, started: float, validate: Any) -> dict[str, Any]:
    output: list[bytes] = []
    assert process.stdout is not None
    stream = process.stdout
    reader = threading.Thread(target=lambda: output.append(stream.read(MAX_RESULT_BYTES + 1)), daemon=True)
    reader.start()
    reader.join(limit)
    if reader.is_alive():
        logger.warning("A file check took longer than %.0f s and was stopped", limit)
        process.kill()
        reader.join(5)
        return dict(TIMEOUT_RESULT)
    try:
        code = process.wait(max(0.1, limit - (time.monotonic() - started)))
    except subprocess.TimeoutExpired:
        logger.warning("A file check took longer than %.0f s and was stopped", limit)
        return dict(TIMEOUT_RESULT)
    raw = output[0] if output else b""
    if code != 0 or len(raw) > MAX_RESULT_BYTES:
        logger.warning("A file-checking process failed (exit code %s)", code)
        return dict(FAILED_RESULT)
    return validate(raw)


def _validated(raw: bytes) -> dict[str, Any]:
    """Accept only the exact shape analysis.analyse produces."""
    try:
        result = json.loads(raw)
    except ValueError:
        return dict(FAILED_RESULT)
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        return dict(FAILED_RESULT)
    if result["ok"]:
        page_count = result.get("page_count")
        if (
            not isinstance(result.get("type"), str)
            or not (page_count is None or (isinstance(page_count, int) and not isinstance(page_count, bool)))
            or not isinstance(result.get("analysis"), dict)
        ):
            return dict(FAILED_RESULT)
        return result
    if not isinstance(result.get("code"), str) or not isinstance(result.get("message"), str):
        return dict(FAILED_RESULT)
    return result


def _validated_preparation(raw: bytes) -> dict[str, Any]:
    try:
        result = json.loads(raw)
    except ValueError:
        return dict(FAILED_RESULT)
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        return dict(FAILED_RESULT)
    if result["ok"]:
        counts = (result.get("page_count"), result.get("preview_pages"))
        if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts) or counts[0] < 1:
            return dict(FAILED_RESULT)
        return result
    if not isinstance(result.get("code"), str) or not isinstance(result.get("message"), str):
        return dict(FAILED_RESULT)
    return result
