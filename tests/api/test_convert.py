"""API tests for the conversion endpoints (T102): /conversions and /convert?to=."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

import anydoc.external
from anydoc.converters import docx_to_markdown, xlsx_to_csv
from anydoc.server import SessionStore
from anydoc.server import conversions as conv
from anydoc.server.views import CACHE_DIR_NAME

Sample = Callable[[str], Path]
MISSING = "0" * 32
CSV = "名稱,數量\n蘋果,3\n香蕉,5\n".encode()


def _upload(client: TestClient, name: str, data: bytes) -> str:
    response = client.post("/docs", files={"file": (name, data)})
    assert response.status_code == 201, response.text
    doc_id: str = response.json()["id"]
    return doc_id


def _code(response: Any) -> str:
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["message"]
    code: str = body["error"]["code"]
    return code


@pytest.fixture
def no_libreoffice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend LibreOffice is not installed."""
    real = anydoc.external.is_available

    def fake(tool: str) -> bool:
        return False if tool == "libreoffice" else real(tool)

    monkeypatch.setattr(anydoc.external, "is_available", fake)
    monkeypatch.setattr(conv, "is_available", fake)


# -- /conversions -----------------------------------------------------------------------


def test_conversions_csv(client: TestClient) -> None:
    doc_id = _upload(client, "清單.csv", CSV)
    response = client.get(f"/docs/{doc_id}/conversions")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == doc_id
    assert body["format"] == "csv"
    assert body["count"] == len(body["targets"])
    targets = {t["format"]: t for t in body["targets"]}
    assert {"json", "tsv", "xlsx"} <= set(targets)
    assert "csv" not in targets
    assert targets["xlsx"] == {
        "format": "xlsx",
        "extension": "xlsx",
        "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "steps": ["csv->xlsx"],
        "available": True,
        "requires": [],
        "single_part": None,
        "part_param": None,
        "url": f"/docs/{doc_id}/convert?to=xlsx",
    }
    flags = [t["available"] for t in body["targets"]]
    assert flags == sorted(flags, reverse=True)  # available targets first


def test_conversions_without_targets(client: TestClient) -> None:
    doc_id = _upload(client, "note.txt", "純文字".encode())
    body = client.get(f"/docs/{doc_id}/conversions").json()
    assert body["format"] == "txt"
    assert body["count"] == 0
    assert body["targets"] == []


def test_conversions_lists_unavailable(client: TestClient, no_libreoffice: None) -> None:
    doc_id = _upload(client, "data.csv", CSV)
    targets = {t["format"]: t for t in client.get(f"/docs/{doc_id}/conversions").json()["targets"]}
    assert targets["pdf"]["available"] is False
    assert targets["pdf"]["requires"] == ["libreoffice"]
    assert targets["pdf"]["steps"][-1] == "xlsx->pdf (libreoffice)"
    assert targets["json"]["available"] is True


def test_conversions_not_found(client: TestClient) -> None:
    response = client.get(f"/docs/{MISSING}/conversions")
    assert response.status_code == 404
    assert _code(response) == "not_found"


# -- GET /convert -----------------------------------------------------------------------


def test_convert_csv_to_json(client: TestClient) -> None:
    doc_id = _upload(client, "清單.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "json"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["content-disposition"] == (
        "attachment; filename*=utf-8''%E6%B8%85%E5%96%AE.json"
    )
    assert response.headers["x-converted-format"] == "json"
    assert response.headers["x-conversion-steps"] == "csv->json"
    assert response.headers["x-conversion-cached"] == "false"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-conversion-partial"] == "false"
    assert "x-conversion-parts-total" not in response.headers
    rows = json.loads(response.content)
    assert rows == [{"名稱": "蘋果", "數量": 3}, {"名稱": "香蕉", "數量": 5}]


