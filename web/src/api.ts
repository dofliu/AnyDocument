/**
 * Typed client for the AnyDocument REST API (`anydoc.server`).
 *
 * Only the endpoints the shell needs are wrapped here; viewers and editors
 * (T111–T117) extend this module with their own calls.
 */

/** Liveness information of the service (`GET /health`). */
export interface Health {
  status: string;
  version: string;
  documents: number;
  max_upload_bytes: number;
  session_ttl_seconds: number;
  storage_bytes: number;
  max_storage_bytes: number;
  max_documents: number;
  rate_limit_per_minute: number;
  rate_limit_burst: number;
  auth_required: boolean;
}

/** A supported document format (`GET /formats`). */
export interface FormatInfo {
  format: string;
  extensions: string[];
  mime_types: string[];
  capabilities: string[];
}

/** An uploaded document session (`GET /docs`, `POST /docs`). */
export interface DocumentInfo {
  id: string;
  filename: string;
  format: string;
  mime: string;
  size: number;
  created: string;
  accessed: string;
  expires: string;
  macros_removed: string[];
  macros: string[];
  download_url: string;
}

/** Format-independent metadata read from the document (`DocumentDetails.metadata`). */
export interface DocumentMetadata {
  format: string;
  mime: string;
  title: string | null;
  author: string | null;
  created: string | null;
  modified: string | null;
  page_count: number | null;
  extra: Record<string, unknown>;
}

/** Metadata, part count and render options of a document (`GET /docs/{id}/info`). */
export interface DocumentDetails {
  id: string;
  filename: string;
  format: string;
  mime: string;
  size: number;
  metadata: DocumentMetadata;
  part_count: number;
  capabilities: string[];
  render: { unit: string; formats: string[] };
  parts_url: string;
  text_url: string;
  render_url: string;
}

/** One structural part of `GET /docs/{id}/parts` (PDF pages also carry rotation and box). */
export interface PartInfo {
  kind: string;
  index: number;
  name: string | null;
  size: [number, number] | null;
  /** PDF pages: display rotation in degrees clockwise. */
  rotation?: number | null;
  /** PDF pages: the visible region `[x0, y0, x1, y1]` in unrotated points. */
  box?: [number, number, number, number] | null;
}

/** `GET /docs/{id}/parts` response. */
export interface PartList {
  id: string;
  format: string;
  count: number;
  parts: PartInfo[];
}

/** The renderable units of a document (`GET /docs/{id}/render`). */
export interface RenderList {
  id: string;
  format: string;
  /** What a render index addresses: page, layout, frame, image or preview. */
  unit: string;
  count: number;
  formats: string[];
  urls: string[];
}

/** A window of the document text (`GET /docs/{id}/text`). */
export interface TextWindow {
  id: string;
  format: string;
  text: string;
  offset: number;
  length: number;
  total: number;
  truncated: boolean;
}

/** Options of {@link ApiClient.render}. */
export interface RenderOptions {
  /** Longest side of a raster image in pixels (16–4096, server default 1024). */
  size?: number;
  /** Image format (`png` by default; `svg` only for SVG/DXF/DWG). */
  format?: "png" | "jpeg" | "webp" | "svg";
  /** Aborts the request. */
  signal?: AbortSignal;
}

/** One edit operation (`POST /docs/{id}/edit`), e.g. `{op: "rotate_pages", params: {angle: 90}}`. */
export interface EditOperation {
  op: string;
  params?: Record<string, unknown>;
}

/** The document after an edit, undo or redo. */
export interface EditResult {
  id: string;
  version: number;
  size: number;
  /** Operations applied (or reverted). */
  operations: string[];
  can_undo: boolean;
  can_redo: boolean;
  download_url: string;
}

/** A version reachable with undo or redo (`GET /docs/{id}/history`). */
export interface VersionInfo {
  version: number;
  operations: string[];
  time: string;
  size: number;
}

