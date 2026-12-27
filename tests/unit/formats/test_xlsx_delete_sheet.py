"""Deleting a sheet turns every reference to it into ``#REF!`` (T204)."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.pivot import PivotSource
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.pivot.cache import CacheSource, Consolidation, RangeSet, WorksheetSource
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.table import Table, TableFormula

import anydoc
from anydoc.formats.xlsx import edit
from anydoc.formats.xlsx.handler import XlsxDocument
from anydoc.formats.xlsx.structure import delete_formula

TITLES = ("First", "Data", "Mid 1", "Last")


def _wb() -> tuple[Any, Any, Any]:
    wb = Workbook()
    data: Any = wb.active
    data.title = "Data"
    for value in (1, 2, 4, 8):
        data.append([value, value * 10])
    return wb, data, wb.create_sheet("Calc")


def _reload(wb: Any) -> Any:
    buffer = io.BytesIO()
    wb.save(buffer)
    return load_workbook(io.BytesIO(buffer.getvalue()))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("=Data!A1+data!$B$2*'Data'!C3", "=#REF!+#REF!*#REF!"),
        ("=SUM(Data!A1:B2,Data!$A:$B,Data!1:2)", "=SUM(#REF!,#REF!,#REF!)"),
        ("=Data!Name+Data!A1_x+Data!#REF!+Data!T[a b]", "=#REF!+#REF!+#REF!+#REF!"),
        ("=SUM(Data!A1:Data!B2)", "=SUM(#REF!)"),
        ("=SUM(A1:Data!B2,Name:Data!B2)", "=SUM(A1:#REF!,Name:#REF!)"),
        ("=SUM(Data!A1:LOG10(5))", "=SUM(#REF!:LOG10(5))"),
        ('="Data!A1 ""#REF!:#REF!"""&Data!A1', '="Data!A1 ""#REF!:#REF!"""&#REF!'),
        ("=[1]Data!A1+'[1]Data'!A1+'C:\\[b.xlsx]Data'!A1", None),
        ("=MyData!A1+'My Data'!A1+'It''s Data'!A1+Data+Data(1)+Data!Run(1)", None),
        ("=Other[Data]+[@Data]+[[#This Row],[Data]]+A1+#REF!", None),
    ],
)
def test_delete_formula(before: str, after: str | None) -> None:
    assert delete_formula(before, "Data", TITLES) == (after or before)


@pytest.mark.parametrize(
    ("before", "sheet", "after"),
    [
        ("=SUM(First:Last!A1:B2)", "First", "=SUM(Data:Last!A1:B2)"),
        ("=SUM(First:Last!A1)", "Last", "=SUM('First:Mid 1'!A1)"),
        ("=SUM(Last:First!A1)", "First", "=SUM(Last:Data!A1)"),
        ("=SUM(First:Last!A1)", "Data", "=SUM(First:Last!A1)"),
        ("=SUM('Data:Mid 1'!A1)", "Mid 1", "=SUM(Data!A1)"),
        ("=SUM('Data:Mid 1'!A1)", "Data", "=SUM('Mid 1'!A1)"),
        ("=SUM(Data:Data!A1)", "Data", "=SUM(#REF!)"),
        ("=SUM('Data:Gone'!A1)", "Data", "=SUM(#REF!)"),
    ],
)
def test_sheet_spans_shrink(before: str, sheet: str, after: str) -> None:
    assert delete_formula(before, sheet, TITLES) == after


def test_tables_of_the_deleted_sheet() -> None:
    before = '=SUM(Sales[Qty],sales[[#All],[Qty]],Sales)+Sales2[Qty]+Sales(1)&"Sales"'
    after = '=SUM(#REF!,#REF!,#REF!)+Sales2[Qty]+Sales(1)&"Sales"'
    assert delete_formula(before, "Data", TITLES, {"sales"}) == after


