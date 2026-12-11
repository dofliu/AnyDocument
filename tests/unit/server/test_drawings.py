"""Unit tests for the drawing queries: entities, layers and blocks (T107a)."""

from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path

import ezdxf
import pytest

import anydoc
from anydoc.core.errors import ExternalToolMissingError, OperationNotSupportedError
from anydoc.formats.dwg import DwgDocument
from anydoc.formats.dxf import DxfDocument
from anydoc.formats.dxf.handler import DxfHandler
from anydoc.server import drawings
from anydoc.server.drawings import (
    MAX_ENTITY_PAGE,
    MAX_ENTITY_TYPES,
    DrawingItemNotFoundError,
    drawing_blocks,
    drawing_entities,
    drawing_entity,
    drawing_layers,
    parse_entity_types,
)
from tests.fixtures.generate import TITLE, make_dxf

Sample = Callable[[str], Path]


def _rich_dxf(tmp_path: Path) -> Path:
    """A drawing with many lines, a block with an attribute, a paper-space entity."""
    doc = ezdxf.new("R2010")
    doc.layers.add("牆", color=1)
    doc.layers.add("Empty", color=5)
    doc.header["$CLAYER"] = "牆"
    msp = doc.modelspace()
    for i in range(25):
        msp.add_line((0, i), (10, i), dxfattribs={"layer": "牆"})
    msp.add_circle((5, 5), 2, dxfattribs={"layer": "0"})
    msp.add_lwpolyline([(0, 0), (1, 0), (1, 1)], close=True)
    block = doc.blocks.new("DOOR", base_point=(1, 2))
    block.add_line((0, 0), (1, 0), dxfattribs={"layer": "牆"})
    block.add_circle((0, 0), 1)
    block.add_attdef("NO", (0, 0), dxfattribs={"height": 2.5, "prompt": "Number"})
    msp.add_blockref("DOOR", (50, 50))
    msp.add_blockref("DOOR", (60, 50))
    doc.layouts.get("Layout1").add_text("PAPER", height=3)
    stream = io.StringIO()
    doc.write(stream)
    path = tmp_path / "rich.dxf"
    path.write_text(stream.getvalue(), encoding="utf-8")
    return path


def _sample_dxf(tmp_path: Path) -> Path:
    path = tmp_path / "plan.dxf"
    path.write_bytes(make_dxf())
    return path


# -- parse_entity_types --------------------------------------------------------------


def test_parse_entity_types() -> None:
    assert parse_entity_types(None) is None
    assert parse_entity_types([]) is None
    assert parse_entity_types(" , ") is None
    assert parse_entity_types("line") == ["LINE"]
    assert parse_entity_types(["line,Circle", "LINE", " arc "]) == ["LINE", "CIRCLE", "ARC"]
    assert parse_entity_types(["ACAD_TABLE"]) == ["ACAD_TABLE"]


@pytest.mark.parametrize("bad", ["1LINE", "LI NE", "LINE;", "A" * 33, "*"])
def test_parse_entity_types_rejects_invalid_names(bad: str) -> None:
    with pytest.raises(ValueError, match="Invalid entity type"):
        parse_entity_types([bad])


def test_parse_entity_types_limit() -> None:
    names = [f"T{i}" for i in range(MAX_ENTITY_TYPES)]
    assert parse_entity_types(",".join(names)) == names
    with pytest.raises(ValueError, match="At most"):
        parse_entity_types([*names, "EXTRA"])


# -- entities ------------------------------------------------------------------------


def test_entities_of_model_space(tmp_path: Path) -> None:
    page = drawing_entities(_sample_dxf(tmp_path), "dxf")
    assert (page.space, page.name, page.total, page.offset) == ("layout", "Model", 3, 0)
    assert not page.truncated
    kinds = [e["type"] for e in page.entities]
    assert kinds == ["LINE", "CIRCLE", "TEXT"]
    line = page.entities[0]
    assert set(line) == {
        "handle",
        "type",
        "layer",
        "layout",
        "color",
        "true_color",
        "linetype",
        "geometry",
    }
    assert line["layer"] == "牆"
    assert line["layout"] == "Model"
    assert line["color"] == 256
    assert line["linetype"] == "BYLAYER"
    assert line["geometry"] == {"start": [0.0, 0.0, 0.0], "end": [100.0, 0.0, 0.0]}
    assert page.entities[1]["geometry"] == {"center": [50.0, 50.0, 0.0], "radius": 25.0}
    assert page.entities[2]["geometry"]["text"] == TITLE


