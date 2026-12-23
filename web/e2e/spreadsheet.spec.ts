import { expect, test, type Page } from "@playwright/test";

/** Upload a CSV and (optionally) convert it to an XLSX session on the real server. */
async function upload(page: Page, csv: string, to?: "xlsx"): Promise<string> {
  const response = await page.request.post("/api/docs", {
    multipart: { file: { name: "庫存.csv", mimeType: "text/csv", buffer: Buffer.from(csv, "utf-8") } },
  });
  expect(response.ok()).toBe(true);
  const id = ((await response.json()) as { id: string }).id;
  if (!to) return id;
  const converted = await page.request.post(`/api/docs/${id}/convert?to=${to}`);
  expect(converted.status()).toBe(201);
  return ((await converted.json()) as { id: string }).id;
}

/** One cell as the real server reports it. */
async function serverCell(page: Page, id: string, name: string): Promise<{ value: unknown; formula: string | null } | null> {
  const body = (await (await page.request.get(`/api/docs/${id}/cells?range=${name}`)).json()) as {
    cells: { value: unknown; formula: string | null }[];
  };
  return body.cells[0] ?? null;
}

const cell = (page: Page, row: number, col: number) => page.locator(`td[data-row="${row}"][data-col="${col}"]`);

test.beforeEach(async ({ page }) => {
  const docs = (await (await page.request.get("/api/docs")).json()) as { id: string }[];
  for (const doc of docs) await page.request.delete(`/api/docs/${doc.id}`);
});

test("edits cells, formulas and ranges of an XLSX with undo and redo", async ({ page }) => {
  const id = await upload(page, "品名,數量\n蘋果,3\n香蕉,4\n", "xlsx");
  await page.goto(`/#/docs/${id}`);
  await expect(page).toHaveURL(new RegExp(`#/docs/${id}/spreadsheet$`));
  const view = page.getByTestId("spreadsheet");
  await expect(cell(page, 2, 1)).toHaveText("蘋果");
  await expect(cell(page, 3, 2)).toHaveText("4");
  await expect(page.getByTestId("sheet-readonly")).toBeHidden();
  await expect(page.getByTestId("sheet-version")).toHaveText("版本 0");

  // Type a formula into B4 and commit with Enter.
  await cell(page, 4, 2).click();
  await expect(page.getByTestId("sheet-name-box")).toHaveValue("B4");
  await page.keyboard.type("=SUM(B2:B3)");
  await expect(page.getByTestId("sheet-formula")).toHaveValue("=SUM(B2:B3)");
  await page.keyboard.press("Enter");
  await expect(view).toHaveAttribute("data-version", "1");
  await expect(view).toHaveAttribute("aria-busy", "false");
  await expect(cell(page, 4, 2)).toHaveText("7");
  await expect(view).toHaveAttribute("data-active", "B5");
  expect(await serverCell(page, id, "B4")).toMatchObject({ formula: "=SUM(B2:B3)", value: 7 });

  // Change B2 with F2; the formula result follows.
  await cell(page, 2, 2).click();
  await page.keyboard.press("F2");
  await page.keyboard.press("Backspace");
  await page.keyboard.type("10");
  await page.keyboard.press("Tab");
  await expect(view).toHaveAttribute("data-version", "2");
  await expect(cell(page, 4, 2)).toHaveText("14");

  // Edit through the formula bar.
  await cell(page, 1, 3).click();
  await page.getByTestId("sheet-formula").fill("備註");
  await page.getByTestId("sheet-formula").press("Enter");
  await expect(view).toHaveAttribute("data-version", "3");
  await expect(cell(page, 1, 3)).toHaveText("備註");

  // Select A2:B3 with shift-click and clear it.
  await cell(page, 2, 1).click();
  await cell(page, 3, 2).click({ modifiers: ["Shift"] });
  await expect(view).toHaveAttribute("data-selection", "A2:B3");
  await page.keyboard.press("Delete");
  await expect(view).toHaveAttribute("data-version", "4");
  await expect(cell(page, 2, 1)).toHaveText("");
  await expect(cell(page, 4, 2)).toHaveText("0");

  // Undo restores, redo clears again.
  await expect(page.getByTestId("sheet-undo")).toHaveAttribute("title", "復原：清除內容");
  await page.getByTestId("sheet-undo").click();
  await expect(view).toHaveAttribute("data-version", "3");
  await expect(cell(page, 2, 1)).toHaveText("蘋果");
  await expect(cell(page, 4, 2)).toHaveText("14");
  await page.getByTestId("sheet-grid").press("Control+y");
  await expect(view).toHaveAttribute("data-version", "4");
  await expect(cell(page, 2, 1)).toHaveText("");

  // The name box jumps far down; the grid grows and loads that block.
  await page.getByTestId("sheet-name-box").fill("C250");
  await page.getByTestId("sheet-name-box").press("Enter");
  await expect(view).toHaveAttribute("data-active", "C250");
  // CJK text (IME input) is typed after opening the editor with F2.
  await page.keyboard.press("F2");
  await page.keyboard.type("遠方");
  await page.keyboard.press("Enter");
  await expect(view).toHaveAttribute("data-version", "5");
  await expect(cell(page, 250, 3)).toHaveText("遠方");
  expect(await serverCell(page, id, "C250")).toMatchObject({ value: "遠方" });
});

