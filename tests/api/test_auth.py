"""API tests for T104c: optional API key authentication."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from anydoc.server import ServerSettings, SessionStore, create_app
from anydoc.server.auth import ApiKeyAuthenticator
from anydoc.server.limits import RateLimiter
from tests.api.conftest import MAX_UPLOAD, TTL, Clock

KEY = "test-api-key-0123456789"
OTHER = "second.key~ABCDEFGHIJ"
TEXT = "驗證測試\nauth line\n".encode()

Factory = Callable[..., TestClient]


def _settings(**kwargs: object) -> ServerSettings:
    return ServerSettings(
        max_upload_bytes=MAX_UPLOAD,
        session_ttl=TTL,
        cleanup_interval=0,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.fixture
def make_client(tmp_path: Path, clock: Clock) -> Iterator[Factory]:
    clients: list[TestClient] = []

    def factory(
        *,
        limiter: RateLimiter | None = None,
        authenticator: ApiKeyAuthenticator | None = None,
        **settings: object,
    ) -> TestClient:
        store = SessionStore(
            tmp_path / f"s{len(clients)}", ttl=TTL, max_bytes=MAX_UPLOAD, clock=clock
        )
        client = TestClient(
            create_app(
                _settings(**settings),
                store=store,
                rate_limiter=limiter,
                authenticator=authenticator,
            )
        )
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def _bearer(key: str = KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _assert_401(response: object, *, invalid: bool) -> None:
    assert response.status_code == 401  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert body["error"]["code"] == "unauthorized"
    challenge = response.headers["www-authenticate"]  # type: ignore[attr-defined]
    assert challenge.startswith("Bearer")
    assert ('error="invalid_token"' in challenge) is invalid


def test_without_keys_everything_open(make_client: Factory) -> None:
    client = make_client()
    assert client.app.state.authenticator is None  # type: ignore[attr-defined]
    assert client.get("/formats").status_code == 200
    health = client.get("/health").json()
    assert health["auth_required"] is False
    schema = client.get("/openapi.json").json()
    assert "security" not in schema
    assert "securitySchemes" not in schema.get("components", {})


def test_missing_key_refused(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,))
    for method, path in (
        ("GET", "/formats"),
        ("GET", "/docs"),
        ("GET", "/docs/abc"),
        ("DELETE", "/docs/abc"),
        ("POST", "/docs/abc/edit"),
        ("GET", "/nonexistent"),
    ):
        _assert_401(client.request(method, path), invalid=False)


def test_invalid_key_refused(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,))
    for headers in (
        _bearer("wrong-key-0123456789"),
        _bearer(KEY + "x"),
        _bearer(KEY.upper()),
        {"X-API-Key": KEY[:-1]},
        {"Authorization": f"Basic {KEY}"},
    ):
        response = client.get("/formats", headers=headers)
        _assert_401(response, invalid="Basic" not in headers.get("Authorization", ""))
        assert KEY not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": f"Bearer {KEY}"},
        {"authorization": f"bearer {KEY}"},
        {"X-API-Key": KEY},
        {"x-api-key": OTHER},
        {"Authorization": f"Bearer {OTHER}"},
    ],
)
def test_valid_key_accepted(make_client: Factory, headers: dict[str, str]) -> None:
    client = make_client(api_keys=(KEY, OTHER))
    assert client.get("/formats", headers=headers).status_code == 200


def test_document_workflow_with_key(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,))
    files = {"file": ("a.txt", TEXT, "text/plain")}
    _assert_401(client.post("/docs", files=files), invalid=False)
    assert client.get("/health").json()["documents"] == 0  # refused upload stored nothing

    created = client.post("/docs", files=files, headers=_bearer())
    assert created.status_code == 201, created.text
    doc_id = created.json()["id"]
    _assert_401(client.get(f"/docs/{doc_id}/download"), invalid=False)
    _assert_401(client.get(f"/docs/{doc_id}/text"), invalid=False)
    _assert_401(client.delete(f"/docs/{doc_id}"), invalid=False)

    download = client.get(f"/docs/{doc_id}/download", headers={"X-API-Key": KEY})
    assert download.status_code == 200
    assert download.content == TEXT
    text = client.get(f"/docs/{doc_id}/text", headers=_bearer()).json()
    assert "驗證測試" in text["text"]
    assert client.delete(f"/docs/{doc_id}", headers=_bearer()).status_code == 204
    assert client.get(f"/docs/{doc_id}", headers=_bearer()).status_code == 404


def test_health_and_docs_public_by_default(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,))
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["auth_required"] is True
    for path in ("/openapi.json", "/api/docs", "/api/redoc"):
        assert client.get(path).status_code == 200, path


def test_health_and_docs_private(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), public_health=False, public_docs=False)
    for path in ("/health", "/openapi.json", "/api/docs", "/api/redoc"):
        _assert_401(client.get(path), invalid=False)
        assert client.get(path, headers=_bearer()).status_code == 200, path


def test_openapi_declares_security(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,))
    schema = client.get("/openapi.json").json()
    schemes = schema["components"]["securitySchemes"]
    assert schemes["bearerAuth"] == {
        "type": "http",
        "scheme": "bearer",
        "description": "API key as bearer token",
    }
    assert schemes["apiKeyHeader"] == {"type": "apiKey", "in": "header", "name": "X-API-Key"}
    assert schema["security"] == [{"bearerAuth": []}, {"apiKeyHeader": []}]
    assert schema["paths"]["/health"]["get"]["security"] == []
    assert "security" not in schema["paths"]["/formats"]["get"]
    assert schema["paths"]["/docs"]["post"]["responses"]  # the usual paths are still there
    assert client.get("/openapi.json").json() == schema  # cached


def test_openapi_private_health_keeps_global_security(make_client: Factory) -> None:
    client = make_client(api_keys=(KEY,), public_health=False)
    schema = client.get("/openapi.json").json()
    assert "security" not in schema["paths"]["/health"]["get"]


def test_injected_authenticator(make_client: Factory) -> None:
    client = make_client(authenticator=ApiKeyAuthenticator([OTHER]))
    _assert_401(client.get("/formats"), invalid=False)
    assert client.get("/formats", headers=_bearer(OTHER)).status_code == 200
    assert client.get("/health").json()["auth_required"] is True


def test_rate_limit_applies_before_authentication(make_client: Factory, clock: Clock) -> None:
    limiter = RateLimiter(1.0, 2, clock=clock)
    client = make_client(api_keys=(KEY,), limiter=limiter)
    # Wrong keys consume the client's tokens: brute forcing keys is throttled.
    _assert_401(client.get("/formats", headers=_bearer("guess-guess-guess-1")), invalid=True)
    _assert_401(client.get("/formats", headers=_bearer("guess-guess-guess-2")), invalid=True)
    refused = client.get("/formats", headers=_bearer())
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    clock.now += 1.0
    assert client.get("/formats", headers=_bearer()).status_code == 200


def test_settings_from_env_enable_auth(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANYDOC_API_KEYS", f"{KEY}, {OTHER}")
    monkeypatch.setenv("ANYDOC_PUBLIC_HEALTH", "false")
    monkeypatch.setenv("ANYDOC_STORAGE_DIR", str(tmp_path / "env"))
    with TestClient(create_app()) as client:
        _assert_401(client.get("/health"), invalid=False)
        assert client.get("/health", headers={"X-API-Key": OTHER}).status_code == 200
        assert client.get("/openapi.json").status_code == 200
