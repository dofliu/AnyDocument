"""API and unit tests for the spreadsheet query endpoints `/sheets` and `/cells` (T113a)."""

from __future__ import annotations

import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from anydoc.core.errors import OperationNotSupportedError
from anydoc.server import sheets as sheets_module
from anydoc.server.sheets import (
    MAX_CELL_WINDOW,
    SheetNotFoundError,
    parse_cell_range,
    sheet_cells,
    workbook_sheets,
)
from tests.fixtures.generate import BODY, TABLE_HEADER, make_csv, make_pdf, make_xlsx
from tests.unit.formats.test_odf import ODS_BODY, make_odf

MISSING = "0" * 32


def _upload(client: TestClient, name: str, data: bytes) -> str:
    response = client.post("/docs", files={"file": (name, data)})
    assert response.status_code == 201, response.text
    doc_id: str = response.json()["id"]
    return doc_id


def _get(client: TestClient, url: str, **params: Any) -> dict[str, Any]:
    response = client.get(url, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _code(response: Any) -> str:
    body = response.json()
    assert set(body) == {"error"}
    code: str = body["error"]["code"]
    return code


def _styled_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "表一"
    ws["A1"] = "標題"
    ws["A1"].font = Font(bold=True, italic=True)
    ws["A1"].fill = PatternFill("solid", fgColor="FFFFFF00")
    ws["B2"] = 1234.5
    ws["B2"].number_format = "#,##0.00"
    ws["C3"] = datetime(2026, 12, 23, 8, 30)
    ws["D4"] = "=B2*2"
    ws["E5"] = True
    ws.merge_cells("A6:B6")
    ws.column_dimensions["A"].width = 20
    ws.row_dimensions[2].height = 30
    ws.freeze_panes = "B2"
    ws.row_dimensions[7].hidden = True
    hidden = wb.create_sheet("隱藏")
    hidden.sheet_state = "hidden"
    wb.create_sheet("空白")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# -- /sheets --------------------------------------------------------------------------


def test_sheets_xlsx(client: TestClient) -> None:
    doc_id = _upload(client, "styled.xlsx", _styled_xlsx())
    body = _get(client, f"/docs/{doc_id}/sheets")
    assert (body["id"], body["format"], body["editable"], body["count"]) == (
        doc_id,
        "xlsx",
        True,
        3,
    )
    first, hidden, blank = body["sheets"]
    assert first["name"] == "表一"
    assert (first["index"], first["state"], first["dimensions"]) == (0, "visible", "A1:E6")
    assert (first["rows"], first["columns"]) == (6, 5)
    assert first["merged"] == ["A6:B6"]
    assert first["column_widths"] == {"A": 20.0}
    assert first["row_heights"]["2"] == 30.0
    assert first["hidden_rows"] == [7]
    assert first["freeze_panes"] == "B2"
    assert hidden["state"] == "hidden"
    assert (blank["dimensions"], blank["rows"], blank["columns"]) == (None, 0, 0)


def test_sheets_csv_is_read_only(client: TestClient) -> None:
    doc_id = _upload(client, "table.csv", make_csv())
    body = _get(client, f"/docs/{doc_id}/sheets")
    assert (body["format"], body["editable"], body["count"]) == ("csv", False, 1)
    (sheet,) = body["sheets"]
    assert sheet == {
        "index": 0,
        "name": "Sheet1",
        "state": "visible",
        "dimensions": "A1:C4",
        "rows": 4,
        "columns": 3,
    }


def test_sheets_ods(client: TestClient) -> None:
    doc_id = _upload(client, "data.ods", make_odf("ods", ODS_BODY))
    body = _get(client, f"/docs/{doc_id}/sheets")
    assert (body["format"], body["editable"]) == ("ods", False)
    assert [(s["name"], s["dimensions"]) for s in body["sheets"]] == [
        ("資料", "A1:D7"),
        ("空白", None),
    ]
    assert body["sheets"][0]["state"] == "visible"
    assert "column_widths" not in body["sheets"][0]


def test_sheets_errors(client: TestClient) -> None:
    pdf_id = _upload(client, "a.pdf", make_pdf())
    response = client.get(f"/docs/{pdf_id}/sheets")
    assert response.status_code == 400
    assert _code(response) == "operation_not_supported"
    response = client.get(f"/docs/{MISSING}/sheets")
    assert response.status_code == 404


# -- /cells ---------------------------------------------------------------------------


def test_cells_default_window(client: TestClient) -> None:
    doc_id = _upload(client, "scores.xlsx", make_xlsx())
    body = _get(client, f"/docs/{doc_id}/cells")
    assert (body["sheet"], body["name"], body["range"]) == (0, "成績", "A1:Z100")
    assert body["count"] == len(body["cells"]) == 14
    by = {c["coordinate"]: c for c in body["cells"]}
    assert [by[f"{col}1"]["value"] for col in "ABC"] == list(TABLE_HEADER)
    assert by["C2"] == {
        "coordinate": "C2",
        "row": 2,
        "column": 3,
        "value": 90,
        "type": "number",
        "formula": None,
        "number_format": "General",
        "bold": False,
        "italic": False,
        "fill_color": None,
        "horizontal": None,
    }
    # No cached value in the generated file: calculated by the built-in engine.
    average = by["E2"]
    assert (average["type"], average["formula"]) == ("formula", "=AVERAGE(C2:C4)")
    assert average["value"] == pytest.approx((90 + 85 + 78) / 3)


def test_cells_by_sheet_name_index_and_range(client: TestClient) -> None:
    doc_id = _upload(client, "scores.xlsx", make_xlsx())
    by_name = _get(client, f"/docs/{doc_id}/cells", sheet="備註")
    by_index = _get(client, f"/docs/{doc_id}/cells", sheet="1")
    assert by_name["cells"] == by_index["cells"]
    assert by_name["sheet"] == 1
    assert by_name["cells"][0]["value"] == BODY
    window = _get(client, f"/docs/{doc_id}/cells", range="c3:b2")
    assert window["range"] == "B2:C3"
    assert [c["coordinate"] for c in window["cells"]] == ["B2", "C2", "B3", "C3"]
    single = _get(client, f"/docs/{doc_id}/cells", range="$A$1")
    assert single["range"] == "A1:A1"
    assert [c["value"] for c in single["cells"]] == ["姓名"]
    empty = _get(client, f"/docs/{doc_id}/cells", range="AA1000:AB1001")
    assert (empty["count"], empty["cells"]) == (0, [])


def test_cells_styles_dates_and_booleans(client: TestClient) -> None:
    doc_id = _upload(client, "styled.xlsx", _styled_xlsx())
    by = {c["coordinate"]: c for c in _get(client, f"/docs/{doc_id}/cells")["cells"]}
    assert (by["A1"]["bold"], by["A1"]["italic"], by["A1"]["fill_color"]) == (
        True,
        True,
        "FFFFFF00",
    )
    assert by["B2"]["number_format"] == "#,##0.00"
    assert (by["C3"]["type"], by["C3"]["value"]) == ("date", "2026-12-23T08:30:00")
    assert (by["D4"]["value"], by["D4"]["formula"]) == (2469, "=B2*2")
    assert (by["E5"]["type"], by["E5"]["value"]) == ("boolean", True)


def test_cells_follow_edits_undo_and_redo(client: TestClient) -> None:
    doc_id = _upload(client, "scores.xlsx", make_xlsx())

    def cell(name: str) -> dict[str, Any] | None:
        found = _get(client, f"/docs/{doc_id}/cells", range=name)["cells"]
        return found[0] if found else None

    operations = [
        {"op": "set_cell", "params": {"sheet": 0, "cell": "F1", "value": 10}},
        {"op": "set_cell", "params": {"sheet": 0, "cell": "F2", "value": "=F1*3"}},
    ]
    response = client.post(f"/docs/{doc_id}/edit", json={"operations": operations})
    assert response.status_code == 200, response.text
    new = cell("F2")
    assert new is not None
    assert (new["formula"], new["value"]) == ("=F1*3", 30)
    assert _get(client, f"/docs/{doc_id}/sheets")["sheets"][0]["dimensions"] == "A1:F4"
    clear = {"op": "clear_range", "params": {"sheet": 0, "range": "F1:F2"}}
    assert client.post(f"/docs/{doc_id}/edit", json={"operations": [clear]}).status_code == 200
    assert cell("F2") is None
    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    restored = cell("F2")
    assert restored is not None
    assert restored["value"] == 30
    assert client.post(f"/docs/{doc_id}/redo").status_code == 200
    assert cell("F1") is None


def test_cells_csv(client: TestClient) -> None:
    doc_id = _upload(client, "table.csv", make_csv())
    body = _get(client, f"/docs/{doc_id}/cells", range="A1:C2")
    assert body["name"] == "Sheet1"
    cells = body["cells"]
    assert [c["value"] for c in cells] == [*TABLE_HEADER, "王小明", "研發部", 90]
    assert cells[-1]["type"] == "number"
    assert set(cells[0]) == {"coordinate", "row", "column", "value", "type", "formula"}
    later = _get(client, f"/docs/{doc_id}/cells", range="B4:C9")
    assert [c["coordinate"] for c in later["cells"]] == ["B4", "C4"]


def test_cells_ods(client: TestClient) -> None:
    doc_id = _upload(client, "data.ods", make_odf("ods", ODS_BODY))
    by = {c["coordinate"]: c for c in _get(client, f"/docs/{doc_id}/cells")["cells"]}
    assert by["A1"]["value"] == "姓名"
    assert (by["C2"]["type"], by["C2"]["value"]) == ("date", "2026-03-04")
    assert (by["B6"]["type"], by["B6"]["value"]) == ("formula", 2.5)
    assert "bold" not in by["A1"]


@pytest.mark.parametrize(
    ("params", "status", "code"),
    [
        ({"sheet": "沒有"}, 404, "item_not_found"),
        ({"sheet": "9"}, 404, "item_not_found"),
        ({"range": "A1:B2:C3"}, 400, "bad_request"),
        ({"range": "1A"}, 400, "bad_request"),
        ({"range": "A:B"}, 400, "bad_request"),
        ({"range": "A1:XFE1"}, 400, "bad_request"),
        ({"range": "A1:Z5000"}, 400, "bad_request"),
        ({"range": ""}, 422, "validation_error"),
    ],
)
def test_cells_errors(client: TestClient, params: dict[str, str], status: int, code: str) -> None:
    doc_id = _upload(client, "scores.xlsx", make_xlsx())
    response = client.get(f"/docs/{doc_id}/cells", params=params)
    assert response.status_code == status, response.text
    assert _code(response) == code


def test_cells_not_a_spreadsheet(client: TestClient) -> None:
    pdf_id = _upload(client, "a.pdf", make_pdf())
    response = client.get(f"/docs/{pdf_id}/cells")
    assert response.status_code == 400
    assert _code(response) == "operation_not_supported"


@pytest.mark.requires("libreoffice")
def test_sheets_and_cells_xls(client: TestClient, tmp_path: Path) -> None:
    from anydoc.external.libreoffice import convert_with_libreoffice

    source = tmp_path / "scores.xlsx"
    source.write_bytes(make_xlsx())
    xls = convert_with_libreoffice(source, "xls", tmp_path / "out")
    doc_id = _upload(client, "scores.xls", xls.read_bytes())
    body = _get(client, f"/docs/{doc_id}/sheets")
    assert (body["format"], body["editable"]) == ("xls", False)
    assert [s["name"] for s in body["sheets"]] == ["成績", "備註"]
    cells = _get(client, f"/docs/{doc_id}/cells", range="A1:A2")["cells"]
    assert [c["value"] for c in cells] == ["姓名", "王小明"]


# -- unit: parsing and value conversion ------------------------------------------------


def test_parse_cell_range() -> None:
    assert parse_cell_range(None) == (1, 1, 26, 100)
    assert parse_cell_range("b2") == (2, 2, 2, 2)
    assert parse_cell_range(" $B$2:$a$1 ") == (1, 1, 2, 2)
    assert parse_cell_range("XFD1048576") == (16384, 1048576, 16384, 1048576)
    assert parse_cell_range("A1:A100000") == (1, 1, 1, 100000)
    for bad in ("", ":", "A1:", "A0", "A1:B", "1:2", "A1048577", "A1:A100001"):
        with pytest.raises(ValueError):
            parse_cell_range(bad)
    side = int(MAX_CELL_WINDOW**0.5)
    assert parse_cell_range(f"A1:{_col(side)}{side}")[2:] == (side, side)


def _col(index: int) -> str:
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def test_json_values() -> None:
    convert = sheets_module._json_value
    assert convert(None) is None
    assert convert(True) is True
    assert convert(3) == 3
    assert convert(2.5) == 2.5
    assert convert(float("nan")) == "nan"
    assert convert(float("inf")) == "inf"
    assert convert(Decimal("1.25")) == 1.25
    assert convert(Decimal("Infinity")) == "Infinity"
    assert convert(date(2026, 1, 2)) == "2026-01-02"
    assert convert(time(8, 30)) == "08:30:00"
    assert convert(timedelta(hours=12)) == 0.5
    assert convert(b"x") == "b'x'"
    assert sheets_module._value_type(Decimal(1)) == "number"
    assert sheets_module._value_type(timedelta(1)) == "date"
    assert sheets_module._value_type(False) == "boolean"
    assert sheets_module._value_type("x") == "string"


def test_unit_functions_on_paths(tmp_path: Path) -> None:
    path = tmp_path / "s.xlsx"
    path.write_bytes(_styled_xlsx())
    assert [s["name"] for s in workbook_sheets(path, "xlsx")] == ["表一", "隱藏", "空白"]
    window = sheet_cells(path, "xlsx", "空白")
    assert (window.sheet, window.name, window.cells) == (2, "空白", [])
    assert sheet_cells(path, "xlsx", 1).name == "隱藏"
    with pytest.raises(SheetNotFoundError) as info:
        sheet_cells(path, "xlsx", "nope")
    assert info.value.sheet == "nope"
    with pytest.raises(OperationNotSupportedError):
        workbook_sheets(path, "docx")
    # A sheet literally named like an index is found by name first.
    wb = load_workbook(path)
    wb["空白"].title = "0"
    wb.save(path)
    assert sheet_cells(path, "xlsx", "0").sheet == 2


def test_engine_failure_keeps_cached_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from anydoc.formats.xlsx import XlsxDocument

    path = tmp_path / "s.xlsx"
    path.write_bytes(make_xlsx())

    def boom(self: XlsxDocument) -> None:
        raise RuntimeError("engine failure")

    monkeypatch.setattr(XlsxDocument, "calculate", boom)
    by = {c["coordinate"]: c for c in sheet_cells(path, "xlsx").cells}
    assert (by["E2"]["formula"], by["E2"]["value"]) == ("=AVERAGE(C2:C4)", None)


# -- formatting, sheet names and shared column widths (T113b) ---------------------------


def _edit(client: TestClient, doc_id: str, *operations: tuple[str, dict[str, Any]]) -> None:
    body = {"operations": [{"op": op, "params": params} for op, params in operations]}
    response = client.post(f"/docs/{doc_id}/edit", json=body)
    assert response.status_code == 200, response.text


def _cells(client: TestClient, doc_id: str, **params: Any) -> dict[str, dict[str, Any]]:
    body = _get(client, f"/docs/{doc_id}/cells", **params)
    return {c["coordinate"]: c for c in body["cells"]}


def test_cells_styles_include_formatted_empty_cells(client: TestClient) -> None:
    doc_id = _upload(client, "styled.xlsx", _styled_xlsx())
    _edit(
        client,
        doc_id,
        ("set_fill", {"range": "F7", "color": "00FF00"}),
        ("set_alignment", {"range": "A1", "horizontal": "center"}),
    )
    assert "F7" not in _cells(client, doc_id)
    cells = _cells(client, doc_id, styles="true")
    assert (cells["F7"]["type"], cells["F7"]["value"]) == ("blank", None)
    assert cells["F7"]["fill_color"] == "FF00FF00"
    assert cells["A1"]["horizontal"] == "center"
    assert cells["B2"]["horizontal"] is None
    assert "B6" not in cells  # covered by the merge A6:B6


def test_cells_styles_of_formats_without_styles(client: TestClient) -> None:
    for name, data in (("t.csv", make_csv()), ("t.ods", make_odf("ods", ODS_BODY))):
        doc_id = _upload(client, name, data)
        assert _cells(client, doc_id, styles="true") == _cells(client, doc_id)


@pytest.mark.parametrize(
    ("title", "written"),
    [
        ("正常", "正常"),
        ("a b", "'a b'"),
        ("2026", "'2026'"),
        ("a'b", "'a''b'"),
        ("AB12", "'AB12'"),
        ("R1C1", "'R1C1'"),
    ],
)
def test_renamed_sheet_is_quoted_in_formulas(client: TestClient, title: str, written: str) -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Src"
    ws["A1"] = 5
    wb.create_sheet("Two")["A1"] = "=Src!A1*2"
    buf = io.BytesIO()
    wb.save(buf)
    doc_id = _upload(client, "ref.xlsx", buf.getvalue())
    _edit(client, doc_id, ("rename_sheet", {"sheet": 0, "title": title}))
    cell = _cells(client, doc_id, sheet="Two")["A1"]
    assert (cell["formula"], cell["value"]) == (f"={written}!A1*2", 10)
    # The quoted reference is found again by the next rename.
    _edit(client, doc_id, ("rename_sheet", {"sheet": 0, "title": "End"}))
    assert _cells(client, doc_id, sheet="Two")["A1"]["formula"] == "=End!A1*2"


def _shared_columns_xlsx(last: int = 4) -> bytes:
    """A workbook whose columns B.. share one ``<col min max>`` entry, as Excel writes them."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws["A1"] = 1
    dim = ws.column_dimensions["B"]
    dim.width, dim.min, dim.max = 20, 2, last
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _spans(data: bytes) -> list[tuple[int, int, float, bool]]:
    ws = load_workbook(io.BytesIO(data)).active
    assert ws is not None
    dims = sorted(ws.column_dimensions.values(), key=lambda d: d.min or 0)
    return [(d.min or 0, d.max or 0, d.width, bool(d.hidden)) for d in dims]


def test_column_width_splits_a_shared_entry(client: TestClient) -> None:
    doc_id = _upload(client, "cols.xlsx", _shared_columns_xlsx())
    (sheet,) = _get(client, f"/docs/{doc_id}/sheets")["sheets"]
    assert sheet["column_widths"] == {"B": 20.0, "C": 20.0, "D": 20.0}
    _edit(client, doc_id, ("set_column_width", {"column": "C", "width": 40}))
    (sheet,) = _get(client, f"/docs/{doc_id}/sheets")["sheets"]
    assert sheet["column_widths"] == {"B": 20.0, "C": 40.0, "D": 20.0}
    # No overlapping <col> elements (Excel would report a corrupt file).
    saved = client.get(f"/docs/{doc_id}/download").content
    assert _spans(saved) == [(2, 2, 20, False), (3, 3, 40, False), (4, 4, 20, False)]


def test_hiding_columns_splits_a_shared_entry(client: TestClient) -> None:
    doc_id = _upload(client, "cols.xlsx", _shared_columns_xlsx(last=16_384))
    (sheet,) = _get(client, f"/docs/{doc_id}/sheets")["sheets"]
    assert len(sheet["column_widths"]) == 255  # B..IV, not all 16,383 columns
    _edit(client, doc_id, ("set_hidden", {"cols": ["B", "B"]}))
    (sheet,) = _get(client, f"/docs/{doc_id}/sheets")["sheets"]
    assert sheet["hidden_columns"] == ["B"]
    saved = client.get(f"/docs/{doc_id}/download").content
    assert _spans(saved) == [(2, 2, 20, True), (3, 16_384, 20, False)]


def test_freeze_panes_of_a_file_saved_while_scrolled(client: TestClient) -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws["A1"] = "標題"
    ws.freeze_panes = "B2"
    ws.sheet_view.pane.topLeftCell = "F120"  # first cell shown below the frozen part
    buf = io.BytesIO()
    wb.save(buf)
    doc_id = _upload(client, "scrolled.xlsx", buf.getvalue())
    assert _get(client, f"/docs/{doc_id}/sheets")["sheets"][0]["freeze_panes"] == "B2"
    # Inserting above the split keeps the frozen part, not the scroll position.
    _edit(client, doc_id, ("insert_rows", {"at": 1, "amount": 1}))
    assert _get(client, f"/docs/{doc_id}/sheets")["sheets"][0]["freeze_panes"] == "B3"


def test_showing_hidden_columns_keeps_the_others_untouched(client: TestClient) -> None:
    doc_id = _upload(client, "cols.xlsx", _shared_columns_xlsx())
    _edit(client, doc_id, ("set_hidden", {"cols": ["C", "XFD"]}))
    saved = client.get(f"/docs/{doc_id}/download").content
    assert _spans(saved) == [(2, 2, 20, False), (3, 4, 20, True), (5, 16_384, 9.140625, True)]
    _edit(client, doc_id, ("set_hidden", {"cols": ["A", "D"], "hidden": False}))
    saved = client.get(f"/docs/{doc_id}/download").content
    assert _spans(saved) == [(2, 2, 20, False), (3, 4, 20, False), (5, 16_384, 9.140625, True)]
