import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountApp, type MountedApp } from "../src/app";
import { ApiKeyStore } from "../src/config";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function doc(id: string, filename: string, format: string): Record<string, unknown> {
  return {
    id,
    filename,
    format,
    mime: "application/octet-stream",
    size: 2048,
    created: "2026-12-17T00:00:00Z",
    accessed: "2026-12-17T00:00:00Z",
    expires: "2026-12-17T01:00:00Z",
    macros_removed: [],
    macros: [],
    download_url: `/docs/${id}/download`,
  };
}

interface Fixture {
  format?: string;
  unit?: string;
  count?: number;
  text?: string;
  total?: number;
  renderError?: Response;
  textError?: Response;
  failPart?: number;
}

let app: MountedApp | null = null;
let root: HTMLElement;
let urls = 0;
const revoked: string[] = [];

async function mount(fixture: Fixture, hash = "#/docs/d1/viewer", key: string | null = null): Promise<string[]> {
  const calls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push(url);
    const headers = (init?.headers ?? {}) as Record<string, string>;
    if (key && headers["X-API-Key"] !== key) return json({ error: { code: "unauthorized", message: "key" } }, 401);
    if (url.endsWith("/health")) return json({ status: "ok", version: "0.1.0", auth_required: false });
    if (url.endsWith("/formats")) return json([]);
    if (/\/docs\/d1$/.test(url)) return json(doc("d1", "報告.pdf", fixture.format ?? "pdf"));
    if (url.endsWith("/docs/d1/render")) {
      if (fixture.renderError) return fixture.renderError.clone();
      const count = fixture.count ?? 3;
      return json({ id: "d1", format: "pdf", unit: fixture.unit ?? "page", count, formats: ["png"], urls: [] });
    }
    const render = /\/docs\/d1\/render\/(\d+)/.exec(url);
    if (render) {
      if (Number(render[1]) === fixture.failPart) {
        return json({ error: { code: "corrupt_file", message: "broken page" } }, 422);
      }
      return new Response(new Uint8Array([1, 2, 3]), { headers: { "Content-Type": "image/png" } });
    }
    if (url.includes("/docs/d1/text")) {
      if (fixture.textError) return fixture.textError.clone();
      const text = fixture.text ?? "第一頁 AnyDocument\n第二頁 anydocument 中文\n";
      return json({
        id: "d1",
        format: "pdf",
        text,
        offset: 0,
        length: text.length,
        total: fixture.total ?? text.length,
        truncated: (fixture.total ?? text.length) > text.length,
      });
    }
    return json([]);
  });
  // Let pending hashchange events fire before mounting, so the view renders once.
  await new Promise((resolve) => setTimeout(resolve, 10));
  if (window.location.hash !== hash) {
    window.location.hash = hash;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  root = document.createElement("div");
  document.body.append(root);
  const keys = new ApiKeyStore(null);
  if (key) keys.set(key);
  app = mountApp(root, { apiBase: "/api", keys, fetch: fetchMock as typeof fetch });
  return calls;
}

const tid = <T extends HTMLElement = HTMLElement>(id: string): T | null =>
  root.querySelector<T>(`[data-testid="${id}"]`);
const click = (id: string): void => tid(id)!.click();
const pageImage = (): HTMLImageElement => tid<HTMLImageElement>("page-image")!;
const viewer = (): HTMLElement => tid("viewer")!;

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

