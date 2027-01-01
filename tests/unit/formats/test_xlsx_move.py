"""Moving cells (cut and paste) keeps every reference valid (T113g)."""

from __future__ import annotations

import io
import random
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.filters import FilterColumn, SortCondition, SortState
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.scenario import InputCells, Scenario
from openpyxl.worksheet.table import Table, TableFormula

from anydoc.formats.xlsx import edit
from anydoc.formats.xlsx.handler import XlsxDocument, XlsxHandler
from anydoc.formats.xlsx.move import Move, Rect, move_formula


def _wb(rows: int = 10, cols: int = 5) -> tuple[Any, Any, Any]:
    wb = Workbook()
    ws: Any = wb.active
    ws.title = "Data"
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            ws.cell(r, c).value = r * 100 + c
    return wb, ws, wb.create_sheet("My Sheet")


def _reload(wb: Any) -> Any:
    buffer = io.BytesIO()
    wb.save(buffer)
    return load_workbook(io.BytesIO(buffer.getvalue()))


def _move(area: str, top_left: str, dest: str = "Data") -> Move:
    a, b = Rect.parse(area), Rect.parse(top_left)
    return Move("Data", a, dest, b.top - a.top, b.left - a.left)


# -- formula text ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # B2:C4 moves to E6:F8.
        ("=B2+$C$4+b$3+A1+D2", "=E6+$F$8+E$7+A1+D2"),
        ("=SUM(B2:C4)+SUM(C4:B2)", "=SUM(E6:F8)+SUM(F8:E6)"),
        ("=SUM(A1:C4)+SUM(B:C)+SUM(2:4)", "=SUM(A1:C4)+SUM(B:C)+SUM(2:4)"),
        ("=E6+SUM(E6:F7)+SUM(E6:F9)", "=#REF!+SUM(#REF!)+SUM(E6:F9)"),
        ("=data!B2+'Data'!B2+'My Sheet'!B2", "=Data!E6+'Data'!E6+'My Sheet'!B2"),
        ("=[1]Data!B2+SUM(Data:Other!B2)", "=[1]Data!B2+SUM(Data:Other!B2)"),
        ('="B2"&LOG10(B2)&Rate_B2&T1[B2]&ZZZ2', '="B2"&LOG10(E6)&Rate_B2&T1[B2]&ZZZ2'),
    ],
)
def test_formula_on_the_same_sheet(before: str, after: str) -> None:
    assert move_formula(before, _move("B2:C4", "E6"), "Data") == after


@pytest.mark.parametrize(
    ("area", "to", "before", "after"),
    [
        ("A5", "A8", "=SUM(A1:A5)", "=SUM(A1:A8)"),  # an edge moved outwards
        ("A3:C3", "A1", "=SUM(A3:$B$5)", "=SUM(A1:$B$5)"),
        ("C1:C5", "E1", "=SUM(A1:C5)", "=SUM(A1:E5)"),
        ("B1:B5", "A1", "=SUM(B1:C5)", "=SUM(A1:C5)"),
        ("A5", "A3", "=SUM(A1:A5)", "=SUM(A1:A5)"),  # inwards: all cells stay included
        ("A5", "C8", "=SUM(A1:A5)", "=SUM(A1:A5)"),  # out of line
        ("A5", "A8", "=SUM(A1:B5)", "=SUM(A1:B5)"),  # only a part of the edge
        ("A3", "A8", "=SUM(A1:A5)", "=SUM(A1:A5)"),  # from the middle
        ("B:C", "D1", "=SUM(B:B)+SUM(A:C)+B7", "=SUM(D:D)+SUM(A:E)+D7"),
        ("2:3", "A6", "=SUM(2:3)+SUM(B2:B3)+SUM(6:6)", "=SUM(6:7)+SUM(B6:B7)+SUM(#REF!)"),
        ("A1:A3", "A2", "=SUM(A1:A3)+A4+SUM(A3:A4)", "=SUM(A2:A4)+#REF!+SUM(A3:A4)"),
    ],
)
def test_ranges_partly_moved(area: str, to: str, before: str, after: str) -> None:
    assert move_formula(before, _move(area, to), "Data") == after


