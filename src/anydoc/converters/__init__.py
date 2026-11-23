"""Built-in converters registered on the global conversion graph."""

from __future__ import annotations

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

_loaded = False


def load_builtin_converters() -> None:
    """Register all built-in converters on the global graph (idempotent)."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    register_office_pdf()
    register_pdf_image()
    register_image()
    register_docx_text()
    register_tabular()
