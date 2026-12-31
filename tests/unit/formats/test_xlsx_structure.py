"""Inserting/deleting rows and columns keeps every reference valid (T113c)."""

from __future__ import annotations

import io
import random
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XlsxImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor, TwoCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.packaging.relationship import Relationship
from openpyxl.pivot.cache import CacheDefinition, CacheSource, WorksheetSource
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.filters import SortCondition, SortState
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.pagebreak import Break
from openpyxl.worksheet.scenario import InputCells, Scenario
from openpyxl.worksheet.table import Table, TableFormula
from PIL import Image

from anydoc.formats.xlsx import edit
from anydoc.formats.xlsx.handler import XlsxDocument
from anydoc.formats.xlsx.structure import (
    MAX_COL,
    MAX_ROW,
    Shift,
    shift_formula,
    translate_formula,
)


def _wb(rows: int = 10, cols: int = 5) -> tuple[Any, Any]:
    wb = Workbook()
    ws: Any = wb.active
    ws.title = "Data"
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            ws.cell(r, c).value = r * 100 + c
    return wb, ws


def _reload(wb: Any) -> Any:
    buffer = io.BytesIO()
    wb.save(buffer)
    return load_workbook(io.BytesIO(buffer.getvalue()))


def _rows(text: str, at: int, amount: int, **kw: Any) -> str:
    return shift_formula(text, Shift("row", at, amount), "Data", kw.pop("home", "Data"), **kw)


def _cols(text: str, at: int, amount: int, **kw: Any) -> str:
    return shift_formula(text, Shift("col", at, amount), "Data", kw.pop("home", "Data"), **kw)


# -- formula text ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("=A1+A5", "=A1+A7"),
        ("=$A$5+a$5+$b5", "=$A$7+a$7+$b7"),
        ("=SUM(A1:A5)", "=SUM(A1:A7)"),
        ("=SUM(A5:A1)", "=SUM(A7:A1)"),
        ("=SUM(A1:A4)", "=SUM(A1:A4)"),
        ("=SUM(A:A,3:3,$4:6)", "=SUM(A:A,3:3,$4:8)"),
        ("=SUM(A1:A1048576)", "=SUM(A1:A1048576)"),
        ("=A1048576", "=#REF!"),
        ("=data!B5+'Data'!B5+Other!B5", "=data!B7+'Data'!B7+Other!B5"),
        ("=[1]Data!B5+'[1]Data'!B5", "=[1]Data!B5+'[1]Data'!B5"),
        ("=SUM(Data:Other!B5)", "=SUM(Data:Other!B5)"),
        ('="A5"&A5&"x ""A5"""', '="A5"&A7&"x ""A5"""'),
        ("=LOG10(A5)+ATAN2(B5,1)", "=LOG10(A7)+ATAN2(B7,1)"),
        ("=Rate_A5+A5x+ZZZ9+x.A5+1E5", "=Rate_A5+A5x+ZZZ9+x.A5+1E5"),
        ("=Table1[A5]+Table1[[#This Row],[B5]]", "=Table1[A5]+Table1[[#This Row],[B5]]"),
        ("=IF(A5>=5,#N/A,#DIV/0!)", "=IF(A7>=5,#N/A,#DIV/0!)"),
        ("=SUM(A5#)+A0", "=SUM(A7#)+A0"),
        ("={1,2;3,4}*A5%", "={1,2;3,4}*A7%"),
        ("='A5'!name+A5:INDEX(A:A,6)", "='A5'!name+A7:INDEX(A:A,6)"),
    ],
)
def test_insert_rows_rewrites_formula(before: str, after: str) -> None:
    assert _rows(before, 5, 2) == after


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("=A3+A4+A6+A7", "=A3+#REF!+#REF!+A4"),
        ("=SUM(A1:A5)", "=SUM(A1:A3)"),
        ("=SUM(A5:A9)", "=SUM(A4:A6)"),
        ("=SUM(A1:A9)", "=SUM(A1:A6)"),
        ("=SUM(A4:A6)", "=SUM(#REF!)"),
        ("=SUM(4:5,2:8)", "=SUM(#REF!,2:5)"),
        ("=Data!$A$4", "=#REF!"),
    ],
)
def test_delete_rows_rewrites_formula(before: str, after: str) -> None:
    assert _rows(before, 4, -3) == after


