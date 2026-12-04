"""Unit tests for T104b: rate limiter, storage quota, session limit and their settings."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from anydoc.core.errors import AnyDocError
from anydoc.server.limits import RateLimiter
from anydoc.server.settings import (
    DEFAULT_MAX_SESSIONS,
    DEFAULT_MAX_STORAGE_BYTES,
    DEFAULT_RATE_BURST,
    DEFAULT_RATE_LIMIT,
    ServerSettings,
)
from anydoc.server.store import (
    SessionLimitError,
    SessionStore,
    StorageFullError,
    StorageUsage,
)

TEXT = b"hello world\n"


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# -- RateLimiter ------------------------------------------------------------------------


def test_bucket_allows_burst_then_refuses() -> None:
    clock = Clock()
    limiter = RateLimiter(2.0, 3, clock=clock)
    assert [limiter.acquire("a") for _ in range(3)] == [0.0, 0.0, 0.0]
    wait = limiter.acquire("a")
    assert wait == pytest.approx(0.5)
    assert limiter.remaining("a") == 0


def test_bucket_refills_at_rate_up_to_burst() -> None:
    clock = Clock()
    limiter = RateLimiter(2.0, 3, clock=clock)
    for _ in range(3):
        limiter.acquire("a")
    clock.now += 0.5  # one token back
    assert limiter.acquire("a") == 0.0
    assert limiter.acquire("a") > 0
    clock.now += 100  # refill is capped at the burst size
    assert limiter.remaining("a") == 3
    assert [limiter.acquire("a") for _ in range(4)][-1] > 0


def test_refused_requests_do_not_consume_tokens() -> None:
    clock = Clock()
    limiter = RateLimiter(1.0, 1, clock=clock)
    assert limiter.acquire("a") == 0.0
    for _ in range(10):
        assert limiter.acquire("a") == pytest.approx(1.0)
    clock.now += 1.0
    assert limiter.acquire("a") == 0.0


def test_clients_have_separate_buckets() -> None:
    limiter = RateLimiter(1.0, 1, clock=Clock())
    assert limiter.acquire("10.0.0.1") == 0.0
    assert limiter.acquire("10.0.0.1") > 0
    assert limiter.acquire("10.0.0.2") == 0.0
    assert limiter.remaining("unknown-client") == 1


def test_clock_going_backwards_is_harmless() -> None:
    clock = Clock()
    limiter = RateLimiter(1.0, 2, clock=clock)
    limiter.acquire("a")
    clock.now -= 50
    assert limiter.remaining("a") == 1
    assert limiter.acquire("a") == 0.0


def test_pruning_drops_idle_clients_first() -> None:
    clock = Clock()
    limiter = RateLimiter(1.0, 2, clock=clock, max_clients=3)
    limiter.acquire("idle")
    clock.now += 10  # "idle" is full again
    limiter.acquire("busy1")
    limiter.acquire("busy1")
    limiter.acquire("busy2")
    limiter.acquire("busy2")
    limiter.acquire("busy3")
    assert len(limiter) == 3
    assert limiter.acquire("busy1") > 0  # busy clients keep their (empty) buckets


def test_pruning_falls_back_to_least_recently_used() -> None:
    limiter = RateLimiter(1.0, 5, clock=Clock(), max_clients=2)
    for client in ("a", "b", "c"):
        limiter.acquire(client)
    assert len(limiter) == 2
    assert limiter.remaining("a") == 5  # forgotten: starts with a full bucket
    assert limiter.remaining("c") == 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rate": 0, "burst": 1},
        {"rate": -1, "burst": 1},
        {"rate": float("inf"), "burst": 1},
        {"rate": float("nan"), "burst": 1},
        {"rate": 1, "burst": 0},
        {"rate": 1, "burst": 1, "max_clients": 0},
    ],
)
def test_rate_limiter_validation(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        RateLimiter(**kwargs)  # type: ignore[arg-type]


def test_rate_limiter_is_thread_safe() -> None:
    limiter = RateLimiter(0.001, 50, clock=Clock())
    allowed: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        for _ in range(25):
            ok = limiter.acquire("shared") == 0.0
            with lock:
                allowed.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert allowed.count(True) == 50
    assert len(allowed) == 200


# -- store: storage quota ---------------------------------------------------------------


def test_errors_belong_to_the_hierarchy() -> None:
    assert issubclass(StorageFullError, AnyDocError)
    assert issubclass(SessionLimitError, AnyDocError)
    assert StorageFullError(10).limit == 10
    error = SessionLimitError(3, 12.5)
    assert (error.limit, error.retry_after) == (3, 12.5)
    assert "3" in str(error)


def test_usage_counts_sessions_and_all_bytes(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s")
    assert store.usage() == StorageUsage(documents=0, bytes=0)
    record = store.create("a.txt", TEXT)
    usage = store.usage()
    assert usage.documents == 1
    assert usage.bytes >= len(TEXT)  # file plus meta.json
    cache = record.path.parent / ".cache"
    cache.mkdir()
    (cache / "render.pdf").write_bytes(b"x" * 1000)
    assert store.usage().bytes == usage.bytes + 1000
    store.delete(record.id)
    assert store.usage() == StorageUsage(documents=0, bytes=0)


def test_usage_ignores_symlink_targets(tmp_path: Path) -> None:
    outside = tmp_path / "big.bin"
    outside.write_bytes(b"x" * 10_000)
    store = SessionStore(tmp_path / "s")
    record = store.create("a.txt", TEXT)
    (record.path.parent / "link").symlink_to(outside)
    assert store.usage().bytes < 10_000


def test_upload_beyond_quota_is_refused_and_cleaned_up(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s", max_storage_bytes=1000)
    store.create("a.txt", b"a" * 400)
    with pytest.raises(StorageFullError):
        store.create("b.txt", b"b" * 700)
    assert len(store) == 1
    assert len([p for p in store.root.iterdir() if p.is_dir()]) == 1  # no partial upload
    store.create("c.txt", b"c" * 300)  # what still fits is accepted


def test_quota_checked_while_streaming(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s", max_storage_bytes=1000)
    produced: list[int] = []

    def chunks() -> object:
        for _ in range(100):
            produced.append(1)
            yield b"x" * 100

    with pytest.raises(StorageFullError):
        store.create("big.txt", chunks())  # type: ignore[arg-type]
    assert len(produced) < 100  # stopped early, the rest was never read
    assert store.usage().bytes == 0


def test_full_store_refuses_before_writing(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s", max_storage_bytes=100)
    store.create("a.txt", b"a" * 90)  # file + meta.json exceed the quota
    with pytest.raises(StorageFullError):
        store.create("b.txt", b"b")
    with pytest.raises(StorageFullError):
        store.ensure_capacity()


def test_ensure_capacity(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s", max_storage_bytes=10_000)
    store.create("a.txt", b"a" * 1000)
    store.ensure_capacity(1000)
    with pytest.raises(StorageFullError):
        store.ensure_capacity(9_500)
    SessionStore(tmp_path / "u").ensure_capacity(10**15)  # unlimited


def test_expired_sessions_free_storage(tmp_path: Path) -> None:
    clock = Clock()
    store = SessionStore(tmp_path / "s", ttl=10, max_storage_bytes=1000, clock=clock)
    store.create("a.txt", b"a" * 800)
    with pytest.raises(StorageFullError):
        store.create("b.txt", b"b" * 500)
    clock.now += 11
    store.purge_expired()
    store.create("b.txt", b"b" * 500)


# -- store: session limit ---------------------------------------------------------------


def test_session_limit(tmp_path: Path) -> None:
    clock = Clock()
    store = SessionStore(tmp_path / "s", ttl=100, max_sessions=2, clock=clock)
    store.create("a.txt", TEXT)
    clock.now += 30
    second = store.create("b.txt", TEXT)
    with pytest.raises(SessionLimitError) as info:
        store.create("c.txt", TEXT)
    assert info.value.limit == 2
    assert info.value.retry_after == pytest.approx(70)  # the first one expires then
    assert len(store) == 2
    store.delete(second.id)
    store.create("c.txt", TEXT)


def test_session_limit_frees_up_on_expiry(tmp_path: Path) -> None:
    clock = Clock()
    store = SessionStore(tmp_path / "s", ttl=10, max_sessions=1, clock=clock)
    store.create("a.txt", TEXT)
    with pytest.raises(SessionLimitError):
        store.create("b.txt", TEXT)
    clock.now += 11
    store.create("b.txt", TEXT)


def test_failed_uploads_do_not_hold_a_slot(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s", max_sessions=1)
    for _ in range(3):
        with pytest.raises(AnyDocError):
            store.create("empty.txt", b"")
    store.create("a.txt", TEXT)


def test_uploads_in_progress_count_against_the_limit(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s", max_sessions=1)
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def slow_chunks() -> object:
        started.set()
        release.wait(5)
        yield TEXT

    def upload() -> None:
        try:
            store.create("slow.txt", slow_chunks())  # type: ignore[arg-type]
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    thread = threading.Thread(target=upload)
    thread.start()
    assert started.wait(5)
    try:
        with pytest.raises(SessionLimitError) as info:
            store.create("other.txt", TEXT)
        assert info.value.retry_after is None  # nothing live yet to wait for
    finally:
        release.set()
        thread.join()
    assert not errors
    assert len(store) == 1


@pytest.mark.parametrize("kwargs", [{"max_storage_bytes": -1}, {"max_sessions": -1}])
def test_store_limit_validation(tmp_path: Path, kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        SessionStore(tmp_path / "s", **kwargs)  # type: ignore[arg-type]


# -- settings ---------------------------------------------------------------------------


def test_limit_defaults() -> None:
    settings = ServerSettings()
    assert settings.max_storage_bytes == DEFAULT_MAX_STORAGE_BYTES == 10 * 1024**3
    assert settings.max_sessions == DEFAULT_MAX_SESSIONS == 1000
    assert settings.rate_limit == DEFAULT_RATE_LIMIT == 600.0
    assert settings.rate_burst == DEFAULT_RATE_BURST == 120


def test_limits_from_env() -> None:
    settings = ServerSettings.from_env(
        {
            "ANYDOC_MAX_STORAGE_MB": "1.5",
            "ANYDOC_MAX_SESSIONS": "7",
            "ANYDOC_RATE_LIMIT": "30",
            "ANYDOC_RATE_BURST": "5",
        }
    )
    assert settings.max_storage_bytes == int(1.5 * 1024 * 1024)
    assert settings.max_sessions == 7
    assert settings.rate_limit == 30.0
    assert settings.rate_burst == 5


def test_limits_can_be_disabled_from_env() -> None:
    settings = ServerSettings.from_env(
        {"ANYDOC_MAX_STORAGE_MB": "0", "ANYDOC_MAX_SESSIONS": "0", "ANYDOC_RATE_LIMIT": "0"}
    )
    assert (settings.max_storage_bytes, settings.max_sessions, settings.rate_limit) == (0, 0, 0)


def test_limits_blank_env_keeps_defaults() -> None:
    settings = ServerSettings.from_env({"ANYDOC_RATE_LIMIT": " ", "ANYDOC_MAX_SESSIONS": ""})
    assert settings.rate_limit == DEFAULT_RATE_LIMIT
    assert settings.max_sessions == DEFAULT_MAX_SESSIONS


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ANYDOC_MAX_STORAGE_MB", "lots"),
        ("ANYDOC_MAX_STORAGE_MB", "-1"),
        ("ANYDOC_MAX_SESSIONS", "-2"),
        ("ANYDOC_RATE_LIMIT", "-1"),
        ("ANYDOC_RATE_LIMIT", "inf"),
        ("ANYDOC_RATE_LIMIT", "nan"),
        ("ANYDOC_RATE_BURST", "0"),
        ("ANYDOC_RATE_BURST", "x"),
    ],
)
def test_limits_from_env_invalid(name: str, value: str) -> None:
    with pytest.raises(ValueError):
        ServerSettings.from_env({name: value})
