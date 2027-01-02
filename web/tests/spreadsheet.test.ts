import { afterEach, describe, expect, it, vi } from "vitest";
import { mountApp, type MountedApp } from "../src/app";
import { ApiKeyStore } from "../src/config";
import { cellName, columnIndex, columnLetter, inRange, intersects, parseCellName, parseRange, parseSelection, rangeName, rangeOf } from "../src/spreadsheet-model";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

type Value = string | number | boolean | null;

interface FakeSheet {
  name: string;
  state?: string;
  cells: Map<string, Value>;
  /** Formatting by cell name. */
  styles?: Map<string, Record<string, unknown>>;
  widths?: Record<string, number>;
  merged?: string[];
  heights?: Record<number, number>;
  hiddenRows?: number[];
  hiddenColumns?: string[];
  freeze?: string | null;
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
    return this.sheets.map((s) => ({ ...s, cells: new Map(s.cells), styles: new Map(s.styles), widths: { ...s.widths }, heights: { ...s.heights }, merged: [...(s.merged ?? [])] }));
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
    if (op.op === "add_sheet") {
      this.sheets.splice(op.params.index as number, 0, { name: op.params.title as string, cells: new Map() });
      return;
    }
    const named = op.params.sheet as number | string;
    const at = typeof named === "string" ? this.sheets.findIndex((s) => s.name === named) : named;
    const sheet = this.sheets[at]!;
    const style = (values: Record<string, unknown>) => {
      const used = this.extent(sheet);
      const { top, left, bottom, right } = rangeOf(parseSelection(op.params.range as string)!);
      sheet.styles ??= new Map();
      for (let row = top; row <= Math.min(bottom, Math.max(used.rows, 20)); row++) {
        for (let col = left; col <= Math.min(right, Math.max(used.columns, 20)); col++) {
          const name = cellName({ row, col });
          sheet.styles.set(name, { ...sheet.styles.get(name), ...values });
        }
      }
    };
    if (op.op === "rename_sheet") sheet.name = op.params.title as string;
    else if (op.op === "delete_sheet") this.sheets.splice(at, 1);
    else if (op.op === "copy_sheet") {
      this.sheets.splice(at + 1, 0, { ...sheet, name: op.params.title as string, cells: new Map(sheet.cells) });
    } else if (op.op === "move_sheet") this.sheets.splice(op.params.index as number, 0, ...this.sheets.splice(at, 1));
    else if (op.op === "set_font") {
      const { bold, italic } = op.params;
      style({ ...(bold === undefined ? {} : { bold }), ...(italic === undefined ? {} : { italic }) });
    } else if (op.op === "set_fill") style({ fill_color: op.params.color === null ? null : `FF${String(op.params.color)}` });
    else if (op.op === "set_alignment") style({ horizontal: op.params.horizontal });
    else if (op.op === "set_number_format") style({ number_format: op.params.format });
    else if (op.op === "set_column_width") {
      sheet.widths = { ...sheet.widths, [op.params.column as string]: op.params.width as number };
    } else if (op.op === "set_row_height") {
      sheet.heights = { ...sheet.heights, [op.params.row as number]: op.params.height as number };
    } else if (op.op === "freeze_panes") sheet.freeze = op.params.cell as string | null;
    else if (op.op === "set_hidden") {
      const { rows, cols, hidden } = op.params as { rows?: number[]; cols?: string[]; hidden: boolean };
      const toggle = <T>(old: T[], from: number, to: number, name: (i: number) => T): T[] => {
        const span = Array.from({ length: to - from + 1 }, (_, i) => name(from + i));
        const rest = old.filter((x) => !span.includes(x));
        return hidden ? [...rest, ...span] : rest;
      };
      if (rows) sheet.hiddenRows = toggle(sheet.hiddenRows ?? [], rows[0]!, rows[1]!, (i) => i);
      if (cols) sheet.hiddenColumns = toggle(sheet.hiddenColumns ?? [], columnIndex(cols[0]!)!, columnIndex(cols[1]!)!, columnLetter);
    } else if (op.op === "set_cell") {
      const value = op.params.value as Value;
      if (value === null) sheet.cells.delete(op.params.cell as string);
      else sheet.cells.set(op.params.cell as string, value);
    } else if (op.op === "set_range") {
      const at = parseCellName(op.params.top_left as string)!;
      (op.params.rows as (Value | { value: string })[][]).forEach((row, r) =>
        row.forEach((item, c) => {
          const value = item !== null && typeof item === "object" ? item.value : item;
          const name = cellName({ row: at.row + r, col: at.col + c });
          if (value === null) sheet.cells.delete(name);
          else sheet.cells.set(name, value);
        }),
      );
    } else if (op.op === "copy_formats") {
      const from = parseRange(op.params.range as string)!;
      const to = parseRange(op.params.to as string)!;
      const target = this.sheets[op.params.to_sheet as number]!;
      const [height, width] = [from.bottom - from.top + 1, from.right - from.left + 1];
      const styles = new Map(sheet.styles);
      const merged = (sheet.merged ?? []).map((ref) => parseRange(ref)!).filter((m) => inRange(from, { row: m.top, col: m.left }));
      target.styles ??= new Map();
      target.merged = (target.merged ?? []).filter((ref) => !intersects(parseRange(ref)!, to));
      for (let row = to.top; row <= to.bottom; row++) {
        for (let col = to.left; col <= to.right; col++) {
          const [r, c] = [(row - to.top) % height, (col - to.left) % width];
          const style = styles.get(cellName({ row: from.top + r, col: from.left + c }));
          if (style) target.styles.set(cellName({ row, col }), style);
          else target.styles.delete(cellName({ row, col }));
          const merge = merged.find((m) => m.top === from.top + r && m.left === from.left + c);
          if (merge) target.merged.push(rangeName({ top: row, left: col, bottom: row + merge.bottom - merge.top, right: col + merge.right - merge.left }));
        }
      }
    } else if (op.op === "move_range") {
      // Cells only: the references are the business of the real server.
      const from = rangeOf(parseSelection(op.params.range as string)!);
      const to = parseCellName(op.params.top_left as string)!;
      const target = this.sheets[(op.params.to_sheet as number | undefined) ?? at]!;
      const moved: [string, Value][] = [];
      for (const [key, value] of [...sheet.cells]) {
        const pos = parseCellName(key)!;
        if (!inRange(from, pos)) continue;
        sheet.cells.delete(key);
        moved.push([cellName({ row: pos.row + to.row - from.top, col: pos.col + to.col - from.left }), value]);
      }
      for (const [key, value] of moved) target.cells.set(key, value);
    } else if (op.op === "clear_range") {
      const range = parseRange(op.params.range as string)!;
      for (const key of [...sheet.cells.keys()]) {
        const pos = parseCellName(key)!;
        if (pos.row >= range.top && pos.row <= range.bottom && pos.col >= range.left && pos.col <= range.right) {
          sheet.cells.delete(key);
        }
      }
    } else if (op.op === "merge_cells") {
      const range = parseRange(op.params.range as string)!;
      sheet.merged = [...(sheet.merged ?? []), op.params.range as string];
      for (const key of [...sheet.cells.keys()]) {
        const pos = parseCellName(key)!;
        if (inRange(range, pos) && (pos.row !== range.top || pos.col !== range.left)) sheet.cells.delete(key);
      }
    } else if (op.op === "unmerge_cells") {
      const range = parseRange(op.params.range as string)!;
      sheet.merged = (sheet.merged ?? []).filter((ref) => !intersects(parseRange(ref)!, range));
    } else if (/^(insert|delete)_(rows|cols)$/.test(op.op)) {
      const [action, axis] = op.op.split("_");
      const at = axis === "rows" ? (op.params.at as number) : columnIndex(op.params.at as string)!;
      const amount = op.params.amount as number;
      const moved = new Map<string, Value>();
      for (const [key, value] of sheet.cells) {
        const pos = parseCellName(key)!;
        const field = axis === "rows" ? "row" : "col";
        if (pos[field] >= at) {
          if (action === "delete" && pos[field] < at + amount) continue;
          pos[field] += action === "insert" ? amount : -amount;
        }
        moved.set(cellName(pos), value);
      }
      sheet.cells = moved;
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
            merged: s.merged ?? [],
            row_heights: s.heights ?? {},
            hidden_rows: s.hiddenRows ?? [],
            hidden_columns: s.hiddenColumns ?? [],
            freeze_panes: s.freeze ?? null,
            column_widths: { ...(index === 0 ? { A: 20 } : {}), ...s.widths },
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
      const names = new Set([...sheet.cells.keys(), ...(sheet.styles?.keys() ?? [])]);
      const cells = [...names]
        .map((coordinate) => {
          const raw = sheet.cells.get(coordinate) ?? null;
          const pos = parseCellName(coordinate)!;
          const formula = typeof raw === "string" && raw.startsWith("=") ? raw : null;
          const value = this.evaluate(sheet, raw);
          const type = formula ? "formula" : typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" : value === null ? "blank" : "string";
          return { coordinate, row: pos.row, column: pos.col, value, type, formula, bold: coordinate === "A1", ...sheet.styles?.get(coordinate) };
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
        redo: this.redoStack.map((s, i) => ({ ...entry(s, i), version: this.version + this.redoStack.length - i })),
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

const btn = (id: string) => tid<HTMLButtonElement>(id);
const tabNames = () => [...tid("sheet-tabs").querySelectorAll("button")].map((b) => b.textContent);
const head = (letter: string) => [...root.querySelectorAll<HTMLElement>("thead th")].find((th) => th.textContent === letter)!;
const rowHead = (row: number) => root.querySelector<HTMLElement>(`tr[data-row="${row}"] th.row-head`)!;
const up = () => window.dispatchEvent(new MouseEvent("mouseup"));

describe("editing while cells load", () => {
  it("keeps the open editor and its focus when a block of rows arrives", async () => {
    await mount();
    await ready();
    const nameBox = tid<HTMLInputElement>("sheet-name-box");
    nameBox.value = "C250";
    key(nameBox, "Enter");
    key(grid(), "F2");
    const editor = tid<HTMLInputElement>("sheet-editor");
    editor.value = "遠";
    let blurred = false;
    editor.addEventListener("blur", () => (blurred = true));
    const loaded = view().dataset.loaded;
    await vi.waitFor(() => expect(view().dataset.loaded).not.toBe(loaded));
    expect(blurred).toBe(false);
    expect(document.activeElement).toBe(editor);
    expect(view().dataset.editing).toBe("C250");
    expect(server.edits).toHaveLength(0);
  });
});

describe("sheet management", () => {
  it("adds, copies, moves and deletes sheets", async () => {
    await mount();
    await ready();
    btn("sheet-add").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "add_sheet", params: { title: "工作表1", index: 1 } }]);
    expect(tabNames()).toEqual(["資料", "工作表1", "第二頁"]);
    expect(view().dataset.sheet).toBe("1");

    // Undo removes the shown sheet: the nearest visible one before it is shown.
    btn("sheet-undo").click();
    await idle(0);
    expect(view().dataset.sheet).toBe("0");
    await vi.waitFor(() => expect(td("A1").textContent).toBe("名稱"));

    btn("sheet-menu-button").click();
    btn("sheet-menu-copy").click();
    await idle(1);
    expect(server.edits[1]).toEqual([{ op: "copy_sheet", params: { sheet: 0, title: "資料 (2)" } }]);
    expect(view().dataset.sheet).toBe("1");
    expect(tabNames()).toEqual(["資料", "資料 (2)", "第二頁"]);

    // Moving right steps over the hidden sheet at index 2 and follows the sheet.
    btn("sheet-menu-button").click();
    btn("sheet-menu-right").click();
    await idle(2);
    expect(server.edits[2]).toEqual([{ op: "move_sheet", params: { sheet: 1, index: 3 } }]);
    expect(tabNames()).toEqual(["資料", "第二頁", "資料 (2)"]);
    expect(view().dataset.sheet).toBe("3");
    btn("sheet-menu-button").click();
    expect(btn("sheet-menu-right").disabled).toBe(true);
    expect(btn("sheet-menu-left").disabled).toBe(false);
    btn("sheet-menu-delete").click();
    await idle(3);
    expect(server.edits[3]).toEqual([{ op: "delete_sheet", params: { sheet: 3 } }]);
    expect(tabNames()).toEqual(["資料", "第二頁"]);
    expect(view().dataset.sheet).toBe("2");
    expect(btn("sheet-undo").title).toBe("復原：刪除工作表");

    // Undoing the move elsewhere keeps showing the same sheet by name.
    btn("sheet-undo").click();
    await idle(2);
    tid("sheet-tab-3").click();
    btn("sheet-undo").click();
    await idle(1);
    expect(view().dataset.sheet).toBe("1");
    expect(tid("sheet-tab-1").textContent).toBe("資料 (2)");
  });

  it("keeps the last visible sheet", async () => {
    await mount("xlsx", defaultSheets().slice(0, 2));
    await ready();
    btn("sheet-menu-button").click();
    expect(btn("sheet-menu-delete").disabled).toBe(true);
    expect(btn("sheet-menu-left").disabled).toBe(true);
    expect(btn("sheet-menu-right").disabled).toBe(true);
  });

  it("renames a sheet in its tab", async () => {
    await mount();
    await ready();
    mouse(tid("sheet-tab-2"), "dblclick");
    const input = () => tid<HTMLInputElement>("sheet-rename");
    expect(input().value).toBe("第二頁");
    input().value = "資料";
    key(input(), "Enter");
    expect(tid("notice").textContent).toContain("已有名為「資料」的工作表");
    key(input(), "Enter", { isComposing: true });
    key(input(), "Escape");
    expect(root.querySelector('[data-testid="sheet-rename"]')).toBeNull();
    expect(server.edits).toHaveLength(0);

    btn("sheet-menu-button").click();
    btn("sheet-menu-rename").click();
    expect(input().value).toBe("資料");
    input().value = " 庫存 ";
    key(input(), "Enter");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "rename_sheet", params: { sheet: 0, title: "庫存" } }]);
    expect(tabNames()).toEqual(["庫存", "第二頁"]);
    btn("sheet-undo").click();
    await idle(0);
    expect(tabNames()).toEqual(["資料", "第二頁"]);

    // Leaving the box keeps an unusable name out and submits a usable one.
    mouse(tid("sheet-tab-0"), "dblclick");
    input().value = "a/b";
    input().dispatchEvent(new Event("blur"));
    expect(tabNames()).toEqual(["資料", "第二頁"]);
    mouse(tid("sheet-tab-0"), "dblclick");
    input().value = "新名";
    input().dispatchEvent(new Event("blur"));
    await idle(1);
    expect(tabNames()).toEqual(["新名", "第二頁"]);
  });

  it("opens the menu with a right click, moves in it with arrows and closes it", async () => {
    await mount();
    await ready();
    mouse(tid("sheet-tab-2"), "contextmenu", { clientX: 30, clientY: 40 });
    expect(view().dataset.sheet).toBe("2");
    expect(tid("sheet-menu").style.left).toBe("30px");
    expect(document.activeElement).toBe(tid("sheet-menu-add"));
    key(tid("sheet-menu"), "ArrowDown");
    expect(document.activeElement).toBe(tid("sheet-menu-rename"));
    key(tid("sheet-menu"), "ArrowUp");
    key(tid("sheet-menu"), "ArrowUp");
    expect(document.activeElement).toBe(tid("sheet-menu-delete"));
    key(tid("sheet-menu"), "x");
    key(tid("sheet-menu"), "Escape");
    expect(root.querySelector('[data-testid="sheet-menu"]')).toBeNull();
    expect(document.activeElement).toBe(tid("sheet-menu-button"));
    btn("sheet-menu-button").click();
    mouse(tid("sheet-menu-add"), "mousedown");
    expect(tid("sheet-menu")).toBeTruthy();
    mouse(td("A1"), "mousedown");
    expect(root.querySelector('[data-testid="sheet-menu"]')).toBeNull();
  });
});

