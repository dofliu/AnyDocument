import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountApp, type MountedApp } from "../src/app";
import { ApiKeyStore } from "../src/config";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

interface Page {
  label: string;
  rotation: number;
}

/** A fake API that keeps a page list and a version history like the real server. */
class FakeServer {
  pages: Page[];
  undoStack: { pages: Page[]; ops: string[] }[] = [];
  redoStack: { pages: Page[]; ops: string[] }[] = [];
  version = 0;
  edits: unknown[] = [];
  calls: string[] = [];
  failEdit: Response | null = null;
  failRenderList = false;
  failPart: number | null = null;
  gate: Promise<void> | null = null;
  annotations: { page: number; op: string; params: Record<string, unknown> }[] = [];
  others: { id: string; filename: string; format: string; labels: string[] }[] = [];
  failParts = false;
  inflight = 0;
  maxInflight = 0;

  constructor(count: number) {
    this.pages = Array.from({ length: count }, (_, i) => ({ label: `P${i + 1}`, rotation: 0 }));
  }

  order(): string {
    return this.pages.map((p) => (p.rotation ? `${p.label}@${p.rotation}` : p.label)).join(" ");
  }

  private result(ops: string[]): Response {
    return json({
      id: "d1",
      version: this.version,
      size: 100,
      operations: ops,
      can_undo: this.undoStack.length > 0,
      can_redo: this.redoStack.length > 0,
      download_url: "/docs/d1/download",
    });
  }

  private apply(op: { op: string; params: Record<string, unknown> }): void {
    if (op.op === "rotate_pages") {
      const pages = (op.params.pages as number[] | undefined) ?? this.pages.map((_, i) => i);
      for (const i of pages) {
        const page = this.pages[i]!;
        this.pages[i] = { ...page, rotation: (page.rotation + (op.params.angle as number)) % 360 };
      }
    } else if (op.op === "reorder_pages") {
      const order = op.params.order as number[];
      this.pages = order.map((i) => this.pages[i]!);
    } else if (op.op === "delete_pages") {
      const drop = new Set(op.params.pages as number[]);
      this.pages = this.pages.filter((_, i) => !drop.has(i));
    } else if (op.op === "insert_blank_page") {
      this.pages.splice(op.params.index as number, 0, { label: "BLANK", rotation: 0 });
    } else if (op.op === "merge") {
      for (const id of op.params.documents as string[]) {
        const other = this.others.find((o) => o.id === id)!;
        this.pages.push(...other.labels.map((label) => ({ label, rotation: 0 })));
      }
    } else if (op.op.startsWith("add_")) {
      this.annotations.push({ page: op.params.page as number, op: op.op, params: op.params });
    } else if (op.op === "remove_annotations") {
      const pages = op.params.pages as number[] | undefined;
      this.annotations = this.annotations.filter((a) => pages !== undefined && !pages.includes(a.page));
    } else throw new Error(`unknown op ${op.op}`);
  }

