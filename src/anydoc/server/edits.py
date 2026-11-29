"""Editing of stored documents through *operation* JSON, with undo/redo snapshots.

An edit request is a list of operations such as
``{"op": "rotate_pages", "params": {"angle": 90, "pages": [0]}}``. Each operation maps
onto a format-specific editing method (``PdfDocument.rotate_pages``,
``DocxDocument.replace_text``…); its
parameters are validated against an allow-list model before anything is touched, so
API clients can never reach options such as local font paths or passwords.

A batch is applied all-or-nothing: the document is opened, every operation runs in
memory, the result is written to a temporary file and only then replaces the session
file. Before the replacement the previous file is kept as a *version snapshot* in the
session's ``.versions`` folder, which backs :meth:`DocumentEditor.undo` and
:meth:`DocumentEditor.redo`.

Like :mod:`anydoc.server.views`, this module works on plain paths and can be used
without the web framework.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

import anydoc
from anydoc.core.errors import AnyDocError, OperationNotSupportedError, SecurityLimitError
from anydoc.core.model import Document

__all__ = [
    "DEFAULT_MAX_HISTORY",
    "MAX_OPERATIONS",
    "VERSIONS_DIR_NAME",
    "DocumentEditor",
    "EditHistory",
    "EditResult",
    "HistoryEntry",
    "InvalidOperationError",
    "NothingToRedoError",
    "NothingToUndoError",
    "OperationSpec",
    "Resolver",
    "editable_formats",
    "operation_specs",
]

VERSIONS_DIR_NAME = ".versions"
"""Sub-directory of a session folder that holds version snapshots and the history."""

DEFAULT_MAX_HISTORY = 20
"""Default number of undo steps kept per document."""

MAX_OPERATIONS = 100
"""Largest number of operations accepted in one edit request."""

_HISTORY_NAME = "history.json"

Resolver = Callable[[str], tuple[Path, str]]
"""Map another session id to its ``(path, format)`` (used by ``merge``)."""


class InvalidOperationError(AnyDocError):
    """An edit operation is unknown, malformed or cannot be applied to the document."""


class NothingToUndoError(AnyDocError):
    """Undo was requested but there is no earlier version."""


class NothingToRedoError(AnyDocError):
    """Redo was requested but nothing has been undone since the last edit."""


# -- operation parameter models ---------------------------------------------------------


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Rect = tuple[float, float, float, float]
_Color = str | tuple[float, float, float]
_Pages = list[int] | None


class _NoParams(_Params):
    pass


class _RotatePages(_Params):
    angle: int = Field(description="Clockwise rotation, a multiple of 90.")
    pages: _Pages = Field(default=None, description="0-based pages; all when omitted.")


class _ReorderPages(_Params):
    order: list[int] = Field(min_length=1, description="Permutation of the 0-based pages.")


class _DeletePages(_Params):
    pages: list[int] = Field(min_length=1, description="0-based pages to delete.")


class _InsertBlankPage(_Params):
    index: int = Field(ge=0, description="Insert before this page; page count appends.")
    size: tuple[float, float] | None = Field(
        default=None, description="Width and height in points; defaults to a neighbour page."
    )


class _Merge(_Params):
    documents: list[str] = Field(
        min_length=1, max_length=50, description="Ids of other PDF sessions to append, in order."
    )


class _TextWatermark(_Params):
    text: str = Field(min_length=1, max_length=500)
    pages: _Pages = None
    font_size: float = Field(default=48, gt=0, le=1000)
    color: _Color = "#808080"
    opacity: float = Field(default=0.3, ge=0, le=1)
    angle: float = 45
    tile: bool = False
    under: bool = False


class _HeaderFooter(_Params):
    header: str | tuple[str, str, str] | None = None
    footer: str | tuple[str, str, str] | None = None
    pages: _Pages = None
    align: Literal["left", "center", "right"] = "center"
    font_size: float = Field(default=10, gt=0, le=200)
    color: _Color = "#000000"
    margin: float = Field(default=36, ge=0)
    start: int = 1


class _PageNumbers(_Params):
    fmt: str = Field(default="{page} / {total}", max_length=200)
    position: str = "bottom-center"
    pages: _Pages = None
    start: int = 1
    font_size: float = Field(default=10, gt=0, le=200)
    color: _Color = "#000000"
    margin: float = Field(default=36, ge=0)


class _Highlight(_Params):
    page: int = Field(ge=0)
    rects: list[Rect] = Field(min_length=1, description="Rectangles (x0, y0, x1, y1) in points.")
    color: _Color = "FFFF00"
    contents: str = ""
    author: str | None = None


class _TextAnnotation(_Params):
    page: int = Field(ge=0)
    text: str
    rect: Rect | None = Field(default=None, description="Free-text box; a note when omitted.")
    point: tuple[float, float] | None = None
    font_size: float = Field(default=12, gt=0, le=200)
    color: _Color = "000000"
    author: str | None = None


class _Rectangle(_Params):
    page: int = Field(ge=0)
    rect: Rect
    color: _Color = "FF0000"
    fill: _Color | None = None
    width: float = Field(default=1.5, ge=0)
    contents: str = ""
    author: str | None = None


class _Stamp(_Params):
    page: int = Field(ge=0)
    label: str = Field(min_length=1, max_length=100)
    rect: Rect
    color: _Color = "CC0000"
    author: str | None = None


class _RemoveAnnotations(_Params):
    pages: _Pages = None
    types: set[str] | None = Field(default=None, description="Subtypes such as `Highlight`.")


class _Bookmark(_Params):
    title: str = Field(min_length=1)
    page: int = Field(ge=0)
    level: int = Field(default=0, ge=0)


class _SetBookmarks(_Params):
    bookmarks: list[_Bookmark]


class _FillForm(_Params):
    values: dict[str, str | bool | int | float | list[str]] = Field(min_length=1)
    flatten: bool = False


# -- DOCX parameter models --------------------------------------------------------------

_Alignment = Literal["left", "center", "right", "justify"]
_CellValue = str | int | float | bool | None
_Unit = Literal["mm", "pt", "in"]


class _RunFormat(_Params):
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    strike: bool | None = None
    font: str | None = Field(default=None, min_length=1, max_length=100)
    size: float | None = Field(default=None, gt=0, le=1638)
    color: str | None = Field(default=None, description="`RRGGBB` or `#RRGGBB`.")


class _DocxAddParagraph(_RunFormat):
    text: str = ""
    style: str | None = Field(default=None, max_length=200)
    alignment: _Alignment | None = None


class _DocxAddHeading(_Params):
    text: str
    level: int = Field(default=1, ge=0, le=9, description="0 = Title, 1-9 = Heading n.")


class _DocxAddList(_Params):
    items: list[str] = Field(min_length=1, max_length=1000)
    ordered: bool = False
    level: int = Field(default=0, ge=0, le=2)


class _DocxParagraphIndex(_Params):
    index: int = Field(description="0-based body paragraph (negative counts from the end).")


class _DocxInsertParagraph(_DocxParagraphIndex):
    text: str = ""
    style: str | None = Field(default=None, max_length=200)


class _DocxSetParagraphText(_RunFormat):
    index: int = Field(description="0-based body paragraph (negative counts from the end).")
    text: str


class _DocxReplaceText(_Params):
    find: str = Field(min_length=1, max_length=1000)
    replace: str = ""
    regex: bool = False
    ignore_case: bool = False
    whole_word: bool = False
    count: int = Field(default=0, ge=0, description="Maximum replacements; 0 = all.")
    body: bool = True
    headers_footers: bool = True


class _DocxAddTable(_Params):
    rows: list[list[_CellValue]] | None = Field(default=None, max_length=1000)
    n_rows: int | None = Field(default=None, ge=1, le=1000)
    n_cols: int | None = Field(default=None, ge=1, le=63)
    header: bool = False
    style: str | None = Field(default="Table Grid", max_length=200)
    alignment: Literal["left", "center", "right"] | None = None


class _DocxCell(_Params):
    table: int = Field(ge=0)
    row: int = Field(ge=0)
    col: int = Field(ge=0)


class _DocxSetCell(_RunFormat):
    table: int = Field(ge=0)
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    text: str


class _DocxMergeCells(_Params):
    table: int = Field(ge=0)
    top: int = Field(ge=0)
    left: int = Field(ge=0)
    bottom: int = Field(ge=0)
    right: int = Field(ge=0)


class _DocxTableBorders(_Params):
    table: int = Field(ge=0)
    style: str = Field(default="single", max_length=50)
    size: float = Field(default=0.5, ge=0, le=12, description="Line width in points.")
    color: str = "000000"
    edges: list[Literal["top", "left", "bottom", "right", "insideH", "insideV"]] | None = None


class _DocxShadeCell(_DocxCell):
    color: str


class _DocxAddTableRow(_Params):
    table: int = Field(ge=0)
    values: list[_CellValue] | None = Field(default=None, max_length=63)
    index: int | None = Field(default=None, ge=0, description="Insert position; appends if unset.")


class _DocxTableIndex(_Params):
    table: int = Field(ge=0)
    index: int = Field(ge=0)


class _DocxAddTableColumn(_Params):
    table: int = Field(ge=0)
    values: list[_CellValue] | None = Field(default=None, max_length=1000)
    width_mm: float | None = Field(default=None, gt=0, le=1000)


class _DocxColumnWidth(_DocxTableIndex):
    width: float = Field(gt=0, le=1000)
    unit: _Unit = "mm"


class _DocxRowHeight(_DocxTableIndex):
    height: float = Field(gt=0, le=1000)
    unit: _Unit = "mm"


class _DocxAddSection(_Params):
    start_type: Literal["new_page", "continuous", "even_page", "odd_page", "new_column"] = (
        "new_page"
    )


class _DocxPageSize(_Params):
    paper: str | None = Field(default=None, description="A3, A4, A5, B4, B5, Letter or Legal.")
    width: float | None = Field(default=None, gt=0, le=5000, description="Millimetres.")
    height: float | None = Field(default=None, gt=0, le=5000, description="Millimetres.")
    orientation: Literal["portrait", "landscape"] | None = None
    section: int = Field(default=-1, description="Section index; -1 = last.")


class _DocxOrientation(_Params):
    orientation: Literal["portrait", "landscape"]
    section: int = -1


class _DocxMargins(_Params):
    top: float | None = Field(default=None, ge=0, le=1000)
    bottom: float | None = Field(default=None, ge=0, le=1000)
    left: float | None = Field(default=None, ge=0, le=1000)
    right: float | None = Field(default=None, ge=0, le=1000)
    header: float | None = Field(default=None, ge=0, le=1000)
    footer: float | None = Field(default=None, ge=0, le=1000)
    gutter: float | None = Field(default=None, ge=0, le=1000)
    section: int = -1


class _DocxHeaderFooter(_RunFormat):
    text: str = Field(default="", description="`{page}` and `{pages}` become fields.")
    section: int = 0
    which: Literal["primary", "first", "even"] = "primary"
    alignment: _Alignment | None = None
    page_number: bool = False
    total_pages: bool = False


class _DocxPageNumber(_RunFormat):
    section: int = 0
    position: Literal["header", "footer"] = "footer"
    alignment: _Alignment = "center"
    template: str = Field(default="{page}", max_length=200)


class _DocxAddToc(_Params):
    levels: str = Field(default="1-3", pattern=r"^[1-9]-[1-9]$")
    title: str | None = "目錄"
    index: int | None = Field(default=None, description="Body paragraph position; end if unset.")
    hyperlinks: bool = True
    page_break_after: bool = False
    update_on_open: bool = True


class _DocxRevisions(_Params):
    author: str | None = None
    ids: list[int] | None = Field(default=None, description="Revision ids; all when omitted.")


class _DocxTrackChanges(_Params):
    enabled: bool = True


class _DocxAddComment(_Params):
    text: str = Field(min_length=1)
    paragraph: int | None = Field(default=None, description="0-based body paragraph.")
    match: str | None = Field(default=None, min_length=1, description="Anchor on this text.")
    author: str = Field(default="AnyDocument", min_length=1, max_length=100)
    initials: str | None = Field(default=None, max_length=20)


class _DocxDeleteComment(_Params):
    comment_id: int


class _DocxProperties(_Params):
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None


# -- operation registry -----------------------------------------------------------------


@dataclass(frozen=True)
class _Context:
    resolve: Resolver | None


_Apply = Callable[[Document, BaseModel, _Context], None]


@dataclass(frozen=True)
class OperationSpec:
    """An edit operation available for a format."""

    name: str
    format: str
    description: str
    params: type[BaseModel]
    apply: _Apply = field(repr=False, compare=False)

    def schema(self) -> dict[str, Any]:
        """Return the JSON schema of the operation parameters."""
        return self.params.model_json_schema()


def _call(method: str) -> _Apply:
    """Apply an operation by calling ``doc.<method>(**params)`` (unset fields omitted)."""

    def apply(doc: Document, params: BaseModel, _: _Context) -> None:
        getattr(doc, method)(**params.model_dump(exclude_unset=True))

    return apply


def _pdf_merge(doc: Document, params: BaseModel, ctx: _Context) -> None:
    assert isinstance(params, _Merge)
    if ctx.resolve is None:
        raise InvalidOperationError("merge needs access to other document sessions")
    paths: list[Path] = []
    for other in params.documents:
        path, fmt = ctx.resolve(other)
        if fmt != "pdf":
            raise InvalidOperationError(f"Document {other} is {fmt}, not pdf")
        paths.append(path)
    doc.merge(*paths)  # type: ignore[attr-defined]


def _pdf_set_bookmarks(doc: Document, params: BaseModel, _: _Context) -> None:
    assert isinstance(params, _SetBookmarks)
    doc.set_bookmarks([b.model_dump() for b in params.bookmarks])  # type: ignore[attr-defined]


_PDF_OPERATIONS: tuple[tuple[str, str, type[BaseModel], _Apply], ...] = (
    ("rotate_pages", "Rotate pages clockwise.", _RotatePages, _call("rotate_pages")),
    ("reorder_pages", "Reorder pages by a permutation.", _ReorderPages, _call("reorder_pages")),
    ("delete_pages", "Delete pages.", _DeletePages, _call("delete_pages")),
    ("insert_blank_page", "Insert a blank page.", _InsertBlankPage, _call("insert_blank_page")),
    ("merge", "Append the pages of other PDF sessions.", _Merge, _pdf_merge),
    (
        "add_text_watermark",
        "Stamp a text watermark.",
        _TextWatermark,
        _call("add_text_watermark"),
    ),
    ("add_header_footer", "Add header/footer text.", _HeaderFooter, _call("add_header_footer")),
    ("add_page_numbers", "Add page numbers.", _PageNumbers, _call("add_page_numbers")),
    ("add_highlight", "Add a highlight annotation.", _Highlight, _call("add_highlight")),
    (
        "add_text_annotation",
        "Add a note or free-text annotation.",
        _TextAnnotation,
        _call("add_text_annotation"),
    ),
    ("add_rectangle", "Add a rectangle annotation.", _Rectangle, _call("add_rectangle")),
    ("add_stamp", "Add a stamp annotation.", _Stamp, _call("add_stamp")),
    (
        "remove_annotations",
        "Remove annotations (links and form widgets are kept).",
        _RemoveAnnotations,
        _call("remove_annotations"),
    ),
    ("add_bookmark", "Append a bookmark.", _Bookmark, _call("add_bookmark")),
    ("set_bookmarks", "Replace the whole outline.", _SetBookmarks, _pdf_set_bookmarks),
    ("remove_bookmarks", "Remove the outline.", _NoParams, _call("remove_bookmarks")),
    ("fill_form", "Fill form fields.", _FillForm, _call("fill_form")),
    ("flatten_form", "Burn form values into the pages.", _NoParams, _call("flatten_form")),
)


def _docx_call(method: str) -> _Apply:
    """Like :func:`_call`, reporting bad indexes (e.g. a missing table) as invalid operations."""
    inner = _call(method)

    def apply(doc: Document, params: BaseModel, ctx: _Context) -> None:
        try:
            inner(doc, params, ctx)
        except OperationNotSupportedError as exc:
            # Raised for out-of-range indexes; ``_run`` turns ValueError into an
            # InvalidOperationError that names the failing operation.
            raise ValueError(str(exc)) from exc

    return apply


_DOCX_OPERATIONS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    ("add_paragraph", "Append a paragraph.", _DocxAddParagraph),
    ("add_heading", "Append a heading.", _DocxAddHeading),
    ("add_list", "Append a bulleted or numbered list.", _DocxAddList),
    ("add_page_break", "Append a page break.", _NoParams),
    ("insert_paragraph", "Insert a paragraph after a body paragraph.", _DocxInsertParagraph),
    ("set_paragraph_text", "Replace a paragraph's text.", _DocxSetParagraphText),
    ("delete_paragraph", "Delete a body paragraph.", _DocxParagraphIndex),
    ("replace_text", "Find and replace text, keeping formatting.", _DocxReplaceText),
    ("add_table", "Append a table.", _DocxAddTable),
    ("set_cell", "Set the text of a table cell.", _DocxSetCell),
    ("merge_cells", "Merge a rectangular cell range.", _DocxMergeCells),
    ("set_table_borders", "Set table borders.", _DocxTableBorders),
    ("shade_cell", "Fill a table cell with a colour.", _DocxShadeCell),
    ("add_table_row", "Insert a table row.", _DocxAddTableRow),
    ("delete_table_row", "Delete a table row.", _DocxTableIndex),
    ("add_table_column", "Append a table column.", _DocxAddTableColumn),
    ("delete_table_column", "Delete a table column.", _DocxTableIndex),
    ("set_column_width", "Set a table column width.", _DocxColumnWidth),
    ("set_row_height", "Set a table row's minimum height.", _DocxRowHeight),
    ("add_section", "Append a section.", _DocxAddSection),
    ("set_page_size", "Set the paper size of a section.", _DocxPageSize),
    ("set_orientation", "Set a section to portrait or landscape.", _DocxOrientation),
    ("set_margins", "Set page margins (millimetres).", _DocxMargins),
    ("set_header", "Set header text.", _DocxHeaderFooter),
    ("set_footer", "Set footer text.", _DocxHeaderFooter),
    ("add_page_number", "Insert a page number field.", _DocxPageNumber),
    ("add_toc", "Insert a table of contents.", _DocxAddToc),
    ("remove_toc", "Remove the table of contents.", _NoParams),
    ("accept_revisions", "Accept tracked changes.", _DocxRevisions),
    ("reject_revisions", "Reject tracked changes.", _DocxRevisions),
    ("set_track_changes", "Switch Track Changes on or off.", _DocxTrackChanges),
    ("add_comment", "Add a comment on a paragraph or text.", _DocxAddComment),
    ("delete_comment", "Delete a comment.", _DocxDeleteComment),
    ("set_properties", "Update title, author, subject or keywords.", _DocxProperties),
)

_REGISTRY: dict[str, dict[str, OperationSpec]] = {
    "pdf": {
        name: OperationSpec(name, "pdf", description, params, apply)
        for name, description, params, apply in _PDF_OPERATIONS
    },
    "docx": {
        name: OperationSpec(name, "docx", description, params, _docx_call(name))
        for name, description, params in _DOCX_OPERATIONS
    },
}


def editable_formats() -> list[str]:
    """Return the format ids that support edit operations."""
    return sorted(_REGISTRY)


def operation_specs(format_id: str) -> list[OperationSpec]:
    """Return the edit operations of ``format_id`` (empty when it cannot be edited)."""
    return list(_REGISTRY.get(format_id, {}).values())


def _parse(format_id: str, operations: Sequence[Any]) -> list[tuple[OperationSpec, BaseModel]]:
    specs = _REGISTRY.get(format_id)
    if specs is None:
        raise OperationNotSupportedError(f"Editing {format_id} documents is not supported yet")
    if not operations:
        raise InvalidOperationError("No operations given")
    if len(operations) > MAX_OPERATIONS:
        raise InvalidOperationError(f"At most {MAX_OPERATIONS} operations per request")
    parsed: list[tuple[OperationSpec, BaseModel]] = []
    for index, item in enumerate(operations):
        where = f"operations[{index}]"
        if not isinstance(item, Mapping):
            raise InvalidOperationError(f"{where}: expected an object with 'op'")
        unknown = set(item) - {"op", "params"}
        if unknown:
            raise InvalidOperationError(f"{where}: unexpected keys {sorted(unknown)}")
        name = item.get("op")
        spec = specs.get(name) if isinstance(name, str) else None
        if spec is None:
            raise InvalidOperationError(
                f"{where}: unknown operation {name!r} for {format_id}; "
                f"available: {', '.join(sorted(specs))}"
            )
        raw = item.get("params")
        if raw is None:
            raw = {}
        if not isinstance(raw, Mapping):
            raise InvalidOperationError(f"{where} ({name}): 'params' must be an object")
        try:
            params = spec.params.model_validate(dict(raw))
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'params'}: {err['msg']}"
                for err in exc.errors()
            )
            raise InvalidOperationError(f"{where} ({name}): {problems}") from None
        parsed.append((spec, params))
    return parsed


# -- history ----------------------------------------------------------------------------


@dataclass(frozen=True)
class HistoryEntry:
    """A version that undo (or redo) returns to."""

    version: int
    operations: tuple[str, ...]
    time: float
    size: int

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict."""
        return {
            "version": self.version,
            "operations": list(self.operations),
            "time": self.time,
            "size": self.size,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> HistoryEntry:
        """Build an entry from :meth:`to_dict` output."""
        return cls(
            version=int(raw["version"]),
            operations=tuple(str(o) for o in raw["operations"]),
            time=float(raw["time"]),
            size=int(raw["size"]),
        )


@dataclass(frozen=True)
class EditHistory:
    """Version state of a document.

    ``undo`` lists the earlier versions (most recent last) and ``redo`` the undone ones
    (the next redo last). Each entry's ``operations`` are those that lead from it to
    the following version.
    """

    version: int
    undo: tuple[HistoryEntry, ...] = ()
    redo: tuple[HistoryEntry, ...] = ()
    next_version: int = 1

    @property
    def can_undo(self) -> bool:
        """Whether an earlier version is available."""
        return bool(self.undo)

    @property
    def can_redo(self) -> bool:
        """Whether an undone version can be restored."""
        return bool(self.redo)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable dict."""
        return {
            "version": self.version,
            "next_version": self.next_version,
            "undo": [e.to_dict() for e in self.undo],
            "redo": [e.to_dict() for e in self.redo],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> EditHistory:
        """Build a history from :meth:`to_dict` output."""
        return cls(
            version=int(raw["version"]),
            next_version=int(raw["next_version"]),
            undo=tuple(HistoryEntry.from_dict(e) for e in raw["undo"]),
            redo=tuple(HistoryEntry.from_dict(e) for e in raw["redo"]),
        )


@dataclass(frozen=True)
class EditResult:
    """Outcome of an edit, undo or redo."""

    version: int
    size: int
    operations: tuple[str, ...]
    history: EditHistory


_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}


@contextlib.contextmanager
def _folder_lock(folder: Path) -> Iterator[None]:
    with _locks_guard:
        lock = _locks.setdefault(str(folder.resolve()), threading.RLock())
    with lock:
        yield


def _stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


class DocumentEditor:
    """Apply edit operations to a stored document and keep undo/redo snapshots.

    Args:
        path: The document file (inside its session folder).
        format_id: Its detected format.
        max_history: Undo steps kept; older snapshots are discarded.
        max_bytes: Largest allowed result; an edit producing a larger file raises
            :class:`~anydoc.core.errors.SecurityLimitError` and changes nothing.
        clock: Function returning the current POSIX time.
    """

    def __init__(
        self,
        path: Path,
        format_id: str,
        *,
        max_history: int = DEFAULT_MAX_HISTORY,
        max_bytes: int | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_history < 1:
            raise ValueError("max_history must be at least 1")
        self.path = path
        self.format_id = format_id
        self.max_history = max_history
        self.max_bytes = max_bytes
        self._clock = clock
        self._folder = path.parent / VERSIONS_DIR_NAME

    # -- public API -----------------------------------------------------------------

    def history(self) -> EditHistory:
        """Return the version state (version 0 with empty stacks before any edit)."""
        with _folder_lock(self.path.parent):
            return self._load()

    def apply(self, operations: Sequence[Any], *, resolve: Resolver | None = None) -> EditResult:
        """Validate and apply ``operations`` as one undoable step.

        Raises:
            InvalidOperationError: an operation is unknown, its parameters are invalid
                or the document rejects it (e.g. a page out of range).
            OperationNotSupportedError: the format cannot be edited, or the document
                does not allow the edit (e.g. it is encrypted).
            SecurityLimitError: the result is larger than ``max_bytes``.
        """
        parsed = _parse(self.format_id, operations)
        names = tuple(spec.name for spec, _ in parsed)
        ctx = _Context(resolve=resolve)
        with _folder_lock(self.path.parent):
            history = self._load()
            tmp = self._temp_path()
            try:
                self._run(parsed, ctx, tmp)
                size = tmp.stat().st_size
                if self.max_bytes is not None and size > self.max_bytes:
                    raise SecurityLimitError(
                        f"Edited document exceeds the size limit of {self.max_bytes} bytes"
                    )
                entry = self._snapshot(history.version, names)
                dropped = (*history.undo, entry)[: -self.max_history]
                for old in (*dropped, *history.redo):
                    self._snap_path(old.version).unlink(missing_ok=True)
                history = EditHistory(
                    version=history.next_version,
                    next_version=history.next_version + 1,
                    undo=(*history.undo, entry)[-self.max_history :],
                    redo=(),
                )
                self._replace(tmp)
                self._save(history)
            finally:
                tmp.unlink(missing_ok=True)
            return EditResult(history.version, size, names, history)

    def undo(self) -> EditResult:
        """Restore the previous version.

        Raises:
            NothingToUndoError: if there is no earlier version.
        """
        with _folder_lock(self.path.parent):
            history = self._load()
            if not history.undo:
                raise NothingToUndoError("Nothing to undo")
            target = history.undo[-1]
            current = self._snapshot(history.version, target.operations)
            self._restore(target.version)
            history = EditHistory(
                version=target.version,
                next_version=history.next_version,
                undo=history.undo[:-1],
                redo=(*history.redo, current),
            )
            self._save(history)
            return EditResult(history.version, _stamp(self.path)[1], target.operations, history)

    def redo(self) -> EditResult:
        """Re-apply the most recently undone step.

        Raises:
            NothingToRedoError: if nothing has been undone since the last edit.
        """
        with _folder_lock(self.path.parent):
            history = self._load()
            if not history.redo:
                raise NothingToRedoError("Nothing to redo")
            target = history.redo[-1]
            current = self._snapshot(history.version, target.operations)
            self._restore(target.version)
            undo = (*history.undo, current)
            for old in undo[: -self.max_history]:
                self._snap_path(old.version).unlink(missing_ok=True)
            history = EditHistory(
                version=target.version,
                next_version=history.next_version,
                undo=undo[-self.max_history :],
                redo=history.redo[:-1],
            )
            self._save(history)
            return EditResult(history.version, _stamp(self.path)[1], target.operations, history)

    # -- internals ------------------------------------------------------------------

    def _run(self, parsed: list[tuple[OperationSpec, BaseModel]], ctx: _Context, out: Path) -> None:
        doc = anydoc.open(self.path)
        try:
            for index, (spec, params) in enumerate(parsed):
                try:
                    spec.apply(doc, params, ctx)
                except AnyDocError:
                    raise
                except (ValueError, IndexError, KeyError, TypeError) as exc:
                    message = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
                    raise InvalidOperationError(
                        f"operations[{index}] ({spec.name}): {message}"
                    ) from exc
            doc.save(out)
        finally:
            doc.close()

    def _temp_path(self) -> Path:
        return self.path.parent / f".edit-{uuid.uuid4().hex}{self.path.suffix}"

    def _snap_path(self, version: int) -> Path:
        return self._folder / f"v{version}.snap"

    def _snapshot(self, version: int, operations: tuple[str, ...]) -> HistoryEntry:
        """Copy the current file to the snapshot of ``version``."""
        self._folder.mkdir(mode=0o700, exist_ok=True)
        target = self._snap_path(version)
        shutil.copyfile(self.path, target)
        return HistoryEntry(version, operations, self._clock(), target.stat().st_size)

    def _restore(self, version: int) -> None:
        snap = self._snap_path(version)
        if not snap.is_file():
            raise AnyDocError(f"Version snapshot {version} is missing")
        tmp = self._temp_path()
        try:
            shutil.copyfile(snap, tmp)
            self._replace(tmp)
        finally:
            tmp.unlink(missing_ok=True)
        snap.unlink(missing_ok=True)

    def _replace(self, new_file: Path) -> None:
        """Atomically move ``new_file`` over the document, always changing its stamp.

        Caches of derived files (renditions, conversions, ETags) are keyed by the
        modification time and size, so a replacement must never keep both.
        """
        before = _stamp(self.path)
        os.replace(new_file, self.path)
        after = _stamp(self.path)
        if after == before:
            os.utime(self.path, ns=(after[0] + 1, after[0] + 1))

    def _load(self) -> EditHistory:
        try:
            raw = json.loads((self._folder / _HISTORY_NAME).read_text(encoding="utf-8"))
            return EditHistory.from_dict(raw)
        except (OSError, ValueError, KeyError, TypeError):
            return EditHistory(version=0)

    def _save(self, history: EditHistory) -> None:
        self._folder.mkdir(mode=0o700, exist_ok=True)
        tmp = self._folder / f".{_HISTORY_NAME}.{uuid.uuid4().hex}.tmp"
        tmp.write_text(json.dumps(history.to_dict()), encoding="utf-8")
        os.replace(tmp, self._folder / _HISTORY_NAME)