describe("rows, columns and formatting", () => {
  it("selects whole columns and rows from the headers", async () => {
    await mount();
    await ready();
    mouse(head("B"), "mousedown");
    expect(view().dataset.selection).toBe("B:B");
    expect(view().dataset.active).toBe("B1");
    mouse(head("C"), "mouseover");
    expect(view().dataset.selection).toBe("B:C");
    mouse(td("D5"), "mouseover");
    expect(view().dataset.selection).toBe("B:D");
    mouse(rowHead(4), "mouseover");
    expect(view().dataset.selection).toBe("B:D");
    up();
    expect(td("C25").classList.contains("selected")).toBe(true);
    key(grid(), "ArrowLeft", { shiftKey: true });
    expect(view().dataset.selection).toBe("B:C");
    mouse(head("A"), "mousedown", { shiftKey: true });
    up();
    expect(view().dataset.selection).toBe("A:B");

    mouse(rowHead(2), "mousedown");
    mouse(rowHead(3), "mouseover");
    up();
    expect(view().dataset.selection).toBe("2:3");
    expect(tid<HTMLInputElement>("sheet-name-box").value).toBe("2:3");
    // Whole rows are cleared within the used range.
    key(grid(), "Delete");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "clear_range", params: { sheet: 0, range: "A2:C3" } }]);

    mouse(root.querySelector<HTMLElement>("th.corner")!, "mousedown");
    expect(view().dataset.selection).toBe("A1:C1");
    const nameBox = tid<HTMLInputElement>("sheet-name-box");
    nameBox.value = "c:b";
    key(nameBox, "Enter");
    expect(view().dataset.selection).toBe("B:C");
    key(grid(), "ArrowDown");
    expect(view().dataset.selection).toBe("B2");
    key(grid(), "a", { ctrlKey: true });
    expect(view().dataset.selection).toBe("A1:C1");
  });

  it("applies and shows formatting", async () => {
    await mount();
    await ready();
    expect(btn("sheet-bold").getAttribute("aria-pressed")).toBe("true");
    mouse(td("B1"), "mousedown");
    expect(btn("sheet-bold").getAttribute("aria-pressed")).toBe("false");
    mouse(td("B2"), "mousedown", { shiftKey: true });
    btn("sheet-bold").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_font", params: { sheet: 0, range: "B1:B2", bold: true } }]);
    await vi.waitFor(() => expect(td("B1").classList.contains("bold")).toBe(true));
    expect(btn("sheet-bold").getAttribute("aria-pressed")).toBe("true");
    key(grid(), "b", { ctrlKey: true });
    await idle(2);
    expect(server.edits[1]![0]!.params.bold).toBe(false);
    key(grid(), "i", { ctrlKey: true });
    await idle(3);
    await vi.waitFor(() => expect(td("B2").classList.contains("italic")).toBe(true));

    // An empty cell shows its fill too.
    mouse(td("E9"), "mousedown");
    tid<HTMLInputElement>("sheet-fill-color").value = "#00ff00";
    tid("sheet-fill-color").dispatchEvent(new Event("change"));
    await idle(4);
    expect(server.edits[3]).toEqual([{ op: "set_fill", params: { sheet: 0, range: "E9", color: "00FF00" } }]);
    await vi.waitFor(() => expect(td("E9").style.background).toContain("rgb(0, 255, 0)"));
    key(grid(), "Delete");
    expect(server.edits).toHaveLength(4);
    btn("sheet-fill-none").click();
    await idle(5);
    await vi.waitFor(() => expect(td("E9").style.background).toBe(""));
    btn("sheet-fill").click();
    await idle(6);

    mouse(td("B1"), "mousedown");
    btn("sheet-align-center").click();
    await idle(7);
    await vi.waitFor(() => expect(td("B1").style.textAlign).toBe("center"));
    expect(btn("sheet-align-center").getAttribute("aria-pressed")).toBe("true");
    btn("sheet-align-center").click();
    await idle(8);
    expect(server.edits[7]).toEqual([{ op: "set_alignment", params: { sheet: 0, range: "B1", horizontal: "general" } }]);

    const select = tid<HTMLSelectElement>("sheet-number-format");
    select.value = "0.00%";
    select.dispatchEvent(new Event("change"));
    await idle(9);
    await vi.waitFor(() => expect(td("B1").textContent).toBe("300.00%"));
    expect(select.value).toBe("0.00%");
  });

  it("shows a number format the toolbar does not offer", async () => {
    const sheets = defaultSheets();
    sheets[0]!.styles = new Map([["B1", { number_format: "0.000" }]]);
    await mount("xlsx", sheets);
    await ready();
    mouse(td("B1"), "mousedown");
    const select = tid<HTMLSelectElement>("sheet-number-format");
    expect(select.selectedOptions[0]!.textContent).toBe("其他 (0.000)");
    mouse(td("B2"), "mousedown");
    expect(select.value).toBe("General");
    expect([...select.options].some((o) => o.textContent!.startsWith("其他"))).toBe(false);
  });

  it("writes a cell still being edited together with the formatting", async () => {
    await mount();
    await ready();
    mouse(td("D1"), "mousedown");
    key(grid(), "8");
    mouse(btn("sheet-bold"), "mousedown");
    btn("sheet-bold").click();
    await idle(1);
    expect(server.edits[0]).toEqual([
      { op: "set_cell", params: { sheet: 0, cell: "D1", value: 8 } },
      { op: "set_font", params: { sheet: 0, range: "D1", bold: true } },
    ]);
    expect(view().dataset.editing).toBeUndefined();
    const bar = tid<HTMLInputElement>("sheet-formula");
    bar.dispatchEvent(new Event("focus"));
    bar.value = "9";
    btn("sheet-italic").click();
    await idle(2);
    expect(server.edits[1]![0]).toEqual({ op: "set_cell", params: { sheet: 0, cell: "D1", value: 9 } });
  });

  it("resizes columns by dragging the header border", async () => {
    await mount();
    await ready();
    const grip = (col: number) => root.querySelector<HTMLElement>(`[data-resize="${col}"]`)!;
    const move = (x: number) => window.dispatchEvent(new MouseEvent("mousemove", { clientX: x }));
    const width = (col: number) => root.querySelector<HTMLElement>(`colgroup col:nth-child(${col + 1})`)!.style.width;
    mouse(grip(2), "mousedown", { clientX: 100 });
    move(136);
    expect(width(2)).toBe("100px");
    up();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_column_width", params: { sheet: 0, column: "B", width: 13.57 } }]);
    expect(width(2)).toBe("100px");
    // No movement: nothing is sent. The width has a lower limit.
    mouse(grip(2), "mousedown", { clientX: 100 });
    up();
    expect(server.edits).toHaveLength(1);
    mouse(head("B"), "mousedown");
    mouse(head("C"), "mouseover");
    up();
    mouse(grip(3), "mousedown", { clientX: 100 });
    move(-900);
    expect(width(3)).toBe("24px");
    up();
    await idle(2);
    expect(server.edits[1]!.map((o) => o.params.column)).toEqual(["B", "C"]);
    expect(tid("sheet-undo").title).toBe("復原：調整欄寬");
    expect([width(2), width(3)]).toEqual(["24px", "24px"]);
  });

  it("offers no editing tools for read-only formats", async () => {
    await mount("csv", [{ name: "Sheet1", cells: new Map<string, Value>([["B3", 7]]) }]);
    await vi.waitFor(() => expect(td("B3").textContent).toBe("7"));
    expect(tid("sheet-format-bar").hidden).toBe(true);
    expect(btn("sheet-add").parentElement!.hidden).toBe(true);
    expect(root.querySelector("[data-resize]")).toBeNull();
    mouse(tid("sheet-tab-0"), "dblclick");
    mouse(tid("sheet-tab-0"), "contextmenu");
    key(grid(), "b", { ctrlKey: true });
    btn("sheet-add").click();
    expect(root.querySelector('[data-testid="sheet-rename"], [data-testid="sheet-menu"]')).toBeNull();
    expect(server.edits).toHaveLength(0);
    mouse(head("B"), "mousedown");
    expect(view().dataset.selection).toBe("B:B");
  });
});

