# ruff: noqa: E501  (inline XML fixtures)

"""Builders of macro-enabled and malicious-looking documents for the security tests (T104a).

Everything is generated in memory from the regular samples; nothing is committed.
"""

from __future__ import annotations

import io
import zipfile

from tests.fixtures.generate import make_docx, make_pptx, make_xlsx

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# Not a real VBA project, but it carries the storage name the scanner looks for.
FAKE_VBA = OLE_MAGIC + b"\x00" * 56 + "_VBA_PROJECT".encode("utf-16-le") + b"\x00" * 64

_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_VBA_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
_VBA_SIG_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProjectSignature"
_VBA_DATA_REL = "http://schemas.microsoft.com/office/2006/relationships/wordVbaData"

# format -> (folder, main part, macro-enabled main content type, plain main content type)
OOXML_MAIN = {
    "docx": (
        "word",
        "document.xml",
        "application/vnd.ms-word.document.macroEnabled.main+xml",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    ),
    "xlsx": (
        "xl",
        "workbook.xml",
        "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    ),
    "pptx": (
        "ppt",
        "presentation.xml",
        "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    ),
}
MACRO_EXT = {"docx": "docm", "xlsx": "xlsm", "pptx": "pptm"}
_MAKERS = {"docx": make_docx, "xlsx": make_xlsx, "pptx": make_pptx}


def _rewrite(data: bytes, changes: dict[str, bytes | None], extra: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            if info.filename in changes:
                new = changes[info.filename]
                if new is not None:
                    dst.writestr(info, new)
                continue
            dst.writestr(info, src.read(info))
        for name, payload in extra.items():
            dst.writestr(name, payload, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def make_macro_ooxml(fmt: str, *, xlm: bool = False, signature: bool = True) -> bytes:
    """Return a macro-enabled ``fmt`` package (``.docm``/``.xlsm``/``.pptm``) with a VBA project.

    ``xlm`` adds an Excel 4.0 macro sheet entry (xlsx only); ``signature`` adds a
    VBA signature part referenced from ``vbaProject.bin.rels``.
    """
    folder, main, macro_ct, plain_ct = OOXML_MAIN[fmt]
    base = _MAKERS[fmt]()
    with zipfile.ZipFile(io.BytesIO(base)) as zf:
        content_types = zf.read("[Content_Types].xml").decode()
        main_rels_name = f"{folder}/_rels/{main}.rels"
        main_rels = zf.read(main_rels_name).decode()
    content_types = content_types.replace(plain_ct, macro_ct)
    # A package may already map ".bin" (printer settings): then the VBA parts get
    # overrides, as Office writes them.
    vba_types = (
        f'<Override PartName="/{folder}/vbaProject.bin" '
        'ContentType="application/vnd.ms-office.vbaProject"/>'
        f'<Override PartName="/{folder}/vbaProjectSignature.bin" '
        'ContentType="application/vnd.ms-office.vbaProjectSignature"/>'
        if 'Extension="bin"' in content_types
        else '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>'
    )
    content_types = content_types.replace(
        "</Types>",
        vba_types
        + (
            f'<Override PartName="/{folder}/vbaData.xml" '
            'ContentType="application/vnd.ms-word.vbaData+xml"/>'
            if fmt == "docx"
            else ""
        )
        + "</Types>",
    )
    main_rels = main_rels.replace(
        "</Relationships>",
        f'<Relationship Id="rIdVba1" Type="{_VBA_REL}" Target="vbaProject.bin"/></Relationships>',
    )
    vba_rels = [
        f'<Relationship Id="rId1" Type="{_VBA_SIG_REL}" Target="vbaProjectSignature.bin"/>'
        if signature
        else "",
        f'<Relationship Id="rId2" Type="{_VBA_DATA_REL}" Target="vbaData.xml"/>'
        if fmt == "docx"
        else "",
    ]
    extra = {
        f"{folder}/vbaProject.bin": FAKE_VBA,
        f"{folder}/_rels/vbaProject.bin.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_REL_NS}">{"".join(vba_rels)}</Relationships>'
        ).encode(),
    }
    if signature:
        extra[f"{folder}/vbaProjectSignature.bin"] = b"signature"
    if fmt == "docx":
        extra[f"{folder}/vbaData.xml"] = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<wne:vbaSuppData xmlns:wne="http://schemas.microsoft.com/office/word/2006/wordml"/>'
        )
    if xlm:
        extra["xl/macrosheets/sheet1.xml"] = b"<xm:macrosheet/>"
    return _rewrite(
        base,
        {"[Content_Types].xml": content_types.encode(), main_rels_name: main_rels.encode()},
        extra,
    )


ODT_CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:script="urn:oasis:names:tc:opendocument:xmlns:script:1.0"
 xmlns:xlink="http://www.w3.org/1999/xlink" office:version="1.3">
<office:scripts><office:event-listeners>
<script:event-listener script:language="ooo:script" script:event-name="dom:load"
 xlink:href="vnd.sun.star.script:Standard.Module1.Main?language=Basic&amp;location=document"/>
</office:event-listeners></office:scripts>
<office:body><office:text><text:p>巨集測試文件</text:p></office:text></office:body>
</office:document-content>"""

ODT_MANIFEST = """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"
 manifest:version="1.3">
<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>
<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
<manifest:file-entry manifest:full-path="Basic/" manifest:media-type="application/binary"/>
<manifest:file-entry manifest:full-path="Basic/Standard/Module1.xml" manifest:media-type="text/xml"/>
<manifest:file-entry manifest:full-path="Basic/script-lc.xml" manifest:media-type="text/xml"/>
<manifest:file-entry manifest:full-path="Scripts/python/evil.py" manifest:media-type=""/>
</manifest:manifest>"""


def make_macro_odt(*, macros: bool = True) -> bytes:
    """Return an ODT document; with ``macros`` it holds Basic and Python script libraries."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")  # stored, first
        content = (
            ODT_CONTENT
            if macros
            else ODT_CONTENT.split("<office:scripts>")[0]
            + (
                "<office:body><office:text><text:p>巨集測試文件</text:p></office:text>"
                "</office:body></office:document-content>"
            )
        )
        zf.writestr("content.xml", content, compress_type=zipfile.ZIP_DEFLATED)
        manifest = ODT_MANIFEST
        if not macros:
            manifest = "\n".join(
                line
                for line in ODT_MANIFEST.splitlines()
                if "Basic/" not in line and "Scripts/" not in line
            )
        zf.writestr("META-INF/manifest.xml", manifest, compress_type=zipfile.ZIP_DEFLATED)
        if macros:
            zf.writestr("Basic/script-lc.xml", "<library:libraries/>")
            zf.writestr(
                "Basic/Standard/Module1.xml",
                '<script:module script:name="Module1">Sub Main\nShell "calc"\nEnd Sub</script:module>',
            )
            zf.writestr("Scripts/python/evil.py", "import os\n")
    return out.getvalue()


def make_ole_doc(*, vba: bool = True) -> bytes:
    """Return bytes that detect as a legacy ``.doc``; with ``vba`` they carry a VBA storage."""
    body = OLE_MAGIC + b"\x00" * 120 + "WordDocument".encode("utf-16-le") + b"\x00" * 200
    return body + ("_VBA_PROJECT".encode("utf-16-le") if vba else b"") + b"\x00" * 300


def make_zip_bomb(base: bytes | None = None, *, size: int = 20 * 1024 * 1024) -> bytes:
    """Return ``base`` (default: a DOCX) with an extra entry of ``size`` zero bytes (~1000:1)."""
    return _rewrite(
        base if base is not None else make_docx(),
        {},
        {"word/media/padding.bin": b"\x00" * size},
    )