def test_convert_is_cached(client: TestClient, store: SessionStore) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    first = client.get(f"/docs/{doc_id}/convert", params={"to": "xlsx"})
    second = client.get(f"/docs/{doc_id}/convert", params={"to": "xlsx"})
    assert first.headers["x-conversion-cached"] == "false"
    assert second.headers["x-conversion-cached"] == "true"
    assert first.content == second.content
    cached = list((store.root / doc_id / CACHE_DIR_NAME).glob("convert-*"))
    assert [p.suffix for p in cached] == [".xlsx"]
    sheet = load_workbook(io.BytesIO(first.content)).active
    assert sheet is not None
    assert [[c.value for c in row] for row in sheet.iter_rows()] == [
        ["名稱", "數量"],
        ["蘋果", 3],
        ["香蕉", 5],
    ]


@pytest.mark.parametrize("target", ["md", "MARKDOWN", ".md"])
def test_convert_docx_to_markdown(
    client: TestClient, sample: Sample, tmp_path: Path, target: str
) -> None:
    source = sample("docx")
    doc_id = _upload(client, "報告.docx", source.read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": target})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.headers["x-converted-format"] == "markdown"
    assert "%E5%A0%B1%E5%91%8A.md" in response.headers["content-disposition"]
    expected = tmp_path / "expected.md"
    docx_to_markdown(source, expected)
    assert response.content == expected.read_bytes()


def test_convert_xlsx_to_csv_matches_converter(
    client: TestClient, sample: Sample, tmp_path: Path
) -> None:
    source = sample("xlsx")
    doc_id = _upload(client, source.name, source.read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "csv"})
    assert response.status_code == 200, response.text
    expected = tmp_path / "expected.csv"
    xlsx_to_csv(source, expected)
    assert response.content == expected.read_bytes()


def test_convert_image_chain(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "圖.png", sample("png").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "jpg"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/jpeg"
    # Direct Pillow conversion (T037) instead of the png -> pdf -> jpeg detour.
    assert response.headers["x-conversion-steps"] == "png->jpeg (pillow)"
    assert response.headers["x-conversion-partial"] == "false"
    with Image.open(io.BytesIO(response.content)) as im:
        assert im.format == "JPEG"


def test_convert_same_format_returns_original(client: TestClient) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "csv"})
    assert response.status_code == 200
    assert response.content == CSV
    assert response.headers["x-conversion-steps"] == "copy"


def test_convert_unknown_target(client: TestClient) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "xyz"})
    assert response.status_code == 400
    assert _code(response) == "unknown_target"


def test_convert_no_path(client: TestClient) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "dxf"})
    assert response.status_code == 422
    assert _code(response) == "no_conversion_path"
    assert "csv to dxf" in response.json()["error"]["message"]


@pytest.mark.parametrize("params", [{}, {"to": ""}, {"to": "x" * 33}])
def test_convert_invalid_query(client: TestClient, params: dict[str, str]) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params=params)
    assert response.status_code == 422
    assert _code(response) == "validation_error"


def test_convert_missing_tool(client: TestClient, no_libreoffice: None) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "pdf"})
    assert response.status_code == 501
    assert _code(response) == "external_tool_missing"
    assert "libreoffice" in response.json()["error"]["message"]


def test_convert_not_found(client: TestClient) -> None:
    response = client.get(f"/docs/{MISSING}/convert", params={"to": "pdf"})
    assert response.status_code == 404
    response = client.post(f"/docs/{MISSING}/convert", params={"to": "pdf"})
    assert response.status_code == 404


