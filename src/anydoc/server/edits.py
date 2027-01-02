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
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as time_of_day
from pathlib import Path
from typing import Annotated, Any, Literal

from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import CellCoordinatesException
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    Strict,
    ValidationError,
    field_validator,
    model_validator,
)

import anydoc
from anydoc.core.errors import AnyDocError, OperationNotSupportedError, SecurityLimitError
from anydoc.core.model import Document
from anydoc.formats.pptx.shapes import SHAPE_KINDS, find_shape, to_emu
from anydoc.formats.xlsx.edit import LiteralText, get_sheet

__all__ = [
    "DEFAULT_MAX_HISTORY",
    "MAX_DXF_EXPLODE",
    "MAX_DXF_HANDLES",
    "MAX_DXF_TEXT",
    "MAX_OPERATIONS",
    "MAX_PPTX_CHART_CATEGORIES",
    "MAX_PPTX_CHART_POINTS",
    "MAX_PPTX_CHART_SERIES",
    "MAX_PPTX_TABLE_CELLS",
    "MAX_PPTX_TABLE_COLS",
    "MAX_PPTX_TABLE_ROWS",
    "MAX_PPTX_TEXT",
    "MAX_XLSX_CELLS",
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


# -- XLSX parameter models --------------------------------------------------------------

MAX_XLSX_CELLS = 100_000
"""Largest number of cells one XLSX operation may write, format, sort or merge."""

_XLSX_MAX_ROW = 1_048_576
_XLSX_MAX_COL = 16_384
_XLSX_REF = re.compile(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})")
_XLSX_COL = re.compile(r"\$?([A-Za-z]{1,3})")
_XLSX_ROW = re.compile(r"\$?(\d{1,7})")


def _xlsx_col_index(letters: str) -> int:
    index = 0
    for ch in letters.upper():
        index = index * 26 + ord(ch) - 64
    return index


def _xlsx_check_ref(ref: str) -> str:
    """Validate an ``A1`` reference within the sheet limits (``XFD1048576``)."""
    m = _XLSX_REF.fullmatch(ref.strip())
    if m is None:
        raise ValueError(f"invalid cell reference {ref!r}")
    col, row = _xlsx_col_index(m.group(1)), int(m.group(2))
    if not (1 <= col <= _XLSX_MAX_COL and 1 <= row <= _XLSX_MAX_ROW):
        raise ValueError(f"cell reference {ref!r} is outside the sheet")
    return ref.strip()


def _xlsx_check_range(ref: str) -> str:
    """Validate ``A1``, ``A1:C3``, a column span ``A:C`` or a row span ``2:4``."""
    text = ref.strip()
    lo, sep, hi = text.partition(":")
    if not sep:
        return _xlsx_check_ref(text)
    if _XLSX_REF.fullmatch(lo) and _XLSX_REF.fullmatch(hi):
        _xlsx_check_ref(lo)
        _xlsx_check_ref(hi)
        return text
    cols = _XLSX_COL.fullmatch(lo), _XLSX_COL.fullmatch(hi)
    if cols[0] and cols[1]:
        if max(_xlsx_col_index(c.group(1)) for c in cols if c) > _XLSX_MAX_COL:
            raise ValueError(f"range {ref!r} is outside the sheet")
        return text
    rows = _XLSX_ROW.fullmatch(lo), _XLSX_ROW.fullmatch(hi)
    if rows[0] and rows[1]:
        if not all(1 <= int(r.group(1)) <= _XLSX_MAX_ROW for r in rows if r):
            raise ValueError(f"range {ref!r} is outside the sheet")
        return text
    raise ValueError(f"invalid range {ref!r}")


def _xlsx_check_column(column: str | int) -> str | int:
    if isinstance(column, int):
        if not 1 <= column <= _XLSX_MAX_COL:
            raise ValueError(f"column {column} is outside the sheet")
        return column
    m = _XLSX_COL.fullmatch(column.strip())
    if m is None or _xlsx_col_index(m.group(1)) > _XLSX_MAX_COL:
        raise ValueError(f"invalid column {column!r}")
    return m.group(1).upper()


_CellRef = Annotated[str, AfterValidator(_xlsx_check_ref)]
_CellRange = Annotated[str, AfterValidator(_xlsx_check_range)]
_Column = Annotated[str | int, AfterValidator(_xlsx_check_column)]
_Sheet = int | str
_SheetField = Field(default=0, description="Sheet index (0-based) or name.")
_RangeField = Field(alias="range", description="`A1`, `A1:C3`, `A:C` or `2:4`.")
_Rows = Field(ge=1, le=_XLSX_MAX_ROW)


class _XlsxSheet(_Params):
    sheet: _Sheet = _SheetField


class _XlsxTarget(_Params):
    sheet: _Sheet = Field(description="Sheet index (0-based) or name.")


class _XlsxRange(_XlsxSheet):
    cell_range: _CellRange = _RangeField


class _XlsxSetCell(_XlsxSheet):
    cell: _CellRef
    value: _CellValue = Field(description="`=...` strings become formulas; null clears.")


def _xlsx_date(text: str) -> date | time_of_day:
    """Parse ISO 8601 text; midnight gives a plain date (Excel stores both alike)."""
    with contextlib.suppress(ValueError):
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            return moment.date() if moment.time() == time_of_day() else moment
    with contextlib.suppress(ValueError):
        clock = time_of_day.fromisoformat(text)
        if clock.tzinfo is None:
            return clock
    raise ValueError(f"invalid date or time {text!r} (ISO 8601 without time zone)")


class _XlsxTyped(_Params):
    type: Literal["text", "date"] = Field(
        description="`text`: kept as text even when it looks like a formula; `date`: ISO 8601."
    )
    value: str

    @model_validator(mode="after")
    def _parses(self) -> _XlsxTyped:
        self.native()
        return self

    def native(self) -> LiteralText | date | time_of_day:
        return LiteralText(self.value) if self.type == "text" else _xlsx_date(self.value)


class _XlsxSetRange(_XlsxSheet):
    top_left: _CellRef = "A1"
    rows: list[list[_CellValue | _XlsxTyped]] = Field(min_length=1, max_length=10_000)
    source: _CellRange | None = Field(
        default=None,
        description="Range the rows were copied from (`A1:C3`): relative references move along.",
    )

    @field_validator("rows")
    @classmethod
    def _limit(
        cls, rows: list[list[_CellValue | _XlsxTyped]]
    ) -> list[list[_CellValue | _XlsxTyped]]:
        if sum(len(r) for r in rows) > MAX_XLSX_CELLS:
            raise ValueError(f"at most {MAX_XLSX_CELLS} cells per operation")
        if max(len(r) for r in rows) > _XLSX_MAX_COL:
            raise ValueError(f"at most {_XLSX_MAX_COL} columns")
        return rows


class _XlsxMoveRange(_XlsxRange):
    top_left: _CellRef = Field(description="Where the top-left cell goes.")
    to_sheet: _Sheet | None = Field(
        default=None, description="Sheet to move to (index or name); the same sheet if unset."
    )


class _XlsxCopyFormats(_XlsxRange):
    to: _CellRange = Field(
        description="New top-left cell, or a range to fill with repetitions of `range`."
    )
    to_sheet: _Sheet | None = Field(
        default=None, description="Sheet of `to` (index or name); the same sheet if unset."
    )


_Title = Field(min_length=1, max_length=31)


class _XlsxAddSheet(_Params):
    title: str = _Title
    index: int | None = Field(default=None, ge=0, description="Position; appends if unset.")


class _XlsxRenameSheet(_XlsxTarget):
    title: str = _Title


class _XlsxMoveSheet(_XlsxTarget):
    index: int = Field(ge=0, description="New 0-based position.")


class _XlsxRows(_XlsxSheet):
    at: int = Field(ge=1, le=_XLSX_MAX_ROW, description="1-based row.")
    amount: int = Field(default=1, ge=1, le=10_000)


class _XlsxCols(_XlsxSheet):
    at: _Column = Field(description="Column letter or 1-based index.")
    amount: int = Field(default=1, ge=1, le=1_000)


class _XlsxUnmerge(_XlsxSheet):
    cell_range: _CellRange | None = Field(
        default=None, alias="range", description="Unmerge merges touching this range; all if unset."
    )


class _XlsxNumberFormat(_XlsxRange):
    fmt: str = Field(
        alias="format",
        min_length=1,
        max_length=255,
        description="Preset (`percent`, `thousands`, `date`…) or a format code.",
    )


class _XlsxFont(_XlsxRange):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    size: float | None = Field(default=None, gt=0, le=409)
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | Literal["single", "double", "singleAccounting", "doubleAccounting"] | None = (
        None
    )
    strike: bool | None = None
    color: str | None = Field(default=None, max_length=20, description="`RRGGBB` or a name.")


class _XlsxFill(_XlsxRange):
    color: str | None = Field(max_length=20, description="Fill colour; null removes the fill.")


class _XlsxAlignment(_XlsxRange):
    horizontal: (
        Literal["general", "left", "center", "right", "fill", "justify", "centerContinuous"] | None
    ) = None
    vertical: Literal["top", "center", "bottom", "justify", "distributed"] | None = None
    wrap: bool | None = None
    indent: int | None = Field(default=None, ge=0, le=250)
    rotation: int | None = Field(default=None, ge=-90, le=90)
    shrink: bool | None = None


_BorderStyle = Literal[
    "thin",
    "medium",
    "thick",
    "dashed",
    "dotted",
    "double",
    "hair",
    "mediumDashed",
    "dashDot",
    "mediumDashDot",
    "dashDotDot",
    "mediumDashDotDot",
    "slantDashDot",
]


