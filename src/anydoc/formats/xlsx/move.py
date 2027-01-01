"""Move cells within a workbook, as cutting and pasting in a spreadsheet application (T113g).

:func:`move_cells` carries over values, formatting, comments, links, merged ranges, tables,
pivot tables, conditional formats and data validations, and everything in the workbook that
points at the moved cells follows them, also to another sheet. In contrast to copying, the
references inside moved formulas keep pointing at the same cells. References to cells that
are overwritten become ``#REF!``.

A reference that only partly overlaps the moved or overwritten cells stays as it is, except
that a range grows when one of its edges is moved further outwards.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from typing import Any, NamedTuple

from openpyxl.formatting.formatting import ConditionalFormatting
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.worksheet.cell_range import CellRange, MultiCellRange
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.worksheet.merge import MergedCellRange
from openpyxl.worksheet.worksheet import Worksheet

from anydoc.formats.xlsx.data import clear_auto_filter
from anydoc.formats.xlsx.structure import (
    _FORMULA_RE,
    _PIVOT_CHART_SOURCE,
    MAX_COL,
    MAX_ROW,
    REF_ERROR,
    _pivot_sources,
    _prefix_title,
    _rewrite_cell,
    _rewrite_links,
    _rewrite_rule,
    _rewrite_shared,
    _show_rows,
    _table_edges,
    _valid_reference,
    sheet_ref,
    translate_formula,
)


class Rect(NamedTuple):
    """A rectangle of cells, 1-based and inclusive."""

    left: int
    top: int
    right: int
    bottom: int

    @classmethod
    def parse(cls, ref: str) -> Rect:
        """The rectangle of ``A1``, ``A1:B2``, whole columns ``A:B`` or whole rows ``1:2``."""
        ends = ref.replace("$", "").upper().split(":")
        if all(e.isalpha() for e in ends):
            cols = sorted(column_index_from_string(e) for e in ends)
            return cls(cols[0], 1, cols[-1], MAX_ROW)
        if all(e.isdigit() for e in ends):
            rows = sorted(int(e) for e in ends)
            return cls(1, rows[0], MAX_COL, rows[-1])
        return cls(*CellRange(ref).bounds)

    @property
    def coord(self) -> str:
        """The rectangle as ``A1`` or ``A1:B2``."""
        return str(CellRange(None, *self).coord)

    def covers(self, other: Rect) -> bool:
        """Whether ``other`` lies completely inside."""
        return (
            self.left <= other.left
            and self.top <= other.top
            and self.right >= other.right
            and self.bottom >= other.bottom
        )

    def common(self, other: Rect) -> Rect | None:
        """The cells in both rectangles, if any."""
        both = Rect(
            max(self.left, other.left),
            max(self.top, other.top),
            min(self.right, other.right),
            min(self.bottom, other.bottom),
        )
        return both if both.left <= both.right and both.top <= both.bottom else None

    def without(self, other: Rect) -> list[Rect]:
        """The cells outside ``other``, as up to four rectangles."""
        cut = self.common(other)
        if cut is None:
            return [self]
        parts = [
            Rect(self.left, self.top, self.right, cut.top - 1),
            Rect(self.left, cut.top, cut.left - 1, cut.bottom),
            Rect(cut.right + 1, cut.top, self.right, cut.bottom),
            Rect(self.left, cut.bottom + 1, self.right, self.bottom),
        ]
        return [p for p in parts if p.left <= p.right and p.top <= p.bottom]

    def moved(self, rows: int, cols: int) -> Rect:
        """The rectangle ``rows`` further down and ``cols`` further right."""
        return Rect(self.left + cols, self.top + rows, self.right + cols, self.bottom + rows)


@dataclass(frozen=True)
class Move:
    """Cells ``area`` of sheet ``source`` go to sheet ``dest``, ``rows`` down and ``cols`` right."""

    source: str
    area: Rect
    dest: str
    rows: int
    cols: int

    @property
    def same_sheet(self) -> bool:
        """Whether the cells stay on their sheet."""
        return self.source == self.dest

    @property
    def target(self) -> Rect:
        """Where the cells go."""
        return self.area.moved(self.rows, self.cols)

    def locate(self, sheet: str, rect: Rect, swept: Rect | None = None) -> tuple[str, Rect] | None:
        """New sheet and position of a reference, or ``None`` when its cells are overwritten.

        ``swept`` is everything that a relative reference covers when it is used by several
        cells (by default ``rect``); it follows the move only as a whole.
        """
        swept = swept or rect
        on_source = sheet.lower() == self.source.lower()
        if on_source and self.area.covers(swept):
            return self.dest, rect.moved(self.rows, self.cols)
        if sheet.lower() == self.dest.lower() and self.target.covers(swept):
            if not (on_source and self.area.common(swept)):
                return None
        elif on_source and self.same_sheet and swept == rect:
            return sheet, self._grown(rect)
        return sheet, rect

    def _grown(self, rect: Rect) -> Rect:
        """``rect`` when one of its edges is moved outwards in line with it, else unchanged."""
        left, top, right, bottom = rect
        area = self.area
        if not self.cols and area.left <= left and right <= area.right:
            if self.rows > 0 and top < area.top <= bottom <= area.bottom:
                bottom += self.rows
            elif self.rows < 0 and area.top <= top <= area.bottom < bottom:
                top += self.rows
        elif not self.rows and area.top <= top and bottom <= area.bottom:
            if self.cols > 0 and left < area.left <= right <= area.right:
                right += self.cols
            elif self.cols < 0 and area.left <= left <= area.right < right:
                left += self.cols
        return Rect(left, top, right, bottom)


def _numbers(ends: Sequence[str | None], full: int) -> tuple[list[int], int, int]:
    """Numbers of the row or column parts of a reference, and its lowest and highest one."""
    numbers = [
        int(e) if e.isdigit() else column_index_from_string(e.upper())
        for e in (end.lstrip("$") for end in ends if end)
    ]
    return (numbers, min(numbers), max(numbers)) if numbers else (numbers, 1, full)


def _reach(ends: Sequence[str | None], numbers: list[int], high: int, by: int) -> int:
    """Highest row/column that a reference covers when it is used up to ``by`` cells further on."""
    given = [e for e in ends if e]
    reach = [n + by for e, n in zip(given, numbers, strict=True) if not e.startswith("$")]
    return max([high, *reach])


def _written(
    ends: Sequence[str | None], numbers: list[int], low: int, new: tuple[int, int]
) -> list[str]:
    """The row or column parts of a reference after its lowest and highest number changed."""
    out = []
    left = iter(numbers)
    for end in ends:
        if not end:
            out.append("")
            continue
        number = next(left)
        pos = new[0] if number == low else new[1]
        if pos == number:
            out.append(end)
        else:
            text = str(pos) if end.lstrip("$").isdigit() else get_column_letter(pos)
            out.append(("$" if end.startswith("$") else "") + text)
    return out


def move_formula(
    text: str,
    move: Move,
    home: str | None,
    new_home: str | None = None,
    *,
    absolute_only: bool = False,
    spread: tuple[int, int] = (0, 0),
    keep_overwritten: bool = False,
    removed_tables: Collection[str] = (),
    local_names: Collection[str] = (),
) -> str:
    """Rewrite formula text for a move.

    ``home`` is the sheet of the formula (``None``: references without a sheet are left
    alone) and ``new_home`` the sheet it is moved to, if it is another one; references
    without a sheet and ``local_names`` (lower-case names defined on ``home`` only) then
    get the name of their sheet. ``absolute_only`` leaves references with relative parts
    alone, as in defined names. ``spread`` is how many more rows and columns of cells use
    the same text with relative parts (conditional formats). ``removed_tables`` are the
    lower-case names of overwritten tables. ``keep_overwritten`` keeps references to
    overwritten cells. Other workbooks and sheet spans (``S1:S3!A1``) are never changed.
    """
    goes = new_home or home
    leaves = home != goes

    def name(m: re.Match[str]) -> str:
        whole = m[0]
        before, after = text[: m.start()][-1:], text[m.end() :][:1]
        if after in ("(", "!") or before == "!":
            return whole
        if whole.lower() in removed_tables:
            return REF_ERROR
        if leaves and home and whole.lower() in local_names:
            return f"{sheet_ref(home)}!{whole}"
        return whole

    def replace(m: re.Match[str]) -> str:
        if m["table"] is not None:
            return REF_ERROR if m["table"].lower() in removed_tables else m[0]
        cols = m["c1"] or m["cc1"], m["c2"] or m["cc2"]
        rows = m["r1"] or m["rr1"], m["r2"] or m["rr2"]
        if not (cols[0] or rows[0]) or not _valid_reference(m):
            return name(m)
        prefix = m["prefix"] or ""
        sheet = _prefix_title(prefix) if prefix else home
        if sheet is None or ":" in sheet or "[" in sheet:
            return m[0]
        if absolute_only and any(e and not e.startswith("$") for e in (*cols, *rows)):
            return m[0]
        col_numbers, left, right = _numbers(cols, MAX_COL)
        row_numbers, top, bottom = _numbers(rows, MAX_ROW)
        rect = Rect(left, top, right, bottom)
        swept = Rect(
            left,
            top,
            _reach(cols, col_numbers, right, spread[1]),
            _reach(rows, row_numbers, bottom, spread[0]),
        )
        found = move.locate(sheet, rect, swept)
        if found is None:
            if not keep_overwritten:
                return REF_ERROR
            found = sheet, rect
        new_sheet, new = found
        if not prefix:
            prefix = f"{sheet_ref(new_sheet)}!" if new_sheet != goes else ""
        elif new_sheet != sheet:
            prefix = f"{sheet_ref(new_sheet)}!"
        c1, c2 = _written(cols, col_numbers, left, (new.left, new.right))
        r1, r2 = _written(rows, row_numbers, top, (new.top, new.bottom))
        return f"{prefix}{c1}{r1}" + (f":{c2}{r2}" if c2 or r2 else "")

    return _FORMULA_RE.sub(replace, text)


# ---------------------------------------------------------------------------
# Whole-workbook operation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Tables:
    """What a move does to the tables of the two sheets."""

    moved: list[Any]
    removed: list[Any]


def move_cells(ws: Worksheet, cell_range: str, dest: Worksheet, top_left: str) -> str:
    """Move the cells of ``cell_range`` to ``top_left`` of ``dest``; return the new range.

    ``cell_range`` may be whole columns (``A:B``) or rows (``1:2``), which only fit at
    row 1 or column A. The old cells become blank, without formatting.

    Raises:
        ValueError: if the cells do not fit, or if the move would tear apart a merged
            range, an array formula, a pivot table or the edge rows of a table. Nothing
            is changed then.
    """
    area, corner = Rect.parse(cell_range), Rect.parse(top_left)
    move = Move(ws.title, area, dest.title, corner.top - area.top, corner.left - area.left)
    target = move.target
    if target.right > MAX_COL or target.bottom > MAX_ROW:
        raise ValueError(f"{cell_range} does not fit on the sheet at {top_left}")
    if ws is dest and area == target:
        return target.coord
    _check_blocks(ws, dest, move)
    tables = _check_tables(ws, dest, move)
    wb: Any = ws.parent
    removed = {t.displayName.lower() for t in tables.removed}
    local = {n.lower() for n in ws.defined_names}

    stay = partial(move_formula, move=move, removed_tables=removed)
    go = partial(stay, home=ws.title, new_home=dest.title, local_names=local)

    def rewrite(text: str, home: str | None, absolute_only: bool = False) -> str:
        return stay(text, home=home, absolute_only=absolute_only)

    def rewrite_moved(text: str, _: str | None, absolute_only: bool = False) -> str:
        return go(text)

    merges = _take_merges(ws, dest, move)
    cells = _take_cells(ws, dest, move)
    _move_filter(ws, dest, move)
    _move_tables(ws, dest, move, tables)
    _move_pivots(wb, ws, dest, move, removed)
    _move_rules(wb, ws, dest, move, stay, go)
    _move_validations(wb, ws, dest, move, stay, go)
    for sheet in wb.worksheets:
        for cell in sheet._cells.values():
            _rewrite_cell(cell, rewrite, sheet.title)
            _move_data_table(cell, move, sheet.title, sheet.title)
    for cell in cells:
        _rewrite_cell(cell, rewrite_moved, ws.title)
        _move_data_table(cell, move, ws.title, dest.title)
        if isinstance(cell.value, ArrayFormula | DataTableFormula):
            cell.value.ref = Rect.parse(cell.value.ref).moved(move.rows, move.cols).coord
    _rewrite_shared(
        wb, rewrite, {id(t): rewrite_moved for t in tables.moved} if ws is not dest else {}
    )
    _put_cells(dest, move, cells)
    for merge in merges:
        dest.merged_cells.add(MergedCellRange(dest, merge.moved(move.rows, move.cols).coord))
    _rewrite_links(wb, partial(_move_link, move=move))
    _move_print_area(ws, move)
    _move_scenarios(ws, move)
    return target.coord


def _arrays(ws: Any) -> Iterator[str]:
    for cell in ws._cells.values():
        if isinstance(cell.value, ArrayFormula | DataTableFormula):
            yield cell.value.ref


def _check_blocks(ws: Any, dest: Any, move: Move) -> None:
    """Refuse a move that changes only a part of something that belongs together."""

    def blocks(sheet: Any) -> Iterator[tuple[str, Rect]]:
        for merged in sheet.merged_cells.ranges:
            yield "merged range", Rect(*merged.bounds)
        for ref in _arrays(sheet):
            yield "array formula", Rect.parse(ref)
        for pivot in sheet._pivots:
            yield "pivot table", Rect.parse(pivot.location.ref)

    for what, rect in blocks(ws):
        if move.area.common(rect) and not move.area.covers(rect):
            raise ValueError(f"Cannot move part of the {what} {rect.coord}")
    for what, rect in blocks(dest):
        if ws is dest and move.area.covers(rect):
            continue
        if move.target.common(rect) and not move.target.covers(rect):
            raise ValueError(f"Cannot overwrite part of the {what} {rect.coord}")


def _check_tables(ws: Any, dest: Any, move: Move) -> _Tables:
    """Sort out moved and overwritten tables; refuse what would damage one."""
    moved = [t for t in ws.tables.values() if move.area.covers(Rect.parse(t.ref))]
    removed: list[Any] = []
    kept: list[Rect] = []
    for sheet in [ws] if ws is dest else [ws, dest]:
        for table in sheet.tables.values():
            rect = Rect.parse(table.ref)
            if sheet is ws and table in moved:
                continue
            if sheet is dest and move.target.covers(rect):
                removed.append(table)
                continue
            if sheet is dest:
                kept.append(rect)
            header, totals = _table_edges(table)
            edges = [rect._replace(bottom=rect.top)] if header else []
            edges += [rect._replace(top=rect.bottom)] if totals else []
            touched = [move.area] if sheet is ws else []
            touched += [move.target] if sheet is dest else []
            if any(edge.common(t) for edge in edges for t in touched):
                raise ValueError(
                    f"Cannot change part of the header or totals row of table {table.displayName!r}"
                )
    blocks = [(Rect.parse(t.ref), f"Table {t.displayName!r}") for t in moved]
    for merged in ws.merged_cells.ranges:
        if move.area.covers(Rect(*merged.bounds)):
            blocks.append((Rect(*merged.bounds), f"Merged range {merged.coord}"))
    for rect, what in blocks:
        if any(rect.moved(move.rows, move.cols).common(k) for k in kept):
            raise ValueError(f"{what} cannot be moved into another table")
    return _Tables(moved, removed)


def _take_merges(ws: Any, dest: Any, move: Move) -> list[Rect]:
    """Remove the moved and the overwritten merged ranges; return the moved ones."""
    moved = [r for r in ws.merged_cells.ranges if move.area.covers(Rect(*r.bounds))]
    ws.merged_cells.ranges = set(ws.merged_cells.ranges) - set(moved)
    dest.merged_cells.ranges = {
        r for r in dest.merged_cells.ranges if not move.target.covers(Rect(*r.bounds))
    }
    return [Rect(*r.bounds) for r in moved]


def _take_cells(ws: Any, dest: Any, move: Move) -> list[Any]:
    """Remove the moved and the overwritten cells; return the moved ones."""

    def take(sheet: Any, rect: Rect) -> list[Any]:
        keys = [k for k in sheet._cells if rect.covers(Rect(k[1], k[0], k[1], k[0]))]
        return [sheet._cells.pop(k) for k in keys]

    cells = take(ws, move.area)
    take(dest, move.target)
    ws._current_row = max((row for row, _ in ws._cells), default=0)
    return cells


def _put_cells(dest: Any, move: Move, cells: Iterable[Any]) -> None:
    for cell in cells:
        cell.parent = dest
        cell.row, cell.column = cell.row + move.rows, cell.column + move.cols
        if cell.hyperlink is not None:
            cell.hyperlink.ref = cell.coordinate
        dest._cells[cell.row, cell.column] = cell
    dest._current_row = max((row for row, _ in dest._cells), default=0)


def _move_data_table(cell: Any, move: Move, home: str, new_home: str) -> None:
    """Update the input cells of a data table, which must be on its own sheet."""
    if not isinstance(cell.value, DataTableFormula):
        return
    for name in ("r1", "r2"):
        ref = getattr(cell.value, name)
        if ref and ref != REF_ERROR:
            found = move.locate(home, Rect.parse(ref))
            ok = found is not None and found[0] == new_home
            setattr(cell.value, name, found[1].coord if found and ok else REF_ERROR)


def _move_link(location: str, move: Move) -> str:
    title, mark, target = location.rpartition("!")
    if mark and title.lower() == move.source.lower():  # links may omit the quotes of a name
        quoted = f"{sheet_ref(title)}!{target}"
        new = move_formula(quoted, move, None, keep_overwritten=True)
        return location if new == quoted else new
    return move_formula(location, move, None, keep_overwritten=True)


# -- filters, tables and pivot tables ------------------------------------------


def _reset_filter(ws: Worksheet, auto_filter: Any, ref: str) -> None:
    """Drop the criteria: the rows they hid do not move along."""
    if auto_filter.filterColumn:
        auto_filter.filterColumn = []
        _show_rows(ws, ref)


def _move_sort(state: Any, move: Move) -> None:
    if state is not None:
        for item in (state, *(state.sortCondition or ())):
            item.ref = Rect.parse(item.ref).moved(move.rows, move.cols).coord


def _move_filter(ws: Worksheet, dest: Worksheet, move: Move) -> None:
    """Move the sheet's AutoFilter along; it cannot go to another sheet."""
    for sheet in {id(s): s for s in (ws, dest)}.values():
        ref = sheet.auto_filter.ref
        if not ref:
            continue
        rect = Rect.parse(ref)
        if sheet is ws and move.area.covers(rect):
            if move.same_sheet:
                _reset_filter(ws, ws.auto_filter, ref)
                ws.auto_filter.ref = rect.moved(move.rows, move.cols).coord
                _move_sort(ws.auto_filter.sortState, move)
                continue
        elif not (sheet is dest and move.target.covers(rect)):
            continue
        clear_auto_filter(sheet)
        sheet.auto_filter.sortState = None


