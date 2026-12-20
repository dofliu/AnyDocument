import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError, errorFromResponse, errorFromXhr } from "../src/api";

type Call = { url: string; init: RequestInit };

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function client(responses: Response[], key: string | null = null): { api: ApiClient; calls: Call[] } {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(url), init: init ?? {} });
    const next = responses.shift();
    if (!next) throw new Error("unexpected request");
    return next;
  });
  return { api: new ApiClient({ baseUrl: "/api/", apiKey: () => key, fetch: fetchMock as typeof fetch }), calls };
}

const DOC = {
  id: "abc",
  filename: "報告.pdf",
  format: "pdf",
  mime: "application/pdf",
  size: 10,
  created: "2026-12-17T00:00:00Z",
  accessed: "2026-12-17T00:00:00Z",
  expires: "2026-12-17T01:00:00Z",
  macros_removed: [],
  macros: [],
  download_url: "/docs/abc/download",
};

describe("ApiClient", () => {
  it("builds URLs from the base", () => {
    const { api } = client([]);
    expect(api.baseUrl).toBe("/api");
    expect(api.url("/docs")).toBe("/api/docs");
    expect(api.url("health")).toBe("/api/health");
  });

  it("sends the API key header only when set", () => {
    expect(client([]).api.headers()).toEqual({});
    expect(client([], "k".repeat(16)).api.headers({ A: "1" })).toEqual({ A: "1", "X-API-Key": "k".repeat(16) });
  });

  it("lists, gets and deletes documents", async () => {
    const { api, calls } = client(
      [jsonResponse([DOC]), jsonResponse(DOC), new Response(null, { status: 204 })],
      "secret-key-0123456789",
    );
    expect(await api.listDocuments()).toEqual([DOC]);
    expect(await api.getDocument("abc")).toEqual(DOC);
    expect(await api.deleteDocument("abc")).toBeUndefined();
    expect(calls.map((c) => [c.init.method, c.url])).toEqual([
      ["GET", "/api/docs"],
      ["GET", "/api/docs/abc"],
      ["DELETE", "/api/docs/abc"],
    ]);
    expect((calls[0]?.init.headers as Record<string, string>)["X-API-Key"]).toBe("secret-key-0123456789");
  });

  it("encodes ids in paths", async () => {
    const { api, calls } = client([jsonResponse(DOC)]);
    await api.getDocument("a/b");
    expect(calls[0]?.url).toBe("/api/docs/a%2Fb");
  });

  it("reads health and formats", async () => {
    const health = { status: "ok", version: "0.1.0", auth_required: false };
    const formats = [{ format: "pdf", extensions: ["pdf"], mime_types: [], capabilities: [] }];
    const { api } = client([jsonResponse(health), jsonResponse(formats)]);
    expect(await api.health()).toEqual(health);
    expect(await api.formats()).toEqual(formats);
  });

  it("raises ApiError with the server's code and message", async () => {
    const { api } = client([jsonResponse({ error: { code: "not_found", message: "No document 'x'" } }, 404)]);
    const error = await api.getDocument("x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 404, code: "not_found", message: "No document 'x'" });
  });

  it("downloads a blob", async () => {
    const { api, calls } = client([new Response("data", { status: 200 })], "secret-key-0123456789");
    const blob = await api.download("abc");
    expect(await blob.text()).toBe("data");
    expect(calls[0]?.url).toBe("/api/docs/abc/download");
    expect((calls[0]?.init.headers as Record<string, string>)["X-API-Key"]).toBe("secret-key-0123456789");
  });

  it("reports failed downloads", async () => {
    const { api } = client([jsonResponse({ error: { code: "unauthorized", message: "Missing key" } }, 401)]);
    await expect(api.download("abc")).rejects.toMatchObject({ status: 401, code: "unauthorized" });
  });
});

describe("ApiClient editing", () => {
  const RESULT = {
    id: "abc",
    version: 1,
    size: 10,
    operations: ["rotate_pages"],
    can_undo: true,
    can_redo: false,
    download_url: "/docs/abc/download",
  };

  it("posts edit operations as JSON with the API key", async () => {
    const { api, calls } = client([jsonResponse(RESULT)], "secret-key-0123456789");
    const result = await api.edit("a/b", [{ op: "rotate_pages", params: { angle: 90, pages: [0] } }]);
    expect(result.version).toBe(1);
    expect(calls[0]?.url).toBe("/api/docs/a%2Fb/edit");
    expect(calls[0]?.init.method).toBe("POST");
    const headers = calls[0]?.init.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers["X-API-Key"]).toBe("secret-key-0123456789");
    expect(JSON.parse(String(calls[0]?.init.body))).toEqual({
      operations: [{ op: "rotate_pages", params: { angle: 90, pages: [0] } }],
    });
  });

  it("reads the history and posts undo/redo without a body", async () => {
    const history = { id: "abc", version: 1, can_undo: true, can_redo: false, undo: [], redo: [] };
    const { api, calls } = client([jsonResponse(history), jsonResponse(RESULT), jsonResponse(RESULT)]);
    expect((await api.history("abc")).version).toBe(1);
    await api.undo("abc");
    await api.redo("abc");
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      "GET /api/docs/abc/history",
      "POST /api/docs/abc/undo",
      "POST /api/docs/abc/redo",
    ]);
    expect(calls[1]?.init.body).toBeUndefined();
    expect((calls[1]?.init.headers as Record<string, string>)["Content-Type"]).toBeUndefined();
  });

  it("reports edit errors", async () => {
    const { api } = client([jsonResponse({ error: { code: "nothing_to_undo", message: "Nothing to undo" } }, 409)]);
    await expect(api.undo("abc")).rejects.toMatchObject({ status: 409, code: "nothing_to_undo" });
  });
});