_Side = Literal["left", "right", "top", "bottom"]


def _all_sides() -> list[_Side]:
    return ["left", "right", "top", "bottom"]


class _XlsxBorder(_XlsxRange):
    style: _BorderStyle | None = Field(default="thin", description="null removes borders.")
    color: str = Field(default="000000", max_length=20)
    sides: list[_Side] = Field(default_factory=_all_sides, min_length=1)
    outline: bool = Field(default=False, description="Only the outer edge of the range.")


class _XlsxColumnWidth(_XlsxSheet):
    column: _Column
    width: float = Field(ge=0, le=255, description="Characters.")


class _XlsxRowHeight(_XlsxSheet):
    row: int = _Rows
    height: float = Field(ge=0, le=409, description="Points.")


class _XlsxFreeze(_XlsxSheet):
    cell: _CellRef | None = Field(description="Top-left unfrozen cell; null unfreezes.")


class _XlsxHidden(_XlsxSheet):
    rows: tuple[Annotated[int, _Rows], Annotated[int, _Rows]] | None = None
    cols: tuple[_Column, _Column] | None = None
    hidden: bool = True


class _XlsxSheetState(_XlsxTarget):
    state: Literal["visible", "hidden", "veryHidden"]


class _XlsxSortKey(_Params):
    column: _Column = Field(description="Column letter (or 1-based index) inside the range.")
    ascending: bool = True


class _XlsxSort(_XlsxRange):
    keys: list[_XlsxSortKey] = Field(min_length=1, max_length=64)
    has_header: bool = False
    case_sensitive: bool = False


class _XlsxDuplicates(_XlsxRange):
    columns: list[_Column] | None = Field(default=None, max_length=_XLSX_MAX_COL)
    has_header: bool = True
    case_sensitive: bool = False


class _XlsxAutoFilter(_XlsxRange):
    criteria: dict[str, list[_CellValue]] | None = Field(
        default=None, description="Column letter -> accepted values; other rows are hidden."
    )


class _XlsxAddChart(_XlsxSheet):
    kind: Literal["bar", "column", "line", "pie", "scatter"]
    data: _CellRange
    categories: _CellRange | None = None
    anchor: _CellRef = "H2"
    title: str | None = Field(default=None, max_length=255)
    x_title: str | None = Field(default=None, max_length=255)
    y_title: str | None = Field(default=None, max_length=255)
    titles_from_data: bool = True
    series_in_rows: bool = False
    stacked: bool = False
    width: float = Field(default=15.0, gt=0, le=100, description="Centimetres.")
    height: float = Field(default=7.5, gt=0, le=100, description="Centimetres.")
    legend: Literal["r", "l", "t", "b", "tr"] | None = "r"


class _XlsxRemoveIndexed(_XlsxSheet):
    index: int | None = Field(default=None, ge=0, description="Remove one; all if unset.")


class _XlsxConditionalFormat(_XlsxRange):
    kind: Literal[
        "cell_is",
        "text",
        "formula",
        "color_scale",
        "data_bar",
        "top_n",
        "bottom_n",
        "duplicates",
        "unique",
        "blanks",
        "not_blanks",
        "errors",
    ]
    operator: str | None = Field(default=None, max_length=20)
    value: _CellValue = None
    value2: _CellValue = None
    formula: str | None = Field(default=None, max_length=8192)
    text: str | None = Field(default=None, max_length=255)
    rank: int = Field(default=10, ge=1, le=1000)
    percent: bool = False
    font_color: str | None = Field(default=None, max_length=20)
    fill: str | None = Field(default=None, max_length=20)
    bold: bool | None = None
    italic: bool | None = None
    colors: list[str] | None = Field(default=None, min_length=2, max_length=3)
    bar_color: str = Field(default="638EC6", max_length=20)
    stop_if_true: bool = False


class _XlsxRemoveConditional(_XlsxSheet):
    cell_range: _CellRange | None = Field(
        default=None, alias="range", description="Remove rules on this range; all if unset."
    )


class _XlsxDataValidation(_XlsxRange):
    kind: Literal["list", "whole", "decimal", "date", "time", "text_length", "custom"]
    items: list[_CellValue] | None = Field(default=None, min_length=1, max_length=255)
    source: str | None = Field(default=None, max_length=255)
    operator: str = Field(default="between", max_length=20)
    value: _CellValue = None
    value2: _CellValue = None
    formula: str | None = Field(default=None, max_length=8192)
    allow_blank: bool = True
    show_dropdown: bool = True
    error_title: str | None = Field(default=None, max_length=32)
    error: str | None = Field(default=None, max_length=255)
    error_style: Literal["stop", "warning", "information"] = "stop"
    prompt_title: str | None = Field(default=None, max_length=32)
    prompt: str | None = Field(default=None, max_length=255)


class _XlsxPivotValue(_Params):
    field: str = Field(min_length=1)
    aggregate: Literal["sum", "count", "average", "min", "max", "median"] = "sum"


class _XlsxPivot(_XlsxSheet):
    source_range: _CellRange = Field(description="Source data with a header row.")
    target_title: str = _Title
    rows: list[str] = Field(max_length=10)
    columns: list[str] = Field(default_factory=list, max_length=10)
    values: list[str | _XlsxPivotValue] = Field(min_length=1, max_length=20)
    totals: bool = True
    filters: dict[str, list[_CellValue]] | None = None


# -- PPTX parameters ------------------------------------------------------------------

MAX_PPTX_TEXT = 100_000
"""Longest text (characters, all paragraphs together) one PPTX operation may write."""

_PPTX_MAX_EMU = 10 * 51_206_400  # ten times the largest slide edge PowerPoint allows (56 in)
_PPTX_COLOR = r"^#?[0-9a-fA-F]{6}$"
_PPTX_COLOR_OR_NONE = r"^(#?[0-9a-fA-F]{6}|[nN][oO][nN][eE])$"


def _pptx_check_length(value: int | float | str) -> int | float | str:
    """Validate a length (EMU number or ``"2.5cm"``-style string) within sane bounds."""
    try:
        emu = to_emu(value)
    except ValueError as exc:
        raise ValueError(f"{exc}; use EMU or a number with emu/pt/mm/cm/in") from None
    if abs(emu) > _PPTX_MAX_EMU:
        raise ValueError(f"length {value!r} is out of range")
    return value


def _pptx_check_text(value: str | list[str]) -> str | list[str]:
    total = len(value) if isinstance(value, str) else sum(len(line) for line in value)
    if total > MAX_PPTX_TEXT:
        raise ValueError(f"text is longer than {MAX_PPTX_TEXT} characters")
    return value


_PptxLength = Annotated[
    int | float | str,
    AfterValidator(_pptx_check_length),
    Field(description='EMU, or a number with a unit: "2.5cm", "30mm", "1in", "12pt".'),
]
_PptxText = Annotated[
    str | Annotated[list[str], Field(max_length=1000)],
    AfterValidator(_pptx_check_text),
    Field(description="A string, or a list of paragraphs."),
]
_PptxColor = Annotated[str, Field(pattern=_PPTX_COLOR, description="`RRGGBB` or `#RRGGBB`.")]
_PptxColorOrNone = Annotated[
    str, Field(pattern=_PPTX_COLOR_OR_NONE, description='`RRGGBB`, `#RRGGBB` or `"none"`.')
]
_PptxSlide = Annotated[int, Field(ge=0, description="0-based slide index.")]
_PptxAlign = Literal["left", "center", "right", "justify"]


class _PptxFont(_Params):
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    size: float | None = Field(default=None, gt=0, le=4000, description="Points.")
    color: _PptxColor | None = None
    font: str | None = Field(default=None, min_length=1, max_length=100)


class _PptxFillLine(_Params):
    fill: _PptxColorOrNone | None = None
    line_color: _PptxColorOrNone | None = None
    line_width: float | None = Field(default=None, ge=0, le=1584, description="Points.")


class _PptxBox(_Params):
    left: _PptxLength
    top: _PptxLength
    width: _PptxLength
    height: _PptxLength


class _PptxAddSlide(_Params):
    layout: int | Annotated[str, Field(min_length=1, max_length=200)] = Field(
        default=1, description="Layout index or name."
    )
    index: int | None = Field(default=None, ge=0, description="Insert position; end if omitted.")
    title: Annotated[str, Field(max_length=MAX_PPTX_TEXT)] | None = None
    body: _PptxText | None = None
    notes: Annotated[str, Field(max_length=MAX_PPTX_TEXT)] | None = None


class _PptxSlideIndex(_Params):
    index: _PptxSlide


class _PptxDuplicateSlide(_PptxSlideIndex):
    to: int | None = Field(default=None, ge=0, description="Position of the copy; next if omitted.")


class _PptxMoveSlide(_PptxSlideIndex):
    to: int = Field(ge=0)


class _PptxReorderSlides(_Params):
    order: list[int] = Field(min_length=1, description="Permutation of the 0-based slides.")


class _PptxNotes(_PptxSlideIndex):
    text: str = Field(max_length=MAX_PPTX_TEXT, description="Empty string clears the notes.")


class _PptxShape(_Params):
    slide: _PptxSlide
    shape_id: int = Field(ge=0, description="Shape id as listed by the slide's parts.")


class _PptxAddTextbox(_PptxFont, _PptxFillLine, _PptxBox):
    slide: _PptxSlide
    text: _PptxText
    align: _PptxAlign | None = None
    anchor: Literal["top", "middle", "bottom"] | None = None
    word_wrap: bool = True


class _PptxSetText(_PptxShape):
    text: _PptxText


