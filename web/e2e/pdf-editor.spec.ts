import { expect, test, type Page } from "@playwright/test";
import { buildPdf } from "./helpers";

async function upload(page: Page, texts: string[]): Promise<string> {
  const response = await page.request.post("/api/docs", {
    multipart: { file: { name: "編輯.pdf", mimeType: "application/pdf", buffer: buildPdf(texts) } },
  });
  expect(response.ok()).toBe(true);
  return ((await response.json()) as { id: string }).id;
}

/** The page labels of the session, in order (via the real server's text extraction). */
async function pageTexts(page: Page, id: string): Promise<string[]> {
  const text = ((await (await page.request.get(`/api/docs/${id}/text`)).json()) as { text: string }).text;
  // A rotated page is extracted one character per line, so whitespace is ignored.
  return (text.replace(/\s+/g, "").match(/Page[A-Z]/g) ?? []).map((label) => `Page ${label.slice(4)}`);
}

test.beforeEach(async ({ page }) => {
  const docs = (await (await page.request.get("/api/docs")).json()) as { id: string }[];
  for (const doc of docs) await page.request.delete(`/api/docs/${doc.id}`);
});

test("reorders, rotates and deletes PDF pages with undo and redo", async ({ page }) => {
  const id = await upload(page, ["Page A", "Page B", "Page C", "Page D"]);
  await page.goto(`/#/docs/${id}`);
  await expect(page).toHaveURL(new RegExp(`#/docs/${id}/pdf$`));
  const editor = page.getByTestId("pdf-editor");
  await expect(editor).toHaveAttribute("data-count", "4");
  await expect(page.getByTestId("pdf-page-3")).toHaveAttribute("data-loaded", "true");
  await expect(page.getByTestId("pdf-version")).toHaveText("版本 0");

  // Drag page D before page A.
  await page.getByTestId("pdf-page-3").dragTo(page.getByTestId("pdf-page-0"), { targetPosition: { x: 5, y: 60 } });
  await expect(editor).toHaveAttribute("data-version", "1");
  await expect(editor).toHaveAttribute("aria-busy", "false");
  expect(await pageTexts(page, id)).toEqual(["Page D", "Page A", "Page B", "Page C"]);
  await expect(editor).toHaveAttribute("data-selected", "0");

  // Rotate the moved page clockwise; the server reports the rotation.
  await page.getByTestId("pdf-rotate-right").click();
  await expect(editor).toHaveAttribute("data-version", "2");
  const saved = (await (await page.request.get(`/api/docs/${id}/download`)).body()).toString("latin1");
  expect(saved).toMatch(/\/Rotate 90\b/);

  // Select B and C (click + shift-click) and delete them.
  await page.getByTestId("pdf-page-2").click();
  await page.getByTestId("pdf-page-3").click({ modifiers: ["Shift"] });
  await expect(page.getByTestId("pdf-selection")).toHaveText("已選取 2 頁（共 4 頁）");
  await page.getByTestId("pdf-delete").click();
  await expect(editor).toHaveAttribute("data-count", "2");
  expect(await pageTexts(page, id)).toEqual(["Page D", "Page A"]);

  // Undo with the button, redo with the keyboard.
  await expect(page.getByTestId("pdf-undo")).toHaveAttribute("title", "復原：刪除頁面");
  await page.getByTestId("pdf-undo").click();
  await expect(editor).toHaveAttribute("data-count", "4");
  await expect(editor).toHaveAttribute("aria-busy", "false");
  expect(await pageTexts(page, id)).toEqual(["Page D", "Page A", "Page B", "Page C"]);
  await page.getByTestId("pdf-pages").press("Control+y");
  await expect(editor).toHaveAttribute("data-count", "2");
  await expect(page.getByTestId("pdf-version")).toHaveText("版本 3");

  // Move the second page earlier with the toolbar.
  await expect(editor).toHaveAttribute("aria-busy", "false");
  await page.getByTestId("pdf-page-1").click();
  await page.getByTestId("pdf-move-earlier").click();
  await expect(editor).toHaveAttribute("data-version", "4");
  expect(await pageTexts(page, id)).toEqual(["Page A", "Page D"]);

  const history = (await (await page.request.get(`/api/docs/${id}/history`)).json()) as {
    undo: { operations: string[] }[];
  };
  expect(history.undo.map((v) => v.operations[0])).toEqual([
    "reorder_pages",
    "rotate_pages",
    "delete_pages",
    "reorder_pages",
  ]);
});

