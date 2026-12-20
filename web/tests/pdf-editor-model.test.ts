import { describe, expect, it } from "vitest";
import {
  clampSelection,
  deleteOperation,
  describeOperations,
  dropTarget,
  EMPTY_SELECTION,
  isIdentity,
  movePermutation,
  pagesAfterReorder,
  reorderOperation,
  rotateOperation,
  select,
  selectAll,
  selectionLabel,
  stepTarget,
} from "../src/pdf-editor-model";

describe("selection", () => {
  it("replaces, toggles and extends", () => {
    let s = select(EMPTY_SELECTION, 2, "single");
    expect(s).toEqual({ pages: [2], anchor: 2 });
    s = select(s, 0, "toggle");
    expect(s).toEqual({ pages: [0, 2], anchor: 0 });
    s = select(s, 2, "toggle");
    expect(s).toEqual({ pages: [0], anchor: 2 });
    s = select({ pages: [1], anchor: 1 }, 4, "range");
    expect(s).toEqual({ pages: [1, 2, 3, 4], anchor: 1 });
    expect(select(s, 0, "range")).toEqual({ pages: [0, 1], anchor: 1 });
    // Without an anchor a range click is a plain click.
    expect(select(EMPTY_SELECTION, 3, "range")).toEqual({ pages: [3], anchor: 3 });
  });

  it("selects all and clamps to the page count", () => {
    expect(selectAll(3)).toEqual({ pages: [0, 1, 2], anchor: 0 });
    expect(selectAll(0)).toEqual({ pages: [], anchor: null });
    expect(clampSelection({ pages: [0, 3, 4], anchor: 4 }, 4)).toEqual({ pages: [0, 3], anchor: 0 });
    expect(clampSelection({ pages: [1], anchor: 1 }, 4)).toEqual({ pages: [1], anchor: 1 });
    expect(clampSelection({ pages: [5], anchor: 5 }, 2)).toEqual({ pages: [], anchor: null });
  });

  it("labels the selection", () => {
    expect(selectionLabel(0, 0)).toBe("沒有頁面");
    expect(selectionLabel(0, 5)).toBe("共 5 頁");
    expect(selectionLabel(2, 5)).toBe("已選取 2 頁（共 5 頁）");
  });
});

describe("movePermutation", () => {
  it.each([
    // count, pages, target, expected order
    [4, [0], 3, [1, 2, 0, 3]],
    [4, [0], 4, [1, 2, 3, 0]],
    [4, [3], 0, [3, 0, 1, 2]],
    [5, [1, 3], 0, [1, 3, 0, 2, 4]],
    [5, [1, 3], 5, [0, 2, 4, 1, 3]],
    [5, [0, 4], 2, [1, 0, 4, 2, 3]],
    [3, [1], 1, [0, 1, 2]],
    [3, [1], 2, [0, 1, 2]],
    [3, [2, 0, 2], 1, [0, 2, 1]],
    [3, [7, -1], 0, [0, 1, 2]],
    [3, [0], 99, [1, 2, 0]],
  ])("moves %i pages %j before %i", (count, pages, target, expected) => {
    const order = movePermutation(count, pages, target);
    expect(order).toEqual(expected);
    expect([...order].sort((a, b) => a - b)).toEqual(Array.from({ length: count }, (_, i) => i));
  });

  it("tracks the moved pages and detects no-op moves", () => {
    const order = movePermutation(5, [1, 3], 0);
    expect(pagesAfterReorder(order, [1, 3])).toEqual([0, 1]);
    expect(isIdentity(movePermutation(3, [1], 2))).toBe(true);
    expect(isIdentity([1, 0])).toBe(false);
    expect(reorderOperation([0, 1, 2])).toBeNull();
    expect(reorderOperation([])).toBeNull();
    expect(reorderOperation(order)).toEqual({ op: "reorder_pages", params: { order: [1, 3, 0, 2, 4] } });
  });

  it("computes drop targets and single steps", () => {
    expect(dropTarget(2, 10, 100)).toBe(2);
    expect(dropTarget(2, 60, 100)).toBe(3);
    expect(dropTarget(2, 60, 0)).toBe(2);
    expect(stepTarget(5, [], 1)).toBeNull();
    expect(stepTarget(5, [0], -1)).toBeNull();
    expect(stepTarget(5, [4], 1)).toBeNull();
    expect(stepTarget(5, [2, 3], -1)).toBe(1);
    expect(stepTarget(5, [1, 2], 1)).toBe(4);
    expect(movePermutation(5, [1, 2], 4)).toEqual([0, 3, 1, 2, 4]);
    expect(movePermutation(5, [2, 3], 1)).toEqual([0, 2, 3, 1, 4]);
  });
});

describe("operations", () => {
  it("rotates clockwise and counter-clockwise", () => {
    expect(rotateOperation([2, 0, 2], 1)).toEqual({ op: "rotate_pages", params: { angle: 90, pages: [0, 2] } });
    expect(rotateOperation([1], -1)).toEqual({ op: "rotate_pages", params: { angle: 270, pages: [1] } });
    expect(rotateOperation([], 1)).toBeNull();
  });

  it("deletes some but never all pages", () => {
    expect(deleteOperation([3, 1], 4)).toEqual({ op: "delete_pages", params: { pages: [1, 3] } });
    expect(deleteOperation([], 4)).toBeNull();
    expect(deleteOperation([0, 1], 2)).toBeNull();
    expect(deleteOperation([9], 2)).toBeNull();
  });

  it("describes edit steps", () => {
    expect(describeOperations(["rotate_pages"])).toBe("旋轉頁面");
    expect(describeOperations(["reorder_pages", "delete_pages"])).toBe("調整頁序、刪除頁面");
    expect(describeOperations(["custom_op"])).toBe("custom_op");
    expect(describeOperations([])).toBe("編輯");
  });
});