@pytest.mark.parametrize(
    ("home", "goes", "before", "after"),
    [
        # Data!B2:C4 moves to 'My Sheet'!B2.
        ("Data", None, "=B2+A1+Data!C3", "='My Sheet'!B2+A1+'My Sheet'!C3"),
        ("My Sheet", None, "=B2+Data!B2+Data!A1", "=#REF!+'My Sheet'!B2+Data!A1"),
        ("Other", None, "=B2+SUM(Data!B2:B3)", "=B2+SUM('My Sheet'!B2:B3)"),
        ("Data", "My Sheet", "=B2+A1+Data!C3+SUM(A:A)", "=B2+Data!A1+'My Sheet'!C3+SUM(Data!A:A)"),
        ("Data", "My Sheet", "='My Sheet'!A1+rate+Other!rate+RATE(1)", None),
    ],
)
def test_formula_across_sheets(home: str, goes: str | None, before: str, after: str | None) -> None:
    move = _move("B2:C4", "B2", "My Sheet")
    after = after or "='My Sheet'!A1+Data!rate+Other!rate+RATE(1)"
    assert move_formula(before, move, home, goes, local_names={"rate"}) == after


def test_formula_options() -> None:
    move = _move("A1:A3", "C1")
    assert move_formula("Data!$A$1+Data!A1+A1", move, None) == "Data!$C$1+Data!C1+A1"
    assert move_formula("Data!$A$1+Data!A1", move, None, absolute_only=True) == (
        "Data!$C$1+Data!A1"
    )
    # Used by three rows of cells, A1 stands for A1:A3, and A2 for A2:A4.
    assert move_formula("A1+A2+A$2+C2", move, "Data", spread=(2, 0)) == "C1+A2+C$2+C2"
    assert move_formula("C1+C2", move, "Data", spread=(1, 0)) == "#REF!+#REF!"
    assert move_formula("C1", move, "Data", keep_overwritten=True) == "C1"
    assert move_formula(
        "SUM(Sales[x])+ROWS(sales)+T2[x]", move, "Data", removed_tables={"sales"}
    ) == ("SUM(#REF!)+ROWS(#REF!)+T2[x]")


# -- cells ----------------------------------------------------------------------------


def test_moves_values_formatting_comments_and_links() -> None:
    wb, ws, other = _wb()
    ws["A1"].font = Font(bold=True)
    ws["A1"].comment = Comment("note", "me")
    ws["B1"].hyperlink = "https://example.com/"
    ws["B2"] = "=A1+A3"
    ws["E1"] = "=B2"
    ws["D5"].fill = PatternFill("solid", fgColor="FF0000")
    other["A1"] = "=Data!A1"
    ws["A9"].hyperlink = Hyperlink(ref="A9", location="Data!A2")
    other["B1"].hyperlink = Hyperlink(ref="B1", location="Data!C4")
    assert edit.move_range(ws, "A1:B2", "$c$4") == "C4:D5"
    new = _reload(wb)
    data = new["Data"]
    assert [data[c].value for c in ("A1", "B1", "A2", "B2")] == [None] * 4
    assert not data["A1"].font.bold and data["A1"].comment is None
    assert data["C4"].value == 101 and data["C4"].font.bold and data["C4"].comment.text == "note"
    assert (
        data["D4"].hyperlink.target == "https://example.com/" and data["D4"].hyperlink.ref == "D4"
    )
    assert data["D5"].value == "=C4+A3" and data["D5"].fill.fill_type is None
    assert data["E1"].value == "=D5"
    assert new["My Sheet"]["A1"].value == "=Data!C4"
    assert data["A9"].hyperlink.location == "Data!C5"
    assert new["My Sheet"]["B1"].hyperlink.location == "Data!C4"  # links stay usable


def test_moves_to_another_sheet() -> None:
    wb, ws, other = _wb()
    ws["A1"].font = Font(italic=True)
    ws["B1"] = "=A1+C1"
    ws["D1"] = "=SUM(A1:B1)"
    other["F1"] = "=Data!B1+A5"
    other["A5"] = 7
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$B$1")
    wb.defined_names["Offset"] = DefinedName("Offset", attr_text="Data!A1")
    wb.defined_names["Lost"] = DefinedName("Lost", attr_text="'My Sheet'!$A$5")
    edit.move_range(ws, "A1:B1", "A5", other)
    new = _reload(wb)
    data, sheet = new["Data"], new["My Sheet"]
    assert data["A1"].value is None and data["D1"].value == "=SUM('My Sheet'!A5:B5)"
    assert sheet["A5"].value == 101 and sheet["A5"].font.italic
    assert sheet["B5"].value == "=A5+Data!C1"
    assert sheet["F1"].value == "='My Sheet'!B5+#REF!"
    names = {n: d.attr_text for n, d in new.defined_names.items()}
    assert names == {"Total": "'My Sheet'!$A$5:$B$5", "Offset": "Data!A1", "Lost": "#REF!"}