describe("generic viewer", () => {
  it("renders the first page, the page count and thumbnails", async () => {
    const calls = await mount({ count: 3 });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    expect(viewer().dataset.unit).toBe("page");
    expect(viewer().dataset.count).toBe("3");
    expect(tid("page-count")?.textContent).toBe("/ 3");
    expect(tid<HTMLInputElement>("page-input")?.value).toBe("1");
    expect(pageImage().dataset.part).toBe("0");
    expect(pageImage().alt).toBe("第 1 頁");
    expect(pageImage().src).toMatch(/^blob:test\//);
    expect(tid<HTMLButtonElement>("page-prev")?.disabled).toBe(true);
    expect(tid<HTMLButtonElement>("page-next")?.disabled).toBe(false);
    expect(calls).toContain("/api/docs/d1/render/0?size=1024");
    await vi.waitFor(() => expect(root.querySelectorAll('[data-loaded="true"]')).toHaveLength(3));
    expect(calls).toContain("/api/docs/d1/render/2?size=160");
    expect(tid("thumb-0")?.getAttribute("aria-current")).toBe("page");
    expect(tid("thumbnails")?.hidden).toBe(false);
    expect(tid("text-pane")?.hidden).toBe(true);
  });

  it("navigates with buttons, the page box, thumbnails and the keyboard", async () => {
    await mount({ count: 3 });
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("0"));
    click("page-next");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("1"));
    expect(tid("thumb-1")?.getAttribute("aria-current")).toBe("page");
    expect(tid("thumb-0")?.hasAttribute("aria-current")).toBe(false);
    click("page-prev");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("0"));

    const input = tid<HTMLInputElement>("page-input")!;
    input.value = "3";
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("2"));
    expect(tid<HTMLButtonElement>("page-next")?.disabled).toBe(true);
    input.value = "abc";
    input.dispatchEvent(new Event("change"));
    expect(input.value).toBe("3");

    click("thumb-1");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("1"));

    const stage = tid("stage")!;
    const key = (k: string) => stage.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
    key("End");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("2"));
    key("Home");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("0"));
    key("ArrowRight");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("1"));
    key("PageUp");
    await vi.waitFor(() => expect(pageImage().dataset.part).toBe("0"));
    // Keys typed into inputs are not navigation.
    tid("search-input")!.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true }));
    await new Promise((r) => setTimeout(r, 20));
    expect(pageImage().dataset.part).toBe("0");
  });

  it("zooms in steps, re-rendering at a larger size, and resets", async () => {
    const calls = await mount({ count: 1 });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    expect(tid("thumbnails")?.hidden).toBe(true);
    expect(tid("zoom-level")?.textContent).toBe("100%");
    click("zoom-in");
    await vi.waitFor(() => expect(pageImage().dataset.size).toBe("1024"));
    expect(tid("zoom-level")?.textContent).toBe("125%");
    click("zoom-in");
    click("zoom-in");
    await vi.waitFor(() => expect(tid("zoom-level")?.textContent).toBe("200%"));
    await vi.waitFor(() => expect(pageImage().dataset.size).toBe("1792"));
    expect(calls).toContain("/api/docs/d1/render/0?size=1792");
    expect(viewer().dataset.zoom).toBe("2");
    click("zoom-out");
    await vi.waitFor(() => expect(tid("zoom-level")?.textContent).toBe("150%"));
    click("zoom-reset");
    await vi.waitFor(() => expect(tid("zoom-level")?.textContent).toBe("100%"));
    // Back at 100 % the cached 1024 px image is reused.
    expect(calls.filter((c) => c === "/api/docs/d1/render/0?size=1024")).toHaveLength(1);
    tid("stage")!.dispatchEvent(new KeyboardEvent("keydown", { key: "+", bubbles: true }));
    await vi.waitFor(() => expect(tid("zoom-level")?.textContent).toBe("125%"));
    tid("stage")!.dispatchEvent(new KeyboardEvent("keydown", { key: "-", bubbles: true }));
    await vi.waitFor(() => expect(tid("zoom-level")?.textContent).toBe("100%"));
  });

  it("toggles fit-width mode", async () => {
    await mount({ count: 1 });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    click("zoom-fit");
    expect(tid("zoom-fit")?.getAttribute("aria-pressed")).toBe("true");
    click("zoom-fit");
    expect(tid("zoom-fit")?.getAttribute("aria-pressed")).toBe("false");
    click("zoom-fit");
    click("zoom-in");
    await vi.waitFor(() => expect(tid("zoom-fit")?.getAttribute("aria-pressed")).toBe("false"));
  });

  it("searches the text and steps through the matches", async () => {
    await mount({ count: 2 });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    const input = tid<HTMLInputElement>("search-input")!;
    input.value = "anydocument";
    tid("search-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(tid("search-status")?.textContent).toBe("第 1 / 2 筆"));
    expect(tid("text-pane")?.hidden).toBe(false);
    expect(tid("text-toggle")?.getAttribute("aria-pressed")).toBe("true");
    const marks = [...root.querySelectorAll("mark")];
    expect(marks.map((m) => m.textContent)).toEqual(["AnyDocument", "anydocument"]);
    expect(tid("search-current")?.dataset.match).toBe("0");
    click("search-next");
    expect(tid("search-status")?.textContent).toBe("第 2 / 2 筆");
    expect(tid("search-current")?.dataset.match).toBe("1");
    click("search-next");
    expect(tid("search-status")?.textContent).toBe("第 1 / 2 筆");
    click("search-prev");
    expect(tid("search-status")?.textContent).toBe("第 2 / 2 筆");
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", shiftKey: true }));
    expect(tid("search-status")?.textContent).toBe("第 1 / 2 筆");

    input.value = "不存在";
    tid("search-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(tid("search-status")?.textContent).toBe("找不到「不存在」"));
    expect(root.querySelectorAll("mark")).toHaveLength(0);
    expect(tid<HTMLButtonElement>("search-next")?.disabled).toBe(true);

    input.value = "  ";
    tid("search-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(tid("search-status")?.textContent).toBe(""));
    // The text is fetched once and reused.
    expect(tid("text-body")?.textContent).toContain("第二頁");
  });

  it("never interprets document text as markup", async () => {
    await mount({ count: 1, text: "<img src=x onerror=alert(1)> <b>粗體</b>" });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    const input = tid<HTMLInputElement>("search-input")!;
    input.value = "<b>";
    tid("search-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(tid("search-status")?.textContent).toBe("第 1 / 1 筆"));
    expect(tid("text-body")?.querySelector("img, b")).toBeNull();
    expect(tid("search-current")?.textContent).toBe("<b>");
  });

  it("toggles the text pane and reports truncated or empty text", async () => {
    await mount({ count: 1, text: "abc", total: 5_000_000 });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    click("text-toggle");
    await vi.waitFor(() => expect(tid("text-note")?.textContent).toContain("僅顯示前 3 字"));
    click("text-toggle");
    expect(tid("text-pane")?.hidden).toBe(true);
    app?.destroy();
    root.remove();
    await mount({ count: 1, text: "" });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    click("text-toggle");
    await vi.waitFor(() => expect(tid("text-note")?.textContent).toBe("此文件沒有可擷取的文字。"));
  });

  it("opens the text pane first in the text view", async () => {
    await mount({ count: 1, format: "txt", unit: "preview" }, "#/docs/d1/text");
    await vi.waitFor(() => expect(tid("text-note")?.textContent).toMatch(/^共 \d+ 字$/));
    expect(tid("text-pane")?.hidden).toBe(false);
    expect(tid("text-body")?.textContent).toContain("AnyDocument");
    await vi.waitFor(() => expect(pageImage().alt).toBe("第 1 預覽"));
  });

  it("falls back to the text when the document cannot be rendered", async () => {
    await mount({
      renderError: json({ error: { code: "external_tool_missing", message: "LibreOffice is not installed" } }, 501),
    });
    await vi.waitFor(() => expect(tid("viewer-status")?.textContent).toContain("無法渲染此文件"));
    expect(tid("viewer-status")?.textContent).toContain("HTTP 501");
    expect(tid("viewer-status")?.classList.contains("error")).toBe(true);
    expect(tid("text-pane")?.hidden).toBe(false);
    expect(tid<HTMLButtonElement>("zoom-in")?.disabled).toBe(true);
    expect(tid("thumbnails")?.hidden).toBe(true);
  });

  it("reports pages that fail to render and text that fails to load", async () => {
    await mount({ count: 2, failPart: 1, textError: json({ error: { code: "corrupt_file", message: "bad" } }, 422) });
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    click("page-next");
    await vi.waitFor(() => expect(tid("viewer-status")?.textContent).toContain("無法渲染第 2 頁"));
    expect(pageImage().hidden).toBe(true);
    const input = tid<HTMLInputElement>("search-input")!;
    input.value = "x";
    tid("search-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(tid("search-status")?.textContent).toBe("無法搜尋"));
    expect(tid("text-note")?.textContent).toContain("無法取得文字");
  });

  it("handles documents without render units", async () => {
    await mount({ count: 0 });
    await vi.waitFor(() => expect(tid("viewer-status")?.textContent).toBe("此文件沒有可顯示的頁面。"));
    expect(tid("page-count")?.textContent).toBe("/ 0");
    expect(tid<HTMLButtonElement>("page-next")?.disabled).toBe(true);
  });

  it("sends the API key with image requests and revokes object URLs on leave", async () => {
    const calls = await mount({ count: 2 }, "#/docs/d1/viewer", "secret-key-12345");
    await vi.waitFor(() => expect(pageImage().hidden).toBe(false));
    await vi.waitFor(() => expect(root.querySelectorAll('[data-loaded="true"]')).toHaveLength(2));
    // The mock answers 401 without the key, so these renders carried it.
    expect(calls.filter((c) => c.includes("/render/"))).toHaveLength(3);
    const created = urls;
    expect(created).toBe(3);
    window.location.hash = "#/";
    await vi.waitFor(() => expect(revoked).toHaveLength(created));
  });

  it("shows a placeholder with a viewer hint for editors not built yet", async () => {
    await mount({ count: 1, format: "xlsx" }, "#/docs/d1/spreadsheet");
    await vi.waitFor(() => expect(tid("view-host")?.textContent).toContain("將於 T113 實作"));
    expect(tid("view-host")?.textContent).toContain("檢視器");
    expect(tid("viewer")).toBeNull();
  });
});
