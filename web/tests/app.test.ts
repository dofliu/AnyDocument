import { afterEach, describe, expect, it, vi } from "vitest";
import { mountApp, type MountedApp } from "../src/app";
import { ApiKeyStore } from "../src/config";

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const HEALTH = { status: "ok", version: "0.1.0", auth_required: false };
const FORMATS = [
  { format: "pdf", extensions: ["pdf"], mime_types: [], capabilities: [] },
  { format: "xlsx", extensions: ["xlsx"], mime_types: [], capabilities: [] },
];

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

let app: MountedApp | null = null;
let root: HTMLElement;

function mount(handler: Handler, keys = new ApiKeyStore(null)): { calls: [string, string][] } {
  const calls: [string, string][] = [];
  const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    calls.push([init?.method ?? "GET", String(url)]);
    return handler(String(url), init ?? {});
  });
  root = document.createElement("div");
  document.body.append(root);
  app = mountApp(root, { apiBase: "/api", keys, fetch: fetchMock as typeof fetch });
  return { calls };
}

const q = <T extends Element = HTMLElement>(selector: string): T | null => root.querySelector<T>(selector);
const tid = <T extends Element = HTMLElement>(id: string): T | null => q<T>(`[data-testid="${id}"]`);

afterEach(() => {
  app?.destroy();
  app = null;
  root.remove();
  window.location.hash = "";
});

describe("home view", () => {
  it("shows the server version and the document list, newest first", async () => {
    window.location.hash = "#/";
    const docs = [doc("a1", "舊.pdf", "pdf"), doc("b2", "新<b>.xlsx", "xlsx")];
    mount((url) => {
      if (url.endsWith("/health")) return json(HEALTH);
      if (url.endsWith("/formats")) return json(FORMATS);
      if (url.endsWith("/docs")) return json(docs);
      return json({ error: { code: "not_found", message: "?" } }, 404);
    });
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toBe("共 2 份文件"));
    expect(tid("server-status")?.textContent).toBe("伺服器 v0.1.0");
    expect(tid("api-key-form")?.hidden).toBe(true);
    const rows = [...root.querySelectorAll<HTMLTableRowElement>("tbody tr")];
    expect(rows.map((r) => r.dataset.docId)).toEqual(["b2", "a1"]);
    // File names are text, never markup.
    expect(rows[0]?.querySelector("b")).toBeNull();
    expect(rows[0]?.querySelector("a")?.textContent).toBe("新<b>.xlsx");
    expect(rows[0]?.querySelector("a")?.getAttribute("href")).toBe("#/docs/b2");
    expect(rows[0]?.textContent).toContain("試算表");
    expect(rows[1]?.textContent).toContain("2.0 KB");
    await vi.waitFor(() => expect(tid<HTMLInputElement>("file-input")?.accept).toBe(".pdf,.xlsx"));
  });

  it("shows an empty state", async () => {
    mount((url) => (url.endsWith("/docs") ? json([]) : url.endsWith("/formats") ? json([]) : json(HEALTH)));
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toBe("尚無文件，請先上傳。"));
    expect(tid("doc-table")?.hidden).toBe(true);
  });

  it("asks for an API key on 401 and retries with it", async () => {
    const keys = new ApiKeyStore(null);
    const { calls } = mount((url, init) => {
      const key = (init.headers as Record<string, string> | undefined)?.["X-API-Key"];
      if (key !== "secret-key-0123456789") {
        return json({ error: { code: "unauthorized", message: "Missing or invalid API key" } }, 401);
      }
      if (url.endsWith("/health")) return json({ ...HEALTH, auth_required: true });
      if (url.endsWith("/docs")) return json([]);
      return json([]);
    }, keys);
    await vi.waitFor(() => expect(tid("server-status")?.textContent).toBe("需要 API 金鑰"));
    expect(tid("api-key-form")?.hidden).toBe(false);
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toContain("unauthorized"));
    tid<HTMLInputElement>("api-key-input")!.value = "secret-key-0123456789";
    tid<HTMLFormElement>("api-key-form")!.requestSubmit();
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toBe("尚無文件，請先上傳。"));
    expect(tid("server-status")?.textContent).toBe("伺服器 v0.1.0");
    expect(tid("api-key-form")?.hidden).toBe(false);
    expect(keys.get()).toBe("secret-key-0123456789");
    expect(calls.length).toBeGreaterThan(3);
  });

  it("reports an unreachable server", async () => {
    mount(() => {
      throw new TypeError("Failed to fetch");
    });
    await vi.waitFor(() => expect(tid("server-status")?.textContent).toBe("無法連線伺服器：Failed to fetch"));
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toContain("無法取得文件清單"));
  });

  it("deletes a document after confirmation", async () => {
    let docs = [doc("a1", "a.pdf", "pdf")];
    const { calls } = mount((url, init) => {
      if (init.method === "DELETE") {
        docs = [];
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/docs")) return json(docs);
      if (url.endsWith("/formats")) return json(FORMATS);
      return json(HEALTH);
    });
    await vi.waitFor(() => expect(tid("delete-doc")).not.toBeNull());
    const button = tid<HTMLButtonElement>("delete-doc")!;
    button.click();
    expect(button.textContent).toBe("確認刪除");
    expect(calls.some(([m]) => m === "DELETE")).toBe(false);
    button.click();
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toBe("尚無文件，請先上傳。"));
    expect(calls).toContainEqual(["DELETE", "/api/docs/a1"]);
  });

  it("notifies when a delete fails", async () => {
    mount((url, init) => {
      if (init.method === "DELETE") return json({ error: { code: "not_found", message: "gone" } }, 404);
      if (url.endsWith("/docs")) return json([doc("a1", "a.pdf", "pdf")]);
      return json(HEALTH);
    });
    await vi.waitFor(() => expect(tid("delete-doc")).not.toBeNull());
    tid<HTMLButtonElement>("delete-doc")!.click();
    tid<HTMLButtonElement>("delete-doc")!.click();
    await vi.waitFor(() => expect(tid("notice")?.hidden).toBe(false));
    expect(tid("notice")?.textContent).toBe("刪除失敗：gone（not_found，HTTP 404）");
    expect(tid("notice")?.dataset.kind).toBe("error");
    expect(tid<HTMLButtonElement>("delete-doc")?.disabled).toBe(false);
  });
});

