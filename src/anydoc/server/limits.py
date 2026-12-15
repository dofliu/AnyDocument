"""Per-client request rate limiting for the API server (token bucket).

Every client (identified by its IP address) owns a bucket holding at most ``burst``
tokens that refills at ``rate`` tokens per second. A request takes one token; when
the bucket is empty the request is refused with ``429 Too Many Requests`` and a
``Retry-After`` header telling when the next token is available.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Any

__all__ = ["RateLimitMiddleware", "RateLimiter"]

_Message = MutableMapping[str, Any]
_Scope = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]
_ASGIApp = Callable[[_Scope, _Receive, _Send], Awaitable[None]]

DEFAULT_MAX_CLIENTS = 10_000


class RateLimiter:
    """Thread-safe token-bucket rate limiter keyed by client.

    Args:
        rate: Tokens added per second (sustained requests per second).
        burst: Bucket capacity (requests allowed at once after an idle period).
        clock: Monotonic time source in seconds (injectable for tests).
        max_clients: Buckets kept in memory; beyond it, full (idle) buckets are
            dropped first, then the least recently used ones (a dropped client simply
            starts again with a full bucket).
    """

    def __init__(
        self,
        rate: float,
        burst: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_clients: int = DEFAULT_MAX_CLIENTS,
    ) -> None:
        if not (rate > 0 and math.isfinite(rate)):
            raise ValueError("rate must be a positive finite number")
        if burst < 1:
            raise ValueError("burst must be at least 1")
        if max_clients < 1:
            raise ValueError("max_clients must be at least 1")
        self.rate = float(rate)
        self.burst = int(burst)
        self.max_clients = max_clients
        self._clock = clock
        self._lock = threading.Lock()
        # client -> (tokens, time of the last update); most recently used last.
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def acquire(self, client: str) -> float:
        """Take one token for ``client``.

        Returns:
            ``0.0`` when the request is allowed, otherwise the number of seconds
            until a token becomes available (the request must be refused).
        """
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.pop(client, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + max(0.0, now - last) * self.rate)
            if tokens >= 1.0:
                tokens -= 1.0
                wait = 0.0
            else:
                wait = (1.0 - tokens) / self.rate
            self._buckets[client] = (tokens, now)
            if len(self._buckets) > self.max_clients:
                self._prune(now)
            return wait

    def remaining(self, client: str) -> int:
        """Return the whole tokens ``client`` currently has (without taking one)."""
        now = self._clock()
        with self._lock:
            entry = self._buckets.get(client)
            if entry is None:
                return self.burst
            tokens, last = entry
            return int(min(float(self.burst), tokens + max(0.0, now - last) * self.rate))

    def __len__(self) -> int:
        with self._lock:
            return len(self._buckets)

    def _prune(self, now: float) -> None:
        full = [
            key
            for key, (tokens, last) in self._buckets.items()
            if tokens + (now - last) * self.rate >= self.burst
        ]
        for key in full:
            if len(self._buckets) <= self.max_clients:
                break
            del self._buckets[key]
        while len(self._buckets) > self.max_clients:
            self._buckets.popitem(last=False)


class RateLimitMiddleware:
    """ASGI middleware refusing HTTP requests beyond a client's rate limit.

    Clients are identified by ``scope["client"]``: the peer IP address of the
    connection, or the forwarded client address when
    :class:`~anydoc.server.proxy.ProxyHeadersMiddleware` wraps this middleware.
    Paths in ``exempt`` (e.g. ``/health``) are never limited.
    Refused requests get ``429`` with the standard error envelope
    (code ``rate_limited``) and a ``Retry-After`` header in whole seconds.
    """

    def __init__(self, app: _ASGIApp, *, limiter: RateLimiter, exempt: Iterable[str] = ()) -> None:
        self.app = app
        self.limiter = limiter
        self.exempt = frozenset(exempt)

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] != "http" or scope.get("path", "") in self.exempt:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        key = str(client[0]) if client else "unknown"
        wait = self.limiter.acquire(key)
        if wait <= 0:
            await self.app(scope, receive, send)
            return
        retry = max(1, math.ceil(wait))
        body = json.dumps(
            {
                "error": {
                    "code": "rate_limited",
                    "message": f"Too many requests; retry after {retry} s",
                }
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry).encode()),
                    (b"x-ratelimit-limit", str(self.limiter.burst).encode()),
                    (b"x-ratelimit-remaining", b"0"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
