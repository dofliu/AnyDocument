import { describe, expect, it } from "vitest";
import type { CellData, SheetInfo } from "../src/api";
import {
  alignmentOf,
  alignsRight,
  anchorCell,
  blockOf,
  blockRange,
  cellName,
  clearOperation,
  columnChars,
  columnIndex,
  columnLetter,
  columnPx,
  columnWidthOperations,
  copySheetName,
  DEFAULT_COLUMN_PX,
  displayText,
  editText,
  expandToMerges,
  fillCss,
  formatNumber,
  formatOperation,
  freezeCell,
  frozenCounts,
  gridAxes,
  gridExtent,
  hiddenOperation,
  inRange,
  MAX_COLUMN_PX,
  MAX_GRID_COLUMNS,
  MAX_ROW,
  mergedRanges,
  mergeLayout,
  mergeLosesValues,
  mergeOperation,
  movedSheetIndex,
  moveOverMerges,
  moveSelection,
  newSheetName,
  parseCellName,
  parseInput,
  parseRange,
  parseSelection,
  rangeName,
  rangeOf,
  rangeSize,
  rowHeightOperations,
  rowPoints,
  rowPx,
  selectCell,
  selectedRange,
  selectSpan,
  sheetNameError,
  structureOperations,
  visibleRows,
  visibleSheets,
  writeOperation,
} from "../src/spreadsheet-model";

const cell = (coordinate: string, value: CellData["value"], extra: Partial<CellData> = {}): CellData => {
  const pos = parseCellName(coordinate)!;
  return { coordinate, row: pos.row, column: pos.col, value, type: typeof value === "number" ? "number" : "string", formula: null, ...extra };
};

describe("cell names", () => {
  it("converts column letters both ways", () => {
    expect(columnLetter(1)).toBe("A");
    expect(columnLetter(26)).toBe("Z");
    expect(columnLetter(27)).toBe("AA");
    expect(columnLetter(702)).toBe("ZZ");
    expect(columnLetter(703)).toBe("AAA");
    expect(columnLetter(16384)).toBe("XFD");
    expect(() => columnLetter(0)).toThrow(RangeError);
    expect(columnIndex("a")).toBe(1);
    expect(columnIndex("AA")).toBe(27);
    expect(columnIndex("XFD")).toBe(16384);
    expect(columnIndex("XFE")).toBeNull();
    expect(columnIndex("A1")).toBeNull();
    expect(columnIndex("ABCD")).toBeNull();
  });

  it("parses A1 names and ranges", () => {
    expect(parseCellName("b12")).toEqual({ row: 12, col: 2 });
    expect(parseCellName(" $C$3 ")).toEqual({ row: 3, col: 3 });
    expect(parseCellName("A0")).toBeNull();
    expect(parseCellName(`A${MAX_ROW + 1}`)).toBeNull();
    expect(parseCellName("12")).toBeNull();
    expect(cellName({ row: 5, col: 28 })).toBe("AB5");
    expect(parseRange("C3:A1")).toEqual({ top: 1, left: 1, bottom: 3, right: 3 });
    expect(parseRange("B2")).toEqual({ top: 2, left: 2, bottom: 2, right: 2 });
    expect(parseRange("A1:B2:C3")).toBeNull();
    expect(parseRange("A1:?")).toBeNull();
    expect(rangeName({ top: 2, left: 2, bottom: 2, right: 2 })).toBe("B2");
    expect(rangeName({ top: 1, left: 1, bottom: 3, right: 4 })).toBe("A1:D3");
    expect(rangeSize({ top: 1, left: 1, bottom: 3, right: 4 })).toBe(12);
  });
});

describe("selection", () => {
  it("covers the rectangle between anchor and focus", () => {
    const range = rangeOf({ anchor: { row: 5, col: 4 }, focus: { row: 2, col: 1 } });
    expect(range).toEqual({ top: 2, left: 1, bottom: 5, right: 4 });
    expect(inRange(range, { row: 3, col: 2 })).toBe(true);
    expect(inRange(range, { row: 6, col: 2 })).toBe(false);
  });

  it("moves, extends and stays inside the grid", () => {
    const start = selectCell({ row: 2, col: 2 });
    expect(moveSelection(start, 1, 0, false, 10, 10)).toEqual(selectCell({ row: 3, col: 2 }));
    const extended = moveSelection(start, 2, 3, true, 10, 10);
    expect(extended).toEqual({ anchor: { row: 2, col: 2 }, focus: { row: 4, col: 5 } });
    expect(moveSelection(start, -5, -5, false, 10, 10)).toEqual(selectCell({ row: 1, col: 1 }));
    expect(moveSelection(start, 50, 50, false, 10, 10)).toEqual(selectCell({ row: 10, col: 10 }));
  });
});

