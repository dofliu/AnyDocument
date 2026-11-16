"""Unit tests for anydoc.server.conversions (T102)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from anydoc.core.convert import ConversionGraph, ConversionPathError, Converter
from anydoc.core.errors import ExternalToolMissingError
from anydoc.server import conversions as conv
from anydoc.server.conversions import (
    UnknownTargetError,
    conversion_targets,
    convert_document,
    output_filename,
    resolve_target,
    target_extension,
    target_media_type,
)
from anydoc.server.views import CACHE_DIR_NAME

MISSING_TOOL = "oda"


@pytest.fixture(autouse=True)
def _missing_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend MISSING_TOOL is not installed, whatever the machine has."""
    import anydoc.external

    real = anydoc.external.is_available

    def fake(tool: str) -> bool:
        return False if tool == MISSING_TOOL else real(tool)

    monkeypatch.setattr(anydoc.external, "is_available", fake)
    monkeypatch.setattr(conv, "is_available", fake)


class Recorder:
    """Converter function that records calls and writes a marker."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, src: Path, dst: Path) -> None:
        self.calls.append((src, dst))
        dst.write_bytes(src.read_bytes() + f"|{self.label}".encode())


def _graph(*edges: Converter) -> ConversionGraph:
    g = ConversionGraph()
    for edge in edges:
        g.add(edge)
    return g


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "報告.csv"
    path.write_text("a,b\n1,2\n", encoding="utf-8")
    return path


# -- target resolution ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("pdf", "pdf"),
        ("PDF", "pdf"),
        (".pdf", "pdf"),
        (" xlsx ", "xlsx"),
        ("md", "markdown"),
        ("markdown", "markdown"),
        ("jpg", "jpeg"),
        ("tif", "tiff"),
        ("htm", "html"),
        ("tab", "tsv"),
    ],
)
def test_resolve_target(target: str, expected: str) -> None:
    assert resolve_target(target) == expected


@pytest.mark.parametrize("target", ["", ".", "xyz", "pdf2", "../pdf"])
def test_resolve_target_unknown(target: str) -> None:
    with pytest.raises(UnknownTargetError) as excinfo:
        resolve_target(target)
    assert excinfo.value.target == target


def test_resolve_target_graph_only_format() -> None:
    g = _graph(Converter("csv", "foo", Recorder("foo")))
    assert resolve_target("FOO", graph_=g) == "foo"


def test_extension_and_media_type() -> None:
    assert target_extension("markdown") == "md"
    assert target_extension("jpeg") == "jpg"
    assert target_extension("pdf") == "pdf"
    assert target_extension("foo") == "foo"
    assert target_media_type("markdown") == "text/markdown"
    assert target_media_type("pdf") == "application/pdf"
    assert target_media_type("no-such-format") == "application/octet-stream"


@pytest.mark.parametrize(
    ("filename", "fmt", "expected"),
    [
        ("報告.docx", "pdf", "報告.pdf"),
        ("report.v2.xlsx", "csv", "report.v2.csv"),
        ("noext", "markdown", "noext.md"),
        ("", "pdf", "document.pdf"),
    ],
)
def test_output_filename(filename: str, fmt: str, expected: str) -> None:
    assert output_filename(filename, fmt) == expected


# -- listing targets ------------------------------------------------------------------


def test_conversion_targets_builtin_csv() -> None:
    targets = {t.format: t for t in conversion_targets("csv")}
    assert {"json", "tsv", "xlsx"} <= set(targets)
    assert "csv" not in targets
    assert targets["json"].steps == ("csv->json",)
    assert targets["json"].available
    assert targets["json"].requires == ()
    assert targets["json"].extension == "json"
    assert targets["json"].media_type == "application/json"


def test_conversion_targets_unknown_source_is_empty() -> None:
    assert conversion_targets("no-such-format") == []


def test_conversion_targets_unavailable_and_order() -> None:
    g = _graph(
        Converter("a", "b", Recorder("b"), cost=2.0, name="a->b"),
        Converter("a", "c", Recorder("c"), cost=1.0),
        Converter("b", "d", Recorder("d"), requires=(MISSING_TOOL,), name="b->d (tool)"),
    )
    targets = conversion_targets("a", graph_=g)
    assert [t.format for t in targets] == ["c", "b", "d"]
    c, b, d = targets
    assert c.steps == ("a->c",) and c.cost == 1.0
    assert b.steps == ("a->b",) and b.available
    assert not d.available
    assert d.requires == (MISSING_TOOL,)
    assert d.steps == ("a->b", "b->d (tool)")
    assert d.cost == 3.0


def test_conversion_targets_prefers_available_chain() -> None:
    g = _graph(
        Converter("a", "z", Recorder("fast"), cost=1.0, requires=(MISSING_TOOL,), name="fast"),
        Converter("a", "z", Recorder("slow"), cost=5.0, name="slow"),
    )
    (target,) = conversion_targets("a", graph_=g)
    assert target.available
    assert target.steps == ("slow",)


# -- converting -----------------------------------------------------------------------


def test_convert_document_runs_chain_and_caches(source: Path) -> None:
    first = Recorder("x")
    second = Recorder("y")
    g = _graph(
        Converter("csv", "xlsx", first, name="csv->xlsx"),
        Converter("xlsx", "pdf", second, name="xlsx->pdf"),
    )
    result = convert_document(source, "csv", "PDF", graph_=g)
    assert result.format == "pdf"
    assert result.filename == "報告.pdf"
    assert result.media_type == "application/pdf"
    assert result.steps == ("csv->xlsx", "xlsx->pdf")
    assert not result.cached
    assert result.path.parent == source.parent / CACHE_DIR_NAME
    assert result.path.suffix == ".pdf"
    assert result.path.read_bytes() == source.read_bytes() + b"|x|y"
    assert len(first.calls) == len(second.calls) == 1

    again = convert_document(source, "csv", "pdf", graph_=g)
    assert again.cached
    assert again.path == result.path
    assert len(first.calls) == 1  # served from the cache
    assert not list(result.path.parent.glob("*.tmp*"))


def test_convert_document_filename_and_cache_dir(source: Path, tmp_path: Path) -> None:
    g = _graph(Converter("csv", "json", Recorder("j")))
    cache = tmp_path / "elsewhere"
    result = convert_document(source, "csv", "json", filename="data.CSV", cache_dir=cache, graph_=g)
    assert result.path.parent == cache
    assert result.filename == "data.json"
    assert not (source.parent / CACHE_DIR_NAME).exists()


def test_convert_document_invalidated_when_file_changes(source: Path) -> None:
    rec = Recorder("j")
    g = _graph(Converter("csv", "json", rec), Converter("csv", "tsv", Recorder("t")))
    old = convert_document(source, "csv", "json", graph_=g)
    other = convert_document(source, "csv", "tsv", graph_=g)
    assert other.path.is_file() and old.path.is_file()  # both targets cached side by side

    source.write_text("a,b\n3,4\n5,6\n", encoding="utf-8")
    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    new = convert_document(source, "csv", "json", graph_=g)
    assert not new.cached
    assert new.path != old.path
    assert len(rec.calls) == 2
    assert new.path.read_bytes().startswith(b"a,b\n3,4")
    assert not old.path.exists()  # stale results are removed
    assert not other.path.exists()


def test_convert_document_same_format_serves_original(source: Path) -> None:
    result = convert_document(source, "csv", "csv", graph_=_graph())
    assert result.path == source
    assert result.steps == ()
    assert result.filename == "報告.csv"
    assert not (source.parent / CACHE_DIR_NAME).exists()


def test_convert_document_unknown_target(source: Path) -> None:
    with pytest.raises(UnknownTargetError):
        convert_document(source, "csv", "nope", graph_=_graph())


def test_convert_document_no_path(source: Path) -> None:
    g = _graph(Converter("csv", "json", Recorder("j")))
    with pytest.raises(ConversionPathError, match="csv to pdf"):
        convert_document(source, "csv", "pdf", graph_=g)


def test_convert_document_missing_tool(source: Path) -> None:
    rec = Recorder("p")
    g = _graph(Converter("csv", "pdf", rec, requires=(MISSING_TOOL,)))
    with pytest.raises(ExternalToolMissingError) as excinfo:
        convert_document(source, "csv", "pdf", graph_=g)
    assert excinfo.value.tool == MISSING_TOOL
    assert MISSING_TOOL in str(excinfo.value)
    assert rec.calls == []


def test_convert_document_failing_converter_leaves_no_files(source: Path) -> None:
    def broken(src: Path, dst: Path) -> None:
        dst.write_bytes(b"partial")
        raise RuntimeError("boom")

    g = _graph(Converter("csv", "json", broken))
    with pytest.raises(RuntimeError, match="boom"):
        convert_document(source, "csv", "json", graph_=g)
    assert list((source.parent / CACHE_DIR_NAME).iterdir()) == []


def test_convert_document_converter_without_output(source: Path) -> None:
    g = _graph(Converter("csv", "json", lambda s, d: None, name="lazy"))
    with pytest.raises(ConversionPathError, match="lazy"):
        convert_document(source, "csv", "json", graph_=g)


def test_convert_document_builtin_graph(source: Path) -> None:
    result = convert_document(source, "csv", "json")
    assert result.steps == ("csv->json",)
    assert b'"a"' in result.path.read_bytes()


def test_folder_lock_is_shared_per_folder(tmp_path: Path) -> None:
    assert conv._folder_lock(tmp_path / "a") is conv._folder_lock(tmp_path / "a" / ".." / "a")
    assert conv._folder_lock(tmp_path / "a") is not conv._folder_lock(tmp_path / "b")