def test_columns_rewrite_formula() -> None:
    assert _cols("=B1+$C$2+SUM(A:C)+SUM(2:3)", 2, 1) == "=C1+$D$2+SUM(A:D)+SUM(2:3)"
    assert _cols("=A1+B1+Z9+SUM($B:D)", 2, -1) == "=A1+#REF!+Y9+SUM($B:C)"
    assert _cols("=XFD1+SUM(A1:XFD1)", 2, 1) == "=#REF!+SUM(A1:XFD1)"


def test_quoted_sheet_title_and_home() -> None:
    shift = Shift("row", 1, 1)
    assert shift_formula("='It''s'!A1+A1", shift, "It's", "Other") == "='It''s'!A2+A1"
    assert shift_formula("Data!A1", shift, "Data", None, absolute_only=True) == "Data!A1"
    assert shift_formula("Data!$A$1:$B$2", shift, "Data", None, absolute_only=True) == (
        "Data!$A$2:$B$3"
    )


def test_removed_table_columns_become_errors() -> None:
    removed: dict[str, set[str] | None] = {"sales": {"q[1]"}, "gone": None}
    text = "=Sales[q'[1']]+Sales[[#This Row],[Q2]]+Gone[]+Other[q]"
    assert _cols(text, 9, -1, removed_columns=removed) == (
        "=#REF!+Sales[[#This Row],[Q2]]+#REF!+Other[q]"
    )


def test_shift_position_and_span_limits() -> None:
    assert Shift("row", 5, 1).position(MAX_ROW) is None
    assert Shift("col", 5, 1).position(MAX_COL - 1) == MAX_COL
    assert Shift("row", 5, 1).span(MAX_ROW, MAX_ROW) is None
    assert Shift("row", 5, -2).span(5, 6) is None


# -- calculation stays the same ---------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_results_are_unchanged_by_insertions(seed: int) -> None:
    """Random formulas on two sheets give the same values after random insertions."""
    rng = random.Random(seed)
    wb, ws = _wb()
    other = wb.create_sheet("My Calc")

    def ref() -> str:
        c1, c2 = sorted(rng.choices(range(1, 6), k=2))
        r1, r2 = sorted(rng.choices(range(1, 11), k=2))
        d = rng.choice(["", "$"])
        return f"{d}{get_column_letter(c1)}{d}{r1}:{get_column_letter(c2)}{d}{r2}"

    for i in range(1, 21):
        other.cell(i, 1).value = f"=SUM(Data!{ref()})+Data!{ref().split(':')[0]}*2"
        ws.cell(i, 8).value = f"=SUM({ref()})-MAX({ref()})+'My Calc'!A{i}"
    doc = XlsxDocument(wb, _reload(wb))
    before = doc.calculate()
    for _ in range(4):
        amount = rng.randint(1, 3)
        if rng.random() < 0.5:
            doc.insert_rows(rng.choice(["Data", "My Calc"]), rng.randint(1, 12), amount)
        else:
            doc.insert_cols("Data", rng.randint(1, 7), amount)
    after = doc.calculate()
    for sheet in before:
        assert list(before[sheet].values()) == list(after[sheet].values())
        assert all(isinstance(v, int | float) for v in after[sheet].values())


def test_delete_keeps_sums_of_surviving_rows() -> None:
    wb, ws = _wb(5, 1)
    ws["C1"] = "=SUM(A1:A5)"
    ws["C2"] = "=A3"
    doc = XlsxDocument(wb, _reload(wb))
    doc.delete_rows(0, 3)
    assert doc.calculate()["Data"] == {"C1": 101 + 201 + 401 + 501, "C2": "#REF!"}


# -- cells, merges and layout --------------------------------------------------------------


