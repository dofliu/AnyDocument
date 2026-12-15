"""API tests for T108: rate limiting by forwarded client address behind trusted proxies."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from anydoc.server import ServerSettings, SessionStore, create_app
from anydoc.server.limits import RateLimiter
from tests.api.conftest import MAX_UPLOAD, TTL, Clock

PROXY = ("10.0.0.2", 40000)


@pytest.fixture
def make_client(tmp_path: Path, clock: Clock) -> Iterator[object]:
    clients: list[TestClient] = []

    def factory(
        *, peer: tuple[str, int] = PROXY, trusted: tuple[str, ...] = ("10.0.0.0/8",)
    ) -> TestClient:
        settings = ServerSettings(
            max_upload_bytes=MAX_UPLOAD,
            session_ttl=TTL,
            cleanup_interval=0,
            trusted_proxies=trusted,
        )
        store = SessionStore(tmp_path / f"s{len(clients)}", ttl=TTL, max_bytes=MAX_UPLOAD)
        limiter = RateLimiter(1.0, 2, clock=clock)
        app = create_app(settings, store=store, rate_limiter=limiter)

        @app.get("/_whoami")
        def whoami(request: Request) -> dict[str, object]:
            assert request.client is not None
            return {"host": request.client.host, "peer": request.scope.get("anydoc.peer")}

        client = TestClient(app, client=peer)
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)
        client.app.state.store.close()  # type: ignore[attr-defined]


def _get(client: TestClient, forwarded_for: str | None = None, **headers: str) -> int:
    if forwarded_for is not None:
        headers["X-Forwarded-For"] = forwarded_for
    return client.get("/formats", headers=headers).status_code


def test_app_state_exposes_proxies(make_client: object) -> None:
    client = make_client()  # type: ignore[operator]
    proxies = client.app.state.trusted_proxies
    assert proxies is not None and proxies.is_trusted("10.1.1.1")


def test_no_trusted_proxies_by_default(store: SessionStore) -> None:
    settings = ServerSettings(max_upload_bytes=MAX_UPLOAD, session_ttl=TTL, cleanup_interval=0)
    app = create_app(settings, store=store)
    assert app.state.trusted_proxies is None


def test_request_sees_forwarded_client(make_client: object) -> None:
    client = make_client()  # type: ignore[operator]
    body = client.get("/_whoami", headers={"X-Forwarded-For": "198.51.100.7"}).json()
    assert body == {"host": "198.51.100.7", "peer": list(PROXY)}
    body = client.get("/_whoami", headers={"Forwarded": 'for="[2001:db8::7]:1"'}).json()
    assert body["host"] == "2001:db8::7"
    assert client.get("/_whoami").json() == {"host": "10.0.0.2", "peer": None}


def test_forwarded_clients_get_separate_buckets(make_client: object) -> None:
    client = make_client()  # type: ignore[operator]
    # Burst of 2 per client: a third request of the same client is refused ...
    assert [_get(client, "198.51.100.1") for _ in range(3)] == [200, 200, 429]
    # ... while other clients behind the same proxy are not affected.
    assert _get(client, "198.51.100.2") == 200
    assert _get(client, "198.51.100.3, 10.0.0.9") == 200
    assert _get(client, forwarded="for=198.51.100.4") == 200


def test_spoofed_prefix_does_not_escape_limit(make_client: object) -> None:
    client = make_client()  # type: ignore[operator]
    assert _get(client, "6.6.6.1, 198.51.100.1") == 200
    assert _get(client, "6.6.6.2, 198.51.100.1") == 200
    assert _get(client, "6.6.6.3, 198.51.100.1") == 429


def test_untrusted_peer_headers_ignored(make_client: object) -> None:
    client = make_client(peer=("192.168.5.5", 1234))  # type: ignore[operator]
    # All requests count against the peer, whatever address the headers claim.
    statuses = [_get(client, f"198.51.100.{n}") for n in range(3)]
    assert statuses == [200, 200, 429]
    assert client.get("/_whoami", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 429


def test_trusted_proxy_without_header_shares_bucket(make_client: object) -> None:
    client = make_client()  # type: ignore[operator]
    assert [_get(client) for _ in range(3)] == [200, 200, 429]
    assert _get(client, "198.51.100.1") == 200


def test_health_stays_unlimited_behind_proxy(make_client: object) -> None:
    client = make_client()  # type: ignore[operator]
    for _ in range(5):
        assert client.get("/health", headers={"X-Forwarded-For": "198.51.100.1"}).status_code == 200
