/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Build-time API base URL (default `/api`). */
  readonly VITE_ANYDOC_API_BASE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
