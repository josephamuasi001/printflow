"""Shared test fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.db.startup import prepare_database
from backend.app.main import create_app

TEST_TOKEN = "0123456789abcdef" * 4  # 64 hex characters
TEST_PORT = 50123
TEST_BASE_URL = f"http://127.0.0.1:{TEST_PORT}"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(environment="production", data_dir=tmp_path / "data")


@pytest.fixture
def database(settings: Settings) -> Iterator[Database]:
    """A real, migrated database in the test's temporary folder."""
    ready = prepare_database(settings.database_path, settings.backup_dir, app_version="test")
    yield ready.database
    ready.database.close()


@pytest.fixture
def app(settings: Settings, database: Database) -> FastAPI:
    return create_app(settings, token=TEST_TOKEN, port=TEST_PORT, database=database)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # raise_server_exceptions=False lets us test the JSON 500 response
    # instead of having the exception re-raised inside the test.
    with TestClient(app, base_url=TEST_BASE_URL, raise_server_exceptions=False) as test_client:
        yield test_client
