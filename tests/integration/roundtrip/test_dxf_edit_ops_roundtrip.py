"""Round-trip tests for DXF edit operations (T103e): edit -> save -> reopen -> undo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import ezdxf
import pytest

import anydoc
from anydoc.formats.dxf import DxfDocument
from anydoc.server.edits import DocumentEditor
from tests.fixtures.generate import TITLE, make_dxf


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _session(tmp_path: Path, version: str | None = None) -> Path:
    folder = tmp_path / "session"
    folder.mkdir()
    path = folder / "平面圖.dxf"
    if version is None:
        path.write_bytes(make_dxf())
    else:
        doc = ezdxf.new(version)
        doc.layers.add("牆", color=1)
        doc.modelspace().add_line((0, 0), (100, 0), dxfattribs={"layer": "牆"})
        doc.saveas(path)
    return path


def _batch() -> list[dict[str, Any]]:
    return [
        _op("add_layer", name="家具", color="cyan"),
        _op("rename_layer", old="牆", new="外牆"),
        _op("add_circle", center=[300, 0], radius=15, layer="家具"),
        _op("add_text", text="客廳", insert=[0, 50], height=5, layer="家具"),
        _op("define_block", name="門"),
        _op("add_line", start=[0, 0], end=[9, 0], block="門", layer="外牆"),
        _op("add_attdef", block="門", tag="編號", insert=[0, 1], default="D1"),
        _op("insert_block", name="門", insert=[200, 0], attributes={"編號": "D7"}),
        _op("set_current_layer", name="家具"),
    ]


def _check(doc: DxfDocument) -> None:
    layers = {layer.name for layer in doc.layers()}
    assert {"家具", "外牆"} <= layers and "牆" not in layers
    assert doc.current_layer == "家具"
    assert len(doc.select(types="CIRCLE", layer="家具")) == 1
    refs = doc.inserts(name="門")
    assert len(refs) == 1 and refs[0].attributes == {"編號": "D7"}
    assert "客廳" in doc.text()
    assert doc.select(types="LINE", layer="外牆")


def test_edited_dxf_reopens_with_all_changes(tmp_path: Path) -> None:
    path = _session(tmp_path)
    DocumentEditor(path, "dxf").apply(_batch())
    doc = anydoc.open(path)
    assert isinstance(doc, DxfDocument)
    _check(doc)
    assert TITLE in doc.text()
    auditor = ezdxf.readfile(path).audit()
    assert not auditor.has_errors


@pytest.mark.parametrize("version", ["R12", "R2000", "R2018"])
def test_edits_survive_code_page_versions(tmp_path: Path, version: str) -> None:
    path = _session(tmp_path, version)
    DocumentEditor(path, "dxf").apply(_batch())
    doc = anydoc.open(path)
    assert isinstance(doc, DxfDocument)
    _check(doc)


def test_handles_from_reopened_file_drive_follow_up_edits(tmp_path: Path) -> None:
    path = _session(tmp_path)
    original = path.read_bytes()
    editor = DocumentEditor(path, "dxf")
    editor.apply(_batch())
    doc = anydoc.open(path)
    assert isinstance(doc, DxfDocument)
    ref = doc.inserts(name="門")[0].handle
    circle = doc.select(types="CIRCLE", layer="家具")[0]
    editor.apply(
        [
            _op("set_attributes", handle=ref, values={"編號": "D8"}),
            _op("move_entities", handles=[circle], dx=-100),
            _op("explode", handles=[ref]),
        ]
    )
    doc = anydoc.open(path)
    assert isinstance(doc, DxfDocument)
    assert doc.inserts() == []
    assert "D8" in doc.text()
    assert doc.entity(circle).geometry["center"][0] == 200

    editor.undo()
    doc = anydoc.open(path)
    assert isinstance(doc, DxfDocument)
    assert doc.insert(ref).attributes == {"編號": "D7"}
    editor.undo()
    assert path.read_bytes() == original