describe("grid extent and data blocks", () => {
  it("leaves room to grow and follows the active cell", () => {
    expect(gridExtent({ rows: 0, columns: 0 })).toEqual({ rows: 100, columns: 26 });
    expect(gridExtent({ rows: 300, columns: 40 })).toEqual({ rows: 350, columns: 45 });
    expect(gridExtent({ rows: 0, columns: 0 }, { row: 500, col: 30 })).toEqual({ rows: 520, columns: 33 });
    expect(gridExtent({ rows: MAX_ROW, columns: 5000 })).toEqual({ rows: MAX_ROW, columns: MAX_GRID_COLUMNS });
  });

  it("maps rows to blocks of 100 rows", () => {
    expect(blockOf(1)).toBe(0);
    expect(blockOf(100)).toBe(0);
    expect(blockOf(101)).toBe(1);
    expect(blockRange(0, 26)).toBe("A1:Z100");
    expect(blockRange(2, 28)).toBe("A201:AB300");
  });

  it("computes the rows to render for a scroll position", () => {
    const { rows } = gridAxes(undefined);
    expect(visibleRows(rows, 0, 240, 100, 0, 0)).toEqual({ first: 1, last: 10 });
    expect(visibleRows(rows, 240, 240, 100, 0, 5)).toEqual({ first: 6, last: 25 });
    expect(visibleRows(rows, 0, 240, 3)).toEqual({ first: 1, last: 3 });
    // Two frozen rows cover the first 48 px of the viewport.
    expect(visibleRows(rows, 0, 240, 100, 2, 0)).toEqual({ first: 3, last: 10 });
    expect(visibleRows(rows, 240, 240, 100, 2, 0)).toEqual({ first: 13, last: 20 });
    expect(visibleRows(rows, 240, 240, 100, 2, 50)).toEqual({ first: 3, last: 70 });
    // Tall and hidden rows.
    const uneven = gridAxes({ row_heights: { 1: 75 }, hidden_rows: [2, 3] }).rows;
    expect(visibleRows(uneven, 0, 240, 100, 0, 0)).toEqual({ first: 1, last: 8 });
    expect(visibleRows(uneven, 120, 48, 100, 0, 1)).toEqual({ first: 1, last: 6 });
  });

  it("converts Excel column widths to pixels", () => {
    expect(columnPx(undefined)).toBe(DEFAULT_COLUMN_PX);
    expect(columnPx(0)).toBe(DEFAULT_COLUMN_PX);
    expect(columnPx(20)).toBe(145);
    expect(columnPx(1)).toBe(24);
    expect(columnPx(10_000)).toBe(MAX_COLUMN_PX);
  });
});

describe("cell input", () => {
  it("turns typed text into values", () => {
    expect(parseInput("")).toBeNull();
    expect(parseInput("42")).toBe(42);
    expect(parseInput("-3.5")).toBe(-3.5);
    expect(parseInput("1e3")).toBe(1000);
    expect(parseInput("1,234,567.5")).toBe(1234567.5);
    expect(parseInput("12%")).toBeCloseTo(0.12);
    expect(parseInput("true")).toBe(true);
    expect(parseInput("FALSE")).toBe(false);
    expect(parseInput("=SUM(A1:A3)")).toBe("=SUM(A1:A3)");
    expect(parseInput("=")).toBe("=");
    expect(parseInput("'007")).toBe("007");
    expect(parseInput("中文")).toBe("中文");
    expect(parseInput("1,2")).toBe("1,2");
    expect(parseInput("12abc")).toBe("12abc");
  });

  it("shows formulas and raw values for editing", () => {
    expect(editText(undefined)).toBe("");
    expect(editText(cell("A1", 6, { type: "formula", formula: "=B1*2" }))).toBe("=B1*2");
    expect(editText(cell("A1", 3.25))).toBe("3.25");
    expect(editText(cell("A1", true, { type: "boolean" }))).toBe("TRUE");
    expect(editText(cell("A1", "文字"))).toBe("文字");
    expect(editText(cell("A1", "007"))).toBe("'007");
    expect(editText(cell("A1", "=not a formula"))).toBe("'=not a formula");
    expect(editText(cell("A1", null))).toBe("");
  });

  it("round-trips the edit text through parseInput", () => {
    for (const c of [cell("A1", "007"), cell("A1", 12.5), cell("A1", "TRUE"), cell("A1", "x y")]) {
      const parsed = parseInput(editText(c));
      expect(parsed).toBe(c.value);
    }
  });
});