def _move_tables(ws: Any, dest: Any, move: Move, tables: _Tables) -> None:
    for table in tables.removed:
        del dest.tables[table.name]
    for table in tables.moved:
        del ws.tables[table.name]
        if table.autoFilter is not None and table.autoFilter.ref:
            _reset_filter(ws, table.autoFilter, table.ref)
            ref = Rect.parse(table.autoFilter.ref)
            table.autoFilter.ref = ref.moved(move.rows, move.cols).coord
            _move_sort(table.autoFilter.sortState, move)
        _move_sort(table.sortState, move)
        table.ref = Rect.parse(table.ref).moved(move.rows, move.cols).coord
        dest.tables[table.name] = table


def _move_pivots(wb: Any, ws: Any, dest: Any, move: Move, removed_tables: set[str]) -> None:
    """Move pivot tables with their charts, and the ranges that pivot tables are read from."""
    moved = [p for p in ws._pivots if move.area.covers(Rect.parse(p.location.ref))]
    ws._pivots = [p for p in ws._pivots if p not in moved]
    gone = [p for p in dest._pivots if move.target.covers(Rect.parse(p.location.ref))]
    dest._pivots = [p for p in dest._pivots if p not in gone]
    names: dict[tuple[str, str], str | None] = {
        (dest.title.lower(), p.name.lower()): None for p in gone
    }
    taken = {p.name.lower() for p in dest._pivots}
    for pivot in moved:
        old, number = pivot.name, 1
        while pivot.name.lower() in taken:
            pivot.name, number = f"PivotTable{number}", number + 1
        taken.add(pivot.name.lower())
        names[ws.title.lower(), old.lower()] = pivot.name
        pivot.location.ref = Rect.parse(pivot.location.ref).moved(move.rows, move.cols).coord
        dest._pivots.append(pivot)
    seen: set[int] = set()
    for pivot in [p for sheet in wb.worksheets for p in sheet._pivots]:
        for source in _pivot_sources(pivot.cache.cacheSource):
            if id(source) in seen:
                continue
            seen.add(id(source))
            if source.ref and source.sheet:
                found = move.locate(source.sheet, Rect.parse(source.ref))
                if found is not None:  # an overwritten source is simply read again
                    source.sheet, source.ref = found[0], found[1].coord
            elif not source.sheet and (source.name or "").lower() in removed_tables:
                source.name = REF_ERROR
    for chart in [c for sheet in [*wb.worksheets, *wb.chartsheets] for c in sheet._charts]:
        m = _PIVOT_CHART_SOURCE.fullmatch(chart.pivotSource.name) if chart.pivotSource else None
        key = (m["title"].replace("''", "'").lower(), m["pivot"].lower()) if m else ("", "")
        if m is None or key not in names:
            continue
        name = names[key]
        if name is None:
            chart.pivotSource = None
            chart.pivotFormats = ()
        else:
            chart.pivotSource.name = f"{m['book']}{sheet_ref(dest.title)}!{name}"