class _PptxAddParagraph(_PptxFont, _PptxShape):
    text: str = Field(max_length=MAX_PPTX_TEXT)
    level: int = Field(default=0, ge=0, le=8)
    align: _PptxAlign | None = None


class _PptxFormatText(_PptxFont, _PptxShape):
    paragraph: int | None = Field(default=None, ge=0, description="0-based; all when omitted.")
    align: _PptxAlign | None = None
    level: int | None = Field(default=None, ge=0, le=8)
    anchor: Literal["top", "middle", "bottom"] | None = None
    word_wrap: bool | None = None
    auto_size: Literal["none", "shape", "text"] | None = None


class _PptxAddShape(_PptxFillLine, _PptxBox):
    slide: _PptxSlide
    kind: Literal[tuple(SHAPE_KINDS)]  # type: ignore[valid-type]
    text: _PptxText | None = None


class _PptxAddLine(_Params):
    slide: _PptxSlide
    x1: _PptxLength
    y1: _PptxLength
    x2: _PptxLength
    y2: _PptxLength
    color: _PptxColorOrNone | None = None
    width: float | None = Field(default=None, ge=0, le=1584, description="Points.")


class _PptxStyleShape(_PptxFillLine, _PptxShape):
    pass


class _PptxGeometry(_PptxShape):
    left: _PptxLength | None = None
    top: _PptxLength | None = None
    width: _PptxLength | None = None
    height: _PptxLength | None = None
    rotation: float | None = Field(default=None, ge=-3600, le=3600, description="Degrees.")


class _PptxZOrder(_PptxShape):
    position: Literal["front", "back"] | Annotated[int, Field(ge=0)] = Field(
        description='"front", "back" or a 0-based stacking position (0 = bottom).'
    )


MAX_PPTX_TABLE_ROWS = 1000
"""Most rows a PPTX table may have after an edit operation."""

MAX_PPTX_TABLE_COLS = 100
"""Most columns a PPTX table may have after an edit operation."""

MAX_PPTX_TABLE_CELLS = 10_000
"""Most cells (rows x columns) a PPTX table may have after an edit operation."""

_PptxCell = Annotated[str, Field(max_length=MAX_PPTX_TEXT)] | int | float | bool | None
_PptxRow = Annotated[list[_PptxCell], Field(max_length=MAX_PPTX_TABLE_COLS)]
_PptxTableIndex = Annotated[int, Field(ge=0, lt=MAX_PPTX_TABLE_ROWS, description="0-based.")]
_PptxIndexes = (
    _PptxTableIndex
    | Annotated[list[_PptxTableIndex], Field(min_length=1, max_length=MAX_PPTX_TABLE_ROWS)]
    | None
)


def _pptx_check_cells(values: list[Any]) -> list[Any]:
    """Limit the total text written by one table operation to ``MAX_PPTX_TEXT``."""
    flat = [v for row in values for v in row] if values and isinstance(values[0], list) else values
    if sum(len(v) for v in flat if isinstance(v, str)) > MAX_PPTX_TEXT:
        raise ValueError(f"cell text is longer than {MAX_PPTX_TEXT} characters in total")
    return values


_PptxData = Annotated[
    list[_PptxRow],
    Field(max_length=MAX_PPTX_TABLE_ROWS, description="Rows of cell values."),
    AfterValidator(_pptx_check_cells),
]


class _PptxAddTable(_Params):
    slide: _PptxSlide
    left: _PptxLength
    top: _PptxLength
    width: _PptxLength
    data: _PptxData | None = Field(
        default=None, description="Rows of values; the first is the header when header=true."
    )
    rows: int | None = Field(default=None, ge=1, le=MAX_PPTX_TABLE_ROWS)
    cols: int | None = Field(default=None, ge=1, le=MAX_PPTX_TABLE_COLS)
    height: _PptxLength | None = Field(default=None, description="Default: standard row height.")
    header: bool = True
    banded: bool = True
    first_col: bool = False
    col_widths: Annotated[list[_PptxLength], Field(max_length=MAX_PPTX_TABLE_COLS)] | None = None
    size: float | None = Field(default=None, gt=0, le=4000, description="Points.")
    font: str | None = Field(default=None, min_length=1, max_length=100)
    align: _PptxAlign | None = None

    @model_validator(mode="after")
    def _shape(self) -> _PptxAddTable:
        if self.data is None and (self.rows is None or self.cols is None):
            raise ValueError("give data, or both rows and cols")
        return self


class _PptxTableCell(_PptxShape):
    row: _PptxTableIndex
    col: _PptxTableIndex
    value: _PptxCell = Field(description="Cell text; numbers are written as text, null clears.")


class _PptxTableData(_PptxShape):
    data: _PptxData = Field(min_length=1)
    start_row: _PptxTableIndex = 0
    start_col: _PptxTableIndex = 0
    resize: bool = Field(default=False, description="Grow the table to fit the data.")


class _PptxInsertRow(_PptxShape):
    index: _PptxTableIndex | None = Field(
        default=None, description="Insert before; append if omitted."
    )
    values: Annotated[list[_PptxCell], Field(max_length=MAX_PPTX_TABLE_COLS)] | None = None


class _PptxInsertColumn(_PptxShape):
    index: _PptxTableIndex | None = Field(
        default=None, description="Insert before; append if omitted."
    )
    values: (
        Annotated[
            list[_PptxCell],
            Field(max_length=MAX_PPTX_TABLE_ROWS),
            AfterValidator(_pptx_check_cells),
        ]
        | None
    ) = None
    width: _PptxLength | None = Field(default=None, description="Default: the neighbour's width.")


class _PptxTableLine(_PptxShape):
    index: _PptxTableIndex


class _PptxColumnWidth(_PptxShape):
    col: _PptxTableIndex
    width: _PptxLength


class _PptxRowHeight(_PptxShape):
    row: _PptxTableIndex
    height: _PptxLength


class _PptxMergeCells(_PptxShape):
    row1: _PptxTableIndex
    col1: _PptxTableIndex
    row2: _PptxTableIndex
    col2: _PptxTableIndex


class _PptxUnmergeCells(_PptxShape):
    row: _PptxTableIndex
    col: _PptxTableIndex


class _PptxFormatCells(_PptxFont, _PptxShape):
    rows: _PptxIndexes = Field(default=None, description="Row index or list; all when omitted.")
    cols: _PptxIndexes = Field(default=None, description="Column index or list; all when omitted.")
    align: _PptxAlign | None = None
    anchor: Literal["top", "middle", "bottom"] | None = None
    fill: _PptxColorOrNone | None = None


class _PptxTableOptions(_PptxShape):
    header: bool | None = Field(default=None, description="Emphasise the first row.")
    banded: bool | None = Field(default=None, description="Banded rows.")
    first_col: bool | None = Field(default=None, description="Emphasise the first column.")


MAX_PPTX_CHART_SERIES = 100
"""Most series a PPTX chart may have after an edit operation."""

MAX_PPTX_CHART_CATEGORIES = 1000
"""Most categories a PPTX chart may have after an edit operation."""

MAX_PPTX_CHART_POINTS = 10_000
"""Most data points (all series together) a PPTX chart may have after an edit operation."""

_PptxChartFinite = Annotated[float, Strict(), Field(allow_inf_nan=False)]
_PptxChartNumber = _PptxChartFinite | None
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _pptx_check_xml_text(value: str) -> str:
    """Refuse control characters, which cannot be stored in chart XML."""
    if _XML_ILLEGAL.search(value):
        raise ValueError("control characters are not allowed")
    return value


_PptxChartLabel = Annotated[str, Field(max_length=255), AfterValidator(_pptx_check_xml_text)]
_PptxChartCategory = _PptxChartLabel | Annotated[int, Strict()] | _PptxChartFinite
_PptxChartCategories = Annotated[
    list[_PptxChartCategory],
    Field(min_length=1, max_length=MAX_PPTX_CHART_CATEGORIES, description="Category labels."),
]
_PptxChartTitle = Annotated[
    str,
    Field(max_length=255, description="Empty string removes the title."),
    AfterValidator(_pptx_check_xml_text),
]
_PptxLegend = Literal["right", "left", "top", "bottom", "corner", "none"]


class _PptxChartSeries(_Params):
    name: _PptxChartLabel
    values: (
        Annotated[list[_PptxChartNumber], Field(max_length=MAX_PPTX_CHART_CATEGORIES)] | None
    ) = Field(default=None, description="One number (or null) per category.")
    points: (
        Annotated[
            list[tuple[_PptxChartFinite, _PptxChartFinite]],
            Field(max_length=MAX_PPTX_CHART_POINTS),
        ]
        | None
    ) = Field(default=None, description="[x, y] pairs; scatter charts only.")

    @model_validator(mode="after")
    def _one_kind(self) -> _PptxChartSeries:
        if (self.values is None) == (self.points is None):
            raise ValueError(f"series {self.name!r}: give either values or points")
        return self

    def data(self) -> list[Any]:
        """Return the values (category charts) or ``(x, y)`` pairs (scatter charts)."""
        return list(self.points) if self.points is not None else list(self.values or [])


