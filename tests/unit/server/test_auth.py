"""Unit tests for the optional API key authentication (T104c)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from anydoc.server.auth import (
    MIN_KEY_LENGTH,
    ApiKeyAuthenticator,
    ApiKeyMiddleware,
    is_loopback_host,
    parse_api_keys,
)
from anydoc.server.settings import ServerSettings

KEY_A = "alpha-key-0123456789"
KEY_B = "bravo_KEY.~+/=abcdef"


# --- parse_api_keys ---


def test_parse_api_keys_commas_whitespace_duplicates() -> None:
    raw = f" {KEY_A}, ,{KEY_B}\n{KEY_A}\t"
    assert parse_api_keys(raw) == (KEY_A, KEY_B)


def test_parse_api_keys_blank() -> None:
    assert parse_api_keys("") == ()
    assert parse_api_keys(" , ,") == ()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("x" * (MIN_KEY_LENGTH - 1), "at least 16"),
        ("x" * 513, "at most 512"),
        ("abcdefghijklmnopé", "may only contain"),
        ('abcdefghijklmnop"q', "may only contain"),
        ("abcdefghijklmnop;q", "may only contain"),
    ],
)
def test_parse_api_keys_invalid(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_api_keys(raw)


def test_minimum_length_accepted() -> None:
    assert parse_api_keys("x" * MIN_KEY_LENGTH) == ("x" * MIN_KEY_LENGTH,)


# --- ApiKeyAuthenticator ---


def test_authenticator_requires_keys() -> None:
    with pytest.raises(ValueError, match="at least one"):
        ApiKeyAuthenticator([])
    with pytest.raises(ValueError, match="at least 16"):
        ApiKeyAuthenticator(["short"])


def test_verify_matches_any_key() -> None:
    auth = ApiKeyAuthenticator([KEY_A, KEY_B, KEY_A])
    assert len(auth) == 2
    assert auth.verify(KEY_A)
    assert auth.verify(KEY_B.encode())
    for wrong in (None, "", b"", KEY_A[:-1], KEY_A + "x", KEY_A.upper(), " " + KEY_A):
        assert not auth.verify(wrong)


def test_verify_does_not_keep_plain_keys() -> None:
    auth = ApiKeyAuthenticator([KEY_A])
    state = repr(vars(auth))
    assert KEY_A not in state
    assert KEY_A.encode() not in b"".join(auth._digests)


def test_verify_compares_every_key(monkeypatch: pytest.MonkeyPatch) -> None:
    import anydoc.server.auth as module

    calls: list[bytes] = []
    real = module.hmac.compare_digest

    def counting(a: bytes, b: bytes) -> bool:
        calls.append(b)
        return real(a, b)

    monkeypatch.setattr(module.hmac, "compare_digest", counting)
    auth = ApiKeyAuthenticator([KEY_A, KEY_B, "c" * 20])
    assert auth.verify(KEY_A)  # matches the first key ...
    assert len(calls) == 3  # ... yet every key is compared (no early exit)
    calls.clear()
    assert not auth.verify("nope-nope-nope-nope")
    assert len(calls) == 3


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([(b"authorization", b"Bearer abc")], [b"abc"]),
        ([(b"Authorization", b"bearer   abc  ")], [b"abc"]),
        ([(b"authorization", b"BEARER abc")], [b"abc"]),
        ([(b"authorization", b"Basic YWJjOmRlZg==")], []),
        ([(b"authorization", b"Bearer ")], []),
        ([(b"authorization", b"Bearer")], []),
        ([(b"x-api-key", b" abc ")], [b"abc"]),
        ([(b"X-API-Key", b"")], []),
        ([(b"x-api-key", b"a"), (b"authorization", b"Bearer b")], [b"a", b"b"]),
        ([(b"cookie", b"key=abc")], []),
    ],
)
def test_credentials(headers: list[tuple[bytes, bytes]], expected: list[bytes]) -> None:
    assert ApiKeyAuthenticator.credentials(headers) == expected


def test_authenticate_any_valid_credential() -> None:
    auth = ApiKeyAuthenticator([KEY_A])
    assert auth.authenticate([(b"x-api-key", KEY_A.encode())])
    assert auth.authenticate([(b"authorization", b"Bearer " + KEY_A.encode())])
    assert auth.authenticate(
        [(b"x-api-key", b"wrong-wrong-wrong-1"), (b"authorization", b"Bearer " + KEY_A.encode())]
    )
    assert not auth.authenticate([])
    assert not auth.authenticate([(b"x-api-key", b"wrong-wrong-wrong-1")])


# --- ApiKeyMiddleware (raw ASGI) ---


class _Recorder:
    def __init__(self) -> None:
        self.called = 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.called += 1


def _run(middleware: ApiKeyMiddleware, scope: dict[str, Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    return sent


def test_middleware_passes_lifespan_and_public_paths() -> None:
    inner = _Recorder()
    mw = ApiKeyMiddleware(inner, authenticator=ApiKeyAuthenticator([KEY_A]), public=["/health"])
    assert _run(mw, {"type": "lifespan"}) == []
    assert _run(mw, {"type": "http", "path": "/health", "headers": []}) == []
    assert inner.called == 2


def test_middleware_refuses_websocket_without_key() -> None:
    inner = _Recorder()
    mw = ApiKeyMiddleware(inner, authenticator=ApiKeyAuthenticator([KEY_A]))
    sent = _run(mw, {"type": "websocket", "path": "/ws", "headers": []})
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert inner.called == 0
    _run(mw, {"type": "websocket", "path": "/ws", "headers": [(b"x-api-key", KEY_A.encode())]})
    assert inner.called == 1


def test_middleware_401_envelope() -> None:
    inner = _Recorder()
    mw = ApiKeyMiddleware(inner, authenticator=ApiKeyAuthenticator([KEY_A]))
    start, body = _run(mw, {"type": "http", "path": "/docs", "headers": []})
    assert start["status"] == 401
    headers = dict(start["headers"])
    assert headers[b"www-authenticate"] == b'Bearer realm="anydoc"'
    payload = json.loads(body["body"])
    assert payload["error"]["code"] == "unauthorized"
    assert payload["error"]["message"].startswith("Missing API key")
    assert int(headers[b"content-length"]) == len(body["body"])

    start, body = _run(
        mw, {"type": "http", "path": "/docs", "headers": [(b"x-api-key", b"wrong-key-wrong-key")]}
    )
    assert b'error="invalid_token"' in dict(start["headers"])[b"www-authenticate"]
    assert json.loads(body["body"])["error"]["message"].startswith("Invalid API key")
    assert b"wrong-key" not in body["body"]  # the presented key is never echoed
    assert inner.called == 0


# --- is_loopback_host ---


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("127.10.0.1", True),
        ("::1", True),
        ("[::1]", True),
        ("localhost", True),
        ("LOCALHOST", True),
        ("app.localhost", True),
        ("0.0.0.0", False),
        ("::", False),
        ("10.0.0.5", False),
        ("192.168.1.1", False),
        ("example.com", False),
        ("localhost.example.com", False),
        ("", False),
    ],
)
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected


# --- ServerSettings ---


def test_settings_auth_defaults() -> None:
    settings = ServerSettings()
    assert settings.api_keys == ()
    assert not settings.auth_enabled
    assert settings.authenticator() is None
    assert settings.public_health and settings.public_docs


def test_settings_with_keys() -> None:
    settings = ServerSettings(api_keys=(KEY_A,))
    assert settings.auth_enabled
    auth = settings.authenticator()
    assert auth is not None and auth.verify(KEY_A)


def test_settings_reject_invalid_key() -> None:
    with pytest.raises(ValueError, match="at least 16"):
        ServerSettings(api_keys=("short",))


def test_settings_repr_hides_keys() -> None:
    settings = ServerSettings(api_keys=(KEY_A, KEY_B))
    text = repr(settings)
    assert KEY_A not in text and KEY_B not in text
    assert "api_keys=<2 keys>" in text
    assert "rate_limit=600.0" in text


def test_from_env_auth() -> None:
    settings = ServerSettings.from_env(
        {
            "ANYDOC_API_KEYS": f"{KEY_A},{KEY_B}",
            "ANYDOC_PUBLIC_HEALTH": "false",
            "ANYDOC_PUBLIC_DOCS": "0",
        }
    )
    assert settings.api_keys == (KEY_A, KEY_B)
    assert not settings.public_health
    assert not settings.public_docs


def test_from_env_auth_defaults() -> None:
    settings = ServerSettings.from_env({"ANYDOC_API_KEYS": "  ", "ANYDOC_PUBLIC_DOCS": "yes"})
    assert settings.api_keys == ()
    assert settings.public_health and settings.public_docs


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"ANYDOC_API_KEYS": "short"}, "ANYDOC_API_KEYS: API keys must be at least 16"),
        ({"ANYDOC_PUBLIC_HEALTH": "maybe"}, "ANYDOC_PUBLIC_HEALTH must be true or false"),
        ({"ANYDOC_PUBLIC_DOCS": "2"}, "ANYDOC_PUBLIC_DOCS must be true or false"),
    ],
)
def test_from_env_auth_invalid(env: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        ServerSettings.from_env(env)


def test_from_env_invalid_key_not_echoed() -> None:
    with pytest.raises(ValueError) as info:
        ServerSettings.from_env({"ANYDOC_API_KEYS": f"{KEY_A},s3cr3t;value-xyz"})
    assert "s3cr3t" not in str(info.value)
    assert KEY_A not in str(info.value)
