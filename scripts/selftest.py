"""End-to-end self-test of AnyDocument: exercises the real API server and the CLI.

Starts ``anydoc serve`` on a free port with temporary storage, then for every
generated sample (``tests/fixtures/generate.py``) uploads it and checks format
detection, info, parts, text, rendering, every available conversion and the
download; applies edits with undo/redo to PDF/DOCX/XLSX/PPTX/DXF; queries the
drawing endpoints; checks upload security; runs the main CLI commands; and runs
quality probes that catch visible defects unit tests tend to miss.

Every check has a stable id (e.g. ``convert.docx.pdf``, ``quality.dxf_cjk_text``).
Failing ids are printed at the end; the routine (CLAUDE.md) adds a ROADMAP item
for each failing id that the ROADMAP does not mention yet.

Usage::

    python scripts/selftest.py [--out build/selftest] [--markdown report.md] [--quick]

Exit status: 0 when every check passed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from tests.fixtures.generate import generate_all  # noqa: E402

IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF")

# Edits applied through POST /docs/{id}/edit, one batch per format.
EDITS: dict[str, list[dict[str, Any]]] = {
    "pdf": [
        {"op": "rotate_pages", "params": {"angle": 90, "pages": [0]}},
        {"op": "add_text_watermark", "params": {"text": "AnyDocument 範例", "opacity": 0.3}},
        {"op": "add_page_numbers", "params": {}},
    ],
    "docx": [
        {"op": "replace_text", "params": {"find": "測試文件", "replace": "自我測試文件"}},
        {"op": "add_heading", "params": {"text": "自我測試新增的標題", "level": 1}},
        {"op": "add_paragraph", "params": {"text": "這一段由編輯 API 加入。"}},
    ],
    "xlsx": [
        {"op": "set_cell", "params": {"cell": "E1", "value": "等第"}},
        {"op": "set_range", "params": {"top_left": "E2", "rows": [["A"], ["B"], ["C"]]}},
        {"op": "set_fill", "params": {"range": "A1:E1", "color": "FFD966"}},
        {"op": "add_chart", "params": {"kind": "bar", "data": "C1:C4", "categories": "A2:A4"}},
    ],
    "pptx": [
        {"op": "add_slide", "params": {"title": "自我測試投影片", "body": ["第一點", "第二點"]}},
        {"op": "set_background", "params": {"slide": 0, "color": "DCE8FF"}},
    ],
    "dxf": [
        {"op": "add_layer", "params": {"name": "自測圖層", "color": 3}},
        {"op": "add_circle", "params": {"center": [50, 50], "radius": 25, "layer": "自測圖層"}},
        {"op": "add_line", "params": {"start": [0, 0], "end": [100, 100], "layer": "自測圖層"}},
        {"op": "add_text", "params": {"text": "AnyDocument", "insert": [10, 90], "height": 5}},
        {
            "op": "add_radius_dimension",
            "params": {"center": [50, 50], "radius": 25, "angle": 45},
        },
    ],
}


@dataclass
class Check:
    """Result of one self-test check."""

    id: str
    area: str
    name: str
    ok: bool
    detail: str
    ms: int


class SelfTest:
    """Runs checks against a server and collects their results."""

    def __init__(self, client: httpx.Client, out: Path) -> None:
        self.client = client
        self.out = out
        self.results: list[Check] = []

    def check(self, check_id: str, area: str, name: str, fn: Callable[[], object]) -> object:
        """Run ``fn``; any exception fails the check. Returns fn's value or None."""
        start = time.perf_counter()
        try:
            value = fn()
            ok, detail = True, "" if value is None else str(value)
        except Exception as exc:  # noqa: BLE001 - every failure is a result
            value, ok, detail = None, False, f"{type(exc).__name__}: {exc}"
        ms = round((time.perf_counter() - start) * 1000)
        self.results.append(Check(check_id, area, name, ok, detail[:300], ms))
        print(f"{'PASS' if ok else 'FAIL'} {check_id}: {detail[:120]}", flush=True)
        return value if ok else None

    # -- helpers -----------------------------------------------------------------

    def get_json(self, path: str, **params: Any) -> Any:
        response = self.client.get(path, params=params)
        response.raise_for_status()
        return response.json()

    def upload(self, name: str, data: bytes) -> dict[str, Any]:
        response = self.client.post("/docs", files={"file": (name, data)})
        expect(response.status_code == 201, f"HTTP {response.status_code} {response.text[:150]}")
        result: dict[str, Any] = response.json()
        return result

    def render(self, doc_id: str, **params: Any) -> bytes:
        response = self.client.get(f"/docs/{doc_id}/render/0", params={"size": 600, **params})
        response.raise_for_status()
        return response.content