/** The edit history of a document (`GET /docs/{id}/history`). */
export interface EditHistory {
  id: string;
  /** Current version (0 = as uploaded). */
  version: number;
  can_undo: boolean;
  can_redo: boolean;
  /** Earlier versions, most recent last. */
  undo: VersionInfo[];
  /** Undone versions, next redo last. */
  redo: VersionInfo[];
}

/** A worksheet (`GET /docs/{id}/sheets`). */
export interface SheetInfo {
  index: number;
  name: string;
  /** `visible`, `hidden` or `veryHidden`. */
  state: string;
  /** Used range such as `A1:E4`, or null when empty. */
  dimensions: string | null;
  /** Last used row / column (0 when empty). */
  rows: number;
  columns: number;
  merged?: string[];
  /** Column letter → width in characters (XLSX/XLS). */
  column_widths?: Record<string, number>;
  /** Row number → height in points (XLSX/XLS). */
  row_heights?: Record<string, number>;
  hidden_rows?: number[];
  hidden_columns?: string[];
  freeze_panes?: string | null;
}

/** The sheets of a spreadsheet (`GET /docs/{id}/sheets`). */
export interface SheetList {
  id: string;
  format: string;
  /** Whether the cells can be changed with `/edit` (XLSX only). */
  editable: boolean;
  count: number;
  sheets: SheetInfo[];
}

/** A cell with content or formatting (`GET /docs/{id}/cells`). */
export interface CellData {
  coordinate: string;
  row: number;
  column: number;
  /** Value; for formulas the (cached or calculated) result; dates as ISO 8601 text. */
  value: string | number | boolean | null;
  /** `string`, `number`, `boolean`, `date`, `formula`, `error` or `blank` (formatting only). */
  type: string;
  /** Formula text with the leading `=`, or null. */
  formula: string | null;
  number_format?: string;
  bold?: boolean;
  italic?: boolean;
  /** Solid fill as ARGB hex. */
  fill_color?: string | null;
  /** Horizontal alignment (`left`, `center`, `right`, ...), when set. */
  horizontal?: string | null;
}

/** The non-empty cells of a range (`GET /docs/{id}/cells`). */
export interface CellList {
  id: string;
  format: string;
  sheet: number;
  name: string;
  range: string;
  count: number;
  cells: CellData[];
}

/** An error reported by the API (`{"error": {"code", "message"}}`). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** Progress callback of an upload: bytes sent so far and the total. */
export type ProgressHandler = (loaded: number, total: number) => void;

/** Options of {@link ApiClient}. */
export interface ApiClientOptions {
  /** Base URL of the API, e.g. `/api` or `https://docs.example.com`. */
  baseUrl: string;
  /** Returns the API key to send (`X-API-Key`), or null for none. */
  apiKey?: () => string | null;
  /** The fetch implementation (defaults to the global one). */
  fetch?: typeof fetch;
}

/** Turn a failed response into an {@link ApiError}. */
export async function errorFromResponse(response: Response): Promise<ApiError> {
  let code = "http_error";
  let message = response.statusText || `HTTP ${response.status}`;
  try {
    const body: unknown = await response.json();
    const error = (body as { error?: { code?: unknown; message?: unknown } } | null)?.error;
    if (error && typeof error.code === "string") code = error.code;
    if (error && typeof error.message === "string") message = error.message;
  } catch {
    // Not a JSON error body (e.g. a proxy error page); keep the status text.
  }
  return new ApiError(response.status, code, message);
}

/** Parse the JSON body of an XMLHttpRequest that finished with an error status. */
export function errorFromXhr(xhr: Pick<XMLHttpRequest, "status" | "statusText" | "responseText">): ApiError {
  let code = "http_error";
  let message = xhr.statusText || `HTTP ${xhr.status}`;
  try {
    const body: unknown = JSON.parse(xhr.responseText);
    const error = (body as { error?: { code?: unknown; message?: unknown } } | null)?.error;
    if (error && typeof error.code === "string") code = error.code;
    if (error && typeof error.message === "string") message = error.message;
  } catch {
    // keep defaults
  }
  return new ApiError(xhr.status, code, message);
}

