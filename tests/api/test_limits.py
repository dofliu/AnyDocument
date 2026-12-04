"""API tests for T104b: storage quota (507), session limit (429) and rate limiting (429)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from anydoc.server import ServerSettings, SessionStore, create_app
from anydoc.server.limits import RateLimiter
from tests.api.conftest import MAX_UPLOAD, TTL, Clock
from tests.fixtures.generate import make_pdf

TEXT = "第一行：哈囉\nsecond line\n".encode()


def _upload(client: TestClient, data: bytes = TEXT, name: str = "a.txt") -> object:
    return client.post("/docs", files={"file": (name, data, "application/octet-stream")})


def _error_code(response: object) -> str:
    body = response.json()  # type: ignore[attr-defined]
    assert set(body) == {"error"}
    assert body["error"]["message"]
    code: str = body["error"]["code"]
    return code


def _settings(**kwargs: object) -> ServerSettings:
    return ServerSettings(
        max_upload_bytes=MAX_UPLOAD,
        session_ttl=TTL,
        cleanup_interval=0,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.fixture
def make_client(tmp_path: Path, clock: Clock) -> Iterator[object]:
    clients: list[TestClient] = []

    def factory(
        *,
        settings: ServerSettings | None = None,
        limiter: RateLimiter | None = None,
        **store_kwargs: int,
    ) -> TestClient:
        store = SessionStore(
            tmp_path / f"s{len(clients)}",
            ttl=TTL,
            max_bytes=MAX_UPLOAD,
            clock=clock,
            **store_kwargs,
        )
        client = TestClient(create_app(settings or _settings(), store=store, rate_limiter=limiter))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


# -- storage quota ----------------------------------------------------------------------


def test_upload_beyond_storage_quota_is_507(make_client) -> None:  # type: ignore[no-untyped-def]
    client = make_client(max_storage_bytes=4096)
    assert _upload(client, b"a" * 2000).status_code == 201
    refused = _upload(client, b"b" * 3000)
    assert refused.status_code == 507
    assert _error_code(refused) == "insufficient_storage"
    assert len(client.get("/docs").json()) == 1
    assert _upload(client, b"c" * 500).status_code == 201  # what fits is still accepted


def test_storage_freed_by_delete(make_client) -> None:  # type: ignore[no-untyped-def]
    client = make_client(max_storage_bytes=4096)
    doc_id = _upload(client, b"a" * 3000).json()["id"]
    assert _upload(client, b"b" * 3000).status_code == 507
    assert client.delete(f"/docs/{doc_id}").status_code == 204
    assert _upload(client, b"b" * 3000).status_code == 201


def test_convert_to_session_respects_quota(make_client) -> None:  # type: ignore[no-untyped-def]
    client = make_client(max_storage_bytes=2048)
    rows = "".join(f"{n},value {n}\n" for n in range(100)).encode()
    doc_id = _upload(client, b"id,name\n" + rows, "a.csv").json()["id"]
    refused = client.post(f"/docs/{doc_id}/convert", params={"to": "json"})
    assert refused.status_code == 507
    assert _error_code(refused) == "insufficient_storage"


def test_edit_refused_when_snapshot_does_not_fit(make_client) -> None:  # type: ignore[no-untyped-def]
    data = make_pdf()
    client = make_client(max_storage_bytes=len(data) + 1024)
    doc_id = _upload(client, data, "in.pdf").json()["id"]
    body = {"operations": [{"op": "rotate_pages", "params": {"angle": 90}}]}
    refused = client.post(f"/docs/{doc_id}/edit", json=body)
    assert refused.status_code == 507
    assert _error_code(refused) == "insufficient_storage"
    assert client.get(f"/docs/{doc_id}/history").json()["version"] == 0

    roomy = make_client(max_storage_bytes=10 * len(data) + 4096)
    other = _upload(roomy, data, "in.pdf").json()["id"]
    assert roomy.post(f"/docs/{other}/edit", json=body).status_code == 200


# -- session limit ----------------------------------------------------------------------


def test_session_limit_is_429_with_retry_after(make_client, clock: Clock) -> None:  # type: ignore[no-untyped-def]
    client = make_client(max_sessions=2)
    assert _upload(client).status_code == 201
    clock.now += 40
    assert _upload(client).status_code == 201
    refused = _upload(client)
    assert refused.status_code == 429
    assert _error_code(refused) == "too_many_sessions"
    assert refused.headers["Retry-After"] == "60"
    clock.now += TTL - 40 + 1  # the first session expires
    assert _upload(client).status_code == 201


def test_session_limit_from_settings(tmp_path: Path) -> None:
    settings = _settings(storage_dir=tmp_path / "s", max_sessions=1, max_storage_bytes=10_000)
    app = create_app(settings)
    store: SessionStore = app.state.store
    assert (store.max_sessions, store.max_storage_bytes) == (1, 10_000)
    with TestClient(app) as client:
        assert _upload(client).status_code == 201
        assert _upload(client).status_code == 429
        assert _upload(client, b"x" * 20_000).status_code == 429  # session check comes first


# -- rate limiting ----------------------------------------------------------------------


def test_rate_limit_refuses_with_retry_after(make_client) -> None:  # type: ignore[no-untyped-def]
    clock = Clock(0.0)
    limiter = RateLimiter(0.5, 3, clock=clock)
    client = make_client(limiter=limiter)
    assert [client.get("/formats").status_code for _ in range(3)] == [200, 200, 200]
    refused = client.get("/docs")
    assert refused.status_code == 429
    assert _error_code(refused) == "rate_limited"
    assert refused.headers["Retry-After"] == "2"
    assert refused.headers["X-RateLimit-Limit"] == "3"
    assert refused.headers["X-RateLimit-Remaining"] == "0"
    clock.now += 2
    assert client.get("/docs").status_code == 200


def test_rate_limited_upload_is_not_stored(make_client) -> None:  # type: ignore[no-untyped-def]
    limiter = RateLimiter(0.001, 1, clock=Clock())
    client = make_client(limiter=limiter)
    assert _upload(client).status_code == 201
    assert _upload(client).status_code == 429
    store: SessionStore = client.app.state.store  # type: ignore[attr-defined]
    assert len(store) == 1


def test_health_is_never_rate_limited(make_client) -> None:  # type: ignore[no-untyped-def]
    limiter = RateLimiter(0.001, 1, clock=Clock())
    client = make_client(limiter=limiter)
    assert client.get("/formats").status_code == 200
    assert client.get("/formats").status_code == 429
    assert all(client.get("/health").status_code == 200 for _ in range(5))


def test_rate_limit_is_per_client(make_client) -> None:  # type: ignore[no-untyped-def]
    limiter = RateLimiter(0.001, 1, clock=Clock())
    client = make_client(limiter=limiter)
    assert client.get("/formats").status_code == 200
    assert client.get("/formats").status_code == 429
    other = TestClient(client.app, client=("192.0.2.7", 50000))
    assert other.get("/formats").status_code == 200
    # Proxy headers are not trusted: spoofing X-Forwarded-For does not reset the bucket.
    spoofed = client.get("/formats", headers={"X-Forwarded-For": "198.51.100.1"})
    assert spoofed.status_code == 429


def test_rate_limit_from_settings(tmp_path: Path) -> None:
    settings = _settings(storage_dir=tmp_path / "s", rate_limit=60, rate_burst=2)
    app = create_app(settings)
    limiter: RateLimiter = app.state.rate_limiter
    assert (limiter.rate, limiter.burst) == (1.0, 2)
    with TestClient(app) as client:
        statuses = [client.get("/formats").status_code for _ in range(3)]
        assert statuses == [200, 200, 429]
        health = client.get("/health").json()
        assert health["rate_limit_per_minute"] == 60.0
        assert health["rate_limit_burst"] == 2


def test_rate_limit_disabled(tmp_path: Path) -> None:
    app = create_app(_settings(storage_dir=tmp_path / "s", rate_limit=0))
    assert app.state.rate_limiter is None
    with TestClient(app) as client:
        assert all(client.get("/formats").status_code == 200 for _ in range(200))
        health = client.get("/health").json()
        assert (health["rate_limit_per_minute"], health["rate_limit_burst"]) == (0.0, 0)


# -- health and OpenAPI -----------------------------------------------------------------


def test_health_reports_usage_and_limits(make_client) -> None:  # type: ignore[no-untyped-def]
    client = make_client(max_storage_bytes=1_000_000, max_sessions=5)
    health = client.get("/health").json()
    assert (health["documents"], health["storage_bytes"]) == (0, 0)
    assert (health["max_storage_bytes"], health["max_documents"]) == (1_000_000, 5)
    _upload(client, b"x" * 5000)
    health = client.get("/health").json()
    assert health["documents"] == 1
    assert 5000 < health["storage_bytes"] < 6000  # file plus its meta.json


def test_openapi_documents_limit_errors(make_client) -> None:  # type: ignore[no-untyped-def]
    client = make_client()
    paths = client.get("/openapi.json").json()["paths"]
    assert {"429", "507"} <= set(paths["/docs"]["post"]["responses"])
    assert {"429", "507"} <= set(paths["/docs/{doc_id}/convert"]["post"]["responses"])
    assert "507" in paths["/docs/{doc_id}/edit"]["post"]["responses"]
    health = paths["/health"]["get"]["responses"]["200"]["content"]["application/json"]
    assert health["schema"]["$ref"].endswith("HealthResponse")