describe("cell display", () => {
  it("formats numbers with simple number formats", () => {
    expect(formatNumber(3)).toBe("3");
    expect(formatNumber(0.1 + 0.2)).toBe("0.3");
    expect(formatNumber(1234.5, "#,##0.00")).toBe("1,234.50");
    expect(formatNumber(0.256, "0.0%")).toBe("25.6%");
    expect(formatNumber(2.5, "0")).toBe("3");
    expect(formatNumber(1.5, "yyyy-mm-dd")).toBe("1.5");
    expect(formatNumber(7, "@")).toBe("7");
  });

  it("shows values, booleans, dates and errors", () => {
    expect(displayText(undefined)).toBe("");
    expect(displayText(cell("A1", 1234.5, { number_format: "#,##0" }))).toBe("1,235");
    expect(displayText(cell("A1", false, { type: "boolean" }))).toBe("FALSE");
    expect(displayText(cell("A1", "2026-12-23T00:00:00", { type: "date" }))).toBe("2026-12-23");
    expect(displayText(cell("A1", "2026-12-23T08:30:00", { type: "date" }))).toBe("2026-12-23 08:30:00");
    expect(displayText(cell("A1", "#DIV/0!", { type: "error" }))).toBe("#DIV/0!");
    expect(displayText(cell("A1", null, { type: "formula", formula: "=X" }))).toBe("");
    expect(alignsRight(cell("A1", 3))).toBe(true);
    expect(alignsRight(cell("A1", "2026-01-01", { type: "date" }))).toBe(true);
    expect(alignsRight(cell("A1", "x"))).toBe(false);
    expect(alignsRight(undefined)).toBe(false);
  });

  it("converts ARGB fills to CSS", () => {
    expect(fillCss("FFFFFF00")).toBe("#FFFF00");
    expect(fillCss("c6efce")).toBe("#C6EFCE");
    expect(fillCss("00000000x")).toBeNull();
    expect(fillCss(null)).toBeNull();
  });
});

describe("edit operations", () => {
  it("writes a cell only when the text changed", () => {
    const current = cell("B2", 5);
    expect(writeOperation(0, { row: 2, col: 2 }, "5", current)).toBeNull();
    expect(writeOperation(1, { row: 2, col: 2 }, "6", current)).toEqual({
      op: "set_cell",
      params: { sheet: 1, cell: "B2", value: 6 },
    });
    expect(writeOperation(0, { row: 1, col: 1 }, "=A2+1", undefined)).toEqual({
      op: "set_cell",
      params: { sheet: 0, cell: "A1", value: "=A2+1" },
    });
    expect(writeOperation(0, { row: 2, col: 2 }, "", current)?.params?.value).toBeNull();
  });

  it("clears a cell or range that holds values", () => {
    const cells = new Map([["B2", cell("B2", 5)]]);
    expect(clearOperation(0, { top: 1, left: 1, bottom: 1, right: 1 }, cells)).toBeNull();
    expect(clearOperation(0, { top: 2, left: 2, bottom: 2, right: 2 }, cells)).toEqual({
      op: "set_cell",
      params: { sheet: 0, cell: "B2", value: null },
    });
    expect(clearOperation(2, { top: 1, left: 1, bottom: 3, right: 3 }, cells)).toEqual({
      op: "clear_range",
      params: { sheet: 2, range: "A1:C3" },
    });
  });

  it("lists visible sheets as tabs", () => {
    const sheet = (index: number, state: string) => ({ index, name: `S${index}`, state, dimensions: null, rows: 0, columns: 0 });
    expect(visibleSheets([sheet(0, "visible"), sheet(1, "hidden"), sheet(2, "visible")]).map((s) => s.index)).toEqual([0, 2]);
    expect(visibleSheets([sheet(0, "hidden")]).map((s) => s.index)).toEqual([0]);
  });
});

