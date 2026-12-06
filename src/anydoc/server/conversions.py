"""Format conversion of a stored document, backing ``/docs/{id}/convert``.

Conversions run along the lowest-cost path of the global
:class:`~anydoc.core.convert.ConversionGraph`. The result is cached in the session's
``.cache`` folder, keyed by the source file's modification stamp and the target
format, so converting the same document twice does the work once and a changed
document is converted afresh.

Targets that hold a single page/sheet/frame (PDF → image, XLSX → CSV) convert the first
one by default. A *part selection* (``"all"``, ``"2"``, ``"1-3,5"`` or, for sheets, a
sheet name) converts the chosen parts instead: one part is served as a file of the
target format, several are packed into a ZIP archive.
"""

from __future__ import annotations

import contextlib
import hashlib
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePath

import anydoc
from anydoc.converters import load_builtin_converters
from anydoc.core.convert import ConversionGraph, ConversionPathError, Converter, graph
from anydoc.core.errors import AnyDocError, ExternalToolMissingError
from anydoc.core.registry import registry
from anydoc.external import is_available
from anydoc.server.views import CACHE_DIR_NAME

__all__ = [
    "MAX_PARTS",
    "PART_PARAMS",
    "ConversionTarget",
    "ConvertedFile",
    "InvalidPartSelectionError",
    "UnknownTargetError",
    "conversion_targets",
    "convert_document",
    "output_filename",
    "parse_part_selection",
    "resolve_target",
    "target_extension",
    "target_media_type",
]

_PREFIX = "convert-"
MAX_PARTS = 1000
"""Most parts one conversion may select (each part is converted separately)."""
PART_PARAMS: dict[str, str] = {"page": "pages", "sheet": "sheet", "frame": "frames"}
"""Query parameter that selects parts of each single-part unit."""
ZIP_MEDIA_TYPE = "application/zip"
_RANGE = re.compile(r"^\s*(\d*)\s*(?:(-)\s*(\d*)\s*)?$")
_INVALID_NAME_CHARS = re.compile(r'[\\/:*?"<>|\s\x00-\x1f]+')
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


class InvalidPartSelectionError(AnyDocError):
    """Raised when a page/sheet/frame selection is malformed, out of range or not applicable."""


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
    single_part: str = ""
    """Unit (``page``, ``sheet``) of which only the first is converted; empty if all are."""


@dataclass(frozen=True)
class ConvertedFile:
    """The result of a conversion: where it is stored and how to serve it."""

    path: Path
    format: str
    filename: str
    media_type: str
    steps: tuple[str, ...]
    cached: bool
    partial: bool = False
    """Whether content was left out: only the first of several pages/sheets was converted."""
    part_unit: str = ""
    """The unit left out (``page``, ``sheet``) when ``partial``."""
    parts_total: int | None = None
    """How many such units the source has when ``partial`` (``None`` if unknown)."""
    parts: tuple[int, ...] = ()
    """1-based numbers of the parts converted when a selection was given (else empty)."""
    archive: bool = False
    """Whether the result is a ZIP archive holding one file per selected part."""


@dataclass(frozen=True)
class _Partial:
    unit: str
    total: int | None


def _graph(g: ConversionGraph | None) -> ConversionGraph:
    if g is None:
        load_builtin_converters()
        return graph
    return g


def _single_part(path: list[Converter]) -> str:
    """Return the unit the first lossy step of ``path`` reduces to one, or ``""``."""
    return next((c.single_part for c in path if c.single_part), "")


def _part_names(path: Path) -> list[str | None]:
    """Return the name (or ``None``) of every structural part of ``path``."""
    try:
        doc = anydoc.open(path)
    except AnyDocError as exc:
        raise InvalidPartSelectionError(f"Cannot read the parts of the document: {exc}") from exc
    try:
        return [part.name for part in doc.parts()]
    finally:
        doc.close()


def parse_part_selection(
    spec: str, total: int, *, names: list[str | None] | None = None, unit: str = "page"
) -> list[int]:
    """Return the 0-based part indexes chosen by ``spec``, in the order given.

    ``spec`` is ``all`` (or ``*``) or a comma separated list of 1-based numbers and
    ranges (``3``, ``2-5``, ``4-`` up to the last, ``-2`` from the first). When ``names``
    are given (sheets), an item may also be a part name, matched exactly first and then
    ignoring case. Duplicates are dropped.

    Raises:
        InvalidPartSelectionError: on a malformed or out-of-range selection, or one
            that selects more than :data:`MAX_PARTS` parts.
    """
    text = spec.strip()
    if total < 1:
        raise InvalidPartSelectionError(f"The document has no {unit}s to select")
    labels = [n for n in (names or []) if n]
    if text.lower() in ("all", "*"):
        chosen = list(range(total))
    else:
        chosen = []
        items = [text] if text in labels else text.split(",")
        for item in items:
            chosen.extend(_parse_item(item, total, names or [], unit))
    unique = list(dict.fromkeys(chosen))
    if len(unique) > MAX_PARTS:
        raise InvalidPartSelectionError(
            f"Too many {unit}s selected ({len(unique)}); at most {MAX_PARTS} per conversion"
        )
    return unique


