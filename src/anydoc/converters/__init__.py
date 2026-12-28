"""Built-in converters registered on the global conversion graph."""

from __future__ import annotations

import threading

from anydoc.converters.docx_text import (
    docx_to_html,
    docx_to_markdown,
    html_to_docx,
    markdown_to_docx,
    register_docx_text,
)
from anydoc.converters.image import (
    RASTER_FORMATS,
    convert_image,
    normalize_image_format,
    register_image,
)
from anydoc.converters.mailmerge import (
    load_records,
    merge_to_files,
    merge_to_pdf,
    merge_to_single,
    template_fields,
)
from anydoc.converters.office_pdf import OFFICE_PDF_SOURCES, register_office_pdf
from anydoc.converters.pdf_image import (
    IMAGE_FORMATS,
    images_to_pdf,
    pdf_to_images,
    register_pdf_image,
)
from anydoc.converters.tabular import (
    csv_to_csv,
    csv_to_json,
    csv_to_xlsx,
    json_to_csv,
    json_to_xlsx,
    register_tabular,
    xlsx_to_csv,
    xlsx_to_csv_files,
    xlsx_to_json,
)
from anydoc.converters.thumbnail import THUMBNAIL_FORMATS, make_thumbnail, render_preview
from anydoc.core.convert import ConversionGraph, Converter, graph

__all__ = [
    "IMAGE_FORMATS",
    "OFFICE_PDF_SOURCES",
    "RASTER_FORMATS",
    "THUMBNAIL_FORMATS",
    "csv_to_csv",
    "convert_image",
    "csv_to_json",
    "csv_to_xlsx",
    "docx_to_html",
    "docx_to_markdown",
    "html_to_docx",
    "images_to_pdf",
    "json_to_csv",
    "json_to_xlsx",
    "load_builtin_converters",
    "load_records",
    "make_thumbnail",
    "markdown_to_docx",
    "merge_to_files",
    "merge_to_pdf",
    "merge_to_single",
    "normalize_image_format",
    "pdf_to_images",
    "register_docx_text",
    "register_image",
    "register_office_pdf",
    "register_pdf_image",
    "register_tabular",
    "render_preview",
    "template_fields",
    "xlsx_to_csv",
    "xlsx_to_csv_files",
    "xlsx_to_json",
]

_load_lock = threading.Lock()
_builtins: tuple[Converter, ...] = ()


def load_builtin_converters() -> None:
    """Make sure all built-in converters are on the global graph (idempotent, thread-safe).

    What is loaded is decided by the graph's content, not by a flag: built-in converters missing
    from the graph are added again. When this returns, every one of them is available, also when
    another thread started loading first.
    """
    global _builtins
    with _load_lock:
        if not _builtins:
            staging = ConversionGraph()
            register_office_pdf(staging)
            register_pdf_image(staging)
            register_image(staging)
            register_docx_text(staging)
            register_tabular(staging)
            _builtins = tuple(staging.converters())
        graph.add_missing(_builtins)