def expect(condition: bool, message: str) -> None:
    """Fail the current check with ``message`` unless ``condition`` holds."""
    if not condition:
        raise AssertionError(message)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@contextlib.contextmanager
def api_server(storage: Path) -> Iterator[str]:
    """Run ``anydoc serve`` in a subprocess and yield its base URL."""
    port = free_port()
    env = {**os.environ, "ANYDOC_RATE_LIMIT": "0", "ANYDOC_API_KEYS": ""}
    code = "from anydoc.cli import main; main()"
    args = [sys.executable, "-c", code, "serve", "--port", str(port)]
    proc = subprocess.Popen(
        [*args, "--storage-dir", str(storage)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(base + "/health", timeout=2).status_code == 200:
                    break
            if proc.poll() is not None:
                raise RuntimeError("anydoc serve exited during startup")
            time.sleep(0.3)
        else:
            raise RuntimeError("anydoc serve did not start within 60 s")
        yield base
    finally:
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)
        if proc.poll() is None:
            proc.kill()


# -- check groups ------------------------------------------------------------------


def check_service(t: SelfTest) -> None:
    t.check("api.health", "服務", "GET /health", lambda: t.get_json("/health")["status"])
    t.check("api.formats", "服務", "GET /formats", lambda: f"{len(t.get_json('/formats'))} 種格式")
    t.check(
        "api.openapi",
        "服務",
        "OpenAPI 文件",
        lambda: f"{len(t.get_json('/openapi.json')['paths'])} paths",
    )


def check_formats(t: SelfTest, samples: dict[str, Path], quick: bool) -> dict[str, str]:
    """Per-sample checks; returns sample key -> document id."""
    ids: dict[str, str] = {}
    for key, path in sorted(samples.items()):
        area = f"格式 {key}"
        doc = t.check(
            f"format.{key}.upload", area, "上傳", lambda p=path: t.upload(p.name, p.read_bytes())
        )
        if not isinstance(doc, dict):
            continue
        doc_id = str(doc["id"])
        ids[key] = doc_id
        base = f"/docs/{doc_id}"
        t.check(f"format.{key}.detect", area, "格式辨識", lambda d=doc: d["format"])
        t.check(
            f"format.{key}.info",
            area,
            "中繼資料 /info",
            lambda b=base: f"parts={t.get_json(b + '/info')['part_count']}",
        )
        t.check(
            f"format.{key}.parts",
            area,
            "結構 /parts",
            lambda b=base: f"{t.get_json(b + '/parts')['count']} parts",
        )

        def text(b: str = base) -> str:
            data = t.get_json(b + "/text")
            return f"{data['total']} chars: {data['text'][:30]!r}"

        t.check(f"format.{key}.text", area, "文字擷取 /text", text)

        def render(d: str = doc_id, k: str = key) -> str:
            listing = t.get_json(f"/docs/{d}/render")
            expect(listing["count"] >= 1, "no renderable units")
            content = t.render(d)
            expect(content.startswith(IMAGE_MAGIC), "not an image")
            (t.out / f"render_{k}.png").write_bytes(content)
            return f"{listing['count']} {listing['unit']}, {len(content)} bytes"

        t.check(f"format.{key}.render", area, "渲染預覽 /render", render)

        if not quick:
            targets = t.get_json(base + "/conversions").get("targets", [])
            for target in targets:
                if not target["available"]:
                    continue
                fmt = target["format"]

                def convert(b: str = base, f: str = fmt) -> str:
                    response = t.client.get(b + "/convert", params={"to": f})
                    expect(response.status_code == 200, f"HTTP {response.status_code}")
                    expect(len(response.content) > 0, "empty output")
                    return f"{len(response.content)} bytes"

                t.check(f"convert.{key}.{fmt}", area, f"轉換 → {fmt}", convert)

        def download(b: str = base, p: Path = path) -> str:
            expect(t.client.get(b + "/download").content == p.read_bytes(), "bytes differ")
            return "identical"

        t.check(f"format.{key}.download", area, "下載原檔", download)
    return ids


def check_edits(t: SelfTest, ids: dict[str, str]) -> None:
    for fmt, ops in EDITS.items():
        if fmt not in ids:
            continue
        base = f"/docs/{ids[fmt]}"
        area = f"編輯 {fmt}"
        t.check(
            f"edit.{fmt}.operations",
            area,
            "可用操作清單",
            lambda b=base: f"{t.get_json(b + '/operations')['count']} operations",
        )
        before = t.client.get(base + "/download").content

        def apply(b: str = base, o: list[dict[str, Any]] = ops) -> str:
            response = t.client.post(b + "/edit", json={"operations": o})
            expect(response.status_code == 200, f"HTTP {response.status_code} {response.text}")
            return ", ".join(op["op"] for op in o)

        if t.check(f"edit.{fmt}.apply", area, "套用編輯（批次）", apply) is None:
            continue
        after = t.client.get(base + "/download").content
        t.check(
            f"edit.{fmt}.changed",
            area,
            "檔案已改變",
            lambda a=after, b0=before: expect(a != b0, "unchanged"),
        )

        def rerender(f: str = fmt) -> str:
            content = t.render(ids[f])
            (t.out / f"edited_{f}.png").write_bytes(content)
            return f"{len(content)} bytes"

        t.check(f"edit.{fmt}.render", area, "編輯結果可重新渲染", rerender)

        def undo(b: str = base, b0: bytes = before) -> str:
            t.client.post(b + "/undo").raise_for_status()
            expect(t.client.get(b + "/download").content == b0, "not restored")
            return "restored"

        def redo(b: str = base, a: bytes = after) -> str:
            t.client.post(b + "/redo").raise_for_status()
            expect(t.client.get(b + "/download").content == a, "not reapplied")
            return "reapplied"

        t.check(f"edit.{fmt}.undo", area, "復原 undo", undo)
        t.check(f"edit.{fmt}.redo", area, "重做 redo", redo)

        def invalid(b: str = base) -> str:
            bad = {"operations": [{"op": "no_such_op", "params": {}}]}
            status = t.client.post(b + "/edit", json=bad).status_code
            expect(status in (400, 422), f"HTTP {status}")
            return str(status)

        t.check(f"edit.{fmt}.invalid", area, "無效操作被拒", invalid)


def check_drawing(t: SelfTest, ids: dict[str, str]) -> None:
    if "dxf" not in ids:
        return
    base = f"/docs/{ids['dxf']}"
    t.check(
        "cad.entities",
        "CAD 查詢",
        "/entities",
        lambda: f"{t.get_json(base + '/entities')['total']} entities",
    )
    t.check(
        "cad.layers", "CAD 查詢", "/layers", lambda: len(t.get_json(base + "/layers")["layers"])
    )
    t.check(
        "cad.blocks", "CAD 查詢", "/blocks", lambda: len(t.get_json(base + "/blocks")["blocks"])
    )
    t.check(
        "cad.svg",
        "CAD 查詢",
        "SVG 渲染",
        lambda: expect(b"<svg" in t.render(ids["dxf"], format="svg")[:500], "no <svg>"),
    )


def styled_blank_cell(t: Any, doc_id: str) -> str:
    """Fill an empty cell, expect `/cells?styles=true` to report it, and undo."""
    operation = {"op": "set_fill", "params": {"range": "Y99", "color": "00FF00"}}
    t.client.post(f"/docs/{doc_id}/edit", json={"operations": [operation]}).raise_for_status()
    try:
        cells = t.get_json(f"/docs/{doc_id}/cells", range="Y99", styles="true")["cells"]
    finally:
        t.client.post(f"/docs/{doc_id}/undo").raise_for_status()
    found = [(c["type"], c["fill_color"]) for c in cells]
    expect(found == [("blank", "FF00FF00")], f"unexpected cells: {found}")
    return "blank cell with fill"


def linked_workbook() -> bytes:
    """A workbook whose second sheet depends on the first directly and through a name."""
    from openpyxl import Workbook
    from openpyxl.workbook.defined_name import DefinedName

    wb = Workbook()
    ws: Any = wb.active
    ws.title = "Data"
    for value in (1, 2, 4, 8):
        ws.append([value])
    wb.defined_names["Total"] = DefinedName("Total", attr_text="Data!$A$1:$A$4")
    calc = wb.create_sheet("Calc")
    calc["A1"], calc["A2"] = "=SUM(Data!A1:A4)", "=SUM(Total)"
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


def edit_keeps_results(t: Any, operations: list[dict[str, Any]], expected: list[Any]) -> str:
    """Apply structural edits to :func:`linked_workbook` and compare its results."""
    doc_id = t.upload("linked.xlsx", linked_workbook())["id"]
    try:
        body = {"operations": operations}
        t.client.post(f"/docs/{doc_id}/edit", json=body).raise_for_status()
        cells = t.get_json(f"/docs/{doc_id}/cells", sheet="Calc", range="A1:A2")["cells"]
    finally:
        t.client.delete(f"/docs/{doc_id}")
    found = [c["value"] for c in cells]
    expect(found == expected, f"results {found}, expected {expected}")
    return f"results {found}"


def copied_formats(t: Any) -> str:
    """Copy a bold merged cell and a percentage to the other sheet, as pasting does."""
    doc_id = t.upload("formats.xlsx", linked_workbook())["id"]
    operations = [
        ("set_font", {"sheet": "Data", "range": "A1", "bold": True}),
        ("set_number_format", {"sheet": "Data", "range": "A2", "format": "0%"}),
        ("merge_cells", {"sheet": "Data", "range": "A1:B1"}),
        ("copy_formats", {"sheet": "Data", "range": "A1:B2", "to": "D5", "to_sheet": "Calc"}),
        ("set_range", {"sheet": "Calc", "top_left": "D5", "rows": [["x", None], [0.5, None]]}),
    ]
    try:
        body = {"operations": [{"op": op, "params": params} for op, params in operations]}
        t.client.post(f"/docs/{doc_id}/edit", json=body).raise_for_status()
        sheets = t.get_json(f"/docs/{doc_id}/sheets")["sheets"]
        cells = t.get_json(f"/docs/{doc_id}/cells", sheet="Calc", range="D5:D6", styles="true")
    finally:
        t.client.delete(f"/docs/{doc_id}")
    merged = next(s["merged"] for s in sheets if s["name"] == "Calc")
    title, share = cells["cells"]
    found = merged, title["bold"], share["number_format"]
    expect(found == (["D5:E5"], True, "0%"), f"unexpected formatting {found}")
    return f"merged {merged}"


def layout_edits(t: Any) -> str:
    """Freeze twice, hide a tall row and every column from D on, and show them again."""
    doc_id = t.upload("layout.xlsx", linked_workbook())["id"]

    def layout(*operations: tuple[str, dict[str, Any]]) -> tuple[Any, ...]:
        body = {"operations": [{"op": op, "params": params} for op, params in operations]}
        t.client.post(f"/docs/{doc_id}/edit", json=body).raise_for_status()
        sheet = t.get_json(f"/docs/{doc_id}/sheets")["sheets"][0]
        return (
            sheet["freeze_panes"],
            sheet["row_heights"],
            sheet["hidden_rows"],
            len(sheet["hidden_columns"]),
        )

    try:
        hidden = layout(
            ("freeze_panes", {"cell": "B2"}),
            ("freeze_panes", {"cell": "C3"}),
            ("set_row_height", {"row": 4, "height": 30}),
            ("set_hidden", {"rows": [4, 4], "cols": ["D", "XFD"]}),
        )
        expect(hidden == ("C3", {"4": 30}, [4], 16_381), f"unexpected layout {hidden}")
        shown = layout(
            ("freeze_panes", {"cell": None}),
            ("set_hidden", {"rows": [1, 1000], "cols": ["A", "XFD"], "hidden": False}),
        )
        expect(shown == (None, {"4": 30}, [], 0), f"unexpected layout {shown}")
        data = t.client.get(f"/docs/{doc_id}/download").content
    finally:
        t.client.delete(f"/docs/{doc_id}")
    xml = zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()
    expect("pane=" not in xml, "selections name panes that no longer exist")
    return "freeze, hide and show"


def check_sheets(t: SelfTest, ids: dict[str, str]) -> None:
    for fmt in ("xlsx", "csv", "ods"):
        if fmt not in ids:
            continue
        base = f"/docs/{ids[fmt]}"
        t.check(
            f"sheet.{fmt}.sheets",
            "試算表查詢",
            f"{fmt} /sheets",
            lambda base=base: f"{len(t.get_json(base + '/sheets')['sheets'])} sheets",
        )
        t.check(
            f"sheet.{fmt}.cells",
            "試算表查詢",
            f"{fmt} /cells",
            lambda base=base: expect(
                t.get_json(base + "/cells?range=A1:Z100")["count"] > 0, "no cells"
            ),
        )
    if "xlsx" in ids:
        t.check(
            "sheet.xlsx.styled_blank",
            "試算表查詢",
            "xlsx /cells?styles=true 含有格式的空白儲存格",
            lambda: styled_blank_cell(t, ids["xlsx"]),
        )
    t.check(
        "sheet.xlsx.layout_edits",
        "試算表查詢",
        "xlsx 凍結窗格、列高與隱藏列欄",
        lambda: layout_edits(t),
    )
    shift = [
        {"op": "insert_rows", "params": {"sheet": "Data", "at": 2, "amount": 2}},
        {"op": "insert_cols", "params": {"sheet": "Data", "at": "A"}},
        {"op": "delete_rows", "params": {"sheet": "Data", "at": 1}},
    ]
    t.check(
        "sheet.xlsx.shift_references",
        "試算表查詢",
        "xlsx 插入/刪除列欄後公式與具名範圍的計算結果",
        lambda: edit_keeps_results(t, shift, [14, 14]),
    )
    rename = [{"op": "rename_sheet", "params": {"sheet": "Data", "title": "New Data"}}]
    t.check(
        "sheet.xlsx.rename_references",
        "試算表查詢",
        "xlsx 工作表改名後公式與具名範圍的計算結果",
        lambda: edit_keeps_results(t, rename, [15, 15]),
    )
    # Clearing a merged range leaves its dependants at the sum of the other cells.
    merged = [
        {"op": "merge_cells", "params": {"sheet": "Data", "range": "A1:B2"}},
        {"op": "clear_range", "params": {"sheet": "Data", "range": "A1:B2"}},
    ]
    t.check(
        "sheet.xlsx.clear_merged",
        "試算表查詢",
        "xlsx 合併範圍可清除內容",
        lambda: edit_keeps_results(t, merged, [12, 12]),
    )
    # Calc!A1 sums Data!A1:A4; its copy one row down must sum Data!A2:A5 instead.
    paste = [
        {
            "op": "set_range",
            "params": {
                "sheet": "Calc",
                "top_left": "A2",
                "rows": [["=SUM(Data!A1:A4)"]],
                "source": "A1",
            },
        }
    ]
    t.check(
        "sheet.xlsx.paste_formulas",
        "試算表查詢",
        "xlsx 貼上的公式隨位置調整相對參照",
        lambda: edit_keeps_results(t, paste, [15, 14]),
    )
    t.check(
        "sheet.xlsx.copy_formats",
        "試算表查詢",
        "xlsx 貼上時帶入字型、數值格式與合併儲存格",
        lambda: copied_formats(t),
    )
    # Data!A1:A4 moves to the other sheet with the formulas that sum it.
    move = [
        {
            "op": "move_range",
            "params": {"sheet": "Data", "range": "A1:A4", "top_left": "C5", "to_sheet": "Calc"},
        },
        {"op": "set_cell", "params": {"sheet": "Calc", "cell": "C5", "value": 2}},
    ]
    t.check(
        "sheet.xlsx.move_references",
        "試算表查詢",
        "xlsx 剪下並移動到其他工作表後公式與具名範圍跟著移動",
        lambda: edit_keeps_results(t, move, [16, 16]),
    )
    # A new sheet that reuses a deleted sheet's name must not revive the old references.
    delete = [
        {"op": "delete_sheet", "params": {"sheet": "Data"}},
        {"op": "add_sheet", "params": {"title": "Data"}},
        {"op": "set_cell", "params": {"sheet": "Data", "cell": "A1", "value": 9}},
    ]
    t.check(
        "sheet.xlsx.delete_references",
        "試算表查詢",
        "xlsx 刪除工作表後公式與具名範圍變成 #REF!",
        lambda: edit_keeps_results(t, delete, ["#REF!", "#REF!"]),
    )


def check_multipart(t: SelfTest, ids: dict[str, str]) -> None:
    if "pdf" not in ids:
        return

    def pages() -> str:
        response = t.client.get(f"/docs/{ids['pdf']}/convert", params={"to": "png", "pages": "all"})
        response.raise_for_status()
        return str(zipfile.ZipFile(io.BytesIO(response.content)).namelist())

    t.check("convert.multipart.pdf_png_zip", "多部件轉換", "PDF 每頁 → PNG ZIP", pages)


def check_security(t: SelfTest) -> None:
    def status_of(name: str, data: bytes) -> int:
        return t.client.post("/docs", files={"file": (name, data)}).status_code

    t.check(
        "security.empty",
        "安全",
        "空檔案被拒",
        lambda: expect(status_of("e.txt", b"") == 415, "accepted"),
    )
    t.check(
        "security.mismatch",
        "安全",
        "副檔名與內容不符被拒",
        lambda: expect(status_of("fake.pdf", b"PK\x03\x04junk") in (415, 400), "accepted"),
    )

    def bomb() -> str:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml", b"0" * 300_000_000)
        response = t.client.post("/docs", files={"file": ("bomb.docx", buf.getvalue())})
        expect(response.status_code == 413, f"HTTP {response.status_code}")
        return str(response.json()["error"]["code"])

    t.check("security.zip_bomb", "安全", "ZIP bomb 被拒", bomb)
    t.check(
        "security.not_found",
        "安全",
        "不存在的文件 404",
        lambda: expect(t.client.get("/docs/doesnotexist").status_code == 404, "not 404"),
    )


def check_quality(t: SelfTest) -> None:
    """Probes for visible defects (e.g. missing glyphs) that functional checks miss."""

    def dxf_with_text(text: str) -> bytes:
        import ezdxf

        doc = ezdxf.new("R2018")
        doc.modelspace().add_text(text, dxfattribs={"height": 10}).set_placement((0, 0))
        doc.modelspace().add_line((0, -5), (60, -5))
        stream = io.StringIO()
        doc.write(stream)
        return stream.getvalue().encode("utf-8")

    def cjk_text() -> str:
        # Different Chinese strings must render differently; identical images mean
        # every glyph came out as the same "tofu" box.
        images = []
        for text in ("測試文件", "圖面說明"):
            doc = t.upload(f"{text}.dxf", dxf_with_text(text))
            images.append(t.render(str(doc["id"]), size=400))
        expect(images[0] != images[1], "different CJK texts render identically (tofu boxes)")
        return "glyphs differ"

    t.check("quality.dxf_cjk_text", "品質", "DXF 中文文字渲染出字形", cjk_text)


def check_concurrency(t: SelfTest) -> None:
    """Parallel renders, as a browser issues them, must not fail or crash the server.

    Runs against its own server instance so a crash cannot affect other checks.
    """
    import concurrent.futures

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4)
    for page in range(4):
        for line in range(40):
            pdf.drawString(
                40, 800 - line * 19, f"Page {page + 1} line {line + 1} AnyDocument parallel render"
            )
        pdf.showPage()
    pdf.save()

    def parallel_render() -> str:
        with (
            tempfile.TemporaryDirectory(prefix="anydoc-selftest-conc-") as storage,
            api_server(Path(storage)) as base,
            httpx.Client(base_url=base, timeout=60) as client,
        ):
            response = client.post("/docs", files={"file": ("pages.pdf", buf.getvalue())})
            expect(response.status_code == 201, f"upload HTTP {response.status_code}")
            doc_id = response.json()["id"]
            requests = [(page, size) for _ in range(4) for page in range(4) for size in (160, 1024)]

            def render(item: tuple[int, int]) -> int:
                try:
                    reply = client.get(f"/docs/{doc_id}/render/{item[0]}", params={"size": item[1]})
                except httpx.HTTPError:
                    return 0
                return reply.status_code

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                codes = list(pool.map(render, requests))
            failed = [code for code in codes if code != 200]
            try:
                alive = client.get("/health").status_code == 200
            except httpx.HTTPError:
                alive = False
            expect(alive, f"server died during parallel renders ({len(failed)} failed)")
            expect(not failed, f"{len(failed)}/{len(codes)} parallel renders failed: {failed[:5]}")
            return f"{len(codes)} parallel renders OK"

    t.check("quality.concurrent_render", "品質", "並行渲染不失敗、不使伺服器崩潰", parallel_render)


