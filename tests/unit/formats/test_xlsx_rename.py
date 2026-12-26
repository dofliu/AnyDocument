"""Renaming a sheet updates every reference to it in the workbook (T203)."""

from __future__ import annotations

import io
from pathlib import Path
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
from anydoc.formats.xlsx.structure import rename_formula

TITLES = ("Data", "Other", "Last")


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
        ("=Data!A1+data!$B$2+'Data'!C3", "='N w'!A1+'N w'!$B$2+'N w'!C3"),
        ("=SUM(Data!A:A,Data!1:2)+Data!Name", "=SUM('N w'!A:A,'N w'!1:2)+'N w'!Name"),
        ("=Data!A1:Data!B2+Data!#REF!", "='N w'!A1:'N w'!B2+'N w'!#REF!"),
        ("=A1:Data!B2+MyName:Data!B2", "=A1:'N w'!B2+MyName:'N w'!B2"),
        ("=SUM(Data:Last!A1,Other:Data!A1)", "=SUM('N w:Last'!A1,'Other:N w'!A1)"),
        ("=SUM('Data:Last'!A1)", "=SUM('N w:Last'!A1)"),
        ('="Data!A1 ""Data!A1"""&Data!A1', '="Data!A1 ""Data!A1"""&\'N w\'!A1'),
        ("=[1]Data!A1+'[1]Data'!A1+'C:\\[b.xlsx]Data'!A1", None),
        ("=MyData!A1+Data.x!A1+'My Data'!A1+'It''s Data'!A1+Other:Last!A1", None),
        ("=Table1[Data]+Table1[[#This Row],[Data]]+[@Data]+Data+Data(1)+#REF!", None),
    ],
)
def test_rename_formula(before: str, after: str | None) -> None:
    assert rename_formula(before, "Data", "N w", TITLES) == (after or before)


def test_rename_formula_quotes_only_when_needed() -> None:
    assert rename_formula("='It''s'!A1+Its!A1", "It's", "資料") == "=資料!A1+Its!A1"
    assert rename_formula("=Data!A1", "Data", "It's") == "='It''s'!A1"
    assert rename_formula("=Data!A1", "Data", "Q1") == "='Q1'!A1"
    assert rename_formula("=SUM('A b:Data'!A1)", "A b", "Ab", TITLES) == "=SUM(Ab:Data!A1)"
    assert rename_formula("=Data!A1", "Data", "a 1") == "='a 1'!A1"


def test_cell_formulas_and_defined_names() -> None:
    wb, data, calc = _wb()
    calc["A1"] = "=SUM(Data!A1:A4)"
    calc["A2"] = "text Data!A1"
    calc["A3"] = ArrayFormula("A3:A6", "=Data!A1:A4*2")
    data["D1"] = "=Data!A1"
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$4,Data!$B$1")
    calc.defined_names["Local"] = DefinedName("Local", attr_text="Data!$A$1")
    data.print_area = "A1:B2"
    data.print_title_rows = "1:1"
    data.auto_filter.ref = "A1:B4"
    edit.rename_sheet(wb, "Data", "New Data")
    wb = _reload(wb)
    calc, data = wb["Calc"], wb["New Data"]
    assert calc["A1"].value == "=SUM('New Data'!A1:A4)"
    assert calc["A2"].value == "text Data!A1"
    assert (calc["A3"].value.ref, calc["A3"].value.text) == ("A3:A6", "='New Data'!A1:A4*2")
    assert data["D1"].value == "='New Data'!A1"
    assert wb.defined_names["Total"].attr_text == "'New Data'!$A$1:$A$4,'New Data'!$B$1"
    assert calc.defined_names["Local"].attr_text == "'New Data'!$A$1"
    assert data.print_area == "'New Data'!$A$1:$B$2"
    assert data.print_title_rows == "$1:$1"
    assert data.auto_filter.ref == "A1:B4"


def test_conditional_formats_validations_and_tables() -> None:
    wb, _, calc = _wb()
    calc.conditional_formatting.add("A1:A9", FormulaRule(formula=["A1>Data!$A$1"]))
    scale = ColorScaleRule(
        start_type="formula", start_value="Data!$A$1", start_color="FF0000",
        end_type="max", end_color="00FF00",
    )  # fmt: skip
    calc.conditional_formatting.add("B1:B9", scale)
    listed = DataValidation(type="list", formula1="Data!$A$1:$A$4", sqref="C1:C9")
    between = DataValidation(type="whole", formula1="Data!$A$1", formula2="Data!$A$2", sqref="D1")
    calc.add_data_validation(listed)
    calc.add_data_validation(between)
    calc.append(["K", "V"])
    calc.append([1, 2])
    row = calc.max_row
    table = Table(displayName="T", ref=f"A{row - 1}:B{row}")
    table._initialise_columns()
    for column, name in zip(table.tableColumns, "KV", strict=True):
        column.name = name
    table.tableColumns[1].calculatedColumnFormula = TableFormula(attr_text="Data!$A$1*2")
    calc.add_table(table)
    edit.rename_sheet(wb, 0, "New Data")
    calc = _reload(wb)["Calc"]
    rules = {str(cf.sqref): cf.rules[0] for cf in calc.conditional_formatting}
    assert rules["A1:A9"].formula == ["A1>'New Data'!$A$1"]
    point = rules["B1:B9"].colorScale.cfvo[0]
    assert (point.type, point.val) == ("formula", "'New Data'!$A$1")
    found = {str(d.sqref): (d.formula1, d.formula2) for d in calc.data_validations.dataValidation}
    assert found == {
        "C1:C9": ("'New Data'!$A$1:$A$4", None),
        "D1": ("'New Data'!$A$1", "'New Data'!$A$2"),
    }
    formula = calc.tables["T"].tableColumns[1].calculatedColumnFormula
    assert formula.attr_text == "'New Data'!$A$1*2"


