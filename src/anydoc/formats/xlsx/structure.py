"""Keep every reference in a workbook valid when cells move or sheets change (T113c, T203, T204).

openpyxl only moves cells. A spreadsheet application also rewrites everything that points
at the moved cells: formulas on every sheet, defined names, merged ranges, row heights and
column widths, hidden state, frozen panes, conditional formats, data validations, filters,
tables, charts, pictures, print settings, page breaks, hyperlinks and pivot tables.
:func:`shift_cells` does the same, so an edit never silently changes a calculated result.

References to deleted cells become ``#REF!``. Edits that a spreadsheet application refuses
(cutting an array formula or a pivot table, removing a table's header row, pushing content
off the sheet) raise ``ValueError`` before anything is changed.

:func:`rename_references` walks the same places when a sheet gets a new name, and
:func:`delete_references` when a sheet has been deleted.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from openpyxl.cell.cell import Cell, MergedCell
from openpyxl.chart.data_source import MultiLevelStrRef, NumRef, StrRef
from openpyxl.descriptors.serialisable import Serialisable
from openpyxl.drawing.spreadsheet_drawing import OneCellAnchor, TwoCellAnchor
from openpyxl.formatting.formatting import ConditionalFormatting
from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.cell_range import CellRange, MultiCellRange
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.worksheet.print_settings import ColRange, RowRange
from openpyxl.worksheet.table import Table, TableColumn
from openpyxl.worksheet.views import Selection
from openpyxl.worksheet.worksheet import Worksheet

from anydoc.formats.xlsx.data import clear_auto_filter
from anydoc.formats.xlsx.style import freeze_panes, frozen_counts

Axis = Literal["row", "col"]
MAX_ROW = 1_048_576
MAX_COL = 16_384
REF_ERROR = "#REF!"

_BRACKETS = r"\[(?:[^\[\]']|'.|\[(?:[^\[\]']|'.)*\])*\]"
_FORMULA_RE = re.compile(
    rf"""
    "(?:[^"]|"")*"                                      # string literal
  | (?P<prefix>(?:'(?:[^']|'')+'|(?:\[[^\[\]]+\])?[\w.]+(?::[\w.]+)?)!)?
    (?:
        (?P<c1>\$?[A-Za-z]{{1,3}})(?P<r1>\$?[0-9]+)
        (?::(?P<c2>\$?[A-Za-z]{{1,3}})(?P<r2>\$?[0-9]+))?
      | (?P<cc1>\$?[A-Za-z]{{1,3}}):(?P<cc2>\$?[A-Za-z]{{1,3}})
      | (?P<rr1>\$?[0-9]+):(?P<rr2>\$?[0-9]+)
    )(?![\w.(!\\?\[])
  | '(?:[^']|'')*'                                      # quoted sheet before a name
  | (?P<table>[\w.\\]+)(?P<columns>{_BRACKETS})         # structured reference
  | {_BRACKETS}
  | \#[A-Za-z/0]+[!?]?                                  # error literal
  | [\w.\\?]+                                           # function, name or number
    """,
    re.VERBOSE,
)
_INNER_COLUMN = re.compile(r"\[((?:[^\[\]']|'.)*)\]")


@dataclass(frozen=True)
class Shift:
    """An insertion (``amount > 0``) or deletion (``amount < 0``) at 1-based ``at``."""

    axis: Axis
    at: int
    amount: int

    @property
    def limit(self) -> int:
        """Last row or column number of a sheet."""
        return MAX_ROW if self.axis == "row" else MAX_COL

    @property
    def end(self) -> int:
        """Last deleted position (``at - 1`` for an insertion)."""
        return self.at - self.amount - 1 if self.amount < 0 else self.at - 1

    def position(self, pos: int) -> int | None:
        """New number of a row/column, or ``None`` when it no longer exists."""
        if pos < self.at:
            return pos
        if pos <= self.end:
            return None
        moved = pos + self.amount
        return moved if moved <= self.limit else None

    def span(self, lo: int, hi: int) -> tuple[int, int] | None:
        """New bounds of an inclusive span, or ``None`` when all of it is gone.

        A span grows when something is inserted inside it, shrinks when a part of it is
        deleted, and stays as it is when it covers the whole sheet.
        """
        if lo <= 1 and hi >= self.limit:
            return lo, hi
        if self.amount > 0:
            lo, hi = (p + self.amount if p >= self.at else p for p in (lo, hi))
            return (lo, min(hi, self.limit)) if lo <= self.limit else None
        if lo >= self.at and hi <= self.end:
            return None
        new_lo = lo if lo < self.at else max(self.at, lo + self.amount)
        new_hi = hi if hi < self.at else (hi + self.amount if hi > self.end else self.at - 1)
        return new_lo, new_hi

    def cell_range(self, ref: str) -> str | None:
        """New form of a plain ``A1`` or ``A1:B2`` reference, or ``None`` when deleted."""
        r = CellRange(ref)
        lo, hi = (r.min_row, r.max_row) if self.axis == "row" else (r.min_col, r.max_col)
        new = self.span(lo, hi)
        if new is None:
            return None
        if self.axis == "row":
            return str(CellRange(None, r.min_col, new[0], r.max_col, new[1]).coord)
        return str(CellRange(None, new[0], r.min_row, new[1], r.max_row).coord)

    def bounds(self, ref: str) -> tuple[int, int]:
        """Bounds of a plain reference along the shifted axis."""
        r = CellRange(ref)
        return (r.min_row, r.max_row) if self.axis == "row" else (r.min_col, r.max_col)

    def cuts(self, ref: str) -> bool:
        """Whether the edit changes only a part of ``ref`` (neither moves nor removes it)."""
        lo, hi = self.bounds(ref)
        if self.amount > 0:
            return lo < self.at <= hi
        return lo <= self.end and hi >= self.at and not (lo >= self.at and hi <= self.end)


# ---------------------------------------------------------------------------
# Formula text
# ---------------------------------------------------------------------------


def _prefix_title(prefix: str) -> str:
    name = prefix[:-1]
    return name[1:-1].replace("''", "'") if name.startswith("'") else name


def _shift_ends(shift: Shift, first: str, last: str, *, absolute_only: bool) -> list[str] | None:
    """Shift the two ends of a reference (``$5`` or ``$C``); ``None`` when deleted."""
    is_row = shift.axis == "row"
    ends = (first, last)
    if absolute_only and not all(e.startswith("$") for e in ends):
        return [first, last]
    numbers = [
        int(e.lstrip("$")) if is_row else column_index_from_string(e.lstrip("$").upper())
        for e in ends
    ]
    new = shift.span(min(numbers), max(numbers))
    if new is None:
        return None
    moved = new if numbers[0] <= numbers[1] else new[::-1]
    return [
        old
        if number == pos
        else ("$" if old.startswith("$") else "") + (str(pos) if is_row else get_column_letter(pos))
        for old, number, pos in zip(ends, numbers, moved, strict=True)
    ]


def _valid_reference(m: re.Match[str]) -> bool:
    """Whether the match lies on a sheet (``ZZZ1`` is a name, not a cell)."""
    cols = [m[g].lstrip("$") for g in ("c1", "c2", "cc1", "cc2") if m[g]]
    rows = [int(m[g].lstrip("$")) for g in ("r1", "r2", "rr1", "rr2") if m[g]]
    return all(len(c) < 3 or c.upper() <= "XFD" for c in cols) and all(
        1 <= r <= MAX_ROW for r in rows
    )


def shift_formula(
    text: str,
    shift: Shift,
    sheet: str,
    home: str | None,
    *,
    absolute_only: bool = False,
    removed_columns: dict[str, set[str] | None] | None = None,
) -> str:
    """Rewrite the references to ``sheet`` in formula text.

    ``home`` is the sheet that unqualified references belong to (``None`` when they have
    none, as in defined names). ``absolute_only`` leaves relative parts alone: in defined
    names they are offsets from the using cell. ``removed_columns`` maps lower-case table
    names to their deleted column names (``None``: the table itself is gone). References
    to other workbooks and to several sheets (``S1:S3!A1``) are never changed.
    """
    target = sheet.lower()
    unqualified = home is not None and home.lower() == target
    tables = removed_columns or {}

    def replace(m: re.Match[str]) -> str:
        whole = m[0]
        if m["table"] is not None:
            return REF_ERROR if _uses_removed(m["table"], m["columns"], tables) else whole
        if not (m["c1"] or m["cc1"] or m["rr1"]):
            return whole
        prefix = m["prefix"] or ""
        ours = _prefix_title(prefix).lower() == target if prefix else unqualified
        if not ours or not _valid_reference(m):
            return whole
        c1, r1 = m["c1"] or m["cc1"], m["r1"] or m["rr1"]
        c2, r2 = m["c2"] or m["cc2"], m["r2"] or m["rr2"]
        first, last = (r1, r2) if shift.axis == "row" else (c1, c2)
        if first is None:
            return whole  # whole columns are unaffected by rows and vice versa
        ends = _shift_ends(shift, first, last or first, absolute_only=absolute_only)
        if ends is None:
            return REF_ERROR
        if shift.axis == "row":
            r1, r2 = ends[0], ends[1] if last else None
        else:
            c1, c2 = ends[0], ends[1] if last else None
        second = f":{c2 or ''}{r2 or ''}" if last else ""
        return f"{prefix}{c1 or ''}{r1 or ''}{second}"

    return _FORMULA_RE.sub(replace, text)


def translate_formula(text: str, rows: int, cols: int) -> str:
    """Rewrite formula text copied ``rows`` down and ``cols`` to the right.

    Relative references move along, absolute parts (``$A$1``) stay, and a reference that
    would leave the sheet becomes ``#REF!``, as when copying in a spreadsheet application.
    """

    def move(end: str | None, delta: int, limit: int) -> str | None:
        """New form of one row or column part; ``None`` when off the sheet."""
        if not end or end.startswith("$"):
            return end or ""
        number = int(end) if end.isdigit() else column_index_from_string(end.upper())
        if not 1 <= number + delta <= limit:
            return None
        return str(number + delta) if end.isdigit() else get_column_letter(number + delta)

    def replace(m: re.Match[str]) -> str:
        if not (m["c1"] or m["cc1"] or m["rr1"]) or not _valid_reference(m):
            return m[0]
        c1, c2 = (move(c, cols, MAX_COL) for c in (m["c1"] or m["cc1"], m["c2"] or m["cc2"]))
        r1, r2 = (move(r, rows, MAX_ROW) for r in (m["r1"] or m["rr1"], m["r2"] or m["rr2"]))
        if c1 is None or c2 is None or r1 is None or r2 is None:
            return REF_ERROR
        second = f":{c2}{r2}" if c2 or r2 else ""
        return f"{m['prefix'] or ''}{c1}{r1}{second}"

    return text if rows == cols == 0 else _FORMULA_RE.sub(replace, text)


def _uses_removed(table: str, columns: str, removed: dict[str, set[str] | None]) -> bool:
    if table.lower() not in removed:
        return False
    names = removed[table.lower()]
    if names is None:
        return True
    inner = columns[1:-1]
    found = _INNER_COLUMN.findall(inner) if inner.lstrip().startswith("[") else [inner]
    return any(re.sub(r"'(.)", r"\1", f.lstrip("@")).lower() in names for f in found)


_PLAIN_TITLE = re.compile(r"[^\W\d][\w.]*")
_CELL_LIKE = re.compile(r"[A-Za-z]{1,3}\d+|[Rr]\d*[Cc]\d*|[Rr]|[Cc]")


def sheet_ref(title: str) -> str:
    """Return ``title`` as it is written before ``!`` in a formula, quoted when needed.

    Names that start with a digit, contain spaces or symbols, or look like a cell
    reference (``A1``, ``R1C1``) must be quoted; quotes inside the name are doubled.
    """
    if _PLAIN_TITLE.fullmatch(title) and not _CELL_LIKE.fullmatch(title):
        return title
    return "'" + title.replace("'", "''") + "'"


_SHEET_PREFIX_RE = re.compile(
    rf"""
    "(?:[^"]|"")*"                                      # string literal
  | '(?P<quoted>(?:[^']|'')+)'!
  | (?P<book>\[[^\[\]]+\])?(?P<first>[\w.]+)(?::(?P<last>[\w.]+))?!
  | [\w.\\]*{_BRACKETS}                                 # structured reference
  | \#[A-Za-z/0]+[!?]?                                  # error literal
  | [\w.\\?]+                                           # function, name or number
    """,
    re.VERBOSE,
)


def rename_formula(text: str, old: str, new: str, titles: Collection[str] = ()) -> str:
    """Replace the sheet name ``old`` by ``new`` in the references of formula text.

    ``titles`` are the sheet names of the workbook. They tell the sheet span in
    ``S1:S3!A1`` (either end may be renamed) from the range operator in ``A1:S3!B2``.
    String literals and references to other workbooks are left alone.
    """
    target = old.lower()
    known = {t.lower() for t in titles} | {target}

    def span(first: str, last: str) -> str:
        ends = [new if t.lower() == target else t for t in (first, last)]
        if all(sheet_ref(t) == t for t in ends):
            return ":".join(ends) + "!"
        return "'" + ":".join(ends).replace("'", "''") + "'!"

    def replace(m: re.Match[str]) -> str:
        if m["quoted"]:
            names = m["quoted"].replace("''", "'").split(":")
            if "[" in m["quoted"] or target not in (n.lower() for n in names):
                return m[0]
            return f"{sheet_ref(new)}!" if len(names) == 1 else span(names[0], names[-1])
        first, last = m["first"], m["last"]
        if not first or m["book"] or target not in (first.lower(), (last or "").lower()):
            return m[0]
        if last is None:
            return f"{sheet_ref(new)}!"
        if first.lower() in known and not _CELL_LIKE.fullmatch(first):
            return span(first, last)
        return f"{first}:{sheet_ref(new)}!" if last.lower() == target else m[0]

    return _SHEET_PREFIX_RE.sub(replace, text)


# Like _SHEET_PREFIX_RE, but with what follows the sheet name: a cell, a range, a name or
# an error. Function calls (``Macros!Run(1)``) have no target and are left alone.
_SHEET_TARGET_RE = re.compile(
    rf"""
    "(?:[^"]|"")*"                                      # string literal
  | (?:
        '(?P<quoted>(?:[^']|'')+)'
      | (?P<book>\[[^\[\]]+\])?(?P<first>[\w.]+)(?::(?P<last>[\w.]+))?
    )!
    (?P<target>
        \#[A-Za-z/0]+[!?]?
      | \$?[A-Za-z]{{1,3}}\$?[0-9]+:\$?[A-Za-z]{{1,3}}\$?[0-9]+(?![\w.(!\\?\[])
      | \$?[A-Za-z]{{1,3}}:\$?[A-Za-z]{{1,3}}(?![\w.(!\\?\[])
      | \$?[0-9]+:\$?[0-9]+(?![\w.(!\\?\[])
      | [$\w.\\?]++(?:{_BRACKETS})?(?!\()
    )?
  | (?P<table>[\w.\\]+){_BRACKETS}                      # structured reference
  | {_BRACKETS}
  | \#[A-Za-z/0]+[!?]?                                  # error literal
  | (?P<name>[\w.\\?]++)(?!\()                         # name, number or table
  | [\w.\\?]+                                           # function
    """,
    re.VERBOSE,
)
_REF_ERROR_RANGE = re.compile(rf'"(?:[^"]|"")*"|{REF_ERROR}(?::{REF_ERROR})+')


def delete_formula(
    text: str, sheet: str, titles: Sequence[str] = (), tables: Collection[str] = ()
) -> str:
    """Replace the references to the deleted ``sheet`` in formula text by ``#REF!``.

    ``titles`` are the sheet names in tab order, still with ``sheet``: a span such as
    ``S1:S3!A1`` that starts or ends at the deleted sheet shrinks to its neighbour.
    ``tables`` are the lower-case names of the tables that were on the sheet. String
    literals and references to other workbooks are left alone.
    """
    target = sheet.lower()
    order = [t.lower() for t in titles]

    def span(first: str, last: str) -> str | None:
        """New prefix of a sheet span, or ``None`` when no sheet of it is left."""
        names = [first.lower(), last.lower()]
        if names[0] == names[1] or any(n not in order for n in names):
            return None
        ends = [order.index(n) for n in names]
        step = 1 if ends[0] < ends[1] else -1
        ends = [ends[0] + step, ends[1]] if names[0] == target else [ends[0], ends[1] - step]
        new = [titles[i] for i in ends]
        if new[0] == new[1]:
            return f"{sheet_ref(new[0])}!"
        if all(sheet_ref(t) == t for t in new):
            return ":".join(new) + "!"
        return "'" + ":".join(new).replace("'", "''") + "'!"

    def replace(m: re.Match[str]) -> str:
        if (m["table"] or m["name"] or "").lower() in tables:
            return REF_ERROR
        rest = m["target"]
        if rest is None or m["book"]:
            return m[0]
        if m["quoted"]:
            names = m["quoted"].replace("''", "'").split(":")
            if "[" in m["quoted"]:
                return m[0]
        else:
            names = [m["first"], m["last"]] if m["last"] else [m["first"]]
        if target not in (n.lower() for n in names):
            return m[0]
        if len(names) == 1:
            return REF_ERROR
        first, last = names[0], names[-1]
        if not m["quoted"] and (first.lower() not in order or _CELL_LIKE.fullmatch(first)):
            # The range operator, as in ``A1:Data!B2``.
            return f"{first}:{REF_ERROR}" if last.lower() == target else m[0]
        prefix = span(first, last)
        return REF_ERROR if prefix is None else prefix + rest

    new = _SHEET_TARGET_RE.sub(replace, text)
    return _REF_ERROR_RANGE.sub(lambda m: m[0] if m[0][0] == '"' else REF_ERROR, new)


# ---------------------------------------------------------------------------
# Whole-sheet operation
# ---------------------------------------------------------------------------


def shift_cells(ws: Worksheet, axis: Axis, at: int, amount: int) -> None:
    """Insert (``amount > 0``) or delete (``amount < 0``) rows or columns at ``at``.

    Raises:
        ValueError: if the edit would damage content (see the module docstring).
    """
    shift = Shift(axis, at, amount)
    wb: Any = ws.parent
    _check(ws, shift)
    removed, added = _shift_tables(ws, shift)
    _shift_auto_filter(ws, shift)
    merges = [str(r.coord) for r in ws.merged_cells.ranges]
    ws.merged_cells.ranges = set()
    _move_cells(ws, shift)
    _restore_merges(ws, shift, merges)
    if axis == "row":
        _shift_row_dimensions(ws, shift)
    else:
        _shift_column_dimensions(ws, shift)
    _shift_freeze(ws, shift)
    _shift_print(ws, shift)
    _shift_drawings(ws, shift)
    _shift_pivots(wb, ws, shift)
    _shift_scenarios(ws, shift)

    def rewrite(text: str, home: str | None, absolute_only: bool = False) -> str:
        return shift_formula(
            text, shift, ws.title, home, absolute_only=absolute_only, removed_columns=removed
        )

    _rewrite_workbook(wb, rewrite, ws, shift)
    _rewrite_links(wb, lambda location: rewrite(location, None))
    _write_new_headers(ws, added)


def rename_references(wb: Any, old: str, new: str) -> None:
    """Point everything that refers to sheet ``old`` at ``new`` (the sheet's new title)."""
    titles = [*wb.sheetnames, old]

    def rewrite(text: str, home: str | None, absolute_only: bool = False) -> str:
        return rename_formula(text, old, new, titles)

    def rename_link(location: str) -> str:
        title, mark, target = location.rpartition("!")
        if mark and title.lower() == old.lower():  # links may omit the quotes of a name
            return f"{sheet_ref(new)}!{target}"
        if _UNQUOTED_LINK.fullmatch(title):
            return location
        return rename_formula(location, old, new, titles)

    _rewrite_workbook(wb, rewrite)
    _rewrite_links(wb, rename_link)
    for sheet in wb.worksheets:
        for pivot in sheet._pivots:
            for source in _pivot_sources(pivot.cache.cacheSource):
                if (source.sheet or "").lower() == old.lower():
                    source.sheet = new
    for sheet in [*wb.worksheets, *wb.chartsheets]:
        for chart in sheet._charts:
            if _pivot_chart_sheet(chart) == old.lower():
                m = _PIVOT_CHART_SOURCE.fullmatch(chart.pivotSource.name)
                assert m is not None
                name = new.replace("'", "''") if m["quote"] else new
                chart.pivotSource.name = f"{m['book']}{m['quote']}{name}{m['quote']}!{m['pivot']}"


def delete_references(wb: Any, ws: Any, titles: Sequence[str]) -> None:
    """Turn everything that refers to the deleted sheet ``ws`` into ``#REF!``.

    ``ws`` is no longer in the workbook; ``titles`` are the worksheet names in tab order
    from before the deletion. Pivot tables on other sheets keep their cached data but lose
    their source, and charts of a deleted pivot table become ordinary charts.
    """
    old = ws.title.lower()
    tables = {table.displayName.lower() for table in ws.tables.values()}

    def rewrite(text: str, home: str | None, absolute_only: bool = False) -> str:
        return delete_formula(text, ws.title, titles, tables)

    def delete_link(location: str) -> str:
        title, mark, _ = location.rpartition("!")
        if mark and title.lower() == old:  # links may omit the quotes of a name
            return REF_ERROR
        return location if _UNQUOTED_LINK.fullmatch(title) else rewrite(location, None)

    _rewrite_workbook(wb, rewrite)
    _rewrite_links(wb, delete_link)
    for sheet in wb.worksheets:
        for pivot in sheet._pivots:
            for source in _pivot_sources(pivot.cache.cacheSource):
                if (source.sheet or "").lower() == old:
                    source.sheet = REF_ERROR
                elif not source.sheet and (source.name or "").lower() in tables:
                    source.name = REF_ERROR
    for sheet in [*wb.worksheets, *wb.chartsheets]:
        for chart in sheet._charts:
            if _pivot_chart_sheet(chart) == old:
                chart.pivotSource = None
                chart.pivotFormats = ()


# A link to a sheet whose name should have been quoted, such as ``My Data!A1``.
_UNQUOTED_LINK = re.compile(r"[^',!]*\s[^',!]*")
# ``[Book.xlsx]Sheet!PivotTable1``: the pivot table that a pivot chart shows.
_PIVOT_CHART_SOURCE = re.compile(
    r"(?P<book>(?:\[[^\]]*\])?)(?P<quote>'?)(?P<title>.+)(?P=quote)!(?P<pivot>[^!]*)"
)


def _pivot_chart_sheet(chart: Any) -> str | None:
    """Lower-case name of the sheet with the pivot table that ``chart`` shows, if any."""
    source = chart.pivotSource
    m = _PIVOT_CHART_SOURCE.fullmatch(source.name) if source is not None else None
    return m["title"].replace("''", "'").lower() if m else None


def _pivot_sources(cache_source: Any) -> list[Any]:
    """The worksheet ranges or names that a pivot cache was read from."""
    sources = [cache_source.worksheetSource]
    if cache_source.consolidation is not None:
        sources += cache_source.consolidation.rangeSets or ()
    return [source for source in sources if source is not None]


def _check(ws: Any, shift: Shift) -> None:
    """Refuse edits that cannot be carried out without damage, before changing anything."""
    what = "rows" if shift.axis == "row" else "columns"
    for (row, col), cell in ws._cells.items():
        value = cell.value
        if value is None:
            continue
        pos = row if shift.axis == "row" else col
        if shift.amount > 0 and pos >= shift.at and pos + shift.amount > shift.limit:
            raise ValueError(f"Inserting {what} would push {cell.coordinate} off the sheet")
        if isinstance(value, ArrayFormula | DataTableFormula) and shift.cuts(value.ref):
            raise ValueError(f"Cannot change part of the array formula {value.ref}")
    for pivot in ws._pivots:
        if shift.cuts(pivot.location.ref):
            raise ValueError(f"Cannot change part of the pivot table {pivot.location.ref}")
    if shift.axis == "row" and shift.amount < 0:
        for table in ws.tables.values():
            _check_table_rows(table, shift)


def _check_table_rows(table: Table, shift: Shift) -> None:
    lo, hi = shift.bounds(table.ref)
    if shift.span(lo, hi) is None:
        return
    header, totals = _table_edges(table)
    if header and shift.at <= lo <= shift.end:
        raise ValueError(f"Cannot delete the header row of table {table.displayName!r}")
    first, last = lo + header, hi - totals
    if shift.at <= first and last <= shift.end:
        raise ValueError(f"Cannot delete every data row of table {table.displayName!r}")


def _table_edges(table: Table) -> tuple[int, int]:
    header = 1 if table.headerRowCount is None else int(table.headerRowCount)
    return header, int(table.totalsRowCount or 0)


def _move_cells(ws: Any, shift: Shift) -> None:
    moved: dict[tuple[int, int], Any] = {}
    for (row, col), cell in ws._cells.items():
        pos = shift.position(row if shift.axis == "row" else col)
        if pos is None:
            continue
        if shift.axis == "row":
            row = pos
        else:
            col = pos
        cell.row, cell.column = row, col
        if cell.hyperlink is not None:
            cell.hyperlink.ref = cell.coordinate
        moved[row, col] = cell
    ws._cells = moved
    ws._current_row = max((row for row, _ in moved), default=0)


def _restore_merges(ws: Any, shift: Shift, merges: list[str]) -> None:
    for ref in merges:
        new = shift.cell_range(ref)
        if new is None:
            continue
        r = CellRange(new)
        key = (r.min_row, r.min_col)
        old = ws._cells.get(key)
        if isinstance(old, MergedCell):
            # The former top-left cell was deleted; its successor must accept values.
            cell: Any = Cell(ws, row=key[0], column=key[1])
            cell._style = copy(ws._cells[key]._style)
            ws._cells[key] = cell
        if ":" in new:
            ws.merge_cells(new)


def _shift_row_dimensions(ws: Worksheet, shift: Shift) -> None:
    dims = ws.row_dimensions
    old = list(dims.items())
    dims.clear()
    for key, dim in old:
        pos = shift.position(key)
        if pos is not None:
            dim.index = pos
            dims[pos] = dim


def _shift_column_dimensions(ws: Worksheet, shift: Shift) -> None:
    """Move column widths; a hidden span is split so that inserted columns are visible."""
    dims = ws.column_dimensions
    old = list(dims.items())
    dims.clear()
    for key, dim in old:
        lo = dim.min or column_index_from_string(key)
        hi = dim.max or lo
        parts = [(lo, hi)]
        if shift.amount > 0 and dim.hidden and lo < shift.at <= hi:
            parts = [(lo, shift.at - 1), (shift.at, hi)]
        for part in parts:
            new = shift.span(*part)
            if new is None:
                continue
            moved = copy(dim)
            moved.min, moved.max = new
            moved.index = get_column_letter(new[0])
            dims[moved.index] = moved


def _shift_freeze(ws: Worksheet, shift: Shift) -> None:
    """Keep the same rows/columns frozen (inserting among them freezes the new ones too)."""
    rows, cols = frozen_counts(ws)
    count = rows if shift.axis == "row" else cols
    if count < shift.at:
        return
    # The count is the last frozen row/column, so it moves like the end of a span.
    span = shift.span(1, count)
    new = min(span[1], shift.limit - 1) if span else 0
    rows, cols = (new, cols) if shift.axis == "row" else (rows, new)
    ws.sheet_view.selection = [Selection(activeCell="A1", sqref="A1")]
    freeze_panes(ws, f"{get_column_letter(cols + 1)}{rows + 1}")


def _shift_print(ws: Any, shift: Shift) -> None:
    area = [new for r in ws._print_area.ranges if (new := shift.cell_range(r.coord))]
    ws.print_area = area or None
    if shift.axis == "row" and ws._print_rows:
        rows = shift.span(int(ws._print_rows.min_row), int(ws._print_rows.max_row))
        ws._print_rows = RowRange(f"{rows[0]}:{rows[1]}") if rows else None
    if shift.axis == "col" and ws._print_cols:
        ends = (ws._print_cols.min_col, ws._print_cols.max_col)
        lo, hi = (column_index_from_string(c) for c in ends)
        cols = shift.span(lo, hi)
        letters = ":".join(get_column_letter(c) for c in cols or ())
        ws._print_cols = ColRange(letters) if letters else None
    breaks = ws.row_breaks if shift.axis == "row" else ws.col_breaks
    kept: dict[int, Any] = {}
    for brk in breaks.brk:
        # A break is stored as the row/column before it; follow the one that starts the page.
        start = shift.position((brk.id or 0) + 1) or (shift.at if shift.amount < 0 else None)
        if start is not None and start > 1:
            brk.id = start - 1
            kept.setdefault(brk.id, brk)
    breaks.brk = list(kept.values())


def _shift_drawings(ws: Any, shift: Shift) -> None:
    for drawing in [*ws._charts, *ws._images]:
        anchor = drawing.anchor
        if isinstance(anchor, str):
            lo = shift.bounds(anchor)[0]
            pos = shift.position(lo) or min(shift.at, shift.limit)
            cell = CellRange(anchor)
            row, col = (pos, cell.min_col) if shift.axis == "row" else (cell.min_row, pos)
            drawing.anchor = f"{get_column_letter(col)}{row}"
        elif isinstance(anchor, OneCellAnchor):
            _shift_marker(anchor._from, shift)
        elif isinstance(anchor, TwoCellAnchor) and anchor.editAs != "absolute":
            before = getattr(anchor._from, shift.axis)
            _shift_marker(anchor._from, shift)
            if anchor.editAs == "oneCell":  # moves with its cell but keeps its size
                moved = getattr(anchor._from, shift.axis) - before
                setattr(anchor.to, shift.axis, getattr(anchor.to, shift.axis) + moved)
            else:
                _shift_marker(anchor.to, shift)


def _shift_marker(marker: Any, shift: Shift) -> None:
    """Move a drawing corner (0-based row/column plus an offset into it)."""
    pos = shift.position(getattr(marker, shift.axis) + 1)
    if pos is None:
        pos = min(shift.at, shift.limit)
        setattr(marker, f"{shift.axis}Off", 0)
    setattr(marker, shift.axis, pos - 1)


def _shift_pivots(wb: Any, ws: Any, shift: Shift) -> None:
    kept = []
    for pivot in ws._pivots:
        new = shift.cell_range(pivot.location.ref)
        if new is not None:
            pivot.location.ref = new
            kept.append(pivot)
    seen: set[int] = set()
    for sheet in wb.worksheets:
        for pivot in sheet._pivots:
            source = getattr(pivot.cache.cacheSource, "worksheetSource", None)
            if source is None or id(source) in seen:
                continue
            seen.add(id(source))
            if source.ref and (source.sheet or "").lower() == ws.title.lower():
                source.ref = shift.cell_range(source.ref) or source.ref
    ws._pivots = kept


def _shift_scenarios(ws: Worksheet, shift: Shift) -> None:
    for scenario in ws.scenarios.scenario or ():
        kept = []
        for cell in scenario.inputCells or ():
            new = shift.cell_range(cell.r)
            if new is not None:
                cell.r = new
                kept.append(cell)
        scenario.inputCells = kept


# -- filters and tables -------------------------------------------------------


def _shift_filter(auto_filter: Any, shift: Shift, new_ref: str) -> bool:
    """Update a filter's range and columns; return whether an active criterion was lost."""
    old_min = CellRange(auto_filter.ref).min_col
    new_min = CellRange(new_ref).min_col
    lost = False
    if shift.axis == "col":
        kept = []
        for column in auto_filter.filterColumn or ():
            pos = shift.position(old_min + int(column.colId))
            if pos is None:
                lost = True
                continue
            column.colId = pos - new_min
            kept.append(column)
        auto_filter.filterColumn = kept
    auto_filter.ref = new_ref
    if auto_filter.sortState is not None:
        auto_filter.sortState = _shift_sort(auto_filter.sortState, shift)
    return lost


def _shift_sort(state: Any, shift: Shift) -> Any:
    """Shift a remembered sort; ``None`` when one of its ranges is gone."""
    ref = shift.cell_range(state.ref)
    conditions = [shift.cell_range(c.ref) for c in state.sortCondition or ()]
    if ref is None or None in conditions:
        return None
    state.ref = ref
    for condition, new in zip(state.sortCondition or (), conditions, strict=True):
        condition.ref = new
    return state


def _show_rows(ws: Worksheet, ref: str) -> None:
    r = CellRange(ref)
    for row, dim in list(ws.row_dimensions.items()):
        if r.min_row < row <= r.max_row:
            dim.hidden = False


def _shift_auto_filter(ws: Worksheet, shift: Shift) -> None:
    ref = ws.auto_filter.ref
    if not ref:
        return
    new = shift.cell_range(ref)
    header_gone = shift.axis == "row" and shift.position(CellRange(ref).min_row) is None
    if new is None or header_gone:
        clear_auto_filter(ws)
        ws.auto_filter.sortState = None
    elif _shift_filter(ws.auto_filter, shift, new):
        # The rows were hidden by a criterion that no longer exists: show them again.
        ws.auto_filter.filterColumn = []
        _show_rows(ws, ref)


def _shift_tables(
    ws: Worksheet, shift: Shift
) -> tuple[dict[str, set[str] | None], list[tuple[Table, set[int]]]]:
    """Shift tables; return the deleted column names and the added column ids of each."""
    removed: dict[str, set[str] | None] = {}
    added: list[tuple[Table, set[int]]] = []
    for table in list(ws.tables.values()):
        lo, hi = shift.bounds(table.ref)
        old_ref = table.ref
        new = shift.cell_range(old_ref)
        if new is None:
            del ws.tables[table.name]
            removed[table.displayName.lower()] = None
            continue
        if shift.axis == "row":
            totals = _table_edges(table)[1]
            if totals and shift.position(hi) is None:
                table.totalsRowCount = None
        else:
            gone, ids = _shift_table_columns(table, shift, lo, hi)
            added.append((table, ids))
            if gone:
                removed[table.displayName.lower()] = gone
        table.ref = new
        if table.sortState is not None:
            table.sortState = _shift_sort(table.sortState, shift)
        if table.autoFilter is not None and table.autoFilter.ref:
            r = CellRange(new)
            bottom = r.max_row - _table_edges(table)[1]
            ref = CellRange(None, r.min_col, r.min_row, r.max_col, bottom).coord
            if _shift_filter(table.autoFilter, shift, ref):
                table.autoFilter.filterColumn = []
                _show_rows(ws, old_ref)
    return removed, added


def _shift_table_columns(table: Table, shift: Shift, lo: int, hi: int) -> tuple[set[str], set[int]]:
    """Add or drop table columns; return dropped lower-case names and added ids."""
    columns = list(table.tableColumns)
    if len(columns) != hi - lo + 1:
        return set(), set()  # not initialised yet: openpyxl derives the columns when saving
    if shift.amount < 0:
        kept = [c for i, c in enumerate(columns) if shift.position(lo + i) is not None]
        table.tableColumns = kept
        names = {c.name.lower() for c in kept}
        return {c.name.lower() for c in columns} - names, set()
    if lo < shift.at <= hi:
        taken = {c.name.lower() for c in columns}
        next_id = max(c.id for c in columns) + 1
        new: list[TableColumn] = []
        number = 1
        while len(new) < shift.amount:
            name = f"Column{number}"
            number += 1
            if name.lower() not in taken:
                new.append(TableColumn(id=next_id + len(new), name=name))
        index = shift.at - lo
        table.tableColumns = columns[:index] + new + columns[index:]
        return set(), {c.id for c in new}
    return set(), set()


def _write_new_headers(ws: Worksheet, added: list[tuple[Table, set[int]]]) -> None:
    """Write header cells for inserted table columns (they must match the column names)."""
    for table, ids in added:
        r = CellRange(table.ref)
        for i, column in enumerate(table.tableColumns):
            if column.id in ids and _table_edges(table)[0]:
                ws.cell(row=r.min_row, column=r.min_col + i).value = column.name


# -- formula text everywhere ---------------------------------------------------

_Rewrite = Callable[..., str]


def _rewrite_workbook(
    wb: Any, rewrite: _Rewrite, ws: Worksheet | None = None, shift: Shift | None = None
) -> None:
    """Apply ``rewrite`` to all formula text; ``shift`` also moves the ranges stored on ``ws``."""
    for sheet in wb.worksheets:
        own = shift if sheet is ws else None
        _rewrite_cells(sheet, own, rewrite)
        _rewrite_conditional_formats(sheet, own, rewrite)
        _rewrite_validations(sheet, own, rewrite)
    _rewrite_shared(wb, rewrite)


def _rewrite_shared(
    wb: Any, rewrite: _Rewrite, special: Mapping[int, _Rewrite] = MappingProxyType({})
) -> None:
    """Apply ``rewrite`` to the formulas of tables, defined names and charts.

    ``special`` holds other rewriters for some tables, by ``id()``.
    """
    for sheet in wb.worksheets:
        for table in sheet.tables.values():
            change = special.get(id(table), rewrite)
            for column in table.tableColumns:
                for formula in (column.calculatedColumnFormula, column.totalsRowFormula):
                    if formula is not None and formula.attr_text:
                        formula.attr_text = change(formula.attr_text, sheet.title)
    for names in [wb.defined_names, *(s.defined_names for s in wb.worksheets)]:
        for defined in names.values():
            if defined.attr_text:
                defined.attr_text = rewrite(defined.attr_text, None, absolute_only=True)
    for any_sheet in [*wb.worksheets, *wb.chartsheets]:
        for chart in any_sheet._charts:
            for ref in _chart_references(chart):
                if ref.f:
                    ref.f = rewrite(ref.f, None)


def _rewrite_links(wb: Any, rewrite: Callable[[str], str]) -> None:
    """Apply ``rewrite`` to the locations of links into the workbook."""
    for sheet in wb.worksheets:
        for cell in sheet._cells.values():
            link = cell.hyperlink
            if link is None:
                continue
            if link.location:
                mark = "#" if link.location.startswith("#") else ""
                link.location = mark + rewrite(link.location.removeprefix("#"))
            if link.target and link.target.startswith("#"):
                location = rewrite(link.target[1:])
                if location == REF_ERROR:  # "##REF!" is not a valid relationship target
                    link.location, link.target, link.id = location, None, None
                else:
                    link.target = "#" + location


def _rewrite_cells(sheet: Worksheet, shift: Shift | None, rewrite: _Rewrite) -> None:
    for cell in sheet._cells.values():
        value = cell.value
        if shift and isinstance(value, ArrayFormula | DataTableFormula):
            value.ref = shift.cell_range(value.ref) or value.ref
            for name in ("r1", "r2") if isinstance(value, DataTableFormula) else ():
                if getattr(value, name):
                    setattr(value, name, shift.cell_range(getattr(value, name)) or REF_ERROR)
        _rewrite_cell(cell, rewrite, sheet.title)


def _rewrite_cell(cell: Any, rewrite: _Rewrite, home: str) -> None:
    """Apply ``rewrite`` to the formula of a cell, if it has one."""
    value = cell.value
    if isinstance(value, ArrayFormula):
        value.text = rewrite(value.text or "", home)
    elif cell.data_type == "f" and isinstance(value, str):
        new = rewrite(value, home)
        if new != value:
            cell.value = new


def _anchored(
    old: MultiCellRange, new: MultiCellRange, shift: Shift, title: str, rewrite: _Rewrite
) -> Callable[[str], str]:
    """Rewriter for formulas stored relative to the top-left cell of a range list.

    When that cell is deleted the formula is first re-expressed for the first surviving
    row/column, so that a rule on ``B5:B9`` using ``A5`` survives the removal of row 5.
    """

    def corner(ranges: MultiCellRange) -> tuple[int, int]:
        return min(r.min_row for r in ranges.ranges), min(r.min_col for r in ranges.ranges)

    axis = 0 if shift.axis == "row" else 1
    origin, final = corner(old), corner(new)
    survivor = list(origin)
    if shift.at <= origin[axis] <= shift.end:
        survivor[axis] = shift.end + 1
    moved = list(survivor)
    moved[axis] = shift.position(survivor[axis]) or final[axis]

    def apply(text: str) -> str:
        text = _translate(text, origin, (survivor[0], survivor[1]))
        return _translate(rewrite(text, title), (moved[0], moved[1]), final)

    return apply


def _translate(text: str, origin: tuple[int, int], dest: tuple[int, int]) -> str:
    if origin == dest:
        return text
    start, end = (f"{get_column_letter(c)}{r}" for r, c in (origin, dest))
    try:
        return str(Translator(f"={text}", start).translate_formula(end))[1:]
    except (TokenizerError, TranslatorError):
        return text


def _shift_ranges(ranges: MultiCellRange, shift: Shift) -> MultiCellRange:
    moved = (shift.cell_range(r.coord) for r in ranges.sorted())
    return MultiCellRange([CellRange(ref) for ref in moved if ref])


def _rewrite_rule(rule: Any, apply: Callable[[str], str]) -> None:
    """Apply ``apply`` to the formulas of a conditional formatting rule."""
    rule.formula = [apply(str(f)) for f in rule.formula or ()]
    for scale in (rule.colorScale, rule.dataBar, rule.iconSet):
        for point in scale.cfvo if scale is not None else ():
            if isinstance(point.val, str):
                value = apply(point.val)
                if REF_ERROR in value:
                    point.type = "formula"  # other types only accept a reference
                point.val = value


def _rewrite_conditional_formats(sheet: Any, shift: Shift | None, rewrite: _Rewrite) -> None:
    formats = sheet.conditional_formatting
    old = list(formats._cf_rules.items())
    formats._cf_rules.clear()
    for cf, rules in old:
        sqref = _shift_ranges(cf.sqref, shift) if shift else cf.sqref
        if not sqref.ranges:
            continue
        apply = (
            _anchored(cf.sqref, sqref, shift, sheet.title, rewrite)
            if shift
            else lambda text: rewrite(text, sheet.title)
        )
        for rule in rules:
            _rewrite_rule(rule, apply)
        moved = ConditionalFormatting(sqref, pivot=cf.pivot, cfRule=rules)
        formats._cf_rules.setdefault(moved, []).extend(rules)


def _rewrite_validations(sheet: Worksheet, shift: Shift | None, rewrite: _Rewrite) -> None:
    kept = []
    for dv in sheet.data_validations.dataValidation:
        sqref = _shift_ranges(dv.sqref, shift) if shift else dv.sqref
        if not sqref.ranges:
            continue
        apply = (
            _anchored(dv.sqref, sqref, shift, sheet.title, rewrite)
            if shift
            else lambda text: rewrite(text, sheet.title)
        )
        for name in ("formula1", "formula2"):
            if getattr(dv, name):
                setattr(dv, name, apply(str(getattr(dv, name))))
        dv.sqref = sqref
        kept.append(dv)
    sheet.data_validations.dataValidation = kept


def _chart_references(chart: Any) -> Iterator[Any]:
    """Every cell reference of a chart: series, categories, titles, error bars, labels."""
    seen: set[int] = set()
    stack: list[Any] = [chart]
    while stack:
        item = stack.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, NumRef | StrRef | MultiLevelStrRef):
            yield item
        elif isinstance(item, Serialisable):
            stack.extend(_children(vars(item).values()))
        elif isinstance(item, list | tuple):
            stack.extend(_children(item))


def _children(values: Iterable[Any]) -> Iterator[Any]:
    return (v for v in values if isinstance(v, Serialisable | list | tuple))
