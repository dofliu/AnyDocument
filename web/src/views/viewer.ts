/**
 * Generic paged viewer (T111): renders the pages / layouts / frames of any
 * document through `GET /docs/{id}/render/{part}`, with zoom, a thumbnail strip,
 * keyboard navigation and a text pane with search over `GET /docs/{id}/text`.
 *
 * Images are fetched as Blobs (so the API key header is sent) and shown through
 * object URLs, which are revoked when the view is disposed.
 */

import type { DocumentInfo, RenderList, TextWindow } from "../api";
import type { AppContext } from "../context";
import { clear, h } from "../dom";
import {
  clampPage,
  displaySize,
  findMatches,
  fitWidthZoom,
  MAX_TEXT_CHARS,
  parsePageInput,
  renderSize,
  segmentText,
  stepZoom,
  THUMBNAIL_SIZE,
  type TextMatch,
  unitLabel,
  zoomLabel,
} from "../viewer-model";
import { describeError } from "./home";

/** Options of {@link renderViewer}. */
export interface ViewerOptions {
  /** Open the text pane on start (the plain-text view). */
  textFirst?: boolean;
}

/** Most page images kept as object URLs at once (least recently used are revoked). */
const PAGE_CACHE_LIMIT = 12;
/** Thumbnails loaded at the same time when IntersectionObserver is unavailable. */
const THUMBNAIL_CONCURRENCY = 2;

