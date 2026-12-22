/**
 * PDF page editor (T112a/T112b): a grid of page tiles where pages are selected,
 * reordered by drag and drop (or the move buttons / Alt+arrow keys), rotated and
 * deleted; blank pages are inserted, other PDF sessions merged (chosen from the
 * session list or uploaded) and annotations drawn on an enlarged page (highlight,
 * text note / free-text box, rectangle, stamp) or removed. Every change is one `POST /docs/{id}/edit` step, so the server's
 * version history provides undo and redo (`/undo`, `/redo`, `/history`).
 *
 * Tile images come from `GET /docs/{id}/render/{page}` as Blobs (the API key
 * header is sent) and are re-fetched after each change; object URLs are revoked
 * when tiles are rebuilt and when the view is disposed.
 */

import type { DocumentInfo, EditHistory, EditOperation, PartInfo } from "../api";
import type { AppContext } from "../context";
import { clear, h } from "../dom";
import {
  ANNOTATION_TOOLS,
  annotationOperation,
  type AnnotationTool,
  clampSelection,
  dragRect,
  insertBlankOperation,
  mergeOperation,
  type PageGeometry,
  removeAnnotationsOperation,
  STAMP_LABELS,
  deleteOperation,
  describeOperations,
  dropTarget,
  EMPTY_SELECTION,
  movePermutation,
  pagesAfterReorder,
  reorderOperation,
  rotateOperation,
  select,
  selectAll,
  type Selection,
  selectionLabel,
  stepTarget,
  TILE_SIZE,
} from "../pdf-editor-model";
import { describeError } from "./home";

/** Tile render requests in flight at the same time. */
const TILE_CONCURRENCY = 1;

/** Longest side (px) of the enlarged page in the annotator. */
const ANNOTATOR_SIZE = 900;

/** Page geometry from `/parts` (falls back to the page size when box/rotation are missing). */
function geometryOf(part: PartInfo | undefined): PageGeometry | null {
  if (!part) return null;
  if (part.box && part.box.length === 4) return { box: part.box, rotation: part.rotation ?? 0 };
  if (part.size) return { box: [0, 0, part.size[0], part.size[1]], rotation: 0 };
  return null;
}