def test_cells_keep_style_comment_and_link() -> None:
    wb, ws = _wb(3, 2)
    other = wb.create_sheet("Index")
    ws["B3"].font = Font(bold=True)
    ws["B3"].comment = Comment("note", "me")
    ws["B3"].hyperlink = "https://example.com/"
    other["A1"].hyperlink = Hyperlink(ref="A1", location="Data!B3")
    other["A2"].hyperlink = Hyperlink(ref="A2", location="#Data!B3")
    edit.insert_rows(ws, 2, 2)
    edit.insert_cols(ws, 1)
    assert [other[c].hyperlink.location for c in ("A1", "A2")] == ["Data!C5", "#Data!C5"]
    ws = _reload(wb)["Data"]
    cell = ws["C5"]
    assert (cell.value, cell.font.bold, cell.comment.text) == (302, True, "note")
    assert (cell.hyperlink.ref, cell.hyperlink.target) == ("C5", "https://example.com/")
    assert ws["B3"].value is None and ws["B3"].hyperlink is None


def test_cell_stays_writable_when_merge_loses_its_corner() -> None:
    wb, ws = _wb(1, 1)
    ws.merge_cells("A1:B3")
    ws.merge_cells("D1:D2")
    edit.delete_rows(ws, 1)
    assert [str(r) for r in ws.merged_cells.ranges] == ["A1:B2"]
    ws["A1"] = "new"
    ws["D1"] = "free"
    again = _reload(wb)["Data"]
    assert (again["A1"].value, again["D1"].value) == ("new", "free")


def test_row_heights_and_hidden_rows_follow() -> None:
    wb, ws = _wb()
    ws.row_dimensions[3].height = 40
    ws.row_dimensions[5].hidden = True
    edit.insert_rows(ws, 2, 2)
    layout = XlsxDocument(wb, _reload(wb)).layout(0)
    assert (layout["row_heights"], layout["hidden_rows"]) == ({5: 40}, [7])
    edit.delete_rows(ws, 5, 2)
    layout = XlsxDocument(wb, _reload(wb)).layout(0)
    assert (layout["row_heights"], layout["hidden_rows"]) == ({}, [5])


def test_column_widths_and_hidden_columns_follow() -> None:
    wb, ws = _wb()
    ws.column_dimensions["B"].width = 30
    ws.column_dimensions.group("D", "F", hidden=True)
    edit.insert_cols(ws, 2)
    edit.insert_cols(ws, 6, 2)  # inside the hidden span E:G -> E, H:I
    doc = XlsxDocument(wb, _reload(wb))
    assert doc.layout(0)["column_widths"]["C"] == 30
    assert "B" not in doc.layout(0)["column_widths"]
    assert doc.layout(0)["hidden_columns"] == ["E", "H", "I"]
    edit.delete_cols(ws, 3, 3)
    layout = XlsxDocument(wb, _reload(wb)).layout(0)
    assert layout["hidden_columns"] == ["E", "F"]
    assert 30 not in layout["column_widths"].values()


def test_visible_column_span_grows() -> None:
    wb, ws = _wb()
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["B"].min, ws.column_dimensions["B"].max = 2, 4
    edit.insert_cols(ws, 3)
    widths = XlsxDocument(wb, _reload(wb)).layout(0)["column_widths"]
    assert {k for k, w in widths.items() if w == 20} == {"B", "C", "D", "E"}


@pytest.mark.parametrize(
    ("freeze", "call", "expected"),
    [
        ("C3", ("insert_rows", 1, 1), "C4"),
        ("C3", ("insert_rows", 3, 1), "C3"),
        ("C3", ("delete_rows", 1, 1), "C2"),
        ("C3", ("delete_rows", 1, 5), "C1"),
        ("C3", ("insert_cols", 2, 2), "E3"),
        ("A3", ("delete_rows", 1, 2), None),
        ("B1", ("delete_cols", 1, 1), None),
        (None, ("insert_rows", 1, 1), None),
    ],
)
def test_freeze_panes(freeze: str | None, call: tuple[str, int, int], expected: str | None) -> None:
    wb, ws = _wb()
    ws.freeze_panes = freeze
    getattr(edit, call[0])(ws, *call[1:])
    assert _reload(wb)["Data"].freeze_panes == expected