def check_cli(t: SelfTest, samples: dict[str, Path]) -> None:
    work = t.out / "cli"
    work.mkdir(exist_ok=True)

    def cli(*args: object) -> str:
        code = "from anydoc.cli import main; main()"
        result = subprocess.run(
            [sys.executable, "-c", code, *map(str, args)],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        expect(result.returncode == 0, result.stderr[-200:])
        return (result.stdout.strip().splitlines() or ["ok"])[0][:100]

    commands: list[tuple[str, tuple[object, ...]]] = [
        ("formats", ("formats",)),
        ("detect", ("detect", samples["docx"])),
        ("info", ("info", samples["pdf"])),
        ("text", ("text", samples["docx"])),
        ("convert_docx_pdf", ("convert", samples["docx"], work / "out.pdf")),
        ("convert_xlsx_csv", ("convert", samples["xlsx"], work / "out.csv")),
        ("convert_docx_md", ("convert", samples["docx"], work / "out.md")),
        ("thumbnail", ("thumbnail", samples["pptx"], work / "thumb.png")),
        ("csv_stats", ("csv", "stats", samples["csv"])),
    ]
    for name, args in commands:
        t.check(
            f"cli.{name}", "CLI", "anydoc " + " ".join(map(str, args[:2])), lambda a=args: cli(*a)
        )


# -- output ------------------------------------------------------------------------


def markdown(results: list[Check]) -> str:
    passed = sum(r.ok for r in results)
    lines = [
        "# AnyDocument 自我測試結果",
        "",
        f"- 執行時間：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 結果：**{passed} / {len(results)} 通過**",
        "",
    ]
    failed = [r for r in results if not r.ok]
    if failed:
        lines += ["## 失敗項目", "", "| ID | 項目 | 細節 |", "|---|---|---|"]
        lines += [f"| `{r.id}` | {r.area}：{r.name} | {r.detail[:150]} |" for r in failed]
        lines.append("")
    areas: dict[str, list[Check]] = {}
    for r in results:
        areas.setdefault(r.area.split()[0], []).append(r)
    lines += ["## 各類別", "", "| 類別 | 通過 |", "|---|---|"]
    lines += [f"| {a} | {sum(r.ok for r in rs)} / {len(rs)} |" for a, rs in areas.items()]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "selftest")
    parser.add_argument("--markdown", type=Path, help="also write a Markdown summary here")
    parser.add_argument("--quick", action="store_true", help="skip the conversion matrix")
    args = parser.parse_args()
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    samples = generate_all(out / "samples")  # not shared with a pytest run
    with tempfile.TemporaryDirectory(prefix="anydoc-selftest-") as storage:
        with api_server(Path(storage)) as base, httpx.Client(base_url=base, timeout=300) as client:
            t = SelfTest(client, out)
            check_service(t)
            ids = check_formats(t, samples, args.quick)
            check_edits(t, ids)
            check_drawing(t, ids)
            check_sheets(t, ids)
            check_multipart(t, ids)
            check_security(t)
            check_quality(t)
        check_concurrency(t)
        check_cli(t, samples)

    results = t.results
    (out / "results.json").write_text(
        json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=1), encoding="utf-8"
    )
    report = markdown(results)
    (out / "summary.md").write_text(report, encoding="utf-8")
    if args.markdown:
        args.markdown.write_text(report, encoding="utf-8")
    failed = [r.id for r in results if not r.ok]
    print(f"\nSELFTEST {len(results) - len(failed)}/{len(results)} passed")
    for check_id in failed:
        print(f"FAILED_ID {check_id}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