class _PptxChartData(_Params):
    categories: _PptxChartCategories | None = Field(
        default=None, description="Required except for scatter charts."
    )
    series: list[_PptxChartSeries] = Field(min_length=1, max_length=MAX_PPTX_CHART_SERIES)

    @model_validator(mode="after")
    def _consistent(self) -> _PptxChartData:
        scatter = {s.points is not None for s in self.series}
        if len(scatter) > 1:
            raise ValueError("series must all use values, or all use points")
        if True in scatter:
            if self.categories is not None:
                raise ValueError("scatter series take points, not categories")
        elif self.categories is None:
            raise ValueError("categories are required with series values")
        total = sum(len(s.data()) for s in self.series)
        if total > MAX_PPTX_CHART_POINTS:
            raise ValueError(f"a chart may have at most {MAX_PPTX_CHART_POINTS} data points")
        return self

    @property
    def scatter(self) -> bool:
        """Whether the series are scatter ``points``."""
        return self.series[0].points is not None

    def pairs(self) -> list[tuple[str, list[Any]]]:
        """Return the series as ``(name, data)`` pairs for the PPTX layer."""
        return [(s.name, s.data()) for s in self.series]

    def labels(self) -> list[Any] | None:
        """Return the categories; mixed text and numbers are all written as text."""
        if self.categories is None or all(isinstance(c, str) for c in self.categories):
            return self.categories
        if any(isinstance(c, str) for c in self.categories):
            return [str(c) for c in self.categories]
        return self.categories


class _PptxChartStyle(_Params):
    title: _PptxChartTitle | None = None
    x_title: _PptxChartTitle | None = Field(default=None, description="Category axis title.")
    y_title: _PptxChartTitle | None = Field(default=None, description="Value axis title.")
    data_labels: bool | None = None
    number_format: (
        Annotated[str, Field(min_length=1, max_length=100), AfterValidator(_pptx_check_xml_text)]
        | None
    ) = Field(default=None, description='Data label format, e.g. "0.0%".')
    colors: (
        Annotated[list[_PptxColor], Field(min_length=1, max_length=MAX_PPTX_CHART_CATEGORIES)]
        | None
    ) = Field(default=None, description="Series colours in order (pie/doughnut: slices).")


class _PptxAddChart(_PptxChartStyle, _PptxChartData, _PptxBox):
    slide: _PptxSlide
    kind: Literal["column", "bar", "line", "area", "pie", "doughnut", "radar", "scatter"]
    stacking: Literal["none", "stacked", "percent"] = Field(
        default="none", description="column, bar, line and area charts only."
    )
    legend: _PptxLegend = "right"

    @model_validator(mode="after")
    def _matches_kind(self) -> _PptxAddChart:
        if (self.kind == "scatter") != self.scatter:
            raise ValueError(
                "scatter charts take series points; other kinds take categories and values"
            )
        return self


class _PptxChartOptions(_PptxChartStyle, _PptxShape):
    legend: _PptxLegend | None = Field(default=None, description='"none" hides the legend.')


class _PptxUpdateChart(_PptxChartData, _PptxShape):
    pass


_PPTX_MIN_SLIDE_EMU = 914_400  # 1 inch, PowerPoint's smallest slide edge
_PPTX_MAX_SLIDE_EMU = 51_206_400  # 56 inches, PowerPoint's largest slide edge
_PptxName = Annotated[
    str, Field(min_length=1, max_length=255), AfterValidator(_pptx_check_xml_text)
]
_PptxFontName = Annotated[
    str, Field(min_length=1, max_length=100), AfterValidator(_pptx_check_xml_text)
]
_PptxLayoutRef = Annotated[int, Field(ge=0)] | _PptxName
_PptxMaster = Annotated[int, Field(ge=0, description="0-based slide master index.")]
_PptxThemeColorName = Literal[
    "dk1",
    "lt1",
    "dk2",
    "lt2",
    "accent1",
    "accent2",
    "accent3",
    "accent4",
    "accent5",
    "accent6",
    "hlink",
    "folHlink",
]


class _PptxSetLayout(_Params):
    slide: _PptxSlide
    layout: _PptxLayoutRef = Field(description="Layout index (over all masters) or name.")
    keep_positions: bool = Field(
        default=False, description="Keep placeholder positions instead of the layout's."
    )


class _PptxRenameLayout(_Params):
    layout: _PptxLayoutRef = Field(description="Layout index (over all masters) or name.")
    name: _PptxName


class _PptxBackground(_Params):
    color: _PptxColorOrNone = Field(
        description='`RRGGBB`; `"none"` removes a slide or layout background (inherit again).'
    )
    slide: _PptxSlide | None = None
    layout: _PptxLayoutRef | None = Field(default=None, description="Layout index or name.")
    master: _PptxMaster | None = Field(
        default=None, description="Without slide/layout/master every master is changed."
    )

    @model_validator(mode="after")
    def _one_target(self) -> _PptxBackground:
        targets = [x is not None for x in (self.slide, self.layout, self.master)]
        if sum(targets) > 1:
            raise ValueError("give only one of slide, layout or master")
        if self.color.lower() == "none" and self.slide is None and self.layout is None:
            raise ValueError('"none" needs a slide or layout; a master always has a background')
        return self


class _PptxMasterTextStyle(_Params):
    kind: Literal["title", "body", "other"]
    level: int = Field(default=1, ge=1, le=9, description="Outline level 1-9.")
    master: _PptxMaster = 0
    size: float | None = Field(default=None, gt=0, le=4000, description="Points.")
    bold: bool | None = None
    italic: bool | None = None
    color: _PptxColor | None = None
    font: _PptxFontName | None = Field(
        default=None, description="Latin typeface (also East Asian unless that is given)."
    )
    east_asian_font: _PptxFontName | None = None

    @model_validator(mode="after")
    def _something(self) -> _PptxMasterTextStyle:
        fields = (self.size, self.bold, self.italic, self.color, self.font, self.east_asian_font)
        if all(value is None for value in fields):
            raise ValueError("give at least one of size, bold, italic, color, font")
        return self


class _PptxThemeColors(_Params):
    colors: dict[_PptxThemeColorName, _PptxColor] = Field(
        min_length=1, description="Scheme colour name (accent1, dk1…) to `RRGGBB`."
    )
    master: _PptxMaster | None = Field(default=None, description="Default: every master.")


class _PptxThemeFonts(_Params):
    major: _PptxFontName | None = Field(default=None, description="Heading font (Latin).")
    minor: _PptxFontName | None = Field(default=None, description="Body font (Latin).")
    major_east_asian: _PptxFontName | None = None
    minor_east_asian: _PptxFontName | None = None
    master: _PptxMaster | None = Field(default=None, description="Default: every master.")

    @model_validator(mode="after")
    def _something(self) -> _PptxThemeFonts:
        fonts = (self.major, self.minor, self.major_east_asian, self.minor_east_asian)
        if all(value is None for value in fonts):
            raise ValueError("give at least one font")
        return self


class _PptxApplyTheme(_Params):
    document: str = Field(
        min_length=1, max_length=64, description="Id of another PPTX session to copy from."
    )
    colors: bool = True
    fonts: bool = True
    effects: bool = True
    master: _PptxMaster | None = Field(default=None, description="Default: every master.")

    @model_validator(mode="after")
    def _something(self) -> _PptxApplyTheme:
        if not (self.colors or self.fonts or self.effects):
            raise ValueError("enable at least one of colors, fonts, effects")
        return self


class _PptxSlideSize(_Params):
    size: Literal["16:9", "4:3", "16:10", "a4", "A4"] | None = Field(
        default=None, description="A named size; or give width and height."
    )
    width: _PptxLength | None = None
    height: _PptxLength | None = None
    scale: bool = Field(default=True, description="Stretch every shape to the new size.")

    @model_validator(mode="after")
    def _size(self) -> _PptxSlideSize:
        custom = (self.width is not None, self.height is not None)
        if self.size is not None:
            if any(custom):
                raise ValueError("give size or width and height, not both")
            return self
        if not all(custom):
            raise ValueError("give size, or both width and height")
        for name in ("width", "height"):
            emu = to_emu(getattr(self, name))
            if not _PPTX_MIN_SLIDE_EMU <= emu <= _PPTX_MAX_SLIDE_EMU:
                raise ValueError(f"{name} must be between 1 and 56 inches")
        return self

    def value(self) -> str | tuple[int | float | str, int | float | str]:
        """Return the size argument for ``PptxDocument.set_slide_size``."""
        if self.size is not None:
            return self.size
        assert self.width is not None and self.height is not None
        return (self.width, self.height)


# -- DXF parameters -------------------------------------------------------------------

MAX_DXF_TEXT = 100_000
"""Longest text (characters) one DXF operation may write into a TEXT/MTEXT/attribute."""

MAX_DXF_HANDLES = 10_000
"""Most entity handles (and polyline vertices) one DXF operation may name."""

MAX_DXF_EXPLODE = 100_000
"""Most entities one ``explode`` operation may create."""

_DXF_MAX_COORD = 1e12
_DXF_COLOR = r"^(#[0-9a-fA-F]{6}|[A-Za-z]{1,20}|[0-9]{1,3})$"

