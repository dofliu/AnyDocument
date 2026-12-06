"""Unit tests for part selection in anydoc.server.conversions (T105)."""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from anydoc.core.convert import ConversionGraph, ConversionPathError, Converter
from anydoc.server import conversions as conv
from anydoc.server.conversions import (
    MAX_PARTS,
    PART_PARAMS,
    InvalidPartSelectionError,
    convert_document,
    parse_part_selection,
)
from anydoc.server.views import CACHE_DIR_NAME

# -- parse_part_selection ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("all", [0, 1, 2, 3, 4]),
        (" ALL ", [0, 1, 2, 3, 4]),
        ("*", [0, 1, 2, 3, 4]),
        ("1", [0]),
        ("5", [4]),
        ("2-4", [1, 2, 3]),
        (" 2 - 4 ", [1, 2, 3]),
        ("4-", [3, 4]),
        ("-2", [0, 1]),
        ("3,1", [2, 0]),
        ("1-3,2,5,1", [0, 1, 2, 4]),
        ("3-3", [2]),
    ],
)
def test_parse_part_selection(spec: str, expected: list[int]) -> None:
    assert parse_part_selection(spec, 5) == expected


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("0", "out of range"),
        ("6", "out of range"),
        ("2-9", "out of range"),
        ("4-2", "Descending"),
        ("abc", "Invalid"),
        ("1,,2", "Invalid"),
        ("-", "Invalid"),
        ("", "Invalid"),
        ("1.5", "Invalid"),
        ("1-2-3", "Invalid"),
        ("+1", "Invalid"),
    ],
)
def test_parse_part_selection_errors(spec: str, message: str) -> None:
    with pytest.raises(InvalidPartSelectionError, match=message):
        parse_part_selection(spec, 5)


def test_parse_part_selection_no_parts() -> None:
    with pytest.raises(InvalidPartSelectionError, match="no pages"):
        parse_part_selection("all", 0)


def test_parse_part_selection_limit() -> None:
    assert len(parse_part_selection("all", MAX_PARTS)) == MAX_PARTS
    with pytest.raises(InvalidPartSelectionError, match="Too many"):
        parse_part_selection("all", MAX_PARTS + 1)
    with pytest.raises(InvalidPartSelectionError, match="Too many"):
        parse_part_selection(f"1-{MAX_PARTS + 1}", MAX_PARTS + 1)


def test_parse_part_selection_names() -> None:
    names: list[str | None] = ["成績", "Notes", "2024-Q1", "a,b", None]
    assert parse_part_selection("成績", 5, names=names, unit="sheet") == [0]
    assert parse_part_selection("notes", 5, names=names, unit="sheet") == [1]
    assert parse_part_selection("2024-Q1", 5, names=names, unit="sheet") == [2]
    assert parse_part_selection("a,b", 5, names=names, unit="sheet") == [3]
    assert parse_part_selection("Notes,1,5", 5, names=names, unit="sheet") == [1, 0, 4]
    with pytest.raises(InvalidPartSelectionError, match="Invalid sheet"):
        parse_part_selection("Missing", 5, names=names, unit="sheet")


def test_parse_part_selection_exact_name_wins_over_folded() -> None:
    names: list[str | None] = ["data", "Data"]
    assert parse_part_selection("Data", 2, names=names, unit="sheet") == [1]
    assert parse_part_selection("DATA", 2, names=names, unit="sheet") == [0]


def test_part_params() -> None:
    assert PART_PARAMS == {"page": "pages", "sheet": "sheet", "frame": "frames"}


# -- convert_document(parts=...) with a fake graph --------------------------------------


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "報告.csv"
    path.write_text("a,b\n1,2\n", encoding="utf-8")
    return path


