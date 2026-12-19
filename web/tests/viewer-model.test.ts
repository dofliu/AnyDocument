import { describe, expect, it } from "vitest";
import {
  BASE_SIZE,
  clampPage,
  clampZoom,
  displaySize,
  escapeRegExp,
  findMatches,
  fitWidthZoom,
  MAX_RENDER_SIZE,
  MAX_ZOOM,
  MIN_ZOOM,
  parsePageInput,
  renderSize,
  segmentText,
  stepZoom,
  unitLabel,
  zoomLabel,
} from "../src/viewer-model";

describe("zoom", () => {
  it("clamps to the supported range", () => {
    expect(clampZoom(0.01)).toBe(MIN_ZOOM);
    expect(clampZoom(99)).toBe(MAX_ZOOM);
    expect(clampZoom(Number.NaN)).toBe(1);
    expect(clampZoom(1.3)).toBe(1.3);
  });

  it("steps through the presets", () => {
    expect(stepZoom(1, 1)).toBe(1.25);
    expect(stepZoom(1, -1)).toBe(0.75);
    expect(stepZoom(1.1, 1)).toBe(1.25);
    expect(stepZoom(1.1, -1)).toBe(1);
    expect(stepZoom(MAX_ZOOM, 1)).toBe(MAX_ZOOM);
    expect(stepZoom(MIN_ZOOM, -1)).toBe(MIN_ZOOM);
  });

  it("labels zoom factors as percentages", () => {
    expect(zoomLabel(1)).toBe("100%");
    expect(zoomLabel(0.755)).toBe("76%");
  });
});

describe("render sizes", () => {
  it("rounds up to cache-friendly steps and honours the pixel ratio", () => {
    expect(renderSize(1)).toBe(1024);
    expect(renderSize(1, 2)).toBe(1792);
    expect(renderSize(0.25)).toBe(256);
    expect(renderSize(4, 2)).toBe(MAX_RENDER_SIZE);
    expect(renderSize(1, Number.NaN)).toBe(1024);
    expect(renderSize(1, 10)).toBe(renderSize(1, 3));
  });

  it("shows pages at the base size times zoom", () => {
    expect(displaySize({ width: 724, height: 1024 }, 1024, 1)).toEqual({ width: 566, height: BASE_SIZE });
    expect(displaySize({ width: 1024, height: 512 }, 1024, 0.5)).toEqual({ width: 400, height: 200 });
  });

  it("keeps small pictures at their own size", () => {
    expect(displaySize({ width: 200, height: 100 }, 1024, 1)).toEqual({ width: 200, height: 100 });
    expect(displaySize({ width: 200, height: 100 }, 2048, 2)).toEqual({ width: 400, height: 200 });
    expect(displaySize({ width: 200, height: 100 }, 2048, 1, 2)).toEqual({ width: 100, height: 50 });
  });

  it("computes the fit-width zoom", () => {
    expect(fitWidthZoom({ width: 1024, height: 512 }, 1024, 400)).toBe(0.5);
    expect(fitWidthZoom({ width: 512, height: 1024 }, 1024, 4000)).toBe(MAX_ZOOM);
    expect(fitWidthZoom({ width: 512, height: 1024 }, 1024, 0)).toBe(1);
  });
});

describe("pages", () => {
  it("clamps indexes", () => {
    expect(clampPage(-1, 5)).toBe(0);
    expect(clampPage(9, 5)).toBe(4);
    expect(clampPage(2.7, 5)).toBe(2);
    expect(clampPage(3, 0)).toBe(0);
    expect(clampPage(Number.NaN, 5)).toBe(0);
  });

  it("parses typed 1-based page numbers", () => {
    expect(parsePageInput(" 3 ", 5)).toBe(2);
    expect(parsePageInput("99", 5)).toBe(4);
    expect(parsePageInput("0", 5)).toBe(0);
    expect(parsePageInput("abc", 5)).toBeNull();
    expect(parsePageInput("-2", 5)).toBeNull();
    expect(parsePageInput("1", 0)).toBeNull();
  });

  it("names render units", () => {
    expect(unitLabel("page")).toBe("頁");
    expect(unitLabel("layout")).toBe("版面");
    expect(unitLabel("frame")).toBe("影格");
    expect(unitLabel("image")).toBe("影像");
    expect(unitLabel("preview")).toBe("預覽");
  });
});

describe("text search", () => {
  it("finds case-insensitive matches", () => {
    expect(findMatches("Hello hello HELLO", "hello")).toEqual([
      { start: 0, end: 5 },
      { start: 6, end: 11 },
      { start: 12, end: 17 },
    ]);
  });

  it("finds Chinese text and treats query whitespace as any whitespace", () => {
    expect(findMatches("繁體中文\n測試，中文", "中文")).toEqual([
      { start: 2, end: 4 },
      { start: 8, end: 10 },
    ]);
    expect(findMatches("Any\n  Document", "any document")).toEqual([{ start: 0, end: 14 }]);
  });

  it("treats regular-expression characters literally", () => {
    expect(escapeRegExp("a.b*(c)")).toBe("a\\.b\\*\\(c\\)");
    expect(findMatches("a.b axb a.b", "a.b")).toEqual([
      { start: 0, end: 3 },
      { start: 8, end: 11 },
    ]);
  });

  it("ignores empty queries and caps the matches", () => {
    expect(findMatches("abc", "   ")).toEqual([]);
    expect(findMatches("aaaa", "a", 2)).toHaveLength(2);
    expect(findMatches("aaaa", "a", 0)).toEqual([]);
  });

  it("splits text into highlighted segments", () => {
    const text = "abcabc";
    expect(segmentText(text, findMatches(text, "b"))).toEqual([
      { text: "a", match: null },
      { text: "b", match: 0 },
      { text: "ca", match: null },
      { text: "b", match: 1 },
      { text: "c", match: null },
    ]);
    expect(segmentText("ab", [])).toEqual([{ text: "ab", match: null }]);
    expect(segmentText("ab", [{ start: 0, end: 2 }])).toEqual([{ text: "ab", match: 0 }]);
    // Overlapping or out-of-range matches are skipped.
    expect(
      segmentText("abc", [
        { start: 0, end: 2 },
        { start: 1, end: 3 },
        { start: 2, end: 9 },
      ]),
    ).toEqual([
      { text: "ab", match: 0 },
      { text: "c", match: null },
    ]);
  });
});