/** Render the viewer of `doc` into `host`. Returns a cleanup function. */
export function renderViewer(
  host: HTMLElement,
  ctx: AppContext,
  doc: DocumentInfo,
  options: ViewerOptions = {},
): () => void {
  let disposed = false;
  let renderList: RenderList | null = null;
  let page = 0;
  let zoom = 1;
  let fitWidth = false;
  let pageToken = 0;
  let natural: { width: number; height: number; requested: number } | null = null;
  const pageCache = new Map<string, string>();
  const inflight = new Map<string, Promise<Blob>>();
  const thumbUrls: string[] = [];
  const cleanups: (() => void)[] = [];
  const dpr = () => (typeof window !== "undefined" && window.devicePixelRatio) || 1;

  // --- text state ---
  let textWindow: TextWindow | null = null;
  let textLoading: Promise<TextWindow | null> | null = null;
  let matches: TextMatch[] = [];
  let current = -1;
  let markEls: HTMLElement[] = [];
  let textOpen = false;

  // --- toolbar ---
  const prev = h("button", { text: "‹", attrs: { type: "button", "aria-label": "上一頁", "data-testid": "page-prev" } });
  const next = h("button", { text: "›", attrs: { type: "button", "aria-label": "下一頁", "data-testid": "page-next" } });
  const pageInput = h("input", {
    class: "page-input",
    attrs: { type: "text", inputmode: "numeric", "aria-label": "頁碼", "data-testid": "page-input", value: "1" },
  });
  const pageCount = h("span", { class: "muted", attrs: { "data-testid": "page-count" } });
  const zoomOut = h("button", { text: "−", attrs: { type: "button", "aria-label": "縮小", "data-testid": "zoom-out" } });
  const zoomIn = h("button", { text: "+", attrs: { type: "button", "aria-label": "放大", "data-testid": "zoom-in" } });
  const zoomText = h("span", { class: "zoom-level", text: "100%", attrs: { "data-testid": "zoom-level" } });
  const fitButton = h("button", {
    text: "符合寬度",
    attrs: { type: "button", "aria-pressed": "false", "data-testid": "zoom-fit" },
  });
  const resetButton = h("button", { text: "100%", attrs: { type: "button", "data-testid": "zoom-reset" } });
  const searchInput = h("input", {
    class: "search-input",
    attrs: { type: "search", placeholder: "搜尋文字", "aria-label": "搜尋文字", "data-testid": "search-input" },
  });
  const searchPrev = h("button", { text: "▲", attrs: { type: "button", "aria-label": "上一筆", "data-testid": "search-prev" } });
  const searchNext = h("button", { text: "▼", attrs: { type: "button", "aria-label": "下一筆", "data-testid": "search-next" } });
  const searchStatus = h("span", { class: "muted search-status", attrs: { "data-testid": "search-status", "aria-live": "polite" } });
  const searchForm = h(
    "form",
    { class: "search-form", attrs: { role: "search", "data-testid": "search-form" } },
    searchInput,
    h("button", { text: "搜尋", attrs: { type: "submit" } }),
    searchPrev,
    searchNext,
    searchStatus,
  );
  const textToggle = h("button", {
    text: "文字",
    attrs: { type: "button", "aria-pressed": "false", "data-testid": "text-toggle" },
  });
  const pageGroup = h("div", { class: "tool-group" }, prev, pageInput, pageCount, next);
  const zoomGroup = h("div", { class: "tool-group" }, zoomOut, zoomText, zoomIn, fitButton, resetButton);
  const toolbar = h(
    "div",
    { class: "viewer-toolbar", attrs: { role: "toolbar", "aria-label": "檢視器工具列" } },
    pageGroup,
    zoomGroup,
    searchForm,
    textToggle,
  );

  // --- body ---
  const thumbs = h("nav", { class: "thumbs", attrs: { "aria-label": "頁面縮圖", "data-testid": "thumbnails" } });
  const image = h("img", { class: "page-image", attrs: { alt: "", "data-testid": "page-image" } });
  image.hidden = true;
  const stageStatus = h("p", { class: "muted", text: "載入中…", attrs: { "data-testid": "viewer-status" } });
  const stage = h("div", { class: "stage", attrs: { "data-testid": "stage", tabindex: "0" } }, stageStatus, image);
  const textBody = h("pre", { class: "text-body", attrs: { "data-testid": "text-body" } });
  const textNote = h("p", { class: "muted", attrs: { "data-testid": "text-note" } });
  const textPane = h(
    "aside",
    { class: "text-pane", attrs: { "aria-label": "文件文字", "data-testid": "text-pane" } },
    textNote,
    textBody,
  );
  textPane.hidden = true;
  const body = h("div", { class: "viewer-body" }, thumbs, stage, textPane);
  const root = h(
    "section",
    { class: "viewer", attrs: { "data-testid": "viewer", "data-page": "0", "data-zoom": "1" } },
    toolbar,
    body,
  );
  host.append(root);

  // --- pages ---
  function count(): number {
    return renderList?.count ?? 0;
  }

  function updateControls(): void {
    const n = count();
    prev.disabled = n === 0 || page <= 0;
    next.disabled = n === 0 || page >= n - 1;
    pageInput.disabled = n === 0;
    if (document.activeElement !== pageInput) pageInput.value = n ? String(page + 1) : "0";
    pageCount.textContent = `/ ${n}`;
    zoomText.textContent = zoomLabel(zoom);
    zoomOut.disabled = n === 0;
    zoomIn.disabled = n === 0;
    fitButton.disabled = n === 0;
    resetButton.disabled = n === 0;
    fitButton.setAttribute("aria-pressed", String(fitWidth));
    root.dataset.page = String(page);
    root.dataset.zoom = String(zoom);
    for (const [index, el] of Array.from(thumbs.children).entries()) {
      const active = index === page;
      el.classList.toggle("active", active);
      if (active) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    }
  }

  function cachePut(key: string, url: string): void {
    pageCache.set(key, url);
    while (pageCache.size > PAGE_CACHE_LIMIT) {
      const oldest = pageCache.keys().next().value;
      if (oldest === undefined) break;
      const stale = pageCache.get(oldest);
      pageCache.delete(oldest);
      if (stale && stale !== image.getAttribute("src")) URL.revokeObjectURL(stale);
    }
  }

  function applyDisplaySize(): void {
    if (!natural) return;
    if (fitWidth) {
      const available = stage.clientWidth - 24;
      if (available > 0) zoom = fitWidthZoom(natural, natural.requested, available, dpr());
    }
    const size = displaySize(natural, natural.requested, zoom, dpr());
    image.style.width = `${size.width}px`;
    image.style.height = `${size.height}px`;
    updateControls();
  }

  async function showPage(index: number): Promise<void> {
    const n = count();
    if (n === 0) return;
    page = clampPage(index, n);
    updateControls();
    const token = ++pageToken;
    const size = renderSize(zoom, dpr());
    const key = `${page}@${size}`;
    let url = pageCache.get(key);
    if (url) {
      pageCache.delete(key);
      pageCache.set(key, url);
    } else {
      stageStatus.textContent = `載入第 ${page + 1} ${unitLabel(renderList?.unit ?? "")}…`;
      stageStatus.classList.remove("error");
      stageStatus.hidden = false;
      try {
        let request = inflight.get(key);
        if (!request) {
          request = ctx.api.render(doc.id, page, { size });
          inflight.set(key, request);
          const forget = () => inflight.delete(key);
          request.then(forget, forget);
        }
        const blob = await request;
        if (disposed) return;
        url = pageCache.get(key);
        if (url) {
          pageCache.delete(key);
          pageCache.set(key, url);
        } else {
          url = URL.createObjectURL(blob);
          cachePut(key, url);
        }
      } catch (error) {
        if (disposed || token !== pageToken) return;
        stageStatus.textContent = `無法渲染第 ${page + 1} ${unitLabel(renderList?.unit ?? "")}：${describeError(error)}`;
        stageStatus.classList.add("error");
        image.hidden = true;
        return;
      }
    }
    if (token !== pageToken) return;
    const finalUrl = url;
    await new Promise<void>((resolve) => {
      const done = () => {
        image.removeEventListener("load", done);
        image.removeEventListener("error", done);
        resolve();
      };
      image.addEventListener("load", done);
      image.addEventListener("error", done);
      image.src = finalUrl;
      // jsdom never loads images; resolve right away when no layout engine exists.
      if (image.complete && image.naturalWidth > 0) done();
      if (typeof navigator !== "undefined" && /jsdom/i.test(navigator.userAgent)) done();
    });
    if (disposed || token !== pageToken) return;
    image.alt = `第 ${page + 1} ${unitLabel(renderList?.unit ?? "")}`;
    image.dataset.part = String(page);
    image.dataset.size = String(size);
    natural = {
      width: image.naturalWidth || size,
      height: image.naturalHeight || size,
      requested: size,
    };
    stageStatus.hidden = true;
    image.hidden = false;
    applyDisplaySize();
    thumbs.children[page]?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }

  function setZoom(value: number, keepFit = false): void {
    fitWidth = keepFit;
    zoom = value;
    void showPage(page);
  }

  function buildThumbnails(list: RenderList): void {
    clear(thumbs);
    const label = unitLabel(list.unit);
    const pending: { index: number; img: HTMLImageElement }[] = [];
    for (let index = 0; index < list.count; index += 1) {
      const img = h("img", { attrs: { alt: "", loading: "lazy" } });
      const button = h(
        "button",
        {
          class: "thumb",
          attrs: { type: "button", "data-testid": `thumb-${index}`, "aria-label": `第 ${index + 1} ${label}` },
          on: { click: () => void showPage(index) },
        },
        img,
        h("span", { text: String(index + 1) }),
      );
      thumbs.append(button);
      pending.push({ index, img });
    }
    const load = async (item: { index: number; img: HTMLImageElement }): Promise<void> => {
      try {
        const blob = await ctx.api.render(doc.id, item.index, { size: THUMBNAIL_SIZE });
        if (disposed) return;
        const url = URL.createObjectURL(blob);
        thumbUrls.push(url);
        item.img.src = url;
        item.img.closest("button")?.setAttribute("data-loaded", "true");
      } catch {
        item.img.closest("button")?.setAttribute("data-loaded", "error");
      }
    };
    if (typeof IntersectionObserver !== "undefined") {
      const byElement = new Map(pending.map((item) => [item.img.closest("button") as Element, item]));
      const observer = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            observer.unobserve(entry.target);
            const item = byElement.get(entry.target);
            if (item) void load(item);
          }
        },
        { root: thumbs, rootMargin: "200px" },
      );
      for (const el of byElement.keys()) observer.observe(el);
      cleanups.push(() => observer.disconnect());
    } else {
      const queue = [...pending];
      const worker = async (): Promise<void> => {
        for (let item = queue.shift(); item && !disposed; item = queue.shift()) await load(item);
      };
      for (let i = 0; i < THUMBNAIL_CONCURRENCY; i += 1) void worker();
    }
  }

  // --- text & search ---
  async function fetchText(): Promise<TextWindow | null> {
    try {
      const window = await ctx.api.text(doc.id, { limit: MAX_TEXT_CHARS });
      if (typeof window?.text !== "string") throw new Error("Invalid text response");
      if (disposed) return null;
      textWindow = window;
      const total = Number(window.total) || 0;
      if (total === 0) textNote.textContent = "此文件沒有可擷取的文字。";
      else if (window.truncated) {
        textNote.textContent = `僅顯示前 ${window.text.length.toLocaleString()} 字（共 ${total.toLocaleString()} 字）。`;
      } else textNote.textContent = `共 ${total.toLocaleString()} 字`;
      textNote.classList.remove("error");
      paintText();
      return window;
    } catch (error) {
      if (disposed) return null;
      textLoading = null;
      textNote.textContent = `無法取得文字：${describeError(error)}`;
      textNote.classList.add("error");
      return null;
    }
  }

  function loadText(): Promise<TextWindow | null> {
    textLoading ??= fetchText();
    return textLoading;
  }

  function showTextPane(open: boolean): void {
    textOpen = open;
    textPane.hidden = !open;
    textToggle.setAttribute("aria-pressed", String(open));
    body.classList.toggle("with-text", open);
    if (open) {
      if (!textWindow) textNote.textContent = "載入文字中…";
      void loadText();
    }
    if (natural && fitWidth) applyDisplaySize();
  }

  function paintText(): void {
    clear(textBody);
    markEls = [];
    if (!textWindow) return;
    for (const segment of segmentText(textWindow.text, matches)) {
      if (segment.match === null) {
        textBody.append(document.createTextNode(segment.text));
      } else {
        const mark = h("mark", { text: segment.text, attrs: { "data-match": String(segment.match) } });
        markEls.push(mark);
        textBody.append(mark);
      }
    }
    highlightCurrent();
  }

  function highlightCurrent(): void {
    markEls.forEach((mark, index) => {
      mark.classList.toggle("current", index === current);
      if (index === current) mark.setAttribute("data-testid", "search-current");
      else mark.removeAttribute("data-testid");
    });
    markEls[current]?.scrollIntoView?.({ block: "center" });
    searchPrev.disabled = matches.length === 0;
    searchNext.disabled = matches.length === 0;
  }

  async function search(): Promise<void> {
    const query = searchInput.value;
    if (!query.trim()) {
      matches = [];
      current = -1;
      searchStatus.textContent = "";
      paintText();
      return;
    }
    showTextPane(true);
    searchStatus.textContent = "搜尋中…";
    const window = await loadText();
    if (disposed || query !== searchInput.value) return;
    if (!window) {
      searchStatus.textContent = "無法搜尋";
      return;
    }
    matches = findMatches(window.text, query);
    current = matches.length ? 0 : -1;
    paintText();
    updateSearchStatus(query);
  }

  function updateSearchStatus(query: string): void {
    if (matches.length === 0) searchStatus.textContent = `找不到「${query.trim()}」`;
    else searchStatus.textContent = `第 ${current + 1} / ${matches.length} 筆`;
  }

  function moveMatch(delta: number): void {
    if (matches.length === 0) return;
    current = (current + delta + matches.length) % matches.length;
    highlightCurrent();
    updateSearchStatus(searchInput.value);
  }

  // --- events ---
  prev.addEventListener("click", () => void showPage(page - 1));
  next.addEventListener("click", () => void showPage(page + 1));
  pageInput.addEventListener("change", () => {
    const target = parsePageInput(pageInput.value, count());
    if (target === null) pageInput.value = String(page + 1);
    else void showPage(target);
  });
  pageInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") pageInput.dispatchEvent(new Event("change"));
  });
  zoomIn.addEventListener("click", () => setZoom(stepZoom(zoom, 1)));
  zoomOut.addEventListener("click", () => setZoom(stepZoom(zoom, -1)));
  resetButton.addEventListener("click", () => setZoom(1));
  fitButton.addEventListener("click", () => {
    if (fitWidth) {
      fitWidth = false;
      updateControls();
      return;
    }
    fitWidth = true;
    applyDisplaySize();
    void showPage(page);
  });
  textToggle.addEventListener("click", () => showTextPane(!textOpen));
  searchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    void search();
  });
  searchInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.shiftKey) {
      event.preventDefault();
      moveMatch(-1);
    }
  });
  searchPrev.addEventListener("click", () => moveMatch(-1));
  searchNext.addEventListener("click", () => moveMatch(1));
  root.addEventListener("keydown", (event) => {
    const target = event.target as HTMLElement | null;
    if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA")) return;
    const n = count();
    let handled = true;
    if (event.key === "ArrowRight" || event.key === "PageDown") void showPage(page + 1);
    else if (event.key === "ArrowLeft" || event.key === "PageUp") void showPage(page - 1);
    else if (event.key === "Home") void showPage(0);
    else if (event.key === "End") void showPage(n - 1);
    else if (event.key === "+" || event.key === "=") setZoom(stepZoom(zoom, 1));
    else if (event.key === "-") setZoom(stepZoom(zoom, -1));
    else handled = false;
    if (handled && n > 0) event.preventDefault();
  });
  if (typeof ResizeObserver !== "undefined") {
    const observer = new ResizeObserver(() => {
      if (fitWidth) applyDisplaySize();
    });
    observer.observe(stage);
    cleanups.push(() => observer.disconnect());
  }

  // --- start ---
  updateControls();
  searchPrev.disabled = true;
  searchNext.disabled = true;
  if (options.textFirst) showTextPane(true);
  ctx.api.renderList(doc.id).then(
    (list) => {
      if (disposed) return;
      renderList = list;
      root.dataset.unit = list.unit;
      root.dataset.count = String(list.count);
      if (list.count === 0) {
        stageStatus.textContent = "此文件沒有可顯示的頁面。";
        updateControls();
        return;
      }
      buildThumbnails(list);
      thumbs.hidden = list.count < 2;
      void showPage(0);
    },
    (error: unknown) => {
      if (disposed) return;
      thumbs.hidden = true;
      stageStatus.textContent = `無法渲染此文件：${describeError(error)}`;
      stageStatus.classList.add("error");
      root.dataset.count = "0";
      updateControls();
      showTextPane(true);
    },
  );

  return () => {
    disposed = true;
    for (const cleanup of cleanups) cleanup();
    const shown = image.getAttribute("src");
    if (shown?.startsWith("blob:") && ![...pageCache.values()].includes(shown)) URL.revokeObjectURL(shown);
    for (const url of pageCache.values()) URL.revokeObjectURL(url);
    for (const url of thumbUrls) URL.revokeObjectURL(url);
    pageCache.clear();
  };
}
