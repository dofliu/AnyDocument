"""Tests for load_builtin_converters: loading follows the graph's content (T205)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import anydoc
from anydoc import converters
from anydoc.converters import load_builtin_converters
from anydoc.core.convert import ConversionGraph, Converter, graph
from anydoc.server.conversions import conversion_targets


def _noop(src: Path, dst: Path) -> None:
    pass


@pytest.fixture
def empty_graph(monkeypatch: pytest.MonkeyPatch) -> Iterator[ConversionGraph]:
    """The global graph without any converter (restored afterwards)."""
    load_builtin_converters()
    monkeypatch.setattr(graph, "_edges", [])
    yield graph


def _pairs(g: ConversionGraph) -> list[tuple[str, str]]:
    return [(c.src, c.dst) for c in g.converters()]


def test_add_missing_skips_present_converters() -> None:
    g = ConversionGraph()
    first = g.add(Converter("a", "b", _noop))
    second = Converter("b", "c", _noop)
    assert g.add_missing([first, second]) == 1
    assert g.add_missing([first, second]) == 0
    assert g.converters() == [first, second]


def test_reloads_after_graph_was_emptied(empty_graph: ConversionGraph) -> None:
    load_builtin_converters()
    assert {("csv", "json"), ("docx", "pdf"), ("pdf", "png")} <= set(_pairs(empty_graph))


def test_restores_only_what_is_missing(empty_graph: ConversionGraph) -> None:
    load_builtin_converters()
    full = empty_graph.converters()
    own = Converter("x", "y", _noop)
    empty_graph._edges[:] = [own, *full[:5]]
    load_builtin_converters()
    assert empty_graph.converters() == [own, *full]


def test_public_entry_points_after_graph_was_emptied(
    empty_graph: ConversionGraph, tmp_path: Path, sample
) -> None:  # type: ignore[no-untyped-def]
    out = anydoc.convert(sample("csv"), tmp_path / "out.json")
    assert "王小明" in out.read_text(encoding="utf-8")
    empty_graph._edges.clear()
    assert "json" in {t.format for t in conversion_targets("csv")}


def test_concurrent_first_load_is_complete(
    empty_graph: ConversionGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No caller may return (or see the graph) while another is still registering."""
    expected = len(converters._builtins)
    monkeypatch.setattr(converters, "_builtins", ())
    entered, release = threading.Event(), threading.Event()
    real = converters.register_tabular

    def slow(target: ConversionGraph | None = None) -> None:
        entered.set()
        assert release.wait(10)
        real(target)

    monkeypatch.setattr(converters, "register_tabular", slow)

    def load() -> int:
        load_builtin_converters()
        return len(graph.converters())

    with ThreadPoolExecutor(4) as pool:
        first = pool.submit(load)
        assert entered.wait(10)
        others = [pool.submit(load) for _ in range(3)]
        assert graph.converters() == []  # nothing half-registered is visible
        assert not any(f.done() for f in others)
        release.set()
        assert [f.result(10) for f in (first, *others)] == [expected] * 4


def test_failed_load_can_be_retried(
    empty_graph: ConversionGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(converters, "_builtins", ())
    with monkeypatch.context() as m:

        def broken(target: ConversionGraph | None = None) -> None:
            raise RuntimeError("boom")

        m.setattr(converters, "register_tabular", broken)
        with pytest.raises(RuntimeError, match="boom"):
            load_builtin_converters()
        assert empty_graph.converters() == []
    load_builtin_converters()
    pairs = _pairs(empty_graph)
    assert ("csv", "json") in pairs
    assert len(pairs) == len(set(pairs))