describe("whole rows and columns", () => {
  it("names and parses spans", () => {
    expect(rangeName(rangeOf(selectSpan("cols", 4, 2)))).toBe("B:D");
    expect(rangeName(rangeOf(selectSpan("rows", 3)))).toBe("3:3");
    expect(parseSelection("$b:D")).toEqual(selectSpan("cols", 2, 4));
    expect(parseSelection(" 2 : 4 ")).toEqual(selectSpan("rows", 2, 4));
    expect(parseSelection("A1:B2")).toEqual({ anchor: { row: 1, col: 1 }, focus: { row: 2, col: 2 } });
    for (const bad of ["0:4", "1:1048577", "A:XFE", "A:3", ""]) expect(parseSelection(bad)).toBeNull();
  });

  it("extends spans along their own axis and collapses on a plain move", () => {
    const cols = selectSpan("cols", 2);
    expect(moveSelection(cols, 1, 0, true, 100, 26)).toEqual(cols);
    expect(moveSelection(cols, 0, -5, true, 100, 26)).toEqual(selectSpan("cols", 2, 1));
    expect(moveSelection(selectSpan("rows", 9), 1, 3, true, 100, 26)).toEqual(selectSpan("rows", 9, 10));
    expect(moveSelection(cols, 1, 0, false, 100, 26)).toEqual(selectCell({ row: 2, col: 2 }));
  });

  it("cuts clearing to the used range and ignores formatting-only cells", () => {
    const used = { rows: 5, columns: 3 };
    const clear = (s: ReturnType<typeof selectSpan>) => clearOperation(0, rangeOf(s), new Map(), used);
    expect(clear(selectSpan("cols", 2, 9))?.params?.range).toBe("B1:C5");
    expect(clear(selectSpan("rows", 4, 8))?.params?.range).toBe("A4:C5");
    expect(clear(selectSpan("cols", 4))).toBeNull();
    expect(clearOperation(0, rangeOf(selectSpan("rows", 1)), new Map())).toBeNull();
    const blank = new Map([["A1", cell("A1", null, { type: "blank" })]]);
    expect(clearOperation(0, parseRange("A1")!, blank)).toBeNull();
  });
});

describe("sheets", () => {
  const sheet = (index: number, name: string, state = "visible"): SheetInfo => ({ index, name, state, dimensions: null, rows: 0, columns: 0 });
  const sheets = [sheet(0, "資料"), sheet(1, "Hidden", "hidden"), sheet(2, "工作表1")];

  it("checks names like the server", () => {
    expect(sheetNameError("新的", sheets)).toBeNull();
    expect(sheetNameError("資料", sheets, 0)).toBeNull();
    expect(sheetNameError("  ", sheets)).toContain("不可空白");
    expect(sheetNameError("字".repeat(31), sheets)).toBeNull();
    expect(sheetNameError("字".repeat(32), sheets)).toContain("31");
    for (const bad of ["a[b", "a]b", "a:b", "a*b", "a?b", "a/b", "a\\b"]) expect(sheetNameError(bad, sheets)).toContain("不可包含");
    expect(sheetNameError("'a", sheets)).toContain("單引號");
    expect(sheetNameError("HIDDEN", sheets)).toContain("已有");
  });

  it("finds free names", () => {
    expect(newSheetName(sheets)).toBe("工作表2");
    expect(copySheetName("資料", sheets)).toBe("資料 (2)");
    expect(copySheetName("資料", [...sheets, sheet(3, "資料 (2)")])).toBe("資料 (3)");
    expect(copySheetName("長".repeat(31), sheets)).toBe(`${"長".repeat(27)} (2)`);
  });

  it("steps over hidden sheets when moving", () => {
    expect(movedSheetIndex(sheets, 0, 1)).toBe(2);
    expect(movedSheetIndex(sheets, 2, -1)).toBe(0);
    expect(movedSheetIndex(sheets, 0, -1)).toBeNull();
    expect(movedSheetIndex(sheets, 2, 1)).toBeNull();
    expect(movedSheetIndex(sheets, 1, 1)).toBeNull();
  });
});

