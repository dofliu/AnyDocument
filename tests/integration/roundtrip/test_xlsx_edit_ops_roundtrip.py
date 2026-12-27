"""Round-trip tests for XLSX edit operations (T103c): edit -> save -> reopen -> undo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.workbook.defined_name import DefinedName

import anydoc
from anydoc.formats.xlsx import XlsxDocument
from anydoc.server.edits import DocumentEditor
from tests.fixtures.generate import TABLE_ROWS, make_xlsx


def _session(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "成績單.xlsx"
    path.write_bytes(make_xlsx())
    return path


_BATCH = [
    {"op": "set_range", "params": {"top_left": "A5", "rows": [["黃大偉", "研發部", 95]]}},
    {"op": "set_cell", "params": {"cell": "E2", "value": "=AVERAGE(C2:C5)"}},
    {
        "op": "sort_range",
        "params": {"range": "A1:C5", "keys": [{"column": "C"}], "has_header": True},
    },
    {"op": "set_font", "params": {"range": "A1:C1", "bold": True}},
    {"op": "set_number_format", "params": {"range": "C2:C5", "format": "number"}},
    {"op": "merge_cells", "params": {"range": "A7:C7"}},
    {"op": "set_cell", "params": {"cell": "A7", "value": "合計"}},
    {"op": "freeze_panes", "params": {"cell": "A2"}},
    {"op": "set_auto_filter", "params": {"range": "A1:C5"}},
    {"op": "add_chart", "params": {"kind": "bar", "data": "C1:C5", "categories": "A2:A5"}},
    {
        "op": "add_data_validation",
        "params": {"range": "C2:C5", "kind": "decimal", "value": 0, "value2": 100},
    },
    {"op": "add_sheet", "params": {"title": "摘要"}},
    {"op": "set_cell", "params": {"sheet": "摘要", "cell": "A1", "value": "=MAX(成績!C2:C5)"}},
    {"op": "rename_sheet", "params": {"sheet": "成績", "title": "分數"}},
]


def test_edited_xlsx_reopens_with_all_changes(tmp_path: Path) -> None:
    path = _session(tmp_path)
    DocumentEditor(path, "xlsx").apply(_BATCH)
    doc = anydoc.open(path)
    assert isinstance(doc, XlsxDocument)
    try:
        assert [s.name for s in doc.sheets()] == ["分數", "備註", "摘要"]
        rows = doc.rows("分數")
        assert [r[2] for r in rows[1:5]] == [78, 85, 90, 95]
        assert rows[4][0] == "黃大偉"
        assert doc.cell_format("分數", "A1")["font"]["bold"] is True
        assert doc.cell_format("分數", "C2")["number_format"] == "0.00"
        assert doc.merged_cells("分數") == ["A7:C7"]
        assert doc.layout("分數")["freeze_panes"] == "A2"
        auto = doc.auto_filter("分數")
        assert auto is not None and auto["ref"] == "A1:C5"
        assert [c["kind"] for c in doc.charts("分數")] == ["bar"]
        assert len(doc.data_validations("分數")) == 1
        # Formulas follow the rename and are evaluated by the built-in engine.
        assert doc.native["摘要"]["A1"].value == "=MAX(分數!C2:C5)"
        assert doc.evaluate("=MAX(分數!C2:C5)") == 95
        assert doc.calculate()["分數"]["E2"] == sum(r[2] for r in TABLE_ROWS) / 4 + 95 / 4
        again = tmp_path / "again.xlsx"
        doc.save(again)
    finally:
        doc.close()
    assert load_workbook(again)["分數"]["A7"].value == "合計"


def test_undo_chain_returns_to_the_original(tmp_path: Path) -> None:
    path = _session(tmp_path)
    original = path.read_bytes()
    editor = DocumentEditor(path, "xlsx")
    editor.apply(_BATCH[:3])
    second = path.read_bytes()
    editor.apply(_BATCH[3:])
    assert editor.history().version == 2
    editor.undo()
    assert path.read_bytes() == second
    editor.undo()
    assert path.read_bytes() == original
    editor.redo()
    editor.redo()
    assert load_workbook(path).sheetnames == ["分數", "備註", "摘要"]


@pytest.mark.requires("libreoffice")
def test_libreoffice_recalculates_renamed_references(tmp_path: Path) -> None:
    """Formulas through the new sheet name and a defined name work in another application."""
    from anydoc.external.libreoffice import convert_with_libreoffice

    wb = Workbook()
    calc: Any = wb.active
    calc.title = "Calc"
    calc["A1"], calc["B1"] = "=SUM(Data!A1:A4)", "=SUM(Total)"
    data = wb.create_sheet("Data")
    for value in (1, 2, 4, 8):
        data.append([value])
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$4")
    path = tmp_path / "linked.xlsx"
    wb.save(path)
    DocumentEditor(path, "xlsx").apply(
        [{"op": "rename_sheet", "params": {"sheet": "Data", "title": "It's 資料"}}]
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    csv = convert_with_libreoffice(path, "csv", out_dir)
    assert csv.read_text(encoding="utf-8").strip() == "15,15"


@pytest.mark.requires("libreoffice")
def test_libreoffice_recalculates_after_sheet_deletion(tmp_path: Path) -> None:
    """Lost references are errors in another application and sheet spans still add up."""
    from anydoc.external.libreoffice import convert_with_libreoffice

    wb = Workbook()
    calc: Any = wb.active
    calc.title = "Calc"
    calc["A1"] = "=IF(ISERROR(SUM(Data!A1:A2)),-1,1)"
    calc["B1"] = "=IF(ISERROR(SUM(Total)),-1,1)"
    calc["C1"] = "=SUM(Data:Last!A1)"
    for value, title in enumerate(("Data", "Next", "Last"), 1):
        wb.create_sheet(title)["A1"] = value
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$2")
    path = tmp_path / "linked.xlsx"
    wb.save(path)
    DocumentEditor(path, "xlsx").apply(
        [
            {"op": "delete_sheet", "params": {"sheet": "Data"}},
            {"op": "add_sheet", "params": {"title": "Data"}},
        ]
    )
    assert load_workbook(path)["Calc"]["C1"].value == "=SUM(Next:Last!A1)"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    csv = convert_with_libreoffice(path, "csv", out_dir)
    assert csv.read_text(encoding="utf-8").strip() == "-1,-1,5"