def test_cell_formulas_and_defined_names() -> None:
    wb, data, calc = _wb()
    data.add_table(Table(displayName="Sales", ref="A1:B4"))
    data.defined_names["Own"] = DefinedName("Own", attr_text="Data!$A$1")
    calc["A1"] = "=SUM(Data!A1:A4)+B1"
    calc["A2"] = "text Data!A1"
    calc["A3"] = ArrayFormula("A3:A6", "=Data!A1:A4*2")
    calc["A7"] = "=SUM(Sales[x])+Data!Own"
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$4,Calc!$B$1")
    calc.defined_names["Local"] = DefinedName("Local", attr_text="Data!$A$1")
    edit.delete_sheet(wb, "Data")
    wb = _reload(wb)
    calc = wb["Calc"]
    assert calc["A1"].value == "=SUM(#REF!)+B1"
    assert calc["A2"].value == "text Data!A1"
    assert (calc["A3"].value.ref, calc["A3"].value.text) == ("A3:A6", "=#REF!*2")
    assert calc["A7"].value == "=SUM(#REF!)+#REF!"
    assert {n: d.attr_text for n, d in wb.defined_names.items()} == {"Total": "#REF!,Calc!$B$1"}
    assert {n: d.attr_text for n, d in calc.defined_names.items()} == {"Local": "#REF!"}


def test_conditional_formats_validations_and_tables() -> None:
    wb, _, calc = _wb()
    calc.conditional_formatting.add("A1:A9", FormulaRule(formula=["A1>Data!$A$1"]))
    scale = ColorScaleRule(
        start_type="formula", start_value="Data!$A$1", start_color="FF0000",
        end_type="max", end_color="00FF00",
    )  # fmt: skip
    calc.conditional_formatting.add("B1:B9", scale)
    calc.add_data_validation(DataValidation(type="list", formula1="Data!$A$1:$A$4", sqref="C1"))
    calc.append(["K", "V"])
    calc.append([1, 2])
    table = Table(displayName="T", ref=f"A{calc.max_row - 1}:B{calc.max_row}")
    table._initialise_columns()
    for column, name in zip(table.tableColumns, "KV", strict=True):
        column.name = name
    table.tableColumns[1].calculatedColumnFormula = TableFormula(attr_text="Data!$A$1*2")
    calc.add_table(table)
    edit.delete_sheet(wb, 0)
    calc = _reload(wb)["Calc"]
    rules = {str(cf.sqref): cf.rules[0] for cf in calc.conditional_formatting}
    assert rules["A1:A9"].formula == ["A1>#REF!"]
    point = rules["B1:B9"].colorScale.cfvo[0]
    assert (point.type, point.val) == ("formula", "#REF!")
    assert calc.data_validations.dataValidation[0].formula1 == "#REF!"
    assert calc.tables["T"].tableColumns[1].calculatedColumnFormula.attr_text == "#REF!*2"


def test_charts_on_sheets_and_chartsheets() -> None:
    wb, data, calc = _wb()
    for sheet, source in ((calc, "[b.xlsx]Data!P"), (wb.create_chartsheet("Chart"), "Calc!P")):
        chart = BarChart()
        chart.add_data(Reference(data, min_col=2, min_row=1, max_row=4), titles_from_data=True)
        chart.set_categories(Reference(calc, min_col=1, min_row=2, max_row=4))
        chart.pivotSource = PivotSource(name=source, fmtId=0)
        sheet.add_chart(chart)
    edit.delete_sheet(wb, "Data")
    assert calc._charts[0].pivotSource is None  # its pivot table is gone
    assert wb["Chart"]._charts[0].pivotSource.name == "Calc!P"
    wb = _reload(wb)
    for sheet in (wb["Calc"], wb["Chart"]):
        series = sheet._charts[0].ser[0]
        assert (series.tx.strRef.f, series.val.numRef.f) == ("#REF!", "#REF!")
        assert series.cat.numRef.f == "'Calc'!$A$2:$A$4"