def test_overlapping_and_trivial_moves() -> None:
    _, ws, _ = _wb(3, 2)
    assert edit.move_range(ws, "A1:B2", "A1") == "A1:B2"
    edit.move_range(ws, "A1:A3", "A2")
    assert [ws.cell(r, 1).value for r in range(1, 5)] == [None, 101, 201, 301]
    edit.move_range(ws, "A:A", "C1")
    assert ws["C2"].value == 101 and ws["A2"].value is None
    edit.move_range(ws, "1:2", "A10")
    assert ws["C11"].value == 101 and ws["B10"].value == 102 and ws["B3"].value == 302


@pytest.mark.parametrize(
    ("area", "to", "match"),
    [
        ("A1:B2", "XFD1", "does not fit"),
        ("A1:B2", "A1048576", "does not fit"),
        ("A:B", "A2", "does not fit"),
        ("A1:", "B2", "Invalid cell reference"),
        ("A1", "B2:B3", "Invalid cell reference"),
    ],
)
def test_moves_that_do_not_fit(area: str, to: str, match: str) -> None:
    _, ws, _ = _wb()
    with pytest.raises(ValueError, match=match):
        edit.move_range(ws, area, to)


def test_merged_ranges() -> None:
    wb, ws, other = _wb()
    ws.merge_cells("A1:B2")
    ws.merge_cells("D4:E5")
    for area, to in (("A1:A5", "G1"), ("C7:C8", "D5")):
        with pytest.raises(ValueError, match="part of the merged range"):
            edit.move_range(ws, area, to)
    edit.move_range(ws, "A1:B2", "D4")  # replaces the other merge
    edit.move_range(ws, "D4:E5", "E5")  # overlaps its old place
    edit.move_range(ws, "E5:F6", "B2", other)
    new = _reload(wb)
    assert not new["Data"].merged_cells.ranges
    assert [str(r) for r in new["My Sheet"].merged_cells.ranges] == ["B2:C3"]
    assert new["My Sheet"]["B2"].value == 101
    with pytest.raises(ValueError, match="covered by merged range"):
        edit.set_cell(other, "C3", 1)
    edit.set_cell(ws, "D5", 1)


def test_array_formulas_and_data_tables() -> None:
    wb, ws, other = _wb()
    ws["G1"] = ArrayFormula("G1:G3", "=A1:A3*2")
    ws["I1"] = DataTableFormula("I1:I3", t="dataTable", r1="A1", r2="B1", dt2D=True)
    for area, to in (("G1:G2", "K1"), ("A5", "G2"), ("A5", "I3")):
        with pytest.raises(ValueError, match="part of the array formula"):
            edit.move_range(ws, area, to)
    edit.move_range(ws, "A1:A3", "A5")
    edit.move_range(ws, "G1:G3", "H2")
    value = ws["H2"].value
    assert (value.ref, value.text) == ("H2:H4", "=A5:A7*2")
    assert ws["I1"].value.r1 == "A5" and ws["I1"].value.r2 == "B1"
    edit.move_range(ws, "I1:I3", "I1", other)
    assert other["I1"].value.ref == "I1:I3" and other["I1"].value.r1 == "#REF!"
    edit.move_range(ws, "C1:C9", "H1")
    assert ws["H2"].value == 203
    _reload(wb)


# -- everything else that refers to cells ---------------------------------------------


def _table(ws: Any, name: str, ref: str, totals: int = 0) -> Any:
    table = Table(displayName=name, ref=ref, totalsRowCount=totals or None)
    table._initialise_columns()
    for column, cell in zip(table.tableColumns, ws[ref][0], strict=True):
        cell.value = column.name
    ws.add_table(table)
    return table