_DxfCoord = Annotated[float, Field(allow_inf_nan=False, ge=-_DXF_MAX_COORD, le=_DXF_MAX_COORD)]
_DxfPositive = Annotated[float, Field(allow_inf_nan=False, gt=0, le=_DXF_MAX_COORD)]
_DxfAngle = Annotated[
    float, Field(allow_inf_nan=False, ge=-36_000, le=36_000, description="Degrees.")
]
_DxfPoint = Annotated[
    tuple[_DxfCoord, _DxfCoord] | tuple[_DxfCoord, _DxfCoord, _DxfCoord],
    Field(description="[x, y] or [x, y, z] in drawing units."),
]
_DxfVertex = Annotated[
    tuple[_DxfCoord, _DxfCoord] | tuple[_DxfCoord, _DxfCoord, _DxfCoord],
    Field(description="[x, y] or [x, y, bulge]."),
]
_DxfName = Annotated[str, Field(min_length=1, max_length=255)]
_DxfHandle = Annotated[str, Field(pattern=r"^[0-9A-Fa-f]{1,16}$", description="Entity handle.")]
_DxfHandles = Annotated[list[_DxfHandle], Field(min_length=1, max_length=MAX_DXF_HANDLES)]
_DxfLayerColor = int | Annotated[str, Field(pattern=_DXF_COLOR)]
_DxfScale = Annotated[
    _DxfCoord | tuple[_DxfCoord, _DxfCoord] | tuple[_DxfCoord, _DxfCoord, _DxfCoord],
    Field(description="One factor or [sx, sy] / [sx, sy, sz]; negative mirrors, 0 is invalid."),
]
_DxfText = Annotated[str, Field(max_length=MAX_DXF_TEXT)]
_DxfLine = Annotated[str, Field(max_length=MAX_DXF_TEXT, pattern=r"^[^\r\n]*$")]


class _DxfLayerProps(_Params):
    color: _DxfLayerColor | None = Field(
        default=None, description="ACI 1-255, a colour name or `#RRGGBB` (R2004+)."
    )
    linetype: _DxfName | None = None
    on: bool | None = None
    frozen: bool | None = None
    locked: bool | None = None


class _DxfAddLayer(_DxfLayerProps):
    name: _DxfName


class _DxfSetLayer(_DxfLayerProps):
    name: _DxfName


class _DxfRename(_Params):
    old: _DxfName
    new: _DxfName


class _DxfDeleteLayer(_Params):
    name: _DxfName
    move_to: _DxfName | None = Field(default=None, description="Layer receiving its entities.")
    delete_entities: bool = False


class _DxfLayerName(_Params):
    name: _DxfName


class _DxfStyle(_Params):
    layer: _DxfName | None = Field(default=None, description="Default: the current layer.")
    color: _DxfLayerColor | None = Field(
        default=None, description='ACI 0-256, a colour name, "bylayer", "byblock" or `#RRGGBB`.'
    )
    linetype: _DxfName | None = None


class _DxfTarget(_DxfStyle):
    layout: _DxfName | None = Field(default=None, description='Layout name; default "Model".')
    block: _DxfName | None = Field(default=None, description="Add to this block instead.")


class _DxfAddLine(_DxfTarget):
    start: _DxfPoint
    end: _DxfPoint


class _DxfAddCircle(_DxfTarget):
    center: _DxfPoint
    radius: _DxfPositive


class _DxfAddArc(_DxfAddCircle):
    start_angle: _DxfAngle
    end_angle: _DxfAngle


class _DxfAddPolyline(_DxfTarget):
    points: list[_DxfVertex] = Field(min_length=2, max_length=MAX_DXF_HANDLES)
    closed: bool = False


class _DxfAddText(_DxfTarget):
    text: _DxfLine
    insert: _DxfPoint
    height: _DxfPositive | None = None
    rotation: _DxfAngle | None = None


class _DxfAddMText(_DxfTarget):
    text: _DxfText = Field(description="Newlines start new paragraphs.")
    insert: _DxfPoint
    height: _DxfPositive | None = None
    width: _DxfPositive | None = Field(default=None, description="Wrapping width.")
    rotation: _DxfAngle | None = None


class _DxfModifyEntity(_DxfStyle):
    handle: _DxfHandle
    start: _DxfPoint | None = None
    end: _DxfPoint | None = None
    center: _DxfPoint | None = None
    radius: _DxfPositive | None = None
    start_angle: _DxfAngle | None = None
    end_angle: _DxfAngle | None = None
    points: Annotated[list[_DxfVertex], Field(min_length=2, max_length=MAX_DXF_HANDLES)] | None = (
        None
    )
    closed: bool | None = None
    text: _DxfText | None = None
    insert: _DxfPoint | None = None
    height: _DxfPositive | None = None
    rotation: _DxfAngle | None = None
    width: _DxfPositive | None = None


class _DxfHandlesParams(_Params):
    handles: _DxfHandles


class _DxfMove(_DxfHandlesParams):
    dx: _DxfCoord = 0.0
    dy: _DxfCoord = 0.0
    dz: _DxfCoord = 0.0


class _DxfRotate(_DxfHandlesParams):
    angle: _DxfAngle = Field(description="Degrees, counter-clockwise.")
    base: _DxfPoint = (0.0, 0.0)


class _DxfScaleEntities(_DxfHandlesParams):
    factor: _DxfPositive
    base: _DxfPoint = (0.0, 0.0)


class _DxfCopy(_DxfMove):
    layer: _DxfName | None = Field(default=None, description="Layer of the copies.")


class _DxfDefineBlock(_Params):
    name: _DxfName
    base_point: _DxfPoint = (0.0, 0.0)
    handles: _DxfHandles | None = Field(default=None, description="Entities forming the block.")
    keep: bool = Field(default=False, description="Copy the entities instead of moving them.")
    replace: bool = Field(default=False, description="Insert a reference in their place.")
    description: _DxfLine = ""


class _DxfAddAttdef(_Params):
    block: _DxfName
    tag: Annotated[str, Field(min_length=1, max_length=255, pattern=r"^\S+$")]
    insert: _DxfPoint
    default: _DxfLine = ""
    prompt: _DxfLine = ""
    height: _DxfPositive = 2.5
    rotation: _DxfAngle = 0.0
    invisible: bool = False
    constant: bool = False
    layer: _DxfName | None = None
    color: _DxfLayerColor | None = None


class _DxfDeleteBlock(_Params):
    name: _DxfName
    delete_references: bool = False


_DxfAttributes = Annotated[dict[_DxfName, _DxfLine], Field(max_length=1000)]


class _DxfInsertBlock(_DxfTarget):
    name: _DxfName
    insert: _DxfPoint
    scale: _DxfScale = 1.0
    rotation: _DxfAngle = 0.0
    attributes: _DxfAttributes | None = Field(default=None, description="{tag: value}.")


class _DxfSetAttributes(_Params):
    handle: _DxfHandle
    values: _DxfAttributes = Field(min_length=1, description="{tag: value}.")


class _DxfModifyInsert(_Params):
    handle: _DxfHandle
    insert: _DxfPoint | None = None
    scale: _DxfScale | None = None
    rotation: _DxfAngle | None = None


class _DxfExplode(_DxfHandlesParams):
    attributes: Literal["text", "drop"] = Field(
        default="text", description="Turn attribute values into TEXT, or drop them."
    )
    recursive: bool = Field(default=False, description="Also explode nested references.")


# -- DXF dimension parameters ------------------------------------------------------------

_DxfDimText = Annotated[
    str,
    Field(
        max_length=MAX_DXF_TEXT,
        pattern=r"^[^\r\n]*$",
        description="Displayed text; `<>` stands for the measurement, a single space hides it.",
    ),
]


class _DxfDimTarget(_Params):
    layout: _DxfName | None = Field(default=None, description='Layout name; default "Model".')
    block: _DxfName | None = Field(default=None, description="Add to this block instead.")
    layer: _DxfName | None = Field(default=None, description="Default: the current layer.")
    color: _DxfLayerColor | None = Field(
        default=None, description='ACI 0-256, a colour name, "bylayer", "byblock" or `#RRGGBB`.'
    )
    text: _DxfDimText | None = Field(default=None, description="Default: the measurement.")
    style: _DxfName | None = Field(default=None, description="Dimension style; default current.")
    text_height: _DxfPositive | None = None
    arrow_size: _DxfPositive | None = None
    decimals: int | None = Field(default=None, ge=0, le=8, strict=True)
    decimal_separator: Literal[".", ","] | None = None


class _DxfAddLinearDim(_DxfDimTarget):
    p1: _DxfPoint
    p2: _DxfPoint
    base: _DxfPoint | None = Field(
        default=None, description="A point on the dimension line (exclusive with distance)."
    )
    distance: _DxfCoord | None = Field(
        default=None, description="Offset of the dimension line from p1 (positive = left)."
    )
    angle: _DxfAngle | Literal["horizontal", "vertical"] = Field(
        default=0.0, description='Measuring direction in degrees, "horizontal" or "vertical".'
    )


class _DxfAddAlignedDim(_DxfDimTarget):
    p1: _DxfPoint
    p2: _DxfPoint
    distance: _DxfCoord = Field(description="Offset of the dimension line (positive = left).")


class _DxfAddRadialDim(_DxfDimTarget):
    center: _DxfPoint | None = None
    radius: _DxfPositive | None = None
    entity: _DxfHandle | None = Field(
        default=None, description="Take the circle from this CIRCLE/ARC (exclusive with center)."
    )
    angle: _DxfAngle = Field(default=0.0, description="Direction from the centre, degrees.")


class _DxfSetDimText(_Params):
    handle: _DxfHandle
    text: _DxfDimText | None = Field(description="`null` restores the plain measurement.")


class _DxfUpdateDims(_Params):
    handles: _DxfHandles | None = Field(
        default=None, description="Default: every unlocked dimension of the layout."
    )
    layout: _DxfName | None = Field(default=None, description='Layout name; default "Model".')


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


def _xlsx_letter(column: str | int) -> str:
    return column if isinstance(column, str) else get_column_letter(column)


