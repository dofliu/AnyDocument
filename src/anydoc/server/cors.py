"""Cross-origin resource sharing (CORS) for browser clients.

Browsers only let a web page served from another origin (for example the web front
end on ``http://localhost:5173`` during development) call the API when the server
answers with CORS headers. ``ANYDOC_CORS_ORIGINS`` lists the origins that may do so;
by default the list is empty and no cross-origin access is granted (same-origin
pages and non-browser clients are unaffected).

Preflight requests (``OPTIONS`` with ``Origin`` and
``Access-Control-Request-Method``) are answered by the CORS layer itself, before
authentication: browsers never attach credentials to a preflight, so requiring an
API key there would make authenticated cross-origin calls impossible. The actual
request that follows still needs a valid key. ``Authorization`` and ``X-API-Key``
are allowed request headers; cookies are not used, so credentials mode is off.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "ALLOWED_HEADERS",
    "ALLOWED_METHODS",
    "EXPOSED_HEADERS",
    "WILDCARD",
    "cors_middleware_options",
    "normalize_origin",
    "parse_cors_origins",
]

#: Origin list entry granting access to every origin.
WILDCARD = "*"
#: HTTP methods the API serves.
ALLOWED_METHODS: tuple[str, ...] = ("GET", "HEAD", "POST", "DELETE")
#: Request headers browsers may send (besides the CORS safelisted ones).
ALLOWED_HEADERS: tuple[str, ...] = (
    "Authorization",
    "X-API-Key",
    "Content-Type",
    "If-None-Match",
)
#: Response headers scripts on other origins may read.
EXPOSED_HEADERS: tuple[str, ...] = (
    "Content-Disposition",
    "ETag",
    "Location",
    "Retry-After",
    "WWW-Authenticate",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-Text-Offset",
    "X-Text-Total",
    "X-Text-Truncated",
    "X-Converted-Format",
    "X-Conversion-Steps",
    "X-Conversion-Cached",
    "X-Conversion-Partial",
    "X-Conversion-Part-Unit",
    "X-Conversion-Parts-Converted",
    "X-Conversion-Parts-Total",
    "X-Conversion-Archive",
)
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_origin(spec: str) -> str:
    """Return the canonical form of an origin (``scheme://host[:port]``).

    The scheme and host are lower-cased, the default port of the scheme and a
    trailing ``/`` are dropped, matching the ``Origin`` header browsers send.
    ``"*"`` is returned unchanged.

    Raises:
        ValueError: if ``spec`` is not an ``http``/``https`` origin (it has a path,
            query, fragment or user info, or no host) or ``"*"``.
    """
    text = spec.strip()
    if text == WILDCARD:
        return WILDCARD
    error = ValueError(f"not an http(s) origin (scheme://host[:port]): {spec!r}")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise error from None
    scheme = parts.scheme.lower()
    if (
        scheme not in _DEFAULT_PORTS
        or not parts.hostname
        or "*" in parts.hostname
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or "?" in text
        or "#" in text
        or parts.username is not None
        or parts.password is not None
        or any(char.isspace() for char in text)
    ):
        raise error
    host = parts.hostname.lower()
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def parse_cors_origins(raw: str | Iterable[str]) -> tuple[str, ...]:
    """Parse a comma (or whitespace) separated list of allowed origins.

    Origins are normalized (see :func:`normalize_origin`) and deduplicated, keeping
    their order. ``"*"`` allows every origin and cannot be combined with others.

    Raises:
        ValueError: if an entry is not a valid origin, or ``"*"`` is combined with
            explicit origins.
    """
    items = raw.replace(",", " ").split() if isinstance(raw, str) else list(raw)
    origins: list[str] = []
    for item in items:
        if not item.strip():
            continue
        origin = normalize_origin(item)
        if origin not in origins:
            origins.append(origin)
    if WILDCARD in origins and len(origins) > 1:
        raise ValueError("'*' allows every origin and cannot be combined with other origins")
    return tuple(origins)


def cors_middleware_options(origins: Iterable[str], max_age: int) -> dict[str, Any]:
    """Return the keyword arguments of Starlette's ``CORSMiddleware`` for the API.

    Args:
        origins: Normalized allowed origins (``("*",)`` for every origin).
        max_age: Seconds browsers may cache a preflight answer.
    """
    return {
        "allow_origins": list(origins),
        "allow_methods": list(ALLOWED_METHODS),
        "allow_headers": list(ALLOWED_HEADERS),
        "expose_headers": list(EXPOSED_HEADERS),
        "allow_credentials": False,
        "max_age": max_age,
    }
