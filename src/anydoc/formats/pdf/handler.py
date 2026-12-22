"""Read-oriented PDF document and handler built on pypdf and pdfplumber."""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

import pdfplumber
from pypdf import PdfReader

from anydoc.core.errors import CorruptFileError, OperationNotSupportedError
from anydoc.core.model import Capability, Metadata, Part
from anydoc.core.registry import FormatHandler
from anydoc.formats.pdf import annotations as annot_ops
from anydoc.formats.pdf import bookmarks as bookmark_ops
from anydoc.formats.pdf import compress as compress_ops
from anydoc.formats.pdf import forms as forms_ops
from anydoc.formats.pdf import ocr as ocr_ops
from anydoc.formats.pdf import pages as pages_ops
from anydoc.formats.pdf import pdfium as pdfium_ops
from anydoc.formats.pdf import redact as redact_ops
from anydoc.formats.pdf import security as security_ops
from anydoc.formats.pdf import stamp as stamp_ops
from anydoc.formats.pdf import tables as table_ops

_PDF_MIME = "application/pdf"


@dataclass(frozen=True)
class Word:
    """A word with its bounding box in PDF points (origin at the page's top-left)."""

    text: str
    x0: float
    top: float
    x1: float
    bottom: float


@dataclass(frozen=True)
class ImageInfo:
    """An image placed on a page; coordinates are PDF points (top-left origin)."""

    name: str
    x0: float
    top: float
    x1: float
    bottom: float
    src_width: int | None = None
    src_height: int | None = None


@dataclass(frozen=True)
class PageInfo:
    """Page geometry: size is the rotated MediaBox in points, ``rotation`` in degrees."""

    index: int
    width: float
    height: float
    rotation: int


def _opt_date(getter: Any) -> datetime | None:
    try:
        value = getter()
    except Exception:  # malformed date strings
        return None
    return value if isinstance(value, datetime) else None


