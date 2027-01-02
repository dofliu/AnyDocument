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

test("inserts and deletes rows and columns, and merges cells", async ({ page }) => {
  const id = await upload(page, "品名,數量,備註\n蘋果,3,甲\n香蕉,4,乙\n", "xlsx");
  await page.goto(`/#/docs/${id}`);
  const view = page.getByTestId("spreadsheet");
  const done = async (version: number) => {
    await expect(view).toHaveAttribute("data-version", String(version));
    await expect(view).toHaveAttribute("aria-busy", "false");
  };
  const rowHead = (row: number) => page.locator("th.row-head", { hasText: new RegExp(`^${row}$`) });
  const colHead = (col: number) => page.locator(`thead th[data-col="${col}"]`);
  await expect(cell(page, 3, 2)).toHaveText("4");
  await cell(page, 4, 2).click();
  await page.keyboard.type("=SUM(B2:B3)");
  await page.keyboard.press("Enter");
  await done(1);

  // Two rows above row 3: the formula follows.
  await rowHead(3).click();
  await rowHead(4).click({ modifiers: ["Shift"] });
  await rowHead(4).click({ button: "right" });
  await page.getByTestId("cell-menu-insert-rows").click();
  await done(2);
  await expect(cell(page, 5, 1)).toHaveText("香蕉");
  expect(await serverCell(page, id, "B6")).toMatchObject({ formula: "=SUM(B2:B5)", value: 7 });
  await colHead(1).click({ button: "right" });
  await page.getByTestId("cell-menu-insert-cols").click();
  await done(3);
  expect(await serverCell(page, id, "C6")).toMatchObject({ formula: "=SUM(C2:C5)", value: 7 });
  await colHead(1).click({ button: "right" });
  await page.getByTestId("cell-menu-delete-cols").click();
  await done(4);
  await rowHead(2).click({ button: "right" });
  await page.getByTestId("cell-menu-delete-rows").click();
  await done(5);
  await expect(cell(page, 5, 2)).toHaveText("4");

  // Merge A1:B2; the merged cell is as large as the four cells were.
  const [a1, b2] = [(await cell(page, 1, 1).boundingBox())!, (await cell(page, 2, 2).boundingBox())!];
  await cell(page, 1, 1).click();
  await cell(page, 2, 2).click({ modifiers: ["Shift"] });
  await page.getByTestId("sheet-merge").click();
  await done(6);
  await expect(page.getByText("只保留左上角儲存格的值")).toBeVisible();
  await expect(cell(page, 1, 1)).toHaveText("品名");
  await expect(cell(page, 1, 2)).toHaveCount(0);
  const merged = (await cell(page, 1, 1).boundingBox())!;
  expect(merged.width).toBeCloseTo(b2.x + b2.width - a1.x, 0);
  expect(merged.height).toBeCloseTo(b2.y + b2.height - a1.y, 0);
  await page.keyboard.press("ArrowRight");
  await expect(view).toHaveAttribute("data-active", "C1");

  // Clearing and rewriting the merged cell works on the real server.
  await cell(page, 1, 1).click();
  await expect(view).toHaveAttribute("data-selection", "A1:B2");
  await page.keyboard.press("Delete");
  await done(7);
  await expect(cell(page, 1, 1)).toHaveText("");
  await page.keyboard.type("Title");
  await page.keyboard.press("Enter");
  await done(8);
  await expect(view).toHaveAttribute("data-active", "A3");
  expect(await serverCell(page, id, "A1")).toMatchObject({ value: "Title" });
  await cell(page, 1, 1).click({ button: "right" });
  await page.getByTestId("cell-menu-merge").click();
  await done(9);
  await expect(cell(page, 1, 2)).toHaveCount(1);
});

test("shows why the server refuses to insert a column", async ({ page }) => {
  const id = await upload(page, "品名,數量\n蘋果,3\n香蕉,4\n", "xlsx");
  // A value in the last column would be pushed out of the sheet.
  const last = await page.request.post(`/api/docs/${id}/edit`, {
    data: { operations: [{ op: "set_cell", params: { cell: "XFD2", value: "end" } }] },
  });
  expect(last.ok()).toBe(true);
  await page.goto(`/#/docs/${id}`);
  await expect(cell(page, 3, 2)).toHaveText("4");
  await page.locator('thead th[data-col="1"]').click({ button: "right" });
  await page.getByTestId("cell-menu-insert-cols").click();
  await expect(page.getByText(/操作失敗：.*insert_cols/)).toBeVisible();
  await expect(cell(page, 1, 1)).toHaveText("品名");
  await expect(page.getByTestId("spreadsheet")).toHaveAttribute("data-version", "1");
});

