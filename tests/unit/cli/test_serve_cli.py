"""Tests for ``anydoc serve`` (T100); uvicorn is replaced so no socket is opened."""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from anydoc.cli import app

runner = CliRunner()


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    import uvicorn

    calls: list[dict[str, Any]] = []

    def fake_run(application: Any, **kwargs: Any) -> None:
        calls.append({"app": application, **kwargs})

    monkeypatch.setattr(uvicorn, "run", fake_run)
    for name in (
        "ANYDOC_STORAGE_DIR",
        "ANYDOC_MAX_UPLOAD_MB",
        "ANYDOC_SESSION_TTL",
        "ANYDOC_API_KEYS",
        "ANYDOC_PUBLIC_HEALTH",
        "ANYDOC_PUBLIC_DOCS",
        "ANYDOC_TRUSTED_PROXIES",
        "ANYDOC_CORS_ORIGINS",
        "ANYDOC_CORS_MAX_AGE",
    ):
        monkeypatch.delenv(name, raising=False)
    return calls


def test_serve_defaults(served: list[dict[str, Any]]) -> None:
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.output
    (call,) = served
    assert call["host"] == "127.0.0.1"
    assert call["port"] == 8000
    settings = call["app"].state.settings
    assert settings.max_upload_bytes == 200 * 1024 * 1024
    assert settings.session_ttl == 3600
    call["app"].state.store.close()


def test_serve_options(served: list[dict[str, Any]], tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "serve",
            "--host",
            "0.0.0.0",
            "-p",
            "9001",
            "--storage-dir",
            str(tmp_path / "s"),
            "--max-upload-mb",
            "0.5",
            "--session-ttl",
            "30",
            # T104c: a non-loopback interface without API keys must be opted into.
            "--allow-unauthenticated",
        ],
    )
    assert result.exit_code == 0, result.output
    (call,) = served
    assert (call["host"], call["port"]) == ("0.0.0.0", 9001)
    store = call["app"].state.store
    assert store.root == tmp_path / "s"
    assert store.max_bytes == 512 * 1024
    assert store.ttl == 30


def test_serve_reads_environment(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ANYDOC_STORAGE_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("ANYDOC_SESSION_TTL", "77")
    result = runner.invoke(app, ["serve", "--max-upload-mb", "2"])
    assert result.exit_code == 0, result.output
    store = served[0]["app"].state.store
    assert (store.root, store.ttl, store.max_bytes) == (tmp_path / "env", 77, 2 * 1024 * 1024)


@pytest.mark.parametrize(
    "args", [["--max-upload-mb", "0"], ["--session-ttl", "-5"], ["--port", "70000"]]
)
def test_serve_invalid_options(served: list[dict[str, Any]], args: list[str]) -> None:
    result = runner.invoke(app, ["serve", *args])
    assert result.exit_code != 0
    assert served == []


def test_serve_invalid_environment(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANYDOC_SESSION_TTL", "soon")
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "ANYDOC_SESSION_TTL" in result.output
    assert served == []


def test_serve_without_server_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "uvicorn":
            raise ImportError("No module named 'uvicorn'", name="uvicorn")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "anydoc[server]" in result.output
    assert "uvicorn" in result.output


# --- T104c: API keys and the loopback-only development mode ---

KEY = "k" * 16 + "-serve-test"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "example.com"])
def test_serve_refuses_public_host_without_keys(served: list[dict[str, Any]], host: str) -> None:
    result = runner.invoke(app, ["serve", "--host", host])
    assert result.exit_code == 1
    assert "ANYDOC_API_KEYS" in result.output
    assert "--allow-unauthenticated" in result.output
    assert served == []


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "localhost"])
def test_serve_loopback_without_keys(served: list[dict[str, Any]], host: str) -> None:
    result = runner.invoke(app, ["serve", "--host", host])
    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output
    assert served[0]["app"].state.authenticator is None
    served[0]["app"].state.store.close()


def test_serve_allow_unauthenticated_warns(served: list[dict[str, Any]]) -> None:
    result = runner.invoke(app, ["serve", "--host", "0.0.0.0", "--allow-unauthenticated"])
    assert result.exit_code == 0, result.output
    assert "WITHOUT authentication" in result.output
    assert served[0]["host"] == "0.0.0.0"
    served[0]["app"].state.store.close()


def test_serve_public_host_with_keys(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANYDOC_API_KEYS", KEY)
    result = runner.invoke(app, ["serve", "--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output
    application = served[0]["app"]
    assert application.state.settings.auth_enabled
    assert application.state.authenticator.verify(KEY)
    assert KEY not in result.output
    application.state.store.close()


def test_serve_rejects_short_key(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANYDOC_API_KEYS", "short")
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "ANYDOC_API_KEYS" in result.output
    assert "16" in result.output
    assert served == []


def test_serve_disables_uvicorn_proxy_headers(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """T108: only ANYDOC_TRUSTED_PROXIES decides which proxy headers are trusted."""
    monkeypatch.setenv("ANYDOC_TRUSTED_PROXIES", "172.16.0.0/12")
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.output
    (call,) = served
    assert call["proxy_headers"] is False
    assert call["app"].state.settings.trusted_proxies == ("172.16.0.0/12",)
    assert call["app"].state.trusted_proxies is not None
    call["app"].state.store.close()


def test_serve_invalid_trusted_proxies(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANYDOC_TRUSTED_PROXIES", "proxy.local")
    result = runner.invoke(app, ["serve"])
    assert result.exit_code != 0
    assert "ANYDOC_TRUSTED_PROXIES" in result.output
    assert served == []


# --- T109: CORS origins ------------------------------------------------------------


def test_serve_cors_origin_option(served: list[dict[str, Any]]) -> None:
    result = runner.invoke(
        app,
        [
            "serve",
            "--cors-origin",
            "http://localhost:5173/",
            "--cors-origin",
            "HTTPS://App.Example",
        ],
    )
    assert result.exit_code == 0, result.output
    settings = served[0]["app"].state.settings
    assert settings.cors_origins == ("http://localhost:5173", "https://app.example")
    served[0]["app"].state.store.close()


def test_serve_cors_option_overrides_environment(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANYDOC_CORS_ORIGINS", "https://env.example")
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.output
    assert served[0]["app"].state.settings.cors_origins == ("https://env.example",)
    served[0]["app"].state.store.close()
    result = runner.invoke(app, ["serve", "--cors-origin", "*"])
    assert result.exit_code == 0, result.output
    assert served[1]["app"].state.settings.cors_origins == ("*",)
    served[1]["app"].state.store.close()


@pytest.mark.parametrize("origin", ["ftp://files.example", "https://a.example/path", "null"])
def test_serve_invalid_cors_origin(served: list[dict[str, Any]], origin: str) -> None:
    result = runner.invoke(app, ["serve", "--cors-origin", origin])
    assert result.exit_code == 1
    assert "origin" in result.output
    assert served == []


def test_serve_invalid_cors_environment(
    served: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANYDOC_CORS_ORIGINS", "localhost:5173")
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "ANYDOC_CORS_ORIGINS" in result.output
    assert served == []
