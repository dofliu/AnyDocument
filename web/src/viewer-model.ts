/**
 * Pure helpers of the generic paged viewer (T111): zoom steps, render sizes,
 * page clamping and text search. Kept free of DOM access so they are unit-tested
 * directly.
 */

/** Longest side (CSS px) of a page displayed at 100 %. */
export const BASE_SIZE = 800;
/** Smallest and largest `size` the render endpoint accepts. */
export const MIN_RENDER_SIZE = 16;
export const MAX_RENDER_SIZE = 4096;
/** Render sizes are rounded up to this step so zooming reuses cached images. */
export const RENDER_STEP = 256;
/** Longest side (px) of a thumbnail image. */
export const THUMBNAIL_SIZE = 160;
/** Preset zoom factors, ascending. */
export const ZOOM_STEPS: readonly number[] = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4];
export const MIN_ZOOM = ZOOM_STEPS[0] ?? 0.25;
export const MAX_ZOOM = ZOOM_STEPS[ZOOM_STEPS.length - 1] ?? 4;
/** Largest number of search matches that are highlighted. */
export const MAX_MATCHES = 1000;
/** Largest number of characters loaded for the text pane and search. */
export const MAX_TEXT_CHARS = 2_000_000;

/** Clamp a zoom factor to the supported range. */
export function clampZoom(zoom: number): number {
  if (!Number.isFinite(zoom)) return 1;
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom));
}

/** The next preset zoom above (`direction` 1) or below (-1) `zoom`. */
export function stepZoom(zoom: number, direction: 1 | -1): number {
  const eps = 1e-6;
  if (direction > 0) {
    return ZOOM_STEPS.find((step) => step > zoom + eps) ?? MAX_ZOOM;
  }
  return [...ZOOM_STEPS].reverse().find((step) => step < zoom - eps) ?? MIN_ZOOM;
}

/** Zoom factor as a percentage label, e.g. `125%`. */
export function zoomLabel(zoom: number): string {
  return `${Math.round(zoom * 100)}%`;
}

/** The `size` to request for a page shown at `zoom` on a display with `dpr`. */
export function renderSize(zoom: number, dpr = 1): number {
  const ratio = Number.isFinite(dpr) && dpr > 0 ? Math.min(dpr, 3) : 1;
  const wanted = Math.ceil((BASE_SIZE * clampZoom(zoom) * ratio) / RENDER_STEP) * RENDER_STEP;
  return Math.min(MAX_RENDER_SIZE, Math.max(MIN_RENDER_SIZE, wanted));
}

/**
 * Display size (CSS px) of a rendered image.
 *
 * Pages are shown with their longest side at {@link BASE_SIZE} × zoom. The server
 * never enlarges images, so a source smaller than the requested size (a small
 * picture) keeps its own pixel size as the 100 % reference.
 */
export function displaySize(
  natural: { width: number; height: number },
  requested: number,
  zoom: number,
  dpr = 1,
): { width: number; height: number } {
  const longest = Math.max(natural.width, natural.height, 1);
  const ratio = Number.isFinite(dpr) && dpr > 0 ? Math.min(dpr, 3) : 1;
  const base = longest < requested ? Math.min(BASE_SIZE, longest / ratio) : BASE_SIZE;
  const scale = (base * clampZoom(zoom)) / longest;
  return { width: Math.round(natural.width * scale), height: Math.round(natural.height * scale) };
}

/** Zoom factor at which an image of `natural` size fills `available` CSS px of width. */
export function fitWidthZoom(
  natural: { width: number; height: number },
  requested: number,
  available: number,
  dpr = 1,
): number {
  const atOne = displaySize(natural, requested, 1, dpr);
  if (atOne.width <= 0 || available <= 0) return 1;
  return clampZoom(Math.floor((available / atOne.width) * 100) / 100);
}

/** Clamp a 0-based page index into `[0, count - 1]`. */
export function clampPage(index: number, count: number): number {
  if (count <= 0 || !Number.isFinite(index)) return 0;
  return Math.min(count - 1, Math.max(0, Math.trunc(index)));
}

/** Parse a 1-based page number typed by the user into a 0-based index (null if invalid). */
export function parsePageInput(value: string, count: number): number | null {
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed) || count <= 0) return null;
  return clampPage(Number(trimmed) - 1, count);
}

/** A search hit: character range `[start, end)` in the text. */
export interface TextMatch {
  start: number;
  end: number;
}

/** Escape a string for use inside a regular expression. */
export function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Find the case-insensitive occurrences of `query` in `text` (at most `limit`).
 *
 * Whitespace in the query matches any run of whitespace, so a phrase broken
 * across lines is still found.
 */
export function findMatches(text: string, query: string, limit = MAX_MATCHES): TextMatch[] {
  const words = query.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0 || limit <= 0) return [];
  const pattern = new RegExp(words.map(escapeRegExp).join("\\s+"), "giu");
  const matches: TextMatch[] = [];
  for (const match of text.matchAll(pattern)) {
    if (match[0].length === 0) continue;
    const start = match.index;
    matches.push({ start, end: start + match[0].length });
    if (matches.length >= limit) break;
  }
  return matches;
}

/** A piece of text, highlighted when it belongs to match `match`. */
export interface TextSegment {
  text: string;
  match: number | null;
}

/** Split `text` into plain and highlighted segments for the given matches. */
export function segmentText(text: string, matches: readonly TextMatch[]): TextSegment[] {
  const segments: TextSegment[] = [];
  let cursor = 0;
  matches.forEach((m, index) => {
    if (m.start < cursor || m.end > text.length) return;
    if (m.start > cursor) segments.push({ text: text.slice(cursor, m.start), match: null });
    segments.push({ text: text.slice(m.start, m.end), match: index });
    cursor = m.end;
  });
  if (cursor < text.length) segments.push({ text: text.slice(cursor), match: null });
  return segments;
}

/** Traditional Chinese name of a render unit (`page`, `layout`, ...). */
export function unitLabel(unit: string): string {
  switch (unit) {
    case "page":
      return "頁";
    case "layout":
      return "版面";
    case "frame":
      return "影格";
    case "image":
      return "影像";
    default:
      return "預覽";
  }
}