def test_print_settings_and_page_breaks() -> None:
    wb, ws = _wb()
    ws.print_area = "A1:C8"
    ws.print_title_rows = "1:2"
    ws.print_title_cols = "A:B"
    for row in (4, 6):
        ws.row_breaks.append(Break(id=row))
    ws.col_breaks.append(Break(id=2))
    edit.insert_rows(ws, 2)
    edit.insert_cols(ws, 1)
    again = _reload(wb)["Data"]
    assert again.print_area == "'Data'!$B$1:$D$9"
    assert (again.print_title_rows, again.print_title_cols) == ("$1:$3", "$B:$C")
    assert [b.id for b in again.row_breaks.brk] == [5, 7]
    assert [b.id for b in again.col_breaks.brk] == [3]
    edit.delete_rows(ws, 1, 6)
    assert [b.id for b in ws.row_breaks.brk] == [1]
    assert ws.print_title_rows is None
    edit.delete_cols(ws, 1, 4)
    assert ws.print_title_cols is None and not ws.print_area


def test_defined_names() -> None:
    wb, ws = _wb()
    other = wb.create_sheet("Other")
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$B$2:$B$6")
    wb.defined_names["Relative"] = DefinedName("Relative", attr_text="Data!B2")
    ws.defined_names["Local"] = DefinedName("Local", attr_text="Data!$A$4")
    other["A1"] = "=SUM(Total)"
    edit.insert_rows(ws, 3)
    again = _reload(wb)
    assert again.defined_names["Total"].attr_text == "Data!$B$2:$B$7"
    assert again.defined_names["Relative"].attr_text == "Data!B2"
    assert again["Data"].defined_names["Local"].attr_text == "Data!$A$5"
    edit.delete_rows(ws, 5)
    assert ws.defined_names["Local"].attr_text == "#REF!"


# -- rules -----------------------------------------------------------------------------


def test_conditional_formats() -> None:
    wb, ws = _wb()
    other = wb.create_sheet("Other")
    ws.conditional_formatting.add("B5:B9", FormulaRule(formula=["A5>$E$1"]))
    ws.conditional_formatting.add("D2:D3", FormulaRule(formula=["D2>1"]))
    scale = ColorScaleRule("num", "$E$1", "FF0000", None, None, None, "max", None, "00FF00")
    ws.conditional_formatting.add("C1:C9", scale)
    other.conditional_formatting.add("A1:A9", FormulaRule(formula=["A1>Data!A4"]))
    edit.insert_rows(ws, 1)
    found = {str(cf.sqref): cf.rules[0] for cf in _reload(wb)["Data"].conditional_formatting}
    assert found["B6:B10"].formula == ["A6>$E$2"]
    assert found["C2:C10"].colorScale.cfvo[0].val == "$E$2"
    edit.delete_rows(ws, 2, 5)  # the rule's first row, D's rule and the scale's reference
    again = _reload(wb)
    found = {str(cf.sqref): cf.rules[0] for cf in again["Data"].conditional_formatting}
    assert set(found) == {"B2:B5", "C2:C5"}
    assert found["B2:B5"].formula == ["A2>#REF!"]
    assert found["C2:C5"].colorScale.cfvo[0].val == "#REF!"
    (cf,) = again["Other"].conditional_formatting
    assert (str(cf.sqref), cf.rules[0].formula) == ("A1:A9", ["A1>#REF!"])


def test_data_validations() -> None:
    wb, ws = _wb()
    other = wb.create_sheet("Other")
    first = DataValidation(type="list", formula1="$E$1:$E$5", sqref="A2:A6")
    second = DataValidation(type="list", formula1='"A3,A4"', sqref="B3")
    third = DataValidation(type="whole", operator="between", formula1="C1", formula2="Data!C4")
    third.add("D1:D3")
    for dv in (first, second):
        ws.add_data_validation(dv)
    other.add_data_validation(third)
    edit.insert_rows(ws, 3)
    again = _reload(wb)
    rules = [(str(d.sqref), d.formula1) for d in again["Data"].data_validations.dataValidation]
    assert rules == [("A2:A7", "$E$1:$E$6"), ("B4", '"A3,A4"')]
    (dv,) = again["Other"].data_validations.dataValidation
    assert (dv.formula1, dv.formula2) == ("C1", "Data!C5")
    edit.delete_rows(ws, 4)
    assert [str(d.sqref) for d in ws.data_validations.dataValidation] == ["A2:A6"]


def test_malformed_rule_formula_is_kept() -> None:
    _, ws = _wb()
    ws.conditional_formatting.add("A1:A5", FormulaRule(formula=['"open']))
    edit.delete_rows(ws, 1)
    (cf,) = ws.conditional_formatting
    assert cf.rules[0].formula == ['"open']


