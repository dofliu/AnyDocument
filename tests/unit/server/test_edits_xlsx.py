"""Unit tests for XLSX edit operations (T103c)."""

from __future__ import annotations

from datetime import datetime, time
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

import anydoc
from anydoc.formats.xlsx import XlsxDocument
from anydoc.server.edits import (
    MAX_XLSX_CELLS,
    DocumentEditor,
    InvalidOperationError,
    editable_formats,
    operation_specs,
)
from tests.fixtures.generate import BODY, TABLE_HEADER, TABLE_ROWS, make_xlsx


def _xlsx(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir(exist_ok=True)
    path = folder / "book.xlsx"
    path.write_bytes(make_xlsx())
    return path


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _apply(path: Path, *ops: dict[str, Any]) -> None:
    DocumentEditor(path, "xlsx").apply(list(ops))


def _open(path: Path) -> XlsxDocument:
    doc = anydoc.open(path)
    assert isinstance(doc, XlsxDocument)
    return doc


def _rows(path: Path, sheet: int | str = 0) -> list[list[Any]]:
    doc = _open(path)
    try:
        return doc.rows(sheet)
    finally:
        doc.close()


def _invalid(path: Path, *ops: dict[str, Any], match: str | None = None) -> None:
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=match):
        _apply(path, *ops)
    assert path.read_bytes() == before


# -- registry -------------------------------------------------------------------------


def test_xlsx_is_editable_and_lists_operations() -> None:
    assert {"pdf", "docx", "xlsx"} <= set(editable_formats())
    names = {spec.name for spec in operation_specs("xlsx")}
    assert {
        "set_cell",
        "set_range",
        "clear_range",
        "move_range",
        "copy_formats",
        "add_sheet",
        "delete_sheet",
        "rename_sheet",
        "copy_sheet",
        "move_sheet",
        "insert_rows",
        "delete_rows",
        "insert_cols",
        "delete_cols",
        "merge_cells",
        "unmerge_cells",
        "set_number_format",
        "set_font",
        "set_fill",
        "set_alignment",
        "set_border",
        "set_column_width",
        "set_row_height",
        "freeze_panes",
        "sort_range",
        "remove_duplicates",
        "set_auto_filter",
        "clear_auto_filter",
        "add_chart",
        "add_conditional_format",
        "add_data_validation",
        "pivot_table",
    } <= names
    for spec in operation_specs("xlsx"):
        assert spec.format == "xlsx" and spec.description
        schema = spec.schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False


def test_range_parameter_uses_json_name_range() -> None:
    spec = {s.name: s for s in operation_specs("xlsx")}["set_number_format"]
    schema = spec.schema()
    assert set(schema["properties"]) == {"sheet", "range", "format"}
    assert set(schema["required"]) == {"range", "format"}


# -- cells and ranges -----------------------------------------------------------------


def test_set_cell_values_and_formula(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("set_cell", cell="A5", value="黃大偉"),
        _op("set_cell", cell="C5", value=88.5),
        _op("set_cell", cell="D1", value=True),
        _op("set_cell", cell="E3", value="=SUM(C2:C4)"),
        _op("set_cell", sheet="備註", cell="A1", value=None),
    )
    wb = load_workbook(path)
    ws = wb["成績"]
    assert ws["A5"].value == "黃大偉" and ws["C5"].value == 88.5
    assert ws["D1"].value is True
    assert ws["E3"].value == "=SUM(C2:C4)"
    assert wb["備註"]["A1"].value is None


