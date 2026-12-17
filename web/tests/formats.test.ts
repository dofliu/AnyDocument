import { describe, expect, it } from "vitest";
import {
  acceptAttribute,
  formatBytes,
  formatsForView,
  isViewName,
  VIEW_LABELS,
  VIEW_TASKS,
  VIEWS,
  viewForFormat,
} from "../src/formats";

// Format ids reported by `GET /formats` (anydoc registry, T110).
const SERVER_FORMATS = [
  "bmp", "csv", "doc", "docx", "dwg", "dxf", "epub", "gif", "html", "jpeg", "json",
  "markdown", "odp", "ods", "odt", "pdf", "png", "ppt", "pptx", "rtf", "svg", "tiff",
  "tsv", "txt", "webp", "xls", "xlsx", "xml", "yaml",
];

describe("viewForFormat", () => {
  it.each([
    ["pdf", "pdf"],
    ["xlsx", "spreadsheet"],
    ["ods", "spreadsheet"],
    ["csv", "spreadsheet"],
    ["docx", "document"],
    ["odt", "document"],
    ["rtf", "document"],
    ["pptx", "presentation"],
    ["odp", "presentation"],
    ["dxf", "cad"],
    ["dwg", "cad"],
    ["png", "image"],
    ["svg", "image"],
    ["txt", "text"],
    ["markdown", "text"],
    ["epub", "viewer"],
  ])("routes %s to %s", (format, view) => {
    expect(viewForFormat(format)).toBe(view);
  });

  it("is case-insensitive", () => {
    expect(viewForFormat("PDF")).toBe("pdf");
  });

  it("falls back to the generic viewer for unknown formats", () => {
    expect(viewForFormat("unknown-format")).toBe("viewer");
    expect(viewForFormat("")).toBe("viewer");
  });

  it("has an explicit route for every server format", () => {
    const routed = new Set(VIEWS.flatMap((v) => formatsForView(v)));
    for (const format of SERVER_FORMATS) expect(routed.has(format), format).toBe(true);
  });
});

describe("views", () => {
  it("labels and assigns a task to every view", () => {
    for (const view of VIEWS) {
      expect(VIEW_LABELS[view]).toBeTruthy();
      expect(VIEW_TASKS[view]).toMatch(/^T11\d$/);
    }
  });

  it("recognises view names", () => {
    expect(isViewName("pdf")).toBe(true);
    expect(isViewName("viewer")).toBe(true);
    expect(isViewName("toString")).toBe(false);
    expect(isViewName("nope")).toBe(false);
  });
});

describe("acceptAttribute", () => {
  it("lists unique lower-case extensions", () => {
    expect(
      acceptAttribute([
        { extensions: ["PDF"] },
        { extensions: ["jpg", "jpeg"] },
        { extensions: ["pdf"] },
      ]),
    ).toBe(".jpeg,.jpg,.pdf");
  });

  it("is empty without formats", () => {
    expect(acceptAttribute([])).toBe("");
  });
});

describe("formatBytes", () => {
  it.each([
    [0, "0 B"],
    [1023, "1023 B"],
    [1024, "1.0 KB"],
    [1536, "1.5 KB"],
    [10 * 1024, "10 KB"],
    [5 * 1024 * 1024, "5.0 MB"],
    [3 * 1024 ** 4, "3.0 TB"],
    [2 * 1024 ** 5, "2048 TB"],
  ])("%d bytes -> %s", (bytes, text) => {
    expect(formatBytes(bytes)).toBe(text);
  });

  it("rejects invalid sizes", () => {
    expect(formatBytes(-1)).toBe("—");
    expect(formatBytes(Number.NaN)).toBe("—");
  });
});
