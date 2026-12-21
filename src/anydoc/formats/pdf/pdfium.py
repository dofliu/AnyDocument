"""Thread-safe access to PDFium (pypdfium2).

PDFium is not thread-safe: calling it from several threads at once (for example the API
server rendering page images in its worker thread pool) corrupts the native heap and
crashes the whole process. Every PDFium call in AnyDocument must therefore go through
:data:`PDFIUM_LOCK`. :func:`render_pages` is the convenience entry point: it opens the
document, renders the requested pages to detached Pillow images and closes every native
object while holding the lock, so no PDFium object outlives it (and no garbage-collector
finalizer can run PDFium code concurrently later).
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

import pypdfium2
from PIL import Image

from anydoc.core.errors import CorruptFileError

PDFIUM_LOCK = threading.RLock()
"""Process-wide lock serialising every PDFium call (re-entrant)."""


def render_pages(
    data: bytes,
    indexes: Sequence[int],
    *,
    scale: float,
    password: str = "",
) -> list[Image.Image]:
    """Render the 0-based ``indexes`` of the PDF ``data`` to Pillow images.

    ``scale`` is the zoom factor (1.0 = 72 DPI); page rotation is applied. The returned
    images own their pixel data (they do not reference PDFium memory). Raises
    :class:`CorruptFileError` when PDFium cannot open the document and :class:`IndexError`
    for a page index outside the document.
    """
    if scale <= 0:
        raise ValueError("dpi/scale must be positive")
    with PDFIUM_LOCK:
        try:
            pdf = pypdfium2.PdfDocument(data, password=password or None)
        except Exception as exc:
            raise CorruptFileError(f"Cannot render PDF: {exc}") from exc
        try:
            count = len(pdf)
            images: list[Image.Image] = []
            for index in indexes:
                if not 0 <= index < count:
                    raise IndexError(f"No such page: {index} (document has {count} pages)")
                page = pdf[index]
                try:
                    bitmap = page.render(scale=scale)
                    try:
                        images.append(bitmap.to_pil().copy())
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            return images
        finally:
            pdf.close()