describe("formatting", () => {
  it("builds the edit operations", () => {
    const range = parseRange("B2:C3")!;
    expect(formatOperation(1, range, { kind: "bold", on: true })).toEqual({ op: "set_font", params: { sheet: 1, range: "B2:C3", bold: true } });
    expect(formatOperation(0, range, { kind: "italic", on: false }).params!.italic).toBe(false);
    expect(formatOperation(0, range, { kind: "fill", color: "#ffcc00" }).params!.color).toBe("FFCC00");
    expect(formatOperation(0, range, { kind: "fill", color: null }).params!.color).toBeNull();
    expect(formatOperation(0, range, { kind: "align", align: "right" }).params!.horizontal).toBe("right");
    expect(formatOperation(0, range, { kind: "align", align: null }).params!.horizontal).toBe("general");
    expect(formatOperation(0, range, { kind: "number", code: "0%" })).toEqual({ op: "set_number_format", params: { sheet: 0, range: "B2:C3", format: "0%" } });
  });

  it("honours explicit alignment and currency formats", () => {
    expect(alignsRight(cell("A1", 5, { horizontal: "left" }))).toBe(false);
    expect(alignsRight(cell("A1", "x", { horizontal: "right" }))).toBe(true);
    expect(alignmentOf(cell("A1", 5, { horizontal: "general" }))).toBeNull();
    expect(alignsRight(cell("A1", 5, { horizontal: "general" }))).toBe(true);
    expect(formatNumber(-1234.5, '"$"#,##0.00')).toBe("-$1,234.50");
    expect(formatNumber(-0.001, "0.00")).toBe("0.00");
    expect(formatNumber(-0.5, "0%")).toBe("-50%");
  });

  it("converts and applies column widths", () => {
    for (const px of [24, 64, 100, 333]) expect(columnPx(columnChars(px))).toBe(px);
    const columns = (s: Parameters<typeof columnWidthOperations>[3], col: number) =>
      columnWidthOperations(0, col, 75, s).map((o) => o.params!.column);
    expect(columnWidthOperations(2, 2, 75, selectCell({ row: 1, col: 1 }))).toEqual([
      { op: "set_column_width", params: { sheet: 2, column: "B", width: 10 } },
    ]);
    expect(columns(selectSpan("cols", 2, 4), 3)).toEqual(["B", "C", "D"]);
    expect(columns(selectSpan("cols", 2, 4), 5)).toEqual(["E"]);
    expect(columns(selectSpan("cols", 1, 101), 5)).toEqual(["E"]); // more than one request may carry
    expect(columns(selectSpan("rows", 2, 4), 3)).toEqual(["C"]);
  });
});