describe("document view (format routing)", () => {
  function serve(docs: Record<string, unknown>[]): Handler {
    return (url) => {
      if (url.endsWith("/health")) return json(HEALTH);
      if (url.endsWith("/formats")) return json(FORMATS);
      const match = /\/docs\/([^/]+)$/.exec(url);
      if (match) {
        const found = docs.find((d) => d.id === decodeURIComponent(match[1]!));
        return found ? json(found) : json({ error: { code: "not_found", message: "No document" } }, 404);
      }
      return json(docs);
    };
  }

  it.each([
    ["p1", "a.pdf", "pdf", "pdf"],
    ["x1", "b.xlsx", "xlsx", "spreadsheet"],
    ["d1", "c.docx", "docx", "document"],
    ["s1", "d.pptx", "pptx", "presentation"],
    ["c1", "e.dxf", "dxf", "cad"],
    ["i1", "f.png", "png", "image"],
    ["t1", "g.md", "markdown", "text"],
    ["e1", "h.epub", "epub", "viewer"],
  ])("routes %s (%s) to the %s view", async (id, filename, format, view) => {
    window.location.hash = `#/docs/${id}`;
    mount(serve([doc(id, filename, format)]));
    await vi.waitFor(() => expect(tid("workspace")?.dataset.view).toBe(view));
    expect(window.location.hash).toBe(`#/docs/${id}/${view}`);
    expect(tid("doc-title")?.textContent).toBe(filename);
    expect(tid("doc-format")?.textContent).toBe(format.toUpperCase());
    expect(tid(`view-tab-${view}`)?.getAttribute("aria-current")).toBe("page");
    if (["image", "text", "viewer"].includes(view)) {
      // Served by the generic viewer (T111).
      expect(tid("viewer")).not.toBeNull();
      expect(tid("text-pane")?.hidden).toBe(view !== "text");
    } else if (view === "pdf") {
      // Served by the PDF page editor (T112a).
      expect(tid("pdf-editor")).not.toBeNull();
      expect(tid("viewer")).toBeNull();
    } else if (view === "spreadsheet") {
      // Served by the spreadsheet view (T113).
      expect(tid("spreadsheet")).not.toBeNull();
      expect(tid("viewer")).toBeNull();
    } else {
      expect(tid("viewer")).toBeNull();
      expect(tid("view-host")?.textContent).toMatch(/將於 T11\d 實作/);
    }
  });

  it("offers the generic viewer next to the routed view", async () => {
    window.location.hash = "#/docs/p1/viewer";
    mount(serve([doc("p1", "a.pdf", "pdf")]));
    await vi.waitFor(() => expect(tid("workspace")?.dataset.view).toBe("viewer"));
    expect(tid("view-tab-pdf")).not.toBeNull();
    expect(tid("view-tab-viewer")?.classList.contains("active")).toBe(true);
  });

  it("keeps an explicitly requested view", async () => {
    window.location.hash = "#/docs/p1/text";
    mount(serve([doc("p1", "a.pdf", "pdf")]));
    await vi.waitFor(() => expect(tid("workspace")?.dataset.view).toBe("text"));
    expect(tid("view-tab-text")).not.toBeNull();
  });

  it("reports missing documents", async () => {
    window.location.hash = "#/docs/missing";
    mount(serve([]));
    await vi.waitFor(() => expect(tid("doc-status")?.textContent).toContain("無法開啟文件：No document"));
    expect(q('a[href="#/"]')).not.toBeNull();
  });

  it("shows a not-found page for unknown routes", async () => {
    window.location.hash = "#/whatever";
    mount(serve([]));
    expect(tid("main")?.dataset.route).toBe("not-found");
    expect(tid("main")?.textContent).toContain("找不到頁面");
  });

  it("re-renders and navigates through the context", async () => {
    window.location.hash = "#/";
    mount(serve([doc("p1", "a.pdf", "pdf")]));
    app!.context.navigate({ name: "document", id: "p1", view: null });
    await vi.waitFor(() => expect(tid("workspace")?.dataset.view).toBe("pdf"));
    app!.render();
    await vi.waitFor(() => expect(tid("workspace")).not.toBeNull());
    expect(app!.context.href({ name: "home" })).toBe("#/");
  });

  it("caches the format list", async () => {
    const { calls } = mount((url) => (url.endsWith("/formats") ? json(FORMATS) : url.endsWith("/docs") ? json([]) : json(HEALTH)));
    await app!.context.formats();
    await app!.context.formats();
    await vi.waitFor(() => expect(tid("list-status")?.textContent).toBe("尚無文件，請先上傳。"));
    expect(calls.filter(([, u]) => u.endsWith("/formats")).length).toBe(1);
  });
});
