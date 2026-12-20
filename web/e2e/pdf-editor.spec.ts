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
