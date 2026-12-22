import { describe, expect, it } from "vitest";
import {
  annotationOperation,
  boxAt,
  dragRect,
  insertBlankOperation,
  isClick,
  mergeOperation,
  normalizeRotation,
  type PageGeometry,
  removeAnnotationsOperation,
  toPdfPoint,
  toPdfRect,
} from "../src/pdf-editor-model";

const page = (rotation = 0): PageGeometry => ({ box: [10, 20, 310, 420], rotation });

describe("page operations", () => {
  it("inserts a blank page before the first selected page or at the end", () => {
    expect(insertBlankOperation([2, 1], 4)).toEqual({ op: "insert_blank_page", params: { index: 1 } });
    expect(insertBlankOperation([], 4)).toEqual({ op: "insert_blank_page", params: { index: 4 } });
    expect(insertBlankOperation([9], 4)).toEqual({ op: "insert_blank_page", params: { index: 4 } });
    expect(insertBlankOperation([], -1)).toEqual({ op: "insert_blank_page", params: { index: 0 } });
  });

  it("merges unique, non-empty session ids in order", () => {
    expect(mergeOperation(["b", "a", "b", ""])).toEqual({ op: "merge", params: { documents: ["b", "a"] } });
    expect(mergeOperation([])).toBeNull();
    expect(mergeOperation([""])).toBeNull();
  });

  it("removes annotations of the selected pages or of every page", () => {
    expect(removeAnnotationsOperation([3, 1, 3])).toEqual({ op: "remove_annotations", params: { pages: [1, 3] } });
    expect(removeAnnotationsOperation([])).toEqual({ op: "remove_annotations", params: {} });
  });
});

describe("screen to PDF coordinates", () => {
  it("normalises rotations", () => {
    expect([0, 90, 180, 270, 360, -90, 450].map(normalizeRotation)).toEqual([0, 90, 180, 270, 0, 270, 90]);
  });

  it("maps the corners of an unrotated page (origin bottom-left, offset box)", () => {
    expect(toPdfPoint(0, 0, page())).toEqual([10, 420]);
    expect(toPdfPoint(1, 1, page())).toEqual([310, 20]);
    expect(toPdfPoint(0.5, 0.25, page())).toEqual([160, 320]);
  });

  it("maps the top-left corner of rotated pages", () => {
    // Values verified against PDFium renders of rotated pages with an offset CropBox.
    expect(toPdfPoint(0, 0, page(90))).toEqual([10, 20]);
    expect(toPdfPoint(0, 0, page(180))).toEqual([310, 20]);
    expect(toPdfPoint(0, 0, page(270))).toEqual([310, 420]);
    expect(toPdfPoint(0.1, 0.2, page(90))).toEqual([70, 60]);
    expect(toPdfPoint(0.1, 0.2, page(180))).toEqual([280, 100]);
    expect(toPdfPoint(0.1, 0.2, page(270))).toEqual([250, 380]);
  });

  it("clamps points to the page and handles bad input", () => {
    expect(toPdfPoint(-1, 2, page())).toEqual([10, 20]);
    expect(toPdfPoint(Number.NaN, 0, page())).toEqual([10, 420]);
  });

  it("maps a rectangle to a normalised PDF rectangle for every rotation", () => {
    const rect = { left: 0.1, top: 0.2, right: 0.3, bottom: 0.4 };
    expect(toPdfRect(rect, page())).toEqual([40, 260, 100, 340]);
    expect(toPdfRect(rect, page(90))).toEqual([70, 60, 130, 140]);
    expect(toPdfRect(rect, page(180))).toEqual([220, 100, 280, 180]);
    expect(toPdfRect(rect, page(270))).toEqual([190, 300, 250, 380]);
  });

  it("builds drag rectangles in any direction, clamped to the page", () => {
    expect(dragRect({ x: 0.5, y: 0.6 }, { x: 0.2, y: 1.4 })).toEqual({ left: 0.2, top: 0.6, right: 0.5, bottom: 1 });
    expect(isClick(dragRect({ x: 0.5, y: 0.5 }, { x: 0.505, y: 0.5 }))).toBe(true);
    expect(isClick(dragRect({ x: 0.5, y: 0.5 }, { x: 0.6, y: 0.5 }))).toBe(false);
  });

  it("grows a click into the tool's default box inside the page", () => {
    const click = { left: 0.95, top: 0.99, right: 0.95, bottom: 0.99 };
    const box = boxAt(click, "stamp");
    expect(box.right).toBeCloseTo(1);
    expect(box.bottom).toBeCloseTo(1);
    expect(box.right - box.left).toBeCloseTo(0.3);
    const drag = { left: 0.1, top: 0.1, right: 0.4, bottom: 0.3 };
    expect(boxAt(drag, "rectangle")).toBe(drag);
  });
});

describe("annotation operations", () => {
  const rect = { left: 0.1, top: 0.2, right: 0.3, bottom: 0.4 };
  const click = { left: 0.5, top: 0.25, right: 0.5, bottom: 0.25 };

  it("adds highlights, rectangles and stamps over the dragged box", () => {
    const base = { page: 2, rect, geometry: page(), color: "#ffff00" };
    expect(annotationOperation({ ...base, tool: "highlight" })).toEqual({
      op: "add_highlight",
      params: { page: 2, rects: [[40, 260, 100, 340]], color: "FFFF00" },
    });
    expect(annotationOperation({ ...base, tool: "rectangle", color: "#ff0000" })).toEqual({
      op: "add_rectangle",
      params: { page: 2, rect: [40, 260, 100, 340], color: "FF0000" },
    });
    expect(annotationOperation({ ...base, tool: "stamp", color: "#cc0000", text: " DRAFT " })).toEqual({
      op: "add_stamp",
      params: { page: 2, label: "DRAFT", rect: [40, 260, 100, 340], color: "CC0000" },
    });
    expect(annotationOperation({ ...base, tool: "stamp", text: "" })?.params?.label).toBe("APPROVED");
  });

  it("uses a default box when a tool needing an area is clicked", () => {
    const op = annotationOperation({ tool: "rectangle", page: 0, rect: click, geometry: page(), color: "#ff0000" });
    expect(op?.params?.rect).toEqual([160, 272, 220, 320]);
  });

  it("adds a sticky note at a click and a free-text box for a drag", () => {
    const base = { tool: "text" as const, page: 1, geometry: page(), color: "#000000", text: " 請確認 " };
    expect(annotationOperation({ ...base, rect: click })).toEqual({
      op: "add_text_annotation",
      params: { page: 1, text: "請確認", point: [160, 320], color: "000000" },
    });
    expect(annotationOperation({ ...base, rect })).toEqual({
      op: "add_text_annotation",
      params: { page: 1, text: "請確認", rect: [40, 260, 100, 340], color: "000000" },
    });
    expect(annotationOperation({ ...base, rect, text: "  " })).toBeNull();
    const { text: _unused, ...noText } = base;
    expect(annotationOperation({ ...noText, rect })).toBeNull();
  });
});
