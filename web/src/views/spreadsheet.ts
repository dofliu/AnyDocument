/**
 * Spreadsheet view (T113a): a virtualised cell grid with column/row headers, sheet
 * tabs, a name box and formula bar, cell editing and undo/redo.
 *
 * Cells come from `GET /docs/{id}/cells` in blocks of rows; sheets from
 * `GET /docs/{id}/sheets`. Editing (XLSX only) sends `set_cell` / `clear_range`
 * through `POST /docs/{id}/edit`, after which the visible cells, the sheet list and
 * the version history are re-read. Other spreadsheet formats (XLS, ODS, CSV, TSV)
 * are shown read-only.
 */

import type { CellData, DocumentInfo, EditHistory, EditOperation, SheetInfo } from "../api";
import type { AppContext } from "../context";
import { h } from "../dom";
import {
  alignsRight,
  blockOf,
  blockRange,
  BLOCK_ROWS,
  cellName,
  clearOperation,
  columnLetter,
  columnPx,
  displayText,
  editText,
  fillCss,
  gridExtent,
  inRange,
  MAX_GRID_COLUMNS,
  MAX_ROW,
  moveSelection,
  parseRange,
  rangeName,
  rangeOf,
  ROW_HEIGHT,
  selectCell,
  visibleRows,
  visibleSheets,
  writeOperation,
  type CellPos,
  type SheetSelection,
} from "../spreadsheet-model";
import { describeError } from "./home";

/** Width (CSS px) of the row-number column. */
const ROW_HEAD_PX = 52;
/** Viewport height assumed when the layout reports none (e.g. before attachment). */
const FALLBACK_VIEWPORT = 480;

/** Readable names of the edit operations this view sends (undo/redo tooltips). */
const OPERATION_LABELS: Readonly<Record<string, string>> = {
  set_cell: "編輯儲存格",
  set_range: "寫入範圍",
  clear_range: "清除內容",
};

function describeOperations(operations: readonly string[]): string {
  return operations.map((op) => OPERATION_LABELS[op] ?? op).join("、");
}

/** How the cell editor was opened: by typing (arrows commit) or with F2/double-click (arrows move the caret). */
type EditMode = "enter" | "edit";

