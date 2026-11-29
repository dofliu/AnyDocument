"""Unit tests for DOCX edit operations (T103b)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from docx import Document as load_docx
from docx.oxml import parse_xml

import anydoc
from anydoc.formats.docx import DocxDocument
from anydoc.server.edits import (
    DocumentEditor,
    InvalidOperationError,
    editable_formats,
    operation_specs,
)
from tests.fixtures.generate import BODY, TABLE_HEADER, TITLE, make_docx

NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx(tmp_path: Path, data: bytes | None = None) -> Path:
    folder = tmp_path / "session"
    folder.mkdir(exist_ok=True)
    path = folder / "doc.docx"
    path.write_bytes(make_docx() if data is None else data)
    return path


def _op(name: str, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _texts(path: Path) -> list[str]:
    return [p.text for p in load_docx(str(path)).paragraphs]


def _open(path: Path) -> DocxDocument:
    doc = anydoc.open(path)
    assert isinstance(doc, DocxDocument)
    return doc


def _tracked_bytes() -> bytes:
    doc = load_docx()
    body = doc.element.body
    sect = body.find(f"{{{NS}}}sectPr")
    for xml in (
        '<w:p><w:r><w:t xml:space="preserve">保留 </w:t></w:r>'
        '<w:ins w:id="1" w:author="Alice" w:date="2026-01-01T00:00:00Z">'
        "<w:r><w:t>新增</w:t></w:r></w:ins>"
        '<w:del w:id="2" w:author="Bob" w:date="2026-01-02T00:00:00Z">'
        "<w:r><w:delText>刪除</w:delText></w:r></w:del></w:p>",
    ):
        el = parse_xml(xml.replace("<w:p>", f'<w:p xmlns:w="{NS}">', 1))
        sect.addprevious(el)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# -- registry -------------------------------------------------------------------------


def test_docx_is_editable_and_lists_operations() -> None:
    assert {"pdf", "docx"} <= set(editable_formats())
    names = {spec.name for spec in operation_specs("docx")}
    assert {
        "add_paragraph",
        "add_heading",
        "add_list",
        "add_page_break",
        "replace_text",
        "add_table",
        "set_cell",
        "set_page_size",
        "set_margins",
        "accept_revisions",
        "reject_revisions",
        "add_comment",
        "delete_comment",
    } <= names
    for spec in operation_specs("docx"):
        assert spec.format == "docx"
        assert spec.description
        schema = spec.schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False
        assert "source" not in schema.get("properties", {})


# -- paragraphs -----------------------------------------------------------------------


def test_paragraph_heading_list_and_page_break(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    result = DocumentEditor(path, "docx").apply(
        [
            _op("add_heading", text="第二章", level=2),
            _op("add_paragraph", text="粗體段落", bold=True, color="#FF0000", alignment="center"),
            _op("add_list", items=["甲", "乙"], ordered=True),
            {"op": "add_page_break"},
            _op("add_paragraph", text="結尾"),
        ]
    )
    assert result.version == 1
    doc = load_docx(str(path))
    paragraphs = doc.paragraphs
    texts = [p.text for p in paragraphs]
    assert texts[:2] == [TITLE, BODY]
    assert texts[2:5] == ["第二章", "粗體段落", "甲"]
    assert texts[-1] == "結尾"
    assert paragraphs[2].style.name == "Heading 2"
    bold = paragraphs[3]
    assert bold.runs[0].bold is True
    assert str(bold.runs[0].font.color.rgb) == "FF0000"
    assert paragraphs[4].style.name == "List Number"
    assert any(br.get(f"{{{NS}}}type") == "page" for br in doc.element.body.iter(f"{{{NS}}}br"))


def test_insert_set_and_delete_paragraph(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    DocumentEditor(path, "docx").apply(
        [
            _op("insert_paragraph", index=0, text="插入"),
            _op("set_paragraph_text", index=-1, text="改寫", italic=True),
            _op("delete_paragraph", index=0),
        ]
    )
    doc = load_docx(str(path))
    assert [p.text for p in doc.paragraphs] == ["插入", "改寫"]
    assert doc.paragraphs[1].runs[0].italic is True


def test_replace_text(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    DocumentEditor(path, "docx").apply(
        [
            _op("replace_text", find="測試", replace="範例"),
            _op("replace_text", find=r"\d+", replace="N", regex=True, count=1),
        ]
    )
    doc = load_docx(str(path))
    assert doc.paragraphs[0].text == TITLE.replace("測試", "範例")
    assert "測試" not in doc.paragraphs[1].text
    cells = [c.text for row in doc.tables[0].rows for c in row.cells]
    assert cells.count("N") == 1


# -- tables ---------------------------------------------------------------------------


def test_table_operations(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    DocumentEditor(path, "docx").apply(
        [
            _op("add_table", rows=[["A", "B", "C"], [1, 2.5, None]], header=True),
            _op("set_cell", table=1, row=1, col=0, text="一", bold=True),
            _op("add_table_row", table=1, values=["x", "y", "z"]),
            _op("add_table_column", table=1, values=["D", "4", "w"], width_mm=20),
            _op("shade_cell", table=1, row=0, col=0, color="FFFF00"),
            _op("set_table_borders", table=1, style="double", size=1, edges=["top", "bottom"]),
            _op("set_column_width", table=1, index=0, width=30),
            _op("set_row_height", table=1, index=0, height=10, unit="pt"),
            _op("delete_table_row", table=0, index=3),
            _op("delete_table_column", table=0, index=2),
            _op("merge_cells", table=1, top=2, left=0, bottom=2, right=1),
        ]
    )
    doc = _open(path)
    try:
        tables = doc.tables()
        assert len(tables) == 2
        assert tables[0].rows[0] == list(TABLE_HEADER[:2])
        assert len(tables[0].rows) == 3
        assert tables[1].rows[0] == ["A", "B", "C", "D"]
        assert tables[1].rows[1][0] == "一"
        assert tables[1].rows[2][3] == "w"
    finally:
        doc.close()
    raw = load_docx(str(path)).tables[1]
    assert raw.cell(1, 0).paragraphs[0].runs[0].bold is True
    assert raw.cell(2, 0)._tc is raw.cell(2, 1)._tc  # merged


def test_table_index_out_of_range_is_invalid(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=r"operations\[0\] \(set_cell\)|table"):
        DocumentEditor(path, "docx").apply([_op("set_cell", table=5, row=0, col=0, text="x")])
    assert path.read_bytes() == before


# -- page setup, header/footer, TOC ---------------------------------------------------


def test_page_setup_and_header_footer(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    DocumentEditor(path, "docx").apply(
        [
            _op("set_page_size", paper="A4"),
            _op("set_orientation", orientation="landscape"),
            _op("set_margins", top=20, bottom=20, left=15, right=15),
            _op("set_header", text="頁首", alignment="right"),
            _op("set_footer", text="第 {page} 頁，共 {pages} 頁"),
            _op("add_section", start_type="continuous"),
            _op("add_page_number", section=1, position="header", template="- {page} -"),
        ]
    )
    doc = _open(path)
    try:
        first = doc.sections()[0]
        assert first.paper == "A4"
        assert first.orientation == "landscape"
        assert first.page_width > first.page_height
        assert first.margin_top == 20.0 and first.margin_left == 15.0
        assert len(doc.sections()) == 2
        assert doc.sections()[1].start_type == "continuous"
        assert doc.header_footer_fields("footer") == ["PAGE", "NUMPAGES"]
        assert doc.header_footer_fields("header", section=1) == ["PAGE"]
        assert doc.headers_footers()[0]["header"] == "頁首"
    finally:
        doc.close()


def test_add_and_remove_toc(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    editor = DocumentEditor(path, "docx")
    editor.apply([_op("add_toc", levels="1-2", index=0, title="目次")])
    doc = _open(path)
    try:
        assert doc.has_toc()
        assert TITLE in doc.toc_info()["entries"]
    finally:
        doc.close()
    editor.apply([{"op": "remove_toc"}])
    doc = _open(path)
    try:
        assert not doc.has_toc()
    finally:
        doc.close()


# -- review ---------------------------------------------------------------------------


def test_accept_and_reject_revisions(tmp_path: Path) -> None:
    path = _docx(tmp_path, _tracked_bytes())
    editor = DocumentEditor(path, "docx")
    editor.apply([_op("accept_revisions", author="Alice"), _op("reject_revisions", ids=[2])])
    doc = _open(path)
    try:
        assert not doc.has_revisions()
    finally:
        doc.close()
    assert _texts(path)[0] == "保留 新增刪除"
    editor.undo()
    doc = _open(path)
    try:
        assert len(doc.revisions()) == 2
    finally:
        doc.close()
    editor.apply([{"op": "reject_revisions"}])
    assert _texts(path)[0] == "保留 刪除"


def test_track_changes_comments_and_properties(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    editor = DocumentEditor(path, "docx")
    editor.apply(
        [
            _op("set_track_changes", enabled=True),
            _op("add_comment", text="請確認", match="繁體中文", author="Reviewer", initials="R"),
            _op("add_comment", text="標題意見", paragraph=0),
            _op("set_properties", title="新標題", keywords="a, b"),
        ]
    )
    doc = _open(path)
    try:
        assert doc.track_changes() is True
        comments = doc.comments()
        assert [c.text for c in comments] == ["請確認", "標題意見"]
        assert comments[0].author == "Reviewer"
        assert doc.metadata.title == "新標題"
        first_id = comments[0].id
    finally:
        doc.close()
    editor.apply([_op("delete_comment", comment_id=first_id)])
    doc = _open(path)
    try:
        assert [c.text for c in doc.comments()] == ["標題意見"]
    finally:
        doc.close()


# -- validation -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("operations", "message"),
    [
        ([_op("add_heading", text="x", level=10)], "level"),
        ([_op("add_list", items=[])], "items"),
        ([_op("add_paragraph", text="x", alignment="middle")], "alignment"),
        ([_op("add_paragraph", text="x", color="red")], "color"),
        ([_op("add_paragraph", text="x", style="No Such Style")], "add_paragraph"),
        ([_op("replace_text", find="")], "find"),
        ([_op("set_orientation", orientation="sideways")], "orientation"),
        ([_op("set_page_size", paper="Z9")], "paper"),
        ([_op("set_margins", top=-1)], "top"),
        ([_op("add_toc", levels="all")], "levels"),
        ([_op("delete_paragraph", index=99)], "delete_paragraph"),
        ([_op("delete_comment", comment_id=42)], "delete_comment"),
        ([_op("add_comment", text="x", match="不存在的文字")], "add_comment"),
        ([_op("add_image", source="/etc/passwd")], "unknown operation"),
        ([_op("set_cell", table=0, row=0, col=0, text="x", font_path="/x")], "font_path"),
    ],
)
def test_invalid_docx_operations(tmp_path: Path, operations: list[Any], message: str) -> None:
    path = _docx(tmp_path)
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=message):
        DocumentEditor(path, "docx").apply(operations)
    assert path.read_bytes() == before
    assert DocumentEditor(path, "docx").history().version == 0


def test_failed_batch_keeps_docx_unchanged(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=r"operations\[1\]"):
        DocumentEditor(path, "docx").apply(
            [_op("add_paragraph", text="新段落"), _op("delete_table_row", table=0, index=50)]
        )
    assert path.read_bytes() == before


def test_docx_undo_redo_round_trip(tmp_path: Path) -> None:
    path = _docx(tmp_path)
    editor = DocumentEditor(path, "docx")
    original = _texts(path)
    editor.apply([_op("add_paragraph", text="第一次")])
    editor.apply([_op("replace_text", find="第一次", replace="第二次")])
    assert _texts(path)[-1] == "第二次"
    editor.undo()
    assert _texts(path)[-1] == "第一次"
    editor.undo()
    assert _texts(path) == original
    editor.redo()
    editor.redo()
    assert _texts(path)[-1] == "第二次"
    history = editor.history()
    assert history.version == 2 and not history.can_redo
