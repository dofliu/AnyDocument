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
