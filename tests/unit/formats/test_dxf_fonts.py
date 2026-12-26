"""Tests for CJK glyph fallback in DXF rendering (T201)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import ezdxf
import pytest
from ezdxf.fonts import fonts as ezdxf_fonts
from ezdxf.fonts.ttfonts import TTFontRenderer
from fontTools.ttLib import TTFont

from anydoc.formats.dxf import fonts as dxf_fonts
from anydoc.formats.dxf.render import render_layout

SUBSET_FONT = Path(__file__).parents[2] / "fixtures" / "fonts" / "DroidSansFallback-subset.ttf"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Use the bundled Apache-2.0 subset font so results do not depend on the host.
    monkeypatch.setenv(dxf_fonts.CJK_FONT_ENV, str(SUBSET_FONT))
    dxf_fonts.reset_cjk_fallback()
    yield
    dxf_fonts.reset_cjk_fallback()


def _drawing(text: str) -> object:
    doc = ezdxf.new("R2018")
    doc.modelspace().add_text(text, dxfattribs={"height": 10}).set_placement((0, 0))
    doc.modelspace().add_line((0, -5), (60, -5))
    return doc


def _fallback_cache() -> TTFontRenderer:
    font = ezdxf_fonts.make_font(ezdxf_fonts.font_manager.fallback_font_name(), 1.0)
    cache = font.glyph_cache  # type: ignore[attr-defined]
    assert isinstance(cache, TTFontRenderer)
    return cache


def test_env_override_is_used() -> None:
    assert dxf_fonts.find_cjk_font() == SUBSET_FONT


def test_invalid_env_override_warns_and_searches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bogus = tmp_path / "bogus.ttf"
    bogus.write_bytes(b"not a font")
    monkeypatch.setenv(dxf_fonts.CJK_FONT_ENV, str(bogus))
    monkeypatch.setattr(dxf_fonts, "_matplotlib_candidates", lambda: [])
    monkeypatch.setattr(dxf_fonts, "_PATH_CANDIDATES", (str(bogus), str(SUBSET_FONT)))
    with caplog.at_level(logging.WARNING):
        assert dxf_fonts.find_cjk_font() == SUBSET_FONT
    assert dxf_fonts.CJK_FONT_ENV in caplog.text


def test_search_prefers_matplotlib_families(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(dxf_fonts.CJK_FONT_ENV)
    monkeypatch.setattr(dxf_fonts, "_matplotlib_candidates", lambda: [SUBSET_FONT])
    monkeypatch.setattr(dxf_fonts, "_PATH_CANDIDATES", ())
    assert dxf_fonts.find_cjk_font() == SUBSET_FONT


def test_matplotlib_candidates_filter_known_families() -> None:
    for path in dxf_fonts._matplotlib_candidates():
        assert path.is_file()


def test_search_skips_fonts_without_cjk(monkeypatch: pytest.MonkeyPatch) -> None:
    latin = Path(ezdxf_fonts.font_manager.get_ttf_font("DejaVuSans.ttf").reader.file.name)
    monkeypatch.delenv(dxf_fonts.CJK_FONT_ENV)
    monkeypatch.setattr(dxf_fonts, "_matplotlib_candidates", lambda: [latin])
    monkeypatch.setattr(dxf_fonts, "_PATH_CANDIDATES", ("/nonexistent/font.ttc",))
    assert dxf_fonts.find_cjk_font() is None


def test_install_returns_font_and_is_idempotent() -> None:
    assert dxf_fonts.install_cjk_fallback() == SUBSET_FONT
    patched = ezdxf_fonts.TrueTypeFont.create_cache
    assert dxf_fonts.install_cjk_fallback() == SUBSET_FONT
    assert ezdxf_fonts.TrueTypeFont.create_cache is patched


def test_reset_restores_ezdxf() -> None:
    original = ezdxf_fonts.TrueTypeFont.create_cache
    dxf_fonts.install_cjk_fallback()
    assert ezdxf_fonts.TrueTypeFont.create_cache is not original
    dxf_fonts.reset_cjk_fallback()
    assert ezdxf_fonts.TrueTypeFont.create_cache is original
    assert not isinstance(_fallback_cache(), dxf_fonts._FallbackRenderer)


def test_different_cjk_texts_render_differently() -> None:
    for fmt in ("png", "svg"):
        first = render_layout(_drawing("測試文件"), fmt)
        second = render_layout(_drawing("中文樣本"), fmt)
        assert first != second, fmt


def test_cjk_glyphs_use_fallback_outlines() -> None:
    dxf_fonts.install_cjk_fallback()
    cache = _fallback_cache()
    assert isinstance(cache, dxf_fonts._FallbackRenderer)
    notdef = cache.undefined_generic_glyph.width
    # Distinct CJK characters get distinct outlines, not the shared .notdef box.
    a, b = cache.get_glyph_path("測"), cache.get_glyph_path("試")
    assert len(a) and len(b)
    assert a.control_vertices() != b.control_vertices()
    assert cache.get_glyph_width("測") > 0
    assert cache.get_glyph_width("測") != notdef or notdef == 0
    # Cached second lookups return equal results.
    assert cache.get_glyph_path("測").control_vertices() == a.control_vertices()
    assert cache.get_glyph_width("測") == cache.get_glyph_width("測")


def test_latin_glyphs_unchanged() -> None:
    # ezdxf's fallback is host-dependent: DejaVuSansCondensed.ttf is preferred over
    # DejaVuSans.ttf when both are installed (typical on GitHub-hosted runners).
    # Compare against whichever face `_fallback_cache()` actually loaded.
    fallback_name = ezdxf_fonts.font_manager.fallback_font_name()
    plain = TTFontRenderer(ezdxf_fonts.font_manager.get_ttf_font(fallback_name))
    dxf_fonts.install_cjk_fallback()
    cache = _fallback_cache()
    expected = plain.get_glyph_path("A").control_vertices()
    assert cache.get_glyph_path("A").control_vertices() == expected
    assert cache.get_glyph_width("A") == plain.get_glyph_width("A")


def test_fallback_scaled_to_primary_cap_height() -> None:
    dxf_fonts.install_cjk_fallback()
    cache = _fallback_cache()
    raw = TTFontRenderer(TTFont(str(SUBSET_FONT)))
    scale = cache.font_measurements.cap_height / raw.font_measurements.cap_height
    assert cache.get_glyph_width("中") == pytest.approx(raw.get_glyph_width("中") * scale)


def test_mixed_text_width_includes_cjk() -> None:
    dxf_fonts.install_cjk_fallback()
    font = ezdxf_fonts.make_font("DejaVuSans.ttf", 10.0)
    assert font.text_width("AB中文") > font.text_width("AB")


def test_font_with_cjk_glyphs_is_not_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    dxf_fonts.install_cjk_fallback()
    # Pretend the primary font already covers the probe characters.
    original = dxf_fonts._original_create_cache

    def covering(self: object, ttf: str) -> TTFontRenderer:
        cache = original(self, ttf)
        for ch in dxf_fonts.CJK_PROBE:
            cache.cmap[ord(ch)] = ".notdef"
        return cache

    monkeypatch.setattr(dxf_fonts, "_original_create_cache", covering)
    ezdxf_fonts.TrueTypeFont._glyph_caches.clear()
    assert not isinstance(_fallback_cache(), dxf_fonts._FallbackRenderer)
    ezdxf_fonts.TrueTypeFont._glyph_caches.clear()


def test_no_cjk_font_degrades_with_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(dxf_fonts, "find_cjk_font", lambda: None)
    with caplog.at_level(logging.WARNING):
        assert dxf_fonts.install_cjk_fallback() is None
        png = render_layout(_drawing("測試文件"), "png")
    assert png.startswith(b"\x89PNG")
    assert "No CJK font found" in caplog.text
    assert not isinstance(_fallback_cache(), dxf_fonts._FallbackRenderer)


def test_broken_font_file_degrades(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(b"\x00\x01\x00\x00garbage")
    monkeypatch.setattr(dxf_fonts, "find_cjk_font", lambda: broken)
    with caplog.at_level(logging.WARNING):
        assert dxf_fonts.install_cjk_fallback() is None
    assert "Cannot load CJK font" in caplog.text
    assert render_layout(_drawing("測試"), "svg").startswith(b"<?xml")
