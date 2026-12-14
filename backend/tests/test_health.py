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
    }
    assert response.headers["X-Request-ID"]
