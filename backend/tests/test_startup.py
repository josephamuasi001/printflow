"""End-to-end tests: run ``python -m backend.app`` as a real process.

These follow the same protocol Tauri will use: token on stdin, handshake line
on stdout, HTTP over 127.0.0.1, shutdown when stdin closes.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.tests.conftest import TEST_TOKEN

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
