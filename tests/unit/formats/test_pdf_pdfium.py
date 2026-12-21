"""Tests for thread-safe PDFium access (T202)."""

from __future__ import annotations

import io
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pypdfium2
import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from anydoc.core.errors import CorruptFileError
from anydoc.formats.pdf import PdfHandler
from anydoc.formats.pdf import ocr as ocr_ops
from anydoc.formats.pdf import pdfium as pdfium_ops
from anydoc.formats.pdf.redact import redact_pdf

Sample = Callable[[str], Path]


def _pdf(pages: int = 4) -> bytes:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(300, 400))
    for page in range(pages):
        for line in range(15):
            pdf.drawString(20, 380 - line * 24, f"Page {page + 1} line {line + 1} secret")
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


def test_render_pages_returns_detached_images() -> None:
    images = pdfium_ops.render_pages(_pdf(), [0, 2], scale=0.5)
    assert [im.size for im in images] == [(150, 200), (150, 200)]
    # Detached: pixels stay readable after every PDFium object is closed.
    assert all(isinstance(im, Image.Image) and im.getpixel((0, 0)) for im in images)


def test_render_pages_validates_arguments() -> None:
    data = _pdf(2)
    with pytest.raises(ValueError, match="positive"):
        pdfium_ops.render_pages(data, [0], scale=0)
    with pytest.raises(IndexError, match="No such page: 2"):
        pdfium_ops.render_pages(data, [2], scale=1)
    with pytest.raises(IndexError):
        pdfium_ops.render_pages(data, [-1], scale=1)
    with pytest.raises(CorruptFileError):
        pdfium_ops.render_pages(b"not a pdf", [0], scale=1)


class _LockProbe:
    """Wrap ``pypdfium2.PdfDocument`` and record whether the PDFium lock was held."""

    def __init__(self) -> None:
        self.held: list[bool] = []
        self._real = pypdfium2.PdfDocument

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.held.append(_lock_owned())
        return self._real(*args, **kwargs)


def _lock_owned() -> bool:
    # RLock._is_owned() is private; probe ownership from another thread instead.
    result: list[bool] = []

    def probe() -> None:
        acquired = pdfium_ops.PDFIUM_LOCK.acquire(blocking=False)
        if acquired:
            pdfium_ops.PDFIUM_LOCK.release()
        result.append(not acquired)

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    return result[0]


def test_every_pdfium_entry_point_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch, sample: Sample
) -> None:
    probe = _LockProbe()
    monkeypatch.setattr(pdfium_ops.pypdfium2, "PdfDocument", probe)
    data = _pdf(2)
    doc = PdfHandler().open(sample("pdf"))
    try:
        doc.render_page(0, dpi=36)
    finally:
        doc.close()
    ocr_ops._render(data, 1, 36, "")
    redact_pdf(data, regions=[(0, (10, 10, 50, 50))], dpi=36)
    assert probe.held == [True, True, True]


def test_lock_is_released_after_errors() -> None:
    with pytest.raises(IndexError):
        pdfium_ops.render_pages(_pdf(1), [5], scale=1)
    with pytest.raises(CorruptFileError):
        pdfium_ops.render_pages(b"%PDF-broken", [0], scale=1)
    assert pdfium_ops.PDFIUM_LOCK.acquire(blocking=False)
    pdfium_ops.PDFIUM_LOCK.release()


def test_parallel_renders_in_process_are_consistent() -> None:
    data = _pdf()
    expected = [im.tobytes() for im in pdfium_ops.render_pages(data, range(4), scale=1)]

    def render(index: int) -> bytes:
        return pdfium_ops.render_pages(data, [index % 4], scale=1)[0].tobytes()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(render, range(48)))
    assert results == [expected[i % 4] for i in range(48)]


_STRESS = textwrap.dedent(
    """
    import io, sys
    from pathlib import Path
    from concurrent.futures import ThreadPoolExecutor
    from reportlab.pdfgen import canvas
    from anydoc.formats.pdf import PdfHandler
    from anydoc.formats.pdf import ocr as ocr_ops
    from anydoc.formats.pdf.redact import redact_pdf

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf)
    for page in range(4):
        for line in range(40):
            pdf.drawString(40, 800 - line * 19, f"Page {page} line {line} parallel render")
        pdf.showPage()
    pdf.save()
    data = buf.getvalue()
    path = Path(sys.argv[1])
    path.write_bytes(data)

    def work(i: int) -> int:
        kind = i % 3
        if kind == 0:
            doc = PdfHandler().open(path)
            try:
                return len(doc.render_page(i % 4, dpi=144))
            finally:
                doc.close()
        if kind == 1:
            return len(ocr_ops._render(data, i % 4, 144, ""))
        return len(redact_pdf(data, regions=[(i % 4, (40, 40, 200, 120))], dpi=72).data)

    with ThreadPoolExecutor(max_workers=8) as pool:
        sizes = list(pool.map(work, range(96)))
    assert all(sizes), sizes
    print("ok", len(sizes))
    """
)


def test_parallel_renders_do_not_crash_process(tmp_path: Path) -> None:
    """Without the lock this crashes the interpreter (heap corruption) within a few runs."""
    for _ in range(3):
        result = subprocess.run(
            [sys.executable, "-c", _STRESS, str(tmp_path / "stress.pdf")],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert result.returncode == 0, result.stderr[-2000:]
        assert result.stdout.startswith("ok 96")
