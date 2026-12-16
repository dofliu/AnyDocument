"""API tests for T109: CORS configuration for browser front ends."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from anydoc.server import ServerSettings, SessionStore, create_app
from anydoc.server.limits import RateLimiter
from tests.api.conftest import MAX_UPLOAD, TTL, Clock

KEY = "cors-test-key-0123456789"
FRONT = "http://localhost:5173"
OTHER = "https://evil.example"
TEXT = "跨來源測試\ncors line\n".encode()

Factory = Callable[..., TestClient]


@pytest.fixture
def make_client(tmp_path: Path, clock: Clock) -> Iterator[Factory]:
    clients: list[TestClient] = []

    def factory(*, limiter: RateLimiter | None = None, **settings: object) -> TestClient:
        store = SessionStore(
            tmp_path / f"s{len(clients)}", ttl=TTL, max_bytes=MAX_UPLOAD, clock=clock
        )
        cfg = ServerSettings(
            max_upload_bytes=MAX_UPLOAD,
            session_ttl=TTL,
            cleanup_interval=0,
            **settings,  # type: ignore[arg-type]
        )
        client = TestClient(create_app(cfg, store=store, rate_limiter=limiter))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def _preflight(
    client: TestClient,
    path: str = "/docs",
    *,
    origin: str = FRONT,
    method: str = "POST",
    headers: str = "authorization, x-api-key, content-type",
) -> object:
    request_headers = {"Origin": origin, "Access-Control-Request-Method": method}
    if headers:
        request_headers["Access-Control-Request-Headers"] = headers
    return client.options(path, headers=request_headers)


def test_default_grants_no_cross_origin_access(make_client: Factory) -> None:
    client = make_client()
    response = client.get("/formats", headers={"Origin": FRONT})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    preflight = _preflight(client)
    assert "access-control-allow-origin" not in preflight.headers  # type: ignore[attr-defined]
    assert preflight.status_code == 405  # type: ignore[attr-defined]


def test_preflight_without_api_key(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=(FRONT,), cors_max_age=900)
    for path, method in (("/docs", "POST"), ("/docs/abc", "DELETE"), ("/formats", "GET")):
        response = _preflight(client, path, method=method)
        assert response.status_code == 200, path  # type: ignore[attr-defined]
        headers = response.headers  # type: ignore[attr-defined]
        assert headers["access-control-allow-origin"] == FRONT
        allowed = {h.strip().lower() for h in headers["access-control-allow-headers"].split(",")}
        assert {"authorization", "x-api-key", "content-type"} <= allowed
        assert method in headers["access-control-allow-methods"]
        assert headers["access-control-max-age"] == "900"
        assert "access-control-allow-credentials" not in headers
        assert "origin" in headers["vary"].lower()


def test_actual_request_still_needs_key(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=(FRONT,))
    refused = client.get("/formats", headers={"Origin": FRONT})
    assert refused.status_code == 401
    # The browser may read the error and the challenge header.
    assert refused.headers["access-control-allow-origin"] == FRONT
    assert "WWW-Authenticate" in refused.headers["access-control-expose-headers"]
    assert refused.json()["error"]["code"] == "unauthorized"
    allowed = client.get("/formats", headers={"Origin": FRONT, "X-API-Key": KEY})
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == FRONT


def test_disallowed_origin(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=(FRONT,))
    preflight = _preflight(client, origin=OTHER)
    assert preflight.status_code == 400  # type: ignore[attr-defined]
    assert "access-control-allow-origin" not in preflight.headers  # type: ignore[attr-defined]
    # Variants of the allowed origin are different origins.
    for origin in ("http://localhost:5174", "https://localhost:5173", "http://127.0.0.1:5173"):
        assert _preflight(client, origin=origin).status_code == 400  # type: ignore[attr-defined]
    response = client.get("/formats", headers={"Origin": OTHER, "X-API-Key": KEY})
    assert response.status_code == 200  # the server answers, the browser blocks the read
    assert "access-control-allow-origin" not in response.headers


def test_disallowed_method_and_header(make_client: Factory) -> None:
    client = make_client(cors_origins=(FRONT,))
    assert _preflight(client, method="PUT").status_code == 400  # type: ignore[attr-defined]
    assert _preflight(client, headers="x-custom-secret").status_code == 400  # type: ignore[attr-defined]
    ok = _preflight(client, "/docs/x/render/0", method="GET", headers="if-none-match")
    assert ok.status_code == 200  # type: ignore[attr-defined]


def test_plain_options_is_not_a_preflight(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=(FRONT,))
    # Without Access-Control-Request-Method the request reaches authentication.
    response = client.options("/docs", headers={"Origin": FRONT})
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == FRONT


def test_wildcard_origin(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=("*",))
    preflight = _preflight(client, origin=OTHER)
    assert preflight.status_code == 200  # type: ignore[attr-defined]
    assert preflight.headers["access-control-allow-origin"] == "*"  # type: ignore[attr-defined]
    response = client.get("/formats", headers={"Origin": OTHER, "Authorization": f"Bearer {KEY}"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"


def test_document_workflow_cross_origin(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=(FRONT, "https://docs.example"))
    headers = {"Origin": FRONT, "Authorization": f"Bearer {KEY}"}
    created = client.post("/docs", files={"file": ("a.txt", TEXT, "text/plain")}, headers=headers)
    assert created.status_code == 201, created.text
    assert created.headers["access-control-allow-origin"] == FRONT
    assert "Location" in created.headers["access-control-expose-headers"]
    doc_id = created.json()["id"]

    other = {"Origin": "https://docs.example", "X-API-Key": KEY}
    download = client.get(f"/docs/{doc_id}/download", headers=other)
    assert download.status_code == 200
    assert download.content == TEXT
    assert download.headers["access-control-allow-origin"] == "https://docs.example"
    exposed = download.headers["access-control-expose-headers"]
    assert "Content-Disposition" in exposed

    text = client.get(f"/docs/{doc_id}/text", headers=headers)
    assert "跨來源測試" in text.json()["text"]
    assert "X-Text-Total" in text.headers["access-control-expose-headers"]
    deleted = client.delete(f"/docs/{doc_id}", headers=headers)
    assert deleted.status_code == 204
    assert deleted.headers["access-control-allow-origin"] == FRONT


def test_rate_limited_response_is_readable(make_client: Factory, clock: Clock) -> None:
    limiter = RateLimiter(1.0, 1, clock=clock)
    client = make_client(cors_origins=(FRONT,), limiter=limiter)
    assert client.get("/formats", headers={"Origin": FRONT}).status_code == 200
    limited = client.get("/formats", headers={"Origin": FRONT})
    assert limited.status_code == 429
    assert limited.headers["access-control-allow-origin"] == FRONT
    assert "Retry-After" in limited.headers["access-control-expose-headers"]
    assert "X-RateLimit-Limit" in limited.headers["access-control-expose-headers"]
    assert limited.headers["retry-after"] == "1"
    # Preflights are answered before rate limiting and do not consume tokens.
    assert _preflight(client).status_code == 200  # type: ignore[attr-defined]


def test_public_endpoints_carry_cors_headers(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), cors_origins=(FRONT,))
    for path in ("/health", "/openapi.json"):
        response = client.get(path, headers={"Origin": FRONT})
        assert response.status_code == 200, path
        assert response.headers["access-control-allow-origin"] == FRONT