describe("errorFromResponse", () => {
  it("keeps the status text for non-JSON bodies", async () => {
    const error = await errorFromResponse(new Response("<html>", { status: 502, statusText: "Bad Gateway" }));
    expect(error).toMatchObject({ status: 502, code: "http_error", message: "Bad Gateway" });
  });

  it("uses a generic message without status text", async () => {
    const error = await errorFromResponse(new Response("{}", { status: 500 }));
    expect(error.message).toBe("HTTP 500");
  });
});

describe("errorFromXhr", () => {
  it("parses the JSON error body", () => {
    const error = errorFromXhr({
      status: 413,
      statusText: "",
      responseText: JSON.stringify({ error: { code: "too_large", message: "Upload exceeds" } }),
    });
    expect(error).toMatchObject({ status: 413, code: "too_large", message: "Upload exceeds" });
  });

  it("falls back for invalid bodies", () => {
    expect(errorFromXhr({ status: 500, statusText: "Oops", responseText: "x" })).toMatchObject({
      code: "http_error",
      message: "Oops",
    });
    expect(errorFromXhr({ status: 500, statusText: "", responseText: "null" }).message).toBe("HTTP 500");
  });
});

// A fake XMLHttpRequest driven by the test.
class FakeXhr {
  static last: FakeXhr | null = null;
  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: unknown = null;
  status = 0;
  statusText = "";
  responseText = "";
  private listeners: Record<string, (() => void)[]> = {};
  private uploadListeners: ((event: ProgressEvent) => void)[] = [];
  upload = {
    addEventListener: (_: string, fn: (event: ProgressEvent) => void) => this.uploadListeners.push(fn),
  };
  constructor() {
    FakeXhr.last = this;
  }
  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string): void {
    this.headers[name] = value;
  }
  addEventListener(name: string, fn: () => void): void {
    (this.listeners[name] ??= []).push(fn);
  }
  send(body: unknown): void {
    this.body = body;
  }
  progress(loaded: number, total: number): void {
    for (const fn of this.uploadListeners) fn({ lengthComputable: true, loaded, total } as ProgressEvent);
  }
  finish(status: number, body: string): void {
    this.status = status;
    this.responseText = body;
    for (const fn of this.listeners.load ?? []) fn();
  }
  fire(name: string): void {
    for (const fn of this.listeners[name] ?? []) fn();
  }
}

