"""Unit tests for trusted reverse proxy handling (T108)."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from anydoc.server import ServerSettings
from anydoc.server.proxy import (
    ProxyHeadersMiddleware,
    TrustedProxies,
    parse_address,
    parse_forwarded,
    parse_trusted_proxies,
    parse_x_forwarded_for,
)


def _headers(**values: str | list[str]) -> list[tuple[bytes, bytes]]:
    found: list[tuple[bytes, bytes]] = []
    for name, value in values.items():
        for item in [value] if isinstance(value, str) else value:
            found.append((name.replace("_", "-").encode(), item.encode("latin-1")))
    return found


# --- parsing -----------------------------------------------------------------------


def test_parse_trusted_proxies_normalizes() -> None:
    raw = "10.0.0.5, 172.16.0.0/12  fd00::/8,10.0.0.5 [::1] 192.168.1.7/24 ::ffff:10.1.0.0/112"
    assert parse_trusted_proxies(raw) == (
        "10.0.0.5/32",
        "172.16.0.0/12",
        "fd00::/8",
        "::1/128",
        "192.168.1.0/24",
        "10.1.0.0/16",
    )
    assert parse_trusted_proxies("") == ()
    assert parse_trusted_proxies(" , ") == ()
    assert parse_trusted_proxies(["10.0.0.1", " "]) == ("10.0.0.1/32",)


@pytest.mark.parametrize("bad", ["proxy.local", "10.0.0.300", "10.0.0.0/33", "*", "::1/129"])
def test_parse_trusted_proxies_invalid(bad: str) -> None:
    with pytest.raises(ValueError, match="not an IP address or CIDR network"):
        parse_trusted_proxies(f"10.0.0.1,{bad}")


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        ("203.0.113.7", "203.0.113.7"),
        (" 203.0.113.7 ", "203.0.113.7"),
        ("203.0.113.7:4711", "203.0.113.7"),
        ('"203.0.113.7"', "203.0.113.7"),
        ("2001:db8::1", "2001:db8::1"),
        ("[2001:db8::1]", "2001:db8::1"),
        ("[2001:db8::1]:4711", "2001:db8::1"),
        ("::ffff:198.51.100.2", "198.51.100.2"),
        ("unknown", None),
        ("_hidden", None),
        ("", None),
        ("203.0.113.7:http", None),
        ("[2001:db8::1", None),
        ("[2001:db8::1]x", None),
        ("fe80::1%eth0", None),
        ("example.com", None),
    ],
)
def test_parse_address(node: str, expected: str | None) -> None:
    address = parse_address(node)
    assert (None if address is None else str(address)) == expected


def test_parse_forwarded() -> None:
    values = [
        'for=192.0.2.60;proto=http;by=203.0.113.43, For="[2001:db8:cafe::17]:4711"',
        "proto=https, for=unknown",
        'for="a,b";host=x',
    ]
    assert parse_forwarded(values) == [
        "192.0.2.60",
        "[2001:db8:cafe::17]:4711",
        "",
        "unknown",
        "a,b",
    ]
    assert parse_forwarded(['for="\\"q\\""']) == ['"q"']
    assert parse_forwarded([" , "]) == []


def test_parse_x_forwarded_for() -> None:
    assert parse_x_forwarded_for(["1.1.1.1, 2.2.2.2", "3.3.3.3"]) == [
        "1.1.1.1",
        "2.2.2.2",
        "3.3.3.3",
    ]


# --- client resolution ---------------------------------------------------------------

PROXIES = TrustedProxies("10.0.0.0/8, ::1")


def test_trusted_proxies_requires_entries() -> None:
    with pytest.raises(ValueError, match="at least one"):
        TrustedProxies("")
    assert len(PROXIES) == 2


def test_is_trusted() -> None:
    assert PROXIES.is_trusted("10.1.2.3")
    assert PROXIES.is_trusted("::ffff:10.1.2.3")
    assert PROXIES.is_trusted("::1")
    assert not PROXIES.is_trusted("192.168.0.1")
    assert not PROXIES.is_trusted("testclient")
    assert not PROXIES.is_trusted(None)


def test_untrusted_peer_headers_ignored() -> None:
    headers = _headers(x_forwarded_for="1.2.3.4", forwarded="for=5.6.7.8")
    assert PROXIES.client_ip("192.168.0.9", headers) == "192.168.0.9"
    assert PROXIES.client_ip("testclient", headers) == "testclient"
    assert PROXIES.client_ip(None, headers) is None


def test_trusted_peer_uses_x_forwarded_for() -> None:
    headers = _headers(x_forwarded_for="198.51.100.7")
    assert PROXIES.client_ip("10.0.0.2", headers) == "198.51.100.7"


def test_rightmost_untrusted_hop_wins() -> None:
    # The client may prepend a forged address: it is left of the real one.
    headers = _headers(x_forwarded_for="6.6.6.6, 198.51.100.7, 10.0.0.3")
    assert PROXIES.client_ip("10.0.0.2", headers) == "198.51.100.7"


def test_multiple_header_lines_concatenated() -> None:
    headers = _headers(x_forwarded_for=["198.51.100.7", "10.0.0.3"])
    assert PROXIES.client_ip("10.0.0.2", headers) == "198.51.100.7"


def test_all_hops_trusted_uses_leftmost() -> None:
    headers = _headers(x_forwarded_for="10.9.9.9, 10.0.0.3")
    assert PROXIES.client_ip("10.0.0.2", headers) == "10.9.9.9"


def test_invalid_hop_stops_at_last_trusted() -> None:
    headers = _headers(x_forwarded_for="198.51.100.7, garbage, 10.0.0.3")
    assert PROXIES.client_ip("10.0.0.2", headers) == "10.0.0.3"
    headers = _headers(forwarded="for=unknown")
    assert PROXIES.client_ip("10.0.0.2", headers) == "10.0.0.2"


def test_forwarded_preferred_over_x_forwarded_for() -> None:
    headers = _headers(
        x_forwarded_for="203.0.113.1",
        forwarded='for="[2001:db8::5]:443";proto=https, for=10.0.0.4',
    )
    assert PROXIES.client_ip("10.0.0.2", headers) == "2001:db8::5"


def test_forwarded_without_for_falls_back() -> None:
    headers = _headers(forwarded="proto=https;host=example.org", x_forwarded_for="203.0.113.1")
    assert PROXIES.client_ip("10.0.0.2", headers) == "203.0.113.1"


def test_trusted_peer_without_headers_keeps_peer() -> None:
    assert PROXIES.client_ip("10.0.0.2", []) == "10.0.0.2"
    assert PROXIES.client_ip("::ffff:10.0.0.2", []) == "10.0.0.2"
    assert PROXIES.client_ip("::1", _headers(x_forwarded_for="2001:db8::9")) == "2001:db8::9"


def test_hop_count_bounded() -> None:
    chain = ", ".join(["198.51.100.1"] + ["10.0.0.1"] * 100)
    assert PROXIES.client_ip("10.0.0.2", _headers(x_forwarded_for=chain)) == "10.0.0.1"


# --- middleware ----------------------------------------------------------------------


def _run(scope: dict[str, Any]) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def app(inner: Any, receive: Any, send: Any) -> None:
        seen.update(inner)

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    async def send(message: Any) -> None:
        return None

    asyncio.run(ProxyHeadersMiddleware(app, proxies=PROXIES)(scope, receive, send))
    return seen


def test_middleware_rewrites_client_in_place() -> None:
    scope: dict[str, Any] = {
        "type": "http",
        "client": ("10.0.0.2", 5555),
        "headers": _headers(x_forwarded_for="198.51.100.7"),
    }
    seen = _run(scope)
    assert seen["client"] == ("198.51.100.7", 0)
    assert scope["client"] == ("198.51.100.7", 0)
    assert seen["anydoc.peer"] == ("10.0.0.2", 5555)


def test_middleware_leaves_untrusted_and_other_scopes() -> None:
    scope: dict[str, Any] = {
        "type": "http",
        "client": ("192.168.0.1", 5555),
        "headers": _headers(x_forwarded_for="198.51.100.7"),
    }
    seen = _run(scope)
    assert seen["client"] == ("192.168.0.1", 5555)
    assert "anydoc.peer" not in seen
    assert _run({"type": "lifespan"}) == {"type": "lifespan"}
    no_client = _run({"type": "http", "client": None, "headers": []})
    assert no_client["client"] is None


def test_middleware_websocket() -> None:
    seen = _run(
        {"type": "websocket", "client": ("::1", 1), "headers": _headers(forwarded="for=1.2.3.4")}
    )
    assert seen["client"] == ("1.2.3.4", 0)


# --- settings ------------------------------------------------------------------------


def test_settings_default_trusts_nothing() -> None:
    settings = ServerSettings()
    assert settings.trusted_proxies == ()
    assert settings.proxies() is None


def test_settings_normalizes_trusted_proxies() -> None:
    settings = ServerSettings(trusted_proxies=("10.0.0.1", "10.0.0.1/32", "fd00::/8"))
    assert settings.trusted_proxies == ("10.0.0.1/32", "fd00::/8")
    proxies = settings.proxies()
    assert proxies is not None and len(proxies) == 2
    assert dataclasses.replace(settings) == settings
    with pytest.raises(ValueError, match="CIDR"):
        ServerSettings(trusted_proxies=("nope",))


def test_settings_from_env() -> None:
    settings = ServerSettings.from_env({"ANYDOC_TRUSTED_PROXIES": "172.16.0.0/12, ::1"})
    assert settings.trusted_proxies == ("172.16.0.0/12", "::1/128")
    assert ServerSettings.from_env({"ANYDOC_TRUSTED_PROXIES": "  "}).trusted_proxies == ()
    with pytest.raises(ValueError, match="ANYDOC_TRUSTED_PROXIES: not an IP"):
        ServerSettings.from_env({"ANYDOC_TRUSTED_PROXIES": "10.0.0.1,proxy"})