def test_set_range_and_clear_range(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(path, _op("set_range", top_left="G1", rows=[["甲", 1], ["乙", 2, "x"]]))
    ws = load_workbook(path)["成績"]
    assert [[c.value for c in r] for r in ws["G1:I2"]] == [["甲", 1, None], ["乙", 2, "x"]]
    _apply(path, _op("clear_range", range="G1:I2"))
    ws = load_workbook(path)["成績"]
    assert all(c.value is None for r in ws["G1:I2"] for c in r)


def test_set_range_with_source_and_typed_values(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    typed = [
        {"type": "text", "value": "=A1"},
        {"type": "date", "value": "2026-01-05T00:00:00"},
        {"type": "date", "value": "2026-01-05T08:30:00"},
        {"type": "date", "value": "08:30:00"},
        "=C2*2",
    ]
    _apply(path, _op("set_range", top_left="G3", rows=[typed], source="D2:H2"))
    row = next(iter(load_workbook(path)["成績"]["G3:K3"]))
    assert [c.data_type for c in row] == ["s", "d", "d", "d", "f"]
    assert row[0].value == "=A1" and row[4].value == "=F3*2"
    assert row[1].number_format == "yyyy-mm-dd"
    assert row[1].value == datetime(2026, 1, 5)
    assert row[2].value == datetime(2026, 1, 5, 8, 30) and row[3].value == time(8, 30)


@pytest.mark.parametrize("value", ["", "昨天", "2026-13-01", "2026-01-05T00:00:00+08:00", "08:30Z"])
def test_set_range_rejects_invalid_dates(tmp_path: Path, value: str) -> None:
    rows = [[{"type": "date", "value": value}]]
    _invalid(_xlsx(tmp_path), _op("set_range", rows=rows), match="invalid date or time")


def test_set_range_rejects_an_unusable_source(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_range", rows=[["=A1"]], source="A1:"), match="source")
    _invalid(path, _op("set_range", rows=[["=A1"]], source="A:B"), match="Invalid cell reference")


def test_move_range(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("set_range", top_left="G1", rows=[[1], [2], ["=G1+G2"]]),
        _op("set_font", range="G1", bold=True),
        _op("add_sheet", title="另一頁"),
    )
    _apply(path, _op("move_range", range="G1:G2", top_left="B2", to_sheet="另一頁"))
    wb = load_workbook(path)
    assert wb["成績"]["G1"].value is None and wb["成績"]["G3"].value == "=另一頁!B2+另一頁!B3"
    assert wb["另一頁"]["B2"].value == 1 and wb["另一頁"]["B2"].font.bold
    _apply(path, _op("move_range", sheet="另一頁", range="B:B", top_left="D1"))
    assert load_workbook(path)["成績"]["G3"].value == "=另一頁!D2+另一頁!D3"


def test_move_range_is_validated(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("move_range", range="A1"), match="top_left")
    _invalid(path, _op("move_range", range="A1:", top_left="B1"), match="range")
    _invalid(path, _op("move_range", range="A1:ZZ1000", top_left="B1"), match="spans more than")
    _invalid(path, _op("move_range", range="A:B", top_left="C2"), match="does not fit")
    _invalid(path, _op("move_range", range="A1", top_left="B1", to_sheet="無"), match="無")


def test_copy_formats(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("set_range", top_left="G1", rows=[["標題", None], [0.5, 1]]),
        _op("set_font", range="G1", bold=True),
        _op("set_number_format", range="G2:H2", format="percent"),
        _op("merge_cells", range="G1:H1"),
        _op("add_sheet", title="123"),
    )
    # As pasting does: the formatting first, then the values into the new merged ranges.
    _apply(
        path,
        _op("copy_formats", range="G1:H2", to="B2:C5", to_sheet="123"),
        _op("set_range", sheet="123", top_left="B2", rows=[["a", None], [1, 2]] * 2),
    )
    ws = load_workbook(path)["123"]
    assert sorted(r.coord for r in ws.merged_cells.ranges) == ["B2:C2", "B4:C4"]
    assert ws["B4"].font.bold and ws["B4"].value == "a"
    assert (ws["C5"].value, ws["C5"].number_format) == (2, "0%")


def test_copy_formats_is_validated(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("copy_formats", range="A1"), match="to")
    _invalid(path, _op("copy_formats", range="A1:ZZ1000", to="A1"), match="spans more than")
    _invalid(path, _op("copy_formats", range="A1", to="A1:ZZ1000"), match="spans more than")
    _invalid(path, _op("copy_formats", range="A1:A2", to="C1:C3"), match="whole number")
    _invalid(path, _op("copy_formats", range="A1", to="C:C"), match="Invalid cell reference")
    _invalid(path, _op("copy_formats", range="A1", to="B1", to_sheet="無"), match="無")


def test_set_range_limits_are_validated(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_range", rows=[]), match="rows")
    big = [[0] * 1000 for _ in range(MAX_XLSX_CELLS // 1000 + 1)]
    _invalid(path, _op("set_range", rows=big), match="at most")


@pytest.mark.parametrize(
    "ref",
    [
        "A0",
        "XFE1",
        "A1048577",
        "1A",
        "A1:",
        "A1:B",
        "Sheet1!A1",
        "",
        "A1;B2",
        "A:XFE",
        "0:3",
        "1:1048577",
        "A1:XFE2",
    ],
)
def test_invalid_cell_references_rejected(tmp_path: Path, ref: str) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_fill", range=ref, color="FF0000"))


def test_unknown_sheet_is_invalid_operation(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_cell", sheet="不存在", cell="A1", value=1), match="operations\\[0\\]")
    _invalid(path, _op("set_cell", sheet=9, cell="A1", value=1), match="No such sheet")


def test_unknown_parameter_rejected(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_fill", cell_range="A1", color="FF0000"), match="cell_range")


# -- sheets -----------------------------------------------------------------------------


def test_sheet_management(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("add_sheet", title="摘要", index=0),
        _op("copy_sheet", sheet="成績", title="成績 (2)"),
        _op("rename_sheet", sheet="備註", title="說明"),
        _op("move_sheet", sheet="說明", index=1),
        _op("set_sheet_state", sheet="成績 (2)", state="hidden"),
    )
    wb = load_workbook(path)
    assert wb.sheetnames == ["摘要", "說明", "成績", "成績 (2)"]
    assert wb["成績 (2)"].sheet_state == "hidden"
    assert wb["成績 (2)"]["A2"].value == TABLE_ROWS[0][0]
    _apply(path, _op("delete_sheet", sheet="摘要"))
    assert load_workbook(path).sheetnames == ["說明", "成績", "成績 (2)"]


def test_rename_sheet_rewrites_formula_references(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("set_cell", sheet="備註", cell="B1", value="=成績!C2*2"),
        _op("rename_sheet", sheet="成績", title="分數表"),
    )
    assert load_workbook(path)["備註"]["B1"].value == "=分數表!C2*2"


def test_sheet_errors(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("add_sheet", title="成績"), match="already exists")
    _invalid(path, _op("add_sheet", title="a/b"), match="forbidden")
    _invalid(path, _op("add_sheet", title="x" * 32), match="title")
    _invalid(path, _op("move_sheet", sheet=0, index=5), match="out of range")
    _invalid(path, _op("delete_sheet"), match="sheet")
    _invalid(
        path,
        _op("delete_sheet", sheet=0),
        _op("delete_sheet", sheet=0),
        match="only sheet",
    )
    _invalid(
        path,
        _op("set_sheet_state", sheet=0, state="hidden"),
        _op("set_sheet_state", sheet=1, state="veryHidden"),
        match="visible",
    )


# -- rows and columns -----------------------------------------------------------------


def test_insert_and_delete_rows_and_columns(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("insert_rows", at=2, amount=2),
        _op("insert_cols", at="B"),
    )
    rows = _rows(path)
    assert rows[0][:4] == [TABLE_HEADER[0], None, TABLE_HEADER[1], TABLE_HEADER[2]]
    assert rows[1] == [None] * len(rows[1]) and rows[2] == [None] * len(rows[2])
    assert rows[3][0] == TABLE_ROWS[0][0]
    _apply(path, _op("delete_rows", at=2, amount=2), _op("delete_cols", at=2))
    rows = _rows(path)
    assert rows[0][:3] == list(TABLE_HEADER)
    assert rows[1][:3] == list(TABLE_ROWS[0])


def test_row_and_column_edits_update_references(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("add_sheet", title="Calc"),
        _op("set_range", sheet="Calc", top_left="A1", rows=[[1], [2], [4]]),
        _op("set_cell", sheet="Calc", cell="C1", value="=SUM(A1:A3)"),
        _op("set_row_height", sheet="Calc", row=2, height=33),
        _op("insert_rows", sheet="Calc", at=2),
        _op("insert_cols", sheet="Calc", at="A"),
    )
    doc = _open(path)
    assert doc.calculate()["Calc"] == {"D1": 7}
    assert doc.layout("Calc")["row_heights"] == {3: 33}
    doc.close()
    _apply(path, _op("delete_rows", sheet="Calc", at=4))
    doc = _open(path)
    assert doc.calculate()["Calc"] == {"D1": 3}
    doc.close()


def test_insert_that_pushes_content_off_the_sheet_is_refused(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(path, _op("set_cell", cell="XFD1", value=1))
    _invalid(path, _op("insert_cols", at="A"), match="off the sheet")


def test_row_column_limits(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("insert_rows", at=0), match="at")
    _invalid(path, _op("insert_rows", at=1, amount=10_001), match="amount")
    _invalid(path, _op("insert_cols", at="XFE"), match="column")
    _invalid(path, _op("delete_cols", at=0), match="column")


def test_merge_and_unmerge(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(path, _op("merge_cells", range="A6:C6"), _op("merge_cells", range="A8:B9"))
    ws = load_workbook(path)["成績"]
    assert sorted(str(r) for r in ws.merged_cells.ranges) == ["A6:C6", "A8:B9"]
    _invalid(path, _op("merge_cells", range="B6:B7"), match="overlaps")
    _invalid(path, _op("merge_cells", range="A1"), match="two cells")
    _apply(path, _op("unmerge_cells", range="B9"))
    ws = load_workbook(path)["成績"]
    assert [str(r) for r in ws.merged_cells.ranges] == ["A6:C6"]
    _apply(path, _op("unmerge_cells"))
    assert not load_workbook(path)["成績"].merged_cells.ranges


# -- formatting -----------------------------------------------------------------------


def test_formatting_operations(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("set_number_format", range="C2:C4", format="thousands_decimal"),
        _op("set_font", range="A1:C1", bold=True, color="#1F4E79", size=12, name="Arial"),
        _op("set_fill", range="A1:C1", color="D9E1F2"),
        _op("set_alignment", range="A1:C1", horizontal="center", wrap=True),
        _op("set_border", range="A1:C4", style="medium", outline=True),
        _op("set_column_width", column="A", width=20),
        _op("set_column_width", column=2, width=15),
        _op("set_row_height", row=1, height=30),
        _op("freeze_panes", cell="B2"),
        _op("set_hidden", cols=["E", 5]),
        _op("set_hidden", rows=[4, 4]),
    )
    doc = _open(path)
    try:
        assert doc.cell_format(0, "C2")["number_format"] == "#,##0.00"
        a1 = doc.cell_format(0, "A1")
        assert a1["font"]["bold"] is True and a1["font"]["color"] == "1F4E79"
        assert a1["fill"] == "D9E1F2"
        assert a1["alignment"]["horizontal"] == "center"
        assert a1["border"]["top"] == "medium" and a1["border"]["left"] == "medium"
        assert doc.cell_format(0, "B2")["border"]["top"] is None
        layout = doc.layout(0)
        assert layout["column_widths"]["A"] == 20 and layout["column_widths"]["B"] == 15
        assert layout["row_heights"][1] == 30
        assert layout["freeze_panes"] == "B2"
        assert "E" in layout["hidden_columns"] and 4 in layout["hidden_rows"]
    finally:
        doc.close()
    _apply(path, _op("freeze_panes", cell=None), _op("set_border", range="A1:C4", style=None))
    doc = _open(path)
    try:
        assert doc.layout(0)["freeze_panes"] is None
        assert doc.cell_format(0, "A1")["border"]["top"] is None
    finally:
        doc.close()


def test_auto_fit_columns(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(path, _op("set_cell", cell="B2", value="非常" * 20), _op("auto_fit_columns"))
    doc = _open(path)
    try:
        assert doc.layout(0)["column_widths"]["B"] > 20
    finally:
        doc.close()


def test_formatting_validation(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_alignment", range="A1", horizontal="middle"), match="horizontal")
    _invalid(path, _op("set_alignment", range="A1", rotation=91), match="rotation")
    _invalid(path, _op("set_border", range="A1", style="wavy"), match="style")
    _invalid(path, _op("set_border", range="A1", sides=[]), match="sides")
    _invalid(path, _op("set_fill", range="A1", color="not-a-color"), match="color")
    _invalid(path, _op("set_column_width", column="A", width=300), match="width")
    _invalid(path, _op("set_row_height", row=1, height=500), match="height")
    _invalid(path, _op("set_number_format", range="A1", format=""), match="format")


def test_large_ranges_are_refused(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(path, _op("set_fill", range="A1:XFD1048576", color="FF0000"), match="spans more")
    _invalid(path, _op("merge_cells", range="A1:Z10000"), match="spans more")
    _invalid(path, _op("clear_range", range="A1:CV1001"), match="spans more")
    # Column and row spans are measured against the used area of the sheet.
    _apply(
        path, _op("set_fill", range="A:C", color="FFFF00"), _op("set_font", range="1:1", bold=True)
    )
    doc = _open(path)
    try:
        assert doc.cell_format(0, "C4")["fill"] == "FFFF00"
        assert doc.cell_format(0, "E1")["font"]["bold"] is True
    finally:
        doc.close()


# -- sorting and filtering ------------------------------------------------------------


def test_sort_range_by_keys(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("sort_range", range="A1:C4", keys=[{"column": "C"}], has_header=True),
    )
    assert [r[2] for r in _rows(path)[1:4]] == [78, 85, 90]
    _apply(
        path,
        _op("sort_range", range="A1:C4", keys=[{"column": 3, "ascending": False}], has_header=True),
    )
    assert [r[2] for r in _rows(path)[1:4]] == [90, 85, 78]
    _invalid(path, _op("sort_range", range="A1:C4", keys=[]), match="keys")
    _invalid(path, _op("sort_range", range="A1:C4", keys=[{"column": "F"}]), match="outside")


def test_remove_duplicates(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("set_range", top_left="A5", rows=[list(TABLE_ROWS[0]), ["趙六", "研發部", 70]]),
        _op("remove_duplicates", range="A1:C6"),
    )
    names = [r[0] for r in _rows(path)[1:]]
    assert names == [*(r[0] for r in TABLE_ROWS), "趙六"]
    _apply(path, _op("remove_duplicates", range="A1:C6", columns=["B"]))
    names = [r[0] for r in _rows(path)[1:] if r[0] is not None]
    assert names == [r[0] for r in TABLE_ROWS]


def test_auto_filter_and_clear(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(path, _op("set_auto_filter", range="A1:C4", criteria={"B": ["研發部", "財務部"]}))
    doc = _open(path)
    try:
        info = doc.auto_filter(0)
        assert info is not None
        assert info["ref"] == "A1:C4" and info["hidden_rows"] == [3]
        assert info["columns"] == {"B": ["研發部", "財務部"]}
    finally:
        doc.close()
    _apply(path, _op("clear_auto_filter"))
    doc = _open(path)
    try:
        assert doc.auto_filter(0) is None
        assert doc.layout(0)["hidden_rows"] == []
    finally:
        doc.close()
    _invalid(path, _op("set_auto_filter", range="A1:C4", criteria={"Z": [1]}), match="outside")
    _invalid(path, _op("set_auto_filter", range="A1:C4", criteria={"??": [1]}), match="column")


# -- charts, rules, pivot -------------------------------------------------------------


def test_add_and_remove_chart(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op("add_chart", kind="column", data="C1:C4", categories="A2:A4", title="分數"),
        _op("add_chart", kind="pie", data="C1:C4", categories="A2:A4", anchor="H20", legend=None),
    )
    doc = _open(path)
    try:
        charts = doc.charts(0)
        assert [c["kind"] for c in charts] == ["column", "pie"]
        assert charts[0]["title"] == "分數"
    finally:
        doc.close()
    _apply(path, _op("remove_charts", index=0))
    doc = _open(path)
    try:
        assert [c["kind"] for c in doc.charts(0)] == ["pie"]
    finally:
        doc.close()
    _invalid(path, _op("add_chart", kind="radar", data="C1:C4"), match="kind")
    _invalid(path, _op("remove_charts", index=5), match="out of range")


def test_conditional_format_and_data_validation(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op(
            "add_conditional_format",
            range="C2:C4",
            kind="cell_is",
            operator=">=",
            value=85,
            fill="C6EFCE",
        ),
        _op(
            "add_conditional_format", range="C2:C4", kind="color_scale", colors=["F8696B", "63BE7B"]
        ),
        _op("add_data_validation", range="B2:B10", kind="list", items=["研發部", "行銷部"]),
        _op("add_data_validation", range="C2:C10", kind="whole", value=0, value2=100),
    )
    doc = _open(path)
    try:
        assert [r["kind"] for r in doc.conditional_formats(0)] == ["cell_is", "color_scale"]
        assert len(doc.data_validations(0)) == 2
        assert doc.validate_value(0, "C3", 50) is True
        assert doc.validate_value(0, "C3", 150) is False
        assert doc.validate_value(0, "B3", "行銷部") is True
    finally:
        doc.close()
    _apply(
        path,
        _op("remove_conditional_formats", range="C2:C4"),
        _op("remove_data_validations", index=0),
    )
    doc = _open(path)
    try:
        assert doc.conditional_formats(0) == []
        assert len(doc.data_validations(0)) == 1
    finally:
        doc.close()
    _invalid(
        path,
        _op("add_conditional_format", range="C2:C4", kind="cell_is", fill="FF0000"),
        match="operator",
    )
    _invalid(path, _op("add_data_validation", range="C2", kind="list"), match="items or source")


def test_pivot_table(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(
        path,
        _op(
            "pivot_table",
            source_range="A1:C4",
            target_title="樞紐",
            rows=["部門"],
            values=["分數", {"field": "分數", "aggregate": "count"}],
        ),
    )
    rows = _rows(path, "樞紐")
    assert rows[0][0] == "部門"
    assert {r[0]: r[1] for r in rows[1:4]} == {"研發部": 90, "行銷部": 85, "財務部": 78}
    assert rows[-1][1:] == [253, 3]
    _invalid(
        path,
        _op(
            "pivot_table", source_range="A1:C4", target_title="x", rows=["不存在"], values=["分數"]
        ),
        match="不存在",
    )
    _invalid(
        path,
        _op(
            "pivot_table",
            source_range="A1:C4",
            target_title="x",
            rows=["部門"],
            values=[{"field": "分數", "aggregate": "mode"}],
        ),
        match="aggregate",
    )


def test_merged_cells_can_be_cleared_but_not_written_into(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _apply(path, _op("merge_cells", range="A1:B2"))
    _invalid(path, _op("set_cell", cell="B2", value=1), match="covered by merged range A1:B2")
    _apply(path, _op("clear_range", range="A1:B2"))
    doc = _open(path)
    try:
        assert doc.merged_cells(0) == ["A1:B2"]
        assert not [c for c in doc.cells(0) if c.coordinate == "A1"]
    finally:
        doc.close()
    _apply(path, _op("unmerge_cells", range="A1:A1048576"))
    doc = _open(path)
    try:
        assert doc.merged_cells(0) == []
    finally:
        doc.close()


# -- atomicity and undo ---------------------------------------------------------------


def test_failed_batch_changes_nothing(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    _invalid(
        path,
        _op("set_cell", cell="A1", value="改"),
        _op("add_sheet", title="新"),
        _op("delete_sheet", sheet="不存在"),
        match="operations\\[2\\] \\(delete_sheet\\)",
    )
    assert DocumentEditor(path, "xlsx").history().version == 0


def test_undo_restores_exact_bytes(tmp_path: Path) -> None:
    path = _xlsx(tmp_path)
    original = path.read_bytes()
    editor = DocumentEditor(path, "xlsx")
    editor.apply([_op("set_cell", cell="A1", value="改"), _op("add_sheet", title="新")])
    assert path.read_bytes() != original
    editor.undo()
    assert path.read_bytes() == original
    editor.redo()
    wb = load_workbook(path)
    assert wb["成績"]["A1"].value == "改" and "新" in wb.sheetnames
    assert wb["備註"]["A1"].value == BODY