# -- conditional formats and data validations -----------------------------------


def _split(ranges: MultiCellRange, sheet: Any, ws: Any, dest: Any, move: Move) -> list[list[Rect]]:
    """The parts of a range list that stay, and those that move (at their old place)."""
    stay = [Rect(*r.bounds) for r in ranges.sorted()]
    moved = [both for r in stay if sheet is ws and (both := r.common(move.area))]
    for is_cut, cut in ((sheet is ws, move.area), (sheet is dest, move.target)):
        if is_cut:
            stay = [part for r in stay for part in r.without(cut)]
    return [stay, moved]


def _multi(rects: Iterable[Rect]) -> MultiCellRange:
    return MultiCellRange([CellRange(r.coord) for r in rects])


def _for_part(
    rewrite: Callable[..., str], ranges: MultiCellRange, part: Sequence[Rect]
) -> Callable[[str], str]:
    """Rewriter for a formula stored relative to the top-left cell of ``ranges``.

    The formula is first re-expressed for the top-left cell of ``part``, the piece of the
    ranges that it will belong to.
    """
    old = [Rect(*r.bounds) for r in ranges.ranges]
    top, left = min(r.top for r in part), min(r.left for r in part)
    rows, cols = top - min(r.top for r in old), left - min(r.left for r in old)
    spread = max(r.bottom for r in part) - top, max(r.right for r in part) - left
    return lambda text: rewrite(translate_formula(text, rows, cols), spread=spread)