def test_tables_move_whole() -> None:
    wb, ws, other = _wb()
    table = _table(ws, "T1", "A1:B4")
    table.tableColumns[1].calculatedColumnFormula = TableFormula(attr_text="A2+D2")
    table.autoFilter.filterColumn = [FilterColumn(colId=0)]
    table.autoFilter.sortState = SortState(ref="A2:B4", sortCondition=[SortCondition(ref="A2:A4")])
    table.sortState = SortState(ref="A2:B4", sortCondition=[SortCondition(ref="B2:B4")])
    ws.row_dimensions[3].hidden = True
    ws["E1"] = "=SUM(T1[Column1])"
    edit.move_range(ws, "A1:B4", "C3", other)
    assert not ws.tables and ws.row_dimensions[3].hidden is False
    new = _reload(wb)
    moved = new["My Sheet"].tables["T1"]
    assert (moved.ref, moved.autoFilter.ref) == ("C3:D6", "C3:D6")
    assert not moved.autoFilter.filterColumn
    assert moved.sortState.ref == "C4:D6" and moved.sortState.sortCondition[0].ref == "D4:D6"
    assert moved.autoFilter.sortState.sortCondition[0].ref == "C4:C6"
    assert moved.tableColumns[1].calculatedColumnFormula.attr_text == "C4+Data!D2"
    assert new["Data"]["E1"].value == "=SUM(T1[Column1])"


def test_tables_partly_moved_or_overwritten() -> None:
    wb, ws, _ = _wb()
    _table(ws, "T1", "A1:B5", totals=1)
    _table(ws, "T2", "D1:E4")
    ws["A10"] = "=SUM(T2[Column1])+SUM(T1[Column1])"
    ws.merge_cells("A7:B8")
    for area, to in (("A1", "G1"), ("A5:B5", "G1"), ("C6", "B1"), ("C6", "A5"), ("C1:C2", "D1")):
        with pytest.raises(ValueError, match="header or totals row"):
            edit.move_range(ws, area, to)
    with pytest.raises(ValueError, match="Merged range A7:B8 cannot be moved"):
        edit.move_range(ws, "A7:B8", "D2")
    with pytest.raises(ValueError, match="Table 'T1' cannot be moved"):
        edit.move_range(ws, "A1:B5", "E2")
    edit.move_range(ws, "A2", "G9")  # out of the table body
    edit.move_range(ws, "C6", "B3")  # into the table body
    assert ws.tables["T1"].ref == "A1:B5" and ws["B3"].value == 603
    edit.move_range(ws, "G1:H4", "D1")  # blank cells over a whole table
    assert set(ws.tables) == {"T1"}
    assert ws["A10"].value == "=SUM(#REF!)+SUM(T1[Column1])"
    _reload(wb)


def test_auto_filter() -> None:
    def book() -> tuple[Any, Any, Any]:
        wb, ws, other = _wb()
        edit_doc = XlsxDocument(wb, None)
        edit_doc.set_auto_filter(0, "A1:B5", {"A": [101, 201]})
        ws.auto_filter.sortState = SortState(ref="A2:B5")
        assert any(d.hidden for d in ws.row_dimensions.values())
        return wb, ws, other

    _, ws, _ = book()
    edit.move_range(ws, "A1:B5", "G3")
    assert ws.auto_filter.ref == "G3:H7" and ws.auto_filter.sortState.ref == "G4:H7"
    assert not ws.auto_filter.filterColumn
    assert not any(d.hidden for d in ws.row_dimensions.values())
    edit.move_range(ws, "A1", "L1")
    assert ws.auto_filter.ref == "G3:H7"
    edit.move_range(ws, "A10:C17", "G2")  # overwritten
    assert ws.auto_filter.ref is None
    _, ws, other = book()
    edit.move_range(ws, "A1:B5", "A1", other)
    assert ws.auto_filter.ref is None and other.auto_filter.ref is None
    assert not any(d.hidden for d in ws.row_dimensions.values())


def test_charts_follow_their_data() -> None:
    wb, ws, other = _wb()
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=5), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=5))
    other.add_chart(chart, "A1")
    edit.move_range(ws, "B1:B5", "D2", other)
    series = _reload(wb)["My Sheet"]._charts[0].series[0]
    assert series.val.numRef.f == "'My Sheet'!$D$3:$D$6"
    assert series.tx.strRef.f.replace("'", "") == "My Sheet!D2"
    assert series.cat.numRef.f == "'Data'!$A$2:$A$5"


