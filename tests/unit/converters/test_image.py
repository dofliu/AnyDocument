"""Tests for direct raster image <-> image conversion (T037)."""

from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image, ImageSequence
from typer.testing import CliRunner

import anydoc
from anydoc.cli import app
from anydoc.converters import (
    RASTER_FORMATS,
    convert_image,
    load_builtin_converters,
    normalize_image_format,
    register_image,
)
from anydoc.converters.image import ALPHA_FORMATS, DIRECT_COST, MULTI_FRAME_FORMATS
from anydoc.core.convert import ConversionGraph, graph
from anydoc.core.errors import CorruptFileError

runner = CliRunner()
Sample = Callable[[str], Path]
EXT = {"png": "png", "jpeg": "jpg", "gif": "gif", "bmp": "bmp", "webp": "webp", "tiff": "tif"}
PIL_NAME = {k: ("JPEG" if k == "jpeg" else k.upper()) for k in EXT}
PAIRS = [(s, d) for s in RASTER_FORMATS for d in RASTER_FORMATS if s != d]


def _transparent_png(path: Path) -> Path:
    """Left half opaque blue, right half fully transparent red."""
    image = Image.new("RGBA", (40, 20), (255, 0, 0, 0))
    image.paste((0, 0, 255, 255), (0, 0, 20, 20))
    image.save(path)
    return path


def _animation(path: Path, fmt: str = "GIF") -> Path:
    frames = [Image.new("RGB", (16, 12), c) for c in ("red", "lime", "blue")]
    kwargs = {"duration": [100, 200, 300], "loop": 0} if fmt in ("GIF", "WEBP") else {}
    frames[0].save(path, format=fmt, save_all=True, append_images=frames[1:], **kwargs)
    return path


def _source(tmp_path: Path, fmt: str) -> Path:
    path = tmp_path / f"src.{EXT[fmt]}"
    Image.new("RGB", (30, 20), (10, 120, 200)).save(path, format=PIL_NAME[fmt])
    return path


def _durations(path: Path) -> list[int | None]:
    with Image.open(path) as im:
        out = []
        for frame in ImageSequence.Iterator(im):
            frame.load()
            out.append(frame.info.get("duration"))
        return out


# -- registration -------------------------------------------------------------------


def test_registers_every_ordered_pair() -> None:
    g = ConversionGraph()
    register_image(g)
    pairs = {(c.src, c.dst) for c in g.converters()}
    assert pairs == set(PAIRS)
    assert len(g.converters()) == len(PAIRS) == 30
    assert all(not c.requires and c.cost == DIRECT_COST for c in g.converters())


def test_single_part_marks_frame_dropping_targets() -> None:
    g = ConversionGraph()
    register_image(g)
    for c in g.converters():
        expected = "" if c.dst in MULTI_FRAME_FORMATS else "frame"
        assert c.single_part == expected, c.name


def test_global_graph_prefers_direct_edge_over_pdf_detour() -> None:
    load_builtin_converters()
    pairs = [(c.src, c.dst) for c in graph.converters()]
    assert len(pairs) == len(set(pairs))
    for src, dst in PAIRS:
        path = graph.find_path(src, dst)
        assert [(c.src, c.dst) for c in path] == [(src, dst)]
        assert path[0].name == f"{src}->{dst} (pillow)"
    # PDF edges are still used for PDF itself.
    assert [c.dst for c in graph.find_path("png", "pdf")] == ["pdf"]


def test_load_builtin_converters_is_idempotent() -> None:
    load_builtin_converters()
    before = len(graph.converters())
    load_builtin_converters()
    assert len(graph.converters()) == before


# -- normalize ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [("jpg", "jpeg"), (".JPG", "jpeg"), ("tif", "tiff"), (".TIFF", "tiff"), ("PNG", "png")],
)
def test_normalize_image_format(given: str, expected: str) -> None:
    assert normalize_image_format(given) == expected


