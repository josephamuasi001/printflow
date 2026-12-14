import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import __version__
from backend.tests.conftest import AUTH_HEADERS


def test_health(client: TestClient) -> None:
    """The original Phase 1 liveness check still works, without a token."""
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_v1_health_with_token(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers=AUTH_HEADERS)

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "environment": "production",
        "database": "ok",
    }
    assert response.headers["X-Request-ID"]


def test_health_is_503_when_database_is_unavailable(app: FastAPI, client: TestClient) -> None:
    app.state.database = None
    response = client.get("/api/v1/health", headers=AUTH_HEADERS)

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "service_unavailable"
    assert error["message"] == "The database is not available"


def test_health_is_503_when_database_query_fails(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = app.state.database

    def broken_read() -> object:
        raise RuntimeError("disk unplugged")

    monkeypatch.setattr(database, "read", broken_read)
    response = client.get("/api/v1/health", headers=AUTH_HEADERS)

    assert response.status_code == 503
    assert "disk unplugged" not in response.text  # internal detail stays in the log