test("shows a CSV read-only", async ({ page }) => {
  const id = await upload(page, "a,b\n1,2\n");
  await page.goto(`/#/docs/${id}/spreadsheet`);
  await expect(cell(page, 2, 2)).toHaveText("2");
  await expect(page.getByTestId("sheet-readonly")).toBeVisible();
  await cell(page, 2, 2).click();
  await page.keyboard.type("9");
  await expect(page.getByTestId("sheet-editor")).toHaveCount(0);
  await expect(page.getByTestId("sheet-tabs").getByRole("tab")).toHaveText(["Sheet1"]);
});

test("manages sheets, formats cells and resizes a column", async ({ page }) => {
  const id = await upload(page, "品名,數量\n蘋果,3\n香蕉,4\n", "xlsx");
  await page.goto(`/#/docs/${id}`);
  const view = page.getByTestId("spreadsheet");
  const tabs = page.getByTestId("sheet-tabs").getByRole("tab");
  const done = async (version: number) => {
    await expect(view).toHaveAttribute("data-version", String(version));
    await expect(view).toHaveAttribute("aria-busy", "false");
  };
  await expect(cell(page, 3, 2)).toHaveText("4");
  const first = (await tabs.first().textContent())!;

  // Add a sheet, refer to the first one, then rename the first one.
  await page.getByTestId("sheet-add").click();
  await done(1);
  await expect(tabs).toHaveText([first, "工作表1"]);
  await expect(view).toHaveAttribute("data-sheet", "1");
  await cell(page, 1, 1).click();
  await page.keyboard.type(`='${first}'!B2+1`);
  await page.keyboard.press("Enter");
  await done(2);
  await expect(cell(page, 1, 1)).toHaveText("4");
  await tabs.first().dblclick();
  await page.getByTestId("sheet-rename").fill("2026 庫存");
  await page.getByTestId("sheet-rename").press("Enter");
  await done(3);
  await expect(tabs).toHaveText(["2026 庫存", "工作表1"]);
  const moved = await page.request.get(`/api/docs/${id}/cells?sheet=工作表1&range=A1`);
  expect(((await moved.json()) as { cells: unknown[] }).cells[0]).toMatchObject({ formula: "='2026 庫存'!B2+1", value: 4 });

  // Copy, move and delete through the menu; undo the deletion.
  await tabs.first().click({ button: "right" });
  await page.getByTestId("sheet-menu-copy").click();
  await done(4);
  await expect(tabs).toHaveText(["2026 庫存", "2026 庫存 (2)", "工作表1"]);
  await page.getByTestId("sheet-menu-button").click();
  await page.getByTestId("sheet-menu-right").click();
  await done(5);
  await expect(tabs).toHaveText(["2026 庫存", "工作表1", "2026 庫存 (2)"]);
  await expect(cell(page, 2, 1)).toHaveText("蘋果");
  await page.getByTestId("sheet-menu-button").click();
  await page.getByTestId("sheet-menu-delete").click();
  await done(6);
  await expect(tabs).toHaveText(["2026 庫存", "工作表1"]);

  // Format the whole column B, and fill an empty cell.
  await tabs.first().click();
  await expect(cell(page, 2, 2)).toHaveText("3");
  await page.locator('thead th[data-col="2"]').click();
  await expect(view).toHaveAttribute("data-selection", "B:B");
  await page.getByTestId("sheet-number-format").selectOption("0.00");
  await done(7);
  await expect(cell(page, 2, 2)).toHaveText("3.00");
  await page.getByTestId("sheet-bold").click();
  await done(8);
  await expect(cell(page, 3, 2)).toHaveCSS("font-weight", "700");
  await page.getByTestId("sheet-align-center").click();
  await done(9);
  await expect(cell(page, 3, 2)).toHaveCSS("text-align", "center");
  await cell(page, 5, 3).click();
  await page.getByTestId("sheet-fill-color").fill("#00ff00");
  await done(10);
  await expect(cell(page, 5, 3)).toHaveCSS("background-color", "rgb(0, 255, 0)");

  // Drag the right border of column A 60 px to the right.
  const head = page.locator('thead th[data-col="1"]');
  const before = (await head.boundingBox())!;
  await page.mouse.move(before.x + before.width - 2, before.y + 8);
  await page.mouse.down();
  await page.mouse.move(before.x + before.width + 58, before.y + 8, { steps: 4 });
  await page.mouse.up();
  await done(11);
  expect((await head.boundingBox())!.width).toBeCloseTo(before.width + 60, 0);
  await page.getByTestId("sheet-undo").click();
  await done(10);
  expect((await head.boundingBox())!.width).toBeCloseTo(before.width, 0);
});
