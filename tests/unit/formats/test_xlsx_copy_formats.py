"""Copying the formatting of cells (T113h)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.table import Table

from anydoc.formats.xlsx.edit import copy_formats
from anydoc.formats.xlsx.handler import XlsxDocument, XlsxHandler

_THIN = Side(style="thin")


def _wb() -> tuple[Any, Any]:
    """A1 bold, B1 yellow percent, A2:B3 merged, centred and framed."""
    wb = Workbook()
    ws: Any = wb.active
    ws.title = "Data"
    ws["A1"].font = Font(bold=True, name="Arial", size=14)
    ws["B1"].fill = PatternFill("solid", start_color="FFFFFF00")
    ws["B1"].number_format = "0%"
    ws["A2"].alignment = Alignment(horizontal="center", wrap_text=True)
    ws["A2"].border = Border(_THIN, _THIN, _THIN, _THIN)
    ws.merge_cells("A2:B3")
    return wb, ws


def _reload(wb: Any) -> Any:
    buffer = io.BytesIO()
    wb.save(buffer)
    return load_workbook(io.BytesIO(buffer.getvalue()))


def _merged(ws: Any) -> list[str]:
    return sorted(r.coord for r in ws.merged_cells.ranges)


def _look(cell: Any) -> str:
    return repr((cell.font, cell.fill, cell.border, cell.alignment, cell.number_format))


def test_copies_styles_and_merges_but_no_values() -> None:
    wb, ws = _wb()
    ws["A1"], ws["D5"] = "source", "kept"
    ws["E5"].font = Font(italic=True)
    assert copy_formats(ws, "A1:B3", "D5") == "D5:E7"
    for book in (wb, _reload(wb)):
        sheet = book["Data"]
        for source, copied in zip(sheet["A1:B3"], sheet["D5:E7"], strict=True):
            assert [_look(c) for c in copied] == [_look(c) for c in source]
        assert sheet["D5"].value == "kept" and sheet["E5"].number_format == "0%"
        assert not sheet["E5"].font.italic
        assert _merged(sheet) == ["A2:B3", "D6:E7"]


def test_repeats_to_fill_the_range_on_another_sheet() -> None:
    wb, ws = _wb()
    dest = wb.create_sheet("另一頁")
    assert copy_formats(ws, "A1:B3", "B2:E7", dest) == "B2:E7"
    dest = _reload(wb)["另一頁"]
    assert [dest[c].font.b for c in ("B2", "D2", "B5", "D5", "C2")] == [True] * 4 + [False]
    assert _merged(dest) == ["B3:C4", "B6:C7", "D3:E4", "D6:E7"]


def test_ranges_may_overlap() -> None:
    wb, ws = _wb()
    for row in range(1, 5):
        ws.cell(row, 4).number_format = f"0.{'0' * row}"
    copy_formats(ws, "D1:D3", "D2")
    assert [ws.cell(r, 4).number_format for r in range(1, 5)] == ["0.0", "0.0", "0.00", "0.000"]
    # Onto itself nothing changes, including the merged range.
    copy_formats(ws, "A1:B3", "A1:B3")
    assert _merged(ws) == ["A2:B3"] and ws["A2"].border.left.style == "thin"


def test_merged_ranges_are_replaced_or_keep_a_single_format() -> None:
    wb, ws = _wb()
    ws.merge_cells("D1:E1")
    ws.merge_cells("G1:H3")
    copy_formats(ws, "A1:B1", "D1")
    assert _merged(ws) == ["A2:B3", "G1:H3"]
    assert ws["D1"].font.b and ws["E1"].number_format == "0%"
    assert copy_formats(ws, "B1", "G1") == "G1:H3"
    assert _merged(ws) == ["A2:B3", "G1:H3"]
    assert {c.number_format for row in ws["G1:H3"] for c in row} == {"0%"}
    with pytest.raises(ValueError, match="part of the merged range G1:H3"):
        copy_formats(ws, "B1", "H2")


def test_formats_of_rows_and_columns_count() -> None:
    wb, ws = _wb()
    ws.column_dimensions["J"].font = Font(bold=True)
    ws.column_dimensions["J"].min, ws.column_dimensions["J"].max = 10, 12
    ws.row_dimensions[9].font = Font(italic=True)
    copy_formats(ws, "K8:K9", "D8")
    assert ws["D8"].font.b and ws["D9"].font.i and not ws["D9"].font.b
    # A cell without formatting in a formatted column needs one of its own...
    copy_formats(ws, "F20", "L20")
    assert (20, 12) in ws._cells and not ws["L20"].font.b
    # ... but plain cells are not created without need.
    copy_formats(ws, "F20", "F30:G40")
    assert (30, 6) not in ws._cells


@pytest.mark.parametrize(
    ("source", "to", "message"),
    [
        ("A1:B3", "D5:F7", "whole number of times"),
        ("A1:B3", "XFD1", "does not fit"),
        ("A1:B3", "A1048575", "does not fit"),
        ("A1:B1", "B3", "part of the merged range A2:B3"),
        ("A1:B3", "G1", "table 'Items'"),
        ("A:B", "D1", "Invalid cell reference"),
        ("A1", "D:D", "Invalid cell reference"),
    ],
)
def test_refuses_without_changes(source: str, to: str, message: str) -> None:
    wb, ws = _wb()
    for row, name in ((2, "Name"), (3, "x")):
        ws.cell(row, 8).value = name
    ws.add_table(Table(displayName="Items", ref="H2:H3"))
    before = {k: _look(c) for k, c in ws._cells.items()}
    with pytest.raises(ValueError, match=message):
        copy_formats(ws, source, to)
    assert {k: _look(c) for k, c in ws._cells.items()} == before
    assert _merged(ws) == ["A2:B3"]


def test_document_round_trip(tmp_path: Path) -> None:
    wb, ws = _wb()
    wb.create_sheet("My Sheet")
    path = tmp_path / "book.xlsx"
    wb.save(path)
    doc = XlsxHandler().open(path)
    assert isinstance(doc, XlsxDocument)
    assert doc.copy_formats("Data", "A1:B3", "C4", "My Sheet") == "C4:D6"
    assert doc.copy_formats(0, "A1", "F1") == "F1"
    doc.save(path)
    doc.close()
    again = load_workbook(path)
    assert _merged(again["My Sheet"]) == ["C5:D6"] and again["My Sheet"]["C4"].font.b
    assert again["Data"]["F1"].font.sz == 14
