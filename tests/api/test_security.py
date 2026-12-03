"""API tests for upload security (T104a): ZIP bombs, macro stripping, type spoofing."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from anydoc.core.security import find_macros
from anydoc.server import ServerSettings, create_app
from tests.fixtures.generate import make_csv, make_docx, make_html, make_pdf, make_png, make_rtf
from tests.fixtures.macros import make_macro_odt, make_macro_ooxml, make_ole_doc, make_zip_bomb

MIB = 1024 * 1024


def _error(response: object, status: int, code: str) -> str:
    assert response.status_code == status, response.text  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert body["error"]["code"] == code
    message: str = body["error"]["message"]
    return message


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[TestClient]:
    settings = ServerSettings(storage_dir=tmp_path / "s", cleanup_interval=0)
    with TestClient(create_app(settings)) as client:
        yield client


def _make_client(tmp_path: Path, **kwargs: object) -> TestClient:
    settings = ServerSettings(storage_dir=tmp_path / "custom", cleanup_interval=0, **kwargs)  # type: ignore[arg-type]
    return TestClient(create_app(settings))


# -- ZIP bombs --------------------------------------------------------------------------


def test_zip_bomb_upload_rejected(app_client: TestClient, tmp_path: Path) -> None:
    bomb = make_zip_bomb(size=20 * MIB)
    assert len(bomb) < MIB  # small on the wire, huge when expanded
    response = app_client.post("/docs", files={"file": ("bomb.docx", bomb)})
    assert "compression ratio" in _error(response, 413, "zip_bomb")
    assert app_client.get("/docs").json() == []
    assert not any((tmp_path / "s").iterdir())


def test_zip_limits_from_settings(tmp_path: Path) -> None:
    with _make_client(tmp_path, zip_max_entries=3) as client:
        response = client.post("/docs", files={"file": ("a.docx", make_docx())})
        assert "entries" in _error(response, 413, "zip_bomb")
    with _make_client(tmp_path, zip_max_ratio=100_000) as client:
        response = client.post("/docs", files={"file": ("a.docx", make_zip_bomb(size=5 * MIB))})
        assert response.status_code == 201, response.text


def test_corrupt_zip_container_is_422(app_client: TestClient) -> None:
    data = bytearray(make_docx())
    # Corrupt the stored/deflated data of the first entry so its CRC no longer matches.
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
        info = zf.infolist()[0]
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    data[start + 5] ^= 0xFF
    response = app_client.post("/docs", files={"file": ("a.docx", bytes(data))})
    assert response.status_code in (415, 422), response.text
    assert app_client.get("/docs").json() == []


# -- macros -------------------------------------------------------------------------


@pytest.mark.parametrize(("fmt", "ext"), [("docx", "docm"), ("xlsx", "xlsm"), ("pptx", "pptm")])
def test_macro_upload_is_stripped(
    app_client: TestClient, tmp_path: Path, fmt: str, ext: str
) -> None:
    data = make_macro_ooxml(fmt)
    response = app_client.post("/docs", files={"file": (f"含巨集.{ext}", data)})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["filename"] == f"含巨集.{fmt}"
    assert body["format"] == fmt
    assert any(name.endswith("vbaProject.bin") for name in body["macros_removed"])
    assert body["macros"] == []
    downloaded = app_client.get(body["download_url"])
    assert downloaded.status_code == 200
    assert f".{fmt}" in downloaded.headers["content-disposition"]
    out = tmp_path / f"out.{fmt}"
    out.write_bytes(downloaded.content)
    assert find_macros(out, fmt) == []
    assert int(body["size"]) == len(downloaded.content)
    # The stripped document is still fully usable through the API.
    text = app_client.get(f"/docs/{body['id']}/text")
    assert text.status_code == 200, text.text


def test_odt_macros_stripped(app_client: TestClient, tmp_path: Path) -> None:
    response = app_client.post("/docs", files={"file": ("macro.odt", make_macro_odt())})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["filename"] == "macro.odt"
    assert sorted(body["macros_removed"]) == [
        "Basic/Standard/Module1.xml",
        "Basic/script-lc.xml",
        "Scripts/python/evil.py",
    ]
    out = tmp_path / "out.odt"
    out.write_bytes(app_client.get(body["download_url"]).content)
    assert find_macros(out, "odt") == []
    assert "巨集測試文件" in app_client.get(f"/docs/{body['id']}/text").json()["text"]


def test_legacy_ole_macros_reported(app_client: TestClient) -> None:
    response = app_client.post("/docs", files={"file": ("old.doc", make_ole_doc())})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["macros"] == ["_VBA_PROJECT"]
    assert body["macros_removed"] == []
    assert app_client.get(f"/docs/{body['id']}").json()["macros"] == ["_VBA_PROJECT"]


def test_macro_policy_reject(tmp_path: Path) -> None:
    with _make_client(tmp_path, macro_policy="reject") as client:
        response = client.post("/docs", files={"file": ("a.docm", make_macro_ooxml("docx"))})
        assert "macros" in _error(response, 422, "macros_not_allowed")
        response = client.post("/docs", files={"file": ("old.doc", make_ole_doc())})
        _error(response, 422, "macros_not_allowed")
        ok = client.post("/docs", files={"file": ("a.docx", make_docx())})
        assert ok.status_code == 201
        assert ok.json()["macros"] == []


def test_macro_policy_keep(tmp_path: Path) -> None:
    data = make_macro_ooxml("xlsx")
    with _make_client(tmp_path, macro_policy="keep") as client:
        body = client.post("/docs", files={"file": ("a.xlsm", data)}).json()
        assert body["filename"] == "a.xlsm"
        assert "xl/vbaProject.bin" in body["macros"]
        assert body["macros_removed"] == []
        assert client.get(body["download_url"]).content == data


def test_converted_outputs_have_no_macro_fields_set(app_client: TestClient) -> None:
    up = app_client.post("/docs", files={"file": ("a.csv", make_csv())}).json()
    response = app_client.post(f"/docs/{up['id']}/convert", params={"to": "xlsx"})
    assert response.status_code in (200, 201), response.text
    created = response.json()
    assert created["macros_removed"] == [] and created["macros"] == []


# -- declared type ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data", "ctype"),
    [
        ("photo.png", make_html(), "image/png"),
        ("photo.png", make_html(), None),
        ("report.docx", make_pdf(), None),
        ("data.pdf", b'{"a": 1}', None),
        ("image.png", make_png(), "application/pdf"),
    ],
)
def test_type_mismatch_rejected(
    app_client: TestClient, name: str, data: bytes, ctype: str | None
) -> None:
    file = (name, data, ctype) if ctype else (name, data)
    response = app_client.post("/docs", files={"file": file})
    assert "claims" in _error(response, 415, "format_mismatch")
    assert app_client.get("/docs").json() == []


@pytest.mark.parametrize(
    ("name", "data", "ctype", "fmt"),
    [
        ("a.csv", make_csv(), "application/vnd.ms-excel", "csv"),
        ("letter.doc", make_rtf(), "application/msword", "rtf"),
        ("blob", make_png(), "application/octet-stream", "png"),
        ("a.png", make_png(), "image/png", "png"),
        ("a.docx", make_docx(), None, "docx"),
    ],
)
def test_legitimate_types_accepted(
    app_client: TestClient, name: str, data: bytes, ctype: str | None, fmt: str
) -> None:
    file = (name, data, ctype) if ctype else (name, data)
    response = app_client.post("/docs", files={"file": file})
    assert response.status_code == 201, response.text
    assert response.json()["format"] == fmt


def test_type_check_can_be_disabled(tmp_path: Path) -> None:
    with _make_client(tmp_path, check_type=False) as client:
        response = client.post("/docs", files={"file": ("photo.png", make_html(), "image/png")})
        assert response.status_code == 201, response.text
        assert response.json()["format"] == "html"


def test_openapi_documents_new_upload_errors(app_client: TestClient) -> None:
    spec = app_client.get("/openapi.json").json()
    upload = spec["paths"]["/docs"]["post"]
    assert {"413", "415", "422"} <= set(upload["responses"])
    props = spec["components"]["schemas"]["DocumentInfo"]["properties"]
    assert {"macros_removed", "macros"} <= set(props)