test("inserts blank pages, merges another PDF and annotates pages", async ({ page }) => {
  const id = await upload(page, ["Page A", "Page B"]);
  const other = await upload(page, ["Page C"]);
  await page.goto(`/#/docs/${id}/pdf`);
  const editor = page.getByTestId("pdf-editor");
  await expect(editor).toHaveAttribute("data-count", "2");

  // Merge the other session from the list.
  await page.getByTestId("pdf-merge").click();
  await page.getByTestId(`pdf-merge-option-${other}`).check();
  await page.getByTestId("pdf-merge-apply").click();
  await expect(editor).toHaveAttribute("data-count", "3");
  await expect(editor).toHaveAttribute("aria-busy", "false");
  expect(await pageTexts(page, id)).toEqual(["Page A", "Page B", "Page C"]);

  // Insert a blank page before page B.
  await page.getByTestId("pdf-page-1").click();
  await page.getByTestId("pdf-insert-blank").click();
  await expect(editor).toHaveAttribute("data-count", "4");
  await expect(editor).toHaveAttribute("aria-busy", "false");
  expect(await pageTexts(page, id)).toEqual(["Page A", "Page B", "Page C"]);

  // Rotate page A, then draw a rectangle in the top-left quarter of its rendered image.
  await page.getByTestId("pdf-page-0").click();
  await page.getByTestId("pdf-rotate-right").click();
  await expect(editor).toHaveAttribute("data-version", "3");
  await expect(editor).toHaveAttribute("aria-busy", "false");
  await page.getByTestId("pdf-page-0").dblclick();
  const panel = page.getByTestId("pdf-annot-panel");
  await expect(panel).toHaveAttribute("data-loaded", "true");
  await page.getByTestId("pdf-annot-tool-rectangle").click();
  const image = page.getByTestId("pdf-annot-image");
  const box = (await image.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.1, box.y + box.height * 0.1);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.2, { steps: 4 });
  await page.mouse.up();
  await expect(editor).toHaveAttribute("data-version", "4");
  await expect(editor).toHaveAttribute("aria-busy", "false");

  // A sticky note with Chinese text at a click.
  await page.getByTestId("pdf-annot-tool-text").click();
  await page.getByTestId("pdf-annot-text").fill("請確認");
  await expect(panel).toHaveAttribute("data-loaded", "true");
  await image.click({ position: { x: box.width * 0.5, y: box.height * 0.5 } });
  await expect(editor).toHaveAttribute("data-version", "5");
  await expect(editor).toHaveAttribute("aria-busy", "false");

  // The 400×400 pt page is rotated 90°: the image's top-left maps to the box's bottom-left.
  const pdf = (await (await page.request.get(`/api/docs/${id}/download`)).body()).toString("latin1");
  const rect = /\/Subtype \/Square[\s\S]*?\/Rect \[ ([\d.\s-]+) \]/.exec(pdf) ?? /\/Rect \[ ([\d.\s-]+) \][\s\S]*?\/Subtype \/Square/.exec(pdf);
  expect(rect).not.toBeNull();
  const [x0, y0, x1, y1] = rect![1]!.trim().split(/\s+/).map(Number);
  expect(x0).toBeCloseTo(40, -1);
  expect(y0).toBeCloseTo(40, -1);
  expect(x1).toBeCloseTo(80, -1);
  expect(y1).toBeCloseTo(120, -1);
  expect(pdf).toMatch(/\/Subtype \/Text/);

  // Remove the annotations of page A, then undo it.
  await page.getByTestId("pdf-annot-close").click();
  await page.getByTestId("pdf-remove-annotations").click();
  await expect(editor).toHaveAttribute("data-version", "6");
  const cleaned = (await (await page.request.get(`/api/docs/${id}/download`)).body()).toString("latin1");
  // The page's annotation array is emptied (the unreferenced objects may remain in the file).
  expect(cleaned).toMatch(/\/Annots \[ \]/);
  expect(cleaned).not.toMatch(/\/Annots \[ \d+ 0 R/);
  const history = (await (await page.request.get(`/api/docs/${id}/history`)).json()) as {
    undo: { operations: string[] }[];
  };
  expect(history.undo.map((v) => v.operations[0])).toEqual([
    "merge",
    "insert_blank_page",
    "rotate_pages",
    "add_rectangle",
    "add_text_annotation",
    "remove_annotations",
  ]);
});
