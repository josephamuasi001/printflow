"""Shared test fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.auth import passwords
from backend.app.core.config import Settings
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.db.startup import prepare_database
from backend.app.main import create_app
from backend.app.services.documents import office

TEST_TOKEN = "0123456789abcdef" * 4  # 64 hex characters
TEST_PORT = 50123
TEST_BASE_URL = f"http://127.0.0.1:{TEST_PORT}"
AUTH_HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


# scrypt at the production cost (N=2**17, ~128 MiB, ~0.5-1 s) would make the
# suite very slow. Tests use N=2**14 (16 MiB) unless they ask for the real
# parameters with @pytest.mark.real_scrypt. The code paths are identical.
FAST_SCRYPT = passwords.ScryptParams(14, 8, 1)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_scrypt: use production scrypt parameters")
    config.addinivalue_line("markers", "office: let the preparation queue convert Office files (R2)")


@pytest.fixture(autouse=True)
def _fast_scrypt(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("real_scrypt") is None:
        monkeypatch.setattr(passwords, "CURRENT", FAST_SCRYPT)


@pytest.fixture(autouse=True)
def _no_office(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never start Microsoft Office unless marked ``office`` (and those
    replace the converter unless they need the real one)."""
    monkeypatch.setattr(office, "ENABLED", request.node.get_closest_marker("office") is not None)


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


class FrozenClock:
    """Controls backend/app/db/clock.utc_now() for time-dependent tests."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> datetime:
        self.now = self.now + timedelta(**delta)
        return self.now


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> FrozenClock:
    fake = FrozenClock(datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC))
    monkeypatch.setattr(clock, "utc_now", fake)
    return fake
