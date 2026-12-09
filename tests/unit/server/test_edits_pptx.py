"""Unit tests for PPTX edit operations (T103d)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation
from pptx.util import Emu

import anydoc
from anydoc.formats.pptx import PptxDocument
from anydoc.server.edits import (
    MAX_PPTX_TEXT,
    DocumentEditor,
    InvalidOperationError,
    editable_formats,
    operation_specs,
)
from tests.fixtures.generate import BODY, TITLE, make_pptx

CM = 360000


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


def _prs(path: Path) -> Any:
    return Presentation(str(path))


def _titles(path: Path) -> list[str]:
    return [s.shapes.title.text if s.shapes.title is not None else "" for s in _prs(path).slides]


def _shape(path: Path, slide: int, text: str) -> Any:
    for shape in _prs(path).slides[slide].shapes:
        if shape.has_text_frame and shape.text_frame.text == text:
            return shape
    raise AssertionError(f"no shape with text {text!r}")


def _title_id(path: Path, slide: int = 0) -> int:
    return int(_prs(path).slides[slide].shapes.title.shape_id)


def _invalid(path: Path, *ops: dict[str, Any], match: str | None = None) -> None:
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=match):
        _apply(path, *ops)
    assert path.read_bytes() == before


# -- registry -------------------------------------------------------------------------


def test_pptx_is_editable_and_lists_operations() -> None:
    assert {"pdf", "docx", "xlsx", "pptx"} <= set(editable_formats())
    names = [spec.name for spec in operation_specs("pptx")]
    assert names == [
        "add_slide",
        "delete_slide",
        "duplicate_slide",
        "move_slide",
        "reorder_slides",
        "set_notes",
        "add_textbox",
        "set_shape_text",
        "add_shape_paragraph",
        "format_text",
        "add_shape",
        "add_line",
        "style_shape",
        "set_geometry",
        "delete_shape",
        "set_z_order",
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
        "add_chart",
        "set_chart_options",
        "update_chart_data",
        "set_slide_layout",
        "rename_layout",
        "remove_unused_layouts",
        "set_background",
        "set_master_text_style",
        "set_theme_colors",
        "set_theme_fonts",
        "apply_theme",
        "set_slide_size",
    ]
    for spec in operation_specs("pptx"):
        assert spec.format == "pptx"
        assert spec.description
        schema = spec.schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False


def test_schema_exposes_shape_kinds_and_required_fields() -> None:
    specs = {spec.name: spec.schema() for spec in operation_specs("pptx")}
    kinds = specs["add_shape"]["properties"]["kind"]["enum"]
    assert {"rectangle", "oval", "star", "callout"} <= set(kinds)
    assert set(specs["add_textbox"]["required"]) == {
        "slide",
        "text",
        "left",
        "top",
        "width",
        "height",
    }
    assert specs["delete_slide"]["required"] == ["index"]
    assert "picture" not in {spec.name for spec in operation_specs("pptx")}


# -- slides ---------------------------------------------------------------------------


def test_add_slide_with_title_body_notes_and_position(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op("add_slide", title="結論", body=["第一點", "第二點"], notes="收尾"),
        _op("add_slide", layout="Title Only", index=0, title="封面"),
    )
    assert _titles(path) == ["封面", TITLE, "第二頁", "結論"]
    prs = _prs(path)
    last = prs.slides[3]
    assert "第一點\n第二點" in [s.text_frame.text for s in last.shapes if s.has_text_frame]
    assert last.notes_slide.notes_text_frame.text == "收尾"
    assert prs.slides[0].slide_layout.name == "Title Only"


def test_add_slide_errors(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("add_slide", layout=99), match=r"operations\[0\] \(add_slide\)")
    _invalid(path, _op("add_slide", layout="不存在"), match="No such layout")
    _invalid(path, _op("add_slide", index=5), match="No such slide")
    _invalid(path, _op("add_slide", layout="Blank", title="x"), match="no title placeholder")
    _invalid(path, _op("add_slide", layout="Title Only", body="x"), match="no body placeholder")
    _invalid(path, _op("add_slide", index=-1), match="greater than or equal to 0")
    _invalid(path, _op("add_slide", layout=""), match="at least 1 character")


def test_delete_duplicate_move_and_reorder(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(path, _op("duplicate_slide", index=1))
    assert _titles(path) == [TITLE, "第二頁", "第二頁"]
    copy = _prs(path).slides[2]
    assert copy.notes_slide.notes_text_frame.text == "講者備忘稿"

    _apply(path, _op("duplicate_slide", index=0, to=0))
    assert _titles(path) == [TITLE, TITLE, "第二頁", "第二頁"]
    _apply(path, _op("delete_slide", index=0), _op("delete_slide", index=2))
    assert _titles(path) == [TITLE, "第二頁"]
    _apply(path, _op("move_slide", index=1, to=0))
    assert _titles(path) == ["第二頁", TITLE]
    _apply(path, _op("reorder_slides", order=[1, 0]))
    assert _titles(path) == [TITLE, "第二頁"]


def test_slide_management_errors(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("delete_slide", index=2), match="No such slide: 2")
    _invalid(path, _op("duplicate_slide", index=0, to=7), match="No such slide")
    _invalid(path, _op("move_slide", index=0, to=2), match="No such slide")
    _invalid(path, _op("reorder_slides", order=[0, 0]), match="permutation")
    _invalid(path, _op("reorder_slides", order=[]), match="at least 1 item")
    _invalid(path, _op("delete_slide"), match="index: Field required")


def test_set_and_clear_notes(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(path, _op("set_notes", index=0, text="開場白"), _op("set_notes", index=1, text=""))
    doc = anydoc.open(path)
    assert isinstance(doc, PptxDocument)
    try:
        assert doc.get_notes(0) == "開場白"
        assert doc.get_notes(1) == ""
    finally:
        doc.close()
    _invalid(path, _op("set_notes", index=3, text="x"), match="No such slide")
    _invalid(path, _op("set_notes", index=0, text="x" * (MAX_PPTX_TEXT + 1)))


# -- text -----------------------------------------------------------------------------


def test_add_textbox_with_units_and_formatting(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op(
            "add_textbox",
            slide=1,
            text=["甲", "乙"],
            left="2cm",
            top="30mm",
            width="3in",
            height=914400,
            bold=True,
            size=20,
            color="#336699",
            font="標楷體",
            align="center",
            anchor="middle",
            fill="FFFF00",
            line_color="none",
        ),
    )
    box = _shape(path, 1, "甲\n乙")
    assert box.left == 2 * CM and box.top == 3 * CM
    assert box.width == Emu(3 * 914400) and box.height == 914400
    run = box.text_frame.paragraphs[0].runs[0]
    assert run.font.bold is True
    assert run.font.size.pt == 20
    assert str(run.font.color.rgb) == "336699"
    assert run.font.name == "標楷體"
    assert str(box.fill.fore_color.rgb) == "FFFF00"


def test_set_text_add_paragraph_and_format(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    title = _title_id(path)
    _apply(
        path,
        _op("set_shape_text", slide=0, shape_id=title, text="新標題"),
        _op("add_shape_paragraph", slide=0, shape_id=title, text="副行", level=1, italic=True),
        _op("format_text", slide=0, shape_id=title, paragraph=0, underline=True, align="right"),
        _op("format_text", slide=0, shape_id=title, auto_size="none", word_wrap=False),
    )
    shape = _prs(path).slides[0].shapes.title
    paras = shape.text_frame.paragraphs
    assert [p.text for p in paras] == ["新標題", "副行"]
    assert paras[1].level == 1 and paras[1].runs[0].font.italic is True
    assert paras[0].runs[0].font.underline is True
    assert paras[1].runs[0].font.underline is None
    assert shape.text_frame.word_wrap is False


def test_text_operation_errors(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    title = _title_id(path)
    _invalid(path, _op("set_shape_text", slide=0, shape_id=999, text="x"), match="No shape")
    _invalid(path, _op("set_shape_text", slide=5, shape_id=title, text="x"), match="No such slide")
    _invalid(
        path,
        _op("format_text", slide=0, shape_id=title, paragraph=4, bold=True),
        match="No such paragraph",
    )
    _invalid(path, _op("format_text", slide=0, shape_id=title, align="middle"))
    _invalid(path, _op("format_text", slide=0, shape_id=title, color="red"))
    _invalid(path, _op("format_text", slide=0, shape_id=title, level=9))
    _invalid(path, _op("add_shape_paragraph", slide=0, shape_id=title, text="x", size=0))
    _invalid(
        path,
        _op("set_shape_text", slide=0, shape_id=title, text=["x"] * 1001),
        match="at most 1000",
    )
    _invalid(
        path,
        _op("set_shape_text", slide=0, shape_id=title, text=["x" * MAX_PPTX_TEXT, "y"]),
        match="longer than",
    )


def test_lengths_are_validated(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    base = {"slide": 0, "text": "x", "left": 0, "top": 0, "width": "1cm", "height": "1cm"}
    for bad in ("2km", "abc", "", "1e9in", 10**12):
        _invalid(path, _op("add_textbox", **{**base, "left": bad}), match="left")
    _invalid(path, _op("add_textbox", **{**base, "width": 0}), match="width must be positive")
    _invalid(path, _op("add_textbox", **{**base, "height": "-1cm"}), match="must be positive")


# -- shapes ---------------------------------------------------------------------------


def test_add_shape_line_style_geometry_and_delete(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op(
            "add_shape",
            slide=0,
            kind="star",
            left="1cm",
            top="1cm",
            width="4cm",
            height="4cm",
            text="星",
            fill="FF0000",
            line_width=2,
        ),
        _op("add_line", slide=0, x1=0, y1=0, x2="5cm", y2="5cm", color="0000FF", width=3),
    )
    star = _shape(path, 0, "星")
    assert str(star.fill.fore_color.rgb) == "FF0000"
    assert star.line.width.pt == 2
    lines = [
        s
        for s in _prs(path).slides[0].shapes
        if s.shape_type is not None and s.name.startswith("Connector")
    ]
    assert len(lines) == 1 and str(lines[0].line.color.rgb) == "0000FF"

    sid = int(star.shape_id)
    _apply(
        path,
        _op("style_shape", slide=0, shape_id=sid, fill="none", line_color="00FF00"),
        _op("set_geometry", slide=0, shape_id=sid, left="2cm", width="6cm", rotation=450),
    )
    star = _shape(path, 0, "星")
    assert star.left == 2 * CM and star.width == 6 * CM and star.top == CM
    assert star.rotation == 90
    assert str(star.line.color.rgb) == "00FF00"

    _apply(path, _op("delete_shape", slide=0, shape_id=sid))
    assert "星" not in [s.text_frame.text for s in _prs(path).slides[0].shapes if s.has_text_frame]


def test_set_z_order(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    title = _title_id(path)

    def order() -> list[int]:
        return [int(s.shape_id) for s in _prs(path).slides[0].shapes]

    _apply(path, _op("set_z_order", slide=0, shape_id=title, position="front"))
    assert order()[-1] == title
    _apply(path, _op("set_z_order", slide=0, shape_id=title, position="back"))
    assert order()[0] == title
    _apply(path, _op("set_z_order", slide=0, shape_id=title, position=1))
    assert order()[1] == title
    _invalid(path, _op("set_z_order", slide=0, shape_id=title, position=9), match="position")
    _invalid(path, _op("set_z_order", slide=0, shape_id=title, position="top"))


def test_shape_operation_errors(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    box = {"slide": 0, "left": 0, "top": 0, "width": "1cm", "height": "1cm"}
    _invalid(path, _op("add_shape", kind="blob", **box), match="kind")
    _invalid(path, _op("add_shape", kind="oval", fill="blue", **box), match="fill")
    _invalid(path, _op("add_shape", kind="oval", line_width=-1, **box), match="line_width")
    _invalid(path, _op("delete_shape", slide=0, shape_id=999), match="No shape with id 999")
    _invalid(path, _op("style_shape", slide=0, shape_id=999, fill="none"), match="No shape")
    _invalid(path, _op("set_geometry", slide=0, shape_id=999, left=0), match="No shape")
    _invalid(path, _op("add_line", slide=9, x1=0, y1=0, x2=1, y2=1), match="No such slide")
    _invalid(path, _op("add_shape", kind="oval", image="/etc/passwd", **box), match="Extra inputs")


# -- batches and undo -----------------------------------------------------------------


def test_failed_batch_changes_nothing(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(
        path,
        _op("add_slide", title="新"),
        _op("delete_slide", index=0),
        _op("delete_shape", slide=0, shape_id=999),
        match=r"operations\[2\] \(delete_shape\)",
    )
    assert _titles(path) == [TITLE, "第二頁"]
    assert DocumentEditor(path, "pptx").history().version == 0


def test_undo_redo_restores_exact_bytes(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    original = path.read_bytes()
    editor = DocumentEditor(path, "pptx")
    result = editor.apply([_op("add_slide", title="新增"), _op("delete_slide", index=0)])
    assert result.operations == ("add_slide", "delete_slide")
    edited = path.read_bytes()
    assert _titles(path) == ["第二頁", "新增"]
    editor.undo()
    assert path.read_bytes() == original
    editor.redo()
    assert path.read_bytes() == edited
    doc = anydoc.open(path)
    try:
        assert "新增" in doc.text() and BODY not in doc.text()
    finally:
        doc.close()


def test_specific_errors_are_not_masked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from anydoc.core.errors import SecurityLimitError

    def boom(self: PptxDocument, index: int) -> None:
        raise SecurityLimitError("too big")

    monkeypatch.setattr(PptxDocument, "delete_slide", boom)
    path = _pptx(tmp_path)
    before = path.read_bytes()
    with pytest.raises(SecurityLimitError):
        _apply(path, _op("delete_slide", index=0))
    assert path.read_bytes() == before