  async handle(url: string, init?: RequestInit): Promise<Response> {
    const method = init?.method ?? "GET";
    this.calls.push(`${method} ${url}`);
    if (url.endsWith("/health")) return json({ status: "ok", version: "0.1.0", auth_required: false });
    if (url.endsWith("/formats")) return json([]);
    if (/\/docs\/d1$/.test(url)) {
      return json({
        id: "d1",
        filename: "報告.pdf",
        format: "pdf",
        mime: "application/pdf",
        size: 100,
        created: "2026-12-20T00:00:00Z",
        accessed: "2026-12-20T00:00:00Z",
        expires: "2026-12-20T01:00:00Z",
        macros_removed: [],
        macros: [],
        download_url: "/docs/d1/download",
      });
    }
    if (url.endsWith("/api/docs") && method === "GET") {
      return json([
        { id: "d1", filename: "報告.pdf", format: "pdf" },
        ...this.others.map(({ id, filename, format }) => ({ id, filename, format })),
      ]);
    }
    if (url.endsWith("/docs/d1/parts")) {
      if (this.failParts) return json({ error: { code: "corrupt_file", message: "broken parts" } }, 422);
      return json({
        id: "d1",
        format: "pdf",
        count: this.pages.length,
        parts: this.pages.map((p, index) => ({
          kind: "page",
          index,
          name: `Page ${index + 1}`,
          size: [400, 200],
          rotation: p.rotation,
          box: [0, 0, 400, 200],
        })),
      });
    }
    if (url.endsWith("/docs/d1/render")) {
      if (this.failRenderList) return json({ error: { code: "corrupt_file", message: "broken" } }, 422);
      return json({ id: "d1", format: "pdf", unit: "page", count: this.pages.length, formats: ["png"], urls: [] });
    }
    const render = /\/docs\/d1\/render\/(\d+)/.exec(url);
    if (render) {
      this.inflight += 1;
      this.maxInflight = Math.max(this.maxInflight, this.inflight);
      await new Promise((resolve) => setTimeout(resolve, 2));
      this.inflight -= 1;
      if (Number(render[1]) === this.failPart) return json({ error: { code: "corrupt_file", message: "x" } }, 422);
      return new Response(new Uint8Array([1, 2, 3]), { headers: { "Content-Type": "image/png" } });
    }
    if (url.endsWith("/docs/d1/history")) {
      const entry = (s: { ops: string[] }, i: number) => ({ version: i, operations: s.ops, time: "t", size: 1 });
      return json({
        id: "d1",
        version: this.version,
        can_undo: this.undoStack.length > 0,
        can_redo: this.redoStack.length > 0,
        undo: this.undoStack.map(entry),
        redo: this.redoStack.map(entry),
      });
    }
    if (url.endsWith("/docs/d1/edit")) {
      if (this.gate) await this.gate;
      const body = JSON.parse(String(init?.body)) as { operations: { op: string; params: Record<string, unknown> }[] };
      this.edits.push(body.operations);
      if (this.failEdit) return this.failEdit.clone();
      const before = this.pages.map((p) => ({ ...p }));
      for (const op of body.operations) this.apply(op);
      const ops = body.operations.map((o) => o.op);
      this.undoStack.push({ pages: before, ops });
      this.redoStack = [];
      this.version += 1;
      return this.result(ops);
    }
    if (url.endsWith("/docs/d1/undo")) {
      const step = this.undoStack.pop();
      if (!step) return json({ error: { code: "nothing_to_undo", message: "Nothing to undo" } }, 409);
      this.redoStack.push({ pages: this.pages, ops: step.ops });
      this.pages = step.pages;
      this.version -= 1;
      return this.result(step.ops);
    }
    if (url.endsWith("/docs/d1/redo")) {
      const step = this.redoStack.pop();
      if (!step) return json({ error: { code: "nothing_to_redo", message: "Nothing to redo" } }, 409);
      this.undoStack.push({ pages: this.pages, ops: step.ops });
      this.pages = step.pages;
      this.version += 1;
      return this.result(step.ops);
    }
    return json([]);
  }
}

let app: MountedApp | null = null;
let root: HTMLElement;
let server: FakeServer;
let urls = 0;
const revoked: string[] = [];

async function mount(count = 4, hash = "#/docs/d1/pdf"): Promise<void> {
  server = new FakeServer(count);
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => server.handle(String(input), init));
  await new Promise((resolve) => setTimeout(resolve, 10));
  if (window.location.hash !== hash) {
    window.location.hash = hash;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  root = document.createElement("div");
  document.body.append(root);
  app = mountApp(root, { apiBase: "/api", keys: new ApiKeyStore(null), fetch: fetchMock as typeof fetch });
  await vi.waitFor(() => expect(editor().dataset.count).toBe(String(count)));
}

const tid = <T extends HTMLElement = HTMLElement>(id: string): T | null =>
  root.querySelector<T>(`[data-testid="${id}"]`);
const editor = (): HTMLElement => tid("pdf-editor")!;
const tile = (i: number): HTMLElement => tid(`pdf-page-${i}`)!;
const btn = (id: string): HTMLButtonElement => tid<HTMLButtonElement>(id)!;
const grid = (): HTMLElement => tid("pdf-pages")!;
const idle = () => vi.waitFor(() => expect(editor().getAttribute("aria-busy")).toBe("false"));
const clickTile = (i: number, init: MouseEventInit = {}) =>
  tile(i).dispatchEvent(new MouseEvent("click", { bubbles: true, ...init }));
const key = (k: string, init: KeyboardEventInit = {}) =>
  grid().dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...init }));

function dragEvent(type: string, target: Element, clientX = 0): Event {
  const event = new Event(type, { bubbles: true, cancelable: true }) as Event & {
    clientX: number;
    dataTransfer: { setData: () => void; effectAllowed: string; dropEffect: string };
  };
  Object.defineProperty(event, "clientX", { value: clientX });
  Object.defineProperty(event, "dataTransfer", {
    value: { setData: vi.fn(), effectAllowed: "", dropEffect: "" },
  });
  target.dispatchEvent(event);
  return event;
}

