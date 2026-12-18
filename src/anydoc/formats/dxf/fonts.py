"""CJK glyph fallback for the ``ezdxf`` drawing add-on.

``ezdxf`` renders text as outline paths taken from a single TrueType font per text style.
Drawing fonts (and ezdxf's own fallback, usually DejaVu Sans) rarely contain Chinese,
Japanese or Korean glyphs, so every such character came out as the same ``.notdef`` box
("tofu"). This module adds a per-character fallback: characters missing from the style's
font are drawn with a CJK-capable font found on the system, scaled to the style font's
cap height so mixed Latin/CJK text keeps a consistent size.

The fallback font is chosen in this order:

1. the ``ANYDOC_CJK_FONT`` environment variable (path to a ``.ttf``/``.otf``/``.ttc``);
2. installed fonts known to matplotlib whose family is a well-known CJK family;
3. a short list of common install paths (Linux, Windows, macOS).

When none is found, rendering still works and a single warning is logged; CJK glyphs then
render as boxes, as before.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from ezdxf.fonts import fonts as ezdxf_fonts
from ezdxf.fonts.glyphs import GlyphPath
from ezdxf.fonts.ttfonts import TTFontRenderer

__all__ = [
    "CJK_FONT_ENV",
    "CJK_PROBE",
    "find_cjk_font",
    "install_cjk_fallback",
    "reset_cjk_fallback",
]

logger = logging.getLogger(__name__)

CJK_FONT_ENV = "ANYDOC_CJK_FONT"
# A font qualifies as a CJK fallback when it maps all of these characters.
CJK_PROBE = "中文"

_PREFERRED_FAMILIES = (
    "Noto Sans CJK TC",
    "Noto Sans TC",
    "Noto Sans CJK SC",
    "Noto Sans CJK JP",
    "Noto Sans CJK KR",
    "Noto Sans SC",
    "Source Han Sans TC",
    "Source Han Sans",
    "WenQuanYi Zen Hei",
    "WenQuanYi Micro Hei",
    "Microsoft JhengHei",
    "Microsoft YaHei",
    "PingFang TC",
    "PingFang SC",
    "Heiti TC",
    "AR PL UMing TW",
    "AR PL UKai TW",
    "Droid Sans Fallback",
    "Arial Unicode MS",
)
_PATH_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "C:/Windows/Fonts/msjh.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/mingliu.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
)

_lock = threading.Lock()
_installed = False
_original_create_cache: Any = None
_fallback: TTFontRenderer | None = None
_fallback_path: Path | None = None
_resolved = False


def _covers(path: Path, probe: str = CJK_PROBE) -> bool:
    """Return whether the font at ``path`` maps every character of ``probe``."""
    try:
        from fontTools.ttLib import TTFont  # type: ignore[import-untyped]

        font = TTFont(str(path), fontNumber=0, lazy=True)
        try:
            cmap = font.getBestCmap() or {}
        finally:
            font.close()
    except Exception:  # unreadable or unsupported font file
        return False
    return all(ord(ch) in cmap for ch in probe)


def _matplotlib_candidates() -> list[Path]:
    try:
        from matplotlib import font_manager
    except ImportError:  # pragma: no cover - matplotlib is a core dependency
        return []
    by_family: dict[str, Path] = {}
    for entry in font_manager.fontManager.ttflist:
        by_family.setdefault(entry.name.lower(), Path(entry.fname))
    return [by_family[f.lower()] for f in _PREFERRED_FAMILIES if f.lower() in by_family]


def find_cjk_font() -> Path | None:
    """Return the path of an installed font that covers CJK characters, or ``None``.

    ``ANYDOC_CJK_FONT`` overrides the search; it is ignored (with a warning) when it does
    not point to a readable font that covers :data:`CJK_PROBE`.
    """
    override = os.environ.get(CJK_FONT_ENV, "").strip()
    if override:
        path = Path(override)
        if path.is_file() and _covers(path):
            return path
        logger.warning("%s=%s is not a usable CJK font; searching the system", CJK_FONT_ENV, path)
    seen: set[Path] = set()
    for path in [*_matplotlib_candidates(), *map(Path, _PATH_CANDIDATES)]:
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        if _covers(path):
            return path
    return None


class _FallbackRenderer(TTFontRenderer):
    """A ``TTFontRenderer`` that draws characters its font lacks with a fallback font."""

    def __init__(self, primary: TTFontRenderer, fallback: TTFontRenderer) -> None:
        # Reuse the primary renderer's parsed font and measurements.
        self.__dict__.update(primary.__dict__)
        self._glyph_path_cache = {}
        self._glyph_width_cache = {}
        self._fallback_renderer = fallback
        # Scale fallback glyphs so their cap height matches the primary font's.
        self._fallback_scale = (
            primary.font_measurements.cap_height / fallback.font_measurements.cap_height
        )

    def _use_fallback(self, char: str) -> bool:
        code = ord(char)
        return code not in self.cmap and code in self._fallback_renderer.cmap

    def get_glyph_path(self, char: str) -> GlyphPath:
        """Return the raw glyph path, taken from the fallback font when needed."""
        if not self._use_fallback(char):
            return super().get_glyph_path(char)
        try:
            return self._glyph_path_cache[char].clone()
        except KeyError:
            pass
        from ezdxf.math import Matrix44

        path = self._fallback_renderer.get_glyph_path(char)
        scale = self._fallback_scale
        path.transform_inplace(Matrix44.scale(scale, scale, 1.0))
        self._glyph_path_cache[char] = path
        return path.clone()

    def get_glyph_width(self, char: str) -> float:
        """Return the raw glyph advance, taken from the fallback font when needed."""
        if not self._use_fallback(char):
            return super().get_glyph_width(char)
        try:
            return self._glyph_width_cache[char]
        except KeyError:
            pass
        width = self._fallback_renderer.get_glyph_width(char) * self._fallback_scale
        self._glyph_width_cache[char] = width
        return width


def _load_fallback() -> TTFontRenderer | None:
    global _fallback, _fallback_path, _resolved
    if _resolved:
        return _fallback
    _resolved = True
    path = find_cjk_font()
    if path is None:
        logger.warning(
            "No CJK font found; Chinese/Japanese/Korean text in drawings renders as boxes. "
            "Install a CJK font (e.g. Noto Sans CJK) or set %s.",
            CJK_FONT_ENV,
        )
        return None
    try:
        from fontTools.ttLib import TTFont

        _fallback = TTFontRenderer(TTFont(str(path), fontNumber=0))
        _fallback_path = path
    except Exception as exc:  # broken font file: degrade instead of failing renders
        logger.warning("Cannot load CJK font %s: %s", path, exc)
        _fallback = None
    return _fallback


def _create_cache(self: Any, ttf: str) -> Any:
    cache = _original_create_cache(self, ttf)
    if isinstance(cache, _FallbackRenderer) or not isinstance(cache, TTFontRenderer):
        return cache
    fallback = _load_fallback()
    if fallback is None or all(ord(ch) in cache.cmap for ch in CJK_PROBE):
        return cache
    wrapped = _FallbackRenderer(cache, fallback)
    self._glyph_caches[Path(ttf).name.lower()] = wrapped
    return wrapped


def install_cjk_fallback() -> Path | None:
    """Enable CJK glyph fallback for ezdxf TrueType text rendering (idempotent).

    Returns the fallback font path, or ``None`` when no CJK font is available (text then
    renders exactly as without the fallback).
    """
    global _installed, _original_create_cache
    with _lock:
        if not _installed:
            _original_create_cache = ezdxf_fonts.TrueTypeFont.create_cache
            ezdxf_fonts.TrueTypeFont.create_cache = _create_cache  # type: ignore[method-assign]
            # Glyph caches created before installation have no fallback; drop them.
            ezdxf_fonts.TrueTypeFont._glyph_caches.clear()
            _installed = True
        _load_fallback()
        return _fallback_path


def reset_cjk_fallback() -> None:
    """Undo :func:`install_cjk_fallback` and forget the chosen font (used by tests)."""
    global _installed, _original_create_cache, _fallback, _fallback_path, _resolved
    with _lock:
        if _installed:
            ezdxf_fonts.TrueTypeFont.create_cache = _original_create_cache  # type: ignore[method-assign]
            _installed = False
            _original_create_cache = None
        ezdxf_fonts.TrueTypeFont._glyph_caches.clear()
        _fallback = None
        _fallback_path = None
        _resolved = False