describe("ApiClient.upload", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts multipart form data with progress", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
    const { api } = client([], "secret-key-0123456789");
    const progress: number[] = [];
    const promise = api.upload(new File(["hello"], "說明.txt"), (loaded, total) => progress.push(loaded / total));
    const xhr = FakeXhr.last!;
    expect([xhr.method, xhr.url]).toEqual(["POST", "/api/docs"]);
    expect(xhr.headers["X-API-Key"]).toBe("secret-key-0123456789");
    const file = (xhr.body as FormData).get("file") as File;
    expect(file.name).toBe("說明.txt");
    xhr.progress(5, 10);
    xhr.finish(201, JSON.stringify(DOC));
    expect(await promise).toEqual(DOC);
    expect(progress).toEqual([0.5]);
  });

  it("rejects with the API error", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
    const { api } = client([]);
    const promise = api.upload(new File([""], "empty.txt"));
    FakeXhr.last!.finish(415, JSON.stringify({ error: { code: "unsupported_format", message: "Empty file" } }));
    await expect(promise).rejects.toMatchObject({ status: 415, code: "unsupported_format" });
  });

  it("rejects invalid JSON, network errors and aborts", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
    const { api } = client([]);
    const invalid = api.upload(new File(["x"], "a.txt"));
    FakeXhr.last!.finish(201, "not json");
    await expect(invalid).rejects.toMatchObject({ code: "invalid_response" });
    const network = api.upload(new File(["x"], "a.txt"));
    FakeXhr.last!.fire("error");
    await expect(network).rejects.toMatchObject({ code: "network_error", status: 0 });
    const aborted = api.upload(new File(["x"], "a.txt"));
    FakeXhr.last!.fire("abort");
    await expect(aborted).rejects.toMatchObject({ code: "aborted" });
  });
});

describe("ApiClient viewing endpoints (T111)", () => {
  it("reads document details and the render list", async () => {
    const details = { id: "abc", part_count: 2, render: { unit: "page", formats: ["png"] } };
    const list = { id: "abc", format: "pdf", unit: "page", count: 2, formats: ["png"], urls: [] };
    const { api, calls } = client([jsonResponse(details), jsonResponse(list)], "secret-key-12345");
    expect((await api.info("a/b")).part_count).toBe(2);
    expect((await api.renderList("abc")).count).toBe(2);
    expect(calls.map((c) => c.url)).toEqual(["/api/docs/a%2Fb/info", "/api/docs/abc/render"]);
    expect((calls[0]?.init.headers as Record<string, string>)["X-API-Key"]).toBe("secret-key-12345");
  });

  it("requests text windows", async () => {
    const window = { id: "abc", format: "txt", text: "中文", offset: 0, length: 2, total: 2, truncated: false };
    const { api, calls } = client([jsonResponse(window), jsonResponse(window)]);
    expect((await api.text("abc")).text).toBe("中文");
    await api.text("abc", { offset: 5, limit: 100 });
    expect(calls.map((c) => c.url)).toEqual(["/api/docs/abc/text", "/api/docs/abc/text?offset=5&limit=100"]);
  });

  it("fetches rendered images as blobs with the API key", async () => {
    const png = new Response(new Uint8Array([137, 80, 78, 71]), { headers: { "Content-Type": "image/png" } });
    const { api, calls } = client([png, new Response("x")], "secret-key-12345");
    const blob = await api.render("abc", 3, { size: 512, format: "png" });
    expect(blob.size).toBe(4);
    expect(calls[0]?.url).toBe("/api/docs/abc/render/3?size=512&format=png");
    expect((calls[0]?.init.headers as Record<string, string>)["X-API-Key"]).toBe("secret-key-12345");
    await api.render("abc", 0);
    expect(calls[1]?.url).toBe("/api/docs/abc/render/0");
  });

  it("raises API errors of failed renders", async () => {
    const { api } = client([
      jsonResponse({ error: { code: "external_tool_missing", message: "LibreOffice missing" } }, 501),
    ]);
    await expect(api.render("abc", 0)).rejects.toMatchObject({ status: 501, code: "external_tool_missing" });
  });
});
