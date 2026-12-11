"""Unit tests for the DXF dimension edit operations (T107b)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

import anydoc
from anydoc.formats.dxf import DxfDocument
from anydoc.server.edits import DocumentEditor, InvalidOperationError, operation_specs
from tests.fixtures.generate import make_dxf

DIMENSION_OPS = (
    "add_linear_dimension",
    "add_aligned_dimension",
    "add_radius_dimension",
    "add_diameter_dimension",
    "set_dimension_text",
    "update_dimensions",
    "delete_dimensions",
)


def _dxf(tmp_path: Path) -> Path:
    folder = tmp_path / "session"
    folder.mkdir(exist_ok=True)
    path = folder / "plan.dxf"
    path.write_bytes(make_dxf())
    return path


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _apply(path: Path, *ops: dict[str, Any]) -> None:
    DocumentEditor(path, "dxf").apply(list(ops))


def _open(path: Path) -> DxfDocument:
    doc = anydoc.open(path)
    assert isinstance(doc, DxfDocument)
    return doc


def _dims(path: Path, **filters: Any) -> list[Any]:
    return _open(path).dimensions(**filters)


def _only_dim(path: Path) -> Any:
    dims = _dims(path)
    assert len(dims) == 1
    return dims[0]


def _invalid(path: Path, *ops: dict[str, Any], match: str | None = None) -> None:
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=match):
        _apply(path, *ops)
    assert path.read_bytes() == before


# -- registry and schemas ------------------------------------------------------------


def test_dimension_operations_are_registered() -> None:
    specs = {spec.name: spec for spec in operation_specs("dxf")}
    assert set(DIMENSION_OPS) <= set(specs)
    assert len(specs) == 34
    for name in DIMENSION_OPS:
        schema = specs[name].schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False
        assert specs[name].description


def test_dimension_schemas() -> None:
    specs = {spec.name: spec.schema() for spec in operation_specs("dxf")}
    assert set(specs["add_linear_dimension"]["required"]) == {"p1", "p2"}
    assert set(specs["add_aligned_dimension"]["required"]) == {"p1", "p2", "distance"}
    assert "required" not in specs["add_radius_dimension"]
    assert set(specs["set_dimension_text"]["required"]) == {"handle", "text"}
    assert set(specs["delete_dimensions"]["required"]) == {"handles"}
    props = specs["add_linear_dimension"]["properties"]
    separator = props["decimal_separator"]["anyOf"][0]
    assert separator["enum"] == [".", ","]
    decimals = props["decimals"]["anyOf"][0]
    assert (decimals["minimum"], decimals["maximum"]) == (0, 8)


# -- adding ---------------------------------------------------------------------------


def test_add_linear_dimension_with_distance(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(path, _op("add_linear_dimension", p1=[0, 0], p2=[100, 0], distance=10))
    dim = _only_dim(path)
    assert (dim.kind, dim.layout, dim.override) == ("linear", "Model", None)
    assert dim.measurement == pytest.approx(100.0)
    assert dim.angle == 0.0
    assert dim.points["base"][1] == pytest.approx(10.0)


def test_add_linear_dimension_vertical_with_base_and_options(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op(
            "add_linear_dimension",
            p1=[0, 0],
            p2=[30, 20],
            base=[-5, 0],
            angle="vertical",
            text="H=<>",
            decimals=2,
            decimal_separator=",",
            text_height=3.5,
            arrow_size=2,
            layer="標註",
            color="red",
        ),
    )
    dim = _only_dim(path)
    assert dim.angle == 90.0
    assert dim.measurement == pytest.approx(20.0)
    assert dim.override == "H=<>"
    assert dim.text.startswith("H=") and "20" in dim.text
    assert dim.layer == "標註"
    entity = _open(path).native.entitydb[dim.handle]
    assert entity.dxf.color == 1
    override = entity.override()
    assert override.get("dimtxt") == pytest.approx(3.5)
    assert override.get("dimasz") == pytest.approx(2.0)


def test_add_rotated_linear_dimension(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(path, _op("add_linear_dimension", p1=[0, 0], p2=[30, 40], distance=5, angle=45))
    dim = _only_dim(path)
    assert dim.angle == 45.0
    assert dim.measurement == pytest.approx((30 + 40) / math.sqrt(2))


def test_add_aligned_dimension(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(path, _op("add_aligned_dimension", p1=[0, 0], p2=[30, 40], distance=5, decimals=1))
    dim = _only_dim(path)
    assert dim.kind == "aligned"
    assert dim.measurement == pytest.approx(50.0)


def test_add_radius_and_diameter_dimensions(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    circle = _open(path).select(types="CIRCLE")[0]
    _apply(
        path,
        _op("add_radius_dimension", center=[0, 0], radius=12.5, angle=45),
        _op("add_diameter_dimension", entity=circle, angle=30, decimal_separator="."),
    )
    radius, diameter = _dims(path)
    assert radius.kind == "radius"
    assert radius.measurement == pytest.approx(12.5)
    assert radius.points["center"] == (0.0, 0.0, 0.0)
    assert diameter.kind == "diameter"
    assert diameter.measurement == pytest.approx(50.0)  # the fixture circle has radius 25
    assert diameter.points["center"] == pytest.approx((50.0, 50.0, 0.0))
    assert diameter.text == "Ø50"


def test_add_dimension_to_paper_space_and_block(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    layout = _open(path).layout_names()[1]
    _apply(
        path,
        _op("define_block", name="尺寸"),
        _op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=2, block="尺寸"),
        _op("add_aligned_dimension", p1=[0, 0], p2=[0, 8], distance=2, layout=layout),
    )
    assert _dims(path) == []
    assert _dims(path, block="尺寸")[0].measurement == pytest.approx(10.0)
    assert _dims(path, layout=layout)[0].measurement == pytest.approx(8.0)


@pytest.mark.parametrize(
    ("op", "match"),
    [
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0]), "exactly one of base and distance"),
        (
            _op("add_linear_dimension", p1=[0, 0], p2=[10, 0], base=[0, 5], distance=5),
            "exactly one of base and distance",
        ),
        (
            _op("add_linear_dimension", p1=[0, 0], p2=[0, 10], distance=5),
            "no extent along the dimension direction",
        ),
        (_op("add_linear_dimension", p1=[0, 0, 1], p2=[10, 0], distance=5), "XY plane"),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, angle="diagonal"), None),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, text="a\nb"), None),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, decimals=9), None),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, decimals=True), None),
        (
            _op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, decimal_separator=";"),
            None,
        ),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, text_height=0), None),
        (
            _op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, style="無此樣式"),
            "No such dimension style",
        ),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, layer="無此圖層"), None),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, layout="無"), None),
        (_op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, block="無"), None),
        (_op("add_aligned_dimension", p1=[5, 5], p2=[5, 5], distance=5), "different points"),
        (_op("add_aligned_dimension", p1=[0, 0], p2=[10, 0]), None),
        (_op("add_radius_dimension", center=[0, 0]), "center and radius"),
        (_op("add_radius_dimension", radius=-1, center=[0, 0]), None),
        (_op("add_diameter_dimension", center=[0, 0], radius=5, entity="31"), "not both"),
        (_op("add_radius_dimension", entity="FFFFF"), None),
        (_op("add_radius_dimension", entity="31"), "not a CIRCLE or ARC"),
        (_op("add_radius_dimension", center=[0, 0], radius=5, unknown=1), None),
    ],
)
def test_add_dimension_invalid(tmp_path: Path, op: dict[str, Any], match: str | None) -> None:
    path = _dxf(tmp_path)
    assert _open(path).select(types="LINE")[0] == "31"
    _invalid(path, op, match=match)


# -- editing --------------------------------------------------------------------------


def _with_dimension(tmp_path: Path) -> tuple[Path, str]:
    path = _dxf(tmp_path)
    _apply(path, _op("add_linear_dimension", p1=[0, 0], p2=[100, 0], distance=10))
    return path, _only_dim(path).handle


def test_set_dimension_text_and_reset(tmp_path: Path) -> None:
    path, handle = _with_dimension(tmp_path)
    _apply(path, _op("set_dimension_text", handle=handle, text="L = <> mm"))
    dim = _only_dim(path)
    assert (dim.override, dim.text) == ("L = <> mm", "L = 100 mm")
    _apply(path, _op("set_dimension_text", handle=handle.lower(), text=" "))
    assert _only_dim(path).text == ""
    _apply(path, _op("set_dimension_text", handle=handle, text=None))
    dim = _only_dim(path)
    assert (dim.override, dim.text) == (None, "100")


def test_set_dimension_text_invalid(tmp_path: Path) -> None:
    path, handle = _with_dimension(tmp_path)
    _invalid(path, _op("set_dimension_text", handle=handle))  # text is required
    _invalid(path, _op("set_dimension_text", handle=handle, text="a\nb"))
    _invalid(path, _op("set_dimension_text", handle="31", text="x"), match="not a DIMENSION")
    _invalid(path, _op("set_dimension_text", handle="FFFFF", text="x"))
    _apply(path, _op("set_layer", name="0", locked=True))
    _invalid(path, _op("set_dimension_text", handle=handle, text="x"), match="locked")


def test_update_dimensions_after_moving_points(tmp_path: Path) -> None:
    path, handle = _with_dimension(tmp_path)
    _apply(path, _op("scale_entities", handles=[handle], factor=2))
    dim = _only_dim(path)
    assert dim.measurement == pytest.approx(200.0)
    old_geometry = _open(path).native.entitydb[handle].dxf.geometry
    _apply(path, _op("update_dimensions", handles=[handle]))
    native = _open(path).native
    new_geometry = native.entitydb[handle].dxf.geometry
    assert new_geometry != old_geometry
    assert old_geometry not in native.blocks  # the stale geometry block is removed
    texts = [e.plain_text() for e in native.blocks.get(new_geometry) if e.dxftype() == "MTEXT"]
    assert texts == ["200"]


def test_update_all_dimensions_of_a_layout_skips_locked(tmp_path: Path) -> None:
    path, handle = _with_dimension(tmp_path)
    _apply(
        path,
        _op("add_linear_dimension", p1=[0, 0], p2=[10, 0], distance=5, layer="標註"),
        _op("set_layer", name="標註", locked=True),
    )
    native = _open(path).native
    locked = next(d.handle for d in _dims(path) if d.layer == "標註")
    before = (native.entitydb[handle].dxf.geometry, native.entitydb[locked].dxf.geometry)
    _apply(path, _op("update_dimensions"))
    native = _open(path).native
    assert native.entitydb[handle].dxf.geometry != before[0]
    assert native.entitydb[locked].dxf.geometry == before[1]
    _invalid(path, _op("update_dimensions", handles=[locked]), match="locked")


def test_update_dimensions_invalid(tmp_path: Path) -> None:
    path, _ = _with_dimension(tmp_path)
    _invalid(path, _op("update_dimensions", handles=["31"]), match="not a DIMENSION")
    _invalid(path, _op("update_dimensions", handles=[]))
    _invalid(path, _op("update_dimensions", layout="無"))


def test_delete_dimensions(tmp_path: Path) -> None:
    path, handle = _with_dimension(tmp_path)
    geometry = _open(path).native.entitydb[handle].dxf.geometry
    _apply(path, _op("delete_dimensions", handles=[handle]))
    native = _open(path).native
    assert _dims(path) == []
    assert geometry not in native.blocks
    assert len(_open(path).select(types="LINE")) == 1  # other entities are untouched


def test_delete_dimensions_is_atomic(tmp_path: Path) -> None:
    path, handle = _with_dimension(tmp_path)
    _invalid(path, _op("delete_dimensions", handles=[handle, "31"]), match="not a DIMENSION")
    _invalid(path, _op("delete_dimensions", handles=[handle, "FFFFF"]))
    _apply(path, _op("set_layer", name="0", locked=True))
    _invalid(path, _op("delete_dimensions", handles=[handle]), match="locked")
    assert len(_dims(path)) == 1


def test_failed_batch_leaves_no_dimension(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _invalid(
        path,
        _op("add_linear_dimension", p1=[0, 0], p2=[100, 0], distance=10),
        _op("delete_dimensions", handles=["FFFFF"]),
    )
    assert _dims(path) == []
