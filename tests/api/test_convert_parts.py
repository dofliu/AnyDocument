"""API tests for multi-part conversion output (T105): pages=/sheet=/frames= on /convert."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from anydoc.server import SessionStore
from anydoc.server.conversions import MAX_PARTS

Sample = Callable[[str], Path]
CSV = "名稱,數量\n蘋果,3\n".encode()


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


def _parts_headers(response: Any) -> dict[str, str]:
    return {
        k: v
        for k, v in response.headers.items()
        if k.startswith(("x-conversion-part-", "x-conversion-parts-", "x-conversion-archive"))
    }


def _animated_gif() -> bytes:
    frames = [Image.new("RGB", (16, 12), c) for c in ("red", "lime", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100)
    return buf.getvalue()


def _rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8"))))


# -- /conversions advertises the selection parameter ------------------------------------


def test_conversions_list_part_param(client: TestClient, sample: Sample) -> None:
    pdf_id = _upload(client, "教材.pdf", sample("pdf").read_bytes())
    targets = {t["format"]: t for t in client.get(f"/docs/{pdf_id}/conversions").json()["targets"]}
    assert targets["png"]["part_param"] == "pages"
    xlsx_id = _upload(client, "資料.xlsx", sample("xlsx").read_bytes())
    targets = {t["format"]: t for t in client.get(f"/docs/{xlsx_id}/conversions").json()["targets"]}
    assert targets["csv"]["part_param"] == targets["tsv"]["part_param"] == "sheet"
    assert targets["json"]["part_param"] is None
    gif_id = _upload(client, "動畫.gif", _animated_gif())
    targets = {t["format"]: t for t in client.get(f"/docs/{gif_id}/conversions").json()["targets"]}
    assert targets["png"]["part_param"] == "frames"
    assert targets["webp"]["part_param"] is None


# -- PDF -> images ------------------------------------------------------------------------


def test_convert_pdf_all_pages_zip(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "教材.pdf", sample("pdf").read_bytes())
    for cached in ("false", "true"):
        response = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "pages": "all"})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/zip"
        assert "attachment" in response.headers["content-disposition"]
        assert "png.zip" in response.headers["content-disposition"]
        assert response.headers["x-converted-format"] == "zip"
        assert response.headers["x-conversion-cached"] == cached
        assert response.headers["x-conversion-partial"] == "false"
        assert _parts_headers(response) == {
            "x-conversion-part-unit": "page",
            "x-conversion-parts-converted": "2",
            "x-conversion-parts-total": "2",
            "x-conversion-archive": "zip",
        }
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert zf.namelist() == ["教材-001.png", "教材-002.png"]
        images = [zf.read(n) for n in zf.namelist()]
    for data in images:
        with Image.open(io.BytesIO(data)) as im:
            assert im.format == "PNG"
    # Each entry equals the page rendered on its own.
    for number, data in enumerate(images, start=1):
        single = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "pages": str(number)})
        assert single.content == data


def test_convert_pdf_single_page(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "教材.pdf", sample("pdf").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "jpg", "pages": "2"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/jpeg"
    assert "002.jpg" in response.headers["content-disposition"]
    assert response.headers["x-conversion-partial"] == "true"
    assert _parts_headers(response) == {
        "x-conversion-part-unit": "page",
        "x-conversion-parts-converted": "1",
        "x-conversion-parts-total": "2",
    }
    first = client.get(f"/docs/{doc_id}/convert", params={"to": "jpg"})
    assert first.content != response.content


@pytest.mark.parametrize("pages", ["1-2", "2,1", "1-", "-2"])
def test_convert_pdf_page_ranges(client: TestClient, sample: Sample, pages: str) -> None:
    doc_id = _upload(client, "a.pdf", sample("pdf").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "pages": pages})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        expected = ["a-002.png", "a-001.png"] if pages == "2,1" else ["a-001.png", "a-002.png"]
        assert zf.namelist() == expected


@pytest.mark.parametrize("pages", ["3", "0", "2-1", "x", "1,,2", "1.0"])
def test_convert_invalid_page_selection(client: TestClient, sample: Sample, pages: str) -> None:
    doc_id = _upload(client, "a.pdf", sample("pdf").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "pages": pages})
    assert response.status_code == 400
    assert _code(response) == "invalid_part_selection"


@pytest.mark.parametrize("pages", ["", "1" * 257])
def test_convert_selection_query_validation(client: TestClient, sample: Sample, pages: str) -> None:
    doc_id = _upload(client, "a.pdf", sample("pdf").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "pages": pages})
    assert response.status_code == 422


def test_convert_selection_limit_constant() -> None:
    assert MAX_PARTS == 1000


# -- XLSX -> CSV/TSV ----------------------------------------------------------------------


def test_convert_xlsx_all_sheets_zip(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "資料.xlsx", sample("xlsx").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "csv", "sheet": "all"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert _parts_headers(response) == {
        "x-conversion-part-unit": "sheet",
        "x-conversion-parts-converted": "2",
        "x-conversion-parts-total": "2",
        "x-conversion-archive": "zip",
    }
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert zf.namelist() == ["資料-成績.csv", "資料-備註.csv"]
        sheets = [zf.read(n) for n in zf.namelist()]
    first = client.get(f"/docs/{doc_id}/convert", params={"to": "csv"})
    assert sheets[0] == first.content
    assert sheets[1] != sheets[0]
    assert _rows(sheets[1])


def test_convert_xlsx_sheet_by_name_and_number(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "資料.xlsx", sample("xlsx").read_bytes())
    by_name = client.get(f"/docs/{doc_id}/convert", params={"to": "tsv", "sheet": "備註"})
    assert by_name.status_code == 200, by_name.text
    assert by_name.headers["content-type"].startswith("text/tab-separated-values")
    assert "%E5%82%99%E8%A8%BB.tsv" in by_name.headers["content-disposition"]
    by_number = client.get(f"/docs/{doc_id}/convert", params={"to": "tsv", "sheet": "2"})
    assert by_number.content == by_name.content
    assert by_number.headers["x-conversion-partial"] == "true"
    missing = client.get(f"/docs/{doc_id}/convert", params={"to": "tsv", "sheet": "不存在"})
    assert missing.status_code == 400
    assert _code(missing) == "invalid_part_selection"


# -- animated image frames ----------------------------------------------------------------


def test_convert_gif_frames(client: TestClient) -> None:
    doc_id = _upload(client, "動畫.gif", _animated_gif())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "frames": "all"})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        assert zf.namelist() == ["動畫-001.png", "動畫-002.png", "動畫-003.png"]
        colors = []
        for name in zf.namelist():
            with Image.open(io.BytesIO(zf.read(name))) as im:
                colors.append(im.convert("RGB").getpixel((0, 0)))
    assert colors == [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    assert response.headers["x-conversion-part-unit"] == "frame"


# -- misuse -------------------------------------------------------------------------------


def test_convert_wrong_selection_parameter(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "a.pdf", sample("pdf").read_bytes())
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "png", "sheet": "1"})
    assert response.status_code == 400
    assert _code(response) == "invalid_part_selection"
    assert "pages=" in response.json()["error"]["message"]


def test_convert_selection_on_whole_document_target(client: TestClient) -> None:
    doc_id = _upload(client, "a.csv", CSV)
    response = client.get(f"/docs/{doc_id}/convert", params={"to": "json", "pages": "1"})
    assert response.status_code == 400
    assert _code(response) == "invalid_part_selection"


def test_convert_several_selection_parameters(client: TestClient, sample: Sample) -> None:
    doc_id = _upload(client, "a.pdf", sample("pdf").read_bytes())
    response = client.get(
        f"/docs/{doc_id}/convert", params={"to": "png", "pages": "1", "frames": "1"}
    )
    assert response.status_code == 400
    assert _code(response) == "invalid_part_selection"


# -- POST /convert (new session) ----------------------------------------------------------


def test_convert_to_session_single_part(
    client: TestClient, store: SessionStore, sample: Sample
) -> None:
    doc_id = _upload(client, "資料.xlsx", sample("xlsx").read_bytes())
    response = client.post(f"/docs/{doc_id}/convert", params={"to": "csv", "sheet": "2"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["filename"] == "資料-備註.csv"
    assert response.headers["x-conversion-parts-converted"] == "1"
    download = client.get(f"/docs/{body['id']}/download")
    expected = client.get(f"/docs/{doc_id}/convert", params={"to": "csv", "sheet": "備註"})
    assert download.content == expected.content


@pytest.mark.parametrize("pages", ["all", "1-2", "*"])
def test_convert_to_session_rejects_archive(
    client: TestClient, store: SessionStore, sample: Sample, pages: str
) -> None:
    doc_id = _upload(client, "a.pdf", sample("pdf").read_bytes())
    before = len(store.all())
    response = client.post(f"/docs/{doc_id}/convert", params={"to": "png", "pages": pages})
    assert response.status_code == 400
    assert _code(response) == "invalid_part_selection"
    assert len(store.all()) == before


def test_openapi_documents_selection_parameters(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    path = schema["paths"]["/docs/{doc_id}/convert"]
    for method in ("get", "post"):
        params = {p["name"] for p in path[method]["parameters"]}
        assert {"to", "pages", "sheet", "frames"} <= params
