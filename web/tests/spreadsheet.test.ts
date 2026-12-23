import { afterEach, describe, expect, it, vi } from "vitest";
import { mountApp, type MountedApp } from "../src/app";
import { ApiKeyStore } from "../src/config";
import { parseCellName, parseRange, rangeOf } from "../src/spreadsheet-model";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

type Value = string | number | boolean | null;

interface FakeSheet {
  name: string;
  state?: string;
  cells: Map<string, Value>;
}

/** A fake API holding sheets of cells and a version history like the real server. */
class FakeServer {
  format: string;
  sheets: FakeSheet[];
  undoStack: { sheets: FakeSheet[]; ops: string[] }[] = [];
  redoStack: { sheets: FakeSheet[]; ops: string[] }[] = [];
  version = 0;
  edits: { op: string; params: Record<string, unknown> }[][] = [];
  cellQueries: string[] = [];
  failEdit: Response | null = null;
  failSheets = false;
  failCells = false;
  gate: Promise<void> | null = null;

  constructor(format: string, sheets: FakeSheet[]) {
    this.format = format;
    this.sheets = sheets;
  }

  private snapshot(): FakeSheet[] {
    return this.sheets.map((s) => ({ ...s, cells: new Map(s.cells) }));
  }

  private result(ops: string[]): Response {
    return json({
      id: "x1",
      version: this.version,
      size: 1,
      operations: ops,
      can_undo: this.undoStack.length > 0,
      can_redo: this.redoStack.length > 0,
      download_url: "/docs/x1/download",
    });
  }

  private evaluate(sheet: FakeSheet, value: Value): Value {
    if (typeof value === "string" && value.startsWith("=")) {
      // Tiny formula support: =A1+B1 style sums of references.
      return value
        .slice(1)
        .split("+")
        .reduce<number>((sum, ref) => sum + Number(sheet.cells.get(ref.trim()) ?? 0), 0);
    }
    return value;
  }

  private apply(op: { op: string; params: Record<string, unknown> }): void {
    const sheet = this.sheets[op.params.sheet as number]!;
    if (op.op === "set_cell") {
      const value = op.params.value as Value;
      if (value === null) sheet.cells.delete(op.params.cell as string);
      else sheet.cells.set(op.params.cell as string, value);
    } else if (op.op === "clear_range") {
      const range = parseRange(op.params.range as string)!;
      for (const key of [...sheet.cells.keys()]) {
        const pos = parseCellName(key)!;
        if (pos.row >= range.top && pos.row <= range.bottom && pos.col >= range.left && pos.col <= range.right) {
          sheet.cells.delete(key);
        }
      }
    } else throw new Error(`unknown op ${op.op}`);
  }

  private extent(sheet: FakeSheet): { rows: number; columns: number } {
    let rows = 0;
    let columns = 0;
    for (const key of sheet.cells.keys()) {
      const pos = parseCellName(key)!;
      rows = Math.max(rows, pos.row);
      columns = Math.max(columns, pos.col);
    }
    return { rows, columns };
  }

