import { describe, expect, it } from "vitest";
import type { CellData } from "../src/api";
import {
  alignsRight,
  blockOf,
  blockRange,
  cellName,
  clearOperation,
  columnIndex,
  columnLetter,
  columnPx,
  DEFAULT_COLUMN_PX,
  displayText,
  editText,
  fillCss,
  formatNumber,
  gridExtent,
  inRange,
  MAX_COLUMN_PX,
  MAX_GRID_COLUMNS,
  MAX_ROW,
  moveSelection,
  parseCellName,
  parseInput,
  parseRange,
  rangeName,
  rangeOf,
  rangeSize,
  selectCell,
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
    expect(visibleRows(0, 240, 100, 0)).toEqual({ first: 1, last: 10 });
    expect(visibleRows(240, 240, 100, 5)).toEqual({ first: 6, last: 25 });
    expect(visibleRows(0, 240, 3)).toEqual({ first: 1, last: 3 });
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
