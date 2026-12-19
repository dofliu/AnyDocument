/**
 * Format routing: which workspace view opens a document of a given format.
 *
 * Every format id reported by `GET /formats` maps to one view. The `image`,
 * `text` and `viewer` views are served by the generic viewer (T111); editors that
 * are not implemented yet show a placeholder; the routing itself is stable so the
 * viewers and editors of later tasks plug into it.
 */

/** A workspace view of a document. */
export type ViewName =
  | "pdf" // T112 PDF editor
  | "spreadsheet" // T113
  | "document" // T114 word processing
  | "presentation" // T115
  | "cad" // T116
  | "image"
  | "text"
  | "viewer"; // T111 generic paged viewer

/** Human-readable (Traditional Chinese) label of each view. */
export const VIEW_LABELS: Readonly<Record<ViewName, string>> = {
  pdf: "PDF 編輯",
  spreadsheet: "試算表",
  document: "文書",
  presentation: "簡報",
  cad: "CAD 圖面",
  image: "影像",
  text: "純文字",
  viewer: "檢視器",
};

/** The roadmap task that implements each view (shown in placeholders). */
export const VIEW_TASKS: Readonly<Record<ViewName, string>> = {
  pdf: "T112",
  spreadsheet: "T113",
  document: "T114",
  presentation: "T115",
  cad: "T116",
  image: "T111",
  text: "T111",
  viewer: "T111",
};

const FORMAT_VIEWS: Readonly<Record<string, ViewName>> = {
  pdf: "pdf",
  xlsx: "spreadsheet",
  xls: "spreadsheet",
  ods: "spreadsheet",
  csv: "spreadsheet",
  tsv: "spreadsheet",
  docx: "document",
  doc: "document",
  odt: "document",
  rtf: "document",
  pptx: "presentation",
  ppt: "presentation",
  odp: "presentation",
  dxf: "cad",
  dwg: "cad",
  png: "image",
  jpeg: "image",
  gif: "image",
  bmp: "image",
  tiff: "image",
  webp: "image",
  svg: "image",
  txt: "text",
  markdown: "text",
  json: "text",
  xml: "text",
  yaml: "text",
  html: "text",
  epub: "viewer",
};

/** All views, in menu order. */
export const VIEWS: readonly ViewName[] = Object.keys(VIEW_LABELS) as ViewName[];

/** Whether a string names a workspace view. */
export function isViewName(value: string): value is ViewName {
  return Object.prototype.hasOwnProperty.call(VIEW_LABELS, value);
}

/** The view that opens documents of `format` (unknown formats use the generic viewer). */
export function viewForFormat(format: string): ViewName {
  return FORMAT_VIEWS[format.toLowerCase()] ?? "viewer";
}

/** Formats routed to each view, for diagnostics and tests. */
export function formatsForView(view: ViewName): string[] {
  return Object.entries(FORMAT_VIEWS)
    .filter(([, v]) => v === view)
    .map(([f]) => f)
    .sort();
}

/** The `accept` attribute for a file input, built from the server's format list. */
export function acceptAttribute(formats: readonly { extensions: readonly string[] }[]): string {
  const extensions = new Set<string>();
  for (const info of formats) {
    for (const ext of info.extensions) extensions.add(`.${ext.toLowerCase()}`);
  }
  return [...extensions].sort().join(",");
}

/** Format a byte count for display, e.g. `1.5 MB`. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}