/** A small typed wrapper around the AnyDocument HTTP API. */
export class ApiClient {
  readonly baseUrl: string;
  private readonly apiKey: () => string | null;
  private readonly fetchImpl: typeof fetch;

  constructor(options: ApiClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.apiKey = options.apiKey ?? (() => null);
    this.fetchImpl = options.fetch ?? ((input, init) => globalThis.fetch(input, init));
  }

  /** Absolute (or base-relative) URL of an API path such as `/docs`. */
  url(path: string): string {
    return `${this.baseUrl}${path.startsWith("/") ? path : `/${path}`}`;
  }

  /** Request headers carrying the API key, when one is set. */
  headers(extra: Record<string, string> = {}): Record<string, string> {
    const key = this.apiKey();
    return key ? { ...extra, "X-API-Key": key } : { ...extra };
  }

  private async request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
    const init: RequestInit = { method, headers: this.headers({ Accept: "application/json" }) };
    if (signal) init.signal = signal;
    if (body !== undefined) {
      init.headers = this.headers({ Accept: "application/json", "Content-Type": "application/json" });
      init.body = JSON.stringify(body);
    }
    const response = await this.fetchImpl(this.url(path), init);
    if (!response.ok) throw await errorFromResponse(response);
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  /** `GET /health`. */
  health(): Promise<Health> {
    return this.request<Health>("GET", "/health");
  }

  /** `GET /formats`. */
  formats(): Promise<FormatInfo[]> {
    return this.request<FormatInfo[]>("GET", "/formats");
  }

  /** `GET /docs` — the live sessions, oldest first. */
  listDocuments(): Promise<DocumentInfo[]> {
    return this.request<DocumentInfo[]>("GET", "/docs");
  }

  /** `GET /docs/{id}`. */
  getDocument(id: string): Promise<DocumentInfo> {
    return this.request<DocumentInfo>("GET", `/docs/${encodeURIComponent(id)}`);
  }

  /** `DELETE /docs/{id}`. */
  deleteDocument(id: string): Promise<void> {
    return this.request<void>("DELETE", `/docs/${encodeURIComponent(id)}`);
  }

  /** `GET /docs/{id}/info` — metadata, part count, capabilities and render options. */
  info(id: string): Promise<DocumentDetails> {
    return this.request<DocumentDetails>("GET", `/docs/${encodeURIComponent(id)}/info`);
  }

  /** `GET /docs/{id}/render` — unit kind and count of the renderable units. */
  renderList(id: string): Promise<RenderList> {
    return this.request<RenderList>("GET", `/docs/${encodeURIComponent(id)}/render`);
  }

  /** `GET /docs/{id}/parts` — pages, sheets, slides, ... with their size (PDF: rotation and box). */
  parts(id: string): Promise<PartList> {
    return this.request<PartList>("GET", `/docs/${encodeURIComponent(id)}/parts`);
  }

  /** `GET /docs/{id}/text` — the document text, optionally a character window. */
  text(id: string, window: { offset?: number; limit?: number } = {}): Promise<TextWindow> {
    const query = new URLSearchParams();
    if (window.offset !== undefined) query.set("offset", String(window.offset));
    if (window.limit !== undefined) query.set("limit", String(window.limit));
    const qs = query.toString();
    const suffix = qs ? `?${qs}` : "";
    return this.request<TextWindow>("GET", `/docs/${encodeURIComponent(id)}/text${suffix}`);
  }

  /** `GET /docs/{id}/sheets` — the sheets of a spreadsheet with used ranges and layout. */
  sheets(id: string): Promise<SheetList> {
    return this.request<SheetList>("GET", `/docs/${encodeURIComponent(id)}/sheets`);
  }

