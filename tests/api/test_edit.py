"""API tests for the editing endpoints (T103a): /operations, /edit, /history, /undo, /redo."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pypdf import PdfReader

from anydoc.server import ServerSettings, SessionStore, create_app
from tests.fixtures.generate import make_pdf

MISSING = "0" * 32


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


def _edit(client: TestClient, doc_id: str, *ops: dict[str, Any]) -> Any:
    return client.post(f"/docs/{doc_id}/edit", json={"operations": list(ops)})


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _pdf(client: TestClient, doc_id: str) -> PdfReader:
    response = client.get(f"/docs/{doc_id}/download")
    assert response.status_code == 200
    return PdfReader(io.BytesIO(response.content))


# -- /operations ------------------------------------------------------------------------


def test_operations_pdf(client: TestClient) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    response = client.get(f"/docs/{doc_id}/operations")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == doc_id and body["format"] == "pdf"
    assert body["editable"] is True
    assert body["count"] == len(body["operations"]) > 10
    ops = {item["op"]: item for item in body["operations"]}
    rotate = ops["rotate_pages"]
    assert rotate["description"]
    assert "angle" in rotate["params"]["properties"]
    assert rotate["params"]["required"] == ["angle"]


def test_operations_not_editable_format(client: TestClient) -> None:
    doc_id = _upload(client, "a.csv", b"a,b\n1,2\n")
    body = client.get(f"/docs/{doc_id}/operations").json()
    assert body == {"id": doc_id, "format": "csv", "editable": False, "count": 0, "operations": []}


def test_operations_missing_document(client: TestClient) -> None:
    response = client.get(f"/docs/{MISSING}/operations")
    assert response.status_code == 404
    assert _code(response) == "not_found"


# -- /edit ------------------------------------------------------------------------------


def test_edit_applies_and_updates_session(client: TestClient) -> None:
    doc_id = _upload(client, "報告.pdf", make_pdf())
    size_before = client.get(f"/docs/{doc_id}").json()["size"]
    response = _edit(
        client,
        doc_id,
        _op("insert_blank_page", index=2),
        _op("rotate_pages", angle=90, pages=[0]),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == doc_id
    assert body["version"] == 1
    assert body["operations"] == ["insert_blank_page", "rotate_pages"]
    assert body["can_undo"] is True and body["can_redo"] is False
    assert body["download_url"] == f"/docs/{doc_id}/download"

    info = client.get(f"/docs/{doc_id}").json()
    assert info["size"] == body["size"] != size_before
    assert info["filename"] == "報告.pdf"
    reader = _pdf(client, doc_id)
    assert len(reader.pages) == 3
    assert int(reader.pages[0].get("/Rotate", 0)) == 90
    assert client.get(f"/docs/{doc_id}/parts").json()["count"] == 3


def test_edit_invalid_operation_400(client: TestClient) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    before = client.get(f"/docs/{doc_id}/download").content
    for ops in (
        [_op("rotate_pages", angle=45)],
        [_op("delete_pages", pages=[5])],
        [_op("explode")],
        [_op("add_text_watermark", text="x", font_path="/etc/passwd")],
        [_op("rotate_pages", angle=90), _op("delete_pages", pages=[9])],
    ):
        response = _edit(client, doc_id, *ops)
        assert response.status_code == 400, response.text
        assert _code(response) == "invalid_operation"
    assert client.get(f"/docs/{doc_id}/download").content == before
    assert client.get(f"/docs/{doc_id}/history").json()["version"] == 0


def test_edit_request_validation_422(client: TestClient) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    for payload in ({}, {"operations": []}, {"operations": [{"params": {}}]}, [1]):
        response = client.post(f"/docs/{doc_id}/edit", json=payload)
        assert response.status_code == 422, payload
        assert _code(response) == "validation_error"


def test_edit_unsupported_format_400(client: TestClient) -> None:
    doc_id = _upload(client, "a.csv", b"a,b\n1,2\n")
    response = _edit(client, doc_id, _op("rotate_pages", angle=90))
    assert response.status_code == 400
    assert _code(response) == "operation_not_supported"


def test_edit_missing_document_404(client: TestClient) -> None:
    response = _edit(client, MISSING, _op("rotate_pages", angle=90))
    assert response.status_code == 404
    assert _code(response) == "not_found"


def test_edit_merge_other_sessions(client: TestClient) -> None:
    first = _upload(client, "a.pdf", make_pdf())
    second = _upload(client, "b.pdf", make_pdf())
    table = _upload(client, "c.csv", b"a\n1\n")
    response = _edit(client, first, _op("merge", documents=[second]))
    assert response.status_code == 200, response.text
    assert len(_pdf(client, first).pages) == 4
    assert len(_pdf(client, second).pages) == 2

    response = _edit(client, first, _op("merge", documents=[MISSING]))
    assert response.status_code == 404
    response = _edit(client, first, _op("merge", documents=[table]))
    assert response.status_code == 400
    assert _code(response) == "invalid_operation"


def test_edit_result_size_limit_413(tmp_path: Path) -> None:
    data = make_pdf()
    store = SessionStore(tmp_path / "s", max_bytes=len(data) + 100)
    settings = ServerSettings(max_upload_bytes=len(data) + 100, cleanup_interval=0)
    with TestClient(create_app(settings, store=store)) as client:
        doc_id = _upload(client, "a.pdf", data)
        response = _edit(client, doc_id, _op("merge", documents=[doc_id]))
        assert response.status_code == 413
        assert _code(response) == "too_large"
        assert client.get(f"/docs/{doc_id}/download").content == data
    store.close()


# -- /history, /undo, /redo -------------------------------------------------------------


def test_history_undo_redo(client: TestClient) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    original = client.get(f"/docs/{doc_id}/download").content
    history = client.get(f"/docs/{doc_id}/history").json()
    assert history == {
        "id": doc_id,
        "version": 0,
        "can_undo": False,
        "can_redo": False,
        "undo": [],
        "redo": [],
    }
    response = client.post(f"/docs/{doc_id}/undo")
    assert response.status_code == 409
    assert _code(response) == "nothing_to_undo"
    response = client.post(f"/docs/{doc_id}/redo")
    assert response.status_code == 409
    assert _code(response) == "nothing_to_redo"

    assert _edit(client, doc_id, _op("delete_pages", pages=[1])).status_code == 200
    edited = client.get(f"/docs/{doc_id}/download").content
    history = client.get(f"/docs/{doc_id}/history").json()
    assert history["version"] == 1 and history["can_undo"] is True
    assert history["undo"][0]["version"] == 0
    assert history["undo"][0]["operations"] == ["delete_pages"]
    assert history["undo"][0]["size"] == len(original)
    assert history["undo"][0]["time"].endswith("Z")

    response = client.post(f"/docs/{doc_id}/undo")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 0
    assert body["operations"] == ["delete_pages"]
    assert body["can_undo"] is False and body["can_redo"] is True
    assert body["size"] == len(original)
    assert client.get(f"/docs/{doc_id}/download").content == original
    assert client.get(f"/docs/{doc_id}").json()["size"] == len(original)

    response = client.post(f"/docs/{doc_id}/redo")
    assert response.status_code == 200
    assert response.json()["version"] == 1
    assert client.get(f"/docs/{doc_id}/download").content == edited
    assert client.get(f"/docs/{doc_id}/parts").json()["count"] == 1


def test_history_missing_document(client: TestClient) -> None:
    for method, url in (
        ("get", "history"),
        ("post", "undo"),
        ("post", "redo"),
    ):
        response = client.request(method.upper(), f"/docs/{MISSING}/{url}")
        assert response.status_code == 404
        assert _code(response) == "not_found"


def test_max_history_setting(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "s")
    settings = ServerSettings(cleanup_interval=0, max_history=2)
    with TestClient(create_app(settings, store=store)) as client:
        doc_id = _upload(client, "a.pdf", make_pdf())
        for _ in range(3):
            assert _edit(client, doc_id, _op("rotate_pages", angle=90)).status_code == 200
        history = client.get(f"/docs/{doc_id}/history").json()
        assert [e["version"] for e in history["undo"]] == [1, 2]
    store.close()


def test_session_delete_removes_versions(client: TestClient, store: SessionStore) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    _edit(client, doc_id, _op("rotate_pages", angle=90))
    folder = store.root / doc_id
    assert (folder / ".versions").is_dir()
    assert client.delete(f"/docs/{doc_id}").status_code == 204
    assert not folder.exists()


def test_versions_not_listed_as_documents(client: TestClient) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    _edit(client, doc_id, _op("rotate_pages", angle=90))
    assert [d["id"] for d in client.get("/docs").json()] == [doc_id]


# -- caches follow edits ----------------------------------------------------------------


def test_render_and_conversion_follow_edits(client: TestClient) -> None:
    doc_id = _upload(client, "a.pdf", make_pdf())
    first = client.get(f"/docs/{doc_id}/render/1?size=64")
    assert first.status_code == 200
    etag = first.headers["etag"]
    png_before = client.get(f"/docs/{doc_id}/convert?to=png")
    assert png_before.status_code == 200, png_before.text
    assert client.get(f"/docs/{doc_id}/convert?to=png").headers["x-conversion-cached"] == "true"

    assert _edit(client, doc_id, _op("delete_pages", pages=[0])).status_code == 200
    assert client.get(f"/docs/{doc_id}/render/1?size=64").status_code == 404
    again = client.get(f"/docs/{doc_id}/render/0?size=64", headers={"If-None-Match": etag})
    assert again.status_code == 200
    png_after = client.get(f"/docs/{doc_id}/convert?to=png")
    assert png_after.headers["x-conversion-cached"] == "false"
    assert png_after.headers["x-conversion-partial"] == "false"
    assert png_after.content != png_before.content

    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    png_undone = client.get(f"/docs/{doc_id}/convert?to=png")
    assert png_undone.headers["x-conversion-cached"] == "false"
    assert png_undone.headers["x-conversion-parts-total"] == "2"
    assert png_undone.content == png_before.content
    assert client.get(f"/docs/{doc_id}/render/1?size=64").status_code == 200


def test_openapi_lists_editing_endpoints(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    for path in ("operations", "edit", "history", "undo", "redo"):
        assert f"/docs/{{doc_id}}/{path}" in paths


# -- DOCX (T103b) -----------------------------------------------------------------------


def _docx_texts(client: TestClient, doc_id: str) -> list[str]:
    from docx import Document as load_docx

    response = client.get(f"/docs/{doc_id}/download")
    assert response.status_code == 200
    return [p.text for p in load_docx(io.BytesIO(response.content)).paragraphs]


def test_operations_docx(client: TestClient) -> None:
    from tests.fixtures.generate import make_docx

    doc_id = _upload(client, "a.docx", make_docx())
    body = client.get(f"/docs/{doc_id}/operations").json()
    assert body["format"] == "docx" and body["editable"] is True
    ops = {item["op"]: item for item in body["operations"]}
    assert {"replace_text", "add_table", "accept_revisions", "add_comment"} <= set(ops)
    assert ops["replace_text"]["params"]["required"] == ["find"]


def test_edit_docx_undo_redo_and_text_view(client: TestClient) -> None:
    from tests.fixtures.generate import BODY, make_docx

    doc_id = _upload(client, "a.docx", make_docx())
    response = _edit(
        client,
        doc_id,
        _op("replace_text", find="測試", replace="範例"),
        _op("add_heading", text="附錄", level=1),
        _op("add_paragraph", text="新增內容"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 1
    assert body["operations"] == ["replace_text", "add_heading", "add_paragraph"]
    texts = _docx_texts(client, doc_id)
    assert texts[-2:] == ["附錄", "新增內容"]
    assert BODY.replace("測試", "範例") in texts
    text = client.get(f"/docs/{doc_id}/text", params={"format": "plain"})
    assert "新增內容" in text.text

    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    assert "新增內容" not in _docx_texts(client, doc_id)
    assert client.post(f"/docs/{doc_id}/redo").status_code == 200
    assert _docx_texts(client, doc_id)[-1] == "新增內容"


def test_edit_docx_invalid_400_keeps_document(client: TestClient) -> None:
    from tests.fixtures.generate import make_docx

    doc_id = _upload(client, "a.docx", make_docx())
    before = client.get(f"/docs/{doc_id}/download").content
    for ops in (
        [_op("set_cell", table=9, row=0, col=0, text="x")],
        [_op("add_heading", text="x", level=12)],
        [_op("rotate_pages", angle=90)],
    ):
        response = _edit(client, doc_id, *ops)
        assert response.status_code == 400, response.text
        assert _code(response) == "invalid_operation"
    assert client.get(f"/docs/{doc_id}/download").content == before
    assert client.get(f"/docs/{doc_id}/history").json()["version"] == 0


# -- XLSX (T103c) -----------------------------------------------------------------------


def _xlsx_rows(client: TestClient, doc_id: str, sheet: int = 0) -> list[list[Any]]:
    from openpyxl import load_workbook

    response = client.get(f"/docs/{doc_id}/download")
    assert response.status_code == 200
    ws = load_workbook(io.BytesIO(response.content)).worksheets[sheet]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def test_operations_xlsx(client: TestClient) -> None:
    from tests.fixtures.generate import make_xlsx

    doc_id = _upload(client, "a.xlsx", make_xlsx())
    body = client.get(f"/docs/{doc_id}/operations").json()
    assert body["format"] == "xlsx" and body["editable"] is True
    ops = {item["op"]: item for item in body["operations"]}
    assert {"set_cell", "set_range", "add_sheet", "sort_range", "set_font", "merge_cells"} <= set(
        ops
    )
    assert ops["set_cell"]["params"]["required"] == ["cell", "value"]
    assert "range" in ops["sort_range"]["params"]["properties"]


def test_edit_xlsx_undo_redo_and_views(client: TestClient) -> None:
    from tests.fixtures.generate import make_xlsx

    doc_id = _upload(client, "成績.xlsx", make_xlsx())
    response = _edit(
        client,
        doc_id,
        _op("set_range", top_left="A5", rows=[["趙六", "研發部", 99]]),
        _op(
            "sort_range", range="A1:C5", keys=[{"column": "C", "ascending": False}], has_header=True
        ),
        _op("add_sheet", title="摘要", index=0),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 1
    assert body["operations"] == ["set_range", "sort_range", "add_sheet"]
    rows = _xlsx_rows(client, doc_id, 1)
    assert [r[0] for r in rows[1:5]] == ["趙六", "王小明", "陳美玲", "林志豪"]
    parts = client.get(f"/docs/{doc_id}/parts").json()
    assert "摘要" in str(parts)
    text = client.get(f"/docs/{doc_id}/text", params={"format": "plain"})
    assert "趙六" in text.text

    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    assert "趙六" not in str(_xlsx_rows(client, doc_id, 0))
    assert client.post(f"/docs/{doc_id}/redo").status_code == 200
    assert _xlsx_rows(client, doc_id, 1)[1][0] == "趙六"


def test_edit_xlsx_invalid_400_keeps_document(client: TestClient) -> None:
    from tests.fixtures.generate import make_xlsx

    doc_id = _upload(client, "a.xlsx", make_xlsx())
    before = client.get(f"/docs/{doc_id}/download").content
    for ops in (
        [_op("set_cell", sheet="不存在", cell="A1", value=1)],
        [_op("set_cell", cell="A0", value=1)],
        [_op("set_fill", range="A1:XFD1048576", color="FF0000")],
        [_op("add_paragraph", text="x")],
    ):
        response = _edit(client, doc_id, *ops)
        assert response.status_code == 400, response.text
        assert _code(response) == "invalid_operation"
        assert "operations[0]" in response.json()["error"]["message"]
    assert client.get(f"/docs/{doc_id}/download").content == before
    assert client.get(f"/docs/{doc_id}/history").json()["version"] == 0


# -- PPTX (T103d) -----------------------------------------------------------------------


def _pptx_titles(client: TestClient, doc_id: str) -> list[str]:
    from pptx import Presentation

    response = client.get(f"/docs/{doc_id}/download")
    assert response.status_code == 200
    prs = Presentation(io.BytesIO(response.content))
    return [s.shapes.title.text if s.shapes.title is not None else "" for s in prs.slides]


def test_operations_pptx(client: TestClient) -> None:
    from tests.fixtures.generate import make_pptx

    doc_id = _upload(client, "a.pptx", make_pptx())
    body = client.get(f"/docs/{doc_id}/operations").json()
    assert body["format"] == "pptx" and body["editable"] is True
    assert body["count"] == 41
    ops = {item["op"]: item for item in body["operations"]}
    assert {"add_slide", "duplicate_slide", "set_notes", "add_textbox", "add_shape"} <= set(ops)
    assert "kind" in ops["add_shape"]["params"]["required"]


def test_edit_pptx_undo_redo_and_views(client: TestClient) -> None:
    from tests.fixtures.generate import TITLE, make_pptx

    doc_id = _upload(client, "簡報.pptx", make_pptx())
    response = _edit(
        client,
        doc_id,
        _op("add_slide", title="結論", body="謝謝", notes="收尾"),
        _op("move_slide", index=2, to=0),
        _op(
            "add_textbox",
            slide=0,
            text="機密",
            left="1cm",
            top="1cm",
            width="4cm",
            height="1cm",
            color="FF0000",
        ),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 1
    assert body["operations"] == ["add_slide", "move_slide", "add_textbox"]
    assert _pptx_titles(client, doc_id) == ["結論", TITLE, "第二頁"]
    text = client.get(f"/docs/{doc_id}/text", params={"format": "plain"}).text
    assert "機密" in text and "謝謝" in text
    assert len(client.get(f"/docs/{doc_id}/parts").json()["parts"]) == 3

    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    assert _pptx_titles(client, doc_id) == [TITLE, "第二頁"]
    assert client.post(f"/docs/{doc_id}/redo").status_code == 200
    assert _pptx_titles(client, doc_id)[0] == "結論"


def test_edit_pptx_invalid_400_keeps_document(client: TestClient) -> None:
    from tests.fixtures.generate import make_pptx

    doc_id = _upload(client, "a.pptx", make_pptx())
    before = client.get(f"/docs/{doc_id}/download").content
    for ops in (
        [_op("delete_slide", index=5)],
        [_op("delete_shape", slide=0, shape_id=999)],
        [_op("add_slide", layout="Blank", title="x")],
        [_op("add_shape", slide=0, kind="oval", left="1km", top=0, width=1, height=1)],
        [_op("set_cell", cell="A1", value=1)],
    ):
        response = _edit(client, doc_id, *ops)
        assert response.status_code == 400, response.text
        assert _code(response) == "invalid_operation"
        assert "operations[0]" in response.json()["error"]["message"]
    assert client.get(f"/docs/{doc_id}/download").content == before
    assert client.get(f"/docs/{doc_id}/history").json()["version"] == 0


def test_edit_pptx_table_roundtrip(client: TestClient) -> None:
    from pptx import Presentation

    from tests.fixtures.generate import make_pptx

    doc_id = _upload(client, "表格.pptx", make_pptx())
    response = _edit(
        client,
        doc_id,
        _op(
            "add_table",
            slide=1,
            data=[["地區", "營收"], ["北區", 120], ["南區", 95.5]],
            left="1cm",
            top="3cm",
            width="12cm",
        ),
    )
    assert response.status_code == 200, response.text
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    shape_id = next(int(s.shape_id) for s in prs.slides[1].shapes if s.has_table)
    ident = {"slide": 1, "shape_id": shape_id}
    response = _edit(
        client,
        doc_id,
        _op("insert_table_row", **ident, values=["合計", 215.5]),
        _op("merge_table_cells", **ident, row1=0, col1=0, row2=0, col2=1),
        _op("format_table_cells", **ident, rows=0, bold=True, fill="1F4E79", align="center"),
        _op("set_table_column_width", **ident, col=0, width="4cm"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == 2
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    table = next(s for s in prs.slides[1].shapes if s.has_table).table
    assert [[c.text for c in row.cells] for row in table.rows][1:] == [
        ["北區", "120"],
        ["南區", "95.5"],
        ["合計", "215.5"],
    ]
    assert table.cell(0, 0).is_merge_origin and table.cell(0, 0).span_width == 2
    assert table.columns[0].width == 4 * 360000
    assert "合計" in client.get(f"/docs/{doc_id}/text", params={"format": "plain"}).text

    response = _edit(client, doc_id, _op("delete_table_column", **ident, index=1))
    assert response.status_code == 400 and _code(response) == "invalid_operation"
    assert "unmerge first" in response.json()["error"]["message"]
    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    table = next(s for s in prs.slides[1].shapes if s.has_table).table
    assert len(table.rows) == 3 and not table.cell(0, 0).is_merge_origin


def _dxf_doc(client: TestClient, doc_id: str) -> Any:
    from anydoc.formats.dxf import DxfHandler

    response = client.get(f"/docs/{doc_id}/download")
    assert response.status_code == 200
    return DxfHandler().open(response.content)


def test_operations_dxf(client: TestClient) -> None:
    from tests.fixtures.generate import make_dxf

    doc_id = _upload(client, "a.dxf", make_dxf())
    body = client.get(f"/docs/{doc_id}/operations").json()
    assert body["format"] == "dxf" and body["editable"] is True
    assert body["count"] == 34
    ops = {item["op"]: item for item in body["operations"]}
    assert {"add_layer", "add_line", "move_entities", "insert_block", "explode"} <= set(ops)
    assert set(ops["insert_block"]["params"]["required"]) == {"name", "insert"}


def test_edit_dxf_undo_redo_and_views(client: TestClient) -> None:
    from tests.fixtures.generate import make_dxf

    doc_id = _upload(client, "平面圖.dxf", make_dxf())
    svg_before = client.get(f"/docs/{doc_id}/render/0", params={"format": "svg"})
    assert svg_before.status_code == 200
    response = _edit(
        client,
        doc_id,
        _op("add_layer", name="家具", color="blue"),
        _op("add_text", text="會議室", insert=[0, 80], height=6, layer="家具"),
        _op("define_block", name="椅"),
        _op("add_circle", center=[0, 0], radius=2, block="椅"),
        _op("insert_block", name="椅", insert=[40, 40], layer="家具"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 1
    assert body["operations"][0] == "add_layer" and len(body["operations"]) == 5
    assert "會議室" in client.get(f"/docs/{doc_id}/text", params={"format": "plain"}).text
    doc = _dxf_doc(client, doc_id)
    assert len(doc.inserts(name="椅")) == 1
    svg_after = client.get(f"/docs/{doc_id}/render/0", params={"format": "svg"})
    assert svg_after.status_code == 200 and svg_after.content != svg_before.content

    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    assert "家具" not in {layer.name for layer in _dxf_doc(client, doc_id).layers()}
    assert client.post(f"/docs/{doc_id}/redo").status_code == 200
    assert "家具" in {layer.name for layer in _dxf_doc(client, doc_id).layers()}


def test_edit_dxf_invalid_400_keeps_document(client: TestClient) -> None:
    from tests.fixtures.generate import make_dxf

    doc_id = _upload(client, "a.dxf", make_dxf())
    before = client.get(f"/docs/{doc_id}/download").content
    for ops in (
        [_op("delete_entities", handles=["FFFFF"])],
        [_op("add_layer", name="牆")],
        [_op("add_circle", center=[0, 0], radius=-1)],
        [_op("insert_block", name="無", insert=[0, 0])],
        [_op("add_slide")],
    ):
        response = _edit(client, doc_id, *ops)
        assert response.status_code == 400, response.text
        assert _code(response) == "invalid_operation"
        assert "operations[0]" in response.json()["error"]["message"]
    assert client.get(f"/docs/{doc_id}/download").content == before
    assert client.get(f"/docs/{doc_id}/history").json()["version"] == 0


def test_edit_pptx_chart_roundtrip(client: TestClient) -> None:
    from pptx import Presentation

    from tests.fixtures.generate import make_pptx

    doc_id = _upload(client, "圖表.pptx", make_pptx())
    response = _edit(
        client,
        doc_id,
        _op(
            "add_chart",
            slide=1,
            kind="column",
            categories=["北區", "南區"],
            series=[{"name": "營收", "values": [120, 95.5]}],
            title="各區營收",
            left="1cm",
            top="3cm",
            width="12cm",
            height="8cm",
        ),
    )
    assert response.status_code == 200, response.text
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    shape_id = next(int(s.shape_id) for s in prs.slides[1].shapes if s.has_chart)
    ident = {"slide": 1, "shape_id": shape_id}
    response = _edit(
        client,
        doc_id,
        _op(
            "update_chart_data",
            **ident,
            categories=["北區", "南區", "東區"],
            series=[
                {"name": "營收", "values": [130, 90, 70]},
                {"name": "成本", "values": [1, 2, 3]},
            ],
        ),
        _op("set_chart_options", **ident, legend="bottom", y_title="萬元", data_labels=True),
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == 2
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    chart = next(s for s in prs.slides[1].shapes if s.has_chart).chart
    assert list(chart.plots[0].categories) == ["北區", "南區", "東區"]
    assert [list(s.values) for s in chart.plots[0].series] == [[130, 90, 70], [1, 2, 3]]
    assert chart.chart_title.text_frame.text == "各區營收"
    assert chart.value_axis.axis_title.text_frame.text == "萬元"

    response = _edit(client, doc_id, _op("set_chart_options", slide=1, shape_id=2, title="x"))
    assert response.status_code == 400 and _code(response) == "invalid_operation"
    assert "not a chart" in response.json()["error"]["message"]
    response = _edit(
        client,
        doc_id,
        _op(
            "update_chart_data", **ident, categories=["a"], series=[{"name": "s", "values": [True]}]
        ),
    )
    assert response.status_code == 400 and _code(response) == "invalid_operation"
    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    chart = next(s for s in prs.slides[1].shapes if s.has_chart).chart
    assert list(chart.plots[0].categories) == ["北區", "南區"]


# -- PPTX layouts, backgrounds, themes and slide size (T106c) ----------------------------


def test_edit_pptx_theme_layout_and_size(client: TestClient) -> None:
    from pptx import Presentation

    from tests.fixtures.generate import make_pptx

    doc_id = _upload(client, "簡報.pptx", make_pptx())
    donor = _upload(client, "範本.pptx", make_pptx())
    table = _upload(client, "c.csv", b"a\n1\n")
    response = _edit(
        client,
        donor,
        _op("set_theme_colors", colors={"accent1": "7030A0"}),
        _op("set_theme_fonts", major="Garamond", minor="Verdana"),
    )
    assert response.status_code == 200, response.text

    response = _edit(
        client,
        doc_id,
        _op("apply_theme", document=donor),
        _op("set_slide_layout", slide=1, layout="Two Content"),
        _op("rename_layout", layout="Two Content", name="雙欄"),
        _op("remove_unused_layouts"),
        _op("set_background", color="FFF2CC", slide=0),
        _op("set_master_text_style", kind="title", size=40, bold=True),
        _op("set_slide_size", size="16:9"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == 1
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    assert (int(prs.slide_width), int(prs.slide_height)) == (12192000, 6858000)
    assert [layout.name for layout in prs.slide_layouts] == ["Title Slide", "雙欄"]
    assert prs.slides[1].slide_layout.name == "雙欄"
    assert prs.slides[1].shapes.title.text == "第二頁"
    fill = prs.slides[0].background.fill
    assert str(fill.fore_color.rgb) == "FFF2CC"
    theme = prs.slide_master.part.part_related_by(
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
    ).blob.decode()
    assert "7030A0" in theme and "Garamond" in theme and "Verdana" in theme
    text = client.get(f"/docs/{doc_id}/text", params={"format": "plain"}).text
    assert "第二頁" in text

    response = _edit(client, doc_id, _op("apply_theme", document=MISSING))
    assert response.status_code == 404
    response = _edit(client, doc_id, _op("apply_theme", document=table))
    assert response.status_code == 400 and _code(response) == "invalid_operation"
    response = _edit(client, doc_id, _op("set_background", color="none"))
    assert response.status_code == 400 and _code(response) == "invalid_operation"

    assert client.post(f"/docs/{doc_id}/undo").status_code == 200
    prs = Presentation(io.BytesIO(client.get(f"/docs/{doc_id}/download").content))
    assert int(prs.slide_width) == 9144000 and len(prs.slide_layouts) == 11
