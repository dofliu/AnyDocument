/**
 * Pure helpers of the PDF page editor (T112a): page selection, the permutation
 * of a drag-and-drop move, and the edit operations sent to
 * `POST /docs/{id}/edit`. Kept free of DOM access so they are unit-tested directly.
 */

import type { EditOperation } from "./api";

/** Longest side (px) of a page tile image in the page grid. */
export const TILE_SIZE = 256;

/** How a click changes the selection: replace, toggle one page, or extend a range. */
export type SelectMode = "single" | "toggle" | "range";

/** The selected pages (sorted 0-based indices) and the anchor of range selection. */
export interface Selection {
  pages: number[];
  anchor: number | null;
}

/** An empty selection. */
export const EMPTY_SELECTION: Selection = { pages: [], anchor: null };

function sortedUnique(pages: Iterable<number>): number[] {
  return [...new Set(pages)].sort((a, b) => a - b);
}

/** Apply a click on page `index` with `mode` (plain, Ctrl/⌘ or Shift click). */
export function select(selection: Selection, index: number, mode: SelectMode): Selection {
  if (mode === "toggle") {
    const pages = selection.pages.includes(index)
      ? selection.pages.filter((page) => page !== index)
      : sortedUnique([...selection.pages, index]);
    return { pages, anchor: index };
  }
  if (mode === "range" && selection.anchor !== null) {
    const from = Math.min(selection.anchor, index);
    const to = Math.max(selection.anchor, index);
    const range = Array.from({ length: to - from + 1 }, (_, i) => from + i);
    return { pages: range, anchor: selection.anchor };
  }
  return { pages: [index], anchor: index };
}

/** Every page of a document with `count` pages. */
export function selectAll(count: number): Selection {
  return { pages: Array.from({ length: Math.max(0, count) }, (_, i) => i), anchor: count > 0 ? 0 : null };
}

/** Drop pages that no longer exist after the page count changed. */
export function clampSelection(selection: Selection, count: number): Selection {
  const pages = selection.pages.filter((page) => page >= 0 && page < count);
  const anchor = selection.anchor !== null && selection.anchor < count ? selection.anchor : (pages[0] ?? null);
  return { pages, anchor };
}

/**
 * The new page order after moving `pages` (kept in their order) so that they
 * land before the page currently at `target` (`count` = to the end).
 *
 * Returns `order` with `order[newIndex] = oldIndex`, as `reorder_pages` expects.
 */
export function movePermutation(count: number, pages: readonly number[], target: number): number[] {
  const moving = sortedUnique(pages.filter((page) => page >= 0 && page < count));
  const insertAt = Math.min(Math.max(0, Math.trunc(target)), count);
  const movingSet = new Set(moving);
  const rest: number[] = [];
  let before = 0;
  for (let page = 0; page < count; page += 1) {
    if (movingSet.has(page)) continue;
    if (page < insertAt) before += 1;
    rest.push(page);
  }
  return [...rest.slice(0, before), ...moving, ...rest.slice(before)];
}

/** Whether a permutation leaves every page in place. */
export function isIdentity(order: readonly number[]): boolean {
  return order.every((page, index) => page === index);
}

/** New indices of `pages` after `order` was applied (sorted). */
export function pagesAfterReorder(order: readonly number[], pages: readonly number[]): number[] {
  const wanted = new Set(pages);
  const result: number[] = [];
  order.forEach((old, index) => {
    if (wanted.has(old)) result.push(index);
  });
  return result;
}

/**
 * The drop target (insert-before index) for a pointer over tile `index`:
 * before it when the pointer is on the first half of the tile, after it otherwise.
 */
export function dropTarget(index: number, offset: number, extent: number): number {
  return extent > 0 && offset > extent / 2 ? index + 1 : index;
}

/**
 * The target that moves the selection one step earlier (`-1`) or later (`1`),
 * or null when it is already at that edge.
 */
export function stepTarget(count: number, pages: readonly number[], direction: -1 | 1): number | null {
  const moving = sortedUnique(pages);
  const first = moving[0];
  const last = moving[moving.length - 1];
  if (first === undefined || last === undefined) return null;
  if (direction < 0) return first <= 0 ? null : first - 1;
  return last >= count - 1 ? null : Math.min(count, last + 2);
}

/** `reorder_pages` operation, or null when the order does not change anything. */
export function reorderOperation(order: readonly number[]): EditOperation | null {
  if (order.length === 0 || isIdentity(order)) return null;
  return { op: "reorder_pages", params: { order: [...order] } };
}

