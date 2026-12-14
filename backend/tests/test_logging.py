"""Logging writes to a file and never contains the API token."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.core.logging_config import REDACTED, setup_logging
from backend.tests.conftest import AUTH_HEADERS, TEST_TOKEN


@pytest.fixture
def log_file(settings: Settings) -> Iterator[Path]:
    path = setup_logging(settings.log_dir, "DEBUG", secrets=[TEST_TOKEN])
    yield path
    # Detach file handlers so Windows can delete the temp folder.
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()


def _read(path: Path) -> str:
    for handler in logging.getLogger().handlers:
        handler.flush()
    return path.read_text(encoding="utf-8")


def test_log_file_is_created_in_data_dir(settings: Settings, log_file: Path) -> None:
    assert log_file == settings.data_dir / "logs" / "backend.log"
    logging.getLogger("test").info("hello")
    assert "hello" in _read(log_file)


def test_requests_are_logged_without_token(app: FastAPI, client: TestClient, log_file: Path) -> None:
    @app.get("/api/v1/_test/crash")
    def _crash() -> None:
        raise RuntimeError("boom")

    client.get("/api/v1/health", headers=AUTH_HEADERS)
    client.get("/api/v1/health", headers={"Authorization": f"Bearer {TEST_TOKEN[:-1]}0"})
    client.get("/api/v1/_test/crash", headers=AUTH_HEADERS)
    client.get(f"/api/v1/health?token={TEST_TOKEN}", headers=AUTH_HEADERS)

    text = _read(log_file)
    assert "GET /api/v1/health -> 200" in text
    assert "GET /api/v1/health -> 401" in text
    assert "GET /api/v1/_test/crash -> 500" in text
    assert "RuntimeError: boom" in text  # tracebacks are logged...
    assert TEST_TOKEN not in text  # ...but the token never is
    assert "Bearer" not in text


def test_redaction_filter_removes_token_from_messages_and_tracebacks(log_file: Path) -> None:
    logger = logging.getLogger("test")
    logger.warning("accidental %s leak", TEST_TOKEN)
    try:
        raise ValueError(f"token was {TEST_TOKEN}")
    except ValueError:
        logger.exception("failure")

    text = _read(log_file)
    assert TEST_TOKEN not in text
    assert text.count(REDACTED) >= 2