describe("merged cells", () => {
  const merges = mergedRanges({ merged: ["B2:C3", "C4:D4", "bad", "E9"] });

  it("reads the merged ranges of a sheet", () => {
    expect(merges).toEqual([
      { top: 2, left: 2, bottom: 3, right: 3 },
      { top: 4, left: 3, bottom: 4, right: 4 },
    ]);
    expect(mergedRanges({})).toEqual([]);
    expect(mergedRanges(undefined)).toEqual([]);
    expect(anchorCell(merges, { row: 3, col: 3 })).toEqual({ row: 2, col: 2 });
    expect(anchorCell(merges, { row: 1, col: 1 })).toEqual({ row: 1, col: 1 });
  });

  it("grows ranges until no merge is cut", () => {
    expect(rangeName(expandToMerges(parseRange("A3:B3")!, merges))).toBe("A2:C3");
    // Covering the first merge's column C reaches the second one in row 4.
    expect(rangeName(expandToMerges(parseRange("B3:B4")!, merges))).toBe("B2:D4");
    expect(rangeName(expandToMerges(parseRange("A1")!, merges))).toBe("A1");
    // Whole columns may cut through merges.
    expect(rangeName(selectedRange(parseSelection("B:B")!, merges))).toBe("B:B");
  });

  it("moves over merges as one cell", () => {
    const step = (from: string, dRow: number, dCol: number, extend = false) =>
      moveOverMerges(parseSelection(from)!, dRow, dCol, extend, 100, 26, merges);
    expect(cellName(step("B2", 1, 0).focus)).toBe("B4");
    expect(cellName(step("B2", 0, 1).focus)).toBe("D2");
    expect(cellName(step("B2", -1, 0).focus)).toBe("B1");
    expect(cellName(step("B2", 0, -1).focus)).toBe("A2");
    expect(cellName(step("D3", 0, -1).focus)).toBe("B2");
    expect(rangeName(selectedRange(step("A2", 0, 1, true), merges))).toBe("A2:C3");
    expect(step("B:B", 0, 1, true).span).toBe("cols");
  });

  it("lays merges out within the rendered rows and columns", () => {
    const upTo = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => from + i);
    const layout = mergeLayout(merges, [[], upTo(3, 10)], [[], [1, 2, 3]]);
    expect(layout.get("B3")).toEqual({ anchor: { row: 2, col: 2 }, rowSpan: 1, colSpan: 2 });
    expect(layout.get("C3")).toBeNull();
    expect(layout.get("C4")).toEqual({ anchor: { row: 4, col: 3 }, rowSpan: 1, colSpan: 1 });
    expect(layout.has("B2")).toBe(false);
    expect(mergeLayout(merges, [[], upTo(5, 10)], [[], upTo(1, 26)]).size).toBe(0);
  });

  it("draws one piece of a merge per pane and leaves out hidden rows and columns", () => {
    const wide = mergedRanges({ merged: ["A1:D3"] });
    const cut = mergeLayout(wide, [[1], [2, 3, 4]], [[1], [2, 3, 4, 5]]);
    const anchor = { row: 1, col: 1 };
    expect(cut.get("A1")).toEqual({ anchor, rowSpan: 1, colSpan: 1, piece: { row: 1, col: 1 } });
    expect(cut.get("B1")).toEqual({ anchor, rowSpan: 1, colSpan: 3, piece: { row: 1, col: 2 } });
    expect(cut.get("A2")).toEqual({ anchor, rowSpan: 2, colSpan: 1, piece: { row: 2, col: 1 } });
    expect(cut.get("B2")).toEqual({ anchor, rowSpan: 2, colSpan: 3, piece: { row: 2, col: 2 } });
    expect(cut.get("C3")).toBeNull();
    const hidden = mergeLayout(wide, [[], [2, 5]], [[], [1, 2, 4]]);
    expect(hidden.get("A2")).toEqual({ anchor, rowSpan: 1, colSpan: 3 });
    expect(mergeLayout(wide, [[], [4, 5]], [[], [1]]).size).toBe(0);
    expect(mergeLayout(wide, [[], [1]], [[], [5]]).size).toBe(0);
  });

  it("builds merge and unmerge operations", () => {
    const op = (text: string) => mergeOperation(1, parseSelection(text)!, merges);
    expect(op("A5:B6")).toEqual({ op: "merge_cells", params: { sheet: 1, range: "A5:B6" } });
    expect(op("C3")).toEqual({ op: "unmerge_cells", params: { sheet: 1, range: "B2:C3" } });
    expect(op("C:C")).toEqual({ op: "unmerge_cells", params: { sheet: 1, range: "C1:C1048576" } });
    expect(op("A1")).toBeNull();
    expect(op("F:G")).toBeNull();
  });

  it("notices values a merge would drop", () => {
    const at = (name: string, type = "string") => {
      const pos = parseCellName(name)!;
      return [name, { coordinate: name, row: pos.row, column: pos.col, value: "x", type, formula: null }] as [string, CellData];
    };
    const range = parseRange("A1:B2")!;
    expect(mergeLosesValues(range, new Map([at("A1"), at("C1"), at("B2", "blank")]))).toBe(false);
    expect(mergeLosesValues(range, new Map([at("B2")]))).toBe(true);
  });
});

