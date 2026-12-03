"""Security checks for untrusted documents: ZIP bombs, macros and type spoofing.

The functions here never execute anything from a document. They are used by the API
server on every upload (see :class:`UploadPolicy` and :func:`secure_file`) and can be
used on their own:

* :func:`check_zip` rejects ZIP containers (OOXML, ODF, EPUB) whose entry count,
  total uncompressed size or compression ratio exceed :class:`ZipLimits`
  (architecture defaults: ratio 100:1, 1 GB uncompressed).
* :func:`find_macros` lists macro parts (VBA projects, ODF Basic/script libraries,
  Excel 4.0 macro sheets, VBA storages in legacy OLE files); :func:`strip_macros`
  removes the removable ones from OOXML and ODF packages so the result is a plain,
  macro-free document.
* :func:`check_declared_type` rejects a file whose name extension or declared MIME
  type claims a different kind of file than its content.
"""

from __future__ import annotations

import io
import os
import posixpath
import re
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from lxml import etree

from anydoc.core.detect import MIME_TYPES
from anydoc.core.errors import (
    CorruptFileError,
    FormatMismatchError,
    MacroRejectedError,
    ZipBombError,
)

__all__ = [
    "MACRO_ENABLED_EXTENSIONS",
    "MacroPolicy",
    "MacroReport",
    "UploadPolicy",
    "UploadReport",
    "ZipLimits",
    "ZipStats",
    "check_declared_type",
    "check_zip",
    "find_macros",
    "format_for_extension",
    "format_for_mime",
    "macro_free_filename",
    "secure_file",
    "strip_macros",
]

MacroPolicy = Literal["strip", "reject", "keep"]

_MIB = 1024 * 1024
_CHUNK = _MIB
_ZIP_FORMATS = frozenset({"docx", "xlsx", "pptx", "odt", "ods", "odp", "epub"})
_OOXML_FORMATS = frozenset({"docx", "xlsx", "pptx"})
_ODF_FORMATS = frozenset({"odt", "ods", "odp"})
_OLE_FORMATS = frozenset({"doc", "xls", "ppt"})


# -- ZIP bomb protection ------------------------------------------------------------------


@dataclass(frozen=True)
class ZipLimits:
    """Limits applied to ZIP based documents.

    Attributes:
        max_ratio: Largest uncompressed/compressed size ratio, for the whole archive
            and for each entry (architecture default 100:1).
        max_total_bytes: Largest total uncompressed size (default 1 GiB).
        max_entries: Largest number of entries.
        ratio_min_bytes: Entries (and archives) smaller than this when uncompressed
            are not ratio-checked: tiny, highly repetitive XML parts are harmless.
    """

    max_ratio: float = 100.0
    max_total_bytes: int = 1024 * _MIB
    max_entries: int = 10_000
    ratio_min_bytes: int = _MIB

    def __post_init__(self) -> None:
        if self.max_ratio < 1:
            raise ValueError("max_ratio must be at least 1")
        if self.max_total_bytes <= 0:
            raise ValueError("max_total_bytes must be positive")
        if self.max_entries <= 0:
            raise ValueError("max_entries must be positive")
        if self.ratio_min_bytes < 0:
            raise ValueError("ratio_min_bytes must not be negative")


@dataclass(frozen=True)
class ZipStats:
    """What :func:`check_zip` measured."""

    entries: int
    compressed_bytes: int
    uncompressed_bytes: int

    @property
    def ratio(self) -> float:
        """Overall uncompressed/compressed ratio."""
        return self.uncompressed_bytes / max(self.compressed_bytes, 1)


def _unsafe_name(name: str) -> bool:
    if name.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", name):
        return True
    return ".." in re.split(r"[/\\]", name)


