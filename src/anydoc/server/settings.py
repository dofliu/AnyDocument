"""Configuration of the AnyDocument API server."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from anydoc.core.security import MacroPolicy, UploadPolicy, ZipLimits
from anydoc.server.auth import ApiKeyAuthenticator, parse_api_keys
from anydoc.server.cors import parse_cors_origins
from anydoc.server.proxy import TrustedProxies, parse_trusted_proxies

DEFAULT_MAX_UPLOAD_BYTES = 200 * 1024 * 1024
DEFAULT_SESSION_TTL = 3600.0
DEFAULT_CLEANUP_INTERVAL = 60.0
DEFAULT_MAX_HISTORY = 20
DEFAULT_ZIP_MAX_RATIO = 100.0
DEFAULT_ZIP_MAX_TOTAL_BYTES = 1024 * 1024 * 1024
DEFAULT_ZIP_MAX_ENTRIES = 10_000
DEFAULT_MACRO_POLICY: MacroPolicy = "strip"
DEFAULT_MAX_STORAGE_BYTES = 10 * 1024 * 1024 * 1024
DEFAULT_MAX_SESSIONS = 1000
DEFAULT_RATE_LIMIT = 600.0
DEFAULT_RATE_BURST = 120
DEFAULT_CORS_MAX_AGE = 600
MAX_CORS_MAX_AGE = 86400

ENV_STORAGE_DIR = "ANYDOC_STORAGE_DIR"
ENV_MAX_UPLOAD_MB = "ANYDOC_MAX_UPLOAD_MB"
ENV_SESSION_TTL = "ANYDOC_SESSION_TTL"
ENV_CLEANUP_INTERVAL = "ANYDOC_CLEANUP_INTERVAL"
ENV_MAX_HISTORY = "ANYDOC_MAX_HISTORY"
ENV_ZIP_MAX_RATIO = "ANYDOC_ZIP_MAX_RATIO"
ENV_ZIP_MAX_TOTAL_MB = "ANYDOC_ZIP_MAX_TOTAL_MB"
ENV_ZIP_MAX_ENTRIES = "ANYDOC_ZIP_MAX_ENTRIES"
ENV_MACRO_POLICY = "ANYDOC_MACRO_POLICY"
ENV_CHECK_TYPE = "ANYDOC_CHECK_TYPE"
ENV_MAX_STORAGE_MB = "ANYDOC_MAX_STORAGE_MB"
ENV_MAX_SESSIONS = "ANYDOC_MAX_SESSIONS"
ENV_RATE_LIMIT = "ANYDOC_RATE_LIMIT"
ENV_RATE_BURST = "ANYDOC_RATE_BURST"
ENV_API_KEYS = "ANYDOC_API_KEYS"
ENV_PUBLIC_HEALTH = "ANYDOC_PUBLIC_HEALTH"
ENV_PUBLIC_DOCS = "ANYDOC_PUBLIC_DOCS"
ENV_TRUSTED_PROXIES = "ANYDOC_TRUSTED_PROXIES"
ENV_CORS_ORIGINS = "ANYDOC_CORS_ORIGINS"
ENV_CORS_MAX_AGE = "ANYDOC_CORS_MAX_AGE"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class ServerSettings:
    """Settings of the API server.

    Attributes:
        storage_dir: Directory holding uploaded documents. ``None`` uses a private
            temporary directory that is removed when the server shuts down.
        max_upload_bytes: Largest accepted upload (architecture default: 200 MB).
        session_ttl: Seconds a document session lives after its last access.
        cleanup_interval: Seconds between background sweeps of expired sessions;
            ``0`` disables the background task (expired sessions are still
            removed lazily when they are accessed or listed).
        max_history: Undo steps kept per document (version snapshots).
        zip_max_ratio: Largest compression ratio of ZIP based uploads (100:1).
        zip_max_total_bytes: Largest uncompressed size of ZIP based uploads (1 GiB).
        zip_max_entries: Largest number of entries of ZIP based uploads.
        macro_policy: ``"strip"`` (remove macros, default), ``"reject"`` or ``"keep"``.
        check_type: Reject uploads whose file name or declared MIME type contradicts
            the detected format.
        max_storage_bytes: Storage quota of all sessions together (uploads, edit
            snapshots, caches; default 10 GiB); ``0`` means unlimited. Uploads beyond
            it are refused with 507.
        max_sessions: Largest number of live sessions (default 1000); ``0`` means
            unlimited. Uploads beyond it are refused with 429.
        rate_limit: Sustained requests per minute allowed per client IP (default
            600); ``0`` disables rate limiting. ``/health`` is never limited.
        rate_burst: Requests a client may send at once (token bucket capacity).
        api_keys: Accepted API keys (at least 16 characters each). Empty (default)
            means no authentication (development mode: ``anydoc serve`` then only
            binds loopback interfaces). With keys, every request must send
            ``Authorization: Bearer <key>`` or ``X-API-Key: <key>``.
        public_health: Serve ``/health`` without a key (default ``True``).
        public_docs: Serve the OpenAPI schema and the interactive documentation
            (``/openapi.json``, ``/api/docs``, ``/api/redoc``) without a key
            (default ``True``).
        trusted_proxies: Reverse proxies (IP addresses or CIDR networks) whose
            ``Forwarded``/``X-Forwarded-For`` headers name the real client, used for
            rate limiting and logs. Empty (default) trusts no proxy: the peer
            address of the connection identifies the client.
        cors_origins: Origins (``scheme://host[:port]``) whose web pages may call the
            API from a browser; ``("*",)`` allows every origin. Empty (default)
            grants no cross-origin access. Preflight requests are answered without
            an API key; ``Authorization`` and ``X-API-Key`` are allowed headers.
        cors_max_age: Seconds browsers may cache a preflight answer (default 600,
            at most 86400).
    """

    storage_dir: Path | None = None
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    session_ttl: float = DEFAULT_SESSION_TTL
    cleanup_interval: float = DEFAULT_CLEANUP_INTERVAL
    max_history: int = DEFAULT_MAX_HISTORY
    zip_max_ratio: float = DEFAULT_ZIP_MAX_RATIO
    zip_max_total_bytes: int = DEFAULT_ZIP_MAX_TOTAL_BYTES
    zip_max_entries: int = DEFAULT_ZIP_MAX_ENTRIES
    macro_policy: MacroPolicy = DEFAULT_MACRO_POLICY
    check_type: bool = True
    max_storage_bytes: int = DEFAULT_MAX_STORAGE_BYTES
    max_sessions: int = DEFAULT_MAX_SESSIONS
    rate_limit: float = DEFAULT_RATE_LIMIT
    rate_burst: int = DEFAULT_RATE_BURST
    api_keys: tuple[str, ...] = ()
    public_health: bool = True
    public_docs: bool = True
    trusted_proxies: tuple[str, ...] = ()
    cors_origins: tuple[str, ...] = ()
    cors_max_age: int = DEFAULT_CORS_MAX_AGE

    def __repr__(self) -> str:
        # API keys are secrets: never show them in logs or tracebacks.
        fields = ", ".join(
            f"{name}=<{len(value)} keys>" if name == "api_keys" else f"{name}={value!r}"
            for name, value in self.__dict__.items()
        )
        return f"{type(self).__name__}({fields})"

    def __post_init__(self) -> None:
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be positive")
        if self.session_ttl <= 0:
            raise ValueError("session_ttl must be positive")
        if self.cleanup_interval < 0:
            raise ValueError("cleanup_interval must not be negative")
        if self.max_history < 1:
            raise ValueError("max_history must be at least 1")
        if self.max_storage_bytes < 0:
            raise ValueError("max_storage_bytes must not be negative")
        if self.max_sessions < 0:
            raise ValueError("max_sessions must not be negative")
        if not (self.rate_limit >= 0 and math.isfinite(self.rate_limit)):
            raise ValueError("rate_limit must be a non-negative finite number")
        if self.rate_burst < 1:
            raise ValueError("rate_burst must be at least 1")
        self.upload_policy()  # validates the ZIP limits and the macro policy
        if self.api_keys:
            ApiKeyAuthenticator(self.api_keys)  # validates the keys
        # Normalized (and validated) so equal settings compare equal.
        object.__setattr__(self, "trusted_proxies", parse_trusted_proxies(self.trusted_proxies))
        object.__setattr__(self, "cors_origins", parse_cors_origins(self.cors_origins))
        if not 0 <= self.cors_max_age <= MAX_CORS_MAX_AGE:
            raise ValueError(f"cors_max_age must be between 0 and {MAX_CORS_MAX_AGE}")

    @property
    def cors_enabled(self) -> bool:
        """Whether cross-origin browser access is granted to any origin."""
        return bool(self.cors_origins)

    @property
    def auth_enabled(self) -> bool:
        """Whether requests must carry an API key."""
        return bool(self.api_keys)

    def authenticator(self) -> ApiKeyAuthenticator | None:
        """Return the API key checker, or ``None`` when authentication is off."""
        return ApiKeyAuthenticator(self.api_keys) if self.api_keys else None

    def proxies(self) -> TrustedProxies | None:
        """Return the trusted proxy checker, or ``None`` when no proxy is trusted."""
        return TrustedProxies(self.trusted_proxies) if self.trusted_proxies else None

    def upload_policy(self) -> UploadPolicy:
        """Return the upload security policy described by these settings."""
        return UploadPolicy(
            zip_limits=ZipLimits(
                max_ratio=self.zip_max_ratio,
                max_total_bytes=self.zip_max_total_bytes,
                max_entries=self.zip_max_entries,
            ),
            macro_policy=self.macro_policy,
            check_type=self.check_type,
        )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> ServerSettings:
        """Build settings from ``ANYDOC_*`` environment variables.

        ``ANYDOC_STORAGE_DIR`` (path), ``ANYDOC_MAX_UPLOAD_MB`` (megabytes, may be
        fractional), ``ANYDOC_SESSION_TTL`` and ``ANYDOC_CLEANUP_INTERVAL`` (seconds),
        ``ANYDOC_MAX_HISTORY`` (undo steps), ``ANYDOC_ZIP_MAX_RATIO``,
        ``ANYDOC_ZIP_MAX_TOTAL_MB`` (megabytes), ``ANYDOC_ZIP_MAX_ENTRIES``,
        ``ANYDOC_MACRO_POLICY`` (``strip``/``reject``/``keep``) and
        ``ANYDOC_CHECK_TYPE`` (``true``/``false``), ``ANYDOC_MAX_STORAGE_MB``
        (megabytes, ``0`` = unlimited), ``ANYDOC_MAX_SESSIONS`` (``0`` = unlimited),
        ``ANYDOC_RATE_LIMIT`` (requests per minute per client, ``0`` = off) and
        ``ANYDOC_RATE_BURST`` (requests at once), ``ANYDOC_API_KEYS`` (comma
        separated keys; unset = no authentication), ``ANYDOC_PUBLIC_HEALTH`` and
        ``ANYDOC_PUBLIC_DOCS`` (``true``/``false``), ``ANYDOC_TRUSTED_PROXIES``
        (comma separated IP addresses/CIDR networks; unset = no proxy trusted),
        ``ANYDOC_CORS_ORIGINS`` (comma separated origins or ``*``; unset = no
        cross-origin access) and ``ANYDOC_CORS_MAX_AGE`` (seconds).
        Unset or blank variables keep the defaults.

        Raises:
            ValueError: if a variable is not a number or is out of range.
        """
        env = os.environ if environ is None else environ

        def number(name: str) -> float | None:
            raw = env.get(name, "").strip()
            if not raw:
                return None
            try:
                return float(raw)
            except ValueError:
                raise ValueError(f"{name} must be a number, got {raw!r}") from None

        storage = env.get(ENV_STORAGE_DIR, "").strip()
        max_mb = number(ENV_MAX_UPLOAD_MB)
        ttl = number(ENV_SESSION_TTL)
        interval = number(ENV_CLEANUP_INTERVAL)
        history = number(ENV_MAX_HISTORY)
        ratio = number(ENV_ZIP_MAX_RATIO)
        total_mb = number(ENV_ZIP_MAX_TOTAL_MB)
        entries = number(ENV_ZIP_MAX_ENTRIES)
        policy = env.get(ENV_MACRO_POLICY, "").strip().lower() or DEFAULT_MACRO_POLICY
        if policy not in ("strip", "reject", "keep"):
            raise ValueError(f"{ENV_MACRO_POLICY} must be strip, reject or keep, got {policy!r}")

        def flag(name: str, default: bool) -> bool:
            raw = env.get(name, "").strip().lower()
            if not raw:
                return default
            if raw not in _TRUE | _FALSE:
                raise ValueError(f"{name} must be true or false, got {raw!r}")
            return raw in _TRUE

        check_type = flag(ENV_CHECK_TYPE, True)
        try:
            api_keys = parse_api_keys(env.get(ENV_API_KEYS, ""))
        except ValueError as exc:
            raise ValueError(f"{ENV_API_KEYS}: {exc}") from None
        try:
            proxies = parse_trusted_proxies(env.get(ENV_TRUSTED_PROXIES, ""))
        except ValueError as exc:
            raise ValueError(f"{ENV_TRUSTED_PROXIES}: {exc}") from None
        try:
            cors_origins = parse_cors_origins(env.get(ENV_CORS_ORIGINS, ""))
        except ValueError as exc:
            raise ValueError(f"{ENV_CORS_ORIGINS}: {exc}") from None
        cors_max_age = number(ENV_CORS_MAX_AGE)
        if cors_max_age is not None and not (
            cors_max_age.is_integer() and 0 <= cors_max_age <= MAX_CORS_MAX_AGE
        ):
            raise ValueError(
                f"{ENV_CORS_MAX_AGE} must be a whole number of seconds between 0 and "
                f"{MAX_CORS_MAX_AGE}, got {env.get(ENV_CORS_MAX_AGE, '').strip()!r}"
            )
        storage_mb = number(ENV_MAX_STORAGE_MB)
        max_sessions = number(ENV_MAX_SESSIONS)
        rate = number(ENV_RATE_LIMIT)
        burst = number(ENV_RATE_BURST)
        return cls(
            storage_dir=Path(storage) if storage else None,
            max_upload_bytes=(
                DEFAULT_MAX_UPLOAD_BYTES if max_mb is None else int(max_mb * 1024 * 1024)
            ),
            session_ttl=DEFAULT_SESSION_TTL if ttl is None else ttl,
            cleanup_interval=DEFAULT_CLEANUP_INTERVAL if interval is None else interval,
            max_history=DEFAULT_MAX_HISTORY if history is None else int(history),
            zip_max_ratio=DEFAULT_ZIP_MAX_RATIO if ratio is None else ratio,
            zip_max_total_bytes=(
                DEFAULT_ZIP_MAX_TOTAL_BYTES if total_mb is None else int(total_mb * 1024 * 1024)
            ),
            zip_max_entries=DEFAULT_ZIP_MAX_ENTRIES if entries is None else int(entries),
            macro_policy=policy,  # type: ignore[arg-type]
            check_type=check_type,
            max_storage_bytes=(
                DEFAULT_MAX_STORAGE_BYTES if storage_mb is None else int(storage_mb * 1024 * 1024)
            ),
            max_sessions=DEFAULT_MAX_SESSIONS if max_sessions is None else int(max_sessions),
            rate_limit=DEFAULT_RATE_LIMIT if rate is None else rate,
            rate_burst=DEFAULT_RATE_BURST if burst is None else int(burst),
            api_keys=api_keys,
            public_health=flag(ENV_PUBLIC_HEALTH, True),
            public_docs=flag(ENV_PUBLIC_DOCS, True),
            trusted_proxies=proxies,
            cors_origins=cors_origins,
            cors_max_age=DEFAULT_CORS_MAX_AGE if cors_max_age is None else int(cors_max_age),
        )
