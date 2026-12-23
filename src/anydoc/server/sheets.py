"""Read-only queries of a stored spreadsheet: sheets and windows of cells.

These functions back the spreadsheet endpoints of the API (``/docs/{id}/sheets`` and
``/docs/{id}/cells``) used by the web spreadsheet view. They work on plain paths so
they can be used and tested without the web framework.

XLSX, XLS (opened through its XLSX conversion), ODS and CSV/TSV are supported; other
formats are refused with :class:`OperationNotSupportedError`. A CSV/TSV is a single
sheet whose first row is the header row (when the file has one).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl.utils.cell import range_boundaries
from openpyxl.utils.exceptions import CellCoordinatesException

import anydoc
from anydoc.core.errors import AnyDocError, OperationNotSupportedError
from anydoc.core.model import Document
from anydoc.formats.csv import CsvDocument
from anydoc.formats.xlsx import XlsxDocument

__all__ = [
    "DEFAULT_WINDOW_COLUMNS",
    "DEFAULT_WINDOW_ROWS",
    "MAX_CELL_WINDOW",
    "MAX_COLUMN",
    "MAX_ROW",
    "SHEET_FORMATS",
    "CellWindow",
    "SheetNotFoundError",
    "parse_cell_range",
    "sheet_cells",
    "workbook_sheets",
]

SHEET_FORMATS = ("xlsx", "xls", "ods", "csv", "tsv")
"""Formats whose sheets and cells can be queried."""

MAX_ROW = 1_048_576
"""Last row of a worksheet (as in Excel)."""

MAX_COLUMN = 16_384
"""Last column of a worksheet (``XFD``)."""

MAX_CELL_WINDOW = 100_000
"""Largest number of cells (rows x columns) one ``/cells`` query may span."""

DEFAULT_WINDOW_ROWS = 100
"""Rows returned when no range is given."""

DEFAULT_WINDOW_COLUMNS = 26
"""Columns returned when no range is given."""


class SheetNotFoundError(AnyDocError):
    """Raised when a spreadsheet has no sheet with the requested name or index."""

    def __init__(self, sheet: str) -> None:
        self.sheet = sheet
        super().__init__(f"No such sheet: {sheet}")


@dataclass(frozen=True)
class CellWindow:
    """The non-empty cells of a rectangular range of one sheet."""

    sheet: int
    name: str
    range: str
    cells: list[dict[str, Any]] = field(default_factory=list)


def _column_letter(index: int) -> str:
    letters = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def parse_cell_range(value: str | None) -> tuple[int, int, int, int]:
    """Parse ``A1:C10`` (or a single cell ``B2``) into ``(min_col, min_row, max_col, max_row)``.

    ``None`` gives the default window ``A1:Z100``. Reversed corners are normalised.

    Raises:
        ValueError: for invalid text, positions beyond ``XFD1048576`` or a range of more
            than :data:`MAX_CELL_WINDOW` cells.
    """
    if value is None:
        return 1, 1, DEFAULT_WINDOW_COLUMNS, DEFAULT_WINDOW_ROWS
    text = value.strip().replace("$", "").upper()
    if not text or text.count(":") > 1:
        raise ValueError(f"Invalid cell range: {value!r}")
    if ":" not in text:
        text = f"{text}:{text}"
    try:
        min_col, min_row, max_col, max_row = range_boundaries(text)
    except (ValueError, CellCoordinatesException):
        raise ValueError(f"Invalid cell range: {value!r}") from None
    if None in (min_col, min_row, max_col, max_row):
        raise ValueError(f"Cell range needs row and column on both ends: {value!r}")
    assert min_col is not None and min_row is not None
    assert max_col is not None and max_row is not None
    min_col, max_col = sorted((min_col, max_col))
    min_row, max_row = sorted((min_row, max_row))
    if min_row < 1 or min_col < 1 or max_row > MAX_ROW or max_col > MAX_COLUMN:
        raise ValueError(f"Cell range outside the sheet: {value!r}")
    if (max_row - min_row + 1) * (max_col - min_col + 1) > MAX_CELL_WINDOW:
        raise ValueError(f"A cell range may span at most {MAX_CELL_WINDOW} cells")
    return min_col, min_row, max_col, max_row


def _json_value(value: Any) -> Any:
    """Return a JSON-safe form of a cell value (dates as ISO text, non-finite as text)."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        number = float(value)
        return number if math.isfinite(number) else str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds() / 86400
    return str(value)


def _value_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float | Decimal):
        return "number"
    if isinstance(value, datetime | date | time | timedelta):
        return "date"
    return "string"


class _Workbook:
    """Context manager opening a stored spreadsheet."""

    def __init__(self, path: Path, format_id: str) -> None:
        if format_id not in SHEET_FORMATS:
            raise OperationNotSupportedError(
                f"{format_id} is not a spreadsheet: sheets and cells are only "
                f"available for {', '.join(SHEET_FORMATS)}"
            )
        self._path = path

    def __enter__(self) -> Document:
        self._doc = anydoc.open(self._path)
        return self._doc

    def __exit__(self, *exc: object) -> None:
        self._doc.close()


def _csv_rows(doc: CsvDocument) -> list[list[Any]]:
    head: list[list[Any]] = [list(doc.header)] if doc.has_header else []
    return head + doc.typed_rows()