def test_pivot_tables() -> None:
    from openpyxl.chart.pivot import PivotSource
    from openpyxl.pivot.cache import CacheDefinition, CacheSource, WorksheetSource
    from openpyxl.pivot.table import Location, TableDefinition

    def pivot(ws: Any, name: str, ref: str, source: WorksheetSource) -> Any:
        cache = CacheDefinition(
            cacheSource=CacheSource(type="worksheet", worksheetSource=source), cacheFields=()
        )
        location = Location(ref=ref, firstHeaderRow=1, firstDataRow=1, firstDataCol=1)
        table = TableDefinition(name=name, cacheId=1, dataCaption="x", location=location)
        table.cache = cache
        ws._pivots.append(table)
        return table

    wb, ws, other = _wb()
    source = WorksheetSource(ref="A1:B5", sheet="Data")
    first = pivot(ws, "P", "G1:H4", source)
    second = pivot(other, "P", "A1:B3", source)
    named = pivot(other, "Q", "D1:E3", WorksheetSource(name="T1"))
    charts = [BarChart() for _ in range(3)]
    for chart, name in zip(
        charts, ("[b.xlsx]Data!P", "'[b.xlsx]My Sheet'!P", "Data!Z"), strict=True
    ):
        chart.pivotSource = PivotSource(name=name, fmtId=0)
        ws.add_chart(chart)
    charts[1].pivotSource.name = "[b.xlsx]'My Sheet'!P"
    for area, to in (("G1:G4", "K1"), ("A7", "H2")):
        with pytest.raises(ValueError, match="part of the pivot table"):
            edit.move_range(ws, area, to)
    edit.move_range(ws, "A1:B5", "A11")
    assert source.ref == "A11:B15"
    edit.move_range(ws, "A11:B15", "K1", other)
    assert (source.sheet, source.ref) == ("My Sheet", "K1:L5")
    edit.move_range(ws, "G1:H4", "A10", other)
    assert not ws._pivots and other._pivots == [second, named, first]
    assert (first.name, first.location.ref) == ("PivotTable1", "A10:B13")
    assert charts[0].pivotSource.name == "[b.xlsx]'My Sheet'!PivotTable1"
    _table(ws, "T1", "D1:E4")
    edit.move_range(ws, "N1:O4", "D1")
    assert named.cache.cacheSource.worksheetSource.name == "#REF!"
    edit.move_range(other, "N1:O4", "A1")
    assert other._pivots == [named, first] and charts[1].pivotSource is None
    assert charts[2].pivotSource.name == "Data!Z"


def _rules(ws: Any) -> dict[str, list[Any]]:
    return {
        str(cf.sqref): [f for r in cf.rules for f in r.formula] for cf in ws.conditional_formatting
    }


def test_conditional_formats_are_split() -> None:
    wb, ws, other = _wb()
    fill = PatternFill("solid", bgColor="FFFF00")
    ws.conditional_formatting.add("B1:B9", FormulaRule(formula=["B1>$E$1"], fill=fill))
    ws.conditional_formatting.add("C1:C9", FormulaRule(formula=["A1>1"], fill=fill))
    ws.conditional_formatting.add(
        "D1:D9",
        ColorScaleRule(
            start_type="formula", start_value="$E$1", start_color="FF0000",
            end_type="max", end_color="00FF00",
        ),
    )  # fmt: skip
    other.conditional_formatting.add("A1:C3", FormulaRule(formula=["Data!$E$1=A1"], fill=fill))
    edit.move_range(ws, "E1", "E10")  # only referred to
    assert _rules(ws)["B1:B9"] == ["B1>$E$10"]
    assert _rules(other) == {"A1:C3": ["Data!$E$10=A1"]}
    assert next(iter(list(ws.conditional_formatting)[2].rules)).colorScale.cfvo[0].val == "$E$10"
    edit.move_range(ws, "A1", "A12")  # one cell of those that A1 stands for
    assert _rules(ws)["C1:C9"] == ["A1>1"]
    edit.move_range(ws, "B3:C4", "B2", other)
    new = _reload(wb)
    assert _rules(new["Data"]) == {
        "B1:B2 B5:B9": ["B1>$E$10"],
        "C1:C2 C5:C9": ["A1>1"],
        "D1:D9": [],
    }
    assert _rules(new["My Sheet"]) == {
        "A1:C1 A2:A3": ["Data!$E$10=A1"],
        "B2:B3": ["B2>Data!$E$10"],
        "C2:C3": ["Data!A3>1"],
    }
    rules = [r for cf in new["My Sheet"].conditional_formatting for r in cf.rules]
    assert sorted(r.priority for r in rules) == [1, 2, 3]
    assert all(r.dxf.fill.bgColor.rgb == "00FFFF00" for r in rules)
    # Without its first rows the rule is relative to another cell.
    edit.move_range(ws, "B1:B2", "H1")
    assert _rules(ws)["B5:B9"] == ["B5>$E$10"] and _rules(ws)["H1:H2"] == ["H1>$E$10"]


