import { expect, test, type Download, type Page } from "@playwright/test";

// Small samples built in memory (no binary fixtures are committed).
const TEXT = { name: "說明.txt", mimeType: "text/plain", buffer: Buffer.from("繁體中文測試\nAnyDocument\n", "utf8") };
const CSV = { name: "成績.csv", mimeType: "text/csv", buffer: Buffer.from("姓名,分數\n王小明,90\n李小華,85\n", "utf8") };
const MINIMAL_PDF = [
  "%PDF-1.4",
  "1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj",
  "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj",
  "3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj",
  "trailer << /Root 1 0 R >>",
  "%%EOF",
].join("\n");
const PDF = { name: "報告.pdf", mimeType: "application/pdf", buffer: Buffer.from(MINIMAL_PDF, "latin1") };

async function readDownload(download: Download): Promise<string> {
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString("utf8");
}

async function deleteAll(page: Page): Promise<void> {
  const docs = (await (await page.request.get("/api/docs")).json()) as { id: string }[];
  for (const doc of docs) await page.request.delete(`/api/docs/${doc.id}`);
}

test.beforeEach(async ({ page }) => {
  await deleteAll(page);
});

test("shows the server status and an empty list", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("server-status")).toHaveText(/^伺服器 v/);
  await expect(page.getByTestId("list-status")).toHaveText("尚無文件，請先上傳。");
  await expect(page.getByTestId("api-key-form")).toBeHidden();
  await expect(page.getByTestId("file-input")).toHaveAttribute("accept", /\.pdf/);
});

test("uploads files through the picker and lists them", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles([TEXT, CSV]);
  const queue = page.getByTestId("upload-queue");
  await expect(queue.locator('li[data-state="done"]')).toHaveCount(2);
  await expect(page.getByTestId("list-status")).toHaveText("共 2 份文件");
  const rows = page.locator("tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toHaveAttribute("data-format", "csv");
  await expect(rows.nth(0)).toContainText("成績.csv");
  await expect(rows.nth(0)).toContainText("試算表");
  await expect(rows.nth(1)).toContainText("說明.txt");
  await expect(rows.nth(1)).toContainText("純文字");
});

test("uploads files dropped on the drop zone", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("list-status")).toHaveText("尚無文件，請先上傳。");
  const dataTransfer = await page.evaluateHandle(({ name, text }) => {
    const dt = new DataTransfer();
    dt.items.add(new File([text], name, { type: "text/plain" }));
    return dt;
  }, { name: "拖曳.txt", text: "拖放上傳" });
  await page.getByTestId("drop-zone").dispatchEvent("drop", { dataTransfer });
  await expect(page.getByTestId("list-status")).toHaveText("共 1 份文件");
  await expect(page.locator("tbody tr")).toContainText("拖曳.txt");
});

test("reports rejected uploads", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles({ name: "empty.txt", mimeType: "text/plain", buffer: Buffer.alloc(0) });
  const item = page.locator('[data-testid="upload-queue"] li[data-state="error"]');
  await expect(item).toContainText("unsupported_format");
  await expect(item).toContainText("HTTP 415");
});

test("routes documents to the view of their format", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles([PDF, CSV, TEXT]);
  await expect(page.getByTestId("list-status")).toHaveText("共 3 份文件");

  const expected: [string, string][] = [
    ["報告.pdf", "pdf"],
    ["成績.csv", "spreadsheet"],
    ["說明.txt", "text"],
  ];
  for (const [name, view] of expected) {
    await page.goto("/");
    await page.getByRole("link", { name }).click();
    await expect(page).toHaveURL(new RegExp(`#/docs/[A-Za-z0-9_-]+/${view}$`));
    const workspace = page.getByTestId("workspace");
    await expect(workspace).toHaveAttribute("data-view", view);
    await expect(page.getByTestId("doc-title")).toHaveText(name);
  }

  // The generic viewer tab switches views; history goes back to the routed one.
  await page.getByTestId("view-tab-viewer").click();
  await expect(page.getByTestId("workspace")).toHaveAttribute("data-view", "viewer");
  await page.goBack();
  await expect(page.getByTestId("workspace")).toHaveAttribute("data-view", "text");
});

test("downloads the original file", async ({ page }) => {
  // Headless Chromium reports non-ASCII `download` names as "download", so the
  // file name is checked on an ASCII upload and the content on a Chinese one.
  const ascii = { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("內容 content", "utf8") };
  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles(ascii);
  await expect(page.getByTestId("list-status")).toHaveText("共 1 份文件");
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByTestId("download-doc").click()]);
  expect(download.suggestedFilename()).toBe("notes.txt");
  expect(await readDownload(download)).toBe("內容 content");

  // The workspace download button saves the same bytes.
  await page.getByRole("link", { name: "notes.txt" }).click();
  await expect(page.getByTestId("workspace")).toBeVisible();
  const [again] = await Promise.all([page.waitForEvent("download"), page.getByTestId("download").click()]);
  expect(await readDownload(again)).toBe("內容 content");
});

test("deletes a document after confirmation", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles(TEXT);
  await expect(page.getByTestId("list-status")).toHaveText("共 1 份文件");
  const button = page.getByTestId("delete-doc");
  await button.click();
  await expect(button).toHaveText("確認刪除");
  await button.click();
  await expect(page.getByTestId("list-status")).toHaveText("尚無文件，請先上傳。");
  expect(await (await page.request.get("/api/docs")).json()).toEqual([]);
});

test("shows errors for missing documents and unknown pages", async ({ page }) => {
  await page.goto("/#/docs/doesnotexist");
  await expect(page.getByTestId("doc-status")).toContainText("無法開啟文件");
  await expect(page.getByTestId("doc-status")).toContainText("HTTP 404");
  await page.goto("/#/no/such/page");
  await expect(page.getByTestId("main")).toContainText("找不到頁面");
});