def check_zip(
    source: str | Path | bytes, limits: ZipLimits | None = None, *, verify: bool = True
) -> ZipStats:
    """Check a ZIP container against ``limits`` without extracting it to disk.

    The central directory is checked first (entry count, declared sizes, ratios,
    absolute or ``..`` entry names). With ``verify`` every entry is then decompressed
    in streaming fashion (nothing is kept in memory) to make sure the data matches
    the directory (CRC) and stays within the total limit.

    Raises:
        ZipBombError: a limit is exceeded or an entry name escapes the archive.
        CorruptFileError: the archive is unreadable or an entry fails its CRC check.
    """
    lim = limits or ZipLimits()
    try:
        zf = zipfile.ZipFile(Path(source) if isinstance(source, str | Path) else io.BytesIO(source))
    except (zipfile.BadZipFile, OSError) as exc:
        raise CorruptFileError(f"Unreadable ZIP container: {exc}") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > lim.max_entries:
            raise ZipBombError(f"ZIP has {len(infos)} entries (limit {lim.max_entries})")
        total = 0
        compressed = 0
        for info in infos:
            if _unsafe_name(info.filename):
                raise ZipBombError(f"ZIP entry escapes the archive: {info.filename!r}")
            total += info.file_size
            compressed += info.compress_size
            if total > lim.max_total_bytes:
                raise ZipBombError(f"ZIP expands to more than {lim.max_total_bytes} bytes (limit)")
            _check_ratio(info.file_size, info.compress_size, lim, info.filename)
        _check_ratio(total, compressed, lim, None)
        if verify:
            actual = 0
            for info in infos:
                if info.is_dir():
                    continue
                try:
                    with zf.open(info) as fh:
                        while chunk := fh.read(_CHUNK):
                            actual += len(chunk)
                            if actual > lim.max_total_bytes:
                                raise ZipBombError(
                                    f"ZIP expands to more than {lim.max_total_bytes} bytes"
                                )
                except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError) as exc:
                    raise CorruptFileError(f"Corrupt ZIP entry {info.filename!r}: {exc}") from exc
                except NotImplementedError as exc:
                    raise CorruptFileError(
                        f"Unsupported ZIP entry {info.filename!r}: {exc}"
                    ) from exc
                except RuntimeError as exc:  # encrypted entry
                    raise CorruptFileError(f"Encrypted ZIP entry {info.filename!r}") from exc
    return ZipStats(len(infos), compressed, total)


def _check_ratio(size: int, compressed: int, lim: ZipLimits, name: str | None) -> None:
    if size < lim.ratio_min_bytes or size <= lim.max_ratio * max(compressed, 1):
        return
    what = f"entry {name!r}" if name is not None else "archive"
    raise ZipBombError(
        f"ZIP {what} has a compression ratio of {size / max(compressed, 1):.0f}:1 "
        f"(limit {lim.max_ratio:g}:1)"
    )


# -- macros -------------------------------------------------------------------------------

_VBA_PART_RE = re.compile(
    r"(?:^|/)(?:vbaProject\.bin|vbaProjectSignature[A-Za-z0-9]*\.bin|vbaData\.xml)$",
    re.IGNORECASE,
)
_XLM_RE = re.compile(r"^xl/macrosheets/", re.IGNORECASE)
_ODF_SCRIPT_DIRS = ("Basic/", "Scripts/")
_OLE_VBA_MARKER = "_VBA_PROJECT".encode("utf-16-le")
_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_MANIFEST_NS = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"
_SCRIPT_NS = "urn:oasis:names:tc:opendocument:xmlns:script:1.0"
_OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_VBA_CONTENT_TYPE = "application/vnd.ms-office.vbaProject"

# Main-part content types of macro-enabled OOXML packages -> their macro-free twins.
_MACRO_FREE_CONTENT_TYPES = {
    "application/vnd.ms-word.document.macroEnabled.main+xml": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    ),
    "application/vnd.ms-word.template.macroEnabledTemplate.main+xml": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
    ),
    "application/vnd.ms-excel.sheet.macroEnabled.main+xml": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    ),
    "application/vnd.ms-excel.template.macroEnabled.main+xml": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml"
    ),
    "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
    ),
    "application/vnd.ms-powerpoint.template.macroEnabled.main+xml": (
        "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
    ),
    "application/vnd.ms-powerpoint.slideshow.macroEnabled.main+xml": (
        "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml"
    ),
}