class PdfDocument:
    """An opened PDF; page content is read lazily through pdfplumber."""

    format = "pdf"

    def __init__(self, data: bytes, *, path: Path | None = None, password: str = "") -> None:
        self.path = path
        self._data = data
        self._reader = PdfReader(io.BytesIO(data))
        self.is_encrypted: bool = self._reader.is_encrypted
        self.is_locked = False
        if self.is_encrypted and not self._reader.decrypt(password):
            self.is_locked = True
        self._plumber: Any = None
        self._password = password
        self.metadata = self._build_metadata()

    # -- helpers -----------------------------------------------------------

    def _require_unlocked(self) -> None:
        if self.is_locked:
            raise OperationNotSupportedError("PDF is encrypted; a valid password is required")

    def _plumber_pdf(self) -> Any:
        self._require_unlocked()
        if self._plumber is None:
            try:
                self._plumber = pdfplumber.open(io.BytesIO(self._data), password=self._password)
            except Exception as exc:
                raise CorruptFileError(f"Cannot parse PDF content: {exc}") from exc
        return self._plumber

    def _plumber_page(self, index: int) -> Any:
        pages = self._plumber_pdf().pages
        if not 0 <= index < len(pages):
            raise IndexError(f"No such page: {index}")
        return pages[index]

    # -- structure ---------------------------------------------------------

    @property
    def page_count(self) -> int | None:
        """Number of pages, or ``None`` while the document is locked."""
        return None if self.is_locked else len(self._reader.pages)

    def pages(self) -> list[PageInfo]:
        """Return geometry for every page."""
        self._require_unlocked()
        out: list[PageInfo] = []
        for i, page in enumerate(self._reader.pages):
            rotation = int(page.rotation) % 360
            width, height = float(page.mediabox.width), float(page.mediabox.height)
            if rotation in (90, 270):
                width, height = height, width
            out.append(PageInfo(index=i, width=width, height=height, rotation=rotation))
        return out

    def page_text(self, index: int) -> str:
        """Return the text of one page (0-based)."""
        return str(self._plumber_page(index).extract_text() or "")

    def words(self, index: int) -> list[Word]:
        """Return the words of one page with bounding boxes."""
        return [
            Word(w["text"], float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"]))
            for w in self._plumber_page(index).extract_words()
        ]

    def images(self, index: int) -> list[ImageInfo]:
        """Return the images placed on one page."""
        out: list[ImageInfo] = []
        for im in self._plumber_page(index).images:
            src = im.get("srcsize") or (None, None)
            out.append(
                ImageInfo(
                    name=str(im.get("name", "")),
                    x0=float(im["x0"]),
                    top=float(im["top"]),
                    x1=float(im["x1"]),
                    bottom=float(im["bottom"]),
                    src_width=src[0],
                    src_height=src[1],
                )
            )
        return out

    def render_page(
        self,
        index: int,
        *,
        dpi: float = 72.0,
        scale: float | None = None,
        path: Path | None = None,
    ) -> bytes:
        """Render one page (0-based) to PNG with pypdfium2 and return the bytes.

        The page's rotation is applied. ``scale`` (1.0 = 72 DPI) overrides ``dpi`` when given.
        If ``path`` is given the PNG is also written there.
        """
        factor = scale if scale is not None else dpi / 72.0
        if factor <= 0:
            raise ValueError("dpi/scale must be positive")
        self._require_unlocked()
        (image,) = pdfium_ops.render_pages(
            self._data, [index], scale=factor, password=self._password
        )
        buf = io.BytesIO()
        image.save(buf, format="PNG", dpi=(factor * 72.0, factor * 72.0))
        data = buf.getvalue()
        if path is not None:
            path.write_bytes(data)
        return data

    # -- page editing (T040) -----------------------------------------------

    def _apply(self, data: bytes) -> None:
        """Replace the document bytes and refresh every cached view of them."""
        if self._plumber is not None:
            self._plumber.close()
            self._plumber = None
        self._data = data
        self._reader = PdfReader(io.BytesIO(data))
        self.is_encrypted = self._reader.is_encrypted
        if self._reader.is_encrypted:
            self._reader.decrypt(self._password)
        self.metadata = self._build_metadata()

    def _edit_source(self) -> bytes:
        self._require_unlocked()
        if self.is_encrypted:
            raise OperationNotSupportedError("Editing encrypted PDFs is not supported yet")
        return self._data

    def merge(self, *others: PdfDocument | bytes | Path) -> None:
        """Append the pages of other PDFs (documents, bytes or paths) to this document."""
        blobs = [self._edit_source()]
        for o in others:
            if isinstance(o, PdfDocument):
                blobs.append(o._edit_source())
            elif isinstance(o, Path):
                blobs.append(o.read_bytes())
            else:
                blobs.append(o)
        self._apply(pages_ops.merge_pdfs(blobs))

    def extract_pages(self, pages: Sequence[int]) -> bytes:
        """Return a new PDF (bytes) with the given 0-based pages; this document is unchanged."""
        return pages_ops.extract_pages(self._edit_source(), pages)

    def split(
        self, *, chunk_size: int | None = None, ranges: Sequence[Sequence[int]] | None = None
    ) -> list[bytes]:
        """Split into several PDFs by ``chunk_size`` or explicit 0-based page ``ranges``."""
        return pages_ops.split_pdf(self._edit_source(), chunk_size=chunk_size, ranges=ranges)

    def rotate_pages(self, angle: int, pages: Iterable[int] | None = None) -> None:
        """Rotate pages (all by default) clockwise by a multiple of 90 degrees."""
        self._apply(pages_ops.rotate_pages(self._edit_source(), angle, pages))

    def reorder_pages(self, order: Sequence[int]) -> None:
        """Reorder pages; ``order`` is a permutation of the 0-based page indexes."""
        self._apply(pages_ops.reorder_pages(self._edit_source(), order))

    def delete_pages(self, pages: Iterable[int]) -> None:
        """Delete the given 0-based pages."""
        self._apply(pages_ops.delete_pages(self._edit_source(), pages))

    def insert_blank_page(self, index: int, *, size: tuple[float, float] | None = None) -> None:
        """Insert a blank page before ``index`` (``page_count`` appends)."""
        self._apply(pages_ops.insert_blank_page(self._edit_source(), index, size=size))

    # -- stamping (T041) ---------------------------------------------------

    def add_text_watermark(self, text: str, **options: Any) -> None:
        """Stamp a text watermark; see :func:`anydoc.formats.pdf.stamp.add_text_watermark`."""
        self._apply(stamp_ops.add_text_watermark(self._edit_source(), text, **options))

    def add_image_watermark(self, image: bytes | Path, **options: Any) -> None:
        """Stamp an image watermark; see :func:`anydoc.formats.pdf.stamp.add_image_watermark`."""
        self._apply(stamp_ops.add_image_watermark(self._edit_source(), image, **options))

    def add_header_footer(self, **options: Any) -> None:
        """Add header/footer text; see :func:`anydoc.formats.pdf.stamp.add_header_footer`."""
        self._apply(stamp_ops.add_header_footer(self._edit_source(), **options))

    def add_page_numbers(self, **options: Any) -> None:
        """Add page numbers; see :func:`anydoc.formats.pdf.stamp.add_page_numbers`."""
        self._apply(stamp_ops.add_page_numbers(self._edit_source(), **options))

    # -- security (T042) ---------------------------------------------------

    def permissions(self) -> security_ops.Permissions:
        """Return the permissions of this document (everything allowed if unencrypted)."""
        self._require_unlocked()
        return security_ops.get_permissions(self._data, self._password)

    def encrypt(self, user_password: str = "", **options: Any) -> bytes:
        """Return an encrypted copy (bytes); see :func:`anydoc.formats.pdf.security.encrypt_pdf`.

        This document is left unchanged.
        """
        self._require_unlocked()
        options.setdefault("source_password", self._password)
        return security_ops.encrypt_pdf(self._data, user_password, **options)

    def decrypt(self) -> None:
        """Strip encryption in place (the document must already be unlocked)."""
        self._require_unlocked()
        self._apply(security_ops.decrypt_pdf(self._data, self._password))

    # -- forms (T043) ------------------------------------------------------

    def form_fields(self) -> list[forms_ops.FormField]:
        """List AcroForm fields (empty when the document has no form)."""
        self._require_unlocked()
        return forms_ops.list_form_fields(self._data, self._password)

    def fill_form(self, values: dict[str, Any], *, flatten: bool = False) -> None:
        """Fill form fields in place; see :func:`anydoc.formats.pdf.forms.fill_form`."""
        self._apply(forms_ops.fill_form(self._edit_source(), values, flatten=flatten))

    def flatten_form(self) -> None:
        """Burn the form field values into the pages and remove the form."""
        self._apply(forms_ops.flatten_form(self._edit_source()))

    # -- annotations (T044) ------------------------------------------------

    def annotations(self) -> list[annot_ops.Annotation]:
        """List annotations (links, popups and form widgets excluded)."""
        self._require_unlocked()
        return annot_ops.list_annotations(self._data, self._password)

    def add_highlight(self, page: int, rects: Any, **kwargs: Any) -> None:
        """Highlight rectangles; see :func:`anydoc.formats.pdf.annotations.add_highlight`."""
        self._apply(annot_ops.add_highlight(self._edit_source(), page, rects, **kwargs))

    def add_text_annotation(self, page: int, text: str, **kwargs: Any) -> None:
        """Add a note or free-text box; see :func:`...annotations.add_text_annotation`."""
        self._apply(annot_ops.add_text_annotation(self._edit_source(), page, text, **kwargs))

    def add_rectangle(self, page: int, rect: Any, **kwargs: Any) -> None:
        """Add a rectangle annotation; see :func:`...annotations.add_rectangle`."""
        self._apply(annot_ops.add_rectangle(self._edit_source(), page, rect, **kwargs))

    def add_stamp(self, page: int, label: str, rect: Any, **kwargs: Any) -> None:
        """Add a stamp annotation; see :func:`...annotations.add_stamp`."""
        self._apply(annot_ops.add_stamp(self._edit_source(), page, label, rect, **kwargs))

    def remove_annotations(self, **kwargs: Any) -> None:
        """Remove annotations; see :func:`...annotations.remove_annotations`."""
        self._apply(annot_ops.remove_annotations(self._edit_source(), **kwargs))

    # -- bookmarks (T045) --------------------------------------------------

    def bookmarks(self) -> list[bookmark_ops.Bookmark]:
        """List the outline as a flat depth-first list with ``level`` hierarchy."""
        self._require_unlocked()
        return bookmark_ops.list_bookmarks(self._data, self._password)

    def set_bookmarks(self, bookmarks: Any) -> None:
        """Replace the outline; see :func:`anydoc.formats.pdf.bookmarks.set_bookmarks`."""
        self._apply(bookmark_ops.set_bookmarks(self._edit_source(), bookmarks))

    def add_bookmark(self, title: str, page: int, *, level: int = 0) -> None:
        """Append a bookmark; see :func:`anydoc.formats.pdf.bookmarks.add_bookmark`."""
        self._apply(bookmark_ops.add_bookmark(self._edit_source(), title, page, level=level))

    def remove_bookmarks(self) -> None:
        """Remove the whole outline."""
        self._apply(bookmark_ops.remove_bookmarks(self._edit_source()))

    # -- tables (T046) -----------------------------------------------------

    def tables(self, pages: Any = None, *, strategy: str = "lines") -> list[table_ops.PdfTable]:
        """Extract tables; see :func:`anydoc.formats.pdf.tables.extract_tables`."""
        self._require_unlocked()
        return table_ops.extract_tables(
            self._data, pages, strategy=strategy, password=self._password
        )

    # -- OCR (T047) --------------------------------------------------------

    def ocr(
        self, pages: Any = None, *, lang: str = ocr_ops.DEFAULT_LANG, dpi: float = 300.0
    ) -> None:
        """OCR scanned pages in place; see :func:`anydoc.formats.pdf.ocr.ocr_pdf`."""
        self._require_unlocked()
        self._apply(ocr_ops.ocr_pdf(self._data, pages, lang=lang, dpi=dpi, password=self._password))

    # -- compression (T048) ------------------------------------------------

    def compress(
        self, *, image_quality: int = 70, max_image_side: int | None = 1600
    ) -> compress_ops.CompressResult:
        """Optimise in place; see :func:`anydoc.formats.pdf.compress.compress_pdf_with_stats`."""
        result = compress_ops.compress_pdf_with_stats(
            self._edit_source(), image_quality=image_quality, max_image_side=max_image_side
        )
        self._apply(result.data)
        return result

    # -- redaction (T049) --------------------------------------------------

    def redact(self, **options: Any) -> redact_ops.RedactResult:
        """Redact in place; see :func:`anydoc.formats.pdf.redact.redact_pdf`."""
        result = redact_ops.redact_pdf(self._edit_source(), **options)
        self._apply(result.data)
        return result

    # -- Document protocol -------------------------------------------------

    def _build_metadata(self) -> Metadata:
        extra: dict[str, Any] = {
            "encrypted": self.is_encrypted,
            "locked": self.is_locked,
            "pdf_version": self._reader.pdf_header.lstrip("%PDF-") or None,
        }
        if self.is_locked:
            return Metadata(format="pdf", mime=_PDF_MIME, extra=extra)
        info = self._reader.metadata
        extra.update(
            {
                "subject": info.subject if info else None,
                "keywords": info.get("/Keywords") if info else None,
                "creator": info.creator if info else None,
                "producer": info.producer if info else None,
            }
        )
        return Metadata(
            format="pdf",
            mime=_PDF_MIME,
            title=(info.title if info else None) or None,
            author=(info.author if info else None) or None,
            created=_opt_date(lambda: info.creation_date) if info else None,
            modified=_opt_date(lambda: info.modification_date) if info else None,
            page_count=len(self._reader.pages),
            extra=extra,
        )

    def parts(self) -> list[Part]:
        """Return one part per page with its size, rotation and visible box in points.

        ``box`` is the CropBox (the region a renderer shows) in unrotated user
        space, so a position on a rendered page maps back to PDF coordinates.
        """
        out: list[Part] = []
        for p in self.pages():
            crop = self._reader.pages[p.index].cropbox
            box = (
                round(float(crop.left), 3),
                round(float(crop.bottom), 3),
                round(float(crop.right), 3),
                round(float(crop.top), 3),
            )
            out.append(
                Part(
                    kind="page",
                    index=p.index,
                    name=f"Page {p.index + 1}",
                    size=(p.width, p.height),
                    rotation=p.rotation,
                    box=box,
                )
            )
        return out

    def text(self) -> str:
        """Return the text of all pages separated by blank lines."""
        return "\n\n".join(self.page_text(i) for i in range(len(self._plumber_pdf().pages)))

    def save(self, path: Path | None = None) -> Path:
        """Write the original bytes to ``path`` (default: the source path) and return it."""
        target = path or self.path
        if target is None:
            raise ValueError("No path given and document has no source path")
        target.write_bytes(self._data)
        return target

    def close(self) -> None:
        """Release the pdfplumber handle if it was opened."""
        if self._plumber is not None:
            self._plumber.close()
            self._plumber = None


class PdfHandler(FormatHandler):
    """Handler for ``.pdf`` documents (read, render and page editing)."""

    format_id: ClassVar[str] = "pdf"
    extensions: ClassVar[tuple[str, ...]] = ("pdf",)
    mime_types: ClassVar[tuple[str, ...]] = (_PDF_MIME,)
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {Capability.READ, Capability.EXTRACT_TEXT, Capability.RENDER, Capability.EDIT}
    )

    @classmethod
    def sniff(cls, head: bytes, path: Path | None) -> float:
        """Return confidence from the ``%PDF-`` header, else from the extension."""
        if head.lstrip(b"\x00 \t\r\n")[:5] == b"%PDF-":
            return 1.0
        if path is not None and path.suffix.lower() == ".pdf":
            return 0.5
        return 0.0

    def open(self, source: Path | bytes, *, password: str = "") -> PdfDocument:
        """Open a PDF from a path or bytes; unparsable input raises ``CorruptFileError``.

        An encrypted file that cannot be unlocked with ``password`` opens in a locked state
        (``is_locked``) exposing only encryption status; content access raises
        ``OperationNotSupportedError``.
        """
        path = source if isinstance(source, Path) else None
        if isinstance(source, Path):
            try:
                data = source.read_bytes()
            except OSError as exc:
                raise CorruptFileError(f"Cannot read {source}: {exc}") from exc
        else:
            data = source
        try:
            return PdfDocument(data, path=path, password=password)
        except Exception as exc:  # pypdf raises many types for bad files
            raise CorruptFileError(f"Invalid PDF: {exc}") from exc
