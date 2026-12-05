"""Optional API key authentication for the API server.

When API keys are configured (``ANYDOC_API_KEYS``), every HTTP request must present
one of them, either as ``Authorization: Bearer <key>`` or as ``X-API-Key: <key>``.
Keys are kept only as SHA-256 digests and compared in constant time, and every
configured key is compared on each request so the time taken does not reveal which
key (or how much of one) matched. Selected paths (the health check, the OpenAPI
documentation) can stay public.

Without keys the server runs in development mode: no authentication, and the
``anydoc serve`` command refuses to bind anything but a loopback interface.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
from collections.abc import Awaitable, Callable, Iterable, MutableMapping, Sequence
from typing import Any

__all__ = [
    "MIN_KEY_LENGTH",
    "ApiKeyAuthenticator",
    "ApiKeyMiddleware",
    "is_loopback_host",
    "parse_api_keys",
]

_Message = MutableMapping[str, Any]
_Scope = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]
_ASGIApp = Callable[[_Scope, _Receive, _Send], Awaitable[None]]

MIN_KEY_LENGTH = 16
MAX_KEY_LENGTH = 512
_ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~+/=")


def _check_key(key: str) -> str:
    if len(key) < MIN_KEY_LENGTH:
        raise ValueError(f"API keys must be at least {MIN_KEY_LENGTH} characters long")
    if len(key) > MAX_KEY_LENGTH:
        raise ValueError(f"API keys must be at most {MAX_KEY_LENGTH} characters long")
    if not set(key) <= _ALLOWED:
        raise ValueError("API keys may only contain letters, digits and - . _ ~ + / =")
    return key


def parse_api_keys(raw: str) -> tuple[str, ...]:
    """Split a comma (or whitespace) separated list of API keys.

    Blank entries are ignored and duplicates removed (order kept).

    Raises:
        ValueError: if a key is shorter than :data:`MIN_KEY_LENGTH` characters,
            too long, or contains characters outside the token alphabet
            (letters, digits and ``-._~+/=``).
    """
    keys: list[str] = []
    for part in raw.replace(",", " ").split():
        key = _check_key(part)
        if key not in keys:
            keys.append(key)
    return tuple(keys)


def _digest(value: str | bytes) -> bytes:
    data = value.encode("utf-8", "surrogateescape") if isinstance(value, str) else value
    return hashlib.sha256(data).digest()


class ApiKeyAuthenticator:
    """Checks presented credentials against the configured API keys.

    Args:
        keys: The accepted API keys (validated like :func:`parse_api_keys`).

    Raises:
        ValueError: if no key is given or a key is invalid.
    """

    def __init__(self, keys: Iterable[str]) -> None:
        unique = tuple(dict.fromkeys(_check_key(key) for key in keys))
        if not unique:
            raise ValueError("at least one API key is required")
        self._digests = tuple(_digest(key) for key in unique)

    def __len__(self) -> int:
        return len(self._digests)

    def verify(self, presented: str | bytes | None) -> bool:
        """Return whether ``presented`` is one of the keys (constant-time comparison).

        Every configured key is compared, whether or not an earlier one matched.
        """
        if not presented:
            return False
        candidate = _digest(presented)
        matched = False
        for digest in self._digests:
            matched |= hmac.compare_digest(candidate, digest)
        return matched

    @staticmethod
    def credentials(headers: Sequence[tuple[bytes, bytes]]) -> list[bytes]:
        """Extract the presented keys from raw ASGI headers.

        Reads ``Authorization: Bearer <key>`` (scheme case-insensitive) and
        ``X-API-Key: <key>``; other authorization schemes are ignored.
        """
        found: list[bytes] = []
        for name, value in headers:
            lowered = name.lower()
            if lowered == b"authorization":
                scheme, _, token = value.strip().partition(b" ")
                if scheme.lower() == b"bearer" and token.strip():
                    found.append(token.strip())
            elif lowered == b"x-api-key" and value.strip():
                found.append(value.strip())
        return found

    def authenticate(self, headers: Sequence[tuple[bytes, bytes]]) -> bool:
        """Return whether the headers carry a valid API key."""
        results = [self.verify(token) for token in self.credentials(headers)]
        return any(results)


class ApiKeyMiddleware:
    """ASGI middleware refusing HTTP requests without a valid API key.

    Paths in ``public`` are served without authentication. Refused requests get
    ``401`` with the standard error envelope (code ``unauthorized``) and a
    ``WWW-Authenticate: Bearer`` header.
    """

    def __init__(
        self,
        app: _ASGIApp,
        *,
        authenticator: ApiKeyAuthenticator,
        public: Iterable[str] = (),
    ) -> None:
        self.app = app
        self.authenticator = authenticator
        self.public = frozenset(public)

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] not in ("http", "websocket") or scope.get("path", "") in self.public:
            await self.app(scope, receive, send)
            return
        headers = list(scope.get("headers") or ())
        if self.authenticator.authenticate(headers):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        presented = bool(self.authenticator.credentials(headers))
        message = "Invalid API key" if presented else "Missing API key"
        body = json.dumps(
            {
                "error": {
                    "code": "unauthorized",
                    "message": f"{message}; send 'Authorization: Bearer <key>' or 'X-API-Key'",
                }
            }
        ).encode()
        challenge = b'Bearer realm="anydoc"'
        if presented:
            challenge += b', error="invalid_token"'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", challenge),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def is_loopback_host(host: str) -> bool:
    """Return whether ``host`` names only the local machine.

    ``localhost`` and loopback addresses (``127.0.0.0/8``, ``::1``) are; wildcard
    addresses (``0.0.0.0``, ``::``), other addresses and host names are not.
    """
    name = host.strip().strip("[]").lower()
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