def _parse_item(item: str, total: int, names: list[str | None], unit: str) -> list[int]:
    exact = [i for i, n in enumerate(names) if n is not None and n == item.strip()]
    if exact:
        return exact[:1]
    folded = [i for i, n in enumerate(names) if n is not None and n.lower() == item.strip().lower()]
    if folded:
        return folded[:1]
    match = _RANGE.match(item)
    if match is None or not (match.group(1) or match.group(3)):
        raise InvalidPartSelectionError(f"Invalid {unit} selection item: {item.strip()!r}")
    first_s, dash, last_s = match.groups()
    first = int(first_s) if first_s else 1
    last = (int(last_s) if last_s else total) if dash else first
    for n in (first, last):
        if not 1 <= n <= total:
            raise InvalidPartSelectionError(
                f"{unit.capitalize()} {n} out of range (the document has {total})"
            )
    if first > last:
        raise InvalidPartSelectionError(f"Descending {unit} range: {item.strip()!r}")
    return list(range(first - 1, last))


def _count_parts(path: Path) -> int | None:
    """Return the number of structural parts of ``path`` (``None`` if it cannot be read)."""
    try:
        doc = anydoc.open(path)
    except AnyDocError:
        return None
    try:
        return len(doc.parts())
    except AnyDocError:
        return None
    finally:
        doc.close()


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
                single_part=_single_part(path),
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
    parts: str | None = None,
    part_unit: str | None = None,
) -> ConvertedFile:
    """Convert the document at ``path`` to ``target`` and return the (cached) result.

    Without ``parts`` a single-page/sheet/frame target gets the first part only (flagged
    ``partial``). With ``parts`` (see :func:`parse_part_selection`) the chosen parts are
    converted: one part yields a file of the target format, several a ZIP archive.

    Args:
        path: The stored document.
        src_format: Its detected format id.
        target: Target format id or extension (see :func:`resolve_target`).
        filename: Original file name, used to name the result (default: ``path.name``).
        cache_dir: Where results are kept (default: ``.cache`` beside ``path``).
        graph_: Conversion graph to use (default: the global graph with the built-in
            converters).
        parts: Part selection (``all``, ``1-3,5``, a sheet name...).
        part_unit: The unit ``parts`` was given for (``page``, ``sheet``, ``frame``);
            when set it must match the unit the target reduces.

    Raises:
        UnknownTargetError: if ``target`` names no known format.
        InvalidPartSelectionError: if ``parts`` is invalid or the target has no parts
            to select.
        ConversionPathError: if no converter chain leads to the target.
        ExternalToolMissingError: if a chain exists but needs a missing external tool.
    """
    g = _graph(graph_)
    dst_format = resolve_target(target, graph_=g)
    chain = _plan(src_format, dst_format, g)
    name = output_filename(filename or path.name, dst_format)
    media_type = target_media_type(dst_format)
    folder = cache_dir if cache_dir is not None else path.parent / CACHE_DIR_NAME
    if parts is not None:
        return _convert_parts(
            path, src_format, dst_format, chain, folder, name, parts, part_unit, g
        )
    result, cached, partial = _produce(path, src_format, dst_format, folder, _stamp(path), g)
    return ConvertedFile(
        result,
        dst_format,
        name,
        media_type,
        _step_names(chain),
        cached=cached,
        partial=partial is not None,
        part_unit=partial.unit if partial else "",
        parts_total=partial.total if partial else None,
    )


def _produce(
    source: Path, src_format: str, dst_format: str, folder: Path, stamp: str, g: ConversionGraph
) -> tuple[Path, bool, _Partial | None]:
    """Return the (cached) ``dst_format`` rendition of ``source`` and what it left out.

    A chain is cut before its last single-part step: the input of that step is produced
    (and cached) first so that its pages/sheets can be counted.
    """
    chain = g.find_path(src_format, dst_format)
    if not chain:  # already in the target format: serve the stored file itself
        return source, True, None
    start, start_format, partial = source, src_format, None
    lossy = [i for i, step in enumerate(chain) if step.single_part]
    if lossy:
        step = chain[lossy[-1]]
        if lossy[-1] > 0:
            start, _, partial = _produce(source, src_format, step.src, folder, stamp, g)
            start_format = step.src
        total = _count_parts(start)
        if partial is None and total != 1:
            partial = _Partial(step.single_part, total)
    ext = target_extension(dst_format)
    result = folder / f"{_PREFIX}{stamp}-{dst_format}.{ext}"
    with _folder_lock(folder):
        if result.is_file():
            return result, True, partial
        folder.mkdir(parents=True, exist_ok=True)
        for stale in folder.glob(f"{_PREFIX}*"):
            if not stale.name.startswith(f"{_PREFIX}{stamp}-"):
                with contextlib.suppress(OSError):
                    stale.unlink()
        tmp = folder / f"{_PREFIX}{uuid.uuid4().hex}.tmp.{ext}"
        try:
            g.convert(start, tmp, start_format, dst_format)
            os.replace(tmp, result)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
    return result, False, partial