/** `rotate_pages` operation turning `pages` 90° clockwise (`1`) or counter-clockwise (`-1`). */
export function rotateOperation(pages: readonly number[], direction: 1 | -1): EditOperation | null {
  const selected = sortedUnique(pages);
  if (selected.length === 0) return null;
  return { op: "rotate_pages", params: { angle: direction > 0 ? 90 : 270, pages: selected } };
}

/** `delete_pages` operation, or null when nothing is selected or every page would go. */
export function deleteOperation(pages: readonly number[], count: number): EditOperation | null {
  const selected = sortedUnique(pages.filter((page) => page >= 0 && page < count));
  if (selected.length === 0 || selected.length >= count) return null;
  return { op: "delete_pages", params: { pages: selected } };
}

const OPERATION_LABELS: Readonly<Record<string, string>> = {
  rotate_pages: "旋轉頁面",
  reorder_pages: "調整頁序",
  delete_pages: "刪除頁面",
  insert_blank_page: "插入空白頁",
  merge: "合併文件",
  add_text_watermark: "加入浮水印",
  add_header_footer: "加入頁首頁尾",
  add_page_numbers: "加入頁碼",
  add_highlight: "加入螢光標記",
  add_text_annotation: "加入文字註解",
  add_rectangle: "加入矩形註解",
  add_stamp: "加入印章",
  remove_annotations: "移除註解",
};

/** Traditional Chinese description of an edit step (its operation names). */
export function describeOperations(operations: readonly string[]): string {
  if (operations.length === 0) return "編輯";
  return operations.map((op) => OPERATION_LABELS[op] ?? op).join("、");
}

/** Human-readable selection status, e.g. `已選取 2 頁（共 5 頁）`. */
export function selectionLabel(selected: number, count: number): string {
  if (count === 0) return "沒有頁面";
  if (selected === 0) return `共 ${count} 頁`;
  return `已選取 ${selected} 頁（共 ${count} 頁）`;
}

// --- T112b: blank pages, merging and annotations ---------------------------------

/** `insert_blank_page` before the first selected page, or at the end when nothing is selected. */
export function insertBlankOperation(pages: readonly number[], count: number): EditOperation {
  const first = sortedUnique(pages.filter((page) => page >= 0 && page < count))[0];
  return { op: "insert_blank_page", params: { index: first ?? Math.max(0, count) } };
}

/** `merge` appending the PDF sessions `ids` (in order), or null when none is chosen. */
export function mergeOperation(ids: readonly string[]): EditOperation | null {
  const documents = [...new Set(ids.filter((id) => id.length > 0))];
  if (documents.length === 0) return null;
  return { op: "merge", params: { documents } };
}

/** `remove_annotations` of `pages` (all pages when none is given). */
export function removeAnnotationsOperation(pages: readonly number[]): EditOperation {
  const selected = sortedUnique(pages);
  return { op: "remove_annotations", params: selected.length > 0 ? { pages: selected } : {} };
}

/** Geometry of a PDF page: the visible box in unrotated points and its clockwise rotation. */
export interface PageGeometry {
  box: readonly [number, number, number, number];
  rotation: number;
}

/** A PDF rectangle `[x0, y0, x1, y1]` in points (origin bottom-left, x0 ≤ x1, y0 ≤ y1). */
export type PdfRect = [number, number, number, number];

/** A rectangle on the rendered page, as fractions (0–1) of its width and height from the top-left. */
export interface ViewRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

const round2 = (value: number): number => Math.round(value * 100) / 100;
const clamp01 = (value: number): number => Math.min(1, Math.max(0, Number.isFinite(value) ? value : 0));

/** Normalised rotation: 0, 90, 180 or 270. */
export function normalizeRotation(rotation: number): 0 | 90 | 180 | 270 {
  const quarter = (((Math.round(rotation / 90) % 4) + 4) % 4) as 0 | 1 | 2 | 3;
  return ([0, 90, 180, 270] as const)[quarter];
}

/**
 * Map a point on the rendered (rotated) page — `u`, `v` as fractions of its width
 * and height measured from the top-left — to PDF user-space points.
 */
export function toPdfPoint(u: number, v: number, geometry: PageGeometry): [number, number] {
  const [x0, y0, x1, y1] = geometry.box;
  const width = x1 - x0;
  const height = y1 - y0;
  const a = clamp01(u);
  const b = clamp01(v);
  switch (normalizeRotation(geometry.rotation)) {
    case 90:
      return [round2(x0 + b * width), round2(y0 + a * height)];
    case 180:
      return [round2(x1 - a * width), round2(y0 + b * height)];
    case 270:
      return [round2(x1 - b * width), round2(y1 - a * height)];
    default:
      return [round2(x0 + a * width), round2(y1 - b * height)];
  }
}

