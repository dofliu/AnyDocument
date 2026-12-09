"""Unit tests for PPTX layout, background, theme and slide-size edit operations (T106c)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation

import anydoc
from anydoc.server.edits import DocumentEditor, InvalidOperationError, operation_specs
from tests.fixtures.generate import make_pptx

THEME_OPS = (
    "set_slide_layout",
    "rename_layout",
    "remove_unused_layouts",
    "set_background",
    "set_master_text_style",
    "set_theme_colors",
    "set_theme_fonts",
    "apply_theme",
    "set_slide_size",
)


def _pptx(tmp_path: Path, name: str = "deck.pptx") -> Path:
    folder = tmp_path / "session"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(make_pptx())
    return path


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _apply(path: Path, *ops: dict[str, Any], resolve: Any = None) -> None:
    DocumentEditor(path, "pptx").apply(list(ops), resolve=resolve)


def _invalid(
    path: Path, *ops: dict[str, Any], match: str | None = None, resolve: Any = None
) -> None:
    before = path.read_bytes()
    with pytest.raises(InvalidOperationError, match=match):
        _apply(path, *ops, resolve=resolve)
    assert path.read_bytes() == before


def _read(path: Path, method: str, *args: Any, **kwargs: Any) -> Any:
    doc = anydoc.open(path)
    try:
        return getattr(doc, method)(*args, **kwargs)
    finally:
        doc.close()


# -- registry -------------------------------------------------------------------------


def test_theme_operations_are_registered_with_schemas() -> None:
    specs = {spec.name: spec.schema() for spec in operation_specs("pptx")}
    assert set(THEME_OPS) <= set(specs)
    assert len(specs) == 41
    assert set(specs["set_slide_layout"]["required"]) == {"slide", "layout"}
    assert set(specs["rename_layout"]["required"]) == {"layout", "name"}
    assert "required" not in specs["remove_unused_layouts"]
    assert specs["set_background"]["required"] == ["color"]
    assert specs["set_master_text_style"]["required"] == ["kind"]
    assert specs["set_theme_colors"]["required"] == ["colors"]
    assert specs["apply_theme"]["required"] == ["document"]
    for name in THEME_OPS:
        assert specs[name].get("additionalProperties") is False
    assert "accent1" in str(specs["set_theme_colors"]["properties"]["colors"])
    assert "16:9" in str(specs["set_slide_size"]["properties"]["size"])


# -- layouts --------------------------------------------------------------------------


def test_set_slide_layout_by_name_and_index(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(path, _op("set_slide_layout", slide=1, layout="two content"))
    prs = Presentation(str(path))
    slide = prs.slides[1]
    assert slide.slide_layout.name == "Two Content"
    assert slide.shapes.title.text == "第二頁"
    assert "重點一" in "".join(s.text_frame.text for s in slide.placeholders if s.has_text_frame)

    _apply(path, _op("set_slide_layout", slide=0, layout=5, keep_positions=True))
    assert Presentation(str(path)).slides[0].slide_layout.name == "Title Only"


def test_set_slide_layout_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("set_slide_layout", slide=0, layout="不存在"), match="No such layout")
    _invalid(path, _op("set_slide_layout", slide=0, layout=99), match="No such layout")
    _invalid(path, _op("set_slide_layout", slide=9, layout=0), match="No such slide")
    _invalid(path, _op("set_slide_layout", slide=0, layout=-1))
    _invalid(path, _op("set_slide_layout", slide=0, layout=""))


def test_rename_layout(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(path, _op("rename_layout", layout="Blank", name="空白頁"))
    names = [info.name for info in _read(path, "layout_info")]
    assert "空白頁" in names and "Blank" not in names
    _apply(path, _op("rename_layout", layout=0, name="封面"))
    assert _read(path, "layout_info")[0].name == "封面"


def test_rename_layout_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("rename_layout", layout=0, name="Blank"), match="already in use")
    _invalid(path, _op("rename_layout", layout=0, name="   "), match="must not be empty")
    _invalid(path, _op("rename_layout", layout=0, name="a\x01b"), match="control characters")
    _invalid(path, _op("rename_layout", layout=0, name="x" * 256))


def test_remove_unused_layouts(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(path, _op("remove_unused_layouts"))
    infos = _read(path, "layout_info")
    assert [info.name for info in infos] == ["Title Slide", "Title and Content"]
    assert all(info.used_by for info in infos)
    _invalid(path, _op("remove_unused_layouts", extra=1))


# -- backgrounds ----------------------------------------------------------------------


def test_set_background_targets(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op("set_background", color="#1F4E79"),
        _op("set_background", color="FFF2CC", slide=1),
        _op("set_background", color="E2EFDA", layout="Blank"),
    )
    assert _read(path, "get_background") == "1F4E79"
    assert _read(path, "get_background", master=0) == "1F4E79"
    assert _read(path, "get_background", slide=1) == "FFF2CC"
    assert _read(path, "get_background", slide=0) is None
    assert _read(path, "get_background", layout="Blank") == "E2EFDA"

    _apply(path, _op("set_background", color="none", slide=1))
    assert _read(path, "get_background", slide=1) is None
    _apply(path, _op("set_background", color="NONE", layout=6))
    assert _read(path, "get_background", layout="Blank") is None
    _apply(path, _op("set_background", color="C00000", master=0))
    assert _read(path, "get_background", master=0) == "C00000"


def test_set_background_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("set_background", color="none"), match="master always")
    _invalid(path, _op("set_background", color="none", master=0), match="master always")
    _invalid(path, _op("set_background", color="FF0000", slide=0, master=0), match="only one")
    _invalid(path, _op("set_background", color="red"))
    _invalid(path, _op("set_background", color="FF0000", slide=5), match="No such slide")
    _invalid(path, _op("set_background", color="FF0000", master=3), match="No such slide master")
    _invalid(path, _op("set_background", color="FF0000", layout="nope"), match="No such layout")


# -- master text styles ---------------------------------------------------------------


def test_set_master_text_style(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op(
            "set_master_text_style",
            kind="title",
            size=40,
            bold=True,
            italic=False,
            color="#203864",
            font="Arial",
            east_asian_font="微軟正黑體",
        ),
        _op("set_master_text_style", kind="body", level=2, size=18.5, font="Calibri"),
    )
    title = _read(path, "master_text_style", "title")
    assert (title.size, title.bold, title.italic, title.color) == (40, True, False, "203864")
    assert (title.font, title.east_asian_font) == ("Arial", "微軟正黑體")
    body = _read(path, "master_text_style", "body", level=2)
    assert body.size == 18.5 and body.font == "Calibri" and body.east_asian_font == "Calibri"


def test_set_master_text_style_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("set_master_text_style", kind="title"), match="at least one")
    _invalid(path, _op("set_master_text_style", kind="footer", size=10))
    _invalid(path, _op("set_master_text_style", kind="body", level=10, size=10))
    _invalid(path, _op("set_master_text_style", kind="body", size=0))
    _invalid(path, _op("set_master_text_style", kind="body", master=4, size=10), match="master")
    _invalid(path, _op("set_master_text_style", kind="body", font=""))


# -- theme colours and fonts ----------------------------------------------------------


def test_set_theme_colors_and_fonts(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _apply(
        path,
        _op("set_theme_colors", colors={"accent1": "#C00000", "dk2": "1f4e79"}),
        _op("set_theme_fonts", major="Georgia", minor_east_asian="標楷體", master=0),
    )
    theme = _read(path, "theme")
    assert theme.colors["accent1"] == "C00000" and theme.colors["dk2"] == "1F4E79"
    assert theme.major_font == "Georgia"
    assert theme.minor_east_asian == "標楷體"


def test_set_theme_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("set_theme_colors", colors={}))
    _invalid(path, _op("set_theme_colors", colors={"accent7": "FF0000"}))
    _invalid(path, _op("set_theme_colors", colors={"accent1": "FF00"}))
    _invalid(path, _op("set_theme_colors", colors={"accent1": "FF0000"}, master=2), match="master")
    _invalid(path, _op("set_theme_fonts"), match="at least one font")
    _invalid(path, _op("set_theme_fonts", major="a\x00b"), match="control characters")
    _invalid(path, _op("set_theme_fonts", minor="x" * 101))


# -- apply_theme ----------------------------------------------------------------------


def _donor(tmp_path: Path) -> Path:
    path = _pptx(tmp_path, "donor.pptx")
    _apply(
        path,
        _op("set_theme_colors", colors={"accent1": "7030A0", "accent2": "00B050"}),
        _op("set_theme_fonts", major="Garamond", minor="Verdana"),
    )
    return path


def test_apply_theme_from_other_session(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    donor = _donor(tmp_path)
    calls: list[str] = []

    def resolve(doc_id: str) -> tuple[Path, str]:
        calls.append(doc_id)
        return donor, "pptx"

    _apply(path, _op("apply_theme", document="d" * 32, fonts=False), resolve=resolve)
    assert calls == ["d" * 32]
    theme = _read(path, "theme")
    assert theme.colors["accent1"] == "7030A0" and theme.colors["accent2"] == "00B050"
    assert theme.major_font != "Garamond"

    _apply(path, _op("apply_theme", document="d" * 32, colors=False, master=0), resolve=resolve)
    theme = _read(path, "theme")
    assert (theme.major_font, theme.minor_font) == ("Garamond", "Verdana")


def test_apply_theme_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    donor = _donor(tmp_path)
    op = _op("apply_theme", document="d" * 32)
    _invalid(path, op, match="needs access")
    _invalid(path, op, match="not pptx", resolve=lambda _: (donor, "docx"))
    _invalid(
        path,
        _op("apply_theme", document="x", colors=False, fonts=False, effects=False),
        match="at least one",
        resolve=lambda _: (donor, "pptx"),
    )
    broken = tmp_path / "broken.pptx"
    broken.write_bytes(b"not a zip")
    _invalid(path, op, match="Invalid PPTX", resolve=lambda _: (broken, "pptx"))
    _invalid(path, _op("apply_theme", document="x", master=5), resolve=lambda _: (donor, "pptx"))


# -- slide size -----------------------------------------------------------------------


def test_set_slide_size_named_scales_shapes(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    before = Presentation(str(path))
    old_w = int(before.slide_width)
    old_left = int(before.slides[0].shapes.title.left)
    _apply(path, _op("set_slide_size", size="16:9"))
    prs = Presentation(str(path))
    assert (int(prs.slide_width), int(prs.slide_height)) == (12192000, 6858000)
    expected = round(old_left * 12192000 / old_w)
    assert abs(int(prs.slides[0].shapes.title.left) - expected) <= 1


def test_set_slide_size_custom_without_scaling(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    before = Presentation(str(path)).slides[0].shapes.title.left
    _apply(path, _op("set_slide_size", width="20cm", height="15cm", scale=False))
    prs = Presentation(str(path))
    assert (int(prs.slide_width), int(prs.slide_height)) == (7200000, 5400000)
    assert prs.slides[0].shapes.title.left == before
    _apply(path, _op("set_slide_size", size="A4"))
    assert int(Presentation(str(path)).slide_width) == 10692000


def test_set_slide_size_invalid(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    _invalid(path, _op("set_slide_size"), match="give size")
    _invalid(path, _op("set_slide_size", width="10in"), match="give size")
    _invalid(path, _op("set_slide_size", size="16:9", width="10in", height="5in"), match="not both")
    _invalid(path, _op("set_slide_size", size="21:9"))
    _invalid(path, _op("set_slide_size", width="0.5in", height="5in"), match="between 1 and 56")
    _invalid(path, _op("set_slide_size", width="10in", height="57in"), match="between 1 and 56")
    _invalid(path, _op("set_slide_size", width="10furlongs", height="5in"))


def test_batch_is_atomic_and_undoable(tmp_path: Path) -> None:
    path = _pptx(tmp_path)
    original = path.read_bytes()
    _invalid(
        path,
        _op("set_theme_colors", colors={"accent1": "FF0000"}),
        _op("set_slide_size", size="4:3"),
        _op("set_slide_layout", slide=7, layout=0),
        match=r"operations\[2\] \(set_slide_layout\)",
    )
    editor = DocumentEditor(path, "pptx")
    editor.apply([_op("set_slide_size", size="16:9"), _op("remove_unused_layouts")])
    assert len(_read(path, "layout_info")) == 2
    editor.undo()
    assert path.read_bytes() == original
    editor.redo()
    assert int(Presentation(str(path)).slide_width) == 12192000
