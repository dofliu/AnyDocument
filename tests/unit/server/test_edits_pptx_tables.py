"""Unit tests for PPTX table edit operations (T106a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation

import anydoc
from anydoc.server.edits import (
    MAX_PPTX_TABLE_CELLS,
    MAX_PPTX_TABLE_COLS,
    MAX_PPTX_TABLE_ROWS,
    MAX_PPTX_TEXT,
    DocumentEditor,
    InvalidOperationError,
    operation_specs,
)
from tests.fixtures.generate import make_pptx

CM = 360000
TABLE_OPS = (
    "add_table",
    "set_table_cell",
    "set_table_data",
    "insert_table_row",
    "delete_table_row",
    "insert_table_column",
    "delete_table_column",
    "set_table_column_width",
    "set_table_row_height",
    "merge_table_cells",
    "unmerge_table_cells",
    "format_table_cells",
    "set_table_options",
)


def _pptx(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir(exist_ok=True)
    path = folder / "deck.pptx"
    path.write_bytes(make_pptx())
    return path


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _apply(path: Path, *ops: dict[str, Any]) -> None:
    DocumentEditor(path, "pptx").apply(list(ops))


def _invalid(path: Path, *ops: dict[str, Any], match: str | None = None) -> None:
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=match):
        _apply(path, *ops)
    assert path.read_bytes() == before


def _table_ids(path: Path, slide: int = 0) -> list[int]:
    prs = Presentation(str(path))
    return [int(s.shape_id) for s in prs.slides[slide].shapes if s.has_table]


def _info(path: Path, shape_id: int, slide: int = 0) -> Any:
    doc = anydoc.open(path)
    try:
        return doc.table_info(slide, shape_id)  # type: ignore[attr-defined]
    finally:
        doc.close()


def _cell_format(path: Path, shape_id: int, row: int, col: int) -> Any:
    doc = anydoc.open(path)
    try:
        return doc.table_cell_format(0, shape_id, row, col)  # type: ignore[attr-defined]
    finally:
        doc.close()


def _with_table(tmp_path: Path, data: list[list[Any]] | None = None) -> tuple[Path, int]:
    path = _pptx(tmp_path)
    rows = data if data is not None else [["品名", "數量"], ["蘋果", 3], ["香蕉", 5]]
    _apply(path, _op("add_table", slide=0, data=rows, left="1cm", top="4cm", width="10cm"))
    (shape_id,) = _table_ids(path)
    return path, shape_id


# -- registry -------------------------------------------------------------------------


def test_table_operations_are_registered_with_schemas() -> None:
    specs = {spec.name: spec.schema() for spec in operation_specs("pptx")}
    assert set(TABLE_OPS) <= set(specs)
    assert set(specs["add_table"]["required"]) == {"slide", "left", "top", "width"}
    assert set(specs["merge_table_cells"]["required"]) == {
        "slide",
        "shape_id",
        "row1",
        "col1",
        "row2",
        "col2",
    }
    for name in TABLE_OPS:
        assert specs[name].get("additionalProperties") is False
    anchor = specs["format_table_cells"]["properties"]["anchor"]
    assert "middle" in str(anchor)


# -- creation -------------------------------------------------------------------------


def test_add_table_from_data(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    info = _info(path, shape_id)
    assert (info.rows, info.cols) == (3, 2)
    assert info.data == [["品名", "數量"], ["蘋果", "3"], ["香蕉", "5"]]
    assert info.header is True and info.banded is True and info.first_col is False
    assert sum(info.col_widths) == 10 * CM


def test_add_empty_table_with_options(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op(
            "add_table",
            slide=1,
            rows=2,
            cols=3,
            left=0,
            top=0,
            width="9cm",
            height="2cm",
            header=False,
            banded=False,
            first_col=True,
            col_widths=["2cm", "3cm", "4cm"],
            size=14,
            font="Arial",
            align="center",
        ),
    )
    (shape_id,) = _table_ids(path, 1)
    _apply(path, _op("set_table_cell", slide=1, shape_id=shape_id, row=0, col=0, value="x"))
    info = _info(path, shape_id, 1)
    assert (info.rows, info.cols) == (2, 3)
    assert info.data == [["x", "", ""], ["", "", ""]]
    assert info.col_widths == [2 * CM, 3 * CM, 4 * CM]
    assert (info.header, info.banded, info.first_col) == (False, False, True)
    doc = anydoc.open(path)
    try:
        fmt = doc.table_cell_format(1, shape_id, 0, 0)  # type: ignore[attr-defined]
    finally:
        doc.close()
    assert fmt.paragraphs[0].align == "center"
    run = fmt.paragraphs[0].runs[0]
    assert run.size == 14 and run.font == "Arial"


def test_add_table_errors(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    base = {"slide": 0, "left": 0, "top": 0, "width": "5cm"}
    _invalid(path, _op("add_table", **base), match="data, or both rows and cols")
    _invalid(path, _op("add_table", rows=2, **base), match="data, or both rows and cols")
    _invalid(path, _op("add_table", slide=9, rows=1, cols=1, left=0, top=0, width=1))
    _invalid(path, _op("add_table", data=[[1, 2, 3]], cols=2, **base), match="does not fit")
    _invalid(path, _op("add_table", data=[[1]], col_widths=["1cm", "2cm"], **base))
    _invalid(path, _op("add_table", rows=1, cols=1, left=0, top=0, width="-1cm", slide=0))
    _invalid(path, _op("add_table", data=[[1]], align="middle", **base))
    _invalid(path, _op("add_table", data=[[1]], colour="red", **base))


# -- content --------------------------------------------------------------------------


def test_set_cell_and_data(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    _apply(
        path,
        _op("set_table_cell", slide=0, shape_id=shape_id, row=1, col=1, value=7.0),
        _op("set_table_cell", slide=0, shape_id=shape_id, row=2, col=0, value=None),
        _op("set_table_data", slide=0, shape_id=shape_id, data=[["x", True]], start_row=2),
    )
    assert _info(path, shape_id).data == [["品名", "數量"], ["蘋果", "7"], ["x", "True"]]


def test_set_data_resize_grows_table(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    data = [["a", "b", "c"], ["d", "e", "f"]]
    _invalid(
        path,
        _op("set_table_data", slide=0, shape_id=shape_id, data=data, start_row=2),
        match="resize",
    )
    _apply(
        path,
        _op("set_table_data", slide=0, shape_id=shape_id, data=data, start_row=2, resize=True),
    )
    info = _info(path, shape_id)
    assert (info.rows, info.cols) == (4, 3)
    assert info.data[3] == ["d", "e", "f"]


# -- rows and columns -----------------------------------------------------------------


def test_insert_and_delete_rows_and_columns(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    ident = {"slide": 0, "shape_id": shape_id}
    _apply(
        path,
        _op("insert_table_row", **ident, values=["橘子", 9]),
        _op("insert_table_row", **ident, index=1, values=["首"]),
        _op("insert_table_column", **ident, index=0, values=["#", 1, 2, 3, 4], width="2cm"),
        _op("insert_table_column", **ident),
        _op("delete_table_row", **ident, index=2),
        _op("delete_table_column", **ident, index=3),
    )
    info = _info(path, shape_id)
    assert info.data == [
        ["#", "品名", "數量"],
        ["1", "首", ""],
        ["3", "香蕉", "5"],
        ["4", "橘子", "9"],
    ]
    assert info.col_widths[0] == 2 * CM


def test_column_width_and_row_height(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    ident = {"slide": 0, "shape_id": shape_id}
    _apply(
        path,
        _op("set_table_column_width", **ident, col=1, width="3cm"),
        _op("set_table_row_height", **ident, row=0, height="2cm"),
    )
    info = _info(path, shape_id)
    assert info.col_widths[1] == 3 * CM
    assert info.row_heights[0] == 2 * CM
    shape = next(s for s in Presentation(str(path)).slides[0].shapes if s.has_table)
    assert int(shape.width) == sum(info.col_widths)
    assert int(shape.height) == sum(info.row_heights)


def test_row_and_column_errors(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path, [["only"]])
    ident = {"slide": 0, "shape_id": shape_id}
    _invalid(path, _op("delete_table_row", **ident, index=0), match="only row")
    _invalid(path, _op("delete_table_column", **ident, index=0), match="only column")
    _invalid(path, _op("delete_table_row", **ident, index=5), match="No such row")
    _invalid(path, _op("insert_table_row", **ident, index=4), match="row position")
    _invalid(path, _op("insert_table_row", **ident, values=[1, 2]), match="Too many")
    _invalid(path, _op("set_table_column_width", **ident, col=0, width=0), match="positive")
    _invalid(path, _op("set_table_row_height", **ident, row=3, height="1cm"), match="row")


# -- merging --------------------------------------------------------------------------


def test_merge_and_unmerge(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    ident = {"slide": 0, "shape_id": shape_id}
    _apply(path, _op("merge_table_cells", **ident, row1=2, col1=1, row2=1, col2=0))
    info = _info(path, shape_id)
    assert info.merges == [(1, 0, 2, 1)]
    _invalid(
        path,
        _op("set_table_cell", **ident, row=2, col=1, value="x"),
        match="covered by a merged cell",
    )
    _invalid(path, _op("delete_table_row", **ident, index=1), match="unmerge first")
    _invalid(path, _op("merge_table_cells", **ident, row1=1, col1=1, row2=1, col2=1))
    _invalid(path, _op("unmerge_table_cells", **ident, row=0, col=0), match="not the origin")
    _apply(path, _op("unmerge_table_cells", **ident, row=1, col=0))
    assert _info(path, shape_id).merges == []


# -- formatting -----------------------------------------------------------------------


def test_format_cells_and_options(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    ident = {"slide": 0, "shape_id": shape_id}
    _apply(
        path,
        _op(
            "format_table_cells",
            **ident,
            rows=0,
            bold=True,
            color="#FFFFFF",
            fill="1F4E79",
            align="center",
            anchor="middle",
        ),
        _op("format_table_cells", **ident, rows=[1, 2], cols=1, align="right", size=12),
        _op("set_table_options", **ident, header=False, first_col=True),
    )
    head = _cell_format(path, shape_id, 0, 1)
    assert head.fill == "1F4E79" and head.anchor == "middle"
    run = head.paragraphs[0].runs[0]
    assert run.bold is True and run.color == "FFFFFF"
    assert head.paragraphs[0].align == "center"
    body = _cell_format(path, shape_id, 2, 1)
    assert body.paragraphs[0].align == "right" and body.paragraphs[0].runs[0].size == 12
    assert _cell_format(path, shape_id, 2, 0).paragraphs[0].align is None
    info = _info(path, shape_id)
    assert (info.header, info.banded, info.first_col) == (False, True, True)
    _apply(path, _op("format_table_cells", **ident, rows=0, fill="none"))
    assert _cell_format(path, shape_id, 0, 0).fill is None


def test_format_errors(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    ident = {"slide": 0, "shape_id": shape_id}
    _invalid(path, _op("format_table_cells", **ident, rows=[3]), match="No such row")
    _invalid(path, _op("format_table_cells", **ident, cols=[]))
    _invalid(path, _op("format_table_cells", **ident, fill="red"))
    _invalid(path, _op("format_table_cells", **ident, anchor="center"))


# -- shapes that are not tables -------------------------------------------------------


def test_table_operations_on_non_table_shapes(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    title = int(Presentation(str(path)).slides[0].shapes.title.shape_id)
    for name, extra in (
        ("set_table_cell", {"row": 0, "col": 0, "value": 1}),
        ("insert_table_row", {}),
        ("insert_table_column", {}),
        ("set_table_data", {"data": [[1]], "resize": True}),
        ("set_table_options", {"header": True}),
    ):
        _invalid(path, _op(name, slide=0, shape_id=title, **extra), match="is not a table")
    _invalid(path, _op("insert_table_row", slide=0, shape_id=999), match="No shape with id 999")
    _invalid(path, _op("insert_table_row", slide=7, shape_id=2))


# -- limits ---------------------------------------------------------------------------


def test_table_size_limits(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    base = {"slide": 0, "left": 0, "top": 0, "width": "20cm"}
    rows = MAX_PPTX_TABLE_CELLS // MAX_PPTX_TABLE_COLS + 1
    _invalid(path, _op("add_table", rows=rows, cols=MAX_PPTX_TABLE_COLS, **base), match="cells")
    _invalid(path, _op("add_table", rows=MAX_PPTX_TABLE_ROWS + 1, cols=1, **base))
    _invalid(path, _op("add_table", rows=1, cols=MAX_PPTX_TABLE_COLS + 1, **base))
    _invalid(path, _op("add_table", data=[[1] * (MAX_PPTX_TABLE_COLS + 1)], **base))
    _invalid(
        path,
        _op("add_table", data=[["x" * (MAX_PPTX_TEXT // 2 + 1)] * 2], **base),
        match="characters",
    )

    cols = MAX_PPTX_TABLE_COLS // 2
    _apply(path, _op("add_table", rows=MAX_PPTX_TABLE_CELLS // cols, cols=cols, **base))
    (shape_id,) = _table_ids(path)
    ident = {"slide": 0, "shape_id": shape_id}
    _invalid(path, _op("insert_table_row", **ident), match="cells")
    _invalid(path, _op("insert_table_column", **ident), match="cells")
    _invalid(
        path,
        _op(
            "set_table_data",
            **ident,
            data=[[1]],
            start_row=MAX_PPTX_TABLE_CELLS // cols,
            resize=True,
        ),
        match="cells",
    )
    # writing inside the existing grid is not growth
    last = MAX_PPTX_TABLE_CELLS // cols - 1
    _apply(path, _op("set_table_data", **ident, data=[[1]], start_row=last, resize=True))
    _apply(path, _op("delete_table_row", **ident, index=0), _op("insert_table_row", **ident))
    assert _info(path, shape_id).rows == last + 1


def test_failed_table_batch_changes_nothing(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    ident = {"slide": 0, "shape_id": shape_id}
    _invalid(
        path,
        _op("insert_table_row", **ident, values=["a", "b"]),
        _op("merge_table_cells", **ident, row1=0, col1=0, row2=0, col2=1),
        _op("delete_table_column", **ident, index=0),
        match=r"operations\[2\]",
    )
    assert _info(path, shape_id).rows == 3


def test_table_undo_redo(tmp_path: Path) -> None:
    path, shape_id = _with_table(tmp_path)
    editor = DocumentEditor(path, "pptx")
    before = path.read_bytes()
    editor.apply([_op("delete_table_row", slide=0, shape_id=shape_id, index=1)])
    assert _info(path, shape_id).rows == 2
    editor.undo()
    assert path.read_bytes() == before
    editor.redo()
    assert _info(path, shape_id).rows == 2
