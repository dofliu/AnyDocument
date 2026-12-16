"""Unit tests for CORS configuration (T109)."""

from __future__ import annotations

import pytest

from anydoc.server import ServerSettings
from anydoc.server.cors import (
    ALLOWED_HEADERS,
    ALLOWED_METHODS,
    EXPOSED_HEADERS,
    cors_middleware_options,
    normalize_origin,
    parse_cors_origins,
)
from anydoc.server.settings import DEFAULT_CORS_MAX_AGE, MAX_CORS_MAX_AGE


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("http://localhost:5173", "http://localhost:5173"),
        ("  HTTP://LocalHost:5173/ ", "http://localhost:5173"),
        ("https://app.example.com:443", "https://app.example.com"),
        ("http://app.example.com:80/", "http://app.example.com"),
        ("http://app.example.com:443", "http://app.example.com:443"),
        ("https://[::1]:8443", "https://[::1]:8443"),
        ("http://[FD00::AB]", "http://[fd00::ab]"),
        ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),
        ("*", "*"),
    ],
)
def test_normalize_origin(spec: str, expected: str) -> None:
    assert normalize_origin(spec) == expected


@pytest.mark.parametrize(
    "spec",
    [
        "",
        "null",
        "localhost:5173",
        "ftp://files.example",
        "file:///tmp/index.html",
        "https://app.example/path",
        "https://app.example/?x=1",
        "https://app.example?",
        "https://app.example#top",
        "https://user:pw@app.example",
        "https://user@app.example",
        "https://",
        "https://app.example:99999",
        "https://app.example:port",
        "https://app .example",
        "*.example.com",
        "https://*.example.com/x",
        "https://*.example.com",
    ],
)
def test_normalize_origin_rejects(spec: str) -> None:
    with pytest.raises(ValueError, match="origin"):
        normalize_origin(spec)


def test_parse_cors_origins_normalizes_and_deduplicates() -> None:
    raw = (
        "http://localhost:5173, https://App.Example  https://app.example:443/,http://localhost:5173"
    )
    assert parse_cors_origins(raw) == ("http://localhost:5173", "https://app.example")
    assert parse_cors_origins(["https://a.example", " ", "https://b.example/"]) == (
        "https://a.example",
        "https://b.example",
    )
    assert parse_cors_origins("") == ()
    assert parse_cors_origins(" , ") == ()
    assert parse_cors_origins("* *") == ("*",)


def test_parse_cors_origins_rejects_wildcard_mix_and_invalid() -> None:
    with pytest.raises(ValueError, match="cannot be combined"):
        parse_cors_origins("*, https://app.example")
    with pytest.raises(ValueError, match="'nope'"):
        parse_cors_origins("https://app.example nope")


def test_middleware_options() -> None:
    options = cors_middleware_options(("https://app.example",), 120)
    assert options["allow_origins"] == ["https://app.example"]
    assert options["allow_credentials"] is False
    assert options["max_age"] == 120
    assert "Authorization" in options["allow_headers"]
    assert "X-API-Key" in options["allow_headers"]
    assert options["allow_methods"] == list(ALLOWED_METHODS)
    assert options["expose_headers"] == list(EXPOSED_HEADERS)
    assert set(ALLOWED_HEADERS) >= {"Authorization", "X-API-Key", "If-None-Match"}
    assert {"Retry-After", "WWW-Authenticate", "ETag", "X-Conversion-Archive"} <= set(
        EXPOSED_HEADERS
    )


def test_settings_defaults_disable_cors() -> None:
    settings = ServerSettings()
    assert settings.cors_origins == ()
    assert settings.cors_enabled is False
    assert settings.cors_max_age == DEFAULT_CORS_MAX_AGE == 600


def test_settings_normalize_origins() -> None:
    settings = ServerSettings(cors_origins=("HTTPS://App.Example/", "https://app.example"))
    assert settings.cors_origins == ("https://app.example",)
    assert settings.cors_enabled is True
    assert settings == ServerSettings(cors_origins=("https://app.example",))


@pytest.mark.parametrize("max_age", [-1, MAX_CORS_MAX_AGE + 1])
def test_settings_reject_invalid(max_age: int) -> None:
    with pytest.raises(ValueError, match="cors_max_age"):
        ServerSettings(cors_max_age=max_age)
    with pytest.raises(ValueError, match="origin"):
        ServerSettings(cors_origins=("app.example",))


def test_settings_from_env() -> None:
    settings = ServerSettings.from_env(
        {
            "ANYDOC_CORS_ORIGINS": "http://localhost:5173,https://docs.example",
            "ANYDOC_CORS_MAX_AGE": "3600",
        }
    )
    assert settings.cors_origins == ("http://localhost:5173", "https://docs.example")
    assert settings.cors_max_age == 3600
    blank = ServerSettings.from_env({"ANYDOC_CORS_ORIGINS": " ", "ANYDOC_CORS_MAX_AGE": ""})
    assert (blank.cors_origins, blank.cors_max_age) == ((), DEFAULT_CORS_MAX_AGE)
    assert ServerSettings.from_env({"ANYDOC_CORS_MAX_AGE": "0"}).cors_max_age == 0


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ANYDOC_CORS_ORIGINS", "localhost:5173"),
        ("ANYDOC_CORS_ORIGINS", "*,https://a.example"),
        ("ANYDOC_CORS_MAX_AGE", "soon"),
        ("ANYDOC_CORS_MAX_AGE", "1.5"),
        ("ANYDOC_CORS_MAX_AGE", "-1"),
        ("ANYDOC_CORS_MAX_AGE", "86401"),
    ],
)
def test_settings_from_env_invalid(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        ServerSettings.from_env({name: value})
