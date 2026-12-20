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