def test_data_validations_are_split() -> None:
    wb, ws, other = _wb()
    for sqref, kind, formula in (
        ("A1:A5", "list", "$E$1:$E$3"), ("B1:B5", "custom", "B1>C1"), ("C9", "list", '"E1,E2"'),
    ):  # fmt: skip
        dv = DataValidation(type=kind, formula1=formula)
        dv.add(sqref)
        ws.add_data_validation(dv)
    edit.move_range(ws, "E1:E3", "G1")
    edit.move_range(ws, "A2:B3", "A1", other)
    edit.move_range(ws, "D1", "C9")
    new = _reload(wb)

    def found(name: str) -> dict[str, str]:
        return {str(d.sqref): d.formula1 for d in new[name].data_validations.dataValidation}

    assert found("Data") == {"A1 A4:A5": "$G$1:$G$3", "B1 B4:B5": "B1>C1"}
    assert found("My Sheet") == {"A1:A2": "Data!$G$1:$G$3", "B1:B2": "B1>Data!C2"}


def test_print_area_and_scenarios() -> None:
    _, ws, other = _wb()
    ws.print_area = "A1:B2"
    cells = [InputCells(r="A1", val="1"), InputCells(r="E5", val="2")]
    ws.scenarios.scenario = [Scenario(name="s", inputCells=cells)]
    edit.move_range(ws, "A1:B2", "C3")
    assert ws.print_area == "'Data'!$C$3:$D$4"
    assert [c.r for c in ws.scenarios.scenario[0].inputCells] == ["C3", "E5"]
    edit.move_range(ws, "C3:D4", "A1", other)
    assert ws.print_area == "'Data'!$C$3:$D$4" and not other.print_area
    assert [c.r for c in ws.scenarios.scenario[0].inputCells] == ["E5"]


# -- properties -----------------------------------------------------------------------


def _random_formula(rng: random.Random, home: str) -> str:
    def ref() -> str:
        a, b = (
            f"{rng.choice(['', '$'])}{rng.choice('ABCD')}{rng.choice(['', '$'])}{rng.randint(1, 6)}"
            for _ in range(2)
        )
        sheet = rng.choice(["Data", "My Sheet", home])
        prefix = "" if sheet == home else f"'{sheet}'!"
        return f"{prefix}{a}" if rng.random() < 0.6 else f"SUM({prefix}{a})"

    return "=" + "+".join(ref() for _ in range(3))


@pytest.mark.parametrize("seed", range(25))
def test_results_do_not_change(seed: int) -> None:
    """Moving cells to a blank area, on any sheet, changes no calculated result."""
    rng = random.Random(seed)
    wb, ws, other = _wb(6, 4)
    for r in range(1, 7):
        for c in range(1, 5):
            other.cell(r, c).value = r * 1000 + c
    for sheet in (ws, other):
        for row in range(1, 7):
            sheet.cell(row, 6).value = _random_formula(rng, sheet.title)
            # Ranges that hold the moved block whole or not at all keep their sum.
            sheet.cell(row, 7).value = "=SUM(Data!B2:C4)+SUM('My Sheet'!A1:D6)+SUM(Data!D1:D6)"
    doc = XlsxDocument(wb, None)
    before = doc.calculate()
    area = rng.choice(["B2:C4", "F1:G6", "A1:G6", "F2:F3"])
    dest = rng.choice(["Data", "My Sheet"])
    doc.move_range("Data", area, "K20", dest)
    move = Move(
        "Data", Rect.parse(area), dest, 20 - Rect.parse(area).top, 11 - Rect.parse(area).left
    )
    after = doc.calculate()
    for title, values in before.items():
        for name, value in values.items():
            found = move.locate(title, Rect.parse(name))
            assert found is not None
            assert after[found[0]][found[1].coord] == value, (area, dest, title, name)


def test_file_round_trip(tmp_path: Path) -> None:
    wb, ws, _ = _wb()
    ws["G1"] = "=SUM(A1:A10)"
    path = tmp_path / "move.xlsx"
    wb.save(path)
    doc = XlsxHandler().open(path)
    assert doc.move_range(0, "A:A", "C1", "My Sheet") == "C1:C1048576"
    doc.save(path)
    again = XlsxHandler().open(path)
    assert again.calculate()["Data"] == {"G1": sum(r * 100 + 1 for r in range(1, 11))}