  /** `GET /docs/{id}/cells` — the non-empty or formatted cells of `range` (e.g. `A1:Z100`) on sheet `sheet`. */
  cells(id: string, sheet: number | string, range: string, signal?: AbortSignal): Promise<CellList> {
    const query = new URLSearchParams({ sheet: String(sheet), range, styles: "true" });
    return this.request<CellList>("GET", `/docs/${encodeURIComponent(id)}/cells?${query.toString()}`, undefined, signal);
  }

  /** `POST /docs/{id}/edit` — apply operations in order as one undoable step (all or nothing). */
  edit(id: string, operations: EditOperation[]): Promise<EditResult> {
    return this.request<EditResult>("POST", `/docs/${encodeURIComponent(id)}/edit`, { operations });
  }

  /** `GET /docs/{id}/history` — current version and the versions reachable with undo/redo. */
  history(id: string): Promise<EditHistory> {
    return this.request<EditHistory>("GET", `/docs/${encodeURIComponent(id)}/history`);
  }

  /** `POST /docs/{id}/undo` — revert the last edit step (409 `nothing_to_undo` when none). */
  undo(id: string): Promise<EditResult> {
    return this.request<EditResult>("POST", `/docs/${encodeURIComponent(id)}/undo`);
  }

  /** `POST /docs/{id}/redo` — re-apply the last undone step. */
  redo(id: string): Promise<EditResult> {
    return this.request<EditResult>("POST", `/docs/${encodeURIComponent(id)}/redo`);
  }

  /**
   * `GET /docs/{id}/render/{part}` — one page, layout or frame (0-based) as an image.
   *
   * Fetched as a Blob (an `<img src>` cannot carry the API key header).
   */
  async render(id: string, part: number, options: RenderOptions = {}): Promise<Blob> {
    const query = new URLSearchParams();
    if (options.size !== undefined) query.set("size", String(options.size));
    if (options.format !== undefined) query.set("format", options.format);
    const qs = query.toString();
    const suffix = qs ? `?${qs}` : "";
    const response = await this.fetchImpl(
      this.url(`/docs/${encodeURIComponent(id)}/render/${part}${suffix}`),
      { headers: this.headers(), ...(options.signal ? { signal: options.signal } : {}) },
    );
    if (!response.ok) throw await errorFromResponse(response);
    return response.blob();
  }

  /**
   * `POST /docs` — upload a file as multipart field `file`.
   *
   * Uses XMLHttpRequest so the caller can show upload progress.
   */
  upload(file: File, onProgress?: ProgressHandler): Promise<DocumentInfo> {
    const form = new FormData();
    form.append("file", file, file.name);
    return new Promise<DocumentInfo>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", this.url("/docs"));
      for (const [name, value] of Object.entries(this.headers({ Accept: "application/json" }))) {
        xhr.setRequestHeader(name, value);
      }
      if (onProgress) {
        xhr.upload.addEventListener("progress", (event) => {
          if (event.lengthComputable) onProgress(event.loaded, event.total);
        });
      }
      xhr.addEventListener("load", () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText) as DocumentInfo);
          } catch {
            reject(new ApiError(xhr.status, "invalid_response", "Invalid JSON response"));
          }
        } else {
          reject(errorFromXhr(xhr));
        }
      });
      xhr.addEventListener("error", () => {
        reject(new ApiError(0, "network_error", "Network error"));
      });
      xhr.addEventListener("abort", () => {
        reject(new ApiError(0, "aborted", "Upload aborted"));
      });
      xhr.send(form);
    });
  }

  /**
   * Download the original file of a session as a Blob.
   *
   * A plain link cannot carry the API key header, so downloads go through fetch.
   */
  async download(id: string): Promise<Blob> {
    const response = await this.fetchImpl(this.url(`/docs/${encodeURIComponent(id)}/download`), {
      headers: this.headers(),
    });
    if (!response.ok) throw await errorFromResponse(response);
    return response.blob();
  }
}