def _sheet_index(doc: Document, sheet: str | int | None) -> tuple[int, str]:
    """Resolve a sheet name or index (name first, then a 0-based index)."""
    names = (
        ["Sheet1"] if isinstance(doc, CsvDocument) else [s.name for s in doc.sheets()]  # type: ignore[attr-defined]
    )
    if sheet is None:
        return 0, names[0]
    if isinstance(sheet, str) and sheet in names:
        return names.index(sheet), sheet
    text = str(sheet).strip()
    if text.isdigit() and int(text) < len(names):
        return int(text), names[int(text)]
    raise SheetNotFoundError(str(sheet))


def workbook_sheets(path: Path, format_id: str) -> list[dict[str, Any]]:
    """Return every sheet of a stored spreadsheet in workbook order.

    Each sheet has ``index``, ``name``, ``state`` (``visible``/``hidden``/``veryHidden``),
    ``dimensions`` (used range or ``None``), ``rows``/``columns`` (extent of the used
    range), ``merged`` ranges, and (XLSX/XLS) the layout: ``column_widths`` (letter to
    width in characters), ``row_heights`` (row number to height in points),
    ``hidden_rows``, ``hidden_columns`` and ``freeze_panes``.

    Raises:
        OperationNotSupportedError: if the document is not a spreadsheet.
    """
    with _Workbook(path, format_id) as doc:
        if isinstance(doc, CsvDocument):
            rows = len(doc.rows) + (1 if doc.has_header else 0)
            columns = doc.column_count
            used = f"A1:{_column_letter(columns)}{rows}" if rows and columns else None
            return [
                {
                    "index": 0,
                    "name": "Sheet1",
                    "state": "visible",
                    "dimensions": used,
                    "rows": rows if used else 0,
                    "columns": columns if used else 0,
                }
            ]
        out: list[dict[str, Any]] = []
        layout = getattr(doc, "layout", None)
        merged = getattr(doc, "merged_cells", None)
        for info in doc.sheets():  # type: ignore[attr-defined]
            item: dict[str, Any] = {
                "index": info.index,
                "name": info.name,
                "state": getattr(info, "state", "visible"),
                "dimensions": info.dimensions,
                "rows": info.max_row,
                "columns": info.max_column,
                "merged": list(merged(info.index)) if merged is not None else [],
            }
            if layout is not None:
                found = layout(info.index)
                item.update(
                    column_widths=dict(found["column_widths"]),
                    row_heights={str(k): v for k, v in found["row_heights"].items()},
                    hidden_rows=list(found["hidden_rows"]),
                    hidden_columns=list(found["hidden_columns"]),
                    freeze_panes=found["freeze_panes"],
                )
            out.append(item)
        return out


def _cell_dict(cell: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "coordinate": cell.coordinate,
        "row": cell.row,
        "column": cell.column,
        "value": _json_value(cell.value),
        "type": cell.type,
        "formula": cell.formula,
    }
    for key in ("number_format", "bold", "italic", "fill_color", "horizontal"):
        if hasattr(cell, key):
            out[key] = getattr(cell, key)
    return out


def sheet_cells(
    path: Path,
    format_id: str,
    sheet: str | int | None = None,
    cell_range: str | None = None,
    *,
    styles: bool = False,
) -> CellWindow:
    """Return the non-empty cells of ``cell_range`` (default ``A1:Z100``) on one sheet.

    ``sheet`` is a sheet name or 0-based index (default: the first sheet). Every cell
    has ``coordinate``, ``row``, ``column`` (1-based), ``value`` (JSON-safe: dates as
    ISO text), ``type`` (``string``/``number``/``boolean``/``date``/``formula``/``error``)
    and ``formula`` (the expression with a leading ``=`` for formula cells, else
    ``None``); XLSX/XLS cells also carry ``number_format``, ``bold``, ``italic``,
    ``fill_color`` and ``horizontal`` (alignment). ``styles`` also returns the empty
    cells that have formatting (XLSX/XLS), with type ``blank``. A formula's ``value`` is
    its cached result; formulas without one (e.g. just written through the edit API) are
    calculated with the built-in engine.

    Raises:
        SheetNotFoundError: if the sheet does not exist.
        OperationNotSupportedError: if the document is not a spreadsheet.
        ValueError: for an invalid range.
    """
    min_col, min_row, max_col, max_row = parse_cell_range(cell_range)
    window = f"{_column_letter(min_col)}{min_row}:{_column_letter(max_col)}{max_row}"

    def inside(row: int, col: int) -> bool:
        return min_row <= row <= max_row and min_col <= col <= max_col

    with _Workbook(path, format_id) as doc:
        index, name = _sheet_index(doc, sheet)
        if isinstance(doc, CsvDocument):
            cells: list[dict[str, Any]] = []
            for r, values in enumerate(_csv_rows(doc), start=1):
                if r > max_row:
                    break
                for c, value in enumerate(values, start=1):
                    if not inside(r, c) or value is None or value == "":
                        continue
                    cells.append(
                        {
                            "coordinate": f"{_column_letter(c)}{r}",
                            "row": r,
                            "column": c,
                            "value": _json_value(value),
                            "type": _value_type(value),
                            "formula": None,
                        }
                    )
            return CellWindow(index, name, window, cells)
        options = {"include_blank": True} if styles and isinstance(doc, XlsxDocument) else {}

        def read() -> list[Any]:
            listed = doc.cells(index, **options)  # type: ignore[attr-defined]
            return [c for c in listed if inside(c.row, c.column)]

        found = read()
        calculate = getattr(doc, "calculate", None)
        if calculate is not None and any(c.type == "formula" and c.value is None for c in found):
            try:
                calculate()
            except Exception:  # noqa: BLE001 - keep cached values if the engine fails
                pass
            else:
                found = read()
        return CellWindow(index, name, window, [_cell_dict(c) for c in found])