def _convert_parts(
    source: Path,
    src_format: str,
    dst_format: str,
    chain: list[Converter],
    folder: Path,
    name: str,
    spec: str,
    part_unit: str | None,
    g: ConversionGraph,
) -> ConvertedFile:
    """Convert the selected parts of ``source``: one file, or a ZIP of several."""
    lossy = [i for i, step in enumerate(chain) if step.single_part]
    if not lossy:
        unit = part_unit or "part"
        raise InvalidPartSelectionError(
            f"Converting {src_format} to {dst_format} keeps the whole document; "
            f"there are no {unit}s to select"
        )
    k = lossy[-1]
    step = chain[k]
    if part_unit is not None and part_unit != step.single_part:
        wanted = PART_PARAMS.get(step.single_part, step.single_part)
        raise InvalidPartSelectionError(
            f"Converting {src_format} to {dst_format} selects {step.single_part}s "
            f"(use {wanted}=), not {part_unit}s"
        )
    if step.part_func is None:
        raise InvalidPartSelectionError(
            f"Converter {step.name or step.src + '->' + step.dst} cannot select {step.single_part}s"
        )
    stamp = _stamp(source)
    start, earlier = source, None
    if k > 0:
        start, _, earlier = _produce(source, src_format, step.src, folder, stamp, g)
    names = _part_names(start)
    indexes = parse_part_selection(
        spec,
        len(names),
        names=names if step.single_part == "sheet" else None,
        unit=step.single_part,
    )
    ext = target_extension(dst_format)
    stem = PurePath(name).stem
    entries = _entry_names(stem, ext, step.single_part, indexes, names)
    archive = len(indexes) > 1
    digest = hashlib.sha256(",".join(map(str, indexes)).encode()).hexdigest()[:16]
    out_ext = "zip" if archive else ext
    result = folder / f"{_PREFIX}{stamp}-{dst_format}-{step.single_part}-{digest}.{out_ext}"
    cached = True
    with _folder_lock(folder):
        if not result.is_file():
            cached = False
            folder.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=f"{_PREFIX}{uuid.uuid4().hex}-", dir=folder))
            tmp = folder / f"{_PREFIX}{uuid.uuid4().hex}.tmp.{out_ext}"
            try:
                files = [
                    _convert_one(start, work, i, index, chain[k:])
                    for i, index in enumerate(indexes)
                ]
                if archive:
                    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                        for file, entry in zip(files, entries, strict=True):
                            zf.write(file, entry)
                else:
                    shutil.copyfile(files[0], tmp)
                os.replace(tmp, result)
            finally:
                shutil.rmtree(work, ignore_errors=True)
                with contextlib.suppress(OSError):
                    tmp.unlink()
    total = len(names)
    return ConvertedFile(
        result,
        "zip" if archive else dst_format,
        f"{stem}-{ext}.zip" if archive else entries[0],
        ZIP_MEDIA_TYPE if archive else target_media_type(dst_format),
        _step_names(chain),
        cached=cached,
        partial=earlier is not None or len(indexes) < total,
        part_unit=earlier.unit if earlier is not None else step.single_part,
        parts_total=earlier.total if earlier is not None else total,
        parts=tuple(i + 1 for i in indexes),
        archive=archive,
    )


def _convert_one(start: Path, work: Path, n: int, index: int, steps: list[Converter]) -> Path:
    """Run ``steps`` on part ``index`` of ``start``; the first step selects the part."""
    current = start
    for i, step in enumerate(steps):
        out = work / f"{n}-{i}.{target_extension(step.dst)}"
        if i == 0:
            assert step.part_func is not None
            step.part_func(current, out, index)
        else:
            step.func(current, out)
        if not out.exists():
            label = step.name or f"{step.src}->{step.dst}"
            raise ConversionPathError(f"Converter {label} produced no output")
        current = out
    return current


def _entry_names(
    stem: str, ext: str, unit: str, indexes: list[int], names: list[str | None]
) -> list[str]:
    """Return a unique, file-system safe file name for every selected part."""
    width = max(3, len(str(len(names))))
    used: set[str] = set()
    result: list[str] = []
    for index in indexes:
        label = ""
        if unit == "sheet" and names[index]:
            label = _INVALID_NAME_CHARS.sub("_", str(names[index])).strip("_.")[:64]
        if not label:
            label = f"{index + 1:0{width}d}"
        candidate, n = f"{stem}-{label}", 1
        while candidate.lower() in used:
            n += 1
            candidate = f"{stem}-{label}_{n}"
        used.add(candidate.lower())
        result.append(f"{candidate}.{ext}")
    return result