def test_entity_handles_match_the_document(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    page = drawing_entities(path, "dxf", limit=MAX_ENTITY_PAGE)
    doc = anydoc.open(path)
    try:
        assert isinstance(doc, DxfDocument)
        assert [e["handle"] for e in page.entities] == doc.select()
    finally:
        doc.close()


def test_entities_filters(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    assert drawing_entities(path, "dxf").total == 29
    walls = drawing_entities(path, "dxf", layer="牆")
    assert walls.total == 25
    assert {e["type"] for e in walls.entities} == {"LINE"}
    assert drawing_entities(path, "dxf", layer="EMPTY").total == 0
    inserts = drawing_entities(path, "dxf", types=["insert"])
    assert inserts.total == 2
    assert all(e["geometry"] == {} for e in inserts.entities)
    mixed = drawing_entities(path, "dxf", types=["circle,LWPOLYLINE"])
    assert [e["type"] for e in mixed.entities] == ["CIRCLE", "LWPOLYLINE"]
    assert mixed.entities[1]["geometry"]["closed"] is True
    both = drawing_entities(path, "dxf", layer="牆", types=["CIRCLE"])
    assert both.total == 0


def test_entities_paging(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    everything = drawing_entities(path, "dxf", limit=MAX_ENTITY_PAGE).entities
    first = drawing_entities(path, "dxf", limit=10)
    assert first.limit == 10
    assert len(first.entities) == 10
    assert first.truncated
    rest = drawing_entities(path, "dxf", offset=10, limit=100)
    assert not rest.truncated
    assert first.entities + rest.entities == everything
    beyond = drawing_entities(path, "dxf", offset=1000)
    assert beyond.total == 29
    assert beyond.entities == []
    assert not beyond.truncated
    assert drawing_entities(path, "dxf").limit == drawings.DEFAULT_ENTITY_PAGE


def test_entities_of_paper_space_and_blocks(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    paper = drawing_entities(path, "dxf", layout="Layout1", types=["TEXT"])
    assert paper.name == "Layout1"
    assert [e["geometry"]["text"] for e in paper.entities] == ["PAPER"]
    assert paper.entities[0]["layout"] == "Layout1"
    block = drawing_entities(path, "dxf", block="DOOR")
    assert (block.space, block.name) == ("block", "DOOR")
    assert [e["type"] for e in block.entities] == ["LINE", "CIRCLE", "ATTDEF"]
    assert {e["layout"] for e in block.entities} == {"DOOR"}
    assert drawing_entities(path, "dxf", block="DOOR", layer="牆").total == 1


def test_entities_unknown_layout_or_block(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    with pytest.raises(DrawingItemNotFoundError, match="No such layout: Nope") as info:
        drawing_entities(path, "dxf", layout="Nope")
    assert (info.value.kind, info.value.name) == ("layout", "Nope")
    with pytest.raises(DrawingItemNotFoundError, match="No such block: WINDOW"):
        drawing_entities(path, "dxf", block="WINDOW")
    with pytest.raises(DrawingItemNotFoundError, match="block"):
        drawing_entities(path, "dxf", block="*Model_Space")


def test_entities_argument_validation(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    with pytest.raises(ValueError, match="either layout or block"):
        drawing_entities(path, "dxf", layout="Model", block="DOOR")
    with pytest.raises(ValueError, match="offset"):
        drawing_entities(path, "dxf", offset=-1)
    for limit in (0, MAX_ENTITY_PAGE + 1):
        with pytest.raises(ValueError, match="limit"):
            drawing_entities(path, "dxf", limit=limit)
    with pytest.raises(ValueError, match="Invalid entity type"):
        drawing_entities(path, "dxf", types=["LINE)"])


def test_single_entity(tmp_path: Path) -> None:
    path = _rich_dxf(tmp_path)
    listed = drawing_entities(path, "dxf", block="DOOR").entities[0]
    assert drawing_entity(path, "dxf", listed["handle"]) == listed
    assert drawing_entity(path, "dxf", listed["handle"].lower()) == listed
    with pytest.raises(DrawingItemNotFoundError, match="No such entity: FFFFF"):
        drawing_entity(path, "dxf", "FFFFF")


# -- layers and blocks -----------------------------------------------------------------


def test_layers(tmp_path: Path) -> None:
    found = drawing_layers(_rich_dxf(tmp_path), "dxf")
    assert found.current == "牆"
    by_name = {layer["name"]: layer for layer in found.layers}
    assert {"0", "牆", "Empty"} <= set(by_name)
    wall = by_name["牆"]
    assert wall == {
        "name": "牆",
        "color": 1,
        "true_color": None,
        "linetype": "Continuous",
        "on": True,
        "frozen": False,
        "locked": False,
        "entity_count": 26,  # 25 model-space lines + 1 line in block DOOR
    }
    assert by_name["Empty"]["entity_count"] == 0
    assert by_name["Empty"]["color"] == 5


def test_layers_reflect_layer_state(tmp_path: Path) -> None:
    path = _sample_dxf(tmp_path)
    doc = anydoc.open(path)
    try:
        assert isinstance(doc, DxfDocument)
        doc.set_layer("牆", on=False, locked=True, color="#112233")
        doc.save(path)
    finally:
        doc.close()
    wall = next(x for x in drawing_layers(path, "dxf").layers if x["name"] == "牆")
    assert (wall["on"], wall["locked"], wall["true_color"]) == (False, True, "#112233")


def test_blocks(tmp_path: Path) -> None:
    found = drawing_blocks(_rich_dxf(tmp_path), "dxf")
    assert [b["name"] for b in found.blocks] == ["DOOR"]
    door = found.blocks[0]
    assert door["base_point"] == [1.0, 2.0, 0.0]
    assert door["references"] == 2
    assert door["entity_count"] == 3
    assert door["entity_counts"] == {"ATTDEF": 1, "CIRCLE": 1, "LINE": 1}
    assert [a["tag"] for a in door["attdefs"]] == ["NO"]
    assert door["attdefs"][0]["prompt"] == "Number"
    assert drawing_blocks(_sample_dxf(tmp_path), "dxf").blocks == []


# -- formats ---------------------------------------------------------------------------


def test_non_drawings_are_refused(sample: Sample) -> None:
    for query in (
        lambda p, f: drawing_entities(p, f),
        lambda p, f: drawing_entity(p, f, "1F"),
        drawing_layers,
        drawing_blocks,
    ):
        with pytest.raises(OperationNotSupportedError, match="not a drawing"):
            query(sample("pdf"), "pdf")


def test_dwg_is_read_through_its_dxf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _sample_dxf(tmp_path)
    closed: list[bool] = []

    class _Dwg(DwgDocument):
        def close(self) -> None:
            closed.append(True)
            super().close()

    def fake_open(path: Path) -> DwgDocument:
        return _Dwg("AC1032", path=path, dxf=DxfHandler().open(source.read_bytes()))

    monkeypatch.setattr(drawings.anydoc, "open", fake_open)
    dwg = tmp_path / "plan.dwg"
    dwg.write_bytes(b"AC1032")
    assert drawing_entities(dwg, "dwg").total == 3
    assert "牆" in {x["name"] for x in drawing_layers(dwg, "dwg").layers}
    assert drawing_blocks(dwg, "dwg").blocks == []
    assert len(closed) == 3


def test_dwg_without_converter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []

    class _Dwg(DwgDocument):
        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(drawings.anydoc, "open", lambda path: _Dwg("AC1032", path=path))
    dwg = tmp_path / "plan.dwg"
    dwg.write_bytes(b"AC1032")
    with pytest.raises(ExternalToolMissingError):
        drawing_layers(dwg, "dwg")
    assert closed == [True]


# -- dimensions (T107b) ------------------------------------------------------------------


def test_dimension_entities_carry_measurements(tmp_path: Path) -> None:
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_line((0, 0), (40, 0))
    msp.add_linear_dim(base=(0, 5), p1=(0, 0), p2=(40, 0)).render()
    msp.add_radius_dim(center=(0, 0), radius=7.5, angle=30, text="R=<>").render()
    block = doc.blocks.new("DIMS")
    block.add_aligned_dim(p1=(0, 0), p2=(3, 4), distance=1).render()
    path = tmp_path / "dims.dxf"
    doc.saveas(path)

    page = drawing_entities(path, "dxf", types=["DIMENSION"])
    assert page.total == 2
    linear, radius = page.entities
    geometry = linear["geometry"]
    assert (geometry["kind"], geometry["measurement"], geometry["text"]) == ("linear", 40.0, "40")
    assert geometry["override"] is None and geometry["angle"] == 0.0
    assert geometry["points"] == {
        "p1": [0.0, 0.0, 0.0],
        "p2": [40.0, 0.0, 0.0],
        "base": [0.0, 5.0, 0.0],
    }
    assert geometry["style"] == "Standard"
    assert radius["geometry"]["kind"] == "radius"
    assert radius["geometry"]["measurement"] == pytest.approx(7.5)
    assert radius["geometry"]["override"] == "R=<>"
    assert radius["geometry"]["angle"] is None
    assert drawing_entity(path, "dxf", radius["handle"]) == radius

    nested = drawing_entities(path, "dxf", block="DIMS", types=["DIMENSION"]).entities[0]
    assert nested["layout"] == "DIMS"
    assert nested["geometry"]["measurement"] == pytest.approx(5.0)
    # other entity types keep their plain geometry
    line = drawing_entities(path, "dxf", types=["LINE"]).entities[0]
    assert set(line["geometry"]) == {"start", "end"}
