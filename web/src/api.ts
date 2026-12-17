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

  private async request<T>(method: string, path: string, init: RequestInit = {}): Promise<T> {
    const response = await this.fetchImpl(this.url(path), {
      ...init,
      method,
      headers: this.headers({ Accept: "application/json" }),
    });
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