def test_charts_on_sheets_and_chartsheets() -> None:
    wb, data, calc = _wb()
    for sheet in (calc, wb.create_chartsheet("Chart")):
        chart = BarChart()
        chart.add_data(Reference(data, min_col=2, min_row=1, max_row=4), titles_from_data=True)
        chart.set_categories(Reference(data, min_col=1, min_row=2, max_row=4))
        sheet.add_chart(chart)
    edit.rename_sheet(wb, "Data", "New Data")
    wb = _reload(wb)
    for sheet in (wb["Calc"], wb["Chart"]):
        series = sheet._charts[0].ser[0]
        assert series.tx.strRef.f == "'New Data'!B1"
        assert series.val.numRef.f == "'New Data'!$B$2:$B$4"
        assert series.cat.numRef.f == "'New Data'!$A$2:$A$4"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("[Book.xlsx]Data!Pivot1", "[Book.xlsx]It's new!Pivot1"),
        ("[Book.xlsx]'Data'!Pivot1", "[Book.xlsx]'It''s new'!Pivot1"),
        ("Data!Pivot1", "It's new!Pivot1"),
        ("[Data]Other!Pivot1", "[Data]Other!Pivot1"),
        ("Data", "Data"),
    ],
)
def test_pivot_chart_source(before: str, after: str) -> None:
    wb, data, calc = _wb()
    chart = BarChart()
    chart.add_data(Reference(data, min_col=2, min_row=1, max_row=4))
    chart.pivotSource = PivotSource(name=before, fmtId=0)
    calc.add_chart(chart)
    edit.rename_sheet(wb, "Data", "It's new")
    assert calc._charts[0].pivotSource.name == after


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Data!A1", "'New Data'!A1"),
        ("#'Data'!A1", "#'New Data'!A1"),
        ("Other Data!A1", "Other Data!A1"),
        ("Data", "Data"),
    ],
)
def test_hyperlinks(before: str, after: str) -> None:
    wb, _, calc = _wb()
    calc["A1"], calc["A2"], calc["A3"] = "in", "target", "web"
    calc["A1"].hyperlink = Hyperlink(ref="A1", location=before)
    calc["A2"].hyperlink = "#" + before.removeprefix("#")
    calc["A3"].hyperlink = "https://example.com/#Data!A1"
    edit.rename_sheet(wb, "Data", "New Data")
    calc = _reload(wb)["Calc"]
    assert calc["A1"].hyperlink.location == after
    assert calc["A2"].hyperlink.target == "#" + after.removeprefix("#")
    assert calc["A3"].hyperlink.target == "https://example.com/#Data!A1"


def test_link_with_unquoted_name() -> None:
    wb, _, calc = _wb()
    edit.rename_sheet(wb, "Data", "My Data")
    calc["A1"] = "x"
    calc["A1"].hyperlink = Hyperlink(ref="A1", location="My Data!B2")
    edit.rename_sheet(wb, "My Data", "Plain")
    assert calc["A1"].hyperlink.location == "Plain!B2"


def test_pivot_sources() -> None:
    wb, _, calc = _wb()

    class Cache:
        def __init__(self, source: CacheSource) -> None:
            self.cacheSource = source

    class Pivot:
        def __init__(self, source: CacheSource) -> None:
            self.cache = Cache(source)

    ranges = [RangeSet(ref="A1:B4", sheet=name) for name in ("Data", "Calc")]
    sources = [
        CacheSource(type="worksheet", worksheetSource=WorksheetSource(ref="A1:B4", sheet="data")),
        CacheSource(type="worksheet", worksheetSource=WorksheetSource(name="Total")),
        CacheSource(type="consolidation", consolidation=Consolidation(rangeSets=ranges)),
    ]
    calc._pivots = [Pivot(source) for source in sources]
    edit.rename_sheet(wb, "Data", "New Data")
    assert sources[0].worksheetSource.sheet == "New Data"
    assert sources[1].worksheetSource.sheet is None
    assert [r.sheet for r in sources[2].consolidation.rangeSets] == ["New Data", "Calc"]


def test_case_only_rename_and_name_clashes() -> None:
    wb, _, calc = _wb()
    calc["A1"] = "=Data!A1"
    edit.rename_sheet(wb, "Data", "DATA")
    assert wb.sheetnames == ["DATA", "Calc"]
    assert calc["A1"].value == "=DATA!A1"
    wb.create_chartsheet("Chart")
    with pytest.raises(ValueError, match="already exists"):
        edit.rename_sheet(wb, "DATA", "chart")
    assert calc["A1"].value == "=DATA!A1"


def test_results_survive_rename(tmp_path: Path) -> None:
    wb, _, calc = _wb()
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$4")
    calc["A1"], calc["A2"] = "=SUM(Data!A1:A4)", "=SUM(Total)"
    path = tmp_path / "book.xlsx"
    wb.save(path)
    doc = anydoc.open(path)
    assert isinstance(doc, XlsxDocument)
    for title in ("New Data", "2026", "It's", "資料", "Data"):
        doc.rename_sheet(0, title)
        doc.save(path)
        doc = anydoc.open(path)
        assert isinstance(doc, XlsxDocument)
        assert doc.calculate()["Calc"] == {"A1": 15, "A2": 15}, title
