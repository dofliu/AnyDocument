"""Round-trip tests for DOCX edit operations (T103b): edit -> save -> reopen -> undo."""

from __future__ import annotations

from pathlib import Path

import pytest

import anydoc
from anydoc.formats.docx import DocxDocument
from anydoc.server.edits import DocumentEditor
from tests.fixtures.generate import make_docx


def _session(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "報告.docx"
    path.write_bytes(make_docx())
    return path


_BATCH = [
    {"op": "add_heading", "params": {"text": "結論", "level": 1}},
    {"op": "add_paragraph", "params": {"text": "本段由編輯端點新增。", "bold": True}},
    {"op": "add_table", "params": {"rows": [["項目", "值"], ["甲", 1]], "header": True}},
    {"op": "replace_text", "params": {"find": "樣本", "replace": "範本"}},
    {"op": "set_page_size", "params": {"paper": "B5"}},
    {"op": "set_footer", "params": {"text": "{page}/{pages}"}},
    {"op": "add_comment", "params": {"text": "請複核", "match": "編輯端點"}},
    {"op": "set_track_changes", "params": {"enabled": True}},
]


def test_edited_docx_reopens_with_all_changes(tmp_path: Path) -> None:
    path = _session(tmp_path)
    DocumentEditor(path, "docx").apply(_BATCH)
    doc = anydoc.open(path)
    assert isinstance(doc, DocxDocument)
    try:
        assert [h.text for h in doc.headings()][-1] == "結論"
        assert "本段由編輯端點新增。" in doc.text()
        assert "範本" in doc.text() and "樣本" not in doc.text()
        assert doc.tables()[-1].rows == [["項目", "值"], ["甲", "1"]]
        assert doc.sections()[0].paper == "B5"
        assert doc.header_footer_fields("footer") == ["PAGE", "NUMPAGES"]
        assert [c.text for c in doc.comments()] == ["請複核"]
        assert doc.track_changes() is True
        # The re-opened document can itself be saved again without loss.
        again = tmp_path / "again.docx"
        doc.save(again)
    finally:
        doc.close()
    reopened = anydoc.open(again)
    try:
        assert "本段由編輯端點新增。" in reopened.text()
    finally:
        reopened.close()


def test_undo_restores_original_bytes(tmp_path: Path) -> None:
    path = _session(tmp_path)
    original = path.read_bytes()
    editor = DocumentEditor(path, "docx")
    editor.apply(_BATCH[:3])
    editor.apply(_BATCH[3:])
    edited = path.read_bytes()
    editor.undo()
    editor.undo()
    assert path.read_bytes() == original
    editor.redo()
    editor.redo()
    assert path.read_bytes() == edited


@pytest.mark.requires("libreoffice")
def test_edited_docx_converts_with_libreoffice(tmp_path: Path) -> None:
    from anydoc.external.libreoffice import convert_with_libreoffice

    path = _session(tmp_path)
    DocumentEditor(path, "docx").apply(_BATCH)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    pdf = convert_with_libreoffice(path, "pdf", out_dir)
    assert pdf.read_bytes().startswith(b"%PDF")