  async handle(url: string, init?: RequestInit): Promise<Response> {
    const method = init?.method ?? "GET";
    if (url.endsWith("/health")) return json({ status: "ok", version: "0.1.0", auth_required: false });
    if (url.endsWith("/formats")) return json([]);
    if (/\/docs\/x1$/.test(url)) {
      return json({
        id: "x1",
        filename: `表.${this.format}`,
        format: this.format,
        mime: "application/octet-stream",
        size: 100,
        created: "2026-12-23T00:00:00Z",
        accessed: "2026-12-23T00:00:00Z",
        expires: "2026-12-23T01:00:00Z",
        macros_removed: [],
        macros: [],
        download_url: "/docs/x1/download",
      });
    }
    if (url.endsWith("/docs/x1/sheets")) {
      if (this.failSheets) return json({ error: { code: "external_tool_missing", message: "LibreOffice missing" } }, 501);
      return json({
        id: "x1",
        format: this.format,
        editable: this.format === "xlsx",
        count: this.sheets.length,
        sheets: this.sheets.map((s, index) => {
          const { rows, columns } = this.extent(s);
          return {
            index,
            name: s.name,
            state: s.state ?? "visible",
            dimensions: rows ? `A1:${String.fromCharCode(64 + columns)}${rows}` : null,
            rows,
            columns,
            column_widths: index === 0 ? { A: 20 } : {},
          };
        }),
      });
    }
    const cellsMatch = /\/docs\/x1\/cells\?(.*)$/.exec(url);
    if (cellsMatch) {
      const query = new URLSearchParams(cellsMatch[1]);
      this.cellQueries.push(`${query.get("sheet")}!${query.get("range")}`);
      if (this.failCells) return json({ error: { code: "bad_request", message: "broken cells" } }, 400);
      const sheet = this.sheets[Number(query.get("sheet"))]!;
      const range = rangeOf({
        anchor: parseCellName(query.get("range")!.split(":")[0]!)!,
        focus: parseCellName(query.get("range")!.split(":")[1]!)!,
      });
      const cells = [...sheet.cells.entries()]
        .map(([coordinate, raw]) => {
          const pos = parseCellName(coordinate)!;
          const formula = typeof raw === "string" && raw.startsWith("=") ? raw : null;
          const value = this.evaluate(sheet, raw);
          const type = formula ? "formula" : typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" : "string";
          return { coordinate, row: pos.row, column: pos.col, value, type, formula, bold: coordinate === "A1" };
        })
        .filter((c) => c.row >= range.top && c.row <= range.bottom && c.column >= range.left && c.column <= range.right);
      return json({ id: "x1", format: this.format, sheet: 0, name: sheet.name, range: query.get("range"), count: cells.length, cells });
    }
    if (url.endsWith("/docs/x1/history")) {
      const entry = (s: { ops: string[] }, i: number) => ({ version: i, operations: s.ops, time: "t", size: 1 });
      return json({
        id: "x1",
        version: this.version,
        can_undo: this.undoStack.length > 0,
        can_redo: this.redoStack.length > 0,
        undo: this.undoStack.map(entry),
        redo: this.redoStack.map(entry),
      });
    }
    if (url.endsWith("/docs/x1/edit") && method === "POST") {
      if (this.gate) await this.gate;
      const body = JSON.parse(String(init?.body)) as { operations: { op: string; params: Record<string, unknown> }[] };
      this.edits.push(body.operations);
      if (this.failEdit) return this.failEdit.clone();
      const before = this.snapshot();
      for (const op of body.operations) this.apply(op);
      const ops = body.operations.map((o) => o.op);
      this.undoStack.push({ sheets: before, ops });
      this.redoStack = [];
      this.version += 1;
      return this.result(ops);
    }
    if (url.endsWith("/docs/x1/undo")) {
      const step = this.undoStack.pop();
      if (!step) return json({ error: { code: "nothing_to_undo", message: "Nothing to undo" } }, 409);
      this.redoStack.push({ sheets: this.snapshot(), ops: step.ops });
      this.sheets = step.sheets;
      this.version -= 1;
      return this.result(step.ops);
    }
    if (url.endsWith("/docs/x1/redo")) {
      const step = this.redoStack.pop();
      if (!step) return json({ error: { code: "nothing_to_redo", message: "Nothing to redo" } }, 409);
      this.undoStack.push({ sheets: this.snapshot(), ops: step.ops });
      this.sheets = step.sheets;
      this.version += 1;
      return this.result(step.ops);
    }
    return json([]);
  }
}

let app: MountedApp | null = null;
let root: HTMLElement;
let server: FakeServer;

function defaultSheets(): FakeSheet[] {
  return [
    {
      name: "資料",
      cells: new Map<string, Value>([
        ["A1", "名稱"],
        ["B1", 3],
        ["B2", 4],
        ["B3", "=B1+B2"],
        ["C1", true],
      ]),
    },
    { name: "隱藏", state: "hidden", cells: new Map() },
    { name: "第二頁", cells: new Map<string, Value>([["A1", "second"]]) },
  ];
}

async function mount(format = "xlsx", sheets = defaultSheets(), configure?: (s: FakeServer) => void): Promise<void> {
  server = new FakeServer(format, sheets);
  configure?.(server);
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => server.handle(String(input), init));
  const hash = "#/docs/x1/spreadsheet";
  if (window.location.hash !== hash) {
    window.location.hash = hash;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  root = document.createElement("div");
  document.body.append(root);
  app = mountApp(root, { apiBase: "/api", keys: new ApiKeyStore(null), fetch: fetchMock as typeof fetch });
}

