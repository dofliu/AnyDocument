"""Integration tests: CJK text in saved DXF drawings renders real glyphs (T201)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import ezdxf
import pytest

import anydoc
from anydoc.formats.dxf import DxfDocument
from anydoc.formats.dxf import fonts as dxf_fonts

SUBSET_FONT = Path(__file__).parents[1] / "fixtures" / "fonts" / "DroidSansFallback-subset.ttf"


@pytest.fixture(autouse=True)
def _font(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv(dxf_fonts.CJK_FONT_ENV, str(SUBSET_FONT))
    dxf_fonts.reset_cjk_fallback()
    yield
    dxf_fonts.reset_cjk_fallback()


def _save(path: Path, version: str, text: str, mtext: bool) -> Path:
    doc = ezdxf.new(version)
    msp = doc.modelspace()
    if mtext and version != "R12":
        msp.add_mtext(text, dxfattribs={"char_height": 10})
    else:
        msp.add_text(text, dxfattribs={"height": 10}).set_placement((0, 0))
    msp.add_line((0, -5), (60, -5))
    doc.saveas(path)
    return path


@pytest.mark.parametrize("version", ["R12", "R2000", "R2018"])
@pytest.mark.parametrize("mtext", [False, True])
@pytest.mark.parametrize("fmt", ["png", "svg", "pdf"])
def test_saved_cjk_drawings_render_distinct_glyphs(
    tmp_path: Path, version: str, mtext: bool, fmt: str
) -> None:
    outputs = []
    for i, text in enumerate(("測試文件", "中文樣本")):
        doc = anydoc.open(_save(tmp_path / f"{i}.dxf", version, text, mtext))
        assert isinstance(doc, DxfDocument)
        outputs.append(doc.render(fmt))
    if fmt == "pdf":  # PDFs embed timestamps; compare the drawn page content via PNG
        outputs = [
            anydoc.open(_save(tmp_path / f"p{i}.dxf", version, t, mtext)).render("png")
            for i, t in enumerate(("測試文件", "中文樣本"))
        ]
    assert outputs[0] != outputs[1]


def test_generated_sample_renders_chinese_title(sample: object) -> None:
    doc = anydoc.open(sample("dxf"))  # type: ignore[operator]
    assert doc.render("png").startswith(b"\x89PNG")
    assert dxf_fonts._fallback_path == SUBSET_FONT