def _xlsx_cell_count(ws: Any, ref: str) -> int:
    """Number of cells a range spans (column/row spans use the sheet's used area)."""
    lo, _, hi = ref.strip().partition(":")
    hi = hi or lo
    a, b = _XLSX_REF.fullmatch(lo), _XLSX_REF.fullmatch(hi)
    if a and b:
        cols = abs(_xlsx_col_index(a.group(1)) - _xlsx_col_index(b.group(1))) + 1
        rows = abs(int(a.group(2)) - int(b.group(2))) + 1
        return cols * rows
    ca, cb = _XLSX_COL.fullmatch(lo), _XLSX_COL.fullmatch(hi)
    if ca and cb:
        cols = abs(_xlsx_col_index(ca.group(1)) - _xlsx_col_index(cb.group(1))) + 1
        return cols * max(int(ws.max_row), 1)
    ra, rb = _XLSX_ROW.fullmatch(lo), _XLSX_ROW.fullmatch(hi)
    if ra and rb:
        return (abs(int(ra.group(1)) - int(rb.group(1))) + 1) * max(int(ws.max_column), 1)
    raise ValueError(f"invalid range {ref!r}")


_Prepare = Callable[[dict[str, Any]], dict[str, Any]]


def _xlsx_call(method: str, *, limit: str | None = None, prepare: _Prepare | None = None) -> _Apply:
    """Call ``XlsxDocument.<method>`` with every parameter (defaults mirror the method's).

    ``limit`` names a range parameter whose cell count must not exceed
    :data:`MAX_XLSX_CELLS`; ``prepare`` adapts the parameters to the method signature.
    """

    def apply(doc: Document, params: BaseModel, _: _Context) -> None:
        kwargs = params.model_dump()
        if prepare is not None:
            kwargs = prepare(kwargs)
        if limit is not None and kwargs.get(limit) is not None:
            ws = get_sheet(doc.native, kwargs["sheet"])  # type: ignore[attr-defined]
            if _xlsx_cell_count(ws, kwargs[limit]) > MAX_XLSX_CELLS:
                raise ValueError(f"{kwargs[limit]} spans more than {MAX_XLSX_CELLS} cells")
        try:
            getattr(doc, method)(**kwargs)
        except (CellCoordinatesException, OperationNotSupportedError) as exc:
            raise ValueError(str(exc)) from exc

    return apply


def _rename(**names: str) -> _Prepare:
    def prepare(kwargs: dict[str, Any]) -> dict[str, Any]:
        return {names.get(k, k): v for k, v in kwargs.items()}

    return prepare


def _xlsx_rows(kwargs: dict[str, Any]) -> dict[str, Any]:
    rows = [
        [_XlsxTyped(**v).native() if isinstance(v, dict) else v for v in row]
        for row in kwargs["rows"]
    ]
    return {**kwargs, "rows": rows}


def _xlsx_formats(kwargs: dict[str, Any]) -> dict[str, Any]:
    corners = [_XLSX_REF.fullmatch(c) for c in str(kwargs["to"]).split(":")]
    if all(corners) and _xlsx_cell_count(None, kwargs["to"]) > MAX_XLSX_CELLS:
        raise ValueError(f"{kwargs['to']} spans more than {MAX_XLSX_CELLS} cells")
    return kwargs


def _xlsx_cols_at(kwargs: dict[str, Any]) -> dict[str, Any]:
    at = kwargs["at"]
    return {**kwargs, "at": at if isinstance(at, int) else _xlsx_col_index(at)}


def _xlsx_border(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {**kwargs, "sides": tuple(kwargs["sides"])}


def _xlsx_hidden(kwargs: dict[str, Any]) -> dict[str, Any]:
    cols = kwargs["cols"]
    if cols is not None:
        cols = (_xlsx_letter(cols[0]), _xlsx_letter(cols[1]))
    rows = tuple(kwargs["rows"]) if kwargs["rows"] is not None else None
    return {**kwargs, "rows": rows, "cols": cols}


def _xlsx_sort(kwargs: dict[str, Any]) -> dict[str, Any]:
    keys = [(_xlsx_letter(k["column"]), k["ascending"]) for k in kwargs["keys"]]
    return {**kwargs, "keys": keys}


def _xlsx_duplicates(kwargs: dict[str, Any]) -> dict[str, Any]:
    columns = kwargs["columns"]
    return {**kwargs, "columns": None if columns is None else [_xlsx_letter(c) for c in columns]}


def _xlsx_filter(kwargs: dict[str, Any]) -> dict[str, Any]:
    criteria = kwargs["criteria"]
    if criteria is not None:
        criteria = {str(_xlsx_check_column(k)): v for k, v in criteria.items()}
    return {**kwargs, "criteria": criteria}


def _xlsx_pivot(kwargs: dict[str, Any]) -> dict[str, Any]:
    values = [v if isinstance(v, str) else (v["field"], v["aggregate"]) for v in kwargs["values"]]
    return {**kwargs, "values": values}


_XLSX_OPERATIONS: tuple[tuple[str, str, type[BaseModel], _Apply], ...] = (
    (
        "set_cell",
        "Write a cell (`=...` becomes a formula).",
        _XlsxSetCell,
        _xlsx_call("set_cell", prepare=_rename(cell="coordinate")),
    ),
    (
        "set_range",
        "Write a 2-D block of values.",
        _XlsxSetRange,
        _xlsx_call("set_range", prepare=_xlsx_rows),
    ),
    (
        "clear_range",
        "Clear values in a range (formatting kept).",
        _XlsxRange,
        _xlsx_call("clear_range", limit="cell_range"),
    ),
    (
        "move_range",
        "Move cells (cut and paste); references follow, those to overwritten cells are lost.",
        _XlsxMoveRange,
        _xlsx_call("move_range", limit="cell_range"),
    ),
    (
        "copy_formats",
        "Copy formatting and merged ranges, but no values.",
        _XlsxCopyFormats,
        _xlsx_call("copy_formats", limit="cell_range", prepare=_xlsx_formats),
    ),
    ("add_sheet", "Add an empty sheet.", _XlsxAddSheet, _xlsx_call("add_sheet")),
    ("delete_sheet", "Delete a sheet.", _XlsxTarget, _xlsx_call("delete_sheet")),
    (
        "rename_sheet",
        "Rename a sheet (formula references follow).",
        _XlsxRenameSheet,
        _xlsx_call("rename_sheet"),
    ),
    (
        "copy_sheet",
        "Duplicate a sheet after the source.",
        _XlsxRenameSheet,
        _xlsx_call("copy_sheet"),
    ),
    ("move_sheet", "Move a sheet to a new position.", _XlsxMoveSheet, _xlsx_call("move_sheet")),
    (
        "set_sheet_state",
        "Show or hide a sheet.",
        _XlsxSheetState,
        _xlsx_call("set_sheet_state"),
    ),
    ("insert_rows", "Insert blank rows.", _XlsxRows, _xlsx_call("insert_rows")),
    ("delete_rows", "Delete rows.", _XlsxRows, _xlsx_call("delete_rows")),
    (
        "insert_cols",
        "Insert blank columns.",
        _XlsxCols,
        _xlsx_call("insert_cols", prepare=_xlsx_cols_at),
    ),
    (
        "delete_cols",
        "Delete columns.",
        _XlsxCols,
        _xlsx_call("delete_cols", prepare=_xlsx_cols_at),
    ),
    (
        "merge_cells",
        "Merge a range (top-left value kept).",
        _XlsxRange,
        _xlsx_call("merge_cells", limit="cell_range"),
    ),
    ("unmerge_cells", "Unmerge merged ranges.", _XlsxUnmerge, _xlsx_call("unmerge_cells")),
    (
        "set_number_format",
        "Apply a number format.",
        _XlsxNumberFormat,
        _xlsx_call("set_number_format", limit="cell_range"),
    ),
    ("set_font", "Change font attributes.", _XlsxFont, _xlsx_call("set_font", limit="cell_range")),
    ("set_fill", "Set a solid fill colour.", _XlsxFill, _xlsx_call("set_fill", limit="cell_range")),
    (
        "set_alignment",
        "Change alignment and wrapping.",
        _XlsxAlignment,
        _xlsx_call("set_alignment", limit="cell_range"),
    ),
    (
        "set_border",
        "Set or remove cell borders.",
        _XlsxBorder,
        _xlsx_call("set_border", limit="cell_range", prepare=_xlsx_border),
    ),
    (
        "set_column_width",
        "Set a column width.",
        _XlsxColumnWidth,
        _xlsx_call("set_column_width"),
    ),
    ("set_row_height", "Set a row height.", _XlsxRowHeight, _xlsx_call("set_row_height")),
    (
        "auto_fit_columns",
        "Size columns to their content.",
        _XlsxSheet,
        _xlsx_call("auto_fit_columns"),
    ),
    ("freeze_panes", "Freeze or unfreeze panes.", _XlsxFreeze, _xlsx_call("freeze_panes")),
    (
        "set_hidden",
        "Hide or unhide rows/columns.",
        _XlsxHidden,
        _xlsx_call("set_hidden", prepare=_xlsx_hidden),
    ),
    (
        "sort_range",
        "Sort the rows of a range.",
        _XlsxSort,
        _xlsx_call("sort_range", limit="cell_range", prepare=_xlsx_sort),
    ),
    (
        "remove_duplicates",
        "Remove duplicate rows from a range.",
        _XlsxDuplicates,
        _xlsx_call("remove_duplicates", limit="cell_range", prepare=_xlsx_duplicates),
    ),
    (
        "set_auto_filter",
        "Install an AutoFilter, optionally filtering rows.",
        _XlsxAutoFilter,
        _xlsx_call("set_auto_filter", limit="cell_range", prepare=_xlsx_filter),
    ),
    (
        "clear_auto_filter",
        "Remove the AutoFilter and show its rows.",
        _XlsxSheet,
        _xlsx_call("clear_auto_filter"),
    ),
    ("add_chart", "Add a chart.", _XlsxAddChart, _xlsx_call("add_chart")),
    (
        "remove_charts",
        "Remove one or all charts.",
        _XlsxRemoveIndexed,
        _xlsx_call("remove_charts"),
    ),
    (
        "add_conditional_format",
        "Add a conditional-format rule.",
        _XlsxConditionalFormat,
        _xlsx_call("add_conditional_format"),
    ),
    (
        "remove_conditional_formats",
        "Remove conditional-format rules.",
        _XlsxRemoveConditional,
        _xlsx_call("remove_conditional_formats"),
    ),
    (
        "add_data_validation",
        "Add a data-validation rule.",
        _XlsxDataValidation,
        _xlsx_call("add_data_validation"),
    ),
    (
        "remove_data_validations",
        "Remove one or all data-validation rules.",
        _XlsxRemoveIndexed,
        _xlsx_call("remove_data_validations"),
    ),
    (
        "pivot_table",
        "Compute a pivot table into a new sheet.",
        _XlsxPivot,
        _xlsx_call("pivot_table", limit="source_range", prepare=_xlsx_pivot),
    ),
)


def _pptx_call(method: str) -> _Apply:
    """Call ``PptxDocument.<method>`` with the given parameters (unset fields omitted).

    The PPTX layer reports a missing shape, a shape without text or a layout without
    the needed placeholder as a plain :class:`AnyDocError`; those become invalid
    operations that name the failing step.
    """
    return _pptx_wrap(_call(method))


_PPTX_OPERATIONS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    ("add_slide", "Add a slide from a layout, optionally with title/body/notes.", _PptxAddSlide),
    ("delete_slide", "Delete a slide.", _PptxSlideIndex),
    ("duplicate_slide", "Copy a slide (shapes, pictures, notes).", _PptxDuplicateSlide),
    ("move_slide", "Move a slide to a new position.", _PptxMoveSlide),
    ("reorder_slides", "Reorder all slides by a permutation.", _PptxReorderSlides),
    ("set_notes", "Set or clear a slide's speaker notes.", _PptxNotes),
    ("add_textbox", "Add a text box.", _PptxAddTextbox),
    ("set_shape_text", "Replace the text of a shape.", _PptxSetText),
    ("add_shape_paragraph", "Append a paragraph to a shape's text.", _PptxAddParagraph),
    ("format_text", "Format a shape's text (font, alignment, anchor…).", _PptxFormatText),
    ("add_shape", "Add a basic auto shape.", _PptxAddShape),
    ("add_line", "Add a straight line.", _PptxAddLine),
    ("style_shape", "Set a shape's fill and outline.", _PptxStyleShape),
    ("set_geometry", "Move, resize or rotate a shape.", _PptxGeometry),
    ("delete_shape", "Delete a shape.", _PptxShape),
    ("set_z_order", "Bring a shape to front/back or a stacking position.", _PptxZOrder),
    ("add_table", "Add a table from rows of values or an empty rows x cols grid.", _PptxAddTable),
    ("set_table_cell", "Set the text of one table cell.", _PptxTableCell),
    ("set_table_data", "Write a block of values into a table.", _PptxTableData),
    ("insert_table_row", "Insert a table row (copies its neighbour's format).", _PptxInsertRow),
    ("delete_table_row", "Delete a table row.", _PptxTableLine),
    (
        "insert_table_column",
        "Insert a table column (copies its neighbour's format).",
        _PptxInsertColumn,
    ),
    ("delete_table_column", "Delete a table column.", _PptxTableLine),
    ("set_table_column_width", "Set the width of a table column.", _PptxColumnWidth),
    ("set_table_row_height", "Set the minimum height of a table row.", _PptxRowHeight),
    ("merge_table_cells", "Merge the rectangle between two table cells.", _PptxMergeCells),
    ("unmerge_table_cells", "Split a merged table region.", _PptxUnmergeCells),
    ("format_table_cells", "Format table cells (font, alignment, fill).", _PptxFormatCells),
    (
        "set_table_options",
        "Toggle header row, banded rows and first-column emphasis.",
        _PptxTableOptions,
    ),
    ("add_chart", "Add a native chart (column, bar, line, pie, scatter…).", _PptxAddChart),
    (
        "set_chart_options",
        "Set chart titles, axis titles, legend, data labels and colours.",
        _PptxChartOptions,
    ),
    ("update_chart_data", "Replace a chart's categories and series.", _PptxUpdateChart),
    (
        "set_slide_layout",
        "Switch a slide to another layout, re-binding its placeholders.",
        _PptxSetLayout,
    ),
    ("rename_layout", "Rename a slide layout.", _PptxRenameLayout),
    (
        "remove_unused_layouts",
        "Delete layouts no slide uses (each master keeps one).",
        _NoParams,
    ),
    (
        "set_background",
        "Set a solid background on a slide, layout, master or the whole deck.",
        _PptxBackground,
    ),
    (
        "set_master_text_style",
        "Change the master's default title/body/other text formatting.",
        _PptxMasterTextStyle,
    ),
    ("set_theme_colors", "Change theme scheme colours (accent1, dk1…).", _PptxThemeColors),
    ("set_theme_fonts", "Change the theme's heading and body fonts.", _PptxThemeFonts),
    (
        "apply_theme",
        "Copy the colours, fonts and effects of another PPTX session's theme.",
        _PptxApplyTheme,
    ),
    ("set_slide_size", "Change the slide size, optionally scaling every shape.", _PptxSlideSize),
)


