"""Host header, API token and CORS checks."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.core.security import is_valid_token_format
from backend.app.main import create_app
from backend.tests.conftest import AUTH_HEADERS, TEST_PORT, TEST_TOKEN


def _assert_error(response, status: int, code: str) -> None:  # type: ignore[no-untyped-def]
    assert response.status_code == status
    body = response.json()
    assert body["error"]["code"] == code
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


# --- token -----------------------------------------------------------------


def test_missing_token_is_rejected(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    _assert_error(response, 401, "unauthorized")
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "header",
    [
        f"Bearer {'f' * 64}",  # wrong token
        f"bearer {TEST_TOKEN}",  # wrong scheme case
        f"Basic {TEST_TOKEN}",  # wrong scheme
        TEST_TOKEN,  # no scheme
        f"Bearer {TEST_TOKEN} ",  # trailing space
        f"Bearer {TEST_TOKEN[:-1]}",  # truncated
    ],
)
def test_wrong_token_is_rejected(client: TestClient, header: str) -> None:
    _assert_error(client.get("/api/v1/health", headers={"Authorization": header}), 401, "unauthorized")


def test_unknown_path_requires_token_before_revealing_404(client: TestClient) -> None:
    # Without the token, a caller can't even learn which paths exist.
    _assert_error(client.get("/api/v1/does-not-exist"), 401, "unauthorized")


@pytest.mark.parametrize(
    "token",
    ["", "abc", "0123456789ABCDEF" * 4, "g" * 64, "0" * 63, "0" * 65],
)
def test_invalid_token_format_is_refused_at_startup(tmp_path, token: str) -> None:  # type: ignore[no-untyped-def]
    assert not is_valid_token_format(token)
    settings = Settings(data_dir=tmp_path)
    app = create_app(settings, token=token, port=TEST_PORT)
    # Middleware is built on first use; it must refuse to run with a bad token.
    with pytest.raises(ValueError, match="invalid format"):
        with TestClient(app, base_url=f"http://127.0.0.1:{TEST_PORT}"):
            pass


# --- host header -----------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "evil.example.com",
        f"evil.example.com:{TEST_PORT}",
        f"localhost:{TEST_PORT}",  # only 127.0.0.1 is used by PrintFlow
        "127.0.0.1",  # port missing
        "127.0.0.1:9999",  # wrong port
        "",
    ],
)
def test_untrusted_host_is_rejected_even_with_valid_token(client: TestClient, host: str) -> None:
    response = client.get("/api/v1/health", headers={**AUTH_HEADERS, "Host": host})
    _assert_error(response, 400, "invalid_host")


def test_untrusted_host_is_rejected_on_public_health(client: TestClient) -> None:
    response = client.get("/health", headers={"Host": "evil.example.com"})
    _assert_error(response, 400, "invalid_host")


# --- CORS ------------------------------------------------------------------


def _preflight(client: TestClient, origin: str):  # type: ignore[no-untyped-def]
    return client.options(
        "/api/v1/health",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )


def test_cors_preflight_allowed_for_tauri_origin(client: TestClient) -> None:
    response = _preflight(client, "http://tauri.localhost")
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://tauri.localhost"


def test_cors_rejects_other_origins(client: TestClient) -> None:
    response = _preflight(client, "https://evil.example.com")
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_dev_server_origin_only_allowed_in_development(tmp_path) -> None:  # type: ignore[no-untyped-def]
    dev_origin = "http://localhost:1420"

    prod = create_app(Settings(environment="production", data_dir=tmp_path), token=TEST_TOKEN, port=TEST_PORT)
    with TestClient(prod, base_url=f"http://127.0.0.1:{TEST_PORT}") as c:
        assert "access-control-allow-origin" not in _preflight(c, dev_origin).headers

    dev = create_app(Settings(environment="development", data_dir=tmp_path), token=TEST_TOKEN, port=TEST_PORT)
    with TestClient(dev, base_url=f"http://127.0.0.1:{TEST_PORT}") as c:
        assert _preflight(c, dev_origin).headers["access-control-allow-origin"] == dev_origin


def test_interactive_docs_are_disabled(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers=AUTH_HEADERS).status_code == 404
