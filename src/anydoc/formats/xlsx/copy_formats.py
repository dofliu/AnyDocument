"""Copy the formatting of cells, as pasting does in a spreadsheet application (T113h).

:func:`copy_formats` carries over cell styles (font, fill, border, alignment, number format,
protection) and merged ranges, but no values: those are written separately, because the
program that copied the cells knows what they were at that time.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import copy
from typing import Any

from openpyxl.styles.cell_style import StyleArray
from openpyxl.utils import column_index_from_string
from openpyxl.worksheet.merge import MergedCellRange
from openpyxl.worksheet.worksheet import Worksheet

from anydoc.formats.xlsx.move import Rect
from anydoc.formats.xlsx.structure import MAX_COL, MAX_ROW


def copy_formats(ws: Worksheet, cell_range: str, dest: Worksheet, to: str) -> str:
    """Format ``to`` of sheet ``dest`` like ``cell_range``; return the range formatted.

    ``to`` is the cell where the top-left cell goes, or a range that holds ``cell_range`` a
    whole number of times and is filled with repetitions. Merged ranges in it are replaced
    by those of ``cell_range``. The format of a single cell may also be given to the
    top-left cell of a merged range, which then stays merged.

    Raises:
        ValueError: if the sizes do not match, or if a merged range would be cut or end
            up in a table. Nothing is changed then.
    """
    source, target = Rect.parse(cell_range), Rect.parse(to)
    height, width = source.bottom - source.top + 1, source.right - source.left + 1
    if target.top == target.bottom and target.left == target.right:
        target = target._replace(right=target.left + width - 1, bottom=target.top + height - 1)
    rows, cols = target.bottom - target.top + 1, target.right - target.left + 1
    if target.right > MAX_COL or target.bottom > MAX_ROW:
        raise ValueError(f"{cell_range} does not fit on the sheet at {to}")
    if rows % height or cols % width:
        raise ValueError(f"{to} does not hold {cell_range} a whole number of times")

    # Everything is read first: the two ranges may overlap.
    sheet: Any = ws
    other: Any = dest
    replaced: list[Rect] = []
    for merged in other.merged_cells.ranges:
        rect = Rect(*merged.bounds)
        if target.covers(rect):
            replaced.append(rect)
        elif target.common(rect):
            if (rows, cols) != (1, 1) or (target.left, target.top) != (rect.left, rect.top):
                raise ValueError(f"Cannot overwrite part of the merged range {rect.coord}")
            target = rect
    merges = [
        Rect(*merged.bounds).moved(target.top + r - source.top, target.left + c - source.left)
        for merged in sheet.merged_cells.ranges
        if source.covers(Rect(*merged.bounds))
        for r in range(0, rows, height)
        for c in range(0, cols, width)
    ]
    tables = [(t.displayName, Rect.parse(t.ref)) for t in other.tables.values()]
    for rect in merges:
        for name, table in tables:
            if rect.common(table):
                raise ValueError(f"Merged range {rect.coord} cannot be put into table {name!r}")
    style_at = _styles(ws)
    styles = [
        [style_at(source.top + r, source.left + c) for c in range(width)] for r in range(height)
    ]

    _replace_merges(other, set(replaced), merges)
    present = _styles(dest)
    default = StyleArray()
    for row in range(target.top, target.bottom + 1):
        line = styles[(row - target.top) % height]
        for col in range(target.left, target.right + 1):
            style = line[(col - target.left) % width]
            # A cell that only looks right because of its row or column needs its own style:
            # a value written later would otherwise create it without one.
            if style != default or present(row, col) != style:
                other.cell(row, col)._style = copy(style)
    return target.coord


def _replace_merges(ws: Any, old: set[Rect], new: list[Rect]) -> None:
    """Split ``old`` and merge ``new``; openpyxl's own methods search all ranges each time."""
    ranges = {r for r in ws.merged_cells.ranges if Rect(*r.bounds) not in old}
    for rect in old:
        for row in range(rect.top, rect.bottom + 1):
            for col in range(rect.left, rect.right + 1):
                if (row, col) != (rect.top, rect.left):
                    ws._cells.pop((row, col), None)
    for rect in new:
        merged = MergedCellRange(ws, rect.coord)
        ranges.add(merged)
        ws._clean_merge_range(merged)
    ws.merged_cells.ranges = ranges


def _styles(ws: Any) -> Callable[[int, int], StyleArray]:
    """Lookup of the style a cell shows: its own, else that of its row or column."""
    columns: dict[int, StyleArray] = {}
    for key, dim in ws.column_dimensions.items():
        if dim.has_style:
            first = dim.min or column_index_from_string(key)
            for col in range(first, (dim.max or first) + 1):
                columns[col] = dim._style
    default = StyleArray()

    def style(row: int, col: int) -> StyleArray:
        cell = ws._cells.get((row, col))
        if cell is not None:
            return cell._style  # type: ignore[no-any-return]
        line = ws.row_dimensions.get(row)
        if line is not None and line.has_style:
            return line._style  # type: ignore[no-any-return]
        return columns.get(col, default)

    return style
