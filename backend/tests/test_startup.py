"""End-to-end tests: run ``python -m backend.app`` as a real process.

These follow the same protocol Tauri will use: token on stdin, handshake line
on stdout, HTTP over 127.0.0.1, shutdown when stdin closes.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.tests.conftest import TEST_TOKEN
from backend.tests.db_helpers import raw_query

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STARTUP_TIMEOUT = 30.0
SHUTDOWN_TIMEOUT = 15.0


def _start_backend(data_dir: Path) -> subprocess.Popen[str]:
    env = {**os.environ, "PRINTFLOW_DATA_DIR": str(data_dir), "PRINTFLOW_ENV": "development"}
    return subprocess.Popen(
        [sys.executable, "-m", "backend.app"],
        cwd=PROJECT_ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _read_line_with_timeout(stream, timeout: float) -> str:  # type: ignore[no-untyped-def]
    result: queue.Queue[str] = queue.Queue()
    threading.Thread(target=lambda: result.put(stream.readline()), daemon=True).start()
    try:
        return result.get(timeout=timeout)
    except queue.Empty:
        pytest.fail(f"no output from backend within {timeout}s")


def _drain_stderr(process: subprocess.Popen[str]) -> list[str]:
    """Keep reading the backend's stderr, as the Tauri shell does
    (src-tauri/src/backend/mod.rs, spawn_stderr_reader). Otherwise, once the
    logs fill the pipe (about 4 KB on Windows), the backend blocks on its next
    log line and never shuts down."""
    lines: list[str] = []
    stream = process.stderr
    assert stream is not None
    threading.Thread(target=lambda: lines.extend(iter(stream.readline, "")), daemon=True).start()
    return lines


def _get(port: int, path: str, token: str | None) -> tuple[int, dict]:  # type: ignore[type-arg]
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[tuple[subprocess.Popen[str], int, Path]]:
    data_dir = tmp_path / "data"
    process = _start_backend(data_dir)
    _drain_stderr(process)
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(TEST_TOKEN + "\n")
        process.stdin.flush()

        line = _read_line_with_timeout(process.stdout, STARTUP_TIMEOUT)
        prefix, _, payload = line.strip().partition(" ")
        assert prefix == "PRINTFLOW_READY", f"unexpected handshake: {line!r}"
        info = json.loads(payload)
        yield process, info["port"], data_dir
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=SHUTDOWN_TIMEOUT)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream:
                stream.close()


def test_handshake_then_authenticated_request(backend) -> None:  # type: ignore[no-untyped-def]
    _, port, _ = backend
    assert 1024 <= port <= 65535

    status, body = _get(port, "/api/v1/health", TEST_TOKEN)
    assert status == 200
    assert body["status"] == "ok"
    assert body["database"] == "ok"

    status, body = _get(port, "/api/v1/health", None)
    assert status == 401
    assert body["error"]["code"] == "unauthorized"


def test_closing_stdin_shuts_backend_down_cleanly(backend) -> None:  # type: ignore[no-untyped-def]
    process, port, data_dir = backend
    assert process.stdin is not None

    process.stdin.close()  # what happens when Tauri exits
    assert process.wait(timeout=SHUTDOWN_TIMEOUT) == 0

    log_text = (data_dir / "logs" / "backend.log").read_text(encoding="utf-8")
    assert "Parent process closed stdin" in log_text
    assert "Backend stopped" in log_text
    assert TEST_TOKEN not in log_text


def test_only_handshake_is_written_to_stdout(backend) -> None:  # type: ignore[no-untyped-def]
    process, port, _ = backend
    _get(port, "/api/v1/health", TEST_TOKEN)
    assert process.stdin is not None and process.stdout is not None
    process.stdin.close()
    process.wait(timeout=SHUTDOWN_TIMEOUT)
    assert process.stdout.read() == ""  # nothing after the handshake line


@pytest.mark.parametrize("token_line", ["", "not-a-valid-token", "ABCDEF" * 11])
def test_bad_token_exits_with_config_error(tmp_path: Path, token_line: str) -> None:
    process = _start_backend(tmp_path / "data")
    stdout, stderr = process.communicate(token_line + "\n", timeout=STARTUP_TIMEOUT)

    assert process.returncode == 2
    assert stdout == ""
    assert "API token" in stderr


# --- database startup through the real process (Phase 3) ---------------------


def _run_once(data_dir: Path) -> int:
    """Start the backend, wait for the handshake, then shut it down cleanly."""
    process = _start_backend(data_dir)
    _drain_stderr(process)
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(TEST_TOKEN + "\n")
        process.stdin.flush()
        line = _read_line_with_timeout(process.stdout, STARTUP_TIMEOUT)
        assert line.startswith("PRINTFLOW_READY "), f"unexpected handshake: {line!r}"
        process.stdin.close()
        return process.wait(timeout=SHUTDOWN_TIMEOUT)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=SHUTDOWN_TIMEOUT)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream and not stream.closed:
                stream.close()


def _database_file(data_dir: Path) -> Path:
    return data_dir / "data" / "printflow.db"


def test_restart_keeps_installation_id_and_data(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    assert _run_once(data_dir) == 0
    db = _database_file(data_dir)
    first_id = raw_query(db, "SELECT value FROM app_metadata WHERE key = 'installation_id'")

    # Some data written between runs, the way a later phase's API would.
    connection = sqlite3.connect(db)
    connection.execute(
        "INSERT INTO app_metadata (key, value, created_at, updated_at) VALUES ('test_note', 'kept', 'x', 'x')"
    )
    connection.commit()
    connection.close()

    assert _run_once(data_dir) == 0
    assert raw_query(db, "SELECT value FROM app_metadata WHERE key = 'installation_id'") == first_id
    assert raw_query(db, "SELECT value FROM app_metadata WHERE key = 'test_note'") == [("kept",)]
    # Clean shutdown folded the WAL into the main file.
    wal = Path(f"{db}-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    assert not (data_dir / "backups" / "pre-migration").exists()  # nothing to migrate, no backup


def _start_expecting_exit(data_dir: Path) -> tuple[int, str, str]:
    process = _start_backend(data_dir)
    stdout, stderr = process.communicate(TEST_TOKEN + "\n", timeout=STARTUP_TIMEOUT)
    return process.returncode, stdout, stderr


def test_junk_database_file_exits_6_untouched(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db = _database_file(data_dir)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"not a database " * 400)
    before = hashlib.sha256(db.read_bytes()).hexdigest()

    code, stdout, stderr = _start_expecting_exit(data_dir)

    assert code == 6
    assert stdout == ""  # no handshake: Tauri never reports Ready
    assert "Database startup failed (exit code 6)" in stderr
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_newer_database_exits_6(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    assert _run_once(data_dir) == 0
    db = _database_file(data_dir)
    connection = sqlite3.connect(db)
    connection.execute("UPDATE alembic_version SET version_num = '9999'")
    connection.commit()
    connection.close()

    code, stdout, stderr = _start_expecting_exit(data_dir)

    assert code == 6
    assert stdout == ""
    assert "newer than this PrintFlow version" in stderr
    assert raw_query(db, "SELECT version_num FROM alembic_version") == [("9999",)]


@pytest.mark.parametrize("exit_code", [4, 5, 6])
def test_main_returns_database_exit_codes_without_binding_a_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    """Exit codes 4 and 5 need failing migrations or backups, which the real
    process cannot be made to produce without test hooks in production code.
    So this runs main() in-process with prepare_database replaced."""
    from backend.app import __main__ as entry
    from backend.app.db.startup import DatabaseStartupError

    monkeypatch.setenv("PRINTFLOW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(entry.sys, "stdin", io.StringIO(TEST_TOKEN + "\n"))

    def failing_prepare(*_args: object, **_kwargs: object) -> None:
        raise DatabaseStartupError(exit_code, "simulated")

    def must_not_bind() -> None:
        raise AssertionError("socket bound despite database failure")

    monkeypatch.setattr(entry, "prepare_database", failing_prepare)
    monkeypatch.setattr(entry, "bind_loopback_socket", must_not_bind)
    try:
        assert entry.main() == exit_code
    finally:
        root = logging.getLogger()
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
