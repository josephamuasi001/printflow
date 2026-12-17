"""Phase 7 M1: document storage, the separate checking process, startup clean-up
and the real backend process."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from backend.app.models import document as doc
from backend.app.services.documents import isolation, storage
from backend.tests import document_helpers as h
from backend.tests.conftest import TEST_TOKEN
from backend.tests.test_startup import (
    PROJECT_ROOT,
    SHUTDOWN_TIMEOUT,
    _drain_stderr,
    _read_line_with_timeout,
    _start_backend,
)

# --- storage -------------------------------------------------------------------------------------


def test_storage_keys_cannot_leave_the_documents_folder(tmp_path: Path) -> None:
    document_id = uuid.uuid7()
    key = storage.storage_key_for(document_id)
    assert key == f"originals/{document_id.hex[-2:]}/{document_id.hex}"
    assert storage.path_of(tmp_path, key) == tmp_path / "originals" / document_id.hex[-2:] / document_id.hex
    for bad in (
        "../../Windows/win.ini",
        "originals/ab/../../x",
        "originals\\ab\\" + "0" * 32,
        "originals/AB/" + "0" * 32,
        "C:/x",
        "",
    ):
        with pytest.raises(storage.StorageError):
            storage.path_of(tmp_path, bad)


def test_originals_are_read_only_and_never_overwritten(tmp_path: Path) -> None:
    document_id = uuid.uuid7()
    first = storage.new_incoming_path(tmp_path)
    first.write_bytes(b"original")
    key = storage.store_original(tmp_path, first, document_id)
    stored = storage.path_of(tmp_path, key)
    assert stored.read_bytes() == b"original" and not first.exists()
    assert not os.stat(stored).st_mode & stat.S_IWRITE
    with pytest.raises(PermissionError):
        stored.write_bytes(b"changed")

    second = storage.new_incoming_path(tmp_path)
    second.write_bytes(b"impostor")
    with pytest.raises(storage.StorageError):
        storage.store_original(tmp_path, second, document_id)
    assert stored.read_bytes() == b"original"


def test_clean_incoming_deletes_only_abandoned_uploads(tmp_path: Path) -> None:
    storage.ensure_folders(tmp_path)
    leftovers = [storage.new_incoming_path(tmp_path) for _ in range(3)]
    for path in leftovers:
        path.write_bytes(b"partial")
    os.chmod(leftovers[0], stat.S_IREAD)  # even a read-only leftover
    kept = storage.new_incoming_path(tmp_path)
    kept.write_bytes(b"x")
    original = storage.path_of(tmp_path, storage.store_original(tmp_path, kept, uuid.uuid7()))
    (tmp_path / "incoming" / "a folder").mkdir()

    assert storage.clean_incoming(tmp_path) == 3
    assert [p.name for p in (tmp_path / "incoming").iterdir()] == ["a folder"]
    assert original.read_bytes() == b"x"
    assert storage.clean_incoming(tmp_path / "missing") == 0
    assert (tmp_path / "missing" / "incoming").is_dir()


def test_free_space_reserve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage.check_free_space(tmp_path, 1)
    monkeypatch.setattr(storage, "MIN_FREE_BYTES_AFTER_UPLOAD", 1 << 62)
    with pytest.raises(storage.DiskFullError):
        storage.check_free_space(tmp_path, 1)


# --- the separate checking process ---------------------------------------------------------------

PYTHON = sys.executable


def _python(code: str) -> list[str]:
    return [PYTHON, "-c", code]


HANGS = _python("import time; time.sleep(60)")
CRASHES = _python("import os; os._exit(3)")
NONSENSE = _python("import sys; sys.stdout.buffer.write(b'\\x80\\x04 not json')")
TOO_MUCH = _python("import sys; sys.stdout.write('{\"ok\": false, \"code\": \"x\", \"message\": \"' + 'y' * 100000 + '\"}')")
WRONG_SHAPE = _python("import sys; sys.stdout.write('{\"ok\": true, \"type\": \"pdf\", \"page_count\": \"many\", \"analysis\": {}}')")
CLOSES_THEN_HANGS = _python("import sys, os, time; os.close(1); time.sleep(60)")


def test_real_check_in_a_separate_process(tmp_path: Path) -> None:
    path = tmp_path / "a.part"
    path.write_bytes(h.pdf_bytes(2))
    result = isolation.run_checks(path, doc.PDF)
    assert result["ok"] and result["page_count"] == 2


@pytest.mark.parametrize("command", [HANGS, CLOSES_THEN_HANGS])
def test_a_hanging_check_is_stopped(tmp_path: Path, command: list[str]) -> None:
    started = time.monotonic()
    result = isolation.run_checks(tmp_path / "x", doc.PDF, timeout=3, _command=command)
    assert result == isolation.TIMEOUT_RESULT
    assert time.monotonic() - started < 12


@pytest.mark.parametrize("command", [CRASHES, NONSENSE, TOO_MUCH, WRONG_SHAPE])
def test_a_broken_check_means_refusal(tmp_path: Path, command: list[str]) -> None:
    assert isolation.run_checks(tmp_path / "x", doc.PDF, timeout=30, _command=command) == isolation.FAILED_RESULT


def test_checker_prints_only_its_verdict(tmp_path: Path) -> None:
    """MuPDF's own warnings (written straight to the C-level stdout) must not
    corrupt the verdict: a damaged PDF makes MuPDF complain loudly."""
    path = tmp_path / "x.part"
    path.write_bytes(b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF")
    command, environment = isolation.checker_command(path, doc.PDF)
    completed = subprocess.run(
        command, cwd=PROJECT_ROOT, env=environment, capture_output=True, timeout=60, stdin=subprocess.DEVNULL
    )
    assert completed.returncode == 0
    assert completed.stderr == b""
    verdict = json.loads(completed.stdout)
    assert verdict["ok"] is False


def test_checker_runs_the_real_interpreter(tmp_path: Path) -> None:
    command, environment = isolation.checker_command(tmp_path / "x", doc.PDF)
    assert command[0] == getattr(sys, "_base_executable", sys.executable)
    assert command[1:4] == ["-m", "backend.app.services.documents.checker", str(tmp_path / "x")]


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b'{"ok": "yes"}',
        b'{"ok": true, "type": 1, "page_count": null, "analysis": {}}',
        b'{"ok": true, "type": "pdf", "page_count": true, "analysis": {}}',
        b'{"ok": true, "type": "pdf", "page_count": 1, "analysis": []}',
        b'{"ok": false, "code": 5, "message": "m"}',
    ],
)
def test_only_the_expected_answer_shape_is_accepted(raw: bytes) -> None:
    assert isolation._validated(raw) == isolation.FAILED_RESULT


# --- dependencies ----------------------------------------------------------------------------------

REMOVED_EXTRAS = ("pymupdf4llm", "pymupdf_layout", "onnxruntime", "numpy", "networkx")


def test_pymupdf_extras_are_not_required() -> None:
    requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    names = {line.split("==")[0].strip().replace("-", "_") for line in requirements.splitlines() if "==" in line}
    assert "pymupdf" in names
    assert not names & set(REMOVED_EXTRAS)


def test_document_checks_do_not_load_the_extras(tmp_path: Path) -> None:
    """Run the checks in a fresh interpreter and list what got imported."""
    sample = tmp_path / "a.pdf"
    sample.write_bytes(h.pdf_bytes(1))
    image = tmp_path / "a.png"
    image.write_bytes(h.png_bytes())
    code = (
        "import sys, json\n"
        "from backend.app.services.documents import analysis\n"
        f"assert analysis.analyse({str(sample)!r}, 'pdf')['ok']\n"
        f"assert analysis.analyse({str(image)!r}, 'png')['ok']\n"
        "print(json.dumps(sorted({m.split('.')[0] for m in sys.modules} | "
        "{m for m in sys.modules if m.startswith('pymupdf.')})))\n"
    )
    output = subprocess.run(
        [sys.executable, "-c", code], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=120, check=True
    ).stdout
    loaded = set(json.loads(output))
    assert not loaded & set(REMOVED_EXTRAS)
    assert "pymupdf.layout" not in loaded


# --- the real backend process ------------------------------------------------------------------------


def _call(port: int, method: str, path: str, headers: dict[str, str], body: bytes | None = None) -> tuple[int, Any]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method)
    request.add_header("Authorization", f"Bearer {TEST_TOKEN}")
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_startup_cleans_incoming_and_uploads_work_in_the_real_process(tmp_path: Path) -> None:
    """Abandoned uploads are deleted before the backend starts serving, and a
    real upload starts the checking process from ``python -m backend.app``
    without anything but the handshake reaching stdout."""
    data_dir = tmp_path / "data"
    incoming = data_dir / "documents" / "incoming"
    incoming.mkdir(parents=True)
    leftover = incoming / "abandoned.part"
    leftover.write_bytes(b"half an upload")



    process = _start_backend(data_dir)
    _drain_stderr(process)
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(TEST_TOKEN + "\n")
        process.stdin.flush()
        line = _read_line_with_timeout(process.stdout, 30)
        assert line.startswith("PRINTFLOW_READY ")
        port = json.loads(line.split(" ", 1)[1])["port"]
        assert not leftover.exists()

        json_headers = {"Content-Type": "application/json"}
        status, body = _call(
            port,
            "POST",
            "/api/v1/auth/setup",
            json_headers,
            json.dumps({"username": "owner", "full_name": "Abena Mensah", "password": "Kente-weaver-Accra-42"}).encode(),
        )
        assert status == 200, body
        session = {"X-PrintFlow-Session": body["session_token"]}
        status, order = _call(
            port,
            "POST",
            "/api/v1/orders",
            {**json_headers, **session},
            json.dumps({"lines": [{"description": "Doc", "copies": 1, "colour_mode": "black_white"}]}).encode(),
        )
        assert status == 201, order
        pdf = h.pdf_bytes(2)
        status, document = _call(
            port,
            "POST",
            f"/api/v1/documents?order_id={order['id']}&order_line_id={order['lines'][0]['id']}",
            {**session, "X-File-Name": quote("Ama's thesis.pdf"), "Content-Type": "application/octet-stream"},
            pdf,
        )
        assert status == 201, document
        assert (document["status"], document["page_count"]) == ("ready", 2)
        status, refused = _call(
            port,
            "POST",
            f"/api/v1/documents?order_id={order['id']}&order_line_id={order['lines'][0]['id']}",
            {**session, "X-File-Name": "x.pdf", "Content-Type": "application/octet-stream"},
            b"MZ" + b"\x00" * 100,
        )
        assert (status, refused["error"]["code"]) == (422, "type_mismatch")

        process.stdin.close()
        assert process.wait(timeout=SHUTDOWN_TIMEOUT) == 0
        assert process.stdout.read() == ""  # only the handshake was ever written
        log_text = (data_dir / "logs" / "backend.log").read_text(encoding="utf-8")
        assert "Deleted 1 abandoned upload(s)" in log_text
        assert "thesis" not in log_text and "Ama" not in log_text
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=SHUTDOWN_TIMEOUT)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream and not stream.closed:
                stream.close()