describe("inserting, deleting and merging", () => {
  const head = (col: number) => root.querySelector<HTMLElement>(`thead th[data-col="${col}"]`)!;
  const rowHead = (row: number) =>
    [...root.querySelectorAll<HTMLElement>("th.row-head")].find((th) => th.textContent === String(row))!;
  const menuText = () => [...tid("cell-menu").querySelectorAll("button")].map((b) => b.textContent);
  const missing = (name: string) => {
    const pos = parseCellName(name)!;
    return root.querySelector(`td[data-row="${pos.row}"][data-col="${pos.col}"]`) === null;
  };

  it("inserts and deletes rows from the row header menu", async () => {
    await mount();
    await ready();
    mouse(rowHead(2), "contextmenu", { button: 2 });
    expect(view().dataset.selection).toBe("2:2");
    expect(menuText()).toEqual(["在上方插入 1 列", "刪除 1 列", "隱藏 1 列", "只貼上值 (Ctrl+Shift+V)"]);
    tid("cell-menu-insert-rows").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "insert_rows", params: { sheet: 0, at: 2, amount: 1 } }]);
    await vi.waitFor(() => expect(td("B3").textContent).toBe("4"));
    expect(tid("sheet-undo").title).toBe("復原：插入列");

    // Several selected rows: a right click inside keeps the selection.
    mouse(rowHead(1), "mousedown");
    mouse(rowHead(2), "mousedown", { shiftKey: true });
    mouse(rowHead(2), "contextmenu", { button: 2 });
    expect(view().dataset.selection).toBe("1:2");
    expect(menuText()).toEqual(["在上方插入 2 列", "刪除 2 列", "隱藏 2 列", "只貼上值 (Ctrl+Shift+V)"]);
    tid("cell-menu-delete-rows").click();
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "delete_rows", params: { sheet: 0, at: 1, amount: 2 } }]);
    await vi.waitFor(() => expect(td("B1").textContent).toBe("4"));
    tid("sheet-undo").click();
    await idle(1);
    await vi.waitFor(() => expect(td("B1").textContent).toBe("3"));
  });

  it("inserts and deletes columns; a right click outside the selection moves it", async () => {
    await mount();
    await ready();
    mouse(head(1), "mousedown");
    mouse(head(2), "contextmenu", { button: 2 });
    expect(view().dataset.selection).toBe("B:B");
    expect(menuText()).toEqual(["在左側插入 1 欄", "刪除 1 欄", "隱藏 1 欄", "只貼上值 (Ctrl+Shift+V)"]);
    tid("cell-menu-insert-cols").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "insert_cols", params: { sheet: 0, at: "B", amount: 1 } }]);
    mouse(head(1), "contextmenu", { button: 2 });
    tid("cell-menu-delete-cols").click();
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "delete_cols", params: { sheet: 0, at: "A", amount: 1 } }]);
  });

  it("opens the cell menu on cells and with the menu key, and closes it with Escape", async () => {
    await mount();
    await ready();
    mouse(td("B2"), "mousedown");
    mouse(td("C3"), "mousedown", { shiftKey: true });
    mouse(td("C3"), "contextmenu", { button: 2 });
    expect(menuText()).toEqual(["在上方插入 2 列", "刪除 2 列", "在左側插入 2 欄", "刪除 2 欄", "合併儲存格", "只貼上值 (Ctrl+Shift+V)"]);
    expect(document.activeElement).toBe(tid("cell-menu-insert-rows"));
    key(tid("cell-menu"), "ArrowUp");
    expect(document.activeElement).toBe(tid("cell-menu-paste-values"));
    key(tid("cell-menu"), "Escape");
    expect(root.querySelector('[data-testid="cell-menu"]')).toBeNull();
    expect(document.activeElement).toBe(grid());
    mouse(td("A5"), "contextmenu", { button: 2 });
    expect(view().dataset.selection).toBe("A5");
    mouse(document.body, "mousedown");
    expect(root.querySelector('[data-testid="cell-menu"]')).toBeNull();
    mouse(grid(), "contextmenu", { button: 0 });
    expect(menuText()).toHaveLength(5); // one cell cannot be merged
    expect(server.edits).toEqual([]);
  });

  it("commits an open editor before the menu acts, and shows why the server refuses", async () => {
    await mount();
    await ready();
    mouse(td("A5"), "mousedown");
    key(grid(), "x");
    mouse(rowHead(1), "contextmenu", { button: 2 });
    await idle(1);
    expect(server.sheets[0]!.cells.get("A5")).toBe("x");
    server.failEdit = json({ error: { code: "invalid_operation", message: "Operation 0: cannot split array formula" } }, 400);
    mouse(rowHead(1), "contextmenu", { button: 2 });
    tid("cell-menu-delete-rows").click();
    await vi.waitFor(() => expect(root.textContent).toContain("cannot split array formula"));
    await idle(1);
    expect(td("A1").textContent).toBe("名稱");
  });

  it("merges a range, warns about dropped values and splits it again", async () => {
    await mount();
    await ready();
    expect(tid<HTMLButtonElement>("sheet-merge").disabled).toBe(true);
    mouse(td("A1"), "mousedown");
    mouse(td("B2"), "mousedown", { shiftKey: true });
    expect(tid<HTMLButtonElement>("sheet-merge").disabled).toBe(false);
    tid("sheet-merge").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "merge_cells", params: { sheet: 0, range: "A1:B2" } }]);
    expect(root.textContent).toContain("只保留左上角儲存格的值");
    await vi.waitFor(() => expect(td("A1").textContent).toBe("名稱"));
    expect([td("A1").rowSpan, td("A1").colSpan]).toEqual([2, 2]);
    expect(["B1", "A2", "B2"].every(missing)).toBe(true);
    expect(view().dataset.selection).toBe("A1:B2");
    expect(tid<HTMLInputElement>("sheet-name-box").value).toBe("A1");
    expect(tid("sheet-merge").getAttribute("aria-pressed")).toBe("true");
    expect(tid("sheet-merge").title).toBe("取消合併儲存格");

    tid("sheet-merge").click();
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "unmerge_cells", params: { sheet: 0, range: "A1:B2" } }]);
    expect(td("A1").rowSpan).toBe(1);
    expect(missing("B2")).toBe(false);
    expect(view().dataset.selection).toBe("A1:B2");
    expect(view().dataset.active).toBe("A1");
  });

  it("treats merged cells as one cell when moving, selecting and editing", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["B4:C6"];
    await mount("xlsx", sheets);
    await ready();
    mouse(td("B4"), "mousedown");
    expect(view().dataset.selection).toBe("B4:C6");
    key(grid(), "ArrowRight");
    expect(view().dataset.active).toBe("D4");
    key(grid(), "ArrowDown");
    key(grid(), "ArrowLeft");
    expect(view().dataset.active).toBe("B4");
    key(grid(), "ArrowDown");
    expect(view().dataset.active).toBe("B7");
    // A range touching the merge grows to cover it.
    mouse(td("A5"), "mousedown");
    mouse(td("B4"), "mousedown", { shiftKey: true });
    expect(view().dataset.selection).toBe("A4:C6");
    expect(td("B4").classList.contains("selected")).toBe(true);
    // The name box accepts a covered cell; typing writes the top-left one.
    const box = tid<HTMLInputElement>("sheet-name-box");
    box.value = "C6";
    key(box, "Enter");
    expect(view().dataset.active).toBe("B4");
    key(grid(), "9");
    expect(td("B4").contains(tid("sheet-editor"))).toBe(true);
    key(tid("sheet-editor"), "Enter");
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_cell", params: { sheet: 0, cell: "B4", value: 9 } }]);
    expect(view().dataset.active).toBe("B7");
  });

  it("shows merged cells but offers no menu for read-only formats", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["A4:C4"];
    await mount("ods", sheets);
    await ready();
    expect(td("A4").colSpan).toBe(3);
    mouse(rowHead(1), "contextmenu", { button: 2 });
    expect(root.querySelector('[data-testid="cell-menu"]')).toBeNull();
  });

  it("loads and shows the value of a merge that starts above the rendered rows", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["A5:A400"];
    sheets[0]!.cells.set("A5", "高");
    sheets[0]!.cells.set("B400", 1);
    await mount("xlsx", sheets);
    await ready();
    grid().scrollTop = 24 * 250;
    grid().dispatchEvent(new Event("scroll"));
    await vi.waitFor(() => expect(td("B251").textContent).toBe(""));
    expect(td("A5").textContent).toBe("高");
    expect(td("A5").parentElement!.dataset.row).not.toBe("5");
    expect(missing("A251")).toBe(true);
  });
});

