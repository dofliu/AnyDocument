import { describe, expect, it } from "vitest";
import type { CellData } from "../src/api";
import {
  clipBlock,
  copiedCells,
  makeClip,
  parseTsv,
  pasteOperations,
  pasteProblem,
  pasteRange,
  rememberClip,
  textBlock,
  toTsv,
  type PasteBlock,
  type PasteValue,
} from "../src/spreadsheet-clipboard";
import { parseCellName, parseRange } from "../src/spreadsheet-model";

const range = (text: string) => parseRange(text)!;

function cellMap(cells: Record<string, Partial<CellData>>): Map<string, CellData> {
  return new Map(
    Object.entries(cells).map(([coordinate, cell]) => {
      const { row, col } = parseCellName(coordinate)!;
      return [coordinate, { coordinate, row, column: col, value: null, type: "string", formula: null, ...cell }];
    }),
  );
}

describe("tab separated text", () => {
  it("quotes only fields that need it and reads them back", () => {
    const rows = [["a", "b\tc", "第一行\n第二行"], ['"引" 號', 'say "hi"', ""], ["", "", "z"]];
    const text = toTsv(rows);
    expect(text).toBe('a\t"b\tc"\t"第一行\n第二行"\n"""引"" 號"\tsay "hi"\t\n\t\tz');
    expect(parseTsv(text)).toEqual(rows);
    expect(toTsv([["a\r\nb"]])).toBe('"a\nb"');
  });

  it("reads other programs' text: CRLF, final line break, short rows and loose quotes", () => {
    expect(parseTsv("1\t2\r\n3\r\n")).toEqual([["1", "2"], ["3", ""]]);
    expect(parseTsv("x")).toEqual([["x"]]);
    expect(parseTsv("\n")).toEqual([[""]]);
    expect(parseTsv("a\n\n")).toEqual([["a"], [""]]);
    expect(parseTsv("a\t")).toEqual([["a", ""]]);
    expect(parseTsv('"Hi" he said\t5"\n"open')).toEqual([['"Hi" he said', '5"'], ['"open', ""]]);
    expect(parseTsv('""\t"a""b\r\nc"')).toEqual([["", 'a"b\nc']]);
  });

  it("turns text into typed values", () => {
    const { rows, source } = textBlock("1,234\t12%\tTRUE\t'x\t=A1+1\t\ta\u0001b");
    expect(rows).toEqual([[1234, 0.12, true, "'x", "=A1+1", null, "ab"]]);
    expect(source).toBeUndefined();
  });
});

describe("copied cells", () => {
  const cells = cellMap({
    A1: { value: 0.5, type: "number", number_format: "0%" },
    B1: { value: 7, type: "formula", formula: "=A1+6.5" },
    A2: { value: "=文字" },
    B2: { value: "2026-01-05T00:00:00", type: "date" },
    A3: { value: "#N/A", type: "error" },
    B3: { type: "blank" },
  });
  const clip = makeClip("d1", range("A1:B4"), cells);

  it("puts the shown text on the clipboard and keeps formulas and types aside", () => {
    expect(clip.text).toBe("50%\t7\n=文字\t2026-01-05\n#N/A\t\n\t");
    const block = clipBlock(clip, "d1");
    expect(block.rows).toEqual([
      [0.5, "=A1+6.5"],
      [{ type: "text", value: "=文字" }, { type: "date", value: "2026-01-05T00:00:00" }],
      ["#N/A", null],
      [null, null],
    ]);
    expect(block.source).toEqual(range("A1:B4"));
  });

  it("pastes results instead of formulas into another document", () => {
    const block = clipBlock(clip, "d2");
    expect(block.rows[0]).toEqual([0.5, 7]);
    expect(block.source).toBeUndefined();
  });

  it("recognises its own copy only", () => {
    rememberClip(clip);
    expect(copiedCells(clip.id, "whatever")).toBe(clip);
    expect(copiedCells("other", clip.text)).toBeNull();
    expect(copiedCells("", clip.text)).toBeNull();
    const byText = { ...clip, textOnly: true };
    rememberClip(byText);
    expect(copiedCells("", clip.text.replace(/\n/g, "\r\n"))).toBe(byText);
    expect(copiedCells("", "other")).toBeNull();
  });
});

describe("pasting", () => {
  const block: PasteBlock = { rows: [[1, 2], [3, null]] };

  it("repeats the block when the selection is a multiple of it", () => {
    expect(pasteRange(block, range("B2"))).toEqual(range("B2:C3"));
    expect(pasteRange(block, range("B2:E3"))).toEqual(range("B2:E3"));
    expect(pasteRange(block, range("B2:D5"))).toEqual(range("B2:C3"));
    expect(pasteRange(block, range("B2:E5"), true)).toEqual(range("B2:C3"));
    expect(pasteOperations(1, block, range("B2:E5"))).toEqual([
      { op: "set_range", params: { sheet: 1, top_left: "B2", rows: [[1, 2, 1, 2], [3, null, 3, null], [1, 2, 1, 2], [3, null, 3, null]] } },
    ]);
  });

  it("refuses values inside merged cells, areas off the sheet and very large ones", () => {
    expect(pasteProblem(block, range("A1:B2"), [range("B2:C2"), range("H1:I1")])).toBeNull();
    expect(pasteProblem(block, range("A1:B2"), [range("A1:B1")])).toContain("A1:B1");
    expect(pasteProblem(block, range("A1:B2"), [range("B1:B2")])).toBeNull();
    // A merge above the target only shows its covered part.
    expect(pasteProblem(block, range("A2:B3"), [range("A1:A2")])).toContain("A1:A2");
    expect(pasteProblem(block, { ...range("A1048576"), bottom: 1_048_577 }, [])).toContain("超出工作表");
    expect(pasteProblem({ rows: [[1]] }, range("A1:B50001"), [])).toContain("100,000");
  });

  it("splits long blocks and keeps the source of each part", () => {
    const parts = (height: number, target: string) => {
      const rows: PasteValue[][] = Array.from({ length: height }, (_, i) => [i]);
      const ops = pasteOperations(0, { rows, source: range(`C5:C${4 + height}`) }, range(target));
      return ops.map(({ params = {} }) => {
        const written = params.rows as number[][];
        return [params.top_left, written.length, written[0]![0], params.source];
      });
    };
    expect(parts(12_000, "A1:A24000")).toEqual([
      ["A1", 10_000, 0, "C5:C10004"],
      ["A10001", 2_000, 10_000, "C10005:C12004"],
      ["A12001", 10_000, 0, "C5:C10004"],
      ["A22001", 2_000, 10_000, "C10005:C12004"],
    ]);
    expect(parts(3, "A1:A12000")).toEqual([["A1", 9_999, 0, "C5:C7"], ["A10000", 2_001, 0, "C5:C7"]]);
  });
});