test("shows and changes row heights, hidden rows and columns, and frozen panes", async ({ page }) => {
  const lines = Array.from({ length: 200 }, (_, i) => `品項${i + 1},${i + 1},註${i + 1}`);
  const id = await upload(page, `品名,數量,備註\n${lines.join("\n")}\n`, "xlsx");
  const setup = await page.request.post(`/api/docs/${id}/edit`, {
    data: { operations: [5, 40].map((row) => ({ op: "set_row_height", params: { row, height: 45 } })) },
  });
  expect(setup.ok()).toBe(true);
  await page.goto(`/#/docs/${id}`);
  const view = page.getByTestId("spreadsheet");
  const grid = page.getByTestId("sheet-grid");
  const done = async (version: number) => {
    await expect(view).toHaveAttribute("data-version", String(version));
    await expect(view).toHaveAttribute("aria-busy", "false");
  };
  /** Position of a cell; retried because scrolling replaces the rendered rows. */
  const box = async (row: number, col: number) => {
    let found: Awaited<ReturnType<ReturnType<typeof cell>["boundingBox"]>> = null;
    await expect(async () => {
      found = await cell(page, row, col).boundingBox();
      expect(found).not.toBeNull();
    }).toPass();
    return found!;
  };
  const rowHead = (row: number) => page.locator(`tr[data-row="${row}"] th.row-head`);
  const layout = async () => {
    const body = (await (await page.request.get(`/api/docs/${id}/sheets`)).json()) as { sheets: Record<string, unknown>[] };
    return body.sheets[0]!;
  };
  await expect(cell(page, 5, 1)).toHaveText("品項4");
  expect((await box(5, 1)).height).toBeCloseTo(72, 0);

  // The rendered rows are exactly where the layout puts them, also after scrolling.
  const drift = () =>
    grid.evaluate((el) => {
      const table = el.querySelector("table")!;
      return el.scrollHeight - table.offsetHeight;
    });
  const height = await grid.evaluate((el) => el.scrollHeight);
  await grid.evaluate((el) => el.scrollTo(0, 2000));
  await expect(cell(page, 90, 1)).toHaveCount(1);
  expect(await grid.evaluate((el) => el.scrollHeight)).toBe(height);
  expect(await drift()).toBeLessThanOrEqual(0);
  await grid.evaluate((el) => el.scrollTo(0, 0));

  // Freeze the header row and the first column, then scroll both ways.
  await cell(page, 2, 2).click();
  await page.getByTestId("sheet-freeze").click();
  await page.getByTestId("freeze-menu-here").click();
  await done(2);
  expect((await layout()).freeze_panes).toBe("B2");
  await page.setViewportSize({ width: 700, height: 600 });
  const [corner, header] = [await box(1, 1), await box(1, 2)];
  await grid.evaluate((el) => el.scrollTo(150, 1500));
  await expect(cell(page, 70, 1)).toHaveCount(1);
  const scrolled = await box(1, 1);
  expect(scrolled.y).toBeCloseTo(corner.y, 0);
  expect((await box(70, 1)).x).toBeCloseTo(scrolled.x, 0);
  expect((await box(1, 2)).y).toBeCloseTo(header.y, 0);
  expect((await box(1, 2)).x).toBeLessThan(header.x);
  // The frozen cell covers what scrolls beneath it.
  const onTop = await page.evaluate(([x, y]) => document.elementFromPoint(x!, y!)?.textContent, [scrolled.x + 10, scrolled.y + 10]);
  expect(onTop).toBe("品名");
  // Moving up from a visible row scrolls it clear of the frozen row.
  await page.getByTestId("sheet-name-box").fill("B30");
  await page.getByTestId("sheet-name-box").press("Enter");
  const target = await box(30, 2);
  expect(target.y).toBeGreaterThanOrEqual(scrolled.y + scrolled.height - 1);
  expect(target.x).toBeGreaterThanOrEqual(scrolled.x + scrolled.width - 1);
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByTestId("sheet-grid").press("Control+Home");
  await grid.evaluate((el) => el.scrollTo(0, 0));

  // Hide rows 3 to 4; arrow keys skip them, and the neighbour brings them back.
  await rowHead(3).click({ position: { x: 20, y: 8 } });
  await rowHead(4).click({ modifiers: ["Shift"], position: { x: 20, y: 8 } });
  await rowHead(4).click({ button: "right", position: { x: 20, y: 8 } });
  await page.getByTestId("cell-menu-hide-rows").click();
  await done(3);
  expect((await layout()).hidden_rows).toEqual([3, 4]);
  await expect(rowHead(3)).toHaveCount(0);
  const [two, five] = [await box(2, 1), await box(5, 1)];
  expect(five.y).toBeCloseTo(two.y + two.height, 0);
  await cell(page, 2, 2).click();
  await page.keyboard.press("ArrowDown");
  await expect(view).toHaveAttribute("data-active", "B5");
  await rowHead(5).click({ button: "right", position: { x: 20, y: 8 } });
  await page.getByTestId("cell-menu-unhide-rows").click();
  await done(4);
  await expect(cell(page, 3, 1)).toHaveText("品項2");
  expect((await layout()).hidden_rows).toEqual([]);

  // Hide and show column B.
  await page.locator('thead th[data-col="2"]').click({ button: "right" });
  await page.getByTestId("cell-menu-hide-cols").click();
  await done(5);
  await expect(page.locator('thead th[data-col="2"]')).toHaveCount(0);
  await page.locator('thead th[data-col="3"]').click({ button: "right" });
  await page.getByTestId("cell-menu-unhide-cols").click();
  await done(6);
  await expect(cell(page, 2, 2)).toHaveText("1");

  // Drag the lower border of row 6 down by 36 px.
  const before = await box(6, 1);
  const head = (await rowHead(6).boundingBox())!;
  await page.mouse.move(head.x + 20, head.y + head.height - 2);
  await page.mouse.down();
  await page.mouse.move(head.x + 20, head.y + head.height + 34, { steps: 4 });
  await page.mouse.up();
  await done(7);
  expect((await box(6, 1)).height).toBeCloseTo(before.height + 36, 0);
  await page.getByTestId("sheet-undo").click();
  await done(6);
  expect((await box(6, 1)).height).toBeCloseTo(before.height, 0);

  await page.getByTestId("sheet-freeze").click();
  await page.getByTestId("freeze-menu-none").click();
  await done(8);
  expect((await layout()).freeze_panes).toBeNull();
});