# -- filters and tables ------------------------------------------------------------------


def test_auto_filter_rows_and_columns() -> None:
    wb, ws = _wb()
    doc = XlsxDocument(wb, _reload(wb))
    doc.set_auto_filter(0, "A2:D6", {"C": [303]})
    ws.auto_filter.sortState = SortState(ref="A3:D6", sortCondition=[SortCondition(ref="C3:C6")])
    doc.insert_rows(0, 1)
    doc.insert_cols(0, 2)
    found = doc.auto_filter(0)
    assert found == {"ref": "A3:E7", "columns": {"D": ["303"]}, "hidden_rows": [5, 6, 7]}
    assert ws.auto_filter.sortState.sortCondition[0].ref == "D4:D7"
    doc.delete_cols(0, 4)  # the filtered column: its rows become visible again
    assert doc.auto_filter(0) == {"ref": "A3:D7", "columns": {}, "hidden_rows": []}
    assert ws.auto_filter.sortState is None
    doc.delete_rows(0, 3)
    assert doc.auto_filter(0) is None


def _table(ws: Any, **kw: Any) -> Table:
    for i, name in enumerate(("Name", "Qty", "Price")):
        ws.cell(1, i + 1).value = name
    table = Table(displayName="Sales", ref="A1:C5", **kw)
    table._initialise_columns()
    for column, name in zip(table.tableColumns, ("Name", "Qty", "Price"), strict=True):
        column.name = name
    ws.add_table(table)
    return table


def test_table_grows_and_shrinks() -> None:
    wb, ws = _wb(5, 3)
    table = _table(ws)
    table.tableColumns[2].calculatedColumnFormula = TableFormula(attr_text="Data!$E$2*2")
    table.sortState = SortState(ref="A2:C5")
    ws["F1"] = "=SUM(Sales[Qty])+SUM(Sales[Price])"
    edit.insert_rows(ws, 3)
    edit.insert_cols(ws, 2, 2)
    again = _reload(wb)["Data"]
    loaded = again.tables["Sales"]
    assert (loaded.ref, loaded.autoFilter.ref) == ("A1:E6", "A1:E6")
    assert loaded.column_names == ["Name", "Column1", "Column2", "Qty", "Price"]
    assert len({c.id for c in loaded.tableColumns}) == 5
    assert [c.value for c in again[1]][:5] == loaded.column_names
    assert table.tableColumns[4].calculatedColumnFormula.attr_text == "Data!$G$2*2"
    assert table.sortState.ref == "A2:E6"
    edit.delete_cols(ws, 4)
    assert table.column_names == ["Name", "Column1", "Column2", "Price"]
    assert ws["G1"].value == "=SUM(#REF!)+SUM(Sales[Price])"
    edit.delete_cols(ws, 1, 4)
    assert not ws.tables
    assert ws["C1"].value == "=SUM(#REF!)+SUM(#REF!)"


def test_table_totals_row_and_filter() -> None:
    wb, ws = _wb(5, 3)
    table = _table(ws, totalsRowCount=1)
    table.autoFilter.ref = "A1:C4"
    table.autoFilter.add_filter_column(1, ["202"])
    ws.row_dimensions[3].hidden = True
    edit.insert_rows(ws, 5)
    assert (table.ref, table.autoFilter.ref) == ("A1:C6", "A1:C5")
    edit.delete_rows(ws, 6)
    assert (table.ref, table.autoFilter.ref, table.totalsRowCount) == ("A1:C5", "A1:C5", None)
    edit.delete_cols(ws, 2)
    assert not table.autoFilter.filterColumn and not ws.row_dimensions[3].hidden
    assert _reload(wb)["Data"].tables["Sales"].ref == "A1:B5"


def test_table_without_column_list_or_header() -> None:
    wb, ws = _wb(5, 3)
    ws.add_table(Table(displayName="T", ref="A1:C5", headerRowCount=0))
    edit.insert_cols(ws, 2)
    assert ws.tables["T"].ref == "A1:D5" and ws["B1"].value is None
    edit.delete_rows(ws, 1)
    assert ws.tables["T"].ref == "A1:D4"