beforeEach(() => {
  urls = 0;
  revoked.length = 0;
  URL.createObjectURL = vi.fn(() => `blob:test/${(urls += 1)}`);
  URL.revokeObjectURL = vi.fn((url: string) => {
    revoked.push(url);
  });
});

afterEach(() => {
  app?.destroy();
  app = null;
  root.remove();
  window.location.hash = "";
});

describe("PDF page editor", () => {
  it("shows a tile per page with images and the initial state", async () => {
    await mount(3);
    await vi.waitFor(() => expect(root.querySelectorAll('.page-tile[data-loaded="true"]')).toHaveLength(3));
    expect(server.calls).toContain("GET /api/docs/d1/render/2?size=256");
    // Tiles are rendered one request at a time.
    expect(server.maxInflight).toBe(1);
    expect(server.calls).toContain("GET /api/docs/d1/history");
    expect(tid("pdf-selection")?.textContent).toBe("共 3 頁");
    expect(tid("pdf-version")?.textContent).toBe("版本 0");
    expect(tile(0).getAttribute("aria-label")).toBe("第 1 頁");
    expect(tile(0).getAttribute("draggable")).toBe("true");
    for (const id of ["pdf-undo", "pdf-redo", "pdf-rotate-left", "pdf-rotate-right", "pdf-delete", "pdf-move-earlier", "pdf-move-later", "pdf-select-none"]) {
      expect(btn(id).disabled, id).toBe(true);
    }
    expect(btn("pdf-select-all").disabled).toBe(false);
    expect(tid("viewer")).toBeNull();
  });

  it("selects with plain, Ctrl and Shift clicks, the keyboard and the buttons", async () => {
    await mount(5);
    clickTile(1);
    expect(editor().dataset.selected).toBe("1");
    expect(tile(1).getAttribute("aria-selected")).toBe("true");
    expect(tid("pdf-selection")?.textContent).toBe("已選取 1 頁（共 5 頁）");
    clickTile(3, { ctrlKey: true });
    expect(editor().dataset.selected).toBe("1,3");
    clickTile(4, { shiftKey: true });
    expect(editor().dataset.selected).toBe("3,4");
    key("ArrowLeft");
    expect(editor().dataset.selected).toBe("2");
    key("ArrowRight", { shiftKey: true });
    expect(editor().dataset.selected).toBe("2,3");
    key("a", { ctrlKey: true });
    expect(editor().dataset.selected).toBe("0,1,2,3,4");
    expect(btn("pdf-delete").disabled).toBe(true);
    expect(btn("pdf-delete").title).toBe("無法刪除全部頁面");
    key("Escape");
    expect(editor().dataset.selected).toBe("");
    btn("pdf-select-all").click();
    expect(editor().dataset.selected).toBe("0,1,2,3,4");
    btn("pdf-select-none").click();
    expect(editor().dataset.selected).toBe("");
    // Clicks on the grid background do nothing.
    grid().dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(editor().dataset.selected).toBe("");
  });

  it("rotates the selected pages and keeps them selected", async () => {
    await mount(3);
    clickTile(0);
    clickTile(2, { ctrlKey: true });
    btn("pdf-rotate-right").click();
    await vi.waitFor(() => expect(editor().dataset.version).toBe("1"));
    await idle();
    expect(server.edits).toEqual([[{ op: "rotate_pages", params: { angle: 90, pages: [0, 2] } }]]);
    expect(server.order()).toBe("P1@90 P2 P3@90");
    expect(editor().dataset.selected).toBe("0,2");
    btn("pdf-rotate-left").click();
    await vi.waitFor(() => expect(editor().dataset.version).toBe("2"));
    expect(server.order()).toBe("P1 P2 P3");
    expect(btn("pdf-undo").disabled).toBe(false);
    expect(btn("pdf-undo").title).toBe("復原：旋轉頁面");
  });

  it("deletes the selection, then undoes and redoes", async () => {
    await mount(4);
    clickTile(1);
    clickTile(2, { shiftKey: true });
    btn("pdf-delete").click();
    await vi.waitFor(() => expect(editor().dataset.count).toBe("2"));
    await idle();
    expect(server.order()).toBe("P1 P4");
    expect(tid("pdf-pages")?.children).toHaveLength(2);
    expect(editor().dataset.selected).toBe("1");
    btn("pdf-undo").click();
    await vi.waitFor(() => expect(editor().dataset.count).toBe("4"));
    await idle();
    expect(server.order()).toBe("P1 P2 P3 P4");
    expect(btn("pdf-redo").disabled).toBe(false);
    expect(btn("pdf-redo").title).toBe("重做：刪除頁面");
    key("y", { ctrlKey: true });
    await vi.waitFor(() => expect(editor().dataset.count).toBe("2"));
    await idle();
    key("z", { ctrlKey: true });
    await vi.waitFor(() => expect(editor().dataset.count).toBe("4"));
    await idle();
    key("z", { ctrlKey: true, shiftKey: true });
    await vi.waitFor(() => expect(editor().dataset.count).toBe("2"));
    await idle();
    // Delete key removes the last page selection; the last remaining page cannot be deleted.
    clickTile(1);
    key("Delete");
    await vi.waitFor(() => expect(editor().dataset.count).toBe("1"));
    await idle();
    expect(editor().dataset.selected).toBe("0");
    key("Delete");
    expect(server.edits).toHaveLength(2);
  });

  it("moves pages with the buttons and Alt+arrow keys", async () => {
    await mount(4);
    clickTile(1);
    btn("pdf-move-later").click();
    await vi.waitFor(() => expect(server.order()).toBe("P1 P3 P2 P4"));
    await idle();
    expect(server.edits[0]).toEqual([{ op: "reorder_pages", params: { order: [0, 2, 1, 3] } }]);
    expect(editor().dataset.selected).toBe("2");
    key("ArrowRight", { altKey: true });
    await vi.waitFor(() => expect(server.order()).toBe("P1 P3 P4 P2"));
    await idle();
    expect(editor().dataset.selected).toBe("3");
    expect(btn("pdf-move-later").disabled).toBe(true);
    key("ArrowRight", { altKey: true });
    expect(server.edits).toHaveLength(2);
    btn("pdf-move-earlier").click();
    await vi.waitFor(() => expect(server.order()).toBe("P1 P3 P2 P4"));
    await idle();
    clickTile(0);
    expect(btn("pdf-move-earlier").disabled).toBe(true);
    key("ArrowLeft", { altKey: true });
    expect(server.edits).toHaveLength(3);
  });

  it("reorders pages by drag and drop", async () => {
    await mount(4);
    // Drag page 1 onto the right half of page 3 → it lands after page 3.
    const start = dragEvent("dragstart", tile(0).querySelector("img")!);
    expect(start.defaultPrevented).toBe(false);
    expect(editor().dataset.selected).toBe("0");
    expect(tile(0).classList.contains("dragging")).toBe(true);
    tile(2).getBoundingClientRect = () => ({ left: 100, width: 100 }) as DOMRect;
    const over = dragEvent("dragover", tile(2), 180);
    expect(over.defaultPrevented).toBe(true);
    expect(tile(3).classList.contains("drop-before")).toBe(true);
    dragEvent("drop", tile(2), 180);
    expect(tile(3).classList.contains("drop-before")).toBe(false);
    await vi.waitFor(() => expect(server.order()).toBe("P2 P3 P1 P4"));
    await idle();
    expect(editor().dataset.selected).toBe("2");

    // Drag a multi-selection to the end through the grid background.
    clickTile(0);
    clickTile(1, { ctrlKey: true });
    dragEvent("dragstart", tile(1));
    expect(tile(0).classList.contains("dragging")).toBe(true);
    dragEvent("dragover", grid());
    expect(tile(3).classList.contains("drop-after")).toBe(true);
    dragEvent("drop", grid());
    await vi.waitFor(() => expect(server.order()).toBe("P1 P4 P2 P3"));
    await idle();
    expect(editor().dataset.selected).toBe("2,3");

    // Dropping in place sends nothing; a cancelled drag clears the marks.
    dragEvent("dragstart", tile(0));
    tile(0).getBoundingClientRect = () => ({ left: 0, width: 100 }) as DOMRect;
    dragEvent("drop", tile(0), 10);
    dragEvent("dragstart", tile(1));
    dragEvent("dragend", tile(1));
    expect(root.querySelectorAll(".dragging")).toHaveLength(0);
    // dragover without an active drag is ignored.
    expect(dragEvent("dragover", tile(1)).defaultPrevented).toBe(false);
    expect(server.edits).toHaveLength(2);
  });

  it("reports failed edits and keeps the document", async () => {
    await mount(3);
    server.failEdit = json({ error: { code: "invalid_operation", message: "bad pages" } }, 400);
    clickTile(0);
    btn("pdf-rotate-right").click();
    await vi.waitFor(() => expect(root.querySelector(".notice")?.textContent).toContain("操作失敗：bad pages"));
    await idle();
    expect(editor().dataset.version).toBe("0");
    expect(editor().dataset.count).toBe("3");
  });

  it("ignores actions while a change is running", async () => {
    await mount(3);
    let release!: () => void;
    server.gate = new Promise((resolve) => {
      release = resolve;
    });
    clickTile(0);
    btn("pdf-rotate-right").click();
    await vi.waitFor(() => expect(editor().getAttribute("aria-busy")).toBe("true"));
    expect(btn("pdf-rotate-right").disabled).toBe(true);
    key("Delete");
    expect(dragEvent("dragstart", tile(1)).defaultPrevented).toBe(true);
    release();
    await vi.waitFor(() => expect(editor().dataset.version).toBe("1"));
    await idle();
    expect(server.edits).toHaveLength(1);
  });

  it("marks tiles that fail to render and reports a document that cannot load", async () => {
    await mount(2);
    server.failPart = 1;
    clickTile(0);
    btn("pdf-rotate-right").click();
    await vi.waitFor(() => expect(tile(1)?.dataset.loaded).toBe("error"));
    app?.destroy();
    app = null;
    root.remove();

    server = new FakeServer(0);
    window.location.hash = "#/";
    await mount(0);
    await vi.waitFor(() => expect(tid("pdf-status")?.textContent).toBe("此文件沒有頁面。"));
  });

  it("reports render list errors", async () => {
    window.location.hash = "#/";
    await new Promise((resolve) => setTimeout(resolve, 10));
    server = new FakeServer(2);
    server.failRenderList = true;
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => server.handle(String(input), init));
    window.location.hash = "#/docs/d1/pdf";
    await new Promise((resolve) => setTimeout(resolve, 10));
    root = document.createElement("div");
    document.body.append(root);
    app = mountApp(root, { apiBase: "/api", keys: new ApiKeyStore(null), fetch: fetchMock as typeof fetch });
    await vi.waitFor(() => expect(tid("pdf-status")?.textContent).toContain("無法載入頁面：broken"));
    expect(tid("pdf-status")?.classList.contains("error")).toBe(true);
  });

  it("revokes tile images when rebuilt and when leaving", async () => {
    await mount(2);
    await vi.waitFor(() => expect(root.querySelectorAll('.page-tile[data-loaded="true"]')).toHaveLength(2));
    clickTile(0);
    btn("pdf-rotate-right").click();
    await vi.waitFor(() => expect(revoked).toHaveLength(2));
    await vi.waitFor(() => expect(root.querySelectorAll('.page-tile[data-loaded="true"]')).toHaveLength(2));
    window.location.hash = "#/";
    await vi.waitFor(() => expect(revoked).toHaveLength(4));
  });
});