#: Macro-enabled extensions and the macro-free extension of the same document type.
MACRO_ENABLED_EXTENSIONS = {
    "docm": "docx",
    "dotm": "dotx",
    "xlsm": "xlsx",
    "xltm": "xltx",
    "pptm": "pptx",
    "potm": "potx",
    "ppsm": "ppsx",
}


@dataclass(frozen=True)
class MacroReport:
    """Result of :func:`strip_macros`.

    Attributes:
        removed: Package entries that were removed (VBA projects, signatures, their
            relationship parts, ODF Basic/script libraries).
        remaining: Macro content that cannot be removed without breaking the
            document (Excel 4.0 macro sheets, VBA storages of legacy OLE files).
    """

    removed: tuple[str, ...] = ()
    remaining: tuple[str, ...] = ()


def _is_macro_entry(name: str, fmt: str) -> bool:
    if fmt in _OOXML_FORMATS:
        return bool(_VBA_PART_RE.search(name))
    if fmt in _ODF_FORMATS:
        return name.startswith(_ODF_SCRIPT_DIRS)
    return False


def _zip_entries(path: Path) -> list[str]:
    try:
        with zipfile.ZipFile(path) as zf:
            return zf.namelist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise CorruptFileError(f"Unreadable ZIP container: {exc}") from exc


def _ole_has_vba(path: Path) -> bool:
    overlap = len(_OLE_VBA_MARKER) - 1
    tail = b""
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            if _OLE_VBA_MARKER in tail + chunk:
                return True
            tail = chunk[-overlap:]
    return False


def find_macros(path: str | Path, fmt: str) -> list[str]:
    """Return the macro content of a document of format ``fmt`` (as detected).

    OOXML: VBA project/signature/data parts and Excel 4.0 macro sheets; ODF: entries
    of the ``Basic/`` and ``Scripts/`` libraries; legacy ``doc``/``xls``/``ppt``:
    ``"_VBA_PROJECT"`` when a VBA storage is present. Other formats have none.
    """
    p = Path(path)
    if fmt in _OOXML_FORMATS:
        return [n for n in _zip_entries(p) if _VBA_PART_RE.search(n) or _XLM_RE.match(n)]
    if fmt in _ODF_FORMATS:
        return [n for n in _zip_entries(p) if n.startswith(_ODF_SCRIPT_DIRS)]
    if fmt in _OLE_FORMATS and _ole_has_vba(p):
        return ["_VBA_PROJECT"]
    return []


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _parse(data: bytes, name: str) -> etree._Element:
    try:
        return etree.fromstring(data, _xml_parser())
    except etree.XMLSyntaxError as exc:
        raise CorruptFileError(f"Malformed XML in {name}: {exc}") from exc


def _serialize(root: etree._Element) -> bytes:
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True))


def _rels_source_dir(rels_name: str) -> str:
    # "word/_rels/document.xml.rels" -> "word"; "_rels/.rels" -> ""
    parent = posixpath.dirname(posixpath.dirname(rels_name))
    return parent


def _fix_rels(data: bytes, name: str, removed: set[str]) -> bytes | None:
    root = _parse(data, name)
    base = _rels_source_dir(name)
    changed = False
    for rel in list(root.iter(f"{{{_RELS_NS}}}Relationship")):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target", "")
        resolved = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath(posixpath.join(base, target))
        )
        if resolved in removed or _VBA_PART_RE.search(resolved):
            parent = rel.getparent()
            if parent is not None:
                parent.remove(rel)
                changed = True
    return _serialize(root) if changed else None


def _fix_content_types(data: bytes, removed: set[str], remaining: list[str]) -> bytes | None:
    root = _parse(data, "[Content_Types].xml")
    changed = False
    overrides: set[str] = set()
    for node in list(root):
        tag = etree.QName(node).localname
        if tag == "Override":
            part = (node.get("PartName") or "").lstrip("/")
            if part in removed:
                root.remove(node)
                changed = True
                continue
            overrides.add(part.lower())
            ctype = node.get("ContentType", "")
            if ctype in _MACRO_FREE_CONTENT_TYPES:
                node.set("ContentType", _MACRO_FREE_CONTENT_TYPES[ctype])
                changed = True
    for node in list(root):
        if (
            etree.QName(node).localname == "Default"
            and node.get("ContentType") == _VBA_CONTENT_TYPE
        ):
            ext = (node.get("Extension") or "").lower()
            still_used = any(
                n.lower().endswith(f".{ext}") and n.lower() not in overrides for n in remaining
            )
            if not still_used:
                root.remove(node)
                changed = True
    return _serialize(root) if changed else None