def test_refused_edits_change_nothing() -> None:
    _, ws = _wb(5, 3)
    _table(ws)
    ws["H2"] = ArrayFormula("H2:H4", "=A2:A4*2")
    cases = [
        (edit.delete_rows, 1, 1, "header row"),
        (edit.delete_rows, 3, 1, "array formula"),
        (edit.insert_rows, 3, 1, "array formula"),
        (edit.insert_rows, 1, MAX_ROW - 2, "off the sheet"),
        (edit.insert_cols, 1, MAX_COL - 2, "off the sheet"),
    ]
    for call, at, amount, message in cases:
        with pytest.raises(ValueError, match=message):
            call(ws, at, amount)
    ws["H2"] = None
    with pytest.raises(ValueError, match="every data row"):
        edit.delete_rows(ws, 2, 4)
    assert ws.tables["Sales"].ref == "A1:C5"
    assert ws["A5"].value == 501


# -- array formulas, charts, pictures, pivot tables, scenarios ---------------------------------


def test_array_and_data_table_formulas() -> None:
    wb, ws = _wb()
    other = wb.create_sheet("Other")
    ws["G3"] = ArrayFormula("G3:G5", "=A3:A5*2")
    other["A1"] = ArrayFormula("A1", "=SUM(Data!A3:A5*2)")
    ws["H3"] = DataTableFormula("H3:H4", r1="A1", r2="A9")
    edit.insert_rows(ws, 2)
    assert (ws["G4"].value.ref, ws["G4"].value.text) == ("G4:G6", "=A4:A6*2")
    assert other["A1"].value.text == "=SUM(Data!A4:A6*2)"
    table = ws["H4"].value
    assert (table.ref, table.r1, table.r2) == ("H4:H5", "A1", "A10")
    edit.delete_rows(ws, 1)
    assert table.r1 == "#REF!"


def _picture() -> XlsxImage:
    data = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(data, "PNG")
    return XlsxImage(data)


def test_charts_on_every_sheet_and_anchors() -> None:
    wb, ws = _wb()
    other = wb.create_sheet("Other")
    sheet_chart = BarChart()
    sheet_chart.add_data(Reference(ws, range_string="Data!$B$1:$B$6"), titles_from_data=True)
    wb.create_chartsheet("Chart").add_chart(sheet_chart)
    for target in (ws, other):
        chart = BarChart()
        chart.add_data(Reference(ws, range_string="Data!$B$1:$B$6"), titles_from_data=True)
        chart.set_categories(Reference(ws, range_string="Data!$A$2:$A$6"))
        target.add_chart(chart, "G5")
    edit.insert_rows(ws, 3, 2)
    again = _reload(wb)
    for sheet in (again["Data"], again["Other"]):
        series = sheet._charts[0].series[0]
        assert series.val.numRef.f == "'Data'!$B$2:$B$8"
        assert series.cat.numRef.f == "'Data'!$A$2:$A$8"
        assert series.tx.strRef.f == "'Data'!B1"
    assert sheet_chart.series[0].val.numRef.f == "'Data'!$B$2:$B$8"
    assert again["Data"]._charts[0].anchor._from.row == 6
    assert again["Other"]._charts[0].anchor._from.row == 4


def test_picture_anchors() -> None:
    wb, ws = _wb()
    two = {"two": "twoCell", "one": "oneCell", "fixed": "absolute"}
    pictures = {}
    for name, mode in two.items():
        image = _picture()
        image.anchor = TwoCellAnchor(
            editAs=mode,
            _from=AnchorMarker(col=1, row=2, rowOff=5),
            to=AnchorMarker(col=3, row=6, rowOff=5),
        )
        pictures[name] = image
    single = _picture()
    single.anchor = OneCellAnchor(
        _from=AnchorMarker(col=1, row=4, rowOff=7), ext=XDRPositiveSize2D(9, 9)
    )
    text = _picture()
    text.anchor = "B5"
    for image in (*pictures.values(), single, text):
        ws.add_image(image)
    edit.insert_rows(ws, 5)
    rows = {k: (p.anchor._from.row, p.anchor.to.row) for k, p in pictures.items()}
    assert rows == {"two": (2, 7), "one": (2, 6), "fixed": (2, 6)}
    assert single.anchor._from.row == 5 and text.anchor == "B6"
    edit.insert_cols(ws, 1)
    assert pictures["one"].anchor.to.col == 4 and text.anchor == "C6"
    edit.delete_rows(ws, 4, 4)
    assert (single.anchor._from.row, single.anchor._from.rowOff) == (3, 0)
    assert text.anchor == "C4"
    assert len(_reload(wb)["Data"]._images) == 5