test("copies and pastes formulas, dates and text of other programs", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const id = await upload(page, "品名,數量,單價\n蘋果,3,10\n香蕉,4,20\n", "xlsx");
  const edit = (operations: unknown[]) => page.request.post(`/api/docs/${id}/edit`, { data: { operations } });
  const prepared = await edit([
    { op: "set_range", params: { top_left: "D1", rows: [["小計"], ["=B2*C2"], [{ type: "text", value: "=文字" }]] } },
    { op: "set_cell", params: { cell: "F1", value: "第一行\n第\t二 \"行\"" } },
    { op: "set_range", params: { top_left: "F2", rows: [[{ type: "date", value: "2026-01-05" }]] } },
  ]);
  expect(prepared.ok()).toBe(true);
  await page.goto(`/#/docs/${id}/spreadsheet`);
  const view = page.getByTestId("spreadsheet");
  const done = async (version: number) => {
    await expect(view).toHaveAttribute("data-version", String(version));
    await expect(view).toHaveAttribute("aria-busy", "false");
  };
  const goTo = async (name: string) => {
    await page.getByTestId("sheet-name-box").fill(name);
    await page.getByTestId("sheet-name-box").press("Enter");
  };
  const clipboardText = () => page.evaluate(() => navigator.clipboard.readText());
  await expect(cell(page, 2, 4)).toHaveText("30");

  // A formula copied one row down refers to that row.
  await cell(page, 2, 4).click();
  await page.keyboard.press("Control+c");
  expect(await clipboardText()).toBe("30");
  await goTo("E3");
  await page.keyboard.press("Control+v");
  await done(2);
  expect(await serverCell(page, id, "E3")).toMatchObject({ formula: "=C3*D3" });
  await page.keyboard.press("Control+z");
  await done(1);
  expect(await serverCell(page, id, "E3")).toBeNull();

  // Fill two rows from one; text that looks like a formula stays text.
  await goTo("D2:D3");
  await page.keyboard.press("Control+c");
  await goTo("G2:G5");
  await page.keyboard.press("Control+v");
  await done(3);
  await expect(view).toHaveAttribute("data-selection", "G2:G5");
  expect(await serverCell(page, id, "G4")).toMatchObject({ formula: "=E4*F4" });
  expect(await serverCell(page, id, "G5")).toMatchObject({ formula: null, value: "=文字" });

  // Line breaks, tabs and quotes survive the clipboard as text.
  await goTo("F1");
  await page.keyboard.press("Control+c");
  const text = await clipboardText();
  expect(text.replace(/\r\n/g, "\n")).toBe('"第一行\n第\t二 ""行"""');
  await page.evaluate((value) => navigator.clipboard.writeText(`${value}\t1,234\r\n=B2+B3\t\r\n`), text);
  await goTo("A10");
  await page.keyboard.press("Control+v");
  await done(4);
  expect(await serverCell(page, id, "A10")).toMatchObject({ value: "第一行\n第\t二 \"行\"" });
  expect(await serverCell(page, id, "B10")).toMatchObject({ value: 1234 });
  await expect(cell(page, 11, 1)).toHaveText("7");

  // A date stays a date.
  await goTo("F2");
  await page.keyboard.press("Control+c");
  await goTo("F8");
  await page.keyboard.press("Control+v");
  await done(5);
  await expect(cell(page, 8, 6)).toHaveText("2026-01-05");
  expect(await serverCell(page, id, "F8")).toMatchObject({ type: "date" });

  // Values may not land inside merged cells.
  await goTo("A12:B12");
  await page.getByTestId("sheet-merge").click();
  await done(6);
  await goTo("A11");
  await page.evaluate(() => navigator.clipboard.writeText("1\t2\n3\t4"));
  await page.keyboard.press("Control+v");
  await expect(page.getByText("合併儲存格 A12:B12")).toBeVisible();
  await expect(view).toHaveAttribute("data-version", "6");
});