describe("row heights, hidden rows and columns, frozen panes", () => {
  const colHead = (col: number) => root.querySelector<HTMLElement>(`thead th[data-col="${col}"]`)!;
  const shownRows = () => [...root.querySelectorAll<HTMLElement>("th.row-head")].slice(0, 5).map((th) => th.textContent);
  const shownColumns = () => [...root.querySelectorAll<HTMLElement>("thead th[data-col]")].slice(0, 4).map((th) => th.textContent);
  const tr = (row: number) => root.querySelector<HTMLElement>(`tr[data-row="${row}"]`)!;
  const goTo = (name: string) => {
    tid<HTMLInputElement>("sheet-name-box").value = name;
    key(tid("sheet-name-box"), "Enter");
  };
  const withLayout = (layout: Partial<FakeSheet>) => {
    const sheets = defaultSheets();
    Object.assign(sheets[0]!, layout);
    return sheets;
  };

  it("leaves out hidden rows and columns, marks their neighbours and skips them", async () => {
    await mount("xlsx", withLayout({ hiddenRows: [1, 4, 5], hiddenColumns: ["A", "C"], heights: { 3: 30, 6: 0 } }));
    await ready();
    expect(shownRows()).toEqual(["2", "3", "7", "8", "9"]);
    expect(shownColumns()).toEqual(["B", "D", "E", "F"]);
    expect(tr(3).style.height).toBe("48px");
    expect(view().dataset.active).toBe("B2"); // the first visible cell
    expect(rowHead(2).classList.contains("after-hidden")).toBe(true);
    expect(rowHead(3).classList.contains("before-hidden")).toBe(true);
    expect(colHead(2).className).toContain("before-hidden");
    expect(rowHead(8).className).toBe("row-head");
    key(grid(), "ArrowDown");
    key(grid(), "ArrowDown");
    key(grid(), "ArrowRight");
    expect(view().dataset.active).toBe("D7");
    key(grid(), "ArrowUp", { shiftKey: true });
    expect(view().dataset.selection).toBe("D3:D7");
    key(grid(), "Home", { ctrlKey: true });
    expect(view().dataset.active).toBe("B2");
    key(grid(), "ArrowRight");
    key(grid(), "Home");
    expect(view().dataset.active).toBe("B2");
  });

  it("hides and unhides rows and columns from the header menus", async () => {
    await mount();
    await ready();
    mouse(rowHead(2), "mousedown");
    mouse(rowHead(3), "mousedown", { shiftKey: true });
    up();
    mouse(rowHead(3), "contextmenu", { button: 2 });
    tid("cell-menu-hide-rows").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_hidden", params: { sheet: 0, rows: [2, 3], hidden: true } }]);
    expect(shownRows()).toEqual(["1", "4", "5", "6", "7"]);
    expect(view().dataset.selection).toBe("4:4");
    expect(tid("sheet-undo").title).toBe("復原：隱藏/取消隱藏");

    mouse(rowHead(4), "contextmenu", { button: 2 });
    expect(tid("cell-menu-unhide-rows").textContent).toBe("取消隱藏 2 列");
    tid("cell-menu-unhide-rows").click();
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "set_hidden", params: { sheet: 0, rows: [2, 3], hidden: false } }]);
    expect(shownRows()).toEqual(["1", "2", "3", "4", "5"]);
    mouse(rowHead(4), "contextmenu", { button: 2 });
    expect(root.querySelector('[data-testid="cell-menu-unhide-rows"]')).toBeNull();

    mouse(colHead(1), "contextmenu", { button: 2 });
    tid("cell-menu-hide-cols").click();
    await idle(3);
    expect(server.edits[2]).toEqual([{ op: "set_hidden", params: { sheet: 0, cols: ["A", "A"], hidden: true } }]);
    expect(shownColumns()).toEqual(["B", "C", "D", "E"]);
    expect(view().dataset.selection).toBe("B:B");
    // Also offered on a cell next to the hidden column.
    mouse(td("B2"), "contextmenu", { button: 2 });
    tid("cell-menu-unhide-cols").click();
    await idle(4);
    expect(shownColumns()[0]).toBe("A");
  });

  it("does not hide everything or too many rows at once", async () => {
    await mount();
    await ready();
    const disabled = (id: string) => tid<HTMLButtonElement>(id).disabled;
    goTo("A:IV");
    mouse(grid(), "contextmenu");
    expect(disabled("cell-menu-hide-cols")).toBe(true);
    goTo("1:10001");
    mouse(grid(), "contextmenu");
    expect(disabled("cell-menu-hide-rows")).toBe(true);
    goTo("2:10001");
    mouse(grid(), "contextmenu");
    expect(disabled("cell-menu-hide-rows")).toBe(false);
  });

  it("selects the row before when the last visible ones are hidden", async () => {
    await mount("xlsx", withLayout({ hiddenColumns: Array.from({ length: 253 }, (_, i) => columnLetter(i + 4)) }));
    await ready();
    mouse(colHead(3), "contextmenu", { button: 2 });
    tid("cell-menu-hide-cols").click();
    await idle(1);
    expect(shownColumns()).toEqual(["A", "B"]);
    expect(view().dataset.selection).toBe("B:B");
  });

  it("edits a hidden cell reached through the name box in the formula bar", async () => {
    await mount("xlsx", withLayout({ hiddenRows: [2] }));
    await ready();
    goTo("B2");
    expect(view().dataset.active).toBe("B2");
    const bar = tid<HTMLInputElement>("sheet-formula");
    expect(bar.value).toBe("4");
    key(grid(), "8");
    expect(document.activeElement).toBe(bar);
    expect(bar.value).toBe("8");
    expect(view().dataset.editing).toBeUndefined();
    key(bar, "Enter");
    await idle(1);
    expect(server.sheets[0]!.cells.get("B2")).toBe(8);
    expect(view().dataset.active).toBe("B3");
  });

  it("resizes rows by dragging the header border", async () => {
    await mount("xlsx", withLayout({ freeze: "A2" }));
    await ready();
    const grip = (row: number) => root.querySelector<HTMLElement>(`[data-resize-row="${row}"]`)!;
    const move = (y: number) => window.dispatchEvent(new MouseEvent("mousemove", { clientY: y }));
    mouse(grip(3), "mousedown", { clientY: 100 });
    move(124);
    expect(tr(3).style.height).toBe("48px");
    up();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_row_height", params: { sheet: 0, row: 3, height: 30 } }]);
    expect(tr(3).style.height).toBe("48px");
    expect(tid("sheet-undo").title).toBe("復原：調整列高");
    mouse(rowHead(4), "mousedown");
    mouse(rowHead(5), "mousedown", { shiftKey: true });
    up();
    mouse(grip(5), "mousedown", { clientY: 100 });
    move(-900);
    expect(tr(5).style.height).toBe("4px");
    up();
    await idle(2);
    expect(server.edits[1]!.map((o) => [o.params.row, o.params.height])).toEqual([[4, 2.5], [5, 2.5]]);
    // A frozen row is redrawn while it is dragged.
    mouse(grip(1), "mousedown", { clientY: 100 });
    move(110);
    expect(tr(1).style.height).toBe("34px");
    move(100);
    up();
    expect(server.edits).toHaveLength(2);
  });

  it("freezes at the selection, the first row or column, and unfreezes", async () => {
    await mount();
    await ready();
    const open = () => {
      btn("sheet-freeze").click();
      return tid("freeze-menu");
    };
    open();
    expect(btn("freeze-menu-here").disabled).toBe(true);
    expect(btn("freeze-menu-none").disabled).toBe(true);
    key(tid("freeze-menu"), "Escape");
    expect(document.activeElement).toBe(btn("sheet-freeze"));
    mouse(td("B3"), "mousedown");
    up();
    open();
    expect(btn("freeze-menu-here").textContent).toBe("凍結前 2 列與前 1 欄");
    btn("freeze-menu-here").click();
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "freeze_panes", params: { sheet: 0, cell: "B3" } }]);
    expect(view().dataset.frozen).toBe("B3");
    expect(tid("sheet-status").textContent).toContain("凍結前 2 列與前 1 欄");
    expect(td("A1").className).toContain("frozen-row");
    expect(td("A1").className).toContain("frozen-col");
    expect(td("A3").classList.contains("frozen-row")).toBe(false);
    expect([td("B2").style.top, td("A9").style.left]).toEqual(["48px", "52px"]);
    expect(td("B2").classList.contains("frozen-bottom")).toBe(true);
    expect(td("A9").classList.contains("frozen-right")).toBe(true);

    // Frozen rows stay rendered when scrolled; moving below them scrolls clear of them.
    grid().scrollTop = 24 * 60;
    grid().dispatchEvent(new Event("scroll"));
    await vi.waitFor(() => expect(root.querySelector('tr[data-row="70"]')).not.toBeNull());
    expect(td("B2").textContent).toBe("4");
    expect(root.querySelector('tr[data-row="3"]')).toBeNull();
    goTo("C1");
    expect(grid().scrollTop).toBe(24 * 60);
    goTo("C3");
    expect(grid().scrollTop).toBe(0);

    open();
    btn("freeze-menu-row").click();
    await idle(2);
    open();
    btn("freeze-menu-col").click();
    await idle(3);
    expect(server.edits.slice(1).map((e) => e[0]!.params.cell)).toEqual(["A2", "B1"]);
    open();
    btn("freeze-menu-none").click();
    await idle(4);
    expect(server.edits[3]).toEqual([{ op: "freeze_panes", params: { sheet: 0, cell: null } }]);
    expect(root.querySelector(".frozen-row, .frozen-col")).toBeNull();
  });

  it("does not hold panes that leave nothing to scroll, until the window has room", async () => {
    await mount("xlsx", withLayout({ freeze: "B31" }));
    await ready();
    expect(root.querySelector(".frozen-row")).toBeNull();
    expect(td("A1").classList.contains("frozen-col")).toBe(true);
    expect(tid("sheet-status").textContent).toContain("未全部固定");
    Object.defineProperty(grid(), "clientHeight", { value: 1200, configurable: true });
    window.dispatchEvent(new Event("resize"));
    expect(td("A30").classList.contains("frozen-row")).toBe(true);
    expect(tid("sheet-status").textContent).not.toContain("未全部固定");
  });

  it("draws a merge cut by frozen panes in pieces and edits it in the first", async () => {
    await mount("xlsx", withLayout({ freeze: "B2", merged: ["A1:C2"] }));
    await vi.waitFor(() => expect(td("A1").textContent).toBe("名稱"));
    const pieces = [...root.querySelectorAll<HTMLTableCellElement>('td[data-row="1"][data-col="1"]')];
    expect(pieces.map((el) => [el.rowSpan, el.colSpan])).toEqual([[1, 1], [1, 2], [1, 1], [1, 2]]);
    const text = pieces.map((el) => el.querySelector<HTMLElement>(".merge-text")!);
    // Column A is 145 px wide, row 1 is 24 px high.
    expect(text.map((el) => [el.style.left, el.style.top])).toEqual([["0px", "0px"], ["-145px", "0px"], ["0px", "-24px"], ["-145px", "-24px"]]);
    expect(text[0]!.style.width).toBe(`${145 + 64 * 2 - 1}px`);
    expect(pieces.every((el) => el.classList.contains("active"))).toBe(true);
    key(grid(), "F2");
    expect(root.querySelectorAll(".cell-editor")).toHaveLength(1);
    expect(td("A1").contains(tid("sheet-editor"))).toBe(true);
    key(tid("sheet-editor"), "Escape");
    expect(td("A1").textContent).toBe("名稱");
  });

  it("shows the layout of read-only formats without tools to change it", async () => {
    await mount("xls", withLayout({ freeze: "A2", hiddenRows: [2] }));
    await ready();
    expect(td("A1").classList.contains("frozen-row")).toBe(true);
    expect(shownRows().slice(0, 2)).toEqual(["1", "3"]);
    expect(root.querySelector("[data-resize-row]")).toBeNull();
    btn("sheet-freeze").click();
    expect(root.querySelector('[data-testid="freeze-menu"]')).toBeNull();
  });

  // --- copy and paste (T113f) ---
  /** Dispatch a clipboard event on the focused element; `data` is the clipboard's content. */
  const clipboard = (type: "copy" | "cut" | "paste", data = new Map<string, string>()) => {
    const event = new Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(event, "clipboardData", {
      value: { setData: (kind: string, text: string) => data.set(kind, text), getData: (kind: string) => data.get(kind) ?? "" },
    });
    (document.activeElement ?? document.body).dispatchEvent(event);
    return { data, handled: event.defaultPrevented };
  };
  const plain = (text: string) => new Map([["text/plain", text]]);
  const select = (text: string) => {
    const nameBox = tid<HTMLInputElement>("sheet-name-box");
    nameBox.value = text;
    key(nameBox, "Enter");
  };
  const notices = () => document.body.textContent ?? "";

  it("copies cells and pastes them with their formulas as one step", async () => {
    await mount();
    await ready();
    select("B1:C3");
    const { data, handled } = clipboard("copy");
    expect(handled).toBe(true);
    expect(data.get("text/plain")).toBe("3\tTRUE\n4\t\n7\t");
    select("D5");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]).toEqual([
      { op: "copy_formats", params: { sheet: "資料", range: "B1:C3", to: "D5:E7", to_sheet: 0 } },
      { op: "set_range", params: { sheet: 0, top_left: "D5", rows: [[3, true], [4, null], ["=B1+B2", null]], source: "B1:C3" } },
    ]);
    expect(view().dataset.selection).toBe("D5:E7");
    expect(view().dataset.active).toBe("D5");
    expect(btn("sheet-undo").title).toContain("寫入範圍");
    // The same text without the mark of this copy came from somewhere else.
    select("G1");
    clipboard("paste", plain(data.get("text/plain")!));
    await idle(2);
    expect(server.edits[1]![0]!.params.rows).toEqual([[3, true], [4, null], [7, null]]);
  });

  it("fills a selection that is a multiple of the copied cells", async () => {
    await mount();
    await ready();
    select("B3");
    const { data } = clipboard("copy");
    select("D1:E2");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]![1]!.params).toMatchObject({ top_left: "D1", rows: [["=B1+B2", "=B1+B2"], ["=B1+B2", "=B1+B2"]], source: "B3" });
    // Whole columns are pasted into once.
    select("H:I");
    clipboard("paste", data);
    await idle(2);
    expect(server.edits[1]![1]!.params.rows).toEqual([["=B1+B2"]]);
  });

  it("copies whole columns up to the used range and says when there is nothing", async () => {
    await mount();
    await ready();
    select("A:B");
    expect(clipboard("copy").data.get("text/plain")).toBe("名稱\t3\n\t4\n\t7");
    select("F:F");
    expect(clipboard("copy").data.size).toBe(0);
    expect(notices()).toContain("沒有內容可複製");
    select("A1:B60000");
    expect(clipboard("copy").data.size).toBe(0);
    expect(notices()).toContain("一次最多複製 100,000");
  });

  it("treats merged cells as one and refuses to paste into covered ones", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["A5:B6"];
    sheets[0]!.cells.set("A5", "合併");
    await mount("xlsx", sheets);
    await ready();
    mouse(td("A5"), "mousedown");
    window.dispatchEvent(new MouseEvent("mouseup"));
    expect(view().dataset.selection).toBe("A5:B6");
    const { data } = clipboard("copy");
    expect(data.get("text/plain")).toBe("合併");
    clipboard("paste", plain("新\n值"));
    expect(notices()).toContain("合併儲存格 A5:B6");
    expect(server.edits).toHaveLength(0);
    clipboard("paste", plain("新"));
    await idle(1);
    expect(server.edits[0]![0]!.params).toEqual({ sheet: 0, top_left: "A5", rows: [["新"]] });
    expect(td("A5").textContent).toBe("新");
  });

  it("reads cells that are not loaded before copying them", async () => {
    const sheets = defaultSheets();
    sheets[0]!.cells.set("B500", "=B1+B2");
    await mount("xlsx", sheets);
    await ready();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    try {
      select("B:B");
      clipboard("copy");
      await vi.waitFor(() => expect(notices()).toContain("已複製 B1:B500"));
      expect(server.cellQueries).toContain("0!B1:B500");
      const text = writeText.mock.calls[0]![0] as string;
      expect(text.split("\n")).toHaveLength(500);
      select("D1");
      clipboard("paste", plain(text.replace(/\n/g, "\r\n")));
      await idle(1);
      expect(server.edits[0]![1]!.params.source).toBe("B1:B500");

      // Without permission the cells wait for another Ctrl+C.
      writeText.mockRejectedValue(new Error("denied"));
      select("B:B");
      expect(clipboard("copy").data.size).toBe(0);
      await vi.waitFor(() => expect(notices()).toContain("再按一次 Ctrl+C"));
      expect(clipboard("copy").data.get("text/plain")).toBe(text);

      server.failCells = true;
      select("A1:B500");
      clipboard("copy");
      await vi.waitFor(() => expect(notices()).toContain("無法複製"));
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("leaves the clipboard of text boxes alone and does not paste into read-only formats", async () => {
    await mount();
    await ready();
    key(grid(), "F2");
    expect(document.activeElement).toBe(tid("sheet-editor"));
    expect(clipboard("copy").handled).toBe(false);
    expect(clipboard("paste", plain("x")).handled).toBe(false);
    key(tid("sheet-editor"), "Escape");
    clipboard("paste", plain(""));
    expect(notices()).toContain("剪貼簿沒有");
    expect(server.edits).toHaveLength(0);
    app?.destroy();
    root.remove();

    await mount("csv");
    await ready();
    select("A1");
    expect(clipboard("copy").data.get("text/plain")).toBe("名稱");
    expect(clipboard("paste", plain("x")).handled).toBe(false);
    expect(clipboard("cut").handled).toBe(false);
    expect(server.edits).toHaveLength(0);
  });

  // --- cut and move (T113g) ---
  it("moves cut cells with one operation and marks them until then", async () => {
    await mount();
    await ready();
    select("B1:B3");
    const { data, handled } = clipboard("cut");
    expect(handled).toBe(true);
    expect(data.get("text/plain")).toBe("3\n4\n7");
    expect(server.edits).toHaveLength(0);
    expect(view().dataset.cut).toBe("B1:B3");
    expect(tid("sheet-status").textContent).toContain("已剪下 B1:B3");
    expect(td("B2").classList.contains("cut")).toBe(true);
    expect(td("C1").classList.contains("cut")).toBe(false);
    select("D5:F9");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "move_range", params: { sheet: 0, range: "B1:B3", top_left: "D5" } }]);
    expect(view().dataset.selection).toBe("D5:D7");
    expect(view().dataset.active).toBe("D5");
    expect(view().dataset.cut).toBe("");
    expect(td("B2").textContent).toBe("");
    expect(td("D6").textContent).toBe("4");
    expect(btn("sheet-undo").title).toContain("移動儲存格");
    // The cells were moved, so pasting again only inserts the text.
    select("F1");
    clipboard("paste", data);
    await idle(2);
    expect(server.edits[1]).toEqual([{ op: "set_range", params: { sheet: 0, top_left: "F1", rows: [[3], [4], [7]] } }]);
  });

  it("moves cells to another sheet", async () => {
    await mount();
    await ready();
    select("A1");
    const { data } = clipboard("cut");
    tid("sheet-tab-2").click();
    await vi.waitFor(() => expect(td("A1").textContent).toBe("second"));
    expect(root.querySelector("td.cut")).toBeNull();
    select("B2");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]![0]!.params).toEqual({ sheet: 0, range: "A1", top_left: "B2", to_sheet: 2 });
    expect(td("B2").textContent).toBe("名稱");
  });

  it("moves whole columns and rows only to the start of others", async () => {
    await mount();
    await ready();
    select("B:B");
    let { data } = clipboard("cut");
    expect(data.get("text/plain")).toBe("3\n4\n7");
    select("D2");
    clipboard("paste", data);
    expect(notices()).toContain("剪下的整欄只能貼到");
    expect(server.edits).toHaveLength(0);
    select("E:E");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]![0]!.params).toEqual({ sheet: 0, range: "B:B", top_left: "E1" });
    expect(view().dataset.selection).toBe("E:E");
    select("1:1");
    ({ data } = clipboard("cut"));
    select("B5");
    clipboard("paste", data);
    expect(notices()).toContain("剪下的整列只能貼到");
    select("F:F");
    expect(clipboard("cut").data.size).toBe(0);
    expect(notices()).toContain("沒有內容可剪下");
    select("A1:B2");
    ({ data } = clipboard("cut"));
    select("A1048576");
    clipboard("paste", data);
    expect(notices()).toContain("超出工作表範圍");
    expect(server.edits).toHaveLength(1);
  });

  it("forgets the cut on Esc, on a copy and after another change", async () => {
    await mount();
    await ready();
    select("B3");
    let { data } = clipboard("cut");
    key(grid(), "Escape");
    expect(view().dataset.cut).toBe("");
    select("D3");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]!.map(({ op }) => op)).toEqual(["copy_formats", "set_range"]);
    expect(td("B3").textContent).toBe("7");

    select("B3");
    clipboard("cut");
    clipboard("copy");
    expect(view().dataset.cut).toBe("");

    ({ data } = clipboard("cut"));
    key(grid(), "Delete");
    await idle(2);
    expect(view().dataset.cut).toBe("");

    // Pasting where the cells already are changes nothing.
    select("B1");
    ({ data } = clipboard("cut"));
    clipboard("paste", data);
    expect(view().dataset.cut).toBe("");
    expect(server.edits).toHaveLength(2);
  });

  it("keeps the cut when the server refuses the move and takes merged cells whole", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["A5:B6"];
    sheets[0]!.cells.set("A5", "合併");
    await mount("xlsx", sheets);
    await ready();
    select("A5:B6");
    const { data } = clipboard("cut");
    expect(data.get("text/plain")).toBe("合併");
    expect(view().dataset.cut).toBe("A5:B6");
    server.failEdit = json({ error: { code: "invalid_operation", message: "Cannot overwrite part of the table" } }, 400);
    select("D1");
    clipboard("paste", data);
    await vi.waitFor(() => expect(notices()).toContain("Cannot overwrite part"));
    await vi.waitFor(() => expect(view().getAttribute("aria-busy")).toBe("false"));
    expect(view().dataset.cut).toBe("A5:B6");
    server.failEdit = null;
    select("D9");
    clipboard("paste", data);
    await vi.waitFor(() => expect(server.edits).toHaveLength(2));
    expect(server.edits[1]![0]!.params).toEqual({ sheet: 0, range: "A5:B6", top_left: "D9" });
  });

  it("reads cells that are not loaded before cutting them", async () => {
    const sheets = defaultSheets();
    sheets[0]!.cells.set("B500", 1);
    await mount("xlsx", sheets);
    await ready();
    const writeText = vi.fn().mockRejectedValueOnce(new Error("denied")).mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    try {
      select("B:B");
      clipboard("cut");
      await vi.waitFor(() => expect(notices()).toContain("再按一次 Ctrl+X 完成剪下"));
      expect(view().dataset.cut).toBe("");
      expect(clipboard("cut").data.size).toBe(2);
      expect(view().dataset.cut).toBe("B:B");
      key(grid(), "Escape");
      select("A1:B500");
      clipboard("cut");
      await vi.waitFor(() => expect(notices()).toContain("已剪下 A1:B500"));
      select("D1");
      clipboard("paste", plain(writeText.mock.calls.at(-1)![0] as string));
      await idle(1);
      expect(server.edits[0]![0]!.params).toEqual({ sheet: 0, range: "A1:B500", top_left: "D1" });
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  // --- paste with formatting, paste values (T113h) ---
  it("pastes formatting and merged cells within the document, also on another sheet", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["A5:B6"];
    sheets[0]!.cells.set("A5", "合併");
    sheets[0]!.styles = new Map([["A5", { bold: true }]]);
    await mount("xlsx", sheets);
    await ready();
    select("A5:B6");
    const { data } = clipboard("copy");
    expect(data.get("text/plain")).toBe("合併");
    select("D9");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]).toEqual([
      { op: "copy_formats", params: { sheet: "資料", range: "A5:B6", to: "D9:E10", to_sheet: 0 } },
      { op: "set_range", params: { sheet: 0, top_left: "D9", rows: [["合併", null], [null, null]] } },
    ]);
    expect(td("D9").rowSpan).toBe(2);
    expect(td("D9").classList.contains("bold")).toBe(true);
    expect(btn("sheet-undo").title).toContain("貼上格式");

    // Sheets that are added or undone do not matter: the copied sheet is found by its name.
    tid("sheet-add").click();
    await idle(2);
    select("B2");
    clipboard("paste", data);
    await idle(3);
    expect(server.edits[2]![0]!.params).toEqual({ sheet: "資料", range: "A5:B6", to: "B2:C3", to_sheet: 1 });
    btn("sheet-undo").click();
    await idle(2);
    clipboard("paste", data);
    await idle(3);
    expect(server.edits[3]![0]!.op).toBe("copy_formats");
  });

  it("keeps merged cells under a single pasted cell and refuses to cut them", async () => {
    const sheets = defaultSheets();
    sheets[0]!.merged = ["A5:B6"];
    await mount("xlsx", sheets);
    await ready();
    select("B1:B2");
    let { data } = clipboard("copy");
    select("A5:B6");
    clipboard("paste", data);
    expect(notices()).toContain("一部分");
    expect(server.edits).toHaveLength(0);
    select("B1");
    ({ data } = clipboard("copy"));
    select("A5:B6");
    clipboard("paste", data);
    await idle(1);
    expect(server.edits[0]![0]!.params).toMatchObject({ range: "B1", to: "A5" });
  });

  it("pastes values only with Ctrl+Shift+V", async () => {
    await mount();
    await ready();
    select("B3");
    const { data } = clipboard("copy");
    select("D1");
    key(grid(), "V", { ctrlKey: true, shiftKey: true });
    // Browsers pass on nothing but the text then.
    clipboard("paste", plain(data.get("text/plain")!));
    await idle(1);
    expect(server.edits[0]).toEqual([{ op: "set_range", params: { sheet: 0, top_left: "D1", rows: [[7]] } }]);
    // The next Ctrl+V takes everything again.
    clipboard("paste", data);
    await idle(2);
    expect(server.edits[1]!.map(({ op }) => op)).toEqual(["copy_formats", "set_range"]);

    select("B1");
    const moved = clipboard("cut").data;
    key(grid(), "V", { ctrlKey: true, shiftKey: true });
    clipboard("paste", plain(moved.get("text/plain")!));
    expect(notices()).toContain("剪下的儲存格只能連同格式移動");
    expect(server.edits).toHaveLength(2);
  });

  it("pastes values only from the menu", async () => {
    await mount();
    await ready();
    const readText = vi.fn().mockResolvedValueOnce("7").mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", { value: { readText }, configurable: true });
    try {
      select("B3");
      clipboard("copy");
      select("D1");
      mouse(td("D1"), "contextmenu");
      tid("cell-menu-paste-values").click();
      await idle(1);
      expect(server.edits[0]).toEqual([{ op: "set_range", params: { sheet: 0, top_left: "D1", rows: [[7]] } }]);
      mouse(td("D1"), "contextmenu");
      tid("cell-menu-paste-values").click();
      await vi.waitFor(() => expect(notices()).toContain("請改按 Ctrl+Shift+V"));
      expect(server.edits).toHaveLength(1);
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("pastes without formatting once the copied cells may be elsewhere", async () => {
    await mount();
    await ready();
    select("B1:B2");
    let { data } = clipboard("copy");
    select("5:5");
    mouse(grid(), "contextmenu");
    tid("cell-menu-insert-rows").click();
    await idle(1);
    select("D1");
    clipboard("paste", data);
    await idle(2);
    expect(server.edits[1]!.map(({ op }) => op)).toEqual(["set_range"]);
    expect(notices()).toContain("只貼上內容，不含格式");

    // Pasted over a part of itself, the original formatting is gone.
    select("B1:B2");
    ({ data } = clipboard("copy"));
    select("B2");
    clipboard("paste", data);
    await idle(3);
    expect(server.edits[2]![0]!.op).toBe("copy_formats");
    select("F1");
    clipboard("paste", data);
    await idle(4);
    expect(server.edits[3]!.map(({ op }) => op)).toEqual(["set_range"]);
  });
});
