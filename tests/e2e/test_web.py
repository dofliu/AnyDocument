"""Run the web front end's own test suites (Vitest unit tests, Playwright E2E).

The front end lives in ``web/`` and is tested with Node tooling. These tests
wrap those suites so ``pytest`` covers the whole project; they are skipped when
Node/npm or the installed front-end packages (``npm ci`` in ``web/``) are absent,
because installing them needs network access.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"


def _require_web_toolchain() -> str:
    npm = shutil.which("npm")
    if npm is None:
        pytest.skip("external tool not available: npm")
    if not (WEB / "node_modules" / ".bin").is_dir():
        pytest.skip("web/node_modules missing: run `npm ci` in web/")
    return npm


def _run(args: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "ANYDOC_PYTHON": sys.executable, "CI": "1", "NO_COLOR": "1"}
    return subprocess.run(
        args,
        cwd=WEB,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _assert_ok(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


def test_web_package_is_pinned_and_permissively_licensed() -> None:
    """Front-end dev dependencies use exact versions and no GPL-family licence."""
    import json

    package = json.loads((WEB / "package.json").read_text(encoding="utf-8"))
    assert package["private"] is True
    deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
    assert {"vite", "typescript", "@playwright/test"} <= deps.keys()
    for name, version in deps.items():
        assert version[0].isdigit(), f"{name} must be pinned to an exact version"
    lock = json.loads((WEB / "package-lock.json").read_text(encoding="utf-8"))
    for path, entry in lock.get("packages", {}).items():
        licence = str(entry.get("license", ""))
        assert "GPL" not in licence.upper(), f"{path} uses {licence}"


def test_web_typecheck() -> None:
    """``tsc --noEmit`` passes for sources, tests and configs."""
    npm = _require_web_toolchain()
    _assert_ok(_run([npm, "run", "--silent", "typecheck"], timeout=300))


def test_web_unit_tests() -> None:
    """Vitest unit tests (router, format routing, API client, views)."""
    npm = _require_web_toolchain()
    _assert_ok(_run([npm, "test", "--silent"], timeout=300))


def test_web_build() -> None:
    """The production build succeeds."""
    npm = _require_web_toolchain()
    _assert_ok(_run([npm, "run", "--silent", "build"], timeout=300))
    assert (WEB / "dist" / "index.html").is_file()


def test_web_e2e() -> None:
    """Playwright E2E against the real API server and the Vite dev server."""
    npm = _require_web_toolchain()
    pytest.importorskip("uvicorn")
    _assert_ok(_run([npm, "run", "--silent", "test:e2e"], timeout=600))
