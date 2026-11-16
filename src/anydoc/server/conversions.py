"""Format conversion of a stored document, backing ``/docs/{id}/convert``.

Conversions run along the lowest-cost path of the global
:class:`~anydoc.core.convert.ConversionGraph`. The result is cached in the session's
``.cache`` folder, keyed by the source file's modification stamp and the target
format, so converting the same document twice does the work once and a changed
document is converted afresh.
"""

from __future__ import annotations

import contextlib
import mimetypes
import os
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePath

from anydoc.converters import load_builtin_converters
from anydoc.core.convert import ConversionGraph, ConversionPathError, Converter, graph
from anydoc.core.errors import AnyDocError, ExternalToolMissingError
from anydoc.core.registry import registry
from anydoc.external import is_available
from anydoc.server.views import CACHE_DIR_NAME

__all__ = [
    "ConversionTarget",
    "ConvertedFile",
    "UnknownTargetError",
    "conversion_targets",
    "convert_document",
    "output_filename",
    "resolve_target",
    "target_extension",
    "target_media_type",
]

_PREFIX = "convert-"
_locks_guard = threading.Lock()
_locks: dict[Path, threading.Lock] = {}


def _folder_lock(folder: Path) -> threading.Lock:
    """Return the lock serialising conversions into one cache folder."""
    with _locks_guard:
        return _locks.setdefault(folder.resolve(), threading.Lock())


class UnknownTargetError(AnyDocError):
    """Raised when a conversion target names no known format or extension."""

    def __init__(self, target: str) -> None:
        self.target = target
        super().__init__(f"Unknown target format: {target!r}")


@dataclass(frozen=True)
class ConversionTarget:
    """A format a document can be converted to, with the chain that gets there."""

    format: str
    extension: str
    media_type: str
    steps: tuple[str, ...]
    cost: float
    available: bool
    requires: tuple[str, ...]
    """External tools the chain needs that are not installed (empty when available)."""


@dataclass(frozen=True)
class ConvertedFile:
    """The result of a conversion: where it is stored and how to serve it."""

    path: Path
    format: str
    filename: str
    media_type: str
    steps: tuple[str, ...]
    cached: bool


def _graph(g: ConversionGraph | None) -> ConversionGraph:
    if g is None:
        load_builtin_converters()
        return graph
    return g


def _step_names(path: list[Converter]) -> tuple[str, ...]:
    return tuple(c.name or f"{c.src}->{c.dst}" for c in path)


def target_extension(format_id: str) -> str:
    """Return the file extension (without dot) used for files of ``format_id``."""
    registry.load_entry_points()
    handler = registry.get(format_id)
    if handler is not None and handler.extensions:
        return str(handler.extensions[0])
    return format_id


def target_media_type(format_id: str) -> str:
    """Return the media type of ``format_id`` (``application/octet-stream`` if unknown)."""
    registry.load_entry_points()
    handler = registry.get(format_id)
    if handler is not None and handler.mime_types:
        return str(handler.mime_types[0])
    guessed, _ = mimetypes.guess_type(f"file.{format_id}")
    return guessed or "application/octet-stream"


def resolve_target(target: str, *, graph_: ConversionGraph | None = None) -> str:
    """Return the format id named by ``target``: a format id or a file extension.

    Matching ignores case and a leading dot, so ``PDF``, ``.md`` and ``jpg`` resolve
    to ``pdf``, ``markdown`` and ``jpeg``.

    Raises:
        UnknownTargetError: if ``target`` names no known format.
    """
    g = _graph(graph_)
    key = target.strip().lower().lstrip(".")
    if not key:
        raise UnknownTargetError(target)
    registry.load_entry_points()
    known = g.formats() | {h.format_id for h in registry.all()}
    if key in known:
        return key
    handlers = registry.by_extension(key)
    if handlers:
        return str(handlers[0].format_id)
    raise UnknownTargetError(target)