test("copies a long column whose rows were never shown", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const lines = Array.from({ length: 1500 }, (_, i) => `品項${i + 1},${i + 1}`);
  const id = await upload(page, `品名,數量\n${lines.join("\n")}\n`, "xlsx");
  await page.goto(`/#/docs/${id}/spreadsheet`);
  await expect(cell(page, 2, 2)).toHaveText("1");
  await page.locator('thead th[data-col="2"]').click();
  await page.keyboard.press("Control+c");
  await expect(page.getByText("已複製 B1:B1501")).toBeVisible();
  await page.locator('thead th[data-col="4"]').click();
  await page.keyboard.press("Control+v");
  await expect(page.getByTestId("spreadsheet")).toHaveAttribute("data-version", "1");
  expect(await serverCell(page, id, "D1501")).toMatchObject({ value: 1500 });
});

test("moves cut cells with their formatting and the formulas that use them", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const id = await upload(page, "品名,數量,單價\n蘋果,3,10\n香蕉,4,20\n", "xlsx");
  const prepared = await page.request.post(`/api/docs/${id}/edit`, {
    data: {
      operations: [
        { op: "set_range", params: { top_left: "D2", rows: [["=B2*C2"], ["=SUM(B2:C3)"]] } },
        { op: "set_font", params: { range: "B2", bold: true } },
        { op: "add_sheet", params: { title: "我的 表" } },
      ],
    },
  });
  expect(prepared.ok()).toBe(true);
  await page.goto(`/#/docs/${id}/spreadsheet`);
  const view = page.getByTestId("spreadsheet");
  const done = async (version: number) => {
    await expect(view).toHaveAttribute("data-version", String(version));
    await expect(view).toHaveAttribute("aria-busy", "false");
  };
  const goTo = async (name: string) => {
    await page.getByTestId("sheet-name-box").fill(name);
    await page.getByTestId("sheet-name-box").press("Enter");
  };
  await expect(cell(page, 3, 4)).toHaveText("37");

  await goTo("B2:C3");
  await page.keyboard.press("Control+x");
  await expect(view).toHaveAttribute("data-cut", "B2:C3");
  await expect(cell(page, 2, 2)).toHaveClass(/cut/);
  await goTo("F5");
  await page.keyboard.press("Control+v");
  await done(2);
  await expect(view).toHaveAttribute("data-selection", "F5:G6");
  await expect(cell(page, 5, 6)).toHaveClass(/bold/);
  await expect(cell(page, 2, 2)).toHaveText("");
  await expect(cell(page, 3, 4)).toHaveText("37");
  expect(await serverCell(page, id, "D2")).toMatchObject({ formula: "=F5*G5" });
  expect(await serverCell(page, id, "D3")).toMatchObject({ formula: "=SUM(F5:G6)" });

  // To another sheet, over nothing; one undo brings everything back.
  await page.keyboard.press("Control+x");
  await page.getByTestId("sheet-tab-1").click();
  await goTo("A1");
  await page.keyboard.press("Control+v");
  await done(3);
  await expect(cell(page, 2, 2)).toHaveText("20");
  expect(await serverCell(page, id, "D3")).toMatchObject({ formula: "=SUM('我的 表'!A1:B2)", value: 37 });
  await page.getByTestId("sheet-undo").click();
  await done(2);
  expect(await serverCell(page, id, "D3")).toMatchObject({ formula: "=SUM(F5:G6)" });

  // Overwriting a cell breaks the formulas that used it.
  await page.getByTestId("sheet-tab-0").click();
  await goTo("A1");
  await page.keyboard.press("Control+x");
  await goTo("F5");
  await page.keyboard.press("Control+v");
  await done(4); // version numbers are not reused
  await expect(cell(page, 2, 4)).toHaveText("#REF!");
});