def _pptx_check_table(rows: int, cols: int) -> None:
    """Refuse a table larger than the PPTX table limits."""
    if rows > MAX_PPTX_TABLE_ROWS:
        raise ValueError(f"a table may have at most {MAX_PPTX_TABLE_ROWS} rows")
    if cols > MAX_PPTX_TABLE_COLS:
        raise ValueError(f"a table may have at most {MAX_PPTX_TABLE_COLS} columns")
    if rows * cols > MAX_PPTX_TABLE_CELLS:
        raise ValueError(f"a table may have at most {MAX_PPTX_TABLE_CELLS} cells")


def _pptx_table_size(doc: Document, slide: int, shape_id: int) -> tuple[int, int] | None:
    """Return ``(rows, cols)`` of a table shape, or ``None`` when it is not a table.

    Missing slides, shapes and non-table shapes are left to the PPTX layer, which
    reports them with a precise message.
    """
    try:
        shape = find_shape(doc.native, slide, shape_id)  # type: ignore[attr-defined]
    except (AnyDocError, IndexError):
        return None
    if not getattr(shape, "has_table", False):
        return None
    return len(shape.table.rows), len(shape.table.columns)


def _pptx_table_growth(doc: Document, params: BaseModel) -> None:
    """Check that a table-creating or table-growing operation stays within limits."""
    if isinstance(params, _PptxAddTable):
        data = params.data or []
        rows = params.rows if params.rows is not None else len(data)
        cols = params.cols if params.cols is not None else max(map(len, data), default=0)
        _pptx_check_table(rows, cols)
        return
    assert isinstance(params, _PptxShape)
    size = _pptx_table_size(doc, params.slide, params.shape_id)
    if size is None:
        return
    rows, cols = size
    if isinstance(params, _PptxInsertRow):
        rows += 1
    elif isinstance(params, _PptxInsertColumn):
        cols += 1
    elif isinstance(params, _PptxTableData) and params.resize:
        rows = max(rows, params.start_row + len(params.data))
        cols = max(cols, params.start_col + max(map(len, params.data), default=0))
    _pptx_check_table(rows, cols)


_PPTX_GROWING = frozenset(
    {"add_table", "set_table_data", "insert_table_row", "insert_table_column"}
)


def _pptx_add_chart(doc: Document, params: BaseModel, _: _Context) -> None:
    assert isinstance(params, _PptxAddChart)
    options = params.model_dump(
        exclude_unset=True,
        include={"title", "x_title", "y_title", "stacking", "data_labels", "number_format"},
    )
    if params.colors is not None:
        options["colors"] = params.colors
    doc.add_chart(  # type: ignore[attr-defined]
        params.slide,
        params.kind,
        params.labels(),
        params.pairs(),
        left=params.left,
        top=params.top,
        width=params.width,
        height=params.height,
        legend=None if params.legend == "none" else params.legend,
        **options,
    )


def _pptx_update_chart(doc: Document, params: BaseModel, _: _Context) -> None:
    assert isinstance(params, _PptxUpdateChart)
    kind = doc.chart_info(params.slide, params.shape_id).kind  # type: ignore[attr-defined]
    if (kind == "scatter") != params.scatter:
        raise ValueError(
            "scatter charts take series points; other charts take categories and values"
        )
    if kind == "pie" and len(params.series) != 1:
        raise ValueError("A pie chart takes exactly one series")
    doc.update_chart_data(  # type: ignore[attr-defined]
        params.slide, params.shape_id, params.labels(), params.pairs()
    )


def _pptx_wrap(inner: _Apply) -> _Apply:
    """Report plain PPTX-layer errors (missing chart, wrong shape…) as invalid operations."""

    def apply(doc: Document, params: BaseModel, ctx: _Context) -> None:
        try:
            inner(doc, params, ctx)
        except AnyDocError as exc:
            if type(exc) not in (AnyDocError, OperationNotSupportedError):
                raise
            raise ValueError(str(exc)) from exc

    return apply


def _pptx_background(doc: Document, params: BaseModel, _: _Context) -> None:
    assert isinstance(params, _PptxBackground)
    color = None if params.color.lower() == "none" else params.color
    doc.set_background(  # type: ignore[attr-defined]
        color, slide=params.slide, layout=params.layout, master=params.master
    )


