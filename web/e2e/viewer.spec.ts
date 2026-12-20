import { expect, test, type Page } from "@playwright/test";
import { buildPdf } from "./helpers";

// A 4x2 red PNG.
const PNG_4x2 = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAQAAAACCAIAAADwyuo0AAAAEElEQVR4nGP8z4AATEhsBgAZNQEDGy9LEgAAAABJRU5ErkJggg==",
  "base64",
);

async function upload(page: Page, file: { name: string; mimeType: string; buffer: Buffer }): Promise<string> {
  const response = await page.request.post("/api/docs", { multipart: { file } });
  expect(response.ok()).toBe(true);
  return ((await response.json()) as { id: string }).id;
}

test.beforeEach(async ({ page }) => {
  const docs = (await (await page.request.get("/api/docs")).json()) as { id: string }[];
  for (const doc of docs) await page.request.delete(`/api/docs/${doc.id}`);
});

test("pages through a PDF with thumbnails, zoom and the keyboard", async ({ page }) => {
  const id = await upload(page, {
    name: "三頁.pdf",
    mimeType: "application/pdf",
    buffer: buildPdf(["First page", "Second page AnyDocument", "Third page anydocument"]),
  });
  await page.goto(`/#/docs/${id}/viewer`);
  const viewer = page.getByTestId("viewer");
  await expect(viewer).toHaveAttribute("data-count", "3");
  await expect(viewer).toHaveAttribute("data-unit", "page");
  await expect(page.getByTestId("page-count")).toHaveText("/ 3");

  const image = page.getByTestId("page-image");
  await expect(image).toBeVisible();
  await expect(image).toHaveAttribute("data-part", "0");
  // The rendered page is a real image of the requested size (400x400 page → square).
  const natural = await image.evaluate((img: HTMLImageElement) => [img.naturalWidth, img.naturalHeight]);
  expect(natural[0]).toBeGreaterThan(500);
  expect(natural[0]).toBe(natural[1]);
  await expect(image).toHaveCSS("width", "800px");

  // Thumbnails load as images.
  await expect(page.locator('[data-testid="thumbnails"] [data-loaded="true"]')).toHaveCount(3);
  await page.getByTestId("thumb-2").click();
  await expect(image).toHaveAttribute("data-part", "2");
  await expect(page.getByTestId("thumb-2")).toHaveAttribute("aria-current", "page");
  await expect(page.getByTestId("page-input")).toHaveValue("3");
  await expect(page.getByTestId("page-next")).toBeDisabled();

  await page.getByTestId("page-prev").click();
  await expect(image).toHaveAttribute("data-part", "1");
  await page.getByTestId("page-input").fill("1");
  await page.getByTestId("page-input").press("Enter");
  await expect(image).toHaveAttribute("data-part", "0");

  await page.getByTestId("stage").focus();
  await page.keyboard.press("ArrowRight");
  await expect(image).toHaveAttribute("data-part", "1");
  await page.keyboard.press("End");
  await expect(image).toHaveAttribute("data-part", "2");

  // Zoom re-renders at a larger size and scales the display.
  await page.getByTestId("zoom-in").click();
  await page.getByTestId("zoom-in").click();
  await expect(page.getByTestId("zoom-level")).toHaveText("150%");
  await expect(image).toHaveCSS("width", "1200px");
  await page.getByTestId("zoom-out").click();
  await expect(page.getByTestId("zoom-level")).toHaveText("125%");
  await expect(image).toHaveCSS("width", "1000px");
  await page.getByTestId("zoom-fit").click();
  await expect(page.getByTestId("zoom-fit")).toHaveAttribute("aria-pressed", "true");
  const fitted = await page.evaluate(() => {
    const stage = document.querySelector<HTMLElement>('[data-testid="stage"]')!;
    const img = document.querySelector<HTMLElement>('[data-testid="page-image"]')!;
    return { stage: stage.clientWidth, image: img.getBoundingClientRect().width };
  });
  expect(fitted.image).toBeLessThanOrEqual(fitted.stage);
  expect(fitted.image).toBeGreaterThan(fitted.stage * 0.8);
  await page.getByTestId("zoom-reset").click();
  await expect(image).toHaveCSS("width", "800px");
});

test("searches the document text", async ({ page }) => {
  const id = await upload(page, {
    name: "search.pdf",
    mimeType: "application/pdf",
    buffer: buildPdf(["First page", "Second page AnyDocument", "Third page anydocument"]),
  });
  await page.goto(`/#/docs/${id}/viewer`);
  await expect(page.getByTestId("page-image")).toBeVisible();
  await page.getByTestId("search-input").fill("anydocument");
  await page.getByTestId("search-input").press("Enter");
  await expect(page.getByTestId("search-status")).toHaveText("第 1 / 2 筆");
  await expect(page.getByTestId("text-pane")).toBeVisible();
  await expect(page.getByTestId("search-current")).toHaveText("AnyDocument");
  await page.getByTestId("search-next").click();
  await expect(page.getByTestId("search-status")).toHaveText("第 2 / 2 筆");
  await expect(page.getByTestId("search-current")).toHaveText("anydocument");
  await page.getByTestId("search-input").fill("no such words");
  await page.getByTestId("search-input").press("Enter");
  await expect(page.getByTestId("search-status")).toHaveText("找不到「no such words」");
  await page.getByTestId("text-toggle").click();
  await expect(page.getByTestId("text-pane")).toBeHidden();
});

test("routes plain text to the viewer with the text pane open", async ({ page }) => {
  const id = await upload(page, {
    name: "說明.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("繁體中文測試\nAnyDocument 檢視器\n", "utf8"),
  });
  await page.goto(`/#/docs/${id}`);
  await expect(page).toHaveURL(new RegExp(`#/docs/${id}/text$`));
  await expect(page.getByTestId("text-pane")).toBeVisible();
  await expect(page.getByTestId("text-body")).toContainText("繁體中文測試");
  await page.getByTestId("search-input").fill("中文");
  await page.getByTestId("search-input").press("Enter");
  await expect(page.getByTestId("search-status")).toHaveText("第 1 / 1 筆");
});

test("shows images at their own size in the image view", async ({ page }) => {
  const id = await upload(page, { name: "red.png", mimeType: "image/png", buffer: PNG_4x2 });
  await page.goto(`/#/docs/${id}`);
  await expect(page).toHaveURL(new RegExp(`#/docs/${id}/image$`));
  const image = page.getByTestId("page-image");
  await expect(image).toBeVisible();
  await expect(page.getByTestId("thumbnails")).toBeHidden();
  await expect(image).toHaveCSS("width", "4px");
  await page.getByTestId("zoom-in").click();
  await page.getByTestId("zoom-in").click();
  await page.getByTestId("zoom-in").click();
  await page.getByTestId("zoom-in").click();
  await expect(page.getByTestId("zoom-level")).toHaveText("300%");
  await expect(image).toHaveCSS("width", "12px");
});
