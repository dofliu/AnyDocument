"""Tests for anydoc.core.security (T104a): ZIP bombs, macro stripping, declared type checks."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from docx import Document as WordDocument
from openpyxl import load_workbook
from pptx import Presentation

import anydoc
from anydoc.core import errors
from anydoc.core.detect import detect
from anydoc.core.security import (
    MACRO_ENABLED_EXTENSIONS,
    UploadPolicy,
    ZipLimits,
    check_declared_type,
    check_zip,
    find_macros,
    format_for_extension,
    format_for_mime,
    macro_free_filename,
    secure_file,
    strip_macros,
)
from tests.fixtures.generate import (
    make_csv,
    make_docx,
    make_html,
    make_pdf,
    make_png,
    make_pptx,
    make_rtf,
    make_txt,
    make_xlsx,
)
from tests.fixtures.macros import (
    MACRO_EXT,
    OOXML_MAIN,
    make_macro_odt,
    make_macro_ooxml,
    make_ole_doc,
    make_zip_bomb,
)

MIB = 1024 * 1024


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _zip(entries: dict[str, bytes], compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=compress) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return out.getvalue()


# -- errors -------------------------------------------------------------------------


def test_new_errors_extend_the_hierarchy() -> None:
    assert issubclass(errors.ZipBombError, errors.SecurityLimitError)
    assert issubclass(errors.MacroRejectedError, errors.SecurityLimitError)
    assert issubclass(errors.FormatMismatchError, errors.UnsupportedFormatError)
    import anydoc.core as core

    assert core.ZipBombError is errors.ZipBombError
    assert core.MacroRejectedError is errors.MacroRejectedError
    assert core.FormatMismatchError is errors.FormatMismatchError


# -- ZIP limits -----------------------------------------------------------------------


def test_zip_limits_defaults_follow_architecture() -> None:
    lim = ZipLimits()
    assert lim.max_ratio == 100
    assert lim.max_total_bytes == 1024 * MIB
    assert lim.max_entries == 10_000


@pytest.mark.parametrize(
    "kwargs",
    [{"max_ratio": 0.5}, {"max_total_bytes": 0}, {"max_entries": 0}, {"ratio_min_bytes": -1}],
)
def test_zip_limits_validation(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        ZipLimits(**kwargs)  # type: ignore[arg-type]


def test_check_zip_accepts_normal_office_files(tmp_path: Path) -> None:
    stats = check_zip(_write(tmp_path, "a.docx", make_docx()))
    assert stats.entries > 3
    assert 0 < stats.compressed_bytes < stats.uncompressed_bytes
    assert stats.ratio < 100
    # bytes input works too
    assert check_zip(make_docx()).entries == stats.entries


def test_check_zip_rejects_high_ratio_entry() -> None:
    bomb = make_zip_bomb(size=5 * MIB)
    with pytest.raises(errors.ZipBombError, match="compression ratio"):
        check_zip(bomb)
    # A generous ratio lets the same archive through.
    assert check_zip(bomb, ZipLimits(max_ratio=100_000)).uncompressed_bytes > 5 * MIB


def test_check_zip_ratio_ignores_small_entries() -> None:
    small = _zip({"a.xml": b"\x00" * (512 * 1024)})  # ~1000:1 but below 1 MiB
    assert check_zip(small).entries == 1
    with pytest.raises(errors.ZipBombError):
        check_zip(small, ZipLimits(ratio_min_bytes=1024))


def test_check_zip_rejects_many_small_entries_by_overall_ratio() -> None:
    data = _zip({f"part{i}.xml": b"\x00" * (200 * 1024) for i in range(20)})
    with pytest.raises(errors.ZipBombError, match="archive"):
        check_zip(data)


def test_check_zip_total_limit() -> None:
    data = _zip({"a.bin": bytes(range(256)) * 4096}, zipfile.ZIP_STORED)  # 1 MiB
    assert check_zip(data, ZipLimits(max_total_bytes=MIB)).uncompressed_bytes == MIB
    with pytest.raises(errors.ZipBombError, match="expands"):
        check_zip(data, ZipLimits(max_total_bytes=MIB - 1))


def test_check_zip_entry_limit() -> None:
    data = _zip({f"{i}.txt": b"x" for i in range(11)})
    assert check_zip(data, ZipLimits(max_entries=11)).entries == 11
    with pytest.raises(errors.ZipBombError, match="11 entries"):
        check_zip(data, ZipLimits(max_entries=10))


@pytest.mark.parametrize(
    "name", ["../evil.txt", "a/../../evil", "/etc/passwd", "C:/x.txt", "a\\..\\b"]
)
def test_check_zip_rejects_escaping_names(name: str) -> None:
    with pytest.raises(errors.ZipBombError, match="escapes"):
        check_zip(_zip({name: b"x"}))


def test_check_zip_detects_crc_corruption() -> None:
    data = bytearray(_zip({"a.txt": b"hello world " * 50}, zipfile.ZIP_STORED))
    offset = bytes(data).index(b"hello world")
    data[offset] ^= 0xFF
    with pytest.raises(errors.CorruptFileError):
        check_zip(bytes(data))
    # Without verification only the directory is checked.
    assert check_zip(bytes(data), verify=False).entries == 1


def test_check_zip_unreadable() -> None:
    with pytest.raises(errors.CorruptFileError):
        check_zip(b"PK\x03\x04 not really a zip")


def test_check_zip_encrypted_entry_is_corrupt() -> None:
    data = bytearray(_zip({"a.txt": b"secret"}, zipfile.ZIP_STORED))
    # Set the "encrypted" flag bit in the local and central headers.
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):
        pos = bytes(data).index(sig)
        flag_pos = pos + (6 if sig == b"PK\x03\x04" else 8)
        data[flag_pos] |= 0x01
    with pytest.raises(errors.CorruptFileError):
        check_zip(bytes(data))


# -- macros: OOXML --------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["docx", "xlsx", "pptx"])
def test_find_macros_ooxml(tmp_path: Path, fmt: str) -> None:
    folder = OOXML_MAIN[fmt][0]
    path = _write(tmp_path, f"a.{MACRO_EXT[fmt]}", make_macro_ooxml(fmt))
    assert detect(path).format == fmt
    found = set(find_macros(path, fmt))
    assert f"{folder}/vbaProject.bin" in found
    assert f"{folder}/vbaProjectSignature.bin" in found
    plain = _write(tmp_path, f"b.{fmt}", _plain(fmt))
    assert find_macros(plain, fmt) == []


def _plain(fmt: str) -> bytes:
    return {"docx": make_docx, "xlsx": make_xlsx, "pptx": make_pptx}[fmt]()


@pytest.mark.parametrize("fmt", ["docx", "xlsx", "pptx"])
def test_strip_macros_ooxml_produces_clean_package(tmp_path: Path, fmt: str) -> None:
    folder, main, macro_ct, plain_ct = OOXML_MAIN[fmt]
    path = _write(tmp_path, f"a.{MACRO_EXT[fmt]}", make_macro_ooxml(fmt))
    before = zipfile.ZipFile(path).namelist()
    report = strip_macros(path, fmt)
    assert f"{folder}/vbaProject.bin" in report.removed
    assert f"{folder}/vbaProjectSignature.bin" in report.removed
    assert report.remaining == ()
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        assert zf.testzip() is None
        ct = zf.read("[Content_Types].xml").decode()
        rels = zf.read(f"{folder}/_rels/{main}.rels").decode()
    # Order of the kept entries is unchanged; nothing macro-related is left.
    assert names == [n for n in before if n not in report.removed]
    assert not any("vba" in n.lower() for n in names)
    assert find_macros(path, fmt) == []
    assert macro_ct not in ct and plain_ct in ct
    assert "vbaProject" not in ct
    assert "vbaProject" not in rels
    assert detect(path).format == fmt
    # The result is still a valid document for its library and for anydoc.
    doc = anydoc.open(path)
    try:
        assert doc.text().strip()
    finally:
        doc.close()
    loaders = {
        "docx": lambda: WordDocument(str(path)),
        "xlsx": lambda: load_workbook(path),
        "pptx": lambda: Presentation(str(path)),
    }
    assert loaders[fmt]() is not None


def test_strip_macros_docx_removes_vba_data_and_override(tmp_path: Path) -> None:
    path = _write(tmp_path, "a.docm", make_macro_ooxml("docx"))
    report = strip_macros(path, "docx")
    assert "word/vbaData.xml" in report.removed
    assert "word/_rels/vbaProject.bin.rels" in report.removed
    with zipfile.ZipFile(path) as zf:
        ct = zf.read("[Content_Types].xml").decode()
        assert "vbaData" not in ct
        # Dangling rels of the removed part are harmless but must not reference it.
        for name in zf.namelist():
            if name.endswith(".rels"):
                assert 'vbaProject.bin"' not in zf.read(name).decode()


def test_strip_macros_keeps_xlm_macro_sheets_as_remaining(tmp_path: Path) -> None:
    path = _write(tmp_path, "a.xlsm", make_macro_ooxml("xlsx", xlm=True))
    assert "xl/macrosheets/sheet1.xml" in find_macros(path, "xlsx")
    report = strip_macros(path, "xlsx")
    assert report.remaining == ("xl/macrosheets/sheet1.xml",)
    assert "xl/vbaProject.bin" in report.removed
    assert find_macros(path, "xlsx") == ["xl/macrosheets/sheet1.xml"]


def test_strip_macros_without_macros_leaves_file_untouched(tmp_path: Path) -> None:
    data = make_docx()
    path = _write(tmp_path, "a.docx", data)
    assert strip_macros(path, "docx").removed == ()
    assert path.read_bytes() == data
    txt = _write(tmp_path, "a.txt", make_txt())
    assert strip_macros(txt, "txt").removed == ()


def test_strip_macros_rewrites_macro_content_type_even_without_vba(tmp_path: Path) -> None:
    data = make_macro_ooxml("docx", signature=False)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            if "vba" not in info.filename.lower():
                dst.writestr(info, src.read(info))
    path = _write(tmp_path, "a.docm", out.getvalue())
    report = strip_macros(path, "docx")
    assert report.removed == ()
    ct = zipfile.ZipFile(path).read("[Content_Types].xml").decode()
    assert "macroEnabled" not in ct


def test_strip_macros_atomic_on_corrupt_xml(tmp_path: Path) -> None:
    data = make_macro_ooxml("docx")
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            payload = src.read(info)
            if info.filename == "[Content_Types].xml":
                payload = payload[:-20]
            dst.writestr(info, payload)
    path = _write(tmp_path, "a.docm", out.getvalue())
    before = path.read_bytes()
    with pytest.raises(errors.CorruptFileError):
        strip_macros(path, "docx")
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.docm"]


# -- macros: ODF ----------------------------------------------------------------------


def test_strip_macros_odt(tmp_path: Path) -> None:
    path = _write(tmp_path, "a.odt", make_macro_odt())
    assert detect(path).format == "odt"
    assert set(find_macros(path, "odt")) == {
        "Basic/script-lc.xml",
        "Basic/Standard/Module1.xml",
        "Scripts/python/evil.py",
    }
    report = strip_macros(path, "odt")
    assert len(report.removed) == 3
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        manifest = zf.read("META-INF/manifest.xml").decode()
        content = zf.read("content.xml").decode()
    assert "Basic/" not in manifest and "Scripts/" not in manifest
    assert "content.xml" in manifest
    assert "event-listener" not in content and "office:scripts" not in content
    assert find_macros(path, "odt") == []
    assert detect(path).format == "odt"
    doc = anydoc.open(path)
    try:
        assert "巨集測試文件" in doc.text()
    finally:
        doc.close()


def test_odt_without_macros_unchanged(tmp_path: Path) -> None:
    data = make_macro_odt(macros=False)
    path = _write(tmp_path, "a.odt", data)
    assert find_macros(path, "odt") == []
    assert strip_macros(path, "odt").removed == ()
    assert path.read_bytes() == data


# -- macros: legacy OLE -----------------------------------------------------------------


def test_ole_vba_is_detected_but_not_removable(tmp_path: Path) -> None:
    path = _write(tmp_path, "a.doc", make_ole_doc())
    assert detect(path).format == "doc"
    assert find_macros(path, "doc") == ["_VBA_PROJECT"]
    before = path.read_bytes()
    report = strip_macros(path, "doc")
    assert report == type(report)(removed=(), remaining=("_VBA_PROJECT",))
    assert path.read_bytes() == before
    clean = _write(tmp_path, "b.doc", make_ole_doc(vba=False))
    assert find_macros(clean, "doc") == []


def test_ole_scan_finds_marker_across_chunk_boundary(tmp_path: Path) -> None:
    marker = "_VBA_PROJECT".encode("utf-16-le")
    data = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * (MIB - 8 - 5) + marker + b"\x00" * 10
    path = _write(tmp_path, "a.xls", data)
    assert find_macros(path, "xls") == ["_VBA_PROJECT"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.docm", "a.docx"),
        ("報告.XLSM", "報告.xlsx"),
        ("x.pptm", "x.pptx"),
        ("t.dotm", "t.dotx"),
        ("t.ppsm", "t.ppsx"),
        ("a.docx", "a.docx"),
        ("docm", "docm"),
        (".docm", ".docm"),
    ],
)
def test_macro_free_filename(name: str, expected: str) -> None:
    assert macro_free_filename(name) == expected
    assert set(MACRO_ENABLED_EXTENSIONS) >= {"docm", "xlsm", "pptm"}


# -- declared type ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "fmt"),
    [
        ("a.PDF", "pdf"),
        ("photo.jpg", "jpeg"),
        ("a.tif", "tiff"),
        ("a.docm", "docx"),
        ("a.htm", "html"),
        ("a.yml", "yaml"),
        ("a.unknown", None),
        ("noext", None),
        (".pdf", None),
        (None, None),
    ],
)
def test_format_for_extension(name: str | None, fmt: str | None) -> None:
    assert format_for_extension(name) == fmt


@pytest.mark.parametrize(
    ("mime", "fmt"),
    [
        ("application/pdf", "pdf"),
        ("Image/PNG; charset=binary", "png"),
        ("image/jpg", "jpeg"),
        ("application/vnd.ms-word.document.macroEnabled.12", "docx"),
        ("application/octet-stream", None),
        ("", None),
        (None, None),
    ],
)
def test_format_for_mime(mime: str | None, fmt: str | None) -> None:
    assert format_for_mime(mime) == fmt


@pytest.mark.parametrize(
    ("detected", "name", "ctype"),
    [
        ("pdf", "a.pdf", "application/pdf"),
        ("json", "data.txt", "text/plain"),  # text dialects mix freely
        ("csv", "a.csv", "application/vnd.ms-excel"),  # Windows browsers
        ("rtf", "letter.doc", "application/msword"),  # Word saves RTF as .doc
        ("html", "sheet.xls", None),
        ("docx", "a.docm", "application/vnd.ms-word.document.macroEnabled.12"),
        ("png", "a.bin", "application/octet-stream"),
        ("png", None, None),
    ],
)
def test_check_declared_type_accepts(detected: str, name: str | None, ctype: str | None) -> None:
    check_declared_type(detected, name, ctype)


@pytest.mark.parametrize(
    ("detected", "name", "ctype", "match"),
    [
        ("html", "photo.png", None, "file name"),
        ("pdf", "report.docx", None, "file name"),
        ("json", "data.pdf", None, "file name"),
        ("png", "a.png", "application/pdf", "declared type"),
        ("svg", "a.svg", "image/png", "declared type"),
        ("docx", "a.xlsx", None, "file name"),
    ],
)
def test_check_declared_type_rejects(
    detected: str, name: str | None, ctype: str | None, match: str
) -> None:
    with pytest.raises(errors.FormatMismatchError, match=match):
        check_declared_type(detected, name, ctype)


# -- secure_file / UploadPolicy -------------------------------------------------------


def test_upload_policy_validation() -> None:
    assert UploadPolicy().macro_policy == "strip"
    with pytest.raises(ValueError):
        UploadPolicy(macro_policy="run")  # type: ignore[arg-type]


def test_secure_file_strips_and_renames(tmp_path: Path) -> None:
    path = _write(tmp_path, "upload.docm", make_macro_ooxml("docx"))
    report = secure_file(path, "docx", filename="報告.docm")
    assert report.filename == "報告.docx"
    assert "word/vbaProject.bin" in report.macros_removed
    assert report.macros == ()
    assert find_macros(path, "docx") == []


def test_secure_file_keep_and_reject(tmp_path: Path) -> None:
    data = make_macro_ooxml("xlsx")
    kept = _write(tmp_path, "a.xlsm", data)
    report = secure_file(kept, "xlsx", UploadPolicy(macro_policy="keep"))
    assert report.filename == "a.xlsm"
    assert "xl/vbaProject.bin" in report.macros
    assert kept.read_bytes() == data
    with pytest.raises(errors.MacroRejectedError, match="macros"):
        secure_file(kept, "xlsx", UploadPolicy(macro_policy="reject"))
    clean = _write(tmp_path, "b.csv", make_csv())
    assert secure_file(clean, "csv", UploadPolicy(macro_policy="reject")).macros == ()


def test_secure_file_checks_type_then_zip(tmp_path: Path) -> None:
    pdf = _write(tmp_path, "a.docx", make_pdf())
    with pytest.raises(errors.FormatMismatchError):
        secure_file(pdf, "pdf")
    assert secure_file(pdf, "pdf", UploadPolicy(check_type=False)).filename == "a.docx"
    bomb = _write(tmp_path, "b.docx", make_zip_bomb(size=5 * MIB))
    with pytest.raises(errors.ZipBombError):
        secure_file(bomb, "docx")
    assert secure_file(bomb, "docx", UploadPolicy(zip_limits=None)).macros == ()


def test_secure_file_content_type_and_other_formats(tmp_path: Path) -> None:
    png = _write(tmp_path, "a.png", make_png())
    with pytest.raises(errors.FormatMismatchError):
        secure_file(png, "png", content_type="text/html")
    assert secure_file(png, "png", content_type="image/png").filename == "a.png"
    html = _write(tmp_path, "a.html", make_html())
    assert secure_file(html, "html").macros_removed == ()
    rtf = _write(tmp_path, "a.doc", make_rtf())
    assert secure_file(rtf, "rtf").filename == "a.doc"


def test_strip_keeps_bin_default_still_needed_by_other_parts(tmp_path: Path) -> None:
    data = make_macro_ooxml("docx")
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info))
        dst.writestr("word/embeddings/other.bin", b"payload")
    path = _write(tmp_path, "a.docm", out.getvalue())
    strip_macros(path, "docx")
    ct = zipfile.ZipFile(path).read("[Content_Types].xml").decode()
    # other.bin still relies on the ".bin" default, so it is kept.
    assert 'Extension="bin"' in ct
    assert "word/embeddings/other.bin" in zipfile.ZipFile(path).namelist()


def test_check_zip_streaming_total_guard() -> None:
    # Declared sizes pass (total limit equals the declared size) but the stream check
    # counts every byte too.
    data = _zip({"a.bin": b"a" * 1000, "b.bin": b"b" * 1000}, zipfile.ZIP_STORED)
    assert check_zip(data, ZipLimits(max_total_bytes=2000)).uncompressed_bytes == 2000