describe("row heights, hidden and frozen rows and columns", () => {
  it("reads the geometry of a sheet", () => {
    const { rows, columns } = gridAxes({
      row_heights: { 2: 30, 3: 0, 4: 15 },
      hidden_rows: [6],
      column_widths: { A: 20, B: 0 },
      hidden_columns: ["D", "A", "?"],
    });
    expect([1, 2, 3, 4, 5, 6].map((i) => rows.size(i))).toEqual([24, 48, 0, 24, 24, 0]);
    expect([1, 2, 3, 4].map((i) => columns.size(i))).toEqual([0, 0, 64, 0]);
    expect(frozenCounts({ freeze_panes: "C4" })).toEqual({ rows: 3, columns: 2 });
    expect(frozenCounts({ freeze_panes: null })).toEqual({ rows: 0, columns: 0 });
    expect(frozenCounts(undefined)).toEqual({ rows: 0, columns: 0 });
  });

  it("converts and applies row heights", () => {
    for (const px of [4, 20, 24, 100, 654]) expect(rowPx(rowPoints(px))).toBe(px);
    expect([rowPx(15), rowPx(0), rowPx(1), rowPx(409), rowPx(NaN)]).toEqual([24, 0, 4, 654, 24]);
    const rows = (s: Parameters<typeof rowHeightOperations>[3], row: number) => rowHeightOperations(0, row, 48, s).map((o) => o.params!.row);
    expect(rowHeightOperations(1, 2, 48, selectCell({ row: 9, col: 1 }))).toEqual([{ op: "set_row_height", params: { sheet: 1, row: 2, height: 30 } }]);
    expect(rows(selectSpan("rows", 2, 4), 3)).toEqual([2, 3, 4]);
    expect(rows(selectSpan("rows", 2, 4), 5)).toEqual([5]);
    expect(rows(selectSpan("rows", 1, 101), 5)).toEqual([5]);
    expect(rows(selectSpan("cols", 2, 4), 3)).toEqual([3]);
  });

  it("builds hide and freeze operations", () => {
    expect(hiddenOperation(0, "rows", 2, 5, true)).toEqual({ op: "set_hidden", params: { sheet: 0, rows: [2, 5], hidden: true } });
    expect(hiddenOperation(1, "cols", 2, 27, false)).toEqual({ op: "set_hidden", params: { sheet: 1, cols: ["B", "AA"], hidden: false } });
    const freeze = (text: string) => freezeCell(rangeOf(parseSelection(text)!));
    expect([freeze("B3:C9"), freeze("3:4"), freeze("C:D"), freeze("A1"), freeze("A:B")]).toEqual(["B3", "A3", "C1", null, null]);
  });

  it("moves over hidden rows and columns, also out of merges", () => {
    const axes = gridAxes({ hidden_rows: [2, 3, 7], hidden_columns: ["B"] });
    const merges = mergedRanges({ merged: ["C5:C6"] });
    const step = (from: string, dRow: number, dCol: number, extend = false) =>
      rangeName(rangeOf(moveOverMerges(parseSelection(from)!, dRow, dCol, extend, 100, 26, merges, axes)));
    expect(step("A1", 1, 0)).toBe("A4");
    expect(step("A4", -1, 0)).toBe("A1");
    expect(step("A1", 0, 1)).toBe("C1");
    expect(step("C5", 1, 0)).toBe("C8");
    expect(step("C8", -1, 0)).toBe("C5");
    expect(step("A1", 1, 0, true)).toBe("A1:A4");
    expect(step("1:1", 1, 0, true)).toBe("1:4");
    expect(step("A:A", 0, 1, true)).toBe("A:C");
    expect(step("Z100", 1, 1)).toBe("Z100");
  });
});

describe("structureOperations", () => {
  it("inserts and deletes as many rows or columns as the range has", () => {
    expect(structureOperations(0, "insert", "rows", parseRange("B3:C5")!)).toEqual([{ op: "insert_rows", params: { sheet: 0, at: 3, amount: 3 } }]);
    expect(structureOperations(2, "delete", "cols", parseRange("B3:C5")!)).toEqual([{ op: "delete_cols", params: { sheet: 2, at: "B", amount: 2 } }]);
  });

  it("splits large counts and refuses what one request cannot do", () => {
    const amounts = structureOperations(0, "delete", "rows", rangeOf(parseSelection("5:25004")!))!.map((o) => [o.params?.at, o.params?.amount]);
    expect(amounts).toEqual([[5, 10000], [5, 10000], [5, 5000]]);
    expect(structureOperations(0, "delete", "rows", rangeOf(parseSelection("A:A")!))).toBeNull();
  });
});