/** An XMLHttpRequest stand-in answering uploads with `FakeUpload.reply`. */
class FakeUpload {
  static reply: (file: File) => { status: number; body: unknown } = () => ({ status: 500, body: {} });
  status = 0;
  statusText = "";
  responseText = "";
  private listeners: Record<string, (() => void)[]> = {};
  upload = { addEventListener: () => undefined };
  open(): void {}
  setRequestHeader(): void {}
  addEventListener(name: string, fn: () => void): void {
    (this.listeners[name] ??= []).push(fn);
  }
  send(form: FormData): void {
    const file = form.get("file") as File;
    const { status, body } = FakeUpload.reply(file);
    setTimeout(() => {
      this.status = status;
      this.responseText = JSON.stringify(body);
      for (const fn of this.listeners.load ?? []) fn();
    }, 1);
  }
}

const notice = (): string => root.querySelector(".notice")?.textContent ?? "";
const panel = (): HTMLElement => tid("pdf-annot-panel")!;

/** Make the annotator image a 400×200 box at (100, 50) so mouse positions map to fractions. */
function layoutImage(): void {
  tid("pdf-annot-image")!.getBoundingClientRect = () =>
    ({ left: 100, top: 50, width: 400, height: 200, right: 500, bottom: 250, x: 100, y: 50 }) as DOMRect;
}