/** Map a rectangle on the rendered page to a normalised PDF rectangle. */
export function toPdfRect(rect: ViewRect, geometry: PageGeometry): PdfRect {
  const [ax, ay] = toPdfPoint(rect.left, rect.top, geometry);
  const [bx, by] = toPdfPoint(rect.right, rect.bottom, geometry);
  return [Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)];
}

/** The rectangle spanned by a drag from `start` to `end` (fractions, clamped to the page). */
export function dragRect(start: { x: number; y: number }, end: { x: number; y: number }): ViewRect {
  const x0 = clamp01(start.x);
  const y0 = clamp01(start.y);
  const x1 = clamp01(end.x);
  const y1 = clamp01(end.y);
  return { left: Math.min(x0, x1), top: Math.min(y0, y1), right: Math.max(x0, x1), bottom: Math.max(y0, y1) };
}

/** Annotation tools of the page annotator. */
export type AnnotationTool = "highlight" | "text" | "rectangle" | "stamp";

/** Labels of {@link AnnotationTool}. */
export const ANNOTATION_TOOLS: readonly { tool: AnnotationTool; label: string; color: string }[] = [
  { tool: "highlight", label: "螢光標記", color: "#ffff00" },
  { tool: "text", label: "文字註解", color: "#000000" },
  { tool: "rectangle", label: "矩形", color: "#ff0000" },
  { tool: "stamp", label: "印章", color: "#cc0000" },
];

/** Stamp labels (ASCII, so every PDF viewer can draw them). */
export const STAMP_LABELS: readonly string[] = ["APPROVED", "DRAFT", "CONFIDENTIAL", "REVIEWED", "REJECTED"];

/** Smallest drag (fraction of the page side) treated as a box rather than a click. */
export const MIN_DRAG = 0.01;

/** Whether a drag is too small to be a box (a click). */
export function isClick(rect: ViewRect): boolean {
  return rect.right - rect.left < MIN_DRAG && rect.bottom - rect.top < MIN_DRAG;
}

/** Options of {@link annotationOperation}. */
export interface AnnotationInput {
  tool: AnnotationTool;
  page: number;
  rect: ViewRect;
  geometry: PageGeometry;
  /** `#rrggbb` colour. */
  color: string;
  /** Note text (text tool) or stamp label (stamp tool). */
  text?: string;
}

/** Default box (fractions of the page) placed at a click for tools that need an area. */
const CLICK_BOX: Readonly<Record<AnnotationTool, { w: number; h: number }>> = {
  highlight: { w: 0.25, h: 0.03 },
  text: { w: 0, h: 0 },
  rectangle: { w: 0.2, h: 0.12 },
  stamp: { w: 0.3, h: 0.08 },
};

/** Grow a click into the default box of `tool`, keeping it on the page. */
export function boxAt(rect: ViewRect, tool: AnnotationTool): ViewRect {
  if (!isClick(rect)) return rect;
  const { w, h } = CLICK_BOX[tool];
  const left = Math.min(rect.left, 1 - w);
  const top = Math.min(rect.top, 1 - h);
  return { left, top, right: left + w, bottom: top + h };
}

/**
 * The edit operation adding an annotation drawn with `tool`, or null when it is
 * incomplete (a text note without text).
 *
 * A click with the text tool adds a sticky note at that point; a dragged box adds
 * a visible free-text box. Other tools use the dragged box, or a default box at a click.
 */
export function annotationOperation(input: AnnotationInput): EditOperation | null {
  const color = input.color.replace(/^#/, "").toUpperCase();
  const { page, geometry, tool } = input;
  if (tool === "text") {
    const text = (input.text ?? "").trim();
    if (!text) return null;
    if (isClick(input.rect)) {
      const point = toPdfPoint(input.rect.left, input.rect.top, geometry);
      return { op: "add_text_annotation", params: { page, text, point, color } };
    }
    return { op: "add_text_annotation", params: { page, text, rect: toPdfRect(input.rect, geometry), color } };
  }
  const rect = toPdfRect(boxAt(input.rect, tool), geometry);
  if (tool === "highlight") return { op: "add_highlight", params: { page, rects: [rect], color } };
  if (tool === "rectangle") return { op: "add_rectangle", params: { page, rect, color } };
  const label = (input.text ?? "").trim() || STAMP_LABELS[0]!;
  return { op: "add_stamp", params: { page, label, rect, color } };
}