class _Pivot:
    """The parts of a pivot table that a structural edit touches."""

    def __init__(self, ref: str, source: str) -> None:
        self.location = type("Location", (), {"ref": ref})()
        sheet_source = WorksheetSource(ref=source, sheet="Data")
        self.cache = CacheDefinition(
            cacheSource=CacheSource(type="worksheet", worksheetSource=sheet_source),
            id=Relationship(type="x", Target="x").id,
        )


def test_pivot_tables() -> None:
    wb, ws = _wb()
    other = wb.create_sheet("Pivot")
    here, there = _Pivot("H3:J9", "A1:C10"), _Pivot("A3:B9", "A1:C10")
    there.cache = here.cache  # one shared cache must be shifted once
    ws._pivots.append(here)
    other._pivots.append(there)
    edit.insert_rows(ws, 2)
    assert here.location.ref == "H4:J10" and there.location.ref == "A3:B9"
    assert here.cache.cacheSource.worksheetSource.ref == "A1:C11"
    with pytest.raises(ValueError, match="pivot table"):
        edit.insert_rows(ws, 6)
    edit.delete_cols(ws, 8, 3)
    assert ws._pivots == []
    there.cache.cacheSource.worksheetSource = None
    edit.insert_rows(ws, 1)


def test_scenarios() -> None:
    _, ws = _wb()
    cells = [InputCells(r="B2", val="1"), InputCells(r="B4", val="2")]
    ws.scenarios.append(Scenario(name="s", inputCells=cells))
    edit.delete_rows(ws, 2)
    assert [c.r for c in ws.scenarios.scenario[0].inputCells] == ["B3"]


def test_split_pane_is_left_alone() -> None:
    _, ws = _wb()
    ws.freeze_panes = "B3"
    ws.sheet_view.pane.state = "split"
    edit.insert_rows(ws, 1)
    assert ws.sheet_view.pane.ySplit == 2


def test_file_round_trip(tmp_path: Path) -> None:
    wb, ws = _wb()
    ws["G1"] = "=SUM(A1:A10)"
    path = tmp_path / "book.xlsx"
    wb.save(path)
    from anydoc.formats.xlsx.handler import XlsxHandler

    doc = XlsxHandler().open(path)
    doc.insert_rows(0, 4, 2)
    doc.save(path)
    again = XlsxHandler().open(path)
    assert again.calculate()["Data"] == {"G1": sum(r * 100 + 1 for r in range(1, 11))}


@pytest.mark.parametrize(
    ("text", "rows", "cols", "expected"),
    [
        ("=A1+$B$2+C$3+$D4", 2, 1, "=B3+$B$2+D$3+$D6"),
        ("=SUM(A1:B2,'我的 表'!C3,Data!D4:E5)", 1, 1, "=SUM(B2:C3,'我的 表'!D4,Data!E5:F6)"),
        ("=SUM(A:B)+SUM($C:D)+SUM(2:3)", 1, 1, "=SUM(B:C)+SUM($C:E)+SUM(3:4)"),
        ("=S1:S3!A1+[1]Sheet1!A1", 0, 1, "=S1:S3!B1+[1]Sheet1!B1"),
        ('="A1"&LOG10(A1)&Rate_A1&T1[A1]', 1, 0, '="A1"&LOG10(A2)&Rate_A1&T1[A1]'),
        ("=ZZZ1+a1", 1, 1, "=ZZZ1+B2"),
        ("=A2+B1+1.5", -1, 0, "=A1+#REF!+1.5"),
        ("=A1:C3", 0, -1, "=#REF!"),
        (f"=A{MAX_ROW}+XFD1+$XFD1", 1, 1, "=#REF!+#REF!+$XFD2"),
        ("=A1", 0, 0, "=A1"),
    ],
)
def test_translate_formula(text: str, rows: int, cols: int, expected: str) -> None:
    assert translate_formula(text, rows, cols) == expected
