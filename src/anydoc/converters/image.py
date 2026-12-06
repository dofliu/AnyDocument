"""Direct raster image <-> raster image conversion with Pillow (no PDF round trip)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageSequence, UnidentifiedImageError

from anydoc.core.convert import ConversionGraph, Converter, graph
from anydoc.core.errors import CorruptFileError

RASTER_FORMATS: tuple[str, ...] = ("png", "jpeg", "gif", "bmp", "webp", "tiff")
"""Raster format ids converted directly into one another."""

MULTI_FRAME_FORMATS: frozenset[str] = frozenset({"gif", "webp", "tiff"})
"""Targets that keep every frame (animation frames / TIFF pages)."""

ALPHA_FORMATS: frozenset[str] = frozenset({"png", "gif", "webp", "tiff"})
"""Targets that can store transparency; others are flattened onto a background."""

DIRECT_COST = 0.5
"""Edge cost: cheaper than the two-step ``image -> pdf -> image`` route (cost 2.0)."""

_PIL = {
    "png": "PNG",
    "jpeg": "JPEG",
    "gif": "GIF",
    "bmp": "BMP",
    "webp": "WEBP",
    "tiff": "TIFF",
}
_ALIASES = {"jpg": "jpeg", "tif": "tiff"}
_SAFE_MODES = {
    "png": {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"},
    "jpeg": {"L", "RGB", "CMYK"},
    "gif": {"L", "P", "RGB", "RGBA"},
    "bmp": {"1", "L", "P", "RGB"},
    "webp": {"RGB", "RGBA"},
    "tiff": {"1", "L", "LA", "P", "RGB", "RGBA", "CMYK", "I;16"},
}


def normalize_image_format(fmt: str) -> str:
    """Return the canonical raster format id (``jpg`` -> ``jpeg``, ``.TIF`` -> ``tiff``).

    Raises:
        ValueError: if ``fmt`` is not a supported raster format.
    """
    norm = fmt.lower().lstrip(".")
    norm = _ALIASES.get(norm, norm)
    if norm not in _PIL:
        raise ValueError(f"Unsupported image format: {fmt}")
    return norm


def _has_alpha(frame: Image.Image) -> bool:
    return frame.mode in ("RGBA", "LA", "PA") or (
        frame.mode in ("P", "L", "RGB") and "transparency" in frame.info
    )


def _flatten(frame: Image.Image, background: tuple[int, int, int]) -> Image.Image:
    rgba = frame.convert("RGBA")
    base = Image.new("RGB", rgba.size, background)
    base.paste(rgba, mask=rgba.getchannel("A"))
    return base


def _prepare(frame: Image.Image, target: str, background: tuple[int, int, int]) -> Image.Image:
    """Return ``frame`` in a mode the ``target`` encoder accepts.

    Transparency is kept for targets in :data:`ALPHA_FORMATS` and composited onto
    ``background`` otherwise (instead of silently dropping the alpha channel).
    """
    if target not in ALPHA_FORMATS and _has_alpha(frame):
        flat = _flatten(frame, background)
        return flat.convert("L") if frame.mode in ("LA", "L") else flat
    if frame.mode in _SAFE_MODES[target]:
        return frame
    if target in ALPHA_FORMATS and _has_alpha(frame):
        return frame.convert("RGBA")
    if frame.mode in ("I", "I;16", "F"):
        return frame.convert("L")
    return frame.convert("RGB")


def _read_frames(src: Path) -> tuple[list[Image.Image], dict[str, Any]]:
    try:
        with Image.open(src) as im:
            im.load()
            info: dict[str, Any] = {str(k): v for k, v in im.info.items()}
            frames = []
            durations = []
            for f in ImageSequence.Iterator(im):
                frames.append(f.copy())
                durations.append(f.info.get("duration"))
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise CorruptFileError(f"Cannot read image {src}: {exc}") from exc
    if any(d is not None for d in durations):
        info["durations"] = [d if d is not None else 100 for d in durations]
    return frames, info


def convert_image(
    src: str | Path,
    dst: str | Path,
    fmt: str | None = None,
    *,
    quality: int = 90,
    background: str | tuple[int, int, int] = "white",
    all_frames: bool = True,
    frame: int | None = None,
) -> Path:
    """Convert a raster image directly into another raster format with Pillow.

    ``fmt`` defaults to the format implied by ``dst``'s extension. Multi-frame sources
    (animated GIF/WebP, multi-page TIFF) keep every frame, frame durations and the loop
    count when the target is GIF, WebP or TIFF and ``all_frames`` is true; PNG, JPEG and
    BMP receive the first frame only. Transparent pixels are kept for PNG/GIF/WebP/TIFF
    and composited onto ``background`` for JPEG and BMP. ICC profiles and EXIF data are
    carried over where the target format supports them. With ``frame`` (0-based) only
    that frame is converted.

    Raises:
        ValueError: on an unsupported target format, invalid ``quality``/``background``
            or a ``frame`` index out of range.
        CorruptFileError: if ``src`` is not a readable image.
    """
    src_p, dst_p = Path(src), Path(dst)
    target = normalize_image_format(fmt or dst_p.suffix)
    if not 1 <= quality <= 100:
        raise ValueError("quality must be between 1 and 100")
    bg = ImageColor.getrgb(background) if isinstance(background, str) else background
    bg_rgb = (bg[0], bg[1], bg[2])
    frames, info = _read_frames(src_p)
    if frame is not None:
        if not 0 <= frame < len(frames):
            raise ValueError(f"frame {frame} out of range (image has {len(frames)})")
        frames = frames[frame : frame + 1]
        info.pop("durations", None)
    keep_all = all_frames and target in MULTI_FRAME_FORMATS and len(frames) > 1
    if not keep_all:
        frames = frames[:1]
        info.pop("durations", None)
    prepared = [_prepare(f, target, bg_rgb) for f in frames]
    kwargs: dict[str, Any] = {}
    if target in ("jpeg", "webp"):
        kwargs["quality"] = quality
    if target in ("jpeg", "png", "webp", "tiff") and info.get("icc_profile"):
        kwargs["icc_profile"] = info["icc_profile"]
    if target in ("jpeg", "png", "webp", "tiff") and info.get("exif"):
        kwargs["exif"] = info["exif"]
    if keep_all:
        kwargs.update(save_all=True, append_images=prepared[1:])
        if target in ("gif", "webp"):
            if "durations" in info:
                kwargs["duration"] = info["durations"]
            kwargs["loop"] = int(info.get("loop", 0))
    if target == "gif" and prepared[0].mode == "RGBA":
        kwargs.setdefault("disposal", 2)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    prepared[0].save(buf, format=_PIL[target], **kwargs)
    dst_p.write_bytes(buf.getvalue())
    return dst_p


def _direct(src: str, dst: str) -> Converter:
    def func(src_path: Path, dst_path: Path) -> None:
        convert_image(src_path, dst_path, dst)

    def part(src_path: Path, dst_path: Path, index: int) -> None:
        convert_image(src_path, dst_path, dst, frame=index)

    multi = dst in MULTI_FRAME_FORMATS
    return Converter(
        src,
        dst,
        func,
        cost=DIRECT_COST,
        name=f"{src}->{dst} (pillow)",
        single_part="" if multi else "frame",
        part_func=None if multi else part,
    )


def register_image(target: ConversionGraph | None = None) -> None:
    """Register direct image -> image converters on ``target`` (default: global graph)."""
    g = target if target is not None else graph
    for src in RASTER_FORMATS:
        for dst in RASTER_FORMATS:
            if src != dst:
                g.add(_direct(src, dst))