/** Render the spreadsheet view of `doc` into `host`. Returns a cleanup function. */
export function renderSpreadsheet(host: HTMLElement, ctx: AppContext, doc: DocumentInfo): () => void {
  let disposed = false;
  let sheets: SheetInfo[] = [];
  let sheetIndex = 0;
  let editable = false;
  let history: EditHistory | null = null;
  let busy = false;
  let generation = 0;
  let selection: SheetSelection = selectCell({ row: 1, col: 1 });
  let extent = { rows: 100, columns: 26 };
  let widths: number[] = [];
  let cells = new Map<string, CellData>();
  const blocks = new Map<number, Promise<void>>();
  let editing: { pos: CellPos; mode: EditMode } | null = null;
  let barEditing = false;
  let dragging = false;
  let renderedRows = { first: 0, last: -1 };
  let frame = 0;

  // --- toolbar & formula bar ---
  const button = (text: string, testid: string, label: string) =>
    h("button", { text, attrs: { type: "button", "aria-label": label, title: label, "data-testid": testid } });
  const undoButton = button("↶ 復原", "sheet-undo", "復原 (Ctrl+Z)");
  const redoButton = button("↷ 重做", "sheet-redo", "重做 (Ctrl+Y)");
  const readOnly = h("span", {
    class: "badge",
    text: "唯讀",
    attrs: { "data-testid": "sheet-readonly", title: "只有 XLSX 可在此編輯；其他格式可先轉換為 XLSX。" },
  });
  readOnly.hidden = true;
  const versionText = h("span", { class: "muted", attrs: { "data-testid": "sheet-version" } });
  const statusText = h("span", { class: "muted", attrs: { "data-testid": "sheet-status", "aria-live": "polite" } });
  const toolbar = h(
    "div",
    { class: "viewer-toolbar", attrs: { role: "toolbar", "aria-label": "試算表工具列" } },
    h("div", { class: "tool-group" }, undoButton, redoButton),
    readOnly,
    statusText,
    versionText,
  );
  const nameBox = h("input", {
    class: "name-box",
    attrs: { type: "text", "aria-label": "名稱方塊（輸入儲存格位址後按 Enter 前往）", spellcheck: "false", "data-testid": "sheet-name-box" },
  });
  const formulaInput = h("input", {
    class: "formula-input",
    attrs: { type: "text", "aria-label": "公式列", spellcheck: "false", "data-testid": "sheet-formula" },
  });
  const formulaBar = h(
    "div",
    { class: "formula-bar" },
    nameBox,
    h("span", { class: "fx", text: "fx", attrs: { "aria-hidden": "true" } }),
    formulaInput,
  );
  const message = h("p", { class: "muted", text: "載入中…", attrs: { "data-testid": "sheet-message" } });

  // --- grid ---
  const colgroup = h("colgroup");
  const headRow = h("tr");
  const body = h("tbody");
  const table = h("table", { class: "sheet-grid", attrs: { role: "grid", "aria-label": "儲存格" } }, colgroup, h("thead", {}, headRow), body);
  const scroller = h(
    "div",
    { class: "sheet-scroll", attrs: { tabindex: "0", "data-testid": "sheet-grid" } },
    table,
  );
  const editor = h("input", { class: "cell-editor", attrs: { type: "text", "aria-label": "編輯儲存格", spellcheck: "false", "data-testid": "sheet-editor" } });
  const tabs = h("div", { class: "sheet-tabs", attrs: { role: "tablist", "aria-label": "工作表", "data-testid": "sheet-tabs" } });

  const root = h(
    "div",
    { class: "spreadsheet", attrs: { "data-testid": "spreadsheet" } },
    toolbar,
    formulaBar,
    message,
    scroller,
    tabs,
  );
  host.append(root);

  // --- helpers ---
  const sheet = (): SheetInfo | undefined => sheets.find((s) => s.index === sheetIndex);
  const cellAt = (pos: CellPos): CellData | undefined => cells.get(cellName(pos));

  function computeLayout(): void {
    const current = sheet();
    extent = current ? gridExtent(current, selection.focus) : { rows: 100, columns: 26 };
    const declared = current?.column_widths ?? {};
    widths = Array.from({ length: extent.columns }, (_, i) => columnPx(declared[columnLetter(i + 1)]));
  }

  function buildHeader(): void {
    colgroup.replaceChildren(
      h("col", { attrs: { style: `width:${ROW_HEAD_PX}px` } }),
      ...widths.map((w) => h("col", { attrs: { style: `width:${w}px` } })),
    );
    headRow.replaceChildren(
      h("th", { class: "corner", attrs: { scope: "col" } }),
      ...widths.map((_, i) =>
        h("th", { text: columnLetter(i + 1), attrs: { scope: "col", "data-col": String(i + 1) } }),
      ),
    );
    table.style.width = `${ROW_HEAD_PX + widths.reduce((a, b) => a + b, 0)}px`;
  }

  function fillCell(td: HTMLTableCellElement, pos: CellPos): void {
    const cell = cellAt(pos);
    td.textContent = displayText(cell);
    td.classList.toggle("num", alignsRight(cell));
    td.classList.toggle("bold", cell?.bold === true);
    td.classList.toggle("italic", cell?.italic === true);
    td.classList.toggle("formula", Boolean(cell?.formula));
    td.classList.toggle("error-value", cell?.type === "error");
    const fill = fillCss(cell?.fill_color);
    td.style.background = fill ?? "";
    if (editing && editing.pos.row === pos.row && editing.pos.col === pos.col) {
      td.textContent = "";
      td.append(editor);
    }
  }

  function viewportHeight(): number {
    return scroller.clientHeight || FALLBACK_VIEWPORT;
  }

  /** Render the rows in (and near) the viewport, with spacer rows for the rest. */
  function renderRows(force = false): void {
    const { first, last } = visibleRows(scroller.scrollTop, viewportHeight(), extent.rows);
    if (!force && first === renderedRows.first && last === renderedRows.last) return;
    renderedRows = { first, last };
    const range = rangeOf(selection);
    const rows: HTMLTableRowElement[] = [];
    const spacer = (height: number) => {
      const tr = h("tr", { class: "spacer", attrs: { "aria-hidden": "true" } });
      tr.style.height = `${height}px`;
      tr.append(h("td", { attrs: { colspan: String(extent.columns + 1) } }));
      return tr;
    };
    if (first > 1) rows.push(spacer((first - 1) * ROW_HEIGHT));
    for (let row = first; row <= last; row++) {
      const tr = h("tr", { attrs: { "data-row": String(row) } });
      tr.append(h("th", { text: String(row), class: "row-head", attrs: { scope: "row" } }));
      for (let col = 1; col <= extent.columns; col++) {
        const td = h("td", { attrs: { "data-row": String(row), "data-col": String(col), role: "gridcell" } });
        fillCell(td, { row, col });
        markCell(td, { row, col }, range);
        tr.append(td);
      }
      rows.push(tr);
    }
    if (last < extent.rows) rows.push(spacer((extent.rows - last) * ROW_HEIGHT));
    const editorFocused = document.activeElement === editor;
    body.replaceChildren(...rows);
    if (editorFocused && editor.isConnected) editor.focus();
    ensureBlocks(first, last);
  }

  function markCell(td: HTMLElement, pos: CellPos, range = rangeOf(selection)): void {
    const on = inRange(range, pos);
    const active = pos.row === selection.focus.row && pos.col === selection.focus.col;
    td.classList.toggle("selected", on);
    td.classList.toggle("active", active);
    td.setAttribute("aria-selected", String(on));
  }

  function cellElement(pos: CellPos): HTMLTableCellElement | null {
    return body.querySelector<HTMLTableCellElement>(`td[data-row="${pos.row}"][data-col="${pos.col}"]`);
  }

  function refreshMarks(): void {
    const range = rangeOf(selection);
    for (const td of body.querySelectorAll<HTMLTableCellElement>("td[data-col]")) {
      markCell(td, { row: Number(td.dataset.row), col: Number(td.dataset.col) }, range);
    }
    for (const th of headRow.querySelectorAll<HTMLElement>("th[data-col]")) {
      const col = Number(th.dataset.col);
      th.classList.toggle("selected", col >= range.left && col <= range.right);
    }
    for (const th of body.querySelectorAll<HTMLElement>("th.row-head")) {
      const row = Number(th.textContent);
      th.classList.toggle("selected", row >= range.top && row <= range.bottom);
    }
  }

  function refreshCells(fromRow: number, toRow: number): void {
    for (const td of body.querySelectorAll<HTMLTableCellElement>("td[data-col]")) {
      const row = Number(td.dataset.row);
      if (row >= fromRow && row <= toRow) fillCell(td, { row, col: Number(td.dataset.col) });
    }
    if (!barEditing && !editing) updateFormulaBar();
  }

  /** Fetch the data blocks covering rows `first`..`last` that are not loaded yet. */
  function ensureBlocks(first: number, last: number): void {
    for (let block = blockOf(first); block <= blockOf(last); block++) {
      if (blocks.has(block)) continue;
      const gen = generation;
      const columns = extent.columns;
      const task = ctx.api.cells(doc.id, sheetIndex, blockRange(block, columns)).then(
        (list) => {
          if (disposed || gen !== generation) return;
          for (const cell of list.cells) cells.set(cell.coordinate, cell);
          const top = block * BLOCK_ROWS + 1;
          refreshCells(top, top + BLOCK_ROWS - 1);
          root.dataset.loaded = String(Number(root.dataset.loaded ?? "0") + 1);
        },
        (error: unknown) => {
          if (disposed || gen !== generation) return;
          blocks.delete(block);
          message.hidden = false;
          message.textContent = `無法載入儲存格：${describeError(error)}`;
          message.classList.add("error");
        },
      );
      blocks.set(block, task);
    }
  }

  function updateFormulaBar(): void {
    const range = rangeOf(selection);
    nameBox.value = rangeName(range);
    formulaInput.value = editing ? editor.value : editText(cellAt(selection.focus));
  }

  function updateControls(): void {
    undoButton.disabled = busy || !editable || !history?.can_undo;
    redoButton.disabled = busy || !editable || !history?.can_redo;
    const undoStep = history?.undo[history.undo.length - 1];
    const redoStep = history?.redo[history.redo.length - 1];
    undoButton.title = undoStep ? `復原：${describeOperations(undoStep.operations)}` : "沒有可復原的步驟";
    redoButton.title = redoStep ? `重做：${describeOperations(redoStep.operations)}` : "沒有可重做的步驟";
    readOnly.hidden = editable || sheets.length === 0;
    formulaInput.readOnly = !editable || busy;
    versionText.textContent = editable && history ? `版本 ${history.version}` : "";
    const range = rangeOf(selection);
    const current = sheet();
    statusText.textContent = current
      ? `${current.name}｜已使用 ${current.dimensions ?? "（空白）"}${range.top !== range.bottom || range.left !== range.right ? `｜選取 ${rangeName(range)}` : ""}`
      : "";
    root.dataset.sheet = String(sheetIndex);
    root.dataset.active = cellName(selection.focus);
    root.dataset.selection = rangeName(range);
    root.dataset.version = String(history?.version ?? 0);
    root.dataset.editable = String(editable);
    root.setAttribute("aria-busy", String(busy));
    for (const tab of tabs.querySelectorAll<HTMLElement>("[data-sheet]")) {
      const on = Number(tab.dataset.sheet) === sheetIndex;
      tab.classList.toggle("active", on);
      tab.setAttribute("aria-selected", String(on));
    }
  }

  function buildTabs(): void {
    tabs.replaceChildren(
      ...visibleSheets(sheets).map((s) =>
        h("button", {
          text: s.name,
          attrs: {
            type: "button",
            role: "tab",
            "data-sheet": String(s.index),
            "data-testid": `sheet-tab-${s.index}`,
            title: s.dimensions ? `${s.name}（${s.dimensions}）` : `${s.name}（空白）`,
          },
          on: { click: () => switchSheet(s.index) },
        }),
      ),
    );
  }

  /** Rebuild the grid for the current sheet (layout, header, rows) and drop cached cells. */
  function rebuild(): void {
    generation += 1;
    cells = new Map();
    blocks.clear();
    computeLayout();
    buildHeader();
    renderRows(true);
    refreshMarks();
    updateFormulaBar();
    updateControls();
  }

  /** Scroll so that `pos` is inside the viewport. */
  function scrollToCell(pos: CellPos): void {
    const head = headRow.offsetHeight || ROW_HEIGHT;
    const top = (pos.row - 1) * ROW_HEIGHT;
    const height = viewportHeight() - head;
    if (top < scroller.scrollTop) scroller.scrollTop = top;
    else if (top + ROW_HEIGHT > scroller.scrollTop + height) scroller.scrollTop = top + ROW_HEIGHT - height;
    const left = widths.slice(0, pos.col - 1).reduce((a, b) => a + b, 0);
    const width = widths[pos.col - 1] ?? 0;
    const visible = (scroller.clientWidth || 800) - ROW_HEAD_PX;
    if (left < scroller.scrollLeft) scroller.scrollLeft = left;
    else if (left + width > scroller.scrollLeft + visible) scroller.scrollLeft = left + width - visible;
  }

  function setSelection(next: SheetSelection, scroll = true): void {
    selection = next;
    let layoutChanged = false;
    const current = sheet();
    if (current) {
      const grown = gridExtent(current, selection.focus);
      if (grown.rows !== extent.rows || grown.columns !== extent.columns) {
        layoutChanged = true;
        const keep = cells;
        const kept = new Map(blocks);
        const columnsChanged = grown.columns !== extent.columns;
        computeLayout();
        buildHeader();
        if (!columnsChanged) {
          cells = keep;
          for (const [k, v] of kept) blocks.set(k, v);
        } else {
          generation += 1;
          cells = new Map();
          blocks.clear();
        }
      }
    }
    if (scroll) scrollToCell(selection.focus);
    renderRows(layoutChanged);
    refreshMarks();
    updateFormulaBar();
    updateControls();
  }

  // --- server round trips ---
  async function reloadMeta(): Promise<void> {
    const list = await ctx.api.sheets(doc.id);
    if (disposed) return;
    sheets = list.sheets;
    editable = list.editable;
    if (!sheets.some((s) => s.index === sheetIndex)) sheetIndex = visibleSheets(sheets)[0]?.index ?? 0;
    if (editable) {
      history = await ctx.api.history(doc.id);
    }
  }

  async function run(action: () => Promise<unknown>, after?: SheetSelection): Promise<void> {
    if (busy || disposed) return;
    busy = true;
    updateControls();
    try {
      await action();
      if (disposed) return;
      if (after) selection = after;
      await reloadMeta();
      if (disposed) return;
      buildTabs();
      rebuild();
      scrollToCell(selection.focus);
    } catch (error) {
      if (disposed) return;
      ctx.notify(`操作失敗：${describeError(error)}`, "error");
      try {
        await reloadMeta();
        if (!disposed) rebuild();
      } catch {
        // keep the current grid; the notice already reports the failure
      }
    } finally {
      busy = false;
      if (!disposed) updateControls();
    }
  }

  function edit(operation: EditOperation | null, after?: SheetSelection): void {
    if (!operation) {
      if (after) setSelection(after);
      return;
    }
    if (after) setSelection(after);
    void run(() => ctx.api.edit(doc.id, [operation]));
  }

  function undo(): void {
    if (editable && history?.can_undo) void run(() => ctx.api.undo(doc.id));
  }

  function redo(): void {
    if (editable && history?.can_redo) void run(() => ctx.api.redo(doc.id));
  }

  function switchSheet(index: number): void {
    if (index === sheetIndex || busy) return;
    cancelEdit();
    sheetIndex = index;
    selection = selectCell({ row: 1, col: 1 });
    scroller.scrollTop = 0;
    scroller.scrollLeft = 0;
    rebuild();
  }

  // --- editing ---
  function startEdit(mode: EditMode, initial?: string): void {
    if (!editable || busy) return;
    const pos = { ...selection.focus };
    editing = { pos, mode };
    editor.value = initial ?? editText(cellAt(pos));
    scrollToCell(pos);
    renderRows(true);
    const td = cellElement(pos);
    if (td && !editor.isConnected) {
      td.textContent = "";
      td.append(editor);
    }
    editor.focus();
    const end = editor.value.length;
    editor.setSelectionRange(end, end);
    formulaInput.value = editor.value;
    root.dataset.editing = cellName(pos);
  }

  function cancelEdit(): void {
    if (!editing) return;
    const pos = editing.pos;
    editing = null;
    editor.remove();
    delete root.dataset.editing;
    const td = cellElement(pos);
    if (td) fillCell(td, pos);
    updateFormulaBar();
  }

  /** Write `text` into `pos`, then move the selection by `(dRow, dCol)`. */
  function commit(pos: CellPos, text: string, dRow: number, dCol: number): void {
    const operation = writeOperation(sheetIndex, pos, text, cellAt(pos));
    const next = moveSelection(selectCell(pos), dRow, dCol, false, MAX_ROW, MAX_GRID_COLUMNS);
    if (operation) {
      // Show the typed text until the grid is re-read.
      cells.set(cellName(pos), {
        coordinate: cellName(pos),
        row: pos.row,
        column: pos.col,
        value: text,
        type: "string",
        formula: null,
      });
    }
    edit(operation, next);
    scroller.focus({ preventScroll: true });
  }

  function finishEdit(dRow: number, dCol: number): void {
    if (!editing) return;
    const pos = editing.pos;
    const text = editor.value;
    editing = null;
    editor.remove();
    delete root.dataset.editing;
    commit(pos, text, dRow, dCol);
  }

  function clearSelection(): void {
    if (!editable || busy) return;
    edit(clearOperation(sheetIndex, rangeOf(selection), cells));
  }

  editor.addEventListener("input", () => {
    formulaInput.value = editor.value;
  });

  editor.addEventListener("keydown", (event) => {
    const key = event as KeyboardEvent;
    if (key.isComposing) return;
    const mode = editing?.mode;
    let handled = true;
    if (key.key === "Enter") finishEdit(key.shiftKey ? -1 : 1, 0);
    else if (key.key === "Tab") finishEdit(0, key.shiftKey ? -1 : 1);
    else if (key.key === "Escape") {
      cancelEdit();
      scroller.focus({ preventScroll: true });
    } else if (mode === "enter" && key.key === "ArrowDown") finishEdit(1, 0);
    else if (mode === "enter" && key.key === "ArrowUp") finishEdit(-1, 0);
    else if (mode === "enter" && key.key === "ArrowLeft") finishEdit(0, -1);
    else if (mode === "enter" && key.key === "ArrowRight") finishEdit(0, 1);
    else handled = false;
    if (handled) event.preventDefault();
    event.stopPropagation();
  });

  editor.addEventListener("blur", () => {
    // Clicking elsewhere (not re-rendering) commits the edit without moving.
    setTimeout(() => {
      if (editing && document.activeElement !== editor && document.activeElement !== formulaInput) finishEdit(0, 0);
    }, 0);
  });

  formulaInput.addEventListener("focus", () => {
    if (!editable || busy) return;
    if (!editing) barEditing = true;
  });

  formulaInput.addEventListener("input", () => {
    if (editing) editor.value = formulaInput.value;
  });

  formulaInput.addEventListener("keydown", (event) => {
    const key = event as KeyboardEvent;
    if (key.isComposing || !editable) return;
    let handled = true;
    if (key.key === "Enter" || key.key === "Tab") {
      const pos = editing ? editing.pos : { ...selection.focus };
      const text = formulaInput.value;
      if (editing) {
        editing = null;
        editor.remove();
        delete root.dataset.editing;
      }
      barEditing = false;
      const down = key.key === "Enter" ? (key.shiftKey ? -1 : 1) : 0;
      const right = key.key === "Tab" ? (key.shiftKey ? -1 : 1) : 0;
      commit(pos, text, down, right);
    } else if (key.key === "Escape") {
      barEditing = false;
      cancelEdit();
      updateFormulaBar();
      scroller.focus({ preventScroll: true });
    } else handled = false;
    if (handled) event.preventDefault();
  });

  formulaInput.addEventListener("blur", () => {
    barEditing = false;
    if (!editing) updateFormulaBar();
  });

  nameBox.addEventListener("keydown", (event) => {
    const key = event as KeyboardEvent;
    if (key.key === "Enter") {
      event.preventDefault();
      const range = parseRange(nameBox.value.trim());
      if (!range || range.right > MAX_GRID_COLUMNS) {
        ctx.notify(`無效的儲存格位址：${nameBox.value}`, "error");
        updateFormulaBar();
        return;
      }
      setSelection({ anchor: { row: range.top, col: range.left }, focus: { row: range.bottom, col: range.right } });
      scroller.focus({ preventScroll: true });
    } else if (key.key === "Escape") {
      updateFormulaBar();
      scroller.focus({ preventScroll: true });
    }
  });

  // --- grid interaction ---
  function posFromEvent(event: Event): CellPos | null {
    const target = (event.target as HTMLElement | null)?.closest?.("td[data-col]") as HTMLElement | null;
    if (!target) return null;
    return { row: Number(target.dataset.row), col: Number(target.dataset.col) };
  }

  scroller.addEventListener("mousedown", (event) => {
    const mouse = event as MouseEvent;
    if (mouse.button !== 0) return;
    if ((event.target as HTMLElement).closest(".cell-editor")) return;
    const pos = posFromEvent(event);
    if (!pos) return;
    if (editing) finishEdit(0, 0);
    event.preventDefault();
    scroller.focus({ preventScroll: true });
    setSelection(mouse.shiftKey ? { anchor: selection.anchor, focus: pos } : selectCell(pos), false);
    dragging = true;
  });

  scroller.addEventListener("mouseover", (event) => {
    if (!dragging) return;
    const pos = posFromEvent(event);
    if (pos && (pos.row !== selection.focus.row || pos.col !== selection.focus.col)) {
      setSelection({ anchor: selection.anchor, focus: pos }, false);
    }
  });

  const stopDrag = () => {
    dragging = false;
  };
  window.addEventListener("mouseup", stopDrag);

  scroller.addEventListener("dblclick", (event) => {
    const pos = posFromEvent(event);
    if (!pos) return;
    setSelection(selectCell(pos), false);
    startEdit("edit");
  });

  scroller.addEventListener("scroll", () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (!disposed) {
        renderRows();
        refreshMarks();
      }
    });
  });

  scroller.addEventListener("keydown", (event) => {
    const key = event as KeyboardEvent;
    if (event.target !== scroller) return;
    if (key.isComposing || key.key === "Process" || key.keyCode === 229) {
      // An IME starts composing: open the editor so the composed text lands in it.
      startEdit("enter", "");
      return;
    }
    const mod = key.ctrlKey || key.metaKey;
    const page = Math.max(1, Math.floor(viewportHeight() / ROW_HEIGHT) - 1);
    const move = (dRow: number, dCol: number, extend = key.shiftKey) =>
      setSelection(moveSelection(selection, dRow, dCol, extend, MAX_ROW, MAX_GRID_COLUMNS));
    let handled = true;
    if (mod && !key.shiftKey && key.key.toLowerCase() === "z") undo();
    else if (mod && (key.key.toLowerCase() === "y" || (key.shiftKey && key.key.toLowerCase() === "z"))) redo();
    else if (mod && key.key === "Home") setSelection(selectCell({ row: 1, col: 1 }));
    else if (key.key === "ArrowUp") move(-1, 0);
    else if (key.key === "ArrowDown") move(1, 0);
    else if (key.key === "ArrowLeft") move(0, -1);
    else if (key.key === "ArrowRight") move(0, 1);
    else if (key.key === "PageUp") move(-page, 0);
    else if (key.key === "PageDown") move(page, 0);
    else if (key.key === "Home") setSelection({ anchor: key.shiftKey ? selection.anchor : { row: selection.focus.row, col: 1 }, focus: { row: selection.focus.row, col: 1 } });
    else if (key.key === "Tab") move(0, key.shiftKey ? -1 : 1, false);
    else if (key.key === "Enter") move(key.shiftKey ? -1 : 1, 0, false);
    else if (key.key === "F2") startEdit("edit");
    else if (key.key === "Delete" || key.key === "Backspace") clearSelection();
    else if (key.key === "Escape") setSelection(selectCell(selection.focus), false);
    else if (!mod && !key.altKey && key.key.length === 1 && editable) startEdit("enter", key.key);
    else handled = false;
    if (handled) event.preventDefault();
  });

  undoButton.addEventListener("click", undo);
  redoButton.addEventListener("click", redo);

  // --- start ---
  updateControls();
  reloadMeta().then(
    () => {
      if (disposed) return;
      if (sheets.length === 0) {
        message.textContent = "此試算表沒有工作表。";
        return;
      }
      message.hidden = true;
      buildTabs();
      rebuild();
    },
    (error: unknown) => {
      if (disposed) return;
      message.textContent = `無法載入試算表：${describeError(error)}`;
      message.classList.add("error");
    },
  );

  return () => {
    disposed = true;
    generation += 1;
    if (frame) cancelAnimationFrame(frame);
    window.removeEventListener("mouseup", stopDrag);
  };
}