def _move_rules(
    wb: Any, ws: Any, dest: Any, move: Move, stay: Callable[..., str], go: Callable[..., str]
) -> None:
    moved: list[tuple[ConditionalFormatting, list[Any]]] = []
    for sheet in wb.worksheets:
        formats = sheet.conditional_formatting
        old = list(formats._cf_rules.items())
        formats._cf_rules.clear()
        for cf, rules in old:
            kept, away = _split(cf.sqref, sheet, ws, dest, move)
            if away:
                copies = deepcopy(rules)
                for rule in copies:
                    _rewrite_rule(rule, _for_part(go, cf.sqref, away))
                sqref = _multi(r.moved(move.rows, move.cols) for r in away)
                moved.append((ConditionalFormatting(sqref, pivot=cf.pivot), copies))
            if kept:
                here = partial(stay, home=sheet.title)
                for rule in rules:
                    _rewrite_rule(rule, _for_part(here, cf.sqref, kept))
                new = ConditionalFormatting(_multi(kept), pivot=cf.pivot, cfRule=rules)
                formats._cf_rules.setdefault(new, []).extend(rules)
    formats = dest.conditional_formatting
    if ws is not dest:  # after the rules of that sheet, in the same order
        last = max((r.priority for rules in formats._cf_rules.values() for r in rules), default=0)
        arrived = sorted((r for _, rules in moved for r in rules), key=lambda r: r.priority)
        for number, rule in enumerate(arrived, last + 1):
            rule.priority = number
        formats.max_priority = max(formats.max_priority, last + len(arrived))
    for cf, rules in moved:
        formats._cf_rules.setdefault(cf, []).extend(rules)