/** Drag on the annotator image from (x0, y0) to (x1, y1) in image pixels. */
function draw(x0: number, y0: number, x1 = x0, y1 = y0): void {
  const at = (x: number, y: number): MouseEventInit => ({ bubbles: true, cancelable: true, clientX: 100 + x, clientY: 50 + y, button: 0 });
  tid("pdf-annot-stage")!.dispatchEvent(new MouseEvent("mousedown", at(x0, y0)));
  window.dispatchEvent(new MouseEvent("mousemove", at((x0 + x1) / 2, (y0 + y1) / 2)));
  window.dispatchEvent(new MouseEvent("mouseup", at(x1, y1)));
}

async function openAnnotator(page: number): Promise<void> {
  clickTile(page);
  btn("pdf-annotate").click();
  await vi.waitFor(() => expect(panel().dataset.loaded).toBe("true"));
  layoutImage();
}

describe("PDF editor: blank pages, merging and annotations", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("inserts a blank page before the selection or at the end", async () => {
    await mount(2);
    expect(btn("pdf-insert-blank").disabled).toBe(false);
    btn("pdf-insert-blank").click();
    await vi.waitFor(() => expect(editor().dataset.count).toBe("3"));
    await idle();
    expect(server.order()).toBe("P1 P2 BLANK");
    expect(editor().dataset.selected).toBe("2");
    clickTile(1);
    btn("pdf-insert-blank").click();
    await vi.waitFor(() => expect(editor().dataset.count).toBe("4"));
    await idle();
    expect(server.order()).toBe("P1 BLANK P2 BLANK");
    expect(server.edits.at(-1)).toEqual([{ op: "insert_blank_page", params: { index: 1 } }]);
    expect(btn("pdf-undo").title).toBe("復原：插入空白頁");
  });

  it("merges other PDF sessions chosen from the list", async () => {
    await mount(1);
    server.others = [
      { id: "d2", filename: "附件.pdf", format: "pdf", labels: ["Q1", "Q2"] },
      { id: "d3", filename: "表格.xlsx", format: "xlsx", labels: [] },
      { id: "d4", filename: "封底.pdf", format: "pdf", labels: ["R1"] },
    ];
    expect(tid("pdf-merge-panel")!.hidden).toBe(true);
    btn("pdf-merge").click();
    await vi.waitFor(() => expect(tid("pdf-merge-option-d2")).not.toBeNull());
    expect(tid("pdf-merge-panel")!.hidden).toBe(false);
    expect(tid("pdf-merge-option-d1")).toBeNull();
    expect(tid("pdf-merge-option-d3")).toBeNull();
    expect(tid("pdf-merge-list")!.textContent).toContain("附件.pdf");
    expect(btn("pdf-merge-apply").disabled).toBe(true);
    for (const id of ["d4", "d2"]) {
      const box = tid<HTMLInputElement>(`pdf-merge-option-${id}`)!;
      box.checked = true;
      box.dispatchEvent(new Event("change"));
    }
    expect(btn("pdf-merge-apply").disabled).toBe(false);
    btn("pdf-merge-apply").click();
    await vi.waitFor(() => expect(editor().dataset.count).toBe("4"));
    await idle();
    expect(server.edits.at(-1)).toEqual([{ op: "merge", params: { documents: ["d2", "d4"] } }]);
    expect(server.order()).toBe("P1 Q1 Q2 R1");
    expect(tid("pdf-merge-panel")!.hidden).toBe(true);
    expect(notice()).toBe("已合併 2 份文件");
  });

  it("uploads PDFs to merge and rejects other files", async () => {
    await mount(1);
    vi.stubGlobal("XMLHttpRequest", FakeUpload);
    FakeUpload.reply = (file) => {
      if (file.name === "壞.pdf") return { status: 422, body: { error: { code: "corrupt_file", message: "bad pdf" } } };
      if (file.name.endsWith(".pdf")) {
        server.others.push({ id: "u1", filename: file.name, format: "pdf", labels: ["U1"] });
        return { status: 201, body: { id: "u1", filename: file.name, format: "pdf" } };
      }
      return { status: 201, body: { id: "u2", filename: file.name, format: "txt" } };
    };
    btn("pdf-merge").click();
    await vi.waitFor(() => expect(tid("pdf-merge-panel")!.textContent).toContain("沒有其他 PDF 文件"));
    const input = tid<HTMLInputElement>("pdf-merge-file")!;
    const upload = async (file: File) => {
      Object.defineProperty(input, "files", { value: [file], configurable: true });
      input.dispatchEvent(new Event("change"));
      await new Promise((resolve) => setTimeout(resolve, 20));
    };
    await upload(new File(["x"], "說明.txt"));
    expect(notice()).toBe("「說明.txt」不是 PDF，無法合併");
    await upload(new File(["x"], "壞.pdf"));
    expect(notice()).toContain("上傳失敗：bad pdf");
    await upload(new File(["%PDF"], "新增.pdf"));
    await vi.waitFor(() => expect(tid<HTMLInputElement>("pdf-merge-option-u1")?.checked).toBe(true));
    // Uploading the same session again keeps a single entry.
    await upload(new File(["%PDF"], "新增.pdf"));
    expect(root.querySelectorAll('[data-testid="pdf-merge-option-u1"]')).toHaveLength(1);
    btn("pdf-merge-apply").click();
    await vi.waitFor(() => expect(server.order()).toBe("P1 U1"));
    await idle();
    // The cancel button closes the panel.
    btn("pdf-merge").click();
    await vi.waitFor(() => expect(tid("pdf-merge-panel")!.hidden).toBe(false));
    btn("pdf-merge-cancel").click();
    expect(tid("pdf-merge-panel")!.hidden).toBe(true);
  });

  it("reports when the session list cannot be loaded", async () => {
    await mount(1);
    const original = server.handle.bind(server);
    server.handle = async (url, init) =>
      url.endsWith("/api/docs") ? json({ error: { code: "x", message: "list down" } }, 500) : original(url, init);
    btn("pdf-merge").click();
    await vi.waitFor(() => expect(tid("pdf-merge-panel")!.textContent).toContain("無法載入文件清單：list down"));
  });

  it("opens the annotator for one selected page and draws a highlight", async () => {
    await mount(3);
    expect(btn("pdf-annotate").disabled).toBe(true);
    clickTile(0);
    clickTile(1, { ctrlKey: true });
    expect(btn("pdf-annotate").disabled).toBe(true);
    await openAnnotator(1);
    expect(panel().hidden).toBe(false);
    expect(panel().dataset.page).toBe("1");
    expect(panel().textContent).toContain("註解：第 2 頁");
    expect(server.calls).toContain("GET /api/docs/d1/render/1?size=900");
    expect(tid("pdf-annot-tool-highlight")!.getAttribute("aria-pressed")).toBe("true");
    expect(tid<HTMLInputElement>("pdf-annot-color")!.value).toBe("#ffff00");
    // Drag from (40, 20) to (200, 60) on a 400×200 image of a 400×200 pt page.
    draw(200, 60, 40, 20);
    await vi.waitFor(() => expect(server.annotations).toHaveLength(1));
    await idle();
    expect(server.edits.at(-1)).toEqual([
      { op: "add_highlight", params: { page: 1, rects: [[40, 140, 200, 180]], color: "FFFF00" } },
    ]);
    expect(tid("pdf-annot-draft")!.hidden).toBe(true);
    await vi.waitFor(() => expect(panel().dataset.loaded).toBe("true"));
    expect(btn("pdf-undo").title).toBe("復原：加入螢光標記");
  });

  it("adds notes, free-text boxes, rectangles and stamps", async () => {
    await mount(2);
    await openAnnotator(0);
    tid("pdf-annot-tool-text")!.click();
    expect(tid("pdf-annot-text")!.hidden).toBe(false);
    expect(tid("pdf-annot-stamp")!.hidden).toBe(true);
    // Without text nothing is sent.
    draw(100, 100);
    expect(notice()).toBe("請先輸入註解文字");
    expect(server.edits).toHaveLength(0);
    tid<HTMLInputElement>("pdf-annot-text")!.value = "請確認";
    draw(100, 100);
    await vi.waitFor(() => expect(server.annotations).toHaveLength(1));
    await idle();
    expect(server.annotations[0]!.params).toEqual({ page: 0, text: "請確認", point: [100, 100], color: "000000" });
    await vi.waitFor(() => expect(panel().dataset.loaded).toBe("true"));
    layoutImage();
    draw(0, 0, 100, 50);
    await vi.waitFor(() => expect(server.annotations).toHaveLength(2));
    await idle();
    expect(server.annotations[1]!.params.rect).toEqual([0, 150, 100, 200]);

    await vi.waitFor(() => expect(panel().dataset.loaded).toBe("true"));
    layoutImage();
    tid("pdf-annot-tool-rectangle")!.click();
    expect(tid<HTMLInputElement>("pdf-annot-color")!.value).toBe("#ff0000");
    draw(0, 0, 400, 200);
    await vi.waitFor(() => expect(server.annotations).toHaveLength(3));
    await idle();
    expect(server.annotations[2]).toMatchObject({ op: "add_rectangle", params: { rect: [0, 0, 400, 200] } });

    await vi.waitFor(() => expect(panel().dataset.loaded).toBe("true"));
    layoutImage();
    tid("pdf-annot-tool-stamp")!.click();
    expect(tid("pdf-annot-stamp")!.hidden).toBe(false);
    tid<HTMLSelectElement>("pdf-annot-stamp")!.value = "DRAFT";
    draw(0, 0);
    await vi.waitFor(() => expect(server.annotations).toHaveLength(4));
    await idle();
    expect(server.annotations[3]).toMatchObject({
      op: "add_stamp",
      params: { label: "DRAFT", rect: [0, 184, 120, 200], color: "CC0000" },
    });
  });

  it("maps positions on a rotated page through its rotation", async () => {
    await mount(1);
    clickTile(0);
    btn("pdf-rotate-right").click();
    await vi.waitFor(() => expect(editor().dataset.version).toBe("1"));
    await idle();
    await openAnnotator(0);
    tid("pdf-annot-tool-rectangle")!.click();
    // Rotated 90°: the top-left of the image is the bottom-left of the page box.
    draw(0, 0, 40, 20);
    await vi.waitFor(() => expect(server.annotations).toHaveLength(1));
    expect(server.annotations[0]!.params.rect).toEqual([0, 0, 40, 20]);
  });

  it("opens on double click, closes with Escape and ignores other buttons", async () => {
    await mount(2);
    tile(1).dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    await vi.waitFor(() => expect(panel().dataset.loaded).toBe("true"));
    expect(editor().dataset.selected).toBe("1");
    layoutImage();
    tid("pdf-annot-stage")!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 2, clientX: 150, clientY: 60 }));
    expect(tid("pdf-annot-draft")!.hidden).toBe(true);
    // Without a layout (zero-sized image) nothing is drawn.
    tid("pdf-annot-image")!.getBoundingClientRect = () => ({ left: 0, top: 0, width: 0, height: 0 }) as DOMRect;
    tid("pdf-annot-stage")!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }));
    expect(tid("pdf-annot-draft")!.hidden).toBe(true);
    panel().dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    expect(panel().hidden).toBe(true);
    expect(revoked).toContain("blob:test/3");
    // Double-clicking the grid background does nothing.
    grid().dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    expect(panel().hidden).toBe(true);
  });

  it("closes the annotator when its page is deleted and opening merge closes it", async () => {
    await mount(3);
    await openAnnotator(2);
    btn("pdf-delete").click();
    await vi.waitFor(() => expect(editor().dataset.count).toBe("2"));
    await vi.waitFor(() => expect(panel().hidden).toBe(true));
    await idle();
    await openAnnotator(0);
    btn("pdf-merge").click();
    expect(panel().hidden).toBe(true);
    await vi.waitFor(() => expect(tid("pdf-merge-panel")!.hidden).toBe(false));
    await openAnnotator(1);
    expect(tid("pdf-merge-panel")!.hidden).toBe(true);
    btn("pdf-annot-close").click();
    expect(panel().hidden).toBe(true);
  });

  it("reports pages whose geometry cannot be loaded", async () => {
    await mount(1);
    server.failParts = true;
    clickTile(0);
    btn("pdf-annotate").click();
    await vi.waitFor(() => expect(panel().dataset.loaded).toBe("error"));
    expect(notice()).toContain("無法載入頁面：broken parts");
    layoutImage();
    draw(10, 10, 50, 50);
    expect(server.edits).toHaveLength(0);
  });

  it("removes the annotations of the selected pages", async () => {
    await mount(3);
    server.annotations = [
      { page: 0, op: "add_highlight", params: {} },
      { page: 2, op: "add_stamp", params: {} },
    ];
    expect(btn("pdf-remove-annotations").disabled).toBe(true);
    clickTile(2);
    btn("pdf-remove-annotations").click();
    await vi.waitFor(() => expect(editor().dataset.version).toBe("1"));
    await idle();
    expect(server.edits.at(-1)).toEqual([{ op: "remove_annotations", params: { pages: [2] } }]);
    expect(server.annotations.map((a) => a.page)).toEqual([0]);
    expect(notice()).toBe("已移除註解");
    expect(btn("pdf-undo").title).toBe("復原：移除註解");
  });
});