test("pastes formatting and merged cells, or values only", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const id = await upload(page, "品名,比例\n蘋果,0.25\n香蕉,0.5\n", "xlsx");
  const prepared = await page.request.post(`/api/docs/${id}/edit`, {
    data: {
      operations: [
        { op: "set_range", params: { top_left: "A5", rows: [["合計", null], ["平均", "=B2+B3"]] } },
        { op: "merge_cells", params: { range: "A5:B5" } },
        { op: "set_font", params: { range: "A5", bold: true } },
        { op: "set_fill", params: { range: "B6", color: "FFFF00" } },
        { op: "set_number_format", params: { range: "B6", format: "0%" } },
        { op: "add_sheet", params: { title: "我的 表" } },
      ],
    },
  });
  expect(prepared.ok()).toBe(true);
  await page.goto(`/#/docs/${id}/spreadsheet`);
  const view = page.getByTestId("spreadsheet");
  const done = async (version: number) => {
    await expect(view).toHaveAttribute("data-version", String(version));
    await expect(view).toHaveAttribute("aria-busy", "false");
  };
  const goTo = async (name: string) => {
    await page.getByTestId("sheet-name-box").fill(name);
    await page.getByTestId("sheet-name-box").press("Enter");
  };
  const yellow = "rgb(255, 255, 0)";
  await expect(cell(page, 6, 2)).toHaveText("75%");

  // Formulas, formatting and the merged cells arrive together, as one step.
  await goTo("A5:B6");
  await page.keyboard.press("Control+c");
  await goTo("D5");
  await page.keyboard.press("Control+v");
  await done(2);
  await expect(cell(page, 5, 4)).toHaveAttribute("colspan", "2");
  await expect(cell(page, 5, 4)).toHaveClass(/bold/);
  await expect(cell(page, 6, 5)).toHaveCSS("background-color", yellow);
  expect(await serverCell(page, id, "E6")).toMatchObject({ formula: "=E2+E3", number_format: "0%" });
  await page.keyboard.press("Control+z");
  await done(1);
  await expect(cell(page, 5, 5)).toBeVisible();

  // Values only: the result, in the formatting of the target.
  await goTo("D8");
  await page.keyboard.press("Control+Shift+V");
  await done(3); // version numbers are not reused
  await expect(cell(page, 9, 5)).toHaveText("0.75");
  await expect(cell(page, 9, 5)).not.toHaveCSS("background-color", yellow);
  expect(await serverCell(page, id, "E9")).toMatchObject({ value: 0.75, formula: null });

  // The same from the menu.
  await cell(page, 11, 4).click({ button: "right" });
  await page.getByTestId("cell-menu-paste-values").click();
  await done(4);
  await expect(cell(page, 12, 5)).toHaveText("0.75");

  // One merged cell, to another sheet.
  await cell(page, 5, 1).click();
  await page.keyboard.press("Control+c");
  await page.getByTestId("sheet-tab-1").click();
  await goTo("B2");
  await page.keyboard.press("Control+v");
  await done(5);
  await expect(cell(page, 2, 2)).toHaveText("合計");
  await expect(cell(page, 2, 2)).toHaveAttribute("colspan", "2");

  // Once rows were inserted the formatting can no longer be found.
  await page.getByTestId("sheet-tab-0").click();
  await page.locator("th.row-head").first().click({ button: "right" });
  await page.getByTestId("cell-menu-insert-rows").click();
  await done(6);
  await goTo("G1");
  await page.keyboard.press("Control+v");
  await done(7);
  await expect(page.getByText("只貼上內容，不含格式")).toBeVisible();
  await expect(cell(page, 1, 7)).toHaveText("合計");
  await expect(cell(page, 1, 7)).not.toHaveClass(/bold/);
});