def _move_validations(
    wb: Any, ws: Any, dest: Any, move: Move, stay: Callable[..., str], go: Callable[..., str]
) -> None:
    moved: list[Any] = []

    def apply(dv: Any, rewrite: Callable[[str], str], part: Iterable[Rect]) -> Any:
        for name in ("formula1", "formula2"):
            if getattr(dv, name):
                setattr(dv, name, rewrite(str(getattr(dv, name))))
        dv.sqref = _multi(part)
        return dv

    for sheet in wb.worksheets:
        result = []
        for dv in sheet.data_validations.dataValidation:
            kept, away = _split(dv.sqref, sheet, ws, dest, move)
            if away:
                part = [r.moved(move.rows, move.cols) for r in away]
                moved.append(apply(deepcopy(dv), _for_part(go, dv.sqref, away), part))
            if kept:
                here = partial(stay, home=sheet.title)
                result.append(apply(dv, _for_part(here, dv.sqref, kept), kept))
        sheet.data_validations.dataValidation = result
    dest.data_validations.dataValidation = [*dest.data_validations.dataValidation, *moved]


# -- print area and scenarios ---------------------------------------------------


def _move_print_area(ws: Any, move: Move) -> None:
    """A print area belongs to its sheet, so it only follows a move within the sheet."""
    areas = [Rect(*r.bounds) for r in ws._print_area.ranges]
    if move.same_sheet and any(move.area.covers(r) for r in areas):
        ws.print_area = [
            (r.moved(move.rows, move.cols) if move.area.covers(r) else r).coord for r in areas
        ]


def _move_scenarios(ws: Any, move: Move) -> None:
    """Scenario inputs follow within the sheet; those moved to another sheet are dropped."""
    for scenario in ws.scenarios.scenario or ():
        kept = []
        for cell in scenario.inputCells or ():
            rect = Rect.parse(cell.r)
            if move.area.covers(rect):
                if not move.same_sheet:
                    continue
                cell.r = rect.moved(move.rows, move.cols).coord
            kept.append(cell)
        scenario.inputCells = kept