@pytest.mark.requires("libreoffice")
def test_convert_docx_to_pdf(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "報告.docx", sample("docx").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "pdf"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-conversion-steps"] == "docx->pdf (libreoffice)"
    assert response.content.startswith(b"%PDF")


# -- partial conversions ----------------------------------------------------------------


def _partial_headers(response: Any) -> dict[str, str]:
    return {k: v for k, v in response.headers.items() if k.startswith("x-conversion-part")}


def test_convert_multipage_pdf_is_flagged_partial(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "教材.pdf", sample("pdf").read_bytes())
    assert client.get(f"/docs/{doc_id}/parts").json()["count"] == 2
    targets = {t["format"]: t for t in client.get(f"/docs/{doc_id}/conversions").json()["targets"]}
    assert targets["png"]["single_part"] == "page"
    for _ in range(2):  # fresh and cached responses carry the same warning
        response = client.get(f"/docs/{doc_id}/convert", params={"to": "png"})
        assert response.status_code == 200, response.text
        assert _partial_headers(response) == {
            "x-conversion-partial": "true",
            "x-conversion-part-unit": "page",
            "x-conversion-parts-converted": "1",
            "x-conversion-parts-total": "2",
        }


def test_convert_multisheet_xlsx_is_flagged_partial(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "資料.xlsx", sample("xlsx").read_bytes())
    targets = {t["format"]: t for t in client.get(f"/docs/{doc_id}/conversions").json()["targets"]}
    assert targets["csv"]["single_part"] == targets["tsv"]["single_part"] == "sheet"
    assert targets["json"]["single_part"] is None
    for target in ("csv", "tsv"):
        response = client.get(f"/docs/{doc_id}/convert", params={"to": target})
        assert _partial_headers(response) == {
            "x-conversion-partial": "true",
            "x-conversion-part-unit": "sheet",
            "x-conversion-parts-converted": "1",
            "x-conversion-parts-total": "2",
        }
    complete = client.get(f"/docs/{doc_id}/convert", params={"to": "json"})
    assert _partial_headers(complete) == {"x-conversion-partial": "false"}
    assert len(json.loads(complete.content)) == 2  # both sheets are in the JSON


def test_convert_single_part_sources_are_not_partial(client: TestClient, sample: Sample) -> None:
    # One sheet -> CSV and one page -> PNG lose nothing.
    xlsx_id = _upload(client, "a.csv", CSV)
    one_sheet = client.post(f"/docs/{xlsx_id}/convert", params={"to": "xlsx"}).json()["id"]
    response = client.get(f"/docs/{one_sheet}/convert", params={"to": "csv"})
    assert _partial_headers(response) == {"x-conversion-partial": "false"}
    png_id = _upload(client, "a.png", sample("png").read_bytes())
    response = client.get(f"/docs/{png_id}/convert", params={"to": "webp"})
    assert _partial_headers(response) == {"x-conversion-partial": "false"}


def test_convert_to_session_reports_partial(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "教材.pdf", sample("pdf").read_bytes())
    response = client.post(f"/docs/{doc_id}/convert", params={"to": "png"})
    assert response.status_code == 201, response.text
    assert response.headers["x-conversion-partial"] == "true"
    assert response.headers["x-conversion-parts-total"] == "2"


@pytest.mark.requires("libreoffice")
def test_convert_office_to_image_counts_rendition_pages(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "簡報.pptx", sample("pptx").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png"})
    assert response.status_code == 200, response.text
    assert _partial_headers(response) == {
        "x-conversion-partial": "true",
        "x-conversion-part-unit": "page",
        "x-conversion-parts-converted": "1",
        "x-conversion-parts-total": "2",
    }


# -- POST /convert ----------------------------------------------------------------------


def test_convert_to_session(client: TestClient, store: SessionStore) -> None:
    doc_id = _upload(client, "清單.csv", CSV)
    response = client.post(f"/docs/{doc_id}/convert", params={"to": "xlsx"})
    assert response.status_code == 201, response.text
    body = response.json()
    new_id = body["id"]
    assert new_id != doc_id
    assert response.headers["location"] == f"/docs/{new_id}"
    assert response.headers["x-converted-format"] == "xlsx"
    assert body["filename"] == "清單.xlsx"
    assert body["format"] == "xlsx"
    assert body["download_url"] == f"/docs/{new_id}/download"
    assert len(store) == 2

    # The new session behaves like an upload: view it and convert it back.
    info = client.get(f"/docs/{new_id}/info")
    assert info.status_code == 200
    assert info.json()["format"] == "xlsx"
    back = client.get(f"/docs/{new_id}/convert", params={"to": "csv"})
    assert back.status_code == 200
    assert back.content.decode("utf-8").replace("\r\n", "\n") == CSV.decode()

    # The original session is untouched.
    original = client.get(f"/docs/{doc_id}/download")
    assert original.content == CSV
    assert client.get(f"/docs/{doc_id}").json()["format"] == "csv"


def test_convert_to_session_errors(client: TestClient, store: SessionStore) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    assert client.post(f"/docs/{doc_id}/convert", params={"to": "xyz"}).status_code == 400
    assert client.post(f"/docs/{doc_id}/convert", params={"to": "dxf"}).status_code == 422
    assert client.post(f"/docs/{doc_id}/convert").status_code == 422
    assert len(store) == 1


def test_convert_to_session_too_large(client: TestClient, store: SessionStore) -> None:
    # A limit lowered after the upload still applies to the session made from the result.
    data = b"a,b,c\n" + b"".join(b"%d,%d,%d\n" % (i, i, i) for i in range(6000))
    doc_id = _upload(client, "big.csv", data)
    store.max_bytes = 20_000
    response = client.post(f"/docs/{doc_id}/convert", params={"to": "json"})
    assert response.status_code == 413, response.text
    assert _code(response) == "too_large"
    assert len(store) == 1


def test_openapi_lists_conversion_endpoints(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert "get" in schema["paths"]["/docs/{doc_id}/conversions"]
    convert = schema["paths"]["/docs/{doc_id}/convert"]
    assert {"get", "post"} <= set(convert)
    params = {p["name"]: p for p in convert["get"]["parameters"]}
    assert params["to"]["required"] is True


# -- direct image conversion (T037) -----------------------------------------------------


def _animated_gif() -> bytes:
    frames = [Image.new("RGB", (16, 12), c) for c in ("red", "lime", "blue")]
    buf = io.BytesIO()
    frames[0].save(
        buf, format="GIF", save_all=True, append_images=frames[1:], duration=[100, 200, 300]
    )
    return buf.getvalue()


def test_convert_animated_gif_to_png_is_flagged_partial(client: TestClient) -> None:
    doc_id = _upload(client, "動畫.gif", _animated_gif())
    targets = {t["format"]: t for t in client.get(f"/docs/{doc_id}/conversions").json()["targets"]}
    assert targets["png"]["single_part"] == "frame"
    assert targets["webp"]["single_part"] is None
    assert targets["png"]["steps"] == ["gif->png (pillow)"]
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png"})
    assert response.status_code == 200, response.text
    assert _partial_headers(response) == {
        "x-conversion-partial": "true",
        "x-conversion-part-unit": "frame",
        "x-conversion-parts-converted": "1",
        "x-conversion-parts-total": "3",
    }


def test_convert_animated_gif_to_webp_keeps_every_frame(client: TestClient) -> None:
    doc_id = _upload(client, "動畫.gif", _animated_gif())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "webp"})
    assert response.status_code == 200, response.text
    assert response.headers["x-conversion-steps"] == "gif->webp (pillow)"
    assert response.headers["x-conversion-partial"] == "false"
    with Image.open(io.BytesIO(response.content)) as im:
        assert im.format == "WEBP"
        assert im.n_frames == 3


def test_convert_transparent_png_to_jpeg_on_white(client: TestClient) -> None:
    image = Image.new("RGBA", (20, 10), (255, 0, 0, 0))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    doc_id = _upload(client, "透明.png", buf.getvalue())
    response = client.post(f"/docs/{doc_id}/convert", params={"to": "jpeg"})
    assert response.status_code == 201, response.text
    new_id = response.json()["id"]
    info = client.get(f"/docs/{new_id}").json()
    assert info["format"] == "jpeg"
    downloaded = client.get(f"/docs/{new_id}/download")
    assert downloaded.status_code == 200
    with Image.open(io.BytesIO(downloaded.content)) as im:
        assert im.format == "JPEG"
        assert min(im.convert("RGB").getpixel((10, 5))) > 240  # type: ignore[arg-type]