@pytest.mark.parametrize("bad", ["pdf", "svg", "", "docx"])
def test_normalize_rejects_unknown(bad: str) -> None:
    with pytest.raises(ValueError, match="Unsupported image format"):
        normalize_image_format(bad)


# -- every pair ------------------------------------------------------------------------


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_every_pair_converts(tmp_path: Path, src: str, dst: str) -> None:
    source = _source(tmp_path, src)
    out = convert_image(source, tmp_path / f"out.{EXT[dst]}")
    with Image.open(out) as im:
        assert im.format == PIL_NAME[dst]
        assert im.size == (30, 20)
        r, g, b = im.convert("RGB").getpixel((15, 10))  # type: ignore[misc]
        assert abs(r - 10) < 12 and abs(g - 120) < 12 and abs(b - 200) < 12
    assert anydoc.detect(out).format == dst


def test_fmt_argument_overrides_extension(tmp_path: Path) -> None:
    out = convert_image(_source(tmp_path, "png"), tmp_path / "noext", "jpg")
    with Image.open(out) as im:
        assert im.format == "JPEG"


def test_creates_parent_directory(tmp_path: Path) -> None:
    out = convert_image(_source(tmp_path, "png"), tmp_path / "a" / "b" / "c.webp")
    assert out.is_file()


# -- transparency -------------------------------------------------------------------------


@pytest.mark.parametrize("dst", sorted(ALPHA_FORMATS - {"png"}))
def test_alpha_is_kept_for_alpha_targets(tmp_path: Path, dst: str) -> None:
    source = _transparent_png(tmp_path / "t.png")
    out = convert_image(source, tmp_path / f"t.{EXT[dst]}")
    with Image.open(out) as im:
        rgba = im.convert("RGBA")
        assert rgba.getpixel((30, 10))[3] == 0  # type: ignore[index]
        assert rgba.getpixel((5, 10))[3] == 255  # type: ignore[index]
        assert rgba.getpixel((5, 10))[2] > 240  # type: ignore[index]


@pytest.mark.parametrize("dst", ["jpeg", "bmp"])
def test_alpha_flattened_on_white_by_default(tmp_path: Path, dst: str) -> None:
    source = _transparent_png(tmp_path / "t.png")
    out = convert_image(source, tmp_path / f"t.{EXT[dst]}")
    with Image.open(out) as im:
        assert im.mode == "RGB"
        # The hidden red under transparent pixels must not leak through.
        assert min(im.getpixel((30, 10))) > 240  # type: ignore[arg-type]
        r, g, b = im.getpixel((5, 10))  # type: ignore[misc]
        assert b > 240 and r < 15 and g < 15


@pytest.mark.parametrize("background", ["black", "#000000", (0, 0, 0)])
def test_custom_background(tmp_path: Path, background: str | tuple[int, int, int]) -> None:
    source = _transparent_png(tmp_path / "t.png")
    out = convert_image(source, tmp_path / "t.jpg", background=background)
    with Image.open(out) as im:
        assert max(im.getpixel((30, 10))) < 15  # type: ignore[arg-type]


def test_grayscale_alpha_to_jpeg_stays_grayscale(tmp_path: Path) -> None:
    source = tmp_path / "la.png"
    Image.new("LA", (10, 10), (128, 0)).save(source)
    out = convert_image(source, tmp_path / "la.jpg")
    with Image.open(out) as im:
        assert im.mode == "L"
        assert im.getpixel((5, 5)) > 240  # transparent -> white background


def test_palette_transparency_gif_to_jpeg(tmp_path: Path) -> None:
    source = tmp_path / "p.gif"
    p = Image.new("P", (10, 10), 0)
    p.putpalette([255, 0, 0] + [0, 0, 0] * 255)
    p.save(source, transparency=0)
    out = convert_image(source, tmp_path / "p.jpg")
    with Image.open(out) as im:
        assert min(im.getpixel((5, 5))) > 240  # type: ignore[arg-type]