const tid = <T extends HTMLElement = HTMLElement>(id: string): T => {
  const el = root.querySelector<T>(`[data-testid="${id}"]`);
  if (!el) throw new Error(`missing ${id}`);
  return el;
};
const view = () => tid("spreadsheet");
const grid = () => tid("sheet-grid");
const td = (name: string): HTMLTableCellElement => {
  const pos = parseCellName(name)!;
  const el = root.querySelector<HTMLTableCellElement>(`td[data-row="${pos.row}"][data-col="${pos.col}"]`);
  if (!el) throw new Error(`cell ${name} not rendered`);
  return el;
};
const key = (target: HTMLElement, k: string, init: KeyboardEventInit = {}) =>
  target.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...init }));
const mouse = (target: HTMLElement, type: string, init: MouseEventInit = {}) =>
  target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, button: 0, ...init }));

async function ready(): Promise<void> {
  await vi.waitFor(() => expect(td("B3").textContent).toBe("7"));
}

async function idle(version: number): Promise<void> {
  await vi.waitFor(() => {
    expect(view().dataset.version).toBe(String(version));
    expect(view().getAttribute("aria-busy")).toBe("false");
  });
}

afterEach(() => {
  app?.destroy();
  app = null;
  root.remove();
});

describe("spreadsheet view", () => {
  it("routes spreadsheets to the grid with values, headers, tabs and the formula bar", async () => {
    await mount();
    await ready();
    expect(tid("workspace").dataset.view).toBe("spreadsheet");
    expect(td("A1").textContent).toBe("名稱");
    expect(td("A1").classList.contains("bold")).toBe(true);
    expect(td("B1").classList.contains("num")).toBe(true);
    expect(td("C1").textContent).toBe("TRUE");
    expect(td("B3").classList.contains("formula")).toBe(true);
    const heads = [...root.querySelectorAll("thead th")].map((th) => th.textContent);
    expect(heads.slice(0, 4)).toEqual(["", "A", "B", "C"]);
    expect(heads).toHaveLength(27);
    expect(root.querySelector("colgroup col:nth-child(2)")?.getAttribute("style")).toContain("145px");
    // Hidden sheets get no tab.
    expect([...tid("sheet-tabs").querySelectorAll("button")].map((b) => b.textContent)).toEqual(["資料", "第二頁"]);
    expect(tid("sheet-tab-0").getAttribute("aria-selected")).toBe("true");
    expect(tid<HTMLInputElement>("sheet-name-box").value).toBe("A1");
    expect(tid<HTMLInputElement>("sheet-formula").value).toBe("名稱");
    expect(tid("sheet-readonly").hidden).toBe(true);
    expect(tid("sheet-version").textContent).toBe("版本 0");
    expect(tid("sheet-status").textContent).toContain("A1:C3");
    expect(server.cellQueries).toEqual(["0!A1:Z100"]);
  });

  it("selects with clicks, shift-click, drag and the keyboard", async () => {
    await mount();
    await ready();
    mouse(td("B3"), "mousedown");
    expect(view().dataset.active).toBe("B3");
    expect(tid<HTMLInputElement>("sheet-formula").value).toBe("=B1+B2");
    mouse(td("C4"), "mousedown", { shiftKey: true });
    expect(view().dataset.selection).toBe("B3:C4");
    expect(td("C3").classList.contains("selected")).toBe(true);
    expect(tid("sheet-status").textContent).toContain("選取 B3:C4");
    window.dispatchEvent(new MouseEvent("mouseup"));

    mouse(td("A1"), "mousedown");
    mouse(td("B2"), "mouseover");
    expect(view().dataset.selection).toBe("A1:B2");
    window.dispatchEvent(new MouseEvent("mouseup"));
    mouse(td("C3"), "mouseover");
    expect(view().dataset.selection).toBe("A1:B2");

    key(grid(), "Escape");
    expect(view().dataset.selection).toBe("B2");
    key(grid(), "ArrowRight");
    key(grid(), "ArrowDown", { shiftKey: true });
    expect(view().dataset.selection).toBe("C2:C3");
    key(grid(), "ArrowLeft");
    key(grid(), "ArrowUp");
    expect(view().dataset.active).toBe("B2");
    key(grid(), "Tab");
    expect(view().dataset.active).toBe("C2");
    key(grid(), "Tab", { shiftKey: true });
    key(grid(), "Enter");
    expect(view().dataset.active).toBe("B3");
    key(grid(), "Home");
    expect(view().dataset.active).toBe("A3");
    key(grid(), "PageDown");
    expect(Number(parseCellName(view().dataset.active!)!.row)).toBeGreaterThan(10);
    key(grid(), "PageUp");
    key(grid(), "Home", { ctrlKey: true });
    expect(view().dataset.active).toBe("A1");
    key(grid(), "ArrowUp");
    expect(view().dataset.active).toBe("A1");
  });

  it("goes to a cell or range typed in the name box", async () => {
    await mount();
    await ready();
    const nameBox = tid<HTMLInputElement>("sheet-name-box");
    nameBox.value = "c2";
    key(nameBox, "Enter");
    expect(view().dataset.active).toBe("C2");
    nameBox.value = "A2:B5";
    key(nameBox, "Enter");
    expect(view().dataset.selection).toBe("A2:B5");
    nameBox.value = "not a cell";
    key(nameBox, "Enter");
    expect(tid("notice").textContent).toContain("無效的儲存格位址");
    expect(nameBox.value).toBe("A2:B5");
    nameBox.value = "x";
    key(nameBox, "Escape");
    expect(nameBox.value).toBe("A2:B5");
  });

  it("grows the grid and loads further row blocks when moving far down", async () => {
    await mount();
    await ready();
    const nameBox = tid<HTMLInputElement>("sheet-name-box");
    nameBox.value = "AD250";
    key(nameBox, "Enter");
    expect(view().dataset.active).toBe("AD250");
    await vi.waitFor(() => expect(td("AD250")).toBeTruthy());
    expect(root.querySelectorAll("thead th")).toHaveLength(34);
    await vi.waitFor(() => expect(server.cellQueries.some((q) => q.startsWith("0!A201:AG300"))).toBe(true));
  });

  it("edits a cell by typing and commits with Enter", async () => {
    await mount();
    await ready();
    mouse(td("B2"), "mousedown");
    key(grid(), "9");
    const editor = tid<HTMLInputElement>("sheet-editor");
    expect(view().dataset.editing).toBe("B2");
    expect(editor.value).toBe("9");
    expect(td("B2").contains(editor)).toBe(true);
    editor.value = "90";
    editor.dispatchEvent(new Event("input"));
    expect(tid<HTMLInputElement>("sheet-formula").value).toBe("90");
    key(editor, "Enter");
    expect(view().dataset.active).toBe("B3");
    await idle(1);
    expect(server.edits).toEqual([[{ op: "set_cell", params: { sheet: 0, cell: "B2", value: 90 } }]]);
    await vi.waitFor(() => expect(td("B3").textContent).toBe("93"));
    expect(td("B2").textContent).toBe("90");
    expect(tid("sheet-undo").title).toBe("復原：編輯儲存格");
  });

  it("edits with F2 / double-click, commits with Tab and arrows, and cancels with Escape", async () => {
    await mount();
    await ready();
    mouse(td("A1"), "mousedown");
    key(grid(), "F2");
    const editor = tid<HTMLInputElement>("sheet-editor");
    expect(editor.value).toBe("名稱");
    // In F2 mode arrows stay in the editor.
    key(editor, "ArrowLeft");
    expect(view().dataset.editing).toBe("A1");
    key(editor, "Escape");
    expect(view().dataset.editing).toBeUndefined();
    expect(td("A1").textContent).toBe("名稱");
    expect(server.edits).toHaveLength(0);

    mouse(td("C2"), "dblclick");
    expect(view().dataset.editing).toBe("C2");
    editor.value = "'007";
    key(editor, "Tab");
    expect(view().dataset.active).toBe("D2");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "C2", value: "007" } }]);

    // Typing mode: an arrow commits and moves.
    key(grid(), "x");
    key(tid("sheet-editor"), "ArrowRight");
    expect(view().dataset.active).toBe("E2");
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "D2", value: "x" } }]);

    // Unchanged text sends nothing.
    key(grid(), "ArrowLeft");
    key(grid(), "F2");
    key(tid("sheet-editor"), "Enter", { shiftKey: true });
    expect(view().dataset.active).toBe("D1");
    expect(server.edits).toHaveLength(2);
  });

  it("opens an empty editor when an IME starts composing", async () => {
    await mount();
    await ready();
    mouse(td("D4"), "mousedown");
    key(grid(), "Process");
    expect(view().dataset.editing).toBe("D4");
    const editor = tid<HTMLInputElement>("sheet-editor");
    expect(editor.value).toBe("");
    expect(document.activeElement).toBe(editor);
    // Keys during composition stay in the editor.
    key(editor, "Enter", { isComposing: true });
    expect(view().dataset.editing).toBe("D4");
    editor.value = "中文";
    key(editor, "Enter");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "D4", value: "中文" } }]);
  });

  it("commits an open editor when another cell is clicked", async () => {
    await mount();
    await ready();
    mouse(td("D5"), "mousedown");
    key(grid(), "5");
    mouse(td("A1"), "mousedown");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "D5", value: 5 } }]);
    expect(view().dataset.active).toBe("A1");
  });

  it("edits through the formula bar", async () => {
    await mount();
    await ready();
    mouse(td("D1"), "mousedown");
    const bar = tid<HTMLInputElement>("sheet-formula");
    bar.dispatchEvent(new Event("focus"));
    bar.value = "=B1+B2";
    bar.dispatchEvent(new Event("input"));
    key(bar, "Enter");
    expect(view().dataset.active).toBe("D2");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "D1", value: "=B1+B2" } }]);
    await vi.waitFor(() => expect(td("D1").textContent).toBe("7"));

    // Escape restores the bar; the editor and bar stay in step.
    mouse(td("D1"), "mousedown");
    bar.value = "junk";
    key(bar, "Escape");
    expect(bar.value).toBe("=B1+B2");
    key(grid(), "F2");
    bar.value = "=B1";
    bar.dispatchEvent(new Event("input"));
    expect(tid<HTMLInputElement>("sheet-editor").value).toBe("=B1");
    key(bar, "Tab");
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "D1", value: "=B1" } }]);
    expect(view().dataset.active).toBe("E1");
    bar.dispatchEvent(new Event("blur"));
    expect(bar.value).toBe("");
  });

  it("clears cells with Delete and undoes / redoes", async () => {
    await mount();
    await ready();
    mouse(td("B1"), "mousedown");
    mouse(td("B2"), "mousedown", { shiftKey: true });
    key(grid(), "Delete");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "clear_range", params: { sheet: 0, range: "B1:B2" } }]);
    await vi.waitFor(() => expect(td("B3").textContent).toBe("0"));
    expect(td("B1").textContent).toBe("");

    // An empty cell: nothing to clear.
    mouse(td("E9"), "mousedown");
    key(grid(), "Backspace");
    expect(server.edits).toHaveLength(1);

    mouse(td("C1"), "mousedown");
    key(grid(), "Delete");
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "C1", value: null } }]);

    tid("sheet-undo").click();
    await idle(1);
    await vi.waitFor(() => expect(td("C1").textContent).toBe("TRUE"));
    key(grid(), "z", { ctrlKey: true });
    await idle(0);
    await vi.waitFor(() => expect(td("B3").textContent).toBe("7"));
    expect((tid("sheet-undo") as HTMLButtonElement).disabled).toBe(true);
    key(grid(), "y", { ctrlKey: true });
    await idle(1);
    expect(tid("sheet-redo").title).toBe("重做：編輯儲存格");
    tid("sheet-redo").click();
    await idle(2);
    expect((tid("sheet-redo") as HTMLButtonElement).disabled).toBe(true);
    expect(tid("sheet-redo").title).toBe("沒有可重做的步驟");
  });

  it("switches sheets with the tabs", async () => {
    await mount();
    await ready();
    mouse(td("C3"), "mousedown");
    tid("sheet-tab-2").click();
    expect(view().dataset.sheet).toBe("2");
    expect(view().dataset.active).toBe("A1");
    await vi.waitFor(() => expect(td("A1").textContent).toBe("second"));
    expect(server.cellQueries).toContain("2!A1:Z100");
    expect(tid("sheet-tab-2").getAttribute("aria-selected")).toBe("true");
    // Edits go to the current sheet.
    key(grid(), "z");
    key(tid("sheet-editor"), "Enter");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_cell", params: { sheet: 2, cell: "A1", value: "z" } }]);
    expect(view().dataset.sheet).toBe("2");
    tid("sheet-tab-2").click();
    expect(view().dataset.sheet).toBe("2");
  });

  it("shows other spreadsheet formats read-only", async () => {
    await mount("csv", [{ name: "Sheet1", cells: new Map<string, Value>([["A1", "h"], ["B3", 7]]) }]);
    await vi.waitFor(() => expect(td("B3").textContent).toBe("7"));
    expect(tid("sheet-readonly").hidden).toBe(false);
    expect(view().dataset.editable).toBe("false");
    expect(tid<HTMLInputElement>("sheet-formula").readOnly).toBe(true);
    expect((tid("sheet-undo") as HTMLButtonElement).disabled).toBe(true);
    expect(tid("sheet-version").textContent).toBe("");
    mouse(td("B3"), "mousedown");
    key(grid(), "5");
    key(grid(), "F2");
    key(grid(), "Delete");
    mouse(td("B3"), "dblclick");
    expect(view().dataset.editing).toBeUndefined();
    expect(server.edits).toHaveLength(0);
  });

  it("reports a failed edit and reloads the cells", async () => {
    await mount("xlsx", defaultSheets(), (s) => {
      s.failEdit = json({ error: { code: "invalid_operation", message: "bad value" } }, 400);
    });
    await ready();
    mouse(td("B1"), "mousedown");
    key(grid(), "8");
    key(tid("sheet-editor"), "Enter");
    await vi.waitFor(() => expect(tid("notice").textContent).toContain("bad value"));
    await vi.waitFor(() => expect(td("B1").textContent).toBe("3"));
    expect(view().getAttribute("aria-busy")).toBe("false");
  });

  it("ignores input while an edit is in flight", async () => {
    let release = () => {};
    await mount("xlsx", defaultSheets(), (s) => {
      s.gate = new Promise((resolve) => {
        release = resolve;
      });
    });
    await ready();
    mouse(td("B1"), "mousedown");
    key(grid(), "1");
    key(tid("sheet-editor"), "Enter");
    await vi.waitFor(() => expect(view().getAttribute("aria-busy")).toBe("true"));
    key(grid(), "2");
    expect(view().dataset.editing).toBeUndefined();
    key(grid(), "Delete");
    tid("sheet-tab-2").click();
    expect(view().dataset.sheet).toBe("0");
    release();
    await idle(1);
    expect(server.edits).toHaveLength(1);
  });

  it("reports sheets that cannot be loaded", async () => {
    await mount("xls", defaultSheets(), (s) => {
      s.failSheets = true;
    });
    await vi.waitFor(() => expect(tid("sheet-message").textContent).toContain("LibreOffice missing"));
    expect(tid("sheet-message").classList.contains("error")).toBe(true);
  });

  it("reports cells that cannot be loaded", async () => {
    await mount("xlsx", defaultSheets(), (s) => {
      s.failCells = true;
    });
    await vi.waitFor(() => expect(tid("sheet-message").textContent).toContain("broken cells"));
    expect(tid("sheet-message").hidden).toBe(false);
  });

  it("handles a workbook without sheets", async () => {
    await mount("ods", []);
    await vi.waitFor(() => expect(tid("sheet-message").textContent).toBe("此試算表沒有工作表。"));
  });

  it("re-renders rows on scroll", async () => {
    await mount();
    await ready();
    const scroller = grid();
    scroller.scrollTop = 24 * 60;
    scroller.dispatchEvent(new Event("scroll"));
    await vi.waitFor(() => expect(root.querySelector('tr[data-row="70"]')).not.toBeNull());
    expect(root.querySelector('tr[data-row="1"]')).toBeNull();
    expect(root.querySelector("tr.spacer")).not.toBeNull();
  });
});
