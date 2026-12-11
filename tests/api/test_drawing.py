"""API tests for the drawing query endpoints (T107a) and dimension edits (T107b)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fixtures.generate import TITLE, make_dxf, make_pdf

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


def _op(name: str, /, **params: Any) -> dict[str, Any]:
    return {"op": name, "params": params}


def _edit(client: TestClient, doc_id: str, *ops: dict[str, Any]) -> None:
    response = client.post(f"/docs/{doc_id}/edit", json={"operations": list(ops)})
    assert response.status_code == 200, response.text


def _get(client: TestClient, url: str, **params: Any) -> dict[str, Any]:
    response = client.get(url, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.fixture
def dxf_id(client: TestClient) -> str:
    return _upload(client, "plan.dxf", make_dxf())


# -- /entities --------------------------------------------------------------------------


def test_entities(client: TestClient, dxf_id: str) -> None:
    body = _get(client, f"/docs/{dxf_id}/entities")
    assert body["id"] == dxf_id
    assert body["format"] == "dxf"
    assert (body["space"], body["name"]) == ("layout", "Model")
    assert (body["total"], body["offset"], body["count"], body["truncated"]) == (3, 0, 3, False)
    line, circle, text = body["entities"]
    assert line["type"] == "LINE"
    assert line["layer"] == "牆"
    assert line["geometry"] == {"start": [0.0, 0.0, 0.0], "end": [100.0, 0.0, 0.0]}
    assert circle["geometry"]["radius"] == 25.0
    assert text["geometry"]["text"] == TITLE
    assert len({e["handle"] for e in body["entities"]}) == 3


def test_entities_filters_and_paging(client: TestClient, dxf_id: str) -> None:
    url = f"/docs/{dxf_id}/entities"
    walls = _get(client, url, layer="牆")
    assert [e["type"] for e in walls["entities"]] == ["LINE", "CIRCLE"]
    assert _get(client, url, type="text")["total"] == 1
    repeated = client.get(url, params=[("type", "circle"), ("type", "TEXT,line")])
    assert repeated.json()["total"] == 3
    page = _get(client, url, limit=2)
    assert (page["count"], page["truncated"]) == (2, True)
    rest = _get(client, url, offset=2, limit=2)
    assert (rest["count"], rest["truncated"]) == (1, False)
    assert page["entities"] + rest["entities"] == _get(client, url)["entities"]
    paper = _get(client, url, layout="Layout1")
    assert paper["name"] == "Layout1"


def test_entities_of_a_block(client: TestClient, dxf_id: str) -> None:
    _edit(
        client,
        dxf_id,
        _op("define_block", name="符號"),
        _op("add_circle", center=[0, 0], radius=1, block="符號"),
    )
    body = _get(client, f"/docs/{dxf_id}/entities", block="符號")
    assert (body["space"], body["name"], body["total"]) == ("block", "符號", 1)
    assert body["entities"][0]["layout"] == "符號"


def test_entities_errors(client: TestClient, dxf_id: str) -> None:
    url = f"/docs/{dxf_id}/entities"
    cases: list[tuple[dict[str, Any], int, str]] = [
        ({"layout": "Nope"}, 404, "item_not_found"),
        ({"block": "Nope"}, 404, "item_not_found"),
        ({"layout": "Model", "block": "X"}, 400, "bad_request"),
        ({"type": "LINE;DROP"}, 400, "bad_request"),
        ({"limit": 0}, 422, "validation_error"),
        ({"limit": 1001}, 422, "validation_error"),
        ({"offset": -1}, 422, "validation_error"),
        ({"layer": ""}, 422, "validation_error"),
    ]
    for params, status, code in cases:
        response = client.get(url, params=params)
        assert response.status_code == status, (params, response.text)
        assert _code(response) == code
    too_many = client.get(url, params=[("type", f"T{i}") for i in range(33)])
    assert too_many.status_code == 422
    assert client.get(f"/docs/{MISSING}/entities").status_code == 404


def test_single_entity(client: TestClient, dxf_id: str) -> None:
    listed = _get(client, f"/docs/{dxf_id}/entities")["entities"]
    for item in listed:
        assert _get(client, f"/docs/{dxf_id}/entities/{item['handle']}") == item
    missing = client.get(f"/docs/{dxf_id}/entities/FFFFF")
    assert (missing.status_code, _code(missing)) == (404, "item_not_found")
    invalid = client.get(f"/docs/{dxf_id}/entities/xyz")
    assert (invalid.status_code, _code(invalid)) == (400, "bad_request")
    too_long = client.get(f"/docs/{dxf_id}/entities/{'A' * 17}")
    assert too_long.status_code == 400


# -- /layers and /blocks ------------------------------------------------------------


def test_layers(client: TestClient, dxf_id: str) -> None:
    body = _get(client, f"/docs/{dxf_id}/layers")
    assert body["current"] == "0"
    assert body["count"] == len(body["layers"])
    by_name = {layer["name"]: layer for layer in body["layers"]}
    assert by_name["牆"]["entity_count"] == 2
    assert by_name["標註"]["entity_count"] == 1
    assert by_name["牆"]["color"] == 1
    assert by_name["0"]["entity_count"] == 0


def test_blocks(client: TestClient, dxf_id: str) -> None:
    assert _get(client, f"/docs/{dxf_id}/blocks") == {
        "id": dxf_id,
        "format": "dxf",
        "count": 0,
        "blocks": [],
    }
    _edit(
        client,
        dxf_id,
        _op("define_block", name="門", base_point=[1, 1]),
        _op("add_line", start=[0, 0], end=[1, 0], block="門"),
        _op("insert_block", name="門", insert=[10, 10]),
    )
    body = _get(client, f"/docs/{dxf_id}/blocks")
    assert body["count"] == 1
    door = body["blocks"][0]
    assert door["name"] == "門"
    assert door["base_point"] == [1.0, 1.0, 0.0]
    assert (door["entity_count"], door["references"]) == (1, 1)
    assert door["attdefs"] == []


def test_non_drawings_are_refused(client: TestClient) -> None:
    pdf_id = _upload(client, "a.pdf", make_pdf())
    for path in ("entities", "entities/1F", "layers", "blocks"):
        response = client.get(f"/docs/{pdf_id}/{path}")
        assert response.status_code == 400, path
        assert _code(response) == "operation_not_supported"


# -- round trip: query handles → edit → query --------------------------------------------


def test_query_edit_roundtrip(client: TestClient, dxf_id: str) -> None:
    url = f"/docs/{dxf_id}/entities"
    circle = _get(client, url, type="CIRCLE")["entities"][0]
    line = _get(client, url, type="LINE")["entities"][0]
    _edit(
        client,
        dxf_id,
        _op("modify_entity", handle=circle["handle"], radius=40, layer="標註"),
        _op("delete_entities", handles=[line["handle"]]),
        _op("set_layer", name="牆", locked=True, color="#112233"),
        _op("set_current_layer", name="標註"),
    )
    after = _get(client, f"{url}/{circle['handle']}")
    assert after["geometry"]["radius"] == 40.0
    assert after["layer"] == "標註"
    gone = client.get(f"{url}/{line['handle']}")
    assert gone.status_code == 404
    assert _get(client, url)["total"] == 2
    layers = _get(client, f"/docs/{dxf_id}/layers")
    assert layers["current"] == "標註"
    wall = next(x for x in layers["layers"] if x["name"] == "牆")
    assert (wall["entity_count"], wall["locked"], wall["true_color"]) == (0, True, "#112233")

    undo = client.post(f"/docs/{dxf_id}/undo")
    assert undo.status_code == 200
    assert _get(client, f"{url}/{line['handle']}") == line
    assert _get(client, f"{url}/{circle['handle']}") == circle


def test_dimension_edit_query_roundtrip(client: TestClient, dxf_id: str) -> None:
    url = f"/docs/{dxf_id}/entities"
    circle = _get(client, url, type="CIRCLE")["entities"][0]
    _edit(
        client,
        dxf_id,
        _op("add_linear_dimension", p1=[0, 0], p2=[100, 0], distance=10, layer="標註"),
        _op("add_diameter_dimension", entity=circle["handle"], angle=45),
    )
    dims = _get(client, url, type="DIMENSION")
    assert dims["total"] == 2
    linear, diameter = dims["entities"]
    assert linear["layer"] == "標註"
    assert (linear["geometry"]["kind"], linear["geometry"]["measurement"]) == ("linear", 100.0)
    assert diameter["geometry"]["kind"] == "diameter"
    assert diameter["geometry"]["measurement"] == pytest.approx(50.0)

    handle = linear["handle"]
    _edit(
        client,
        dxf_id,
        _op("set_dimension_text", handle=handle, text="<> mm"),
        _op("move_entities", handles=[handle], dx=5),
        _op("update_dimensions", handles=[handle]),
    )
    one = _get(client, f"{url}/{handle}")
    assert one["geometry"]["override"] == "<> mm"
    assert one["geometry"]["text"] == "100 mm"
    assert one["geometry"]["points"]["p1"] == [5.0, 0.0, 0.0]

    _edit(client, dxf_id, _op("delete_dimensions", handles=[handle, diameter["handle"]]))
    assert _get(client, url, type="DIMENSION")["total"] == 0
    assert client.get(f"{url}/{handle}").status_code == 404

    bad = client.post(
        f"/docs/{dxf_id}/edit",
        json={"operations": [_op("set_dimension_text", handle=circle["handle"], text="x")]},
    )
    assert bad.status_code == 400
    assert _code(bad) == "invalid_operation"

    assert client.post(f"/docs/{dxf_id}/undo").status_code == 200
    assert _get(client, f"{url}/{handle}") == one
    assert client.post(f"/docs/{dxf_id}/undo").status_code == 200
    restored = _get(client, f"{url}/{handle}")
    assert restored["geometry"]["override"] is None
    assert restored["geometry"]["points"]["p1"] == [0.0, 0.0, 0.0]


def test_openapi_lists_drawing_endpoints(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    for path in (
        "/docs/{doc_id}/entities",
        "/docs/{doc_id}/entities/{handle}",
        "/docs/{doc_id}/layers",
        "/docs/{doc_id}/blocks",
    ):
        assert "get" in spec["paths"][path], path
        assert spec["paths"][path]["get"]["tags"] == ["drawing"]
