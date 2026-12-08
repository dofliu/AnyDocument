"""Unit tests for PPTX chart edit operations (T106b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation

import anydoc
from anydoc.server.edits import (
    MAX_PPTX_CHART_CATEGORIES,
    MAX_PPTX_CHART_POINTS,
    MAX_PPTX_CHART_SERIES,
    DocumentEditor,
    InvalidOperationError,
    operation_specs,
)
from tests.fixtures.generate import make_pptx

CHART_OPS = ("add_chart", "set_chart_options", "update_chart_data")
BOX = {"left": "1cm", "top": "3cm", "width": "12cm", "height": "8cm"}
SALES = [{"name": "營收", "values": [120, 95.5, None]}, {"name": "成本", "values": [80, 60, 40]}]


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


def _chart_ids(path: Path, slide: int = 0) -> list[int]:
    prs = Presentation(str(path))
    return [int(s.shape_id) for s in prs.slides[slide].shapes if s.has_chart]


def _info(path: Path, shape_id: int, slide: int = 0) -> Any:
    doc = anydoc.open(path)
    try:
        return doc.chart_info(slide, shape_id)  # type: ignore[attr-defined]
    finally:
        doc.close()


def _add(path: Path, **params: Any) -> int:
    before = set(_chart_ids(path))
    _apply(path, _op("add_chart", **{"slide": 0, **BOX, **params}))
    (new,) = set(_chart_ids(path)) - before
    return new


def _with_chart(tmp_path: Path, **params: Any) -> tuple[Path, int]:
    path = _pptx(tmp_path)
    options = {"kind": "column", "categories": ["北區", "南區", "東區"], "series": SALES}
    return path, _add(path, **{**options, **params})


def _fill_rgb(path: Path, shape_id: int, series: int) -> str:
    prs = Presentation(str(path))
    shape = next(s for s in prs.slides[0].shapes if s.shape_id == shape_id)
    return str(shape.chart.plots[0].series[series].format.fill.fore_color.rgb)


# -- registry -------------------------------------------------------------------------


def test_chart_operations_are_registered_with_schemas() -> None:
    specs = {spec.name: spec.schema() for spec in operation_specs("pptx")}
    assert set(CHART_OPS) <= set(specs)
    assert set(specs["add_chart"]["required"]) == {
        "slide",
        "kind",
        "series",
        "left",
        "top",
        "width",
        "height",
    }
    assert set(specs["set_chart_options"]["required"]) == {"slide", "shape_id"}
    assert set(specs["update_chart_data"]["required"]) == {"slide", "shape_id", "series"}
    for name in CHART_OPS:
        assert specs[name].get("additionalProperties") is False
    kinds = str(specs["add_chart"]["properties"]["kind"])
    for kind in ("column", "bar", "line", "area", "pie", "doughnut", "radar", "scatter"):
        assert kind in kinds
    assert "none" in str(specs["set_chart_options"]["properties"]["legend"])


# -- add_chart ------------------------------------------------------------------------


def test_add_column_chart_with_options(tmp_path: Path) -> None:
    path, shape_id = _with_chart(
        tmp_path,
        title="各區營收",
        x_title="地區",
        y_title="萬元",
        stacking="stacked",
        legend="bottom",
        data_labels=True,
        number_format="0.0",
        colors=["#1F4E79", "C00000"],
    )
    info = _info(path, shape_id)
    assert (info.kind, info.stacking) == ("column", "stacked")
    assert info.title == "各區營收"
    assert (info.x_title, info.y_title) == ("地區", "萬元")
    assert info.categories == ["北區", "南區", "東區"]
    assert [s.name for s in info.series] == ["營收", "成本"]
    assert info.series[0].values == [120.0, 95.5, None]
    assert info.legend == "bottom" and info.data_labels is True
    assert _fill_rgb(path, shape_id, 0) == "1F4E79"
    assert _fill_rgb(path, shape_id, 1) == "C00000"


def test_add_chart_defaults(tmp_path: Path) -> None:
    path, shape_id = _with_chart(tmp_path)
    info = _info(path, shape_id)
    assert (info.kind, info.stacking, info.title) == ("column", "none", None)
    assert info.legend == "right" and info.data_labels is False


@pytest.mark.parametrize(
    ("kind", "stacking"),
    [
        ("bar", "percent"),
        ("line", "none"),
        ("line", "stacked"),
        ("area", "stacked"),
        ("radar", "none"),
        ("doughnut", "none"),
    ],
)
def test_add_chart_kinds(tmp_path: Path, kind: str, stacking: str) -> None:
    path, shape_id = _with_chart(tmp_path, kind=kind, stacking=stacking)
    info = _info(path, shape_id)
    assert (info.kind, info.stacking) == (kind, stacking)
    assert len(info.series) == 2


def test_add_pie_chart_without_legend(tmp_path: Path) -> None:
    path, shape_id = _with_chart(
        tmp_path,
        kind="pie",
        series=[{"name": "占比", "values": [50, 30, 20]}],
        legend="none",
        colors=["FF0000", "00FF00", "0000FF"],
    )
    info = _info(path, shape_id)
    assert info.kind == "pie" and info.legend is None
    assert info.series[0].values == [50.0, 30.0, 20.0]
    prs = Presentation(str(path))
    shape = next(s for s in prs.slides[0].shapes if s.shape_id == shape_id)
    points = shape.chart.plots[0].series[0].points
    assert str(points[2].format.fill.fore_color.rgb) == "0000FF"


def test_add_scatter_chart_with_points(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    shape_id = _add(
        path,
        kind="scatter",
        series=[{"name": "量測", "points": [[1, 2.5], [2, 3.5], [4, 8]]}],
        x_title="時間",
        y_title="溫度",
    )
    info = _info(path, shape_id)
    assert info.kind == "scatter" and info.categories == []
    assert info.series[0].x_values == [1.0, 2.0, 4.0]
    assert info.series[0].values == [2.5, 3.5, 8.0]
    assert (info.x_title, info.y_title) == ("時間", "溫度")


def test_numeric_and_mixed_categories(tmp_path: Path) -> None:
    path, numeric = _with_chart(
        tmp_path, categories=[2023, 2024, 2025], series=[{"name": "s", "values": [1, 2, 3]}]
    )
    assert _info(path, numeric).categories == ["2023", "2024", "2025"]
    mixed = _add(
        path,
        kind="line",
        categories=["Q1", 2, 3.5],
        series=[{"name": "s", "values": [1, 2, 3]}],
    )
    assert _info(path, mixed).categories == ["Q1", "2", "3.5"]


def test_add_chart_on_other_slide_and_undo(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    before = path.read_bytes()
    editor = DocumentEditor(path, "pptx")
    editor.apply(
        [
            _op(
                "add_chart",
                slide=1,
                kind="bar",
                categories=["a"],
                series=[{"name": "s", "values": [1]}],
                **BOX,
            )
        ]
    )
    assert len(_chart_ids(path, slide=1)) == 1
    editor.undo()
    assert path.read_bytes() == before
    editor.redo()
    assert len(_chart_ids(path, slide=1)) == 1


@pytest.mark.parametrize(
    ("params", "match"),
    [
        ({"kind": "pie", "stacking": "stacked"}, "cannot be stacked"),
        ({"kind": "pie", "series": SALES[:1], "x_title": "x"}, "no axes"),
        ({"kind": "doughnut", "y_title": "y"}, "no axes"),
        ({"kind": "pie"}, "exactly one series"),
        ({"kind": "scatter"}, "scatter charts take series points"),
        ({"kind": "line", "categories": ["a", "b"]}, "values for 2 categories"),
        ({"kind": "line", "categories": None}, "categories are required"),
        ({"slide": 9}, "No such slide"),
        ({"kind": "gantt"}, "kind"),
        ({"stacking": "3d"}, "stacking"),
        ({"legend": "middle"}, "legend"),
        ({"colors": ["red"]}, "colors"),
        ({"width": 0}, "width"),
        ({"width": "1km"}, "width"),
        ({"title": "x" * 256}, "title"),
        ({"number_format": ""}, "number_format"),
        ({"bogus": 1}, "bogus"),
    ],
)
def test_add_chart_invalid(tmp_path: Path, params: dict[str, Any], match: str) -> None:
    path = _pptx(tmp_path)
    base = {
        "slide": 0,
        "kind": "column",
        "categories": ["a", "b", "c"],
        "series": SALES,
        **BOX,
    }
    _invalid(path, _op("add_chart", **{**base, **params}), match=match)


def test_add_scatter_rejects_data_labels_and_categories(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    scatter = {"slide": 0, "kind": "scatter", "series": [{"name": "s", "points": [[1, 2]]}], **BOX}
    _invalid(path, _op("add_chart", **scatter, data_labels=True), match="not supported")
    _invalid(path, _op("add_chart", **scatter, categories=["a"]), match="not categories")


@pytest.mark.parametrize(
    ("series", "match"),
    [
        ([{"name": "s", "values": [True, 1, 2]}], "values"),
        ([{"name": "s", "values": ["1", 1, 2]}], "values"),
        ([{"name": "s", "values": [float("nan"), 1, 2]}], "finite"),
        ([{"name": "s", "values": [float("inf"), 1, 2]}], "finite"),
        ([{"name": "s"}], "either values or points"),
        ([{"name": "s", "values": [1, 2, 3], "points": [[1, 2]]}], "either values or points"),
        (
            [{"name": "a", "values": [1, 2, 3]}, {"name": "b", "points": [[1, 2]]}],
            "all use values, or all use points",
        ),
        ([{"name": "s", "points": [[1, 2, 3]]}], "points"),
        ([{"name": "x" * 256, "values": [1, 2, 3]}], "name"),
        ([], "series"),
    ],
)
def test_add_chart_invalid_series(tmp_path: Path, series: list[Any], match: str) -> None:
    path = _pptx(tmp_path)
    params = {"slide": 0, "kind": "column", "categories": ["a", "b", "c"], "series": series}
    _invalid(path, _op("add_chart", **params, **BOX), match=match)


@pytest.mark.parametrize(
    "params",
    [
        {"title": "bad\x01"},
        {"x_title": "\x0b"},
        {"number_format": "0\x00"},
        {"series": [{"name": "s\x01", "values": [1]}]},
        {"categories": ["a\x02"]},
    ],
)
def test_add_chart_rejects_xml_control_characters(tmp_path: Path, params: dict[str, Any]) -> None:
    path = _pptx(tmp_path)
    base = {
        "slide": 0,
        "kind": "column",
        "categories": ["a"],
        "series": [{"name": "s", "values": [1]}],
        **BOX,
    }
    _invalid(path, _op("add_chart", **{**base, **params}), match="control characters")


def test_tabs_and_newlines_are_allowed_in_titles(tmp_path: Path) -> None:
    path, shape_id = _with_chart(tmp_path, title="第一行\t說明")
    assert _info(path, shape_id).title == "第一行\t說明"


# -- limits ---------------------------------------------------------------------------


def test_chart_limits(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    base = {"slide": 0, "kind": "line", **BOX}
    too_many = [f"c{i}" for i in range(MAX_PPTX_CHART_CATEGORIES + 1)]
    _invalid(
        path,
        _op("add_chart", **base, categories=too_many, series=[{"name": "s", "values": [1]}]),
        match="categories",
    )
    series = [{"name": f"s{i}", "values": [1]} for i in range(MAX_PPTX_CHART_SERIES + 1)]
    _invalid(path, _op("add_chart", **base, categories=["a"], series=series), match="series")
    per_series = MAX_PPTX_CHART_CATEGORIES
    count = MAX_PPTX_CHART_POINTS // per_series + 1
    categories = [f"c{i}" for i in range(per_series)]
    big = [{"name": f"s{i}", "values": [1] * per_series} for i in range(count)]
    _invalid(
        path,
        _op("add_chart", **base, categories=categories, series=big),
        match=f"at most {MAX_PPTX_CHART_POINTS} data points",
    )
    points = [[i, i] for i in range(MAX_PPTX_CHART_POINTS // 2 + 1)]
    scatter = [{"name": "a", "points": points}, {"name": "b", "points": points}]
    _invalid(
        path,
        _op("add_chart", **{**base, "kind": "scatter"}, series=scatter),
        match="data points",
    )


def test_chart_at_limit_is_accepted(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    per_series = MAX_PPTX_CHART_CATEGORIES
    count = MAX_PPTX_CHART_POINTS // per_series
    categories = [f"c{i}" for i in range(per_series)]
    series = [{"name": f"s{i}", "values": [i] * per_series} for i in range(count)]
    shape_id = _add(path, kind="line", categories=categories, series=series)
    info = _info(path, shape_id)
    assert len(info.categories) == per_series and len(info.series) == count


# -- set_chart_options ----------------------------------------------------------------


def test_set_chart_options(tmp_path: Path) -> None:
    path, shape_id = _with_chart(tmp_path, title="舊標題")
    ident = {"slide": 0, "shape_id": shape_id}
    _apply(
        path,
        _op(
            "set_chart_options",
            **ident,
            title="新標題",
            x_title="地區",
            y_title="金額",
            legend="top",
            data_labels=True,
            number_format="0%",
            colors=["00B050"],
        ),
    )
    info = _info(path, shape_id)
    assert info.title == "新標題" and (info.x_title, info.y_title) == ("地區", "金額")
    assert info.legend == "top" and info.data_labels is True
    assert _fill_rgb(path, shape_id, 0) == "00B050"
    prs = Presentation(str(path))
    shape = next(s for s in prs.slides[0].shapes if s.shape_id == shape_id)
    assert shape.chart.plots[0].data_labels.number_format == "0%"


def test_set_chart_options_removes_and_keeps(tmp_path: Path) -> None:
    path, shape_id = _with_chart(tmp_path, title="T", x_title="X", data_labels=True)
    ident = {"slide": 0, "shape_id": shape_id}
    _apply(path, _op("set_chart_options", **ident, title="", legend="none", data_labels=False))
    info = _info(path, shape_id)
    assert info.title is None and info.legend is None and info.data_labels is False
    assert info.x_title == "X"  # untouched
    _apply(path, _op("set_chart_options", **ident))  # no-op keeps everything
    assert _info(path, shape_id) == info


@pytest.mark.parametrize(
    ("params", "match"),
    [
        ({"shape_id": 2}, "not a chart"),
        ({"shape_id": 999}, "999"),
        ({"slide": 5}, "No such slide"),
        ({"legend": "inside"}, "legend"),
        ({"colors": []}, "colors"),
        ({"bogus": True}, "bogus"),
    ],
)
def test_set_chart_options_invalid(tmp_path: Path, params: dict[str, Any], match: str) -> None:
    path, shape_id = _with_chart(tmp_path)
    _invalid(
        path, _op("set_chart_options", **{"slide": 0, "shape_id": shape_id, **params}), match=match
    )


def test_set_chart_options_rejects_axes_on_pie_and_labels_on_scatter(tmp_path: Path) -> None:
    path, pie = _with_chart(tmp_path, kind="pie", series=[{"name": "s", "values": [1, 2, 3]}])
    _invalid(path, _op("set_chart_options", slide=0, shape_id=pie, x_title="x"), match="no axes")
    scatter = _add(path, kind="scatter", series=[{"name": "s", "points": [[1, 2]]}])
    _invalid(
        path,
        _op("set_chart_options", slide=0, shape_id=scatter, data_labels=True),
        match="not supported",
    )


# -- update_chart_data ----------------------------------------------------------------


def test_update_chart_data_keeps_formatting(tmp_path: Path) -> None:
    path, shape_id = _with_chart(tmp_path, title="營收", legend="bottom", stacking="stacked")
    _apply(
        path,
        _op(
            "update_chart_data",
            slide=0,
            shape_id=shape_id,
            categories=["一月", "二月"],
            series=[
                {"name": "甲", "values": [1, 2]},
                {"name": "乙", "values": [3, None]},
                {"name": "丙", "values": [5, 6]},
            ],
        ),
    )
    info = _info(path, shape_id)
    assert info.categories == ["一月", "二月"]
    assert [s.name for s in info.series] == ["甲", "乙", "丙"]
    assert info.series[1].values == [3.0, None]
    assert (info.title, info.legend, info.stacking) == ("營收", "bottom", "stacked")


def test_update_scatter_and_pie_data(tmp_path: Path) -> None:
    path, pie = _with_chart(tmp_path, kind="pie", series=[{"name": "s", "values": [1, 2, 3]}])
    scatter = _add(path, kind="scatter", series=[{"name": "s", "points": [[1, 2]]}])
    _apply(
        path,
        _op(
            "update_chart_data",
            slide=0,
            shape_id=pie,
            categories=["a", "b"],
            series=[{"name": "t", "values": [7, 3]}],
        ),
        _op(
            "update_chart_data",
            slide=0,
            shape_id=scatter,
            series=[{"name": "u", "points": [[0, 1], [2, 3]]}, {"name": "v", "points": [[5, 5]]}],
        ),
    )
    assert _info(path, pie).series[0].values == [7.0, 3.0]
    info = _info(path, scatter)
    assert [s.name for s in info.series] == ["u", "v"]
    assert info.series[0].x_values == [0.0, 2.0] and info.series[1].values == [5.0]


@pytest.mark.parametrize(
    ("target", "params", "match"),
    [
        (
            "pie",
            {"series": [{"name": "a", "values": [1]}, {"name": "b", "values": [2]}]},
            "one series",
        ),
        ("scatter", {"series": [{"name": "a", "values": [1]}]}, "scatter charts take"),
        (
            "column",
            {"categories": None, "series": [{"name": "a", "points": [[1, 2]]}]},
            "scatter charts take",
        ),
        (
            "column",
            {"categories": ["a", "b"], "series": [{"name": "a", "values": [1]}]},
            "values for 2",
        ),
        ("title", {"series": [{"name": "a", "values": [1]}]}, "not a chart"),
    ],
)
def test_update_chart_data_invalid(
    tmp_path: Path, target: str, params: dict[str, Any], match: str
) -> None:
    path, column = _with_chart(tmp_path)
    ids = {
        "column": column,
        "pie": _add(path, kind="pie", categories=["a"], series=[{"name": "s", "values": [1]}]),
        "scatter": _add(path, kind="scatter", series=[{"name": "s", "points": [[1, 2]]}]),
        "title": 2,
    }
    full = {"slide": 0, "shape_id": ids[target], "categories": ["a"], **params}
    if full["categories"] is None:
        del full["categories"]
    _invalid(path, _op("update_chart_data", **full), match=match)


def test_batch_with_failing_chart_operation_is_atomic(tmp_path: Path) -> None:
    path, shape_id = _with_chart(tmp_path)
    _invalid(
        path,
        _op("set_chart_options", slide=0, shape_id=shape_id, title="會被還原"),
        _op("update_chart_data", slide=0, shape_id=shape_id, categories=["a"], series=[]),
    )
    assert _info(path, shape_id).title is None