def conversion_targets(
    format_id: str, *, graph_: ConversionGraph | None = None
) -> list[ConversionTarget]:
    """List every format ``format_id`` can be converted to, cheapest first.

    Targets that are reachable only through converters whose external tools are
    missing are included with ``available=False`` and the missing tools listed.
    """
    g = _graph(graph_)
    targets: list[ConversionTarget] = []
    for dst in g.targets_from(format_id, skip_unavailable=False):
        try:
            path = g.find_path(format_id, dst)
            available = True
            missing: tuple[str, ...] = ()
        except ConversionPathError:
            path = g.find_path(format_id, dst, skip_unavailable=False)
            available = False
            missing = tuple(sorted({t for c in path for t in c.requires if not is_available(t)}))
        targets.append(
            ConversionTarget(
                format=dst,
                extension=target_extension(dst),
                media_type=target_media_type(dst),
                steps=_step_names(path),
                cost=sum(c.cost for c in path),
                available=available,
                requires=missing,
            )
        )
    targets.sort(key=lambda t: (not t.available, t.cost, t.format))
    return targets


def output_filename(filename: str, format_id: str) -> str:
    """Return ``filename`` with its extension replaced by the one of ``format_id``."""
    stem = PurePath(filename).stem or "document"
    return f"{stem}.{target_extension(format_id)}"


def _stamp(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


def _plan(src_format: str, dst_format: str, g: ConversionGraph) -> list[Converter]:
    try:
        return g.find_path(src_format, dst_format)
    except ConversionPathError:
        try:
            full = g.find_path(src_format, dst_format, skip_unavailable=False)
        except ConversionPathError:
            raise ConversionPathError(
                f"No conversion path from {src_format} to {dst_format}"
            ) from None
        missing = sorted({t for c in full for t in c.requires if not is_available(t)})
        raise ExternalToolMissingError(
            ", ".join(missing),
            f"Converting {src_format} to {dst_format} needs missing external tool: "
            + ", ".join(missing),
        ) from None


def convert_document(
    path: Path,
    src_format: str,
    target: str,
    *,
    filename: str | None = None,
    cache_dir: Path | None = None,
    graph_: ConversionGraph | None = None,
) -> ConvertedFile:
    """Convert the document at ``path`` to ``target`` and return the (cached) result.

    Args:
        path: The stored document.
        src_format: Its detected format id.
        target: Target format id or extension (see :func:`resolve_target`).
        filename: Original file name, used to name the result (default: ``path.name``).
        cache_dir: Where results are kept (default: ``.cache`` beside ``path``).
        graph_: Conversion graph to use (default: the global graph with the built-in
            converters).

    Raises:
        UnknownTargetError: if ``target`` names no known format.
        ConversionPathError: if no converter chain leads to the target.
        ExternalToolMissingError: if a chain exists but needs a missing external tool.
    """
    g = _graph(graph_)
    dst_format = resolve_target(target, graph_=g)
    chain = _plan(src_format, dst_format, g)
    folder = cache_dir if cache_dir is not None else path.parent / CACHE_DIR_NAME
    stamp = _stamp(path)
    ext = target_extension(dst_format)
    result = folder / f"{_PREFIX}{stamp}-{dst_format}.{ext}"
    name = output_filename(filename or path.name, dst_format)
    media_type = target_media_type(dst_format)
    steps = _step_names(chain)
    if not chain:  # already in the target format: serve the stored file itself
        return ConvertedFile(path, dst_format, name, media_type, steps, cached=True)
    with _folder_lock(folder):
        if result.is_file():
            return ConvertedFile(result, dst_format, name, media_type, steps, cached=True)
        folder.mkdir(parents=True, exist_ok=True)
        for stale in folder.glob(f"{_PREFIX}*"):
            if not stale.name.startswith(f"{_PREFIX}{stamp}-"):
                with contextlib.suppress(OSError):
                    stale.unlink()
        tmp = folder / f"{_PREFIX}{uuid.uuid4().hex}.tmp.{ext}"
        try:
            g.convert(path, tmp, src_format, dst_format)
            os.replace(tmp, result)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
    return ConvertedFile(result, dst_format, name, media_type, steps, cached=False)
