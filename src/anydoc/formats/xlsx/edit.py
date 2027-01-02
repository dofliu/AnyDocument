"""XLSX editing primitives operating on an ``openpyxl.Workbook`` (T060)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, cast

from openpyxl import Workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.utils.cell import column_index_from_string, coordinate_from_string
from openpyxl.worksheet.cell_range import CellRange
from openpyxl.worksheet.worksheet import Worksheet

from anydoc.formats.xlsx import copy_formats as _copy_formats
from anydoc.formats.xlsx.move import move_cells
from anydoc.formats.xlsx.structure import (
    delete_references,
    rename_references,
    shift_cells,
    translate_formula,
)


class LiteralText(str):
    """Text stored as it is, even when it looks like a formula or an error (``=x``)."""


_BAD_TITLE = re.compile(r"[\[\]:*?/\\]")
MAX_TITLE = 31


def get_sheet(wb: Workbook, sheet: int | str) -> Worksheet:
    """Return a worksheet by index or name; raise ``KeyError`` if missing."""
    try:
        ws: Any = wb.worksheets[sheet] if isinstance(sheet, int) else wb[sheet]
    except (KeyError, IndexError):
        raise KeyError(f"No such sheet: {sheet!r}") from None
    return cast(Worksheet, ws)


def _pos(wb: Workbook, ws: Worksheet) -> int:
    return next(i for i, w in enumerate(wb.worksheets) if w is ws)


def check_title(wb: Workbook, title: str, *, ignore: Worksheet | None = None) -> None:
    """Validate a sheet name (length, forbidden characters, uniqueness, case-insensitive)."""
    if not title or title != title.strip("'") or len(title) > MAX_TITLE:
        raise ValueError(f"Invalid sheet name (1-{MAX_TITLE} chars, no edge quotes): {title!r}")
    if _BAD_TITLE.search(title):
        raise ValueError(f"Sheet name contains forbidden characters []:*?/\\ : {title!r}")
    for ws in [*wb.worksheets, *wb.chartsheets]:
        if ws is not ignore and ws.title.lower() == title.lower():
            raise ValueError(f"Sheet already exists: {title!r}")


def add_sheet(wb: Workbook, title: str, index: int | None = None) -> Worksheet:
    """Add an empty sheet (appended, or at ``index``)."""
    check_title(wb, title)
    return cast(Worksheet, wb.create_sheet(title, index))


def delete_sheet(wb: Workbook, sheet: int | str) -> None:
    """Delete a sheet; references to it become ``#REF!``.

    A workbook must keep at least one visible sheet.
    """
    ws = get_sheet(wb, sheet)
    if len(wb.worksheets) == 1:
        raise ValueError("Cannot delete the only sheet in a workbook")
    others: list[Any] = [s for s in [*wb.worksheets, *wb.chartsheets] if s is not ws]
    if all(s.sheet_state != "visible" for s in others):
        raise ValueError("Cannot delete the only visible sheet in a workbook")
    titles = [s.title for s in wb.worksheets]
    wb.remove(ws)
    delete_references(wb, ws, titles)


def rename_sheet(wb: Workbook, sheet: int | str, title: str) -> None:
    """Rename a sheet and rewrite every reference to it in the workbook."""
    ws = get_sheet(wb, sheet)
    check_title(wb, title, ignore=ws)
    old = ws.title
    if old == title:
        return
    if old.lower() == title.lower():
        ws.title = "_anydoc_tmp_"  # openpyxl would number a name that differs only in case
    ws.title = title
    rename_references(wb, old, title)


def copy_sheet(wb: Workbook, sheet: int | str, title: str) -> Worksheet:
    """Duplicate a sheet (values, styles, dimensions, merges) placed after the source."""
    src = get_sheet(wb, sheet)
    check_title(wb, title)
    dup = wb.copy_worksheet(src)
    dup.title = "_anydoc_tmp_"  # openpyxl's auto name may clash case-insensitively
    dup.title = title
    wb.move_sheet(dup, offset=_pos(wb, src) + 1 - _pos(wb, dup))
    return dup


def move_sheet(wb: Workbook, sheet: int | str, index: int) -> None:
    """Move a sheet to position ``index`` (0-based)."""
    ws = get_sheet(wb, sheet)
    if not 0 <= index < len(wb.worksheets):
        raise IndexError(f"Sheet position out of range: {index}")
    wb.move_sheet(ws, offset=index - _pos(wb, ws))


def set_cell(ws: Worksheet, coordinate: str, value: Any) -> None:
    """Write one cell; strings starting with ``=`` become formulas, ``None`` clears it.

    A cell covered by a merged range (not its top-left cell) raises ``ValueError``.
    """
    _writable(ws, ws[_norm(coordinate)]).value = value


def _writable(ws: Worksheet, cell: Any) -> Any:
    """Return ``cell``; raise ``ValueError`` when a merged range covers it."""
    if isinstance(cell, MergedCell):
        merged = next((r.coord for r in ws.merged_cells.ranges if cell.coordinate in r), "?")
        raise ValueError(f"Cell {cell.coordinate} is covered by merged range {merged}")
    return cell


def set_range(
    ws: Worksheet, top_left: str, rows: Sequence[Sequence[Any]], source: str | None = None
) -> str:
    """Write a 2-D block of values starting at ``top_left``; return the range written.

    ``source`` is the range the values were copied from: relative references in formulas
    then move along, as when pasting in a spreadsheet application. A block larger than
    ``source`` holds repetitions of it. Cells covered by a merged range accept only ``None``.
    """
    origin = CellRange(_norm(source)) if source is not None else None
    col_letter, row0 = coordinate_from_string(_norm(top_left))
    col0 = column_index_from_string(col_letter)
    width = 0
    for r, values in enumerate(rows):
        width = max(width, len(values))
        for c, value in enumerate(values):
            cell = ws.cell(row=row0 + r, column=col0 + c)
            if value is None and isinstance(cell, MergedCell):
                continue  # covered by a merge: never holds a value
            if origin is not None and _is_formula(value):
                size = origin.size
                value = translate_formula(
                    value,
                    row0 + r - origin.min_row - r % size["rows"],
                    col0 + c - origin.min_col - c % size["columns"],
                )
            _writable(ws, cell).value = value
            if isinstance(value, LiteralText):
                cell.data_type = "s"
    if not rows or width == 0:
        return f"{top_left.upper()}:{top_left.upper()}"
    end = ws.cell(row=row0 + len(rows) - 1, column=col0 + width - 1).coordinate
    return f"{ws.cell(row=row0, column=col0).coordinate}:{end}"


def _is_formula(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("=") and not isinstance(value, LiteralText)


def clear_range(ws: Worksheet, cell_range: str) -> int:
    """Clear values in a range (styles kept); return the number of cells cleared."""
    n = 0
    for row in ws[_norm(cell_range)] if ":" in cell_range else [[ws[_norm(cell_range)]]]:
        for cell in row:
            if isinstance(cell, MergedCell):
                continue  # covered by a merge: never holds a value
            if cell.value is not None:
                n += 1
            cell.value = None
    return n


_SPAN = re.compile(r"[A-Z]{1,3}:[A-Z]{1,3}|[1-9]\d*:[1-9]\d*")


def move_range(ws: Worksheet, cell_range: str, top_left: str, dest: Worksheet | None = None) -> str:
    """Move cells to ``top_left`` (of sheet ``dest``), as with cut and paste; return the new range.

    ``cell_range`` may be whole columns (``A:B``) or rows (``1:2``). Values and formatting
    move, all references to the cells follow, and references to overwritten cells become
    ``#REF!``. See :mod:`anydoc.formats.xlsx.move`.
    """
    ref = cell_range.strip().upper().replace("$", "")
    if not _SPAN.fullmatch(ref):
        ref = _norm(ref)
    corner = _norm(top_left)
    if ":" in corner:
        raise ValueError(f"Invalid cell reference: {top_left!r}")
    return move_cells(ws, ref, dest if dest is not None else ws, corner)


def copy_formats(ws: Worksheet, cell_range: str, to: str, dest: Worksheet | None = None) -> str:
    """Give ``to`` (of sheet ``dest``) the formatting and merged ranges of ``cell_range``.

    Returns the range formatted. See :mod:`anydoc.formats.xlsx.copy_formats`.
    """
    target = dest if dest is not None else ws
    return _copy_formats.copy_formats(ws, _norm(cell_range), target, _norm(to))


def merge_cells(ws: Worksheet, cell_range: str) -> str:
    """Merge a rectangular range (at least two cells) and return its reference.

    Like spreadsheet applications, only the top-left value is kept. A range that
    overlaps an existing merge raises ``ValueError``.
    """
    ref = _norm(cell_range)
    target = CellRange(ref)
    if target.size["rows"] * target.size["columns"] < 2:
        raise ValueError(f"A merge needs at least two cells: {cell_range!r}")
    for existing in ws.merged_cells.ranges:
        if not target.isdisjoint(existing):
            raise ValueError(f"Range {ref} overlaps merged range {existing.coord}")
    ws.merge_cells(ref)
    return str(target.coord)


def unmerge_cells(ws: Worksheet, cell_range: str | None = None) -> int:
    """Unmerge the merged ranges intersecting ``cell_range`` (all when ``None``).

    Returns the number of merged ranges removed.
    """
    target = CellRange(_norm(cell_range)) if cell_range is not None else None
    victims = [
        str(r.coord) for r in ws.merged_cells.ranges if target is None or not target.isdisjoint(r)
    ]
    for coord in victims:
        ws.unmerge_cells(coord)
    return len(victims)


def _norm(ref: str) -> str:
    ref = ref.strip().upper().replace("$", "")
    if not re.fullmatch(r"[A-Z]{1,3}\d+(:[A-Z]{1,3}\d+)?", ref):
        raise ValueError(f"Invalid cell reference: {ref!r}")
    return ref


def insert_rows(ws: Worksheet, at: int, amount: int = 1) -> None:
    """Insert ``amount`` blank rows before 1-based row ``at``; all references follow."""
    _check_pos(at, amount)
    shift_cells(ws, "row", at, amount)


def delete_rows(ws: Worksheet, at: int, amount: int = 1) -> None:
    """Delete ``amount`` rows starting at 1-based row ``at``; lost references are ``#REF!``."""
    _check_pos(at, amount)
    shift_cells(ws, "row", at, -amount)


def insert_cols(ws: Worksheet, at: int, amount: int = 1) -> None:
    """Insert ``amount`` blank columns before 1-based column ``at``; all references follow."""
    _check_pos(at, amount)
    shift_cells(ws, "col", at, amount)


def delete_cols(ws: Worksheet, at: int, amount: int = 1) -> None:
    """Delete ``amount`` columns starting at column ``at``; lost references are ``#REF!``."""
    _check_pos(at, amount)
    shift_cells(ws, "col", at, -amount)


def _check_pos(at: int, amount: int) -> None:
    if at < 1 or amount < 1:
        raise ValueError("Position and amount must be >= 1")