def _fix_manifest(data: bytes) -> bytes | None:
    root = _parse(data, "META-INF/manifest.xml")
    changed = False
    for entry in list(root.iter(f"{{{_MANIFEST_NS}}}file-entry")):
        if (entry.get(f"{{{_MANIFEST_NS}}}full-path") or "").startswith(_ODF_SCRIPT_DIRS):
            parent = entry.getparent()
            if parent is not None:
                parent.remove(entry)
                changed = True
    return _serialize(root) if changed else None


def _fix_odf_events(data: bytes, name: str) -> bytes | None:
    if b"event-listener" not in data and b"office:scripts" not in data:
        return None
    root = _parse(data, name)
    changed = False
    for tag in (f"{{{_SCRIPT_NS}}}event-listener", f"{{{_OFFICE_NS}}}scripts"):
        for node in list(root.iter(tag)):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
                changed = True
    return _serialize(root) if changed else None


def strip_macros(path: str | Path, fmt: str) -> MacroReport:
    """Remove macros from the document at ``path`` (format ``fmt``) in place.

    OOXML: VBA project, signature and data parts are removed together with the
    relationships and content-type entries pointing at them, and a macro-enabled
    main content type (``.docm``/``.xlsm``/``.pptm`` and templates) becomes its
    macro-free twin. ODF: the ``Basic/`` and ``Scripts/`` libraries, their manifest
    entries and script event listeners in ``content.xml``/``styles.xml`` are removed.
    Entry order, compression and timestamps of the other entries are kept, and the
    file is replaced atomically. Legacy OLE files and Excel 4.0 macro sheets cannot
    be cleaned without breaking the document: they are reported in ``remaining``.

    Raises:
        CorruptFileError: the package or one of the XML parts it rewrites is unreadable.
    """
    p = Path(path)
    if fmt in _OLE_FORMATS:
        return MacroReport(remaining=tuple(find_macros(p, fmt)))
    if fmt not in _OOXML_FORMATS and fmt not in _ODF_FORMATS:
        return MacroReport()
    names = _zip_entries(p)
    removed = {n for n in names if _is_macro_entry(n, fmt)}
    # The relationships of a removed part go with it ("word/_rels/vbaProject.bin.rels").
    removed |= {
        rels
        for part in list(removed)
        if (
            rels := posixpath.join(
                posixpath.dirname(part), "_rels", f"{posixpath.basename(part)}.rels"
            )
        )
        in names
    }
    remaining = [n for n in names if fmt in _OOXML_FORMATS and _XLM_RE.match(n)]
    macro_ct = False
    if fmt in _OOXML_FORMATS and "[Content_Types].xml" in names:
        with zipfile.ZipFile(p) as zf:
            ct = zf.read("[Content_Types].xml")
        macro_ct = any(key.encode() in ct for key in _MACRO_FREE_CONTENT_TYPES)
    if not removed and not macro_ct:
        return MacroReport(remaining=tuple(remaining))
    kept = [n for n in names if n not in removed]
    fd, tmp_name = tempfile.mkstemp(prefix=".strip-", suffix=p.suffix, dir=p.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(p) as src, zipfile.ZipFile(tmp, "w") as dst:
            for info in src.infolist():
                if info.filename in removed:
                    continue
                data = src.read(info)
                new = _rewrite_entry(info.filename, data, fmt, removed, kept)
                dst.writestr(info, data if new is None else new)
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return MacroReport(removed=tuple(sorted(removed)), remaining=tuple(remaining))


def _rewrite_entry(
    name: str, data: bytes, fmt: str, removed: set[str], kept: list[str]
) -> bytes | None:
    if fmt in _OOXML_FORMATS:
        if name == "[Content_Types].xml":
            return _fix_content_types(data, removed, kept)
        if name.endswith(".rels"):
            return _fix_rels(data, name, removed)
        return None
    if name == "META-INF/manifest.xml":
        return _fix_manifest(data)
    if name in ("content.xml", "styles.xml"):
        return _fix_odf_events(data, name)
    return None


def macro_free_filename(filename: str) -> str:
    """Return ``filename`` with a macro-enabled extension replaced (``a.docm`` -> ``a.docx``)."""
    stem, dot, ext = filename.rpartition(".")
    if not dot or not stem:
        return filename
    new_ext = MACRO_ENABLED_EXTENSIONS.get(ext.lower())
    return f"{stem}.{new_ext}" if new_ext else filename


# -- declared type validation ----------------------------------------------------------

_EXTENSION_FORMATS: dict[str, str] = {fmt: fmt for fmt in MIME_TYPES} | {
    "jpg": "jpeg",
    "jpe": "jpeg",
    "jfif": "jpeg",
    "tif": "tiff",
    "htm": "html",
    "xhtml": "html",
    "md": "markdown",
    "markdown": "markdown",
    "yml": "yaml",
    "text": "txt",
    "log": "txt",
    "docm": "docx",
    "dotx": "docx",
    "dotm": "docx",
    "xlsm": "xlsx",
    "xltx": "xlsx",
    "xltm": "xlsx",
    "pptm": "pptx",
    "potx": "pptx",
    "potm": "pptx",
    "ppsx": "pptx",
    "ppsm": "pptx",
    "ott": "odt",
    "ots": "ods",
    "otp": "odp",
    "dot": "doc",
    "xlt": "xls",
    "pot": "ppt",
    "pps": "ppt",
}

_MIME_FORMATS: dict[str, str] = {mime: fmt for fmt, mime in MIME_TYPES.items()} | {
    "image/jpg": "jpeg",
    "image/pjpeg": "jpeg",
    "image/x-png": "png",
    "image/x-ms-bmp": "bmp",
    "image/x-bmp": "bmp",
    "image/tif": "tiff",
    "image/x-tiff": "tiff",
    "application/x-pdf": "pdf",
    "application/vnd.ms-word.document.macroenabled.12": "docx",
    "application/vnd.ms-excel.sheet.macroenabled.12": "xlsx",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12": "pptx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.template": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": "pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.template": "pptx",
    "text/rtf": "rtf",
    "application/x-rtf": "rtf",
    "application/xhtml+xml": "html",
    "text/xml": "xml",
    "text/json": "json",
    "text/x-markdown": "markdown",
    "application/x-yaml": "yaml",
    "text/yaml": "yaml",
    "text/x-yaml": "yaml",
    "application/dxf": "dxf",
    "image/x-dxf": "dxf",
    "application/acad": "dwg",
    "image/x-dwg": "dwg",
    "application/dwg": "dwg",
}

# Formats whose detection is a heuristic over text; mix-ups among them are not spoofing.
_TEXT_FORMATS = frozenset(
    {"txt", "csv", "tsv", "markdown", "yaml", "json", "xml", "html", "svg", "rtf", "dxf"}
)

# (claimed, detected) pairs that occur with legitimate files.
_COMPATIBLE: frozenset[tuple[str, str]] = frozenset(
    {
        # Word/Excel save RTF, HTML, XML and text under legacy extensions.
        *((legacy, text) for legacy in ("doc", "xls") for text in ("rtf", "html", "xml", "txt")),
        ("xls", "csv"),
        ("xls", "tsv"),
        # Browsers on Windows report CSV uploads as Excel files.
        ("xlsx", "csv"),
        # Text files that happen to look like another text dialect.
        ("xml", "svg"),
    }
)


def format_for_extension(filename: str | None) -> str | None:
    """Return the format a file name's extension claims, or ``None`` if unknown."""
    if not filename:
        return None
    stem, dot, ext = filename.rpartition(".")
    if not dot or not stem:
        return None
    return _EXTENSION_FORMATS.get(ext.lower())


def format_for_mime(content_type: str | None) -> str | None:
    """Return the format a MIME type claims; generic types (octet-stream...) give ``None``."""
    if not content_type:
        return None
    mime = content_type.split(";", 1)[0].strip().lower()
    return _MIME_FORMATS.get(mime)


def _compatible(claimed: str, detected: str) -> bool:
    if claimed == detected:
        return True
    if claimed in _TEXT_FORMATS and detected in _TEXT_FORMATS:
        return True
    return (claimed, detected) in _COMPATIBLE


def check_declared_type(
    detected: str, filename: str | None = None, content_type: str | None = None
) -> None:
    """Reject a file whose name or declared MIME type contradicts its detected format.

    Unknown extensions and generic MIME types (``application/octet-stream``) are not
    checked; mix-ups between text dialects (``.txt`` holding CSV, ...) and common
    legitimate cases (RTF saved as ``.doc``, CSV declared as an Excel file) are
    accepted.

    Raises:
        FormatMismatchError: e.g. ``photo.png`` whose content is HTML, or a PDF
            uploaded as ``report.docx``.
    """
    claims = (
        ("file name", filename, format_for_extension(filename)),
        ("declared type", content_type, format_for_mime(content_type)),
    )
    for what, value, claimed in claims:
        if claimed is not None and not _compatible(claimed, detected):
            raise FormatMismatchError(
                f"The {what} {value!r} claims {claimed!r} but the content is {detected!r}"
            )


# -- upload policy --------------------------------------------------------------------


@dataclass(frozen=True)
class UploadPolicy:
    """Security policy applied to every uploaded document.

    Attributes:
        zip_limits: Limits for ZIP based formats (``None`` disables the check).
        macro_policy: ``"strip"`` removes removable macros (default), ``"reject"``
            refuses documents with any macro content, ``"keep"`` leaves them.
        check_type: Whether the file name / declared MIME type must agree with the
            detected format.
    """

    zip_limits: ZipLimits | None = field(default_factory=ZipLimits)
    macro_policy: MacroPolicy = "strip"
    check_type: bool = True

    def __post_init__(self) -> None:
        if self.macro_policy not in ("strip", "reject", "keep"):
            raise ValueError(f"macro_policy must be strip, reject or keep: {self.macro_policy!r}")


@dataclass(frozen=True)
class UploadReport:
    """Outcome of :func:`secure_file`.

    Attributes:
        macros_removed: Entries removed by macro stripping.
        macros: Macro content still present (kept by policy or not removable).
        filename: File name to store the document under (a macro-enabled extension
            is replaced once its macros are gone).
    """

    macros_removed: tuple[str, ...] = ()
    macros: tuple[str, ...] = ()
    filename: str = ""


def secure_file(
    path: str | Path,
    fmt: str,
    policy: UploadPolicy | None = None,
    *,
    filename: str | None = None,
    content_type: str | None = None,
) -> UploadReport:
    """Apply ``policy`` to the uploaded file at ``path`` whose detected format is ``fmt``.

    Order: declared type check, ZIP limits, then macros (stripped in place when the
    policy is ``"strip"``).

    Raises:
        FormatMismatchError: the name or declared type contradicts the content.
        ZipBombError: a ZIP limit is exceeded.
        MacroRejectedError: the policy is ``"reject"`` and the document has macros.
        CorruptFileError: the container is unreadable.
    """
    pol = policy or UploadPolicy()
    p = Path(path)
    name = filename if filename is not None else p.name
    if pol.check_type:
        check_declared_type(fmt, name, content_type)
    if pol.zip_limits is not None and fmt in _ZIP_FORMATS:
        check_zip(p, pol.zip_limits)
    if pol.macro_policy == "keep":
        return UploadReport(macros=tuple(find_macros(p, fmt)), filename=name)
    if pol.macro_policy == "reject":
        found = find_macros(p, fmt)
        if found:
            raise MacroRejectedError(
                f"Documents with macros are not accepted ({', '.join(found[:5])})"
            )
        return UploadReport(filename=name)
    report = strip_macros(p, fmt)
    new_name = macro_free_filename(name) if fmt in _OOXML_FORMATS else name
    return UploadReport(macros_removed=report.removed, macros=report.remaining, filename=new_name)