def test_cmyk_jpeg_to_png_and_webp(tmp_path: Path) -> None:
    source = tmp_path / "cmyk.jpg"
    Image.new("CMYK", (10, 10), (0, 255, 255, 0)).save(source)
    for ext in ("png", "webp", "gif", "bmp"):
        out = convert_image(source, tmp_path / f"cmyk.{ext}")
        with Image.open(out) as im:
            r, g, b = im.convert("RGB").getpixel((5, 5))  # type: ignore[misc]
            assert r > 200 and g < 60 and b < 60


def test_sixteen_bit_grayscale_to_jpeg(tmp_path: Path) -> None:
    source = tmp_path / "i16.png"
    Image.new("I;16", (8, 8), 1000).save(source)
    out = convert_image(source, tmp_path / "i16.jpg")
    with Image.open(out) as im:
        assert im.mode == "L"


# -- frames ------------------------------------------------------------------------------


@pytest.mark.parametrize("dst", ["webp", "tiff"])
def test_animated_gif_keeps_frames(tmp_path: Path, dst: str) -> None:
    source = _animation(tmp_path / "anim.gif")
    out = convert_image(source, tmp_path / f"anim.{EXT[dst]}")
    with Image.open(out) as im:
        assert im.n_frames == 3
        colors = []
        for frame in ImageSequence.Iterator(im):
            colors.append(frame.convert("RGB").getpixel((8, 6)))
    assert colors[0][0] > 200 and colors[1][1] > 200 and colors[2][2] > 200  # type: ignore[index]


def test_gif_webp_gif_roundtrip_keeps_durations_and_loop(tmp_path: Path) -> None:
    source = _animation(tmp_path / "anim.gif")
    webp = convert_image(source, tmp_path / "anim.webp")
    assert _durations(webp) == [100, 200, 300]
    back = convert_image(webp, tmp_path / "back.gif")
    assert _durations(back) == [100, 200, 300]
    with Image.open(back) as im:
        assert im.n_frames == 3
        assert im.info.get("loop") == 0


def test_multipage_tiff_to_gif_keeps_pages(tmp_path: Path) -> None:
    source = _animation(tmp_path / "pages.tif", "TIFF")
    out = convert_image(source, tmp_path / "pages.gif")
    with Image.open(out) as im:
        assert im.n_frames == 3


@pytest.mark.parametrize("dst", ["png", "jpeg", "bmp"])
def test_single_frame_targets_take_first_frame(tmp_path: Path, dst: str) -> None:
    source = _animation(tmp_path / "anim.gif")
    out = convert_image(source, tmp_path / f"first.{EXT[dst]}")
    with Image.open(out) as im:
        assert getattr(im, "n_frames", 1) == 1
        r, g, b = im.convert("RGB").getpixel((8, 6))  # type: ignore[misc]
        assert r > 200 and g < 60 and b < 60


def test_all_frames_false_keeps_first_only(tmp_path: Path) -> None:
    source = _animation(tmp_path / "anim.gif")
    out = convert_image(source, tmp_path / "one.tif", all_frames=False)
    with Image.open(out) as im:
        assert im.n_frames == 1


# -- metadata ------------------------------------------------------------------------


def test_exif_and_icc_are_carried_over(tmp_path: Path) -> None:
    source = tmp_path / "meta.jpg"
    exif = Image.Exif()
    exif[0x013B] = "Wang Xiaoming"  # Artist (EXIF ASCII)
    icc = b"\x00" * 128  # opaque blob; Pillow stores it verbatim
    Image.new("RGB", (10, 10), "white").save(source, exif=exif, icc_profile=icc)
    for ext in ("png", "webp", "tif"):
        out = convert_image(source, tmp_path / f"meta.{ext}")
        with Image.open(out) as im:
            assert im.getexif().get(0x013B) == "Wang Xiaoming", ext
            assert im.info.get("icc_profile") == icc, ext