def test_hyperlinks() -> None:
    wb, _, calc = _wb()
    locations = ["Data!A1", "'Data'!A1", "Calc!A1", "Other Data!A1"]
    for row, location in enumerate(locations, 1):
        calc.cell(row, 1, "in").hyperlink = Hyperlink(ref=f"A{row}", location=location)
        calc.cell(row, 2, "target").hyperlink = f"#{location}"
    calc["C1"] = "web"
    calc["C1"].hyperlink = "https://example.com/#Data!A1"
    wb = _reload(wb)  # links read from a file carry a relationship id
    edit.delete_sheet(wb, "Data")
    calc = _reload(wb)["Calc"]
    found = [calc.cell(row, 1).hyperlink.location for row in range(1, 5)]
    assert found == ["#REF!", "#REF!", "Calc!A1", "Other Data!A1"]
    links = [calc.cell(row, 2).hyperlink for row in range(1, 5)]
    assert [(link.location, link.target) for link in links] == [
        ("#REF!", None),
        ("#REF!", None),
        (None, "#Calc!A1"),
        (None, "#Other Data!A1"),
    ]
    assert calc["C1"].hyperlink.target == "https://example.com/#Data!A1"


def test_link_with_unquoted_name() -> None:
    wb, _, calc = _wb()
    wb.create_sheet("My Data")
    calc["A1"] = "x"
    calc["A1"].hyperlink = Hyperlink(ref="A1", location="My Data!B2")
    edit.delete_sheet(wb, "My Data")
    assert calc["A1"].hyperlink.location == "#REF!"


def test_pivot_sources() -> None:
    wb, data, calc = _wb()
    data.add_table(Table(displayName="Sales", ref="A1:B4"))
    ranges = [RangeSet(ref="A1:B4", sheet=name) for name in ("Data", "Calc")]
    sources = [
        CacheSource(type="worksheet", worksheetSource=WorksheetSource(ref="A1:B4", sheet="data")),
        CacheSource(type="worksheet", worksheetSource=WorksheetSource(name="Sales")),
        CacheSource(type="worksheet", worksheetSource=WorksheetSource(name="Total")),
        CacheSource(type="consolidation", consolidation=Consolidation(rangeSets=ranges)),
    ]
    calc._pivots = [SimpleNamespace(cache=SimpleNamespace(cacheSource=s)) for s in sources]
    edit.delete_sheet(wb, "Data")
    assert sources[0].worksheetSource.sheet == "#REF!"
    assert [s.worksheetSource.name for s in sources[1:3]] == ["#REF!", "Total"]
    assert [r.sheet for r in sources[3].consolidation.rangeSets] == ["#REF!", "Calc"]


def test_last_visible_sheet_is_kept() -> None:
    wb, _, calc = _wb()
    calc["A1"] = "=Data!A1"
    calc.sheet_state = "hidden"
    with pytest.raises(ValueError, match="only visible sheet"):
        edit.delete_sheet(wb, "Data")
    assert (wb.sheetnames, calc["A1"].value) == (["Data", "Calc"], "=Data!A1")


def test_new_sheet_does_not_revive_references(tmp_path: Path) -> None:
    wb, _, calc = _wb()
    for title in ("S1", "S2", "S3"):
        wb.create_sheet(title)["A1"] = 5
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$4")
    calc["A1"], calc["A2"], calc["A3"] = "=SUM(Data!A1:A4)", "=SUM(Total)", "=S2!A1"
    path = tmp_path / "book.xlsx"
    wb.save(path)
    doc = anydoc.open(path)
    assert isinstance(doc, XlsxDocument)
    doc.delete_sheet("Data")
    doc.add_sheet("Data")
    doc.set_cell("Data", "A1", 9)
    doc.save(path)
    doc = anydoc.open(path)
    assert isinstance(doc, XlsxDocument)
    results = doc.calculate()["Calc"]
    assert {k: str(v) for k, v in results.items()} == {"A1": "#REF!", "A2": "#REF!", "A3": "5"}
