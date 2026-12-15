"""Client IP resolution behind trusted reverse proxies.

When the API server runs behind a reverse proxy (nginx, Traefik, a Docker ingress…)
every connection comes from the proxy, so rate limiting and logs would see a single
client. With ``ANYDOC_TRUSTED_PROXIES`` (IP addresses and CIDR networks) the server
takes the client address from the ``Forwarded`` (RFC 7239) or ``X-Forwarded-For``
header, but **only** when the connection itself comes from a trusted proxy; headers
sent by anybody else are ignored, so clients cannot spoof their address.

The forwarding chain is walked from the right (the hop nearest to the server):
trusted addresses are skipped and the first untrusted one is the client. A hop that
is not an IP address (``unknown``, an obfuscated identifier, garbage) ends the walk
and the last trusted hop is used instead. ``Forwarded`` takes precedence over
``X-Forwarded-For`` when it names at least one ``for=`` node.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Awaitable, Callable, Iterable, MutableMapping, Sequence
from typing import Any

__all__ = [
    "ProxyHeadersMiddleware",
    "TrustedProxies",
    "parse_forwarded",
    "parse_trusted_proxies",
    "parse_x_forwarded_for",
]

_Message = MutableMapping[str, Any]
_Scope = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]
_ASGIApp = Callable[[_Scope, _Receive, _Send], Awaitable[None]]

_Address = ipaddress.IPv4Address | ipaddress.IPv6Address
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network

#: Scope key keeping the address of the directly connected peer after rewriting.
PEER_SCOPE_KEY = "anydoc.peer"
_MAX_HOPS = 64


def _network(spec: str) -> _Network:
    text = spec.strip().strip("[]") if "/" not in spec else spec.strip()
    try:
        network = ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise ValueError(f"not an IP address or CIDR network: {spec!r}") from None
    if isinstance(network, ipaddress.IPv6Network) and network.prefixlen >= 96:
        mapped = network.network_address.ipv4_mapped
        if mapped is not None:
            return ipaddress.ip_network(f"{mapped}/{network.prefixlen - 96}")
    return network


def parse_trusted_proxies(raw: str | Iterable[str]) -> tuple[str, ...]:
    """Parse a comma (or whitespace) separated list of trusted proxies.

    Entries are IP addresses (``10.0.0.5``, ``::1``) or CIDR networks
    (``172.16.0.0/12``, ``fd00::/8``); host bits are ignored. The result holds the
    normalized networks without duplicates (order kept).

    Raises:
        ValueError: if an entry is not an IP address or network.
    """
    parts = raw.replace(",", " ").split() if isinstance(raw, str) else list(raw)
    found: list[str] = []
    for part in parts:
        if not part.strip():
            continue
        text = str(_network(part))
        if text not in found:
            found.append(text)
    return tuple(found)


def parse_address(value: str) -> _Address | None:
    """Parse a forwarded node (``1.2.3.4``, ``1.2.3.4:80``, ``[::1]:80``, ``::1``).

    IPv4-mapped IPv6 addresses are returned as IPv4. Returns ``None`` for anything
    that is not an IP address (``unknown``, obfuscated identifiers, garbage).
    """
    text = value.strip().strip('"').strip()
    if not text:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return None
        rest = text[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return None
        text = text[1:end]
    elif text.count(":") == 1:
        host, _, port = text.partition(":")
        if not port.isdigit():
            return None
        text = host
    if "%" in text:  # zone identifiers are meaningless across hosts
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _split_quoted(text: str, separator: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quoted = False
    escaped = False
    for char in text:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\" and quoted:
            current.append(char)
            escaped = True
        elif char == '"':
            current.append(char)
            quoted = not quoted
        elif char == separator and not quoted:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def parse_forwarded(values: Sequence[str]) -> list[str]:
    """Return the ``for=`` nodes of ``Forwarded`` header values, left to right.

    Several header lines are concatenated in order. An element without ``for=``
    yields an empty string (an unidentified hop).
    """
    nodes: list[str] = []
    for value in values:
        for element in _split_quoted(value, ","):
            if not element.strip():
                continue
            node = ""
            for pair in _split_quoted(element, ";"):
                key, sep, val = pair.partition("=")
                if sep and key.strip().lower() == "for":
                    node = val.strip()
                    if len(node) >= 2 and node[0] == node[-1] == '"':
                        node = node[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            nodes.append(node)
    return nodes


def parse_x_forwarded_for(values: Sequence[str]) -> list[str]:
    """Return the nodes of ``X-Forwarded-For`` header values, left to right."""
    return [part.strip() for value in values for part in value.split(",")]


class TrustedProxies:
    """Decides which forwarded address identifies the client.

    Args:
        networks: Trusted proxy addresses and networks (see
            :func:`parse_trusted_proxies`).

    Raises:
        ValueError: if an entry is invalid or no entry is given.
    """

    def __init__(self, networks: str | Iterable[str]) -> None:
        self.networks: tuple[_Network, ...] = tuple(
            _network(text) for text in parse_trusted_proxies(networks)
        )
        if not self.networks:
            raise ValueError("at least one trusted proxy is required")

    def __len__(self) -> int:
        return len(self.networks)

    def is_trusted(self, address: _Address | str | None) -> bool:
        """Return whether ``address`` belongs to a trusted proxy."""
        if isinstance(address, str):
            address = parse_address(address)
        if address is None:
            return False
        return any(address in network for network in self.networks)

    def client_ip(self, peer: str | None, headers: Sequence[tuple[bytes, bytes]]) -> str | None:
        """Return the client address for a connection from ``peer``.

        Args:
            peer: Address of the directly connected peer (``None`` if unknown).
            headers: Raw ASGI request headers.

        Returns:
            The normalized client address, ``peer`` unchanged when it is not a
            trusted proxy (or carries no forwarding header), or ``None`` when the
            peer is unknown.
        """
        if peer is None:
            return None
        current = parse_address(peer)
        if current is None or not self.is_trusted(current):
            return peer
        forwarded: list[str] = []
        x_forwarded: list[str] = []
        for name, value in headers:
            lowered = name.lower()
            if lowered == b"forwarded":
                forwarded.append(value.decode("latin-1"))
            elif lowered == b"x-forwarded-for":
                x_forwarded.append(value.decode("latin-1"))
        chain = parse_forwarded(forwarded) if forwarded else []
        if not any(chain):
            chain = parse_x_forwarded_for(x_forwarded) if x_forwarded else []
        for node in reversed(chain[-_MAX_HOPS:]):
            address = parse_address(node)
            if address is None:
                break
            current = address
            if not self.is_trusted(address):
                break
        return str(current)


class ProxyHeadersMiddleware:
    """ASGI middleware replacing ``scope["client"]`` with the forwarded client.

    Only connections from a trusted proxy are rewritten; the port becomes ``0``
    when the address changes. The original peer is kept as ``scope["anydoc.peer"]``.
    Must wrap every middleware that identifies clients (rate limiting, logging).
    """

    def __init__(self, app: _ASGIApp, *, proxies: TrustedProxies) -> None:
        self.app = app
        self.proxies = proxies

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            peer = str(client[0]) if client else None
            resolved = self.proxies.client_ip(peer, list(scope.get("headers") or ()))
            if client and resolved is not None and resolved != peer:
                scope[PEER_SCOPE_KEY] = tuple(client)
                # Rewritten in place so servers logging the scope see the client too.
                scope["client"] = (resolved, 0)
        await self.app(scope, receive, send)