def test_quality_changes_jpeg_size(tmp_path: Path) -> None:
    source = tmp_path / "noise.png"
    Image.effect_noise((64, 64), 80).convert("RGB").save(source)
    low = convert_image(source, tmp_path / "low.jpg", quality=10).stat().st_size
    high = convert_image(source, tmp_path / "high.jpg", quality=95).stat().st_size
    assert low < high


# -- errors ------------------------------------------------------------------------


@pytest.mark.parametrize("quality", [0, 101])
def test_invalid_quality(tmp_path: Path, quality: int) -> None:
    with pytest.raises(ValueError, match="quality"):
        convert_image(_source(tmp_path, "png"), tmp_path / "x.jpg", quality=quality)


def test_unsupported_target(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported image format"):
        convert_image(_source(tmp_path, "png"), tmp_path / "x.pdf")


def test_invalid_background(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        convert_image(_transparent_png(tmp_path / "t.png"), tmp_path / "x.jpg", background="nope")


def test_corrupt_source(tmp_path: Path) -> None:
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"\x89PNG\r\n\x1a\nbroken")
    with pytest.raises(CorruptFileError):
        convert_image(bad, tmp_path / "x.jpg")
    assert not (tmp_path / "x.jpg").exists()


# -- integration: anydoc.convert / CLI ---------------------------------------------------------


def test_anydoc_convert_uses_direct_path(sample: Sample, tmp_path: Path) -> None:
    out = anydoc.convert(sample("png"), tmp_path / "s.webp")
    with Image.open(out) as im, Image.open(sample("png")) as original:
        assert im.format == "WEBP"
        assert im.size == original.size


def test_cli_convert_png_to_jpg(tmp_path: Path) -> None:
    source = _transparent_png(tmp_path / "圖.png")
    target = tmp_path / "圖.jpg"
    result = runner.invoke(app, ["convert", str(source), str(target)])
    assert result.exit_code == 0, result.output
    assert result.output.strip().endswith("圖.jpg")
    with Image.open(io.BytesIO(target.read_bytes())) as im:
        assert im.format == "JPEG"
        assert min(im.getpixel((30, 10))) > 240  # type: ignore[arg-type]


# -- frame selection (T105) -----------------------------------------------------------


@pytest.mark.parametrize(("frame", "color"), [(0, (255, 0, 0)), (1, (0, 255, 0)), (2, (0, 0, 255))])
def test_convert_image_selects_frame(tmp_path: Path, frame: int, color: tuple[int, ...]) -> None:
    src = _animation(tmp_path / "anim.gif")
    out = convert_image(src, tmp_path / f"f{frame}.gif", frame=frame)
    with Image.open(out) as im:
        assert getattr(im, "n_frames", 1) == 1
        assert im.convert("RGB").getpixel((0, 0)) == color


@pytest.mark.parametrize("frame", [-1, 3])
def test_convert_image_frame_out_of_range(tmp_path: Path, frame: int) -> None:
    src = _animation(tmp_path / "anim.gif")
    with pytest.raises(ValueError, match="out of range"):
        convert_image(src, tmp_path / "x.png", frame=frame)


def test_frame_dropping_edges_select_frames(tmp_path: Path) -> None:
    g = ConversionGraph()
    register_image(g)
    edge = next(c for c in g.converters() if c.src == "gif" and c.dst == "png")
    assert edge.single_part == "frame" and edge.part_func is not None
    keep = next(c for c in g.converters() if c.src == "gif" and c.dst == "webp")
    assert keep.part_func is None
    src = _animation(tmp_path / "anim.gif")
    edge.part_func(src, tmp_path / "last.png", 2)
    with Image.open(tmp_path / "last.png") as im:
        assert im.convert("RGB").getpixel((0, 0)) == (0, 0, 255)
