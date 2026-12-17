/**
 * Runtime configuration of the front end.
 *
 * The API base URL is taken, in order, from the `<meta name="anydoc-api-base">`
 * tag (so a deployment can change it without rebuilding), the build-time
 * variable `VITE_ANYDOC_API_BASE`, or the default `/api` (proxied to the API
 * server by `vite` / `vite preview`, see `vite.config.ts`).
 */

export const DEFAULT_API_BASE = "/api";
const API_KEY_STORAGE = "anydoc.apiKey";

/** Resolve the API base URL from the document and the build environment. */
export function resolveApiBase(doc: Document = document, buildValue?: string): string {
  const meta = doc.querySelector<HTMLMetaElement>('meta[name="anydoc-api-base"]');
  const fromMeta = meta?.content.trim();
  const value = fromMeta || buildValue?.trim() || DEFAULT_API_BASE;
  return value.replace(/\/+$/, "") || DEFAULT_API_BASE;
}

/**
 * Keeps the API key for this browser tab (sessionStorage, so it is not kept
 * after the tab is closed). Storage failures (private mode) fall back to memory.
 */
export class ApiKeyStore {
  private memory: string | null = null;
  private readonly storage: Storage | null;

  constructor(storage: Storage | null = safeSessionStorage()) {
    this.storage = storage;
  }

  get(): string | null {
    try {
      const value = this.storage?.getItem(API_KEY_STORAGE);
      if (value) return value;
    } catch {
      // fall through to memory
    }
    return this.memory;
  }

  set(key: string | null): void {
    const value = key?.trim() || null;
    this.memory = value;
    try {
      if (value) this.storage?.setItem(API_KEY_STORAGE, value);
      else this.storage?.removeItem(API_KEY_STORAGE);
    } catch {
      // memory only
    }
  }
}

function safeSessionStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}