def _pptx_apply_theme(doc: Document, params: BaseModel, ctx: _Context) -> None:
    assert isinstance(params, _PptxApplyTheme)
    if ctx.resolve is None:
        raise InvalidOperationError("apply_theme needs access to other document sessions")
    path, fmt = ctx.resolve(params.document)
    if fmt != "pptx":
        raise InvalidOperationError(f"Document {params.document} is {fmt}, not pptx")
    doc.apply_theme(  # type: ignore[attr-defined]
        path,
        colors=params.colors,
        fonts=params.fonts,
        effects=params.effects,
        master=params.master,
    )


def _pptx_slide_size(doc: Document, params: BaseModel, _: _Context) -> None:
    assert isinstance(params, _PptxSlideSize)
    doc.set_slide_size(params.value(), scale=params.scale)  # type: ignore[attr-defined]


_PPTX_CUSTOM: dict[str, _Apply] = {
    "add_chart": _pptx_wrap(_pptx_add_chart),
    "update_chart_data": _pptx_wrap(_pptx_update_chart),
    "set_background": _pptx_wrap(_pptx_background),
    "apply_theme": _pptx_wrap(_pptx_apply_theme),
    "set_slide_size": _pptx_wrap(_pptx_slide_size),
}


def _pptx_apply(method: str) -> _Apply:
    """Return the apply function of PPTX operation ``method`` (with table size checks)."""
    if method in _PPTX_CUSTOM:
        return _PPTX_CUSTOM[method]
    inner = _pptx_call(method)
    if method not in _PPTX_GROWING:
        return inner

    def apply(doc: Document, params: BaseModel, ctx: _Context) -> None:
        _pptx_table_growth(doc, params)
        inner(doc, params, ctx)

    return apply


def _dxf_call(method: str) -> _Apply:
    """Call ``DxfDocument.<method>`` with the given parameters (``None`` fields omitted).

    The DXF layer reports bad names, handles and values as ``KeyError``/``ValueError``,
    which :meth:`DocumentEditor._run` turns into invalid operations.
    """

    def apply(doc: Document, params: BaseModel, _: _Context) -> None:
        getattr(doc, method)(**params.model_dump(exclude_none=True))

    return apply


def _dxf_explode_size(native: Any, name: str, recursive: bool, memo: dict[str, int]) -> int:
    """Return how many entities exploding one reference to block ``name`` creates."""
    key = name.lower()
    if key in memo:
        return memo[key]
    memo[key] = MAX_DXF_EXPLODE + 1  # a block that (indirectly) contains itself is unbounded
    block = native.blocks.get(name)
    total = 0
    for entity in block if block is not None else ():
        kind = entity.dxftype()
        if kind == "ATTDEF":
            continue
        if kind == "INSERT":
            count = max(1, int(entity.mcount))
            if recursive:
                nested = _dxf_explode_size(native, str(entity.dxf.get("name", "")), True, memo)
                total += count * (nested + len(entity.attribs))
            else:
                total += count
        else:
            total += 1
        if total > MAX_DXF_EXPLODE:
            break
    memo[key] = total
    return total


def _dxf_explode(doc: Document, params: BaseModel, ctx: _Context) -> None:
    """Explode block references after checking that the result stays within limits."""
    assert isinstance(params, _DxfExplode)
    native = doc.native  # type: ignore[attr-defined]
    memo: dict[str, int] = {}
    total = 0
    for handle in params.handles:
        entity = native.entitydb.get(handle.upper())
        if entity is None or entity.dxftype() != "INSERT":
            continue  # reported by the DXF layer with a precise message
        name = str(entity.dxf.get("name", ""))
        try:
            size = _dxf_explode_size(native, name, params.recursive, memo)
        except RecursionError:
            raise ValueError("block references are nested too deeply to explode") from None
        total += max(1, int(entity.mcount)) * (size + len(entity.attribs))
        if total > MAX_DXF_EXPLODE:
            raise ValueError(f"exploding would create more than {MAX_DXF_EXPLODE} entities")
    _dxf_call("explode")(doc, params, ctx)


def _dxf_set_dimension_text(doc: Document, params: BaseModel, _: _Context) -> None:
    """Set (or with ``null`` reset) a dimension text; ``None`` is meaningful here."""
    assert isinstance(params, _DxfSetDimText)
    doc.set_dimension_text(params.handle, params.text)  # type: ignore[attr-defined]


_DXF_OPERATIONS: tuple[tuple[str, str, type[BaseModel], _Apply], ...] = (
    ("add_layer", "Create a layer.", _DxfAddLayer, _dxf_call("add_layer")),
    ("set_layer", "Change layer colour, linetype or state.", _DxfSetLayer, _dxf_call("set_layer")),
    (
        "rename_layer",
        "Rename a layer (entities follow).",
        _DxfRename,
        _dxf_call("rename_layer"),
    ),
    (
        "delete_layer",
        "Delete a layer, moving or deleting its entities.",
        _DxfDeleteLayer,
        _dxf_call("delete_layer"),
    ),
    ("purge_layers", "Delete every unused layer.", _NoParams, _dxf_call("purge_layers")),
    (
        "set_current_layer",
        "Make a layer the current layer.",
        _DxfLayerName,
        _dxf_call("set_current_layer"),
    ),
    ("add_line", "Add a LINE.", _DxfAddLine, _dxf_call("add_line")),
    ("add_circle", "Add a CIRCLE.", _DxfAddCircle, _dxf_call("add_circle")),
    ("add_arc", "Add a counter-clockwise ARC.", _DxfAddArc, _dxf_call("add_arc")),
    ("add_polyline", "Add an LWPOLYLINE (R2000+).", _DxfAddPolyline, _dxf_call("add_polyline")),
    ("add_text", "Add a single-line TEXT.", _DxfAddText, _dxf_call("add_text")),
    ("add_mtext", "Add a multi-line MTEXT (R2000+).", _DxfAddMText, _dxf_call("add_mtext")),
    (
        "modify_entity",
        "Change an entity's layer, colour, linetype or geometry.",
        _DxfModifyEntity,
        _dxf_call("modify_entity"),
    ),
    ("delete_entities", "Delete entities.", _DxfHandlesParams, _dxf_call("delete_entities")),
    ("move_entities", "Translate entities.", _DxfMove, _dxf_call("move_entities")),
    ("rotate_entities", "Rotate entities about a point.", _DxfRotate, _dxf_call("rotate_entities")),
    (
        "scale_entities",
        "Scale entities uniformly about a point.",
        _DxfScaleEntities,
        _dxf_call("scale_entities"),
    ),
    ("copy_entities", "Copy entities with an offset.", _DxfCopy, _dxf_call("copy_entities")),
    (
        "define_block",
        "Create a block, optionally from entities.",
        _DxfDefineBlock,
        _dxf_call("define_block"),
    ),
    (
        "add_attdef",
        "Add an attribute definition to a block.",
        _DxfAddAttdef,
        _dxf_call("add_attdef"),
    ),
    (
        "rename_block",
        "Rename a block (references follow).",
        _DxfRename,
        _dxf_call("rename_block"),
    ),
    (
        "delete_block",
        "Delete a block, optionally with its references.",
        _DxfDeleteBlock,
        _dxf_call("delete_block"),
    ),
    ("purge_blocks", "Delete every unreferenced block.", _NoParams, _dxf_call("purge_blocks")),
    (
        "insert_block",
        "Insert a block reference with attribute values.",
        _DxfInsertBlock,
        _dxf_call("insert_block"),
    ),
    (
        "set_attributes",
        "Set attribute values of a block reference.",
        _DxfSetAttributes,
        _dxf_call("set_attributes"),
    ),
    (
        "modify_insert",
        "Move, scale or rotate a block reference.",
        _DxfModifyInsert,
        _dxf_call("modify_insert"),
    ),
    ("explode", "Explode block references into their entities.", _DxfExplode, _dxf_explode),
    (
        "add_linear_dimension",
        "Add a horizontal, vertical or rotated linear dimension.",
        _DxfAddLinearDim,
        _dxf_call("add_linear_dimension"),
    ),
    (
        "add_aligned_dimension",
        "Add a dimension parallel to the measured points.",
        _DxfAddAlignedDim,
        _dxf_call("add_aligned_dimension"),
    ),
    (
        "add_radius_dimension",
        "Add a radius dimension to a circle or arc.",
        _DxfAddRadialDim,
        _dxf_call("add_radius_dimension"),
    ),
    (
        "add_diameter_dimension",
        "Add a diameter dimension to a circle or arc.",
        _DxfAddRadialDim,
        _dxf_call("add_diameter_dimension"),
    ),
    (
        "set_dimension_text",
        "Override or reset the text of a dimension.",
        _DxfSetDimText,
        _dxf_set_dimension_text,
    ),
    (
        "update_dimensions",
        "Redraw dimensions from their definition points.",
        _DxfUpdateDims,
        _dxf_call("update_dimensions"),
    ),
    (
        "delete_dimensions",
        "Delete dimensions with their geometry blocks.",
        _DxfHandlesParams,
        _dxf_call("delete_dimensions"),
    ),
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
    "xlsx": {
        name: OperationSpec(name, "xlsx", description, params, apply)
        for name, description, params, apply in _XLSX_OPERATIONS
    },
    "pptx": {
        name: OperationSpec(name, "pptx", description, params, _pptx_apply(name))
        for name, description, params in _PPTX_OPERATIONS
    },
    "dxf": {
        name: OperationSpec(name, "dxf", description, params, apply)
        for name, description, params, apply in _DXF_OPERATIONS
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
