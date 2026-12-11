"""Unit tests for DXF edit operations (T103e)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import ezdxf
import pytest

import anydoc
from anydoc.formats.dxf import DxfDocument
from anydoc.server.edits import (
    MAX_DXF_EXPLODE,
    MAX_DXF_HANDLES,
    MAX_DXF_TEXT,
    DocumentEditor,
    InvalidOperationError,
    editable_formats,
    operation_specs,
)
from tests.fixtures.generate import TITLE, make_dxf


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


def _handle(path: Path, kind: str, layer: str | None = None) -> str:
    handles = _open(path).select(types=kind, layer=layer)
    assert handles, f"no {kind}"
    return handles[0]


def _invalid(path: Path, *ops: dict[str, Any], match: str | None = None) -> None:
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=match):
        _apply(path, *ops)
    assert path.read_bytes() == before


# -- registry -------------------------------------------------------------------------


def test_dxf_is_editable_and_lists_operations() -> None:
    assert {"pdf", "docx", "xlsx", "pptx", "dxf"} <= set(editable_formats())
    names = [spec.name for spec in operation_specs("dxf")]
    assert names == [
        "add_layer",
        "set_layer",
        "rename_layer",
        "delete_layer",
        "purge_layers",
        "set_current_layer",
        "add_line",
        "add_circle",
        "add_arc",
        "add_polyline",
        "add_text",
        "add_mtext",
        "modify_entity",
        "delete_entities",
        "move_entities",
        "rotate_entities",
        "scale_entities",
        "copy_entities",
        "define_block",
        "add_attdef",
        "rename_block",
        "delete_block",
        "purge_blocks",
        "insert_block",
        "set_attributes",
        "modify_insert",
        "explode",
        "add_linear_dimension",
        "add_aligned_dimension",
        "add_radius_dimension",
        "add_diameter_dimension",
        "set_dimension_text",
        "update_dimensions",
        "delete_dimensions",
    ]
    assert "dwg" not in editable_formats()


def test_dxf_schemas_are_json_schema() -> None:
    specs = {spec.name: spec for spec in operation_specs("dxf")}
    for spec in specs.values():
        schema = spec.schema()
        assert schema["type"] == "object"
        assert schema.get("additionalProperties") is False
        assert spec.description
    assert set(specs["add_line"].schema()["required"]) == {"start", "end"}
    assert specs["explode"].schema()["properties"]["attributes"]["enum"] == ["text", "drop"]
    handles = specs["delete_entities"].schema()["properties"]["handles"]
    assert handles["maxItems"] == MAX_DXF_HANDLES


# -- layers -------------------------------------------------------------------------


def test_add_and_set_layer(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("add_layer", name="家具", color="green", linetype="DASHED", locked=True),
        _op("set_layer", name="牆", color="#112233", on=False),
    )
    doc = _open(path)
    added = doc.layer("家具")
    assert (added.color, added.linetype, added.locked, added.on) == (3, "DASHED", True, True)
    wall = doc.layer("牆")
    assert wall.true_color == "#112233" and wall.on is False


def test_rename_delete_purge_and_current_layer(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("add_layer", name="空層"),
        _op("add_layer", name="暫存"),
        _op("rename_layer", old="牆", new="外牆"),
        _op("delete_layer", name="標註", move_to="外牆"),
        _op("set_current_layer", name="暫存"),
        _op("purge_layers"),
    )
    doc = _open(path)
    names = {layer.name for layer in doc.layers()}
    assert "外牆" in names and "牆" not in names and "標註" not in names
    assert "空層" not in names  # purged
    assert "暫存" in names  # current layer is never purged
    assert doc.current_layer == "暫存"
    assert doc.layer_usage()["外牆"] == 3


def test_delete_layer_with_entities(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(path, _op("delete_layer", name="牆", delete_entities=True))
    assert _open(path).entity_counts() == {"TEXT": 1}


def test_layer_errors(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _invalid(path, _op("add_layer", name="牆"), match=r"operations\[0\] \(add_layer\).*exists")
    _invalid(path, _op("set_layer", name="不存在", on=False), match="No such layer")
    _invalid(path, _op("delete_layer", name="牆"), match="in use")
    _invalid(path, _op("delete_layer", name="0"), match="Cannot delete")
    _invalid(path, _op("add_layer", name="x", color=300), match="1-255")
    _invalid(path, _op("add_layer", name="x", color="red; rm"), match="color")
    _invalid(path, _op("add_layer", name=""), match="name")
    _invalid(path, _op("add_layer", name="a<b"), match="invalid characters")


# -- entities -----------------------------------------------------------------------


def test_add_entities(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("add_line", start=[0, 0], end=[3, 4], layer="標註", color="bylayer"),
        _op("add_circle", center=[1, 2, 3], radius=7, color=5, linetype="DASHED"),
        _op("add_arc", center=[0, 0], radius=2, start_angle=0, end_angle=90),
        _op("add_polyline", points=[[0, 0], [10, 0, 0.5], [10, 10]], closed=True),
        _op("add_text", text="入口", insert=[5, 5], height=3, rotation=30),
        _op("add_mtext", text="第一行\n第二行", insert=[0, 20], width=40),
    )
    doc = _open(path)
    counts = doc.entity_counts()
    assert counts == {"ARC": 1, "CIRCLE": 2, "LINE": 2, "LWPOLYLINE": 1, "MTEXT": 1, "TEXT": 2}
    line = doc.entity(doc.select(types="LINE", layer="標註")[0])
    assert tuple(line.geometry["end"]) == (3.0, 4.0, 0.0)
    poly = doc.entity(doc.select(types="LWPOLYLINE")[0])
    assert poly.geometry["closed"] is True
    texts = doc.text()
    assert "入口" in texts and "第一行" in texts and TITLE in texts


def test_add_into_block_and_layout(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("define_block", name="符號"),
        _op("add_circle", center=[0, 0], radius=1, block="符號", layer="0"),
        _op("add_line", start=[0, 0], end=[1, 1], layout="Layout1"),
    )
    doc = _open(path)
    assert doc.block("符號").entity_count == 1
    assert len(doc.select("Layout1")) == 1


def test_modify_entity(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    circle = _handle(path, "CIRCLE")
    text = _handle(path, "TEXT")
    _apply(
        path,
        _op("modify_entity", handle=circle, radius=40, center=[1, 1], layer="標註", color="red"),
        _op("modify_entity", handle=text.lower(), text="新標題", height=8),
    )
    doc = _open(path)
    c = doc.entity(circle)
    assert c.geometry["radius"] == 40 and c.layer == "標註" and c.color == 1
    t = doc.entity(text)
    assert t.geometry["text"] == "新標題" and t.geometry["height"] == 8


def test_modify_entity_errors(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    line = _handle(path, "LINE")
    _invalid(path, _op("modify_entity", handle=line, radius=3), match="does not apply")
    _invalid(path, _op("modify_entity", handle="FFFF", color=1), match="No such entity")
    _invalid(path, _op("modify_entity", handle="xyz"), match="handle")
    _invalid(path, _op("modify_entity", handle=line, start=[0]), match="start")


def test_delete_move_rotate_scale_copy(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    line = _handle(path, "LINE")
    circle = _handle(path, "CIRCLE")
    text = _handle(path, "TEXT")
    _apply(
        path,
        _op("move_entities", handles=[line], dx=10, dy=5),
        _op("rotate_entities", handles=[line], angle=90, base=[10, 5]),
        _op("scale_entities", handles=[circle], factor=2, base=[0, 0]),
        _op("copy_entities", handles=[circle], dx=200, layer="標註"),
        _op("delete_entities", handles=[text]),
    )
    doc = _open(path)
    end = doc.entity(line).geometry["end"]
    assert math.isclose(end[0], 10, abs_tol=1e-9) and math.isclose(end[1], 105)
    assert doc.entity(circle).geometry["radius"] == 50
    copies = doc.select(types="CIRCLE", layer="標註")
    assert len(copies) == 1 and doc.entity(copies[0]).geometry["center"][0] == 300
    assert "TEXT" not in doc.entity_counts()


def test_locked_layer_blocks_edits(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    line = _handle(path, "LINE")
    _apply(path, _op("set_layer", name="牆", locked=True))
    _invalid(path, _op("delete_entities", handles=[line]), match="locked layer")
    _invalid(path, _op("move_entities", handles=[line], dx=1), match="locked layer")
    # Copies from a locked layer are allowed.
    _apply(path, _op("copy_entities", handles=[line], dy=1, layer="標註"))
    assert len(_open(path).select(types="LINE")) == 2


def test_entity_value_validation(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    line = _handle(path, "LINE")
    _invalid(path, _op("add_circle", center=[0, 0], radius=0), match="radius")
    _invalid(path, _op("add_circle", center=[0, 0], radius=float("inf")), match="radius")
    _invalid(path, _op("add_line", start=[0, 0], end=[1e13, 0]), match="end")
    _invalid(path, _op("add_text", text="a\nb", insert=[0, 0]), match="text")
    _invalid(path, _op("add_polyline", points=[[0, 0]]), match="points")
    _invalid(path, _op("add_line", start=[0, 0], end=[1, 1], layer="無此層"), match="No such")
    _invalid(path, _op("add_line", start=[0, 0], end=[1, 1], layout="Nope"), match="layout")
    _invalid(path, _op("scale_entities", handles=[line], factor=-1), match="factor")
    _invalid(path, _op("delete_entities", handles=[]), match="handles")
    _invalid(path, _op("move_entities", handles=[line], dx=1, extra=1), match="extra")
    _invalid(path, _op("add_mtext", text="x" * (MAX_DXF_TEXT + 1), insert=[0, 0]), match="text")
    _invalid(
        path,
        _op("delete_entities", handles=["A"] * (MAX_DXF_HANDLES + 1)),
        match="handles",
    )


def test_r12_rejects_lwpolyline_and_true_colour(tmp_path: Path) -> None:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "old.dxf"
    ezdxf.new("R12").saveas(path)
    _invalid(path, _op("add_polyline", points=[[0, 0], [1, 1]]), match="R2000")
    _invalid(path, _op("add_line", start=[0, 0], end=[1, 1], color="#FF0000"), match="R2004")
    _apply(path, _op("add_layer", name="中文層"), _op("add_line", start=[0, 0], end=[1, 1]))
    doc = _open(path)
    assert doc.version == "AC1009" and "中文層" in {layer.name for layer in doc.layers()}


# -- blocks -------------------------------------------------------------------------


def test_block_lifecycle(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    line = _handle(path, "LINE")
    circle = _handle(path, "CIRCLE")
    _apply(
        path,
        _op("define_block", name="門", handles=[line, circle], base_point=[0, 0], replace=True),
        _op("add_attdef", block="門", tag="編號", insert=[0, 5], default="D1", prompt="門號"),
        _op("insert_block", name="門", insert=[500, 0], rotation=90, attributes={"編號": "D9"}),
        _op("rename_block", old="門", new="木門"),
    )
    doc = _open(path)
    block = doc.block("木門")
    assert block.entity_count == 3 and block.references == 2
    refs = {ref.insert[0]: ref for ref in doc.inserts(name="木門")}
    assert refs[500.0].attributes == {"編號": "D9"} and refs[500.0].rotation == 90
    assert refs[0.0].attributes == {}  # placed before the attribute was defined


def test_set_attributes_and_modify_insert(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("define_block", name="B"),
        _op("add_circle", center=[0, 0], radius=1, block="B"),
        _op("add_attdef", block="B", tag="NO", insert=[0, 0], default="1"),
        _op("insert_block", name="B", insert=[0, 0]),
    )
    ref = _open(path).inserts(name="B")[0].handle
    _apply(
        path,
        _op("set_attributes", handle=ref, values={"no": "42"}),
        _op("modify_insert", handle=ref, insert=[10, 20], scale=[2, 3], rotation=45),
    )
    placed = _open(path).insert(ref)
    assert placed.attributes == {"NO": "42"}
    assert placed.insert == (10.0, 20.0, 0.0) and placed.scale == (2.0, 3.0, 1.0)
    assert placed.rotation == 45
    _invalid(path, _op("set_attributes", handle=ref, values={"X": "1"}), match="no attribute")
    _invalid(path, _op("modify_insert", handle=ref, scale=0), match="0")
    _invalid(path, _op("set_attributes", handle=ref, values={}), match="values")
    _invalid(path, _op("insert_block", name="B", insert=[0, 0], attributes={"NO": "a\nb"}))


def test_delete_and_purge_blocks(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("define_block", name="用過"),
        _op("add_line", start=[0, 0], end=[1, 0], block="用過"),
        _op("insert_block", name="用過", insert=[0, 0]),
        _op("define_block", name="沒用"),
        _op("define_block", name="刪除"),
    )
    _invalid(path, _op("delete_block", name="用過"), match="referenced|reference")
    _apply(path, _op("delete_block", name="刪除"), _op("purge_blocks"))
    assert [b.name for b in _open(path).block_details()] == ["用過"]
    _apply(path, _op("delete_block", name="用過", delete_references=True))
    doc = _open(path)
    assert doc.block_details() == [] and "INSERT" not in doc.entity_counts()


def test_block_errors(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _invalid(path, _op("insert_block", name="無", insert=[0, 0]), match="No such block")
    _invalid(path, _op("define_block", name="B", replace=True), match="replace")
    _invalid(path, _op("add_attdef", block="無", tag="T", insert=[0, 0]), match="No such block")
    _invalid(path, _op("add_attdef", block="無", tag="A B", insert=[0, 0]), match="tag")
    _invalid(path, _op("insert_block", name="B", insert=[0, 0], scale=[1]), match="scale")


def test_explode(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("define_block", name="內"),
        _op("add_line", start=[0, 0], end=[1, 0], block="內"),
        _op("add_circle", center=[0, 0], radius=1, block="內"),
        _op("define_block", name="外"),
        _op("insert_block", name="內", insert=[0, 0], block="外"),
        _op("add_attdef", block="外", tag="T", insert=[0, 0], default="標籤"),
        _op("insert_block", name="外", insert=[100, 0]),
    )
    ref = _open(path).inserts(name="外")[0].handle
    _apply(path, _op("explode", handles=[ref], recursive=True))
    doc = _open(path)
    assert doc.inserts() == []
    assert doc.entity_counts() == {"CIRCLE": 2, "LINE": 2, "TEXT": 2}
    assert "標籤" in doc.text()


def test_explode_drop_attributes_and_errors(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    line = _handle(path, "LINE")
    _apply(
        path,
        _op("define_block", name="B"),
        _op("add_line", start=[0, 0], end=[1, 0], block="B"),
        _op("add_attdef", block="B", tag="T", insert=[0, 0], default="v"),
        _op("insert_block", name="B", insert=[0, 0]),
    )
    ref = _open(path).inserts(name="B")[0].handle
    _invalid(path, _op("explode", handles=[line]), match="not an INSERT")
    _invalid(path, _op("explode", handles=[ref], attributes="keep"), match="attributes")
    _apply(path, _op("explode", handles=[ref], attributes="drop"))
    assert _open(path).entity_counts() == {"CIRCLE": 1, "LINE": 2, "TEXT": 1}


def test_explode_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from anydoc.server import edits

    monkeypatch.setattr(edits, "MAX_DXF_EXPLODE", 5)
    path = _dxf(tmp_path)
    _apply(
        path,
        _op("define_block", name="小"),
        *[_op("add_line", start=[0, 0], end=[i + 1, 0], block="小") for i in range(3)],
        _op("define_block", name="大"),
        *[_op("insert_block", name="小", insert=[i, 0], block="大") for i in range(3)],
        _op("insert_block", name="大", insert=[0, 0]),
    )
    ref = _open(path).inserts(name="大")[0].handle
    # Not recursive: 3 nested references fit; recursive: 9 lines do not.
    _invalid(path, _op("explode", handles=[ref], recursive=True), match="more than 5")
    _apply(path, _op("explode", handles=[ref]))
    assert len(_open(path).inserts(name="小")) == 3


def test_explode_size_handles_cycles() -> None:
    from anydoc.server.edits import _dxf_explode_size

    doc = ezdxf.new("R2010")
    a = doc.blocks.new("A")
    b = doc.blocks.new("B")
    a.add_blockref("B", (0, 0))
    b.add_blockref("A", (0, 0))
    assert _dxf_explode_size(doc, "A", True, {}) > MAX_DXF_EXPLODE
    assert _dxf_explode_size(doc, "A", False, {}) == 1
    assert _dxf_explode_size(doc, "missing", True, {}) == 0


def test_explode_deep_nesting_is_rejected(tmp_path: Path) -> None:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "deep.dxf"
    doc = ezdxf.new("R2010")
    depth = 2000
    for level in range(depth):
        block = doc.blocks.new(f"L{level}")
        if level:
            block.add_blockref(f"L{level - 1}", (0, 0))
        else:
            block.add_line((0, 0), (1, 0))
    doc.modelspace().add_blockref(f"L{depth - 1}", (0, 0))
    doc.saveas(path)
    ref = _open(path).inserts()[0].handle
    _invalid(path, _op("explode", handles=[ref], recursive=True), match="nested too deeply")


def test_batch_is_atomic(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    _invalid(
        path,
        _op("add_layer", name="新"),
        _op("add_line", start=[0, 0], end=[1, 1], layer="新"),
        _op("delete_entities", handles=["FFFFF"]),
        match=r"operations\[2\] \(delete_entities\)",
    )
    assert "新" not in {layer.name for layer in _open(path).layers()}


def test_undo_restores_bytes(tmp_path: Path) -> None:
    path = _dxf(tmp_path)
    before = path.read_bytes()
    editor = DocumentEditor(path, "dxf")
    editor.apply([_op("add_circle", center=[0, 0], radius=3)])
    assert path.read_bytes() != before
    editor.undo()
    assert path.read_bytes() == before
    editor.redo()
    assert _open(path).entity_counts()["CIRCLE"] == 2
