"""Every error response has the same JSON shape."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.tests.conftest import AUTH_HEADERS


def test_not_found_uses_error_format(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist", headers=AUTH_HEADERS)

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["message"] == "Not Found"
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_method_not_allowed_uses_error_format(client: TestClient) -> None:
    response = client.post("/api/v1/health", headers=AUTH_HEADERS)
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_validation_error_hides_submitted_values(app: FastAPI, client: TestClient) -> None:
    @app.get("/api/v1/_test/items/{item_id}")
    def _item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    response = client.get("/api/v1/_test/items/secret-value", headers=AUTH_HEADERS)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"][0]["location"] == ["path", "item_id"]
    assert "secret-value" not in response.text


def test_unhandled_exception_returns_generic_500(app: FastAPI, client: TestClient) -> None:
    @app.get("/api/v1/_test/crash")
    def _crash() -> None:
        raise RuntimeError("internal detail C:\\secret\\path")

    response = client.get("/api/v1/_test/crash", headers=AUTH_HEADERS)

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["message"] == "An unexpected error occurred"
    assert error["request_id"]
    assert "secret" not in response.text