class PartRecorder:
    """Single-part converter: writes the selected index into the output."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, src: Path, dst: Path) -> None:
        self.part(src, dst, 0)

    def part(self, src: Path, dst: Path, index: int) -> None:
        self.calls.append(index)
        dst.write_bytes(f"part{index}".encode())


def _graph(*edges: Converter) -> ConversionGraph:
    g = ConversionGraph()
    for edge in edges:
        g.add(edge)
    return g


@pytest.fixture
def four_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conv, "_part_names", lambda path: ["A", "B/C", None, "a"])


def _paged(rec: PartRecorder, unit: str = "page") -> Converter:
    return Converter("csv", "png", rec, single_part=unit, part_func=rec.part, name="paged")


def test_convert_parts_single(source: Path, four_parts: None) -> None:
    rec = PartRecorder()
    g = _graph(_paged(rec))
    result = convert_document(source, "csv", "png", graph_=g, parts="3")
    assert not result.archive
    assert result.format == "png" and result.media_type == "image/png"
    assert result.filename == "報告-003.png"
    assert result.path.read_bytes() == b"part2"
    assert result.parts == (3,)
    assert result.partial and result.part_unit == "page" and result.parts_total == 4
    assert result.path.parent == source.parent / CACHE_DIR_NAME
    again = convert_document(source, "csv", "png", graph_=g, parts="3")
    assert again.cached and again.path == result.path
    assert rec.calls == [2]


def test_convert_parts_archive(source: Path, four_parts: None) -> None:
    rec = PartRecorder()
    g = _graph(_paged(rec))
    result = convert_document(source, "csv", "png", graph_=g, parts="all", part_unit="page")
    assert result.archive and result.format == "zip"
    assert result.media_type == "application/zip"
    assert result.filename == "報告-png.zip"
    assert result.parts == (1, 2, 3, 4)
    assert not result.partial and result.parts_total == 4
    with zipfile.ZipFile(result.path) as zf:
        names = zf.namelist()
        assert names == ["報告-001.png", "報告-002.png", "報告-003.png", "報告-004.png"]
        assert [zf.read(n) for n in names] == [b"part0", b"part1", b"part2", b"part3"]
    # Leftover work folders and temporary files are removed.
    cache = sorted(p.name for p in (source.parent / CACHE_DIR_NAME).iterdir())
    assert cache == [result.path.name]
    # A different selection is cached separately; the same one is reused.
    other = convert_document(source, "csv", "png", graph_=g, parts="2,1")
    assert other.path != result.path and other.parts == (2, 1)
    assert convert_document(source, "csv", "png", graph_=g, parts="1-4").cached


def test_convert_parts_sheet_entry_names(source: Path, four_parts: None) -> None:
    rec = PartRecorder()
    g = _graph(_paged(rec, "sheet"))
    result = convert_document(source, "csv", "png", graph_=g, parts="all", part_unit="sheet")
    with zipfile.ZipFile(result.path) as zf:
        # Names are sanitised, unnamed parts are numbered and clashes get a suffix.
        assert zf.namelist() == ["報告-A.png", "報告-B_C.png", "報告-003.png", "報告-a_2.png"]
    single = convert_document(source, "csv", "png", graph_=g, parts="b/c", part_unit="sheet")
    assert single.filename == "報告-B_C.png" and single.parts == (2,)


def test_convert_parts_unit_mismatch(source: Path, four_parts: None) -> None:
    g = _graph(_paged(PartRecorder()))
    with pytest.raises(InvalidPartSelectionError, match="use pages="):
        convert_document(source, "csv", "png", graph_=g, parts="1", part_unit="sheet")


def test_convert_parts_whole_document_target(source: Path) -> None:
    g = _graph(Converter("csv", "json", PartRecorder()))
    with pytest.raises(InvalidPartSelectionError, match="whole document"):
        convert_document(source, "csv", "json", graph_=g, parts="1", part_unit="page")


def test_convert_parts_converter_without_part_func(source: Path, four_parts: None) -> None:
    g = _graph(Converter("csv", "png", PartRecorder(), single_part="page", name="old"))
    with pytest.raises(InvalidPartSelectionError, match="cannot select"):
        convert_document(source, "csv", "png", graph_=g, parts="1")


def test_convert_parts_invalid_selection_does_no_work(source: Path, four_parts: None) -> None:
    rec = PartRecorder()
    g = _graph(_paged(rec))
    with pytest.raises(InvalidPartSelectionError, match="out of range"):
        convert_document(source, "csv", "png", graph_=g, parts="9")
    assert rec.calls == []


def test_convert_parts_later_steps_run_per_part(source: Path, four_parts: None) -> None:
    rec = PartRecorder()
    upstream: list[Path] = []

    def to_pdf(src: Path, dst: Path) -> None:
        upstream.append(src)
        dst.write_bytes(b"pdf")

    def tag(src: Path, dst: Path) -> None:
        dst.write_bytes(src.read_bytes() + b"|tagged")

    g = _graph(
        Converter("csv", "pdf", to_pdf, name="to-pdf"),
        Converter("pdf", "png", rec, single_part="page", part_func=rec.part, name="page"),
        Converter("png", "webp", tag, name="tag"),
    )
    result = convert_document(source, "csv", "webp", graph_=g, parts="2,4")
    assert result.steps == ("to-pdf", "page", "tag")
    with zipfile.ZipFile(result.path) as zf:
        assert [zf.read(n) for n in zf.namelist()] == [b"part1|tagged", b"part3|tagged"]
        assert all(n.endswith(".webp") for n in zf.namelist())
    # The intermediate PDF is cached and shared with other selections.
    convert_document(source, "csv", "webp", graph_=g, parts="1")
    assert len(upstream) == 1


def test_convert_parts_reports_earlier_partial_step(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conv, "_count_parts", lambda path: 5)
    monkeypatch.setattr(conv, "_part_names", lambda path: ["p1", "p2"])
    rec = PartRecorder()
    g = _graph(
        Converter("csv", "pdf", lambda s, d: d.write_bytes(b"pdf"), single_part="sheet"),
        Converter("pdf", "png", rec, single_part="page", part_func=rec.part),
    )
    result = convert_document(source, "csv", "png", graph_=g, parts="all")
    assert result.archive and result.parts == (1, 2)
    assert result.partial and result.part_unit == "sheet" and result.parts_total == 5


def test_convert_parts_failure_leaves_no_files(source: Path, four_parts: None) -> None:
    def broken(src: Path, dst: Path, index: int) -> None:
        if index == 1:
            raise RuntimeError("boom")
        dst.write_bytes(b"ok")

    g = _graph(Converter("csv", "png", broken, single_part="page", part_func=broken))
    with pytest.raises(RuntimeError, match="boom"):
        convert_document(source, "csv", "png", graph_=g, parts="all")
    assert list((source.parent / CACHE_DIR_NAME).iterdir()) == []


def test_convert_parts_no_output(source: Path, four_parts: None) -> None:
    def lazy(src: Path, dst: Path, index: int) -> None:
        return None

    g = _graph(Converter("csv", "png", lazy, single_part="page", part_func=lazy, name="lazy"))
    with pytest.raises(ConversionPathError, match="lazy"):
        convert_document(source, "csv", "png", graph_=g, parts="1")


def test_part_names_of_unreadable_document(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nnot really")
    with pytest.raises(InvalidPartSelectionError, match="Cannot read"):
        conv._part_names(broken)


# -- built-in converters ----------------------------------------------------------------


def test_builtin_single_part_converters_select_parts() -> None:
    from anydoc.converters import load_builtin_converters
    from anydoc.core.convert import graph

    load_builtin_converters()
    lossy = [c for c in graph.converters() if c.single_part]
    assert lossy
    assert all(c.part_func is not None for c in lossy)
    assert all(c.part_func is None for c in graph.converters() if not c.single_part)


def test_builtin_pdf_pages(tmp_path: Path, sample: Callable[[str], Path]) -> None:
    from PIL import Image

    pdf = sample("pdf")
    folder = tmp_path / "s"
    folder.mkdir()
    src = folder / "doc.pdf"
    src.write_bytes(pdf.read_bytes())
    result = convert_document(src, "pdf", "jpg", parts="all")
    with zipfile.ZipFile(result.path) as zf:
        assert zf.namelist() == ["doc-001.jpg", "doc-002.jpg"]
        for name in zf.namelist():
            with zf.open(name) as fh, Image.open(fh) as im:
                assert im.format == "JPEG"
    second = convert_document(src, "pdf", "png", parts="2")
    first = convert_document(src, "pdf", "png")
    assert second.path.read_bytes() != first.path.read_bytes()