/** Render the PDF page editor of `doc` into `host`. Returns a cleanup function. */
export function renderPdfEditor(host: HTMLElement, ctx: AppContext, doc: DocumentInfo): () => void {
  let disposed = false;
  let count = 0;
  let selection: Selection = EMPTY_SELECTION;
  let history: EditHistory | null = null;
  let busy = false;
  let generation = 0;
  let dragging: number[] | null = null;
  let tileUrls: string[] = [];
  let observer: IntersectionObserver | null = null;
  let annotPage: number | null = null;
  let annotGeometry: PageGeometry | null = null;
  let annotUrl: string | null = null;
  let annotToken = 0;
  let tool: AnnotationTool = "highlight";
  let drawStart: { x: number; y: number } | null = null;

  // --- toolbar ---
  const button = (text: string, testid: string, label: string) =>
    h("button", { text, attrs: { type: "button", "aria-label": label, title: label, "data-testid": testid } });
  const undoButton = button("↶ 復原", "pdf-undo", "復原 (Ctrl+Z)");
  const redoButton = button("↷ 重做", "pdf-redo", "重做 (Ctrl+Y)");
  const rotateLeft = button("⟲ 左轉", "pdf-rotate-left", "向左旋轉 90°");
  const rotateRight = button("⟳ 右轉", "pdf-rotate-right", "向右旋轉 90°");
  const moveEarlier = button("← 前移", "pdf-move-earlier", "往前移一頁 (Alt+←)");
  const moveLater = button("後移 →", "pdf-move-later", "往後移一頁 (Alt+→)");
  const deleteButton = button("刪除", "pdf-delete", "刪除選取的頁面 (Delete)");
  deleteButton.classList.add("danger");
  const selectAllButton = button("全選", "pdf-select-all", "選取全部頁面 (Ctrl+A)");
  const clearButton = button("取消選取", "pdf-select-none", "取消選取 (Esc)");
  const insertBlankButton = button("＋ 空白頁", "pdf-insert-blank", "在選取的頁面前插入空白頁（未選取時加在最後）");
  const mergeButton = button("合併…", "pdf-merge", "附加其他 PDF 的頁面");
  const annotateButton = button("註解…", "pdf-annotate", "在選取的頁面上新增註解（雙擊縮圖）");
  const removeAnnotsButton = button("移除註解", "pdf-remove-annotations", "移除選取頁面上的所有註解");
  const status = h("span", { class: "muted", attrs: { "data-testid": "pdf-selection", "aria-live": "polite" } });
  const versionText = h("span", { class: "muted", attrs: { "data-testid": "pdf-version" } });
  const toolbar = h(
    "div",
    { class: "viewer-toolbar", attrs: { role: "toolbar", "aria-label": "PDF 編輯工具列" } },
    h("div", { class: "tool-group" }, undoButton, redoButton),
    h("div", { class: "tool-group" }, rotateLeft, rotateRight, moveEarlier, moveLater, deleteButton),
    h("div", { class: "tool-group" }, insertBlankButton, mergeButton, annotateButton, removeAnnotsButton),
    h("div", { class: "tool-group" }, selectAllButton, clearButton),
    status,
    versionText,
  );
  const message = h("p", { class: "muted", text: "載入中…", attrs: { "data-testid": "pdf-status" } });
  const hint = h("p", {
    class: "muted hint",
    text: "點選頁面以選取（Ctrl/⌘ 多選、Shift 範圍選取），拖曳縮圖可調整頁序。",
  });
  const grid = h("div", {
    class: "page-grid",
    attrs: { role: "listbox", "aria-multiselectable": "true", "aria-label": "頁面", tabindex: "0", "data-testid": "pdf-pages" },
  });

  // --- merge panel ---
  const mergeList = h("ul", { class: "merge-list", attrs: { "data-testid": "pdf-merge-list" } });
  const mergeEmpty = h("p", { class: "muted", text: "沒有其他 PDF 文件，可上傳要附加的 PDF。" });
  const mergeFile = h("input", {
    attrs: { type: "file", accept: ".pdf,application/pdf", multiple: "", "data-testid": "pdf-merge-file", "aria-label": "上傳要附加的 PDF" },
  });
  const mergeApply = button("附加到文件最後", "pdf-merge-apply", "依勾選順序把頁面附加到文件最後");
  const mergeCancel = button("關閉", "pdf-merge-cancel", "關閉合併面板");
  const mergePanel = h(
    "section",
    { class: "editor-panel", attrs: { "data-testid": "pdf-merge-panel", "aria-label": "合併 PDF" } },
    h("h3", { text: "合併其他 PDF" }),
    mergeEmpty,
    mergeList,
    h("label", { class: "field" }, "上傳 PDF：", mergeFile),
    h("div", { class: "tool-group" }, mergeApply, mergeCancel),
  );
  mergePanel.hidden = true;

  // --- annotator ---
  const toolButtons = new Map<AnnotationTool, HTMLButtonElement>();
  for (const item of ANNOTATION_TOOLS) {
    const toolButton = button(item.label, `pdf-annot-tool-${item.tool}`, item.label);
    toolButton.setAttribute("aria-pressed", "false");
    toolButtons.set(item.tool, toolButton);
  }
  const colorInput = h("input", {
    attrs: { type: "color", value: "#ffff00", "data-testid": "pdf-annot-color", "aria-label": "顏色" },
  });
  const textInput = h("input", {
    attrs: { type: "text", maxlength: "500", placeholder: "註解文字", "data-testid": "pdf-annot-text", "aria-label": "註解文字" },
  });
  const stampSelect = h(
    "select",
    { attrs: { "data-testid": "pdf-annot-stamp", "aria-label": "印章文字" } },
    ...STAMP_LABELS.map((label) => h("option", { text: label, attrs: { value: label } })),
  );
  const annotClose = button("關閉", "pdf-annot-close", "關閉註解面板 (Esc)");
  const annotTitle = h("h3", { text: "註解" });
  const annotHint = h("p", { class: "muted hint" });
  const annotImage = h("img", { attrs: { alt: "", draggable: "false", "data-testid": "pdf-annot-image" } });
  const annotDraft = h("div", { class: "annot-draft", attrs: { "data-testid": "pdf-annot-draft" } });
  annotDraft.hidden = true;
  const annotStage = h("div", { class: "annot-stage", attrs: { "data-testid": "pdf-annot-stage" } }, annotImage, annotDraft);
  const annotPanel = h(
    "section",
    { class: "editor-panel", attrs: { "data-testid": "pdf-annot-panel", "aria-label": "頁面註解" } },
    h("div", { class: "panel-head" }, annotTitle, annotClose),
    h("div", { class: "tool-group", attrs: { role: "group", "aria-label": "註解工具" } }, ...toolButtons.values()),
    h("div", { class: "tool-group" }, colorInput, textInput, stampSelect),
    annotHint,
    annotStage,
  );
  annotPanel.hidden = true;

  const root = h(
    "section",
    { class: "pdf-editor", attrs: { "data-testid": "pdf-editor", "data-count": "0", "data-version": "0" } },
    toolbar,
    hint,
    message,
    mergePanel,
    annotPanel,
    grid,
  );
  host.append(root);

  // --- state → DOM ---
  function tiles(): HTMLElement[] {
    return Array.from(grid.children) as HTMLElement[];
  }

  function updateControls(): void {
    const selected = selection.pages;
    const none = selected.length === 0;
    undoButton.disabled = busy || !history?.can_undo;
    redoButton.disabled = busy || !history?.can_redo;
    const undoStep = history?.undo[history.undo.length - 1];
    const redoStep = history?.redo[history.redo.length - 1];
    undoButton.title = undoStep ? `復原：${describeOperations(undoStep.operations)}` : "沒有可復原的步驟";
    redoButton.title = redoStep ? `重做：${describeOperations(redoStep.operations)}` : "沒有可重做的步驟";
    rotateLeft.disabled = busy || none;
    rotateRight.disabled = busy || none;
    moveEarlier.disabled = busy || stepTarget(count, selected, -1) === null;
    moveLater.disabled = busy || stepTarget(count, selected, 1) === null;
    deleteButton.disabled = busy || deleteOperation(selected, count) === null;
    deleteButton.title =
      !none && selected.length >= count ? "無法刪除全部頁面" : "刪除選取的頁面 (Delete)";
    insertBlankButton.disabled = busy;
    mergeButton.disabled = busy;
    annotateButton.disabled = busy || selected.length !== 1;
    removeAnnotsButton.disabled = busy || none;
    mergeApply.disabled = busy || checkedMerge().length === 0;
    for (const [name, toolButton] of toolButtons) toolButton.setAttribute("aria-pressed", String(name === tool));
    textInput.hidden = tool !== "text";
    stampSelect.hidden = tool !== "stamp";
    annotStage.classList.toggle("busy", busy);
    selectAllButton.disabled = busy || count === 0;
    clearButton.disabled = busy || none;
    status.textContent = selectionLabel(selected.length, count);
    versionText.textContent = history ? `版本 ${history.version}` : "";
    root.dataset.count = String(count);
    root.dataset.version = String(history?.version ?? 0);
    root.dataset.selected = selected.join(",");
    root.setAttribute("aria-busy", String(busy));
    const chosen = new Set(selected);
    for (const [index, tile] of tiles().entries()) {
      const on = chosen.has(index);
      tile.classList.toggle("selected", on);
      tile.setAttribute("aria-selected", String(on));
    }
  }

  function setSelection(next: Selection): void {
    selection = next;
    updateControls();
  }

  function clearDropMarks(): void {
    for (const tile of tiles()) tile.classList.remove("drop-before", "drop-after", "dragging");
  }

  function revokeTiles(): void {
    for (const url of tileUrls) URL.revokeObjectURL(url);
    tileUrls = [];
    observer?.disconnect();
    observer = null;
  }

  function buildTiles(): void {
    revokeTiles();
    clear(grid);
    const gen = generation;
    const pending: { index: number; img: HTMLImageElement; tile: HTMLElement }[] = [];
    for (let index = 0; index < count; index += 1) {
      const img = h("img", { attrs: { alt: "", draggable: "false" } });
      const tile = h(
        "div",
        {
          class: "page-tile",
          attrs: {
            role: "option",
            draggable: "true",
            "aria-selected": "false",
            "aria-label": `第 ${index + 1} 頁`,
            "data-testid": `pdf-page-${index}`,
            "data-index": String(index),
          },
        },
        h("div", { class: "page-tile-image" }, img),
        h("span", { class: "page-tile-number", text: String(index + 1) }),
      );
      grid.append(tile);
      pending.push({ index, img, tile });
    }
    const load = async (item: (typeof pending)[number]): Promise<void> => {
      try {
        const blob = await ctx.api.render(doc.id, item.index, { size: TILE_SIZE });
        if (disposed || gen !== generation) return;
        const url = URL.createObjectURL(blob);
        tileUrls.push(url);
        item.img.src = url;
        item.tile.dataset.loaded = "true";
      } catch {
        if (disposed || gen !== generation) return;
        item.tile.dataset.loaded = "error";
        item.img.alt = "無法渲染";
      }
    };
    // Tiles are rendered one request at a time, in the order they become visible,
    // so a long document does not flood the server with parallel renders.
    const queue: (typeof pending)[number][] = [];
    let workers = 0;
    const pump = async (): Promise<void> => {
      workers += 1;
      try {
        for (let item = queue.shift(); item && !disposed && gen === generation; item = queue.shift()) await load(item);
      } finally {
        workers -= 1;
      }
    };
    const enqueue = (item: (typeof pending)[number]): void => {
      queue.push(item);
      if (workers < TILE_CONCURRENCY) void pump();
    };
    if (typeof IntersectionObserver !== "undefined") {
      const byTile = new Map(pending.map((item) => [item.tile as Element, item]));
      const io = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            io.unobserve(entry.target);
            const item = byTile.get(entry.target);
            if (item) enqueue(item);
          }
        },
        { rootMargin: "300px" },
      );
      for (const tile of byTile.keys()) io.observe(tile);
      observer = io;
    } else {
      for (const item of pending) enqueue(item);
    }
    updateControls();
  }

  /** Re-read the page count and history, then rebuild the tiles. */
  async function reload(): Promise<void> {
    generation += 1;
    const [list, hist] = await Promise.all([ctx.api.renderList(doc.id), ctx.api.history(doc.id)]);
    if (disposed) return;
    count = list.count;
    history = hist;
    selection = clampSelection(selection, count);
    message.hidden = count > 0;
    if (count === 0) message.textContent = "此文件沒有頁面。";
    buildTiles();
    if (annotPage !== null) void refreshAnnotator();
  }

  /** Run one server-side change (edit, undo or redo) and refresh the page grid. */
  async function run(action: () => Promise<unknown>, after?: Selection, done?: string): Promise<void> {
    if (busy || disposed) return;
    busy = true;
    updateControls();
    try {
      await action();
      if (disposed) return;
      if (after) selection = after;
      await reload();
      if (done && !disposed) ctx.notify(done);
    } catch (error) {
      if (disposed) return;
      ctx.notify(`操作失敗：${describeError(error)}`, "error");
      try {
        await reload();
      } catch {
        // keep the current grid; the notice already reports the failure
      }
    } finally {
      busy = false;
      if (!disposed) updateControls();
    }
  }

  function edit(operation: EditOperation | null, after?: Selection): void {
    if (!operation) return;
    void run(() => ctx.api.edit(doc.id, [operation]), after);
  }

  function move(target: number, pages: readonly number[] = selection.pages): void {
    const order = movePermutation(count, pages, target);
    const operation = reorderOperation(order);
    if (!operation) return;
    const moved = pagesAfterReorder(order, pages);
    edit(operation, { pages: moved, anchor: moved[0] ?? null });
  }

  function rotate(direction: 1 | -1): void {
    edit(rotateOperation(selection.pages, direction), selection);
  }

  function remove(): void {
    const operation = deleteOperation(selection.pages, count);
    if (!operation) return;
    const first = selection.pages[0] ?? 0;
    const remaining = count - selection.pages.length;
    const focus = Math.min(first, remaining - 1);
    edit(operation, { pages: [focus], anchor: focus });
  }

  function step(direction: -1 | 1): void {
    const target = stepTarget(count, selection.pages, direction);
    if (target !== null) move(target);
  }

  function undo(): void {
    if (history?.can_undo) void run(() => ctx.api.undo(doc.id));
  }

  function redo(): void {
    if (history?.can_redo) void run(() => ctx.api.redo(doc.id));
  }

  function insertBlank(): void {
    const operation = insertBlankOperation(selection.pages, count);
    const index = Number(operation.params?.index ?? count);
    edit(operation, { pages: [index], anchor: index });
  }

  function removeAnnotations(): void {
    if (selection.pages.length === 0) return;
    void run(() => ctx.api.edit(doc.id, [removeAnnotationsOperation(selection.pages)]), selection, "已移除註解");
  }

  // --- merge ---
  function checkedMerge(): string[] {
    return Array.from(mergeList.querySelectorAll<HTMLInputElement>("input[type=checkbox]"))
      .filter((box) => box.checked)
      .map((box) => box.value);
  }

  function addMergeOption(other: DocumentInfo, checked: boolean): void {
    const existing = Array.from(mergeList.querySelectorAll<HTMLInputElement>("input[type=checkbox]")).find(
      (box) => box.value === other.id,
    );
    if (existing) {
      existing.checked = existing.checked || checked;
      return;
    }
    const box = h("input", {
      attrs: { type: "checkbox", value: other.id, "data-testid": `pdf-merge-option-${other.id}` },
    });
    box.checked = checked;
    box.addEventListener("change", updateControls);
    mergeList.append(h("li", {}, h("label", {}, box, ` ${other.filename}`)));
    mergeEmpty.hidden = true;
  }

  async function openMerge(): Promise<void> {
    closeAnnotator();
    clear(mergeList);
    mergeEmpty.hidden = false;
    mergeEmpty.textContent = "載入中…";
    mergePanel.hidden = false;
    updateControls();
    try {
      const docs = await ctx.api.listDocuments();
      if (disposed) return;
      mergeEmpty.textContent = "沒有其他 PDF 文件，可上傳要附加的 PDF。";
      for (const other of docs) if (other.format === "pdf" && other.id !== doc.id) addMergeOption(other, false);
    } catch (error) {
      if (disposed) return;
      mergeEmpty.textContent = `無法載入文件清單：${describeError(error)}`;
    }
    updateControls();
  }

  function closeMerge(): void {
    mergePanel.hidden = true;
    mergeFile.value = "";
  }

  async function uploadForMerge(files: readonly File[]): Promise<void> {
    for (const file of files) {
      try {
        const uploaded = await ctx.api.upload(file);
        if (disposed) return;
        if (uploaded.format !== "pdf") {
          ctx.notify(`「${file.name}」不是 PDF，無法合併`, "error");
          continue;
        }
        addMergeOption(uploaded, true);
      } catch (error) {
        if (disposed) return;
        ctx.notify(`上傳失敗：${describeError(error)}`, "error");
      }
    }
    mergeFile.value = "";
    updateControls();
  }

  function applyMerge(): void {
    const ids = checkedMerge();
    const operation = mergeOperation(ids);
    if (!operation) return;
    closeMerge();
    void run(() => ctx.api.edit(doc.id, [operation]), selection, `已合併 ${ids.length} 份文件`);
  }

  // --- annotator ---
  function setTool(next: AnnotationTool): void {
    tool = next;
    colorInput.value = ANNOTATION_TOOLS.find((item) => item.tool === next)?.color ?? "#000000";
    annotHint.textContent =
      next === "text"
        ? "輸入文字後在頁面上點一下新增便利貼，或拖曳出文字方塊。"
        : "在頁面上拖曳框選位置（點一下則使用預設大小）。";
    updateControls();
  }

  function revokeAnnotImage(): void {
    if (annotUrl) URL.revokeObjectURL(annotUrl);
    annotUrl = null;
  }

  function closeAnnotator(): void {
    annotPage = null;
    annotGeometry = null;
    annotToken += 1;
    drawStart = null;
    annotDraft.hidden = true;
    annotPanel.hidden = true;
    delete annotPanel.dataset.page;
    delete annotPanel.dataset.loaded;
    revokeAnnotImage();
    annotImage.removeAttribute("src");
  }

  /** Load the geometry and image of the annotated page (after opening it or after an edit). */
  async function refreshAnnotator(): Promise<void> {
    const page = annotPage;
    if (page === null) return;
    if (page >= count) {
      closeAnnotator();
      return;
    }
    const token = (annotToken += 1);
    annotPanel.dataset.loaded = "false";
    annotTitle.textContent = `註解：第 ${page + 1} 頁`;
    try {
      const [parts, blob] = await Promise.all([
        ctx.api.parts(doc.id),
        ctx.api.render(doc.id, page, { size: ANNOTATOR_SIZE }),
      ]);
      if (disposed || token !== annotToken) return;
      annotGeometry = geometryOf(parts.parts[page]);
      revokeAnnotImage();
      annotUrl = URL.createObjectURL(blob);
      annotImage.src = annotUrl;
      annotPanel.dataset.loaded = "true";
    } catch (error) {
      if (disposed || token !== annotToken) return;
      annotPanel.dataset.loaded = "error";
      ctx.notify(`無法載入頁面：${describeError(error)}`, "error");
    }
  }

  function openAnnotator(page: number): void {
    if (page < 0 || page >= count) return;
    closeMerge();
    annotPage = page;
    annotPanel.dataset.page = String(page);
    annotPanel.hidden = false;
    setTool(tool);
    void refreshAnnotator();
    annotPanel.scrollIntoView?.({ block: "nearest" });
  }

  function stagePoint(event: MouseEvent): { x: number; y: number } | null {
    const rect = annotImage.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return { x: (event.clientX - rect.left) / rect.width, y: (event.clientY - rect.top) / rect.height };
  }

  function showDraft(start: { x: number; y: number }, end: { x: number; y: number }): void {
    const box = dragRect(start, end);
    annotDraft.hidden = false;
    annotDraft.style.left = `${box.left * 100}%`;
    annotDraft.style.top = `${box.top * 100}%`;
    annotDraft.style.width = `${(box.right - box.left) * 100}%`;
    annotDraft.style.height = `${(box.bottom - box.top) * 100}%`;
  }

  function finishDraw(end: { x: number; y: number } | null): void {
    const start = drawStart;
    drawStart = null;
    annotDraft.hidden = true;
    if (!start || annotPage === null || !annotGeometry) return;
    const operation = annotationOperation({
      tool,
      page: annotPage,
      rect: dragRect(start, end ?? start),
      geometry: annotGeometry,
      color: colorInput.value,
      text: tool === "stamp" ? stampSelect.value : textInput.value,
    });
    if (!operation) {
      ctx.notify("請先輸入註解文字", "error");
      textInput.focus();
      return;
    }
    edit(operation, selection);
  }

  const onDrawMove = (event: MouseEvent): void => {
    if (!drawStart) return;
    const point = stagePoint(event);
    if (point) showDraft(drawStart, point);
  };
  const onDrawEnd = (event: MouseEvent): void => {
    window.removeEventListener("mousemove", onDrawMove);
    window.removeEventListener("mouseup", onDrawEnd);
    if (drawStart) finishDraw(stagePoint(event));
  };

  function tileIndex(target: EventTarget | null): number | null {
    const tile = (target as Element | null)?.closest?.(".page-tile") as HTMLElement | null;
    if (!tile || !grid.contains(tile)) return null;
    const index = Number(tile.dataset.index);
    return Number.isInteger(index) ? index : null;
  }

  // --- events ---
  undoButton.addEventListener("click", undo);
  redoButton.addEventListener("click", redo);
  rotateLeft.addEventListener("click", () => rotate(-1));
  rotateRight.addEventListener("click", () => rotate(1));
  moveEarlier.addEventListener("click", () => step(-1));
  moveLater.addEventListener("click", () => step(1));
  deleteButton.addEventListener("click", remove);
  insertBlankButton.addEventListener("click", insertBlank);
  mergeButton.addEventListener("click", () => void openMerge());
  mergeCancel.addEventListener("click", closeMerge);
  mergeApply.addEventListener("click", applyMerge);
  mergeFile.addEventListener("change", () => void uploadForMerge(Array.from(mergeFile.files ?? [])));
  annotateButton.addEventListener("click", () => {
    const page = selection.pages[0];
    if (selection.pages.length === 1 && page !== undefined) openAnnotator(page);
  });
  annotClose.addEventListener("click", closeAnnotator);
  removeAnnotsButton.addEventListener("click", removeAnnotations);
  for (const [name, toolButton] of toolButtons) toolButton.addEventListener("click", () => setTool(name));
  annotStage.addEventListener("mousedown", (event) => {
    const mouse = event as MouseEvent;
    if (mouse.button !== 0 || busy || !annotGeometry || annotPanel.dataset.loaded !== "true") return;
    const point = stagePoint(mouse);
    if (!point) return;
    event.preventDefault();
    drawStart = point;
    showDraft(point, point);
    window.addEventListener("mousemove", onDrawMove);
    window.addEventListener("mouseup", onDrawEnd);
  });
  annotPanel.addEventListener("keydown", (event) => {
    if ((event as KeyboardEvent).key === "Escape") closeAnnotator();
  });
  grid.addEventListener("dblclick", (event) => {
    const index = tileIndex(event.target);
    if (index === null || busy) return;
    setSelection(select(selection, index, "single"));
    openAnnotator(index);
  });
  selectAllButton.addEventListener("click", () => setSelection(selectAll(count)));
  clearButton.addEventListener("click", () => setSelection(EMPTY_SELECTION));

  grid.addEventListener("click", (event) => {
    const index = tileIndex(event.target);
    if (index === null) return;
    const mouse = event as MouseEvent;
    const mode = mouse.shiftKey ? "range" : mouse.ctrlKey || mouse.metaKey ? "toggle" : "single";
    setSelection(select(selection, index, mode));
    grid.focus();
  });

  grid.addEventListener("dragstart", (event) => {
    const index = tileIndex(event.target);
    if (index === null || busy) {
      event.preventDefault();
      return;
    }
    if (!selection.pages.includes(index)) setSelection(select(selection, index, "single"));
    dragging = [...selection.pages];
    const transfer = (event as DragEvent).dataTransfer;
    if (transfer) {
      transfer.effectAllowed = "move";
      transfer.setData("text/plain", dragging.map((page) => page + 1).join(","));
    }
    for (const page of dragging) tiles()[page]?.classList.add("dragging");
  });

  const targetFromEvent = (event: DragEvent): number | null => {
    const index = tileIndex(event.target);
    if (index === null) return event.target === grid ? count : null;
    const tile = tiles()[index];
    if (!tile) return null;
    const rect = tile.getBoundingClientRect();
    return dropTarget(index, event.clientX - rect.left, rect.width);
  };

  grid.addEventListener("dragover", (event) => {
    if (!dragging) return;
    const target = targetFromEvent(event as DragEvent);
    if (target === null) return;
    event.preventDefault();
    const transfer = (event as DragEvent).dataTransfer;
    if (transfer) transfer.dropEffect = "move";
    for (const tile of tiles()) tile.classList.remove("drop-before", "drop-after");
    if (target < count) tiles()[target]?.classList.add("drop-before");
    else tiles()[count - 1]?.classList.add("drop-after");
  });

  grid.addEventListener("drop", (event) => {
    if (!dragging) return;
    event.preventDefault();
    const target = targetFromEvent(event as DragEvent);
    const pages = dragging;
    dragging = null;
    clearDropMarks();
    if (target !== null) move(target, pages);
  });

  grid.addEventListener("dragend", () => {
    dragging = null;
    clearDropMarks();
  });

  grid.addEventListener("keydown", (event) => {
    const key = event as KeyboardEvent;
    const mod = key.ctrlKey || key.metaKey;
    let handled = true;
    if (mod && !key.shiftKey && key.key.toLowerCase() === "z") undo();
    else if (mod && (key.key.toLowerCase() === "y" || (key.shiftKey && key.key.toLowerCase() === "z"))) redo();
    else if (mod && key.key.toLowerCase() === "a") setSelection(selectAll(count));
    else if (key.key === "Escape") setSelection(EMPTY_SELECTION);
    else if (key.key === "Delete" || key.key === "Backspace") remove();
    else if (key.altKey && key.key === "ArrowLeft") step(-1);
    else if (key.altKey && key.key === "ArrowRight") step(1);
    else if ((key.key === "ArrowLeft" || key.key === "ArrowRight") && count > 0) {
      const current = selection.anchor ?? -1;
      const delta = key.key === "ArrowLeft" ? -1 : 1;
      const index = Math.min(count - 1, Math.max(0, current + delta));
      setSelection(select(selection, index, key.shiftKey ? "range" : "single"));
      tiles()[index]?.scrollIntoView?.({ block: "nearest" });
    } else handled = false;
    if (handled) event.preventDefault();
  });

  // --- start ---
  updateControls();
  reload().then(
    () => {
      if (!disposed && count > 0) message.hidden = true;
    },
    (error: unknown) => {
      if (disposed) return;
      message.textContent = `無法載入頁面：${describeError(error)}`;
      message.classList.add("error");
    },
  );

  return () => {
    disposed = true;
    generation += 1;
    revokeTiles();
    window.removeEventListener("mousemove", onDrawMove);
    window.removeEventListener("mouseup", onDrawEnd);
    closeAnnotator();
  };
}
