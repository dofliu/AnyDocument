"""Unit tests for edit operations and undo/redo snapshots (T103a)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader, PdfWriter

from anydoc.core.errors import OperationNotSupportedError, SecurityLimitError
from anydoc.server.edits import (
    MAX_OPERATIONS,
    VERSIONS_DIR_NAME,
    DocumentEditor,
    EditHistory,
    HistoryEntry,
    InvalidOperationError,
    NothingToRedoError,
    NothingToUndoError,
    editable_formats,
    operation_specs,
)
from tests.fixtures.generate import make_pdf


def _pdf(tmp_path: Path, name: str = "doc.pdf", data: bytes | None = None) -> Path:
    folder = tmp_path / "session"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(make_pdf() if data is None else data)
    return path


def _reader(path: Path) -> PdfReader:
    return PdfReader(io.BytesIO(path.read_bytes()))


def _rotations(path: Path) -> list[int]:
    return [int(p.get("/Rotate", 0)) for p in _reader(path).pages]


def _op(name: str, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


class Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        self.now += 1
        return self.now


# -- registry -------------------------------------------------------------------------


def test_pdf_is_editable_and_lists_operations() -> None:
    assert "pdf" in editable_formats()
    names = {spec.name for spec in operation_specs("pdf")}
    assert {
        "rotate_pages",
        "reorder_pages",
        "delete_pages",
        "insert_blank_page",
        "merge",
        "add_text_watermark",
        "add_highlight",
        "add_bookmark",
        "fill_form",
    } <= names
    for spec in operation_specs("pdf"):
        assert spec.format == "pdf"
        assert spec.description
        schema = spec.schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False


def test_unknown_format_has_no_operations() -> None:
    assert operation_specs("csv") == []
    assert operation_specs("nope") == []


def test_dangerous_options_are_not_exposed() -> None:
    for spec in operation_specs("pdf"):
        props = spec.schema().get("properties", {})
        assert "font_path" not in props
        assert "password" not in props


# -- applying ---------------------------------------------------------------------------


def test_apply_rotates_and_records_history(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf")
    assert editor.history() == EditHistory(version=0)
    result = editor.apply([_op("rotate_pages", angle=90, pages=[1])])
    assert _rotations(path) == [0, 90]
    assert result.version == 1
    assert result.operations == ("rotate_pages",)
    assert result.size == path.stat().st_size
    history = editor.history()
    assert history.version == 1
    assert history.can_undo and not history.can_redo
    assert [e.version for e in history.undo] == [0]
    assert history.undo[0].operations == ("rotate_pages",)


def test_batch_applies_in_order(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf")
    editor.apply(
        [
            _op("insert_blank_page", index=0, size=[200, 300]),
            _op("reorder_pages", order=[1, 2, 0]),
            _op("delete_pages", pages=[1]),
        ]
    )
    reader = _reader(path)
    assert len(reader.pages) == 2
    assert "Page two" not in (reader.pages[0].extract_text() or "")
    assert [float(v) for v in reader.pages[1].mediabox[2:]] == [200.0, 300.0]
    assert editor.history().undo[0].operations == (
        "insert_blank_page",
        "reorder_pages",
        "delete_pages",
    )


def test_failed_batch_changes_nothing(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    before = path.read_bytes()
    stamp = path.stat().st_mtime_ns
    editor = DocumentEditor(path, "pdf")
    with pytest.raises(InvalidOperationError, match=r"operations\[1\] \(delete_pages\)"):
        editor.apply([_op("rotate_pages", angle=90), _op("delete_pages", pages=[7])])
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == stamp
    assert editor.history() == EditHistory(version=0)
    leftovers = [p.name for p in path.parent.iterdir() if p.name.startswith(".edit-")]
    assert leftovers == []


@pytest.mark.parametrize(
    ("operations", "message"),
    [
        ([], "No operations"),
        (["rotate_pages"], "expected an object"),
        ([{"op": "explode"}], "unknown operation 'explode'"),
        ([{"op": 3}], "unknown operation"),
        ([{"op": "rotate_pages", "params": [90]}], "'params' must be an object"),
        ([{"op": "rotate_pages", "angle": 90}], "unexpected keys"),
        ([_op("rotate_pages")], "angle"),
        ([_op("rotate_pages", angle="x")], "angle"),
        ([_op("add_text_watermark", text="A", font_path="/etc/passwd")], "font_path"),
        ([_op("delete_pages", pages=[])], "pages"),
        ([_op("add_highlight", page=0, rects=[[1, 2, 3]])], "rects"),
        ([_op("rotate_pages", angle=45)], "multiple of 90"),
        ([_op("reorder_pages", order=[0, 0])], "reorder_pages"),
        ([_op("add_bookmark", title="X", page=9)], "add_bookmark"),
    ],
)
def test_invalid_operations_rejected(tmp_path: Path, operations: list[Any], message: str) -> None:
    path = _pdf(tmp_path)
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=message):
        DocumentEditor(path, "pdf").apply(operations)
    assert path.read_bytes() == before


def test_too_many_operations(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    ops = [_op("rotate_pages", angle=90)] * (MAX_OPERATIONS + 1)
    with pytest.raises(InvalidOperationError, match="At most"):
        DocumentEditor(path, "pdf").apply(ops)


def test_params_may_be_omitted_or_null(tmp_path: Path) -> None:
    path = _pdf(tmp_path, data=_with_bookmark())
    DocumentEditor(path, "pdf").apply([{"op": "remove_bookmarks", "params": None}])
    assert not _reader(path).outline


def test_unsupported_format(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_text("a,b\n1,2\n")
    with pytest.raises(OperationNotSupportedError, match="csv"):
        DocumentEditor(path, "csv").apply([_op("anything")])


def test_size_limit_rejects_and_keeps_file(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    before = path.read_bytes()
    editor = DocumentEditor(path, "pdf", max_bytes=len(before))
    with pytest.raises(SecurityLimitError):
        editor.apply([_op("add_text_watermark", text="CONFIDENTIAL", tile=True)])
    assert path.read_bytes() == before
    assert editor.history().version == 0


def _with_bookmark() -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf())))
    writer.add_outline_item(title="Start", page_number=0)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_annotations_and_bookmarks(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    DocumentEditor(path, "pdf").apply(
        [
            _op("add_highlight", page=0, rects=[[70, 750, 300, 775]], contents="重點"),
            _op("add_rectangle", page=1, rect=[50, 50, 150, 150], fill="00FF00"),
            _op("add_text_annotation", page=0, text="備註", point=[100, 100]),
            _op("add_stamp", page=1, label="APPROVED", rect=[300, 600, 500, 650]),
            _op(
                "set_bookmarks",
                bookmarks=[
                    {"title": "第一頁", "page": 0},
                    {"title": "第二頁", "page": 1, "level": 1},
                ],
            ),
            _op("add_bookmark", title="End", page=1),
        ]
    )
    reader = _reader(path)
    subtypes = [
        str(a.get_object()["/Subtype"]) for page in reader.pages for a in page.get("/Annots", [])
    ]
    assert subtypes.count("/Highlight") == 1
    assert "/Square" in subtypes and "/Stamp" in subtypes and "/Text" in subtypes
    titles = [item.title for item in reader.outline if not isinstance(item, list)]
    assert titles == ["第一頁", "End"]

    DocumentEditor(path, "pdf").apply(
        [_op("remove_annotations", types=["Highlight"]), _op("remove_bookmarks")]
    )
    reader = _reader(path)
    subtypes = [
        str(a.get_object()["/Subtype"]) for page in reader.pages for a in page.get("/Annots", [])
    ]
    assert "/Highlight" not in subtypes and "/Stamp" in subtypes
    assert not reader.outline


def test_stamping_operations(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    DocumentEditor(path, "pdf").apply(
        [
            _op("add_text_watermark", text="DRAFT", pages=[0], opacity=0.5),
            _op("add_header_footer", header=["L", "C", "R"], footer="Footer {page}"),
            _op("add_page_numbers", fmt="p{page}/{total}", position="bottom-right"),
        ]
    )
    reader = _reader(path)
    first = reader.pages[0].extract_text() or ""
    second = reader.pages[1].extract_text() or ""
    assert "DRAFT" in first and "DRAFT" not in second
    assert "Footer 2" in second
    assert "p1/2" in first and "p2/2" in second


def _form_pdf() -> bytes:
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.acroForm.textfield(name="name", x=72, y=700, width=200, height=20)
    c.showPage()
    c.save()
    return buf.getvalue()


def test_fill_and_flatten_form(tmp_path: Path) -> None:
    path = _pdf(tmp_path, data=_form_pdf())
    editor = DocumentEditor(path, "pdf")
    editor.apply([_op("fill_form", values={"name": "王小明"})])
    fields = _reader(path).get_fields() or {}
    assert fields["name"].get("/V") == "王小明"
    with pytest.raises(InvalidOperationError, match="No such form field"):
        editor.apply([_op("fill_form", values={"missing": "x"})])
    editor.apply([_op("flatten_form")])
    assert not _reader(path).get_fields()


def test_merge_with_resolver(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    other = tmp_path / "other.pdf"
    other.write_bytes(make_pdf())
    text = tmp_path / "x.csv"
    text.write_text("a\n")
    lookup = {"o": (other, "pdf"), "c": (text, "csv")}
    editor = DocumentEditor(path, "pdf")
    editor.apply([_op("merge", documents=["o", "o"])], resolve=lookup.__getitem__)
    assert len(_reader(path).pages) == 6
    with pytest.raises(InvalidOperationError, match="not pdf"):
        editor.apply([_op("merge", documents=["c"])], resolve=lookup.__getitem__)
    with pytest.raises(InvalidOperationError, match="other document sessions"):
        editor.apply([_op("merge", documents=["o"])])


def test_encrypted_pdf_not_editable(tmp_path: Path) -> None:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf())))
    writer.encrypt("", "owner")
    out = io.BytesIO()
    writer.write(out)
    path = _pdf(tmp_path, data=out.getvalue())
    with pytest.raises(OperationNotSupportedError, match="encrypted"):
        DocumentEditor(path, "pdf").apply([_op("rotate_pages", angle=90)])


# -- undo / redo ------------------------------------------------------------------------


def test_undo_redo_cycle(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    original = path.read_bytes()
    editor = DocumentEditor(path, "pdf", clock=Clock())
    editor.apply([_op("rotate_pages", angle=90)])
    after_first = path.read_bytes()
    editor.apply([_op("delete_pages", pages=[0])])
    assert len(_reader(path).pages) == 1

    result = editor.undo()
    assert result.version == 1
    assert result.operations == ("delete_pages",)
    assert path.read_bytes() == after_first
    result = editor.undo()
    assert result.version == 0
    assert path.read_bytes() == original
    assert result.history.can_redo and not result.history.can_undo
    with pytest.raises(NothingToUndoError):
        editor.undo()

    assert editor.redo().version == 1
    assert path.read_bytes() == after_first
    result = editor.redo()
    assert result.version == 2
    assert len(_reader(path).pages) == 1
    with pytest.raises(NothingToRedoError):
        editor.redo()
    history = editor.history()
    assert [e.version for e in history.undo] == [0, 1]
    assert [e.operations for e in history.undo] == [("rotate_pages",), ("delete_pages",)]


def test_new_edit_clears_redo(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf")
    editor.apply([_op("rotate_pages", angle=90)])
    editor.undo()
    result = editor.apply([_op("rotate_pages", angle=180)])
    assert result.version == 2  # version ids are never reused
    assert not result.history.can_redo
    assert _rotations(path) == [180, 180]
    snaps = sorted(p.name for p in (path.parent / VERSIONS_DIR_NAME).glob("*.snap"))
    assert snaps == ["v0.snap"]
    with pytest.raises(NothingToRedoError):
        editor.redo()


def test_history_is_bounded(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf", max_history=2)
    for _ in range(4):
        editor.apply([_op("rotate_pages", angle=90)])
    history = editor.history()
    assert history.version == 4
    assert [e.version for e in history.undo] == [2, 3]
    snaps = sorted(p.name for p in (path.parent / VERSIONS_DIR_NAME).glob("*.snap"))
    assert snaps == ["v2.snap", "v3.snap"]
    editor.undo()
    editor.undo()
    assert _rotations(path) == [180, 180]
    with pytest.raises(NothingToUndoError):
        editor.undo()
    editor.redo()
    editor.redo()
    assert [r % 360 for r in _rotations(path)] == [0, 0]  # 4 x 90


def test_redo_respects_history_bound(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf", max_history=1)
    editor.apply([_op("rotate_pages", angle=90)])
    editor.undo()
    editor.redo()
    assert len(editor.history().undo) == 1


def test_history_survives_new_editor_instance(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    DocumentEditor(path, "pdf").apply([_op("rotate_pages", angle=90)])
    assert DocumentEditor(path, "pdf").undo().version == 0
    assert _rotations(path) == [0, 0]


def test_corrupt_history_resets(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    folder = path.parent / VERSIONS_DIR_NAME
    folder.mkdir()
    (folder / "history.json").write_text("{not json")
    assert DocumentEditor(path, "pdf").history() == EditHistory(version=0)


def test_missing_snapshot_reported(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf")
    editor.apply([_op("rotate_pages", angle=90)])
    (path.parent / VERSIONS_DIR_NAME / "v0.snap").unlink()
    with pytest.raises(Exception, match="snapshot 0 is missing"):
        editor.undo()


def test_replacement_always_changes_stamp(tmp_path: Path) -> None:
    path = _pdf(tmp_path)
    editor = DocumentEditor(path, "pdf")
    editor.apply([_op("rotate_pages", angle=90)])
    # Force the restored snapshot to look identical to the current file's stamp.
    stat = path.stat()
    snap = path.parent / VERSIONS_DIR_NAME / "v0.snap"
    os.utime(snap, ns=(stat.st_mtime_ns, stat.st_mtime_ns))
    before = (path.stat().st_mtime_ns, path.stat().st_size)
    editor.undo()
    assert (path.stat().st_mtime_ns, path.stat().st_size) != before


def test_history_serialisation_round_trip() -> None:
    history = EditHistory(
        version=3,
        next_version=5,
        undo=(HistoryEntry(0, ("rotate_pages",), 1.5, 10),),
        redo=(HistoryEntry(4, ("merge", "delete_pages"), 2.5, 20),),
    )
    raw = json.loads(json.dumps(history.to_dict()))
    assert EditHistory.from_dict(raw) == history


def test_max_history_validated(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        DocumentEditor(tmp_path / "a.pdf", "pdf", max_history=0)
