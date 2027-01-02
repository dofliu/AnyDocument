/**
 * Spreadsheet view (T113): a virtualised cell grid with column/row headers, sheet
 * tabs (add, rename, copy, move, delete), a name box and formula bar, cell editing,
 * a formatting toolbar, column and row resizing, merged cells, frozen panes,
 * inserting/deleting/hiding rows and columns (context menu), copying (with or
 * without formatting) and moving cells, and undo/redo.
 *
 * Cells come from `GET /docs/{id}/cells` in blocks of rows; sheets from
 * `GET /docs/{id}/sheets`. Editing (XLSX only) sends operations such as `set_cell`,
 * `set_font` or `add_sheet` through `POST /docs/{id}/edit`, after which the visible cells, the sheet list and
 * the version history are re-read. Other spreadsheet formats (XLS, ODS, CSV, TSV)
 * are shown read-only.
 */

import type { CellData, DocumentInfo, EditHistory, EditOperation, SheetInfo } from "../api";
import type { AppContext } from "../context";
import { h } from "../dom";
import {
  CLIP_TYPE,
  clipBlock,
  copiedCells,
  forgetClip,
  makeClip,
  MAX_CLIP_CELLS,
  moveOperation,
  moveProblem,
  movedRange,
  overwritesFormats,
  pasteOperations,
  pasteProblem,
  pasteRange,
  rememberClip,
  samePlaces,
  textBlock,
  type Clip,
  type CutCells,
} from "../spreadsheet-clipboard";
import {
  alignmentOf,
  alignsRight,
  anchorCell,
  blockOf,
  blockRange,
  BLOCK_ROWS,
  cellName,
  clearOperation,
  columnLetter,
  columnWidthOperations,
  copySheetName,
  displayText,
  editText,
  fillCss,
  formatOperation,
  freezeCell,
  frozenCounts,
  gridAxes,
  gridExtent,
  hiddenOperation,
  inRange,
  MAX_COLUMN_PX,
  MAX_GRID_COLUMNS,
  MAX_HIDE_ROWS,
  MAX_ROW,
  MAX_ROW_PX,
  mergeAt,
  mergedRanges,
  mergeLayout,
  mergeLosesValues,
  mergeOperation,
  MIN_COLUMN_PX,
  MIN_ROW_PX,
  movedSheetIndex,
  moveOverMerges,
  newSheetName,
  NUMBER_FORMATS,
  parseSelection,
  rangeName,
  rangeSize,
  ROW_HEIGHT,
  rowHeightOperations,
  selectCell,
  selectedRange,
  selectSpan,
  sheetNameError,
  structureOperations,
  visibleRows,
  visibleSheets,
  writeOperation,
  type Alignment,
  type CellPos,
  type CellRange,
  type FormatChange,
  type MergeSpan,
  type SheetSelection,
} from "../spreadsheet-model";
import { describeError } from "./home";

/** Width (CSS px) of the row-number column. */
const ROW_HEAD_PX = 52;
/** Height (CSS px) of the column-letter row. */
const COLUMN_HEAD_PX = ROW_HEIGHT;
/** Viewport height assumed when the layout reports none (e.g. before attachment). */
const FALLBACK_VIEWPORT = 480;
const FALLBACK_VIEWPORT_WIDTH = 800;
/** Space (CSS px) that must stay scrollable beside frozen panes, else they are not held in place. */
const MIN_SCROLL_HEIGHT = 2 * ROW_HEIGHT;
const MIN_SCROLL_WIDTH = 100;

/** Readable names of the edit operations this view sends (undo/redo tooltips). */
const OPERATION_LABELS: Readonly<Record<string, string>> = {
  set_cell: "編輯儲存格",
  set_range: "寫入範圍",
  move_range: "移動儲存格",
  copy_formats: "貼上格式",
  clear_range: "清除內容",
  add_sheet: "新增工作表",
  rename_sheet: "重新命名工作表",
  copy_sheet: "複製工作表",
  move_sheet: "移動工作表",
  delete_sheet: "刪除工作表",
  set_font: "字型樣式",
  set_fill: "填滿色彩",
  set_alignment: "對齊",
  set_number_format: "數值格式",
  set_column_width: "調整欄寬",
  set_row_height: "調整列高",
  set_hidden: "隱藏/取消隱藏",
  freeze_panes: "凍結窗格",
  insert_rows: "插入列",
  delete_rows: "刪除列",
  insert_cols: "插入欄",
  delete_cols: "刪除欄",
  merge_cells: "合併儲存格",
  unmerge_cells: "取消合併",
};

function describeOperations(operations: readonly string[]): string {
  return [...new Set(operations)].map((op) => OPERATION_LABELS[op] ?? op).join("、");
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
  let axes = gridAxes(undefined);
  /** Leading rows/columns held in place while scrolling. */
  let frozen = { rows: 0, columns: 0 };
  /** The visible columns: frozen ones and the others. */
  let columnPanes: number[][] = [[], []];
  /** Merged ranges drawn by a cell; only the first piece of a cut merge holds the editor. */
  const spans = new WeakMap<HTMLElement, { span: MergeSpan; primary: boolean }>();
  /** Select the first visible cell with the next layout (another sheet is shown). */
  let atHome = true;
  let merges: CellRange[] = [];
  let cells = new Map<string, CellData>();
  const blocks = new Map<number, Promise<void>>();
  /** Blocks whose cells have arrived. */
  let loaded = new Set<number>();
  /** Cells read for a copy that the browser did not let us finish; the next Ctrl+C takes them. */
  let prepared: { generation: number; clip: Clip } | null = null;
  /** Cells that the next paste moves here; any other change of the document cancels it. */
  let cut: (CutCells & { clip: string }) | null = null;
  /** Ctrl+Shift+V was pressed: the paste event that follows is for values only. */
  let valuesOnly = false;
  let editing: { pos: CellPos; mode: EditMode } | null = null;
  let barEditing = false;
  let dragging: "cells" | "rows" | "cols" | null = null;
  let resizing: { axis: "rows" | "columns"; index: number; start: number; startPx: number; px: number } | null = null;
  let menu: HTMLElement | null = null;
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

  // --- formatting toolbar ---
  const boldButton = button("B", "sheet-bold", "粗體 (Ctrl+B)");
  boldButton.classList.add("bold");
  const italicButton = button("I", "sheet-italic", "斜體 (Ctrl+I)");
  italicButton.classList.add("italic");
  const fillButton = button("填滿", "sheet-fill", "以所選色彩填滿");
  const fillColor = h("input", { attrs: { type: "color", value: "#ffff00", "aria-label": "填滿色彩", "data-testid": "sheet-fill-color" } });
  const noFillButton = button("無填滿", "sheet-fill-none", "移除填滿色彩");
  const alignButtons: Record<Alignment, HTMLButtonElement> = {
    left: button("靠左", "sheet-align-left", "靠左對齊"),
    center: button("置中", "sheet-align-center", "置中對齊"),
    right: button("靠右", "sheet-align-right", "靠右對齊"),
  };
  const formatSelect = h(
    "select",
    { attrs: { "aria-label": "數值格式", title: "數值格式", "data-testid": "sheet-number-format" } },
    ...NUMBER_FORMATS.map(({ code, label }) => h("option", { text: label, attrs: { value: code } })),
  );
  const mergeButton = button("合併", "sheet-merge", "合併儲存格");
  const freezeButton = button("凍結 ▾", "sheet-freeze", "凍結窗格");
  freezeButton.setAttribute("aria-haspopup", "menu");
  const customFormat = h("option", { attrs: { value: "" } });
  const formatBar = h(
    "div",
    { class: "viewer-toolbar", attrs: { role: "toolbar", "aria-label": "格式工具列", "data-testid": "sheet-format-bar" } },
    h("div", { class: "tool-group" }, boldButton, italicButton),
    h("div", { class: "tool-group" }, fillButton, fillColor, noFillButton),
    h("div", { class: "tool-group" }, ...Object.values(alignButtons)),
    h("div", { class: "tool-group" }, mergeButton, freezeButton),
    h("div", { class: "tool-group" }, formatSelect),
  );
  formatBar.hidden = true;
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
  const addSheetButton = button("＋", "sheet-add", "新增工作表");
  const sheetMenuButton = button("⋯", "sheet-menu-button", "工作表選單");
  sheetMenuButton.setAttribute("aria-haspopup", "menu");
  const sheetTools = h("div", { class: "tool-group" }, addSheetButton, sheetMenuButton);
  sheetTools.hidden = true;

  const root = h(
    "div",
    { class: "spreadsheet", attrs: { "data-testid": "spreadsheet" } },
    toolbar,
    formatBar,
    formulaBar,
    message,
    scroller,
    h("div", { class: "sheet-tabbar" }, tabs, sheetTools),
  );
  host.append(root);

  // --- helpers ---
  const sheet = (): SheetInfo | undefined => sheets.find((s) => s.index === sheetIndex);
  const cellAt = (pos: CellPos): CellData | undefined => cells.get(cellName(pos));

  /** The selected range; merged cells are always covered whole. */
  const selected = (): CellRange => selectedRange(selection, merges);
  /** The active cell: the one holding the value when the cursor is on merged cells. */
  const active = (): CellPos => anchorCell(merges, selection.focus);

  function computeLayout(): void {
    const current = sheet();
    merges = mergedRanges(current);
    extent = current ? gridExtent(current, selection.focus) : { rows: 100, columns: 26 };
    axes = gridAxes(current);
    frozen = heldPanes();
    columnPanes = [axes.columns.visible(1, frozen.columns), axes.columns.visible(frozen.columns + 1, extent.columns)];
  }

  /** The frozen rows/columns that fit the viewport; larger panes would leave nothing to scroll. */
  function heldPanes(): { rows: number; columns: number } {
    const wanted = frozenCounts(sheet());
    const width = scroller.clientWidth || FALLBACK_VIEWPORT_WIDTH;
    const rowsFit = COLUMN_HEAD_PX + axes.rows.offset(wanted.rows + 1) + MIN_SCROLL_HEIGHT <= viewportHeight();
    const columnsFit = ROW_HEAD_PX + axes.columns.offset(wanted.columns + 1) + MIN_SCROLL_WIDTH <= width;
    return {
      rows: rowsFit && wanted.rows < extent.rows ? wanted.rows : 0,
      columns: columnsFit && wanted.columns < extent.columns ? wanted.columns : 0,
    };
  }

  function tableWidth(): string {
    return `${ROW_HEAD_PX + axes.columns.offset(extent.columns + 1)}px`;
  }

  /** Mark a header next to hidden rows/columns. */
  function markHidden(th: HTMLElement, axis: "rows" | "columns", index: number): void {
    const line = axes[axis];
    const after = index < line.count && line.isHidden(index + 1);
    const before = index === line.first() && index > 1;
    th.classList.toggle("before-hidden", after);
    th.classList.toggle("after-hidden", before);
    if (after || before) th.title = axis === "rows" ? "旁邊有隱藏的列" : "旁邊有隱藏的欄";
  }

  /** Hold a cell of a frozen column in place. */
  function holdColumn(cell: HTMLElement, col: number, right = col): void {
    if (col > frozen.columns) return;
    cell.classList.add("frozen-col");
    cell.style.left = `${ROW_HEAD_PX + axes.columns.offset(col)}px`;
    if (right === columnPanes[0]!.at(-1)) cell.classList.add("frozen-right");
  }

  function buildHeader(): void {
    const columns = columnPanes.flat();
    colgroup.replaceChildren(
      h("col", { attrs: { style: `width:${ROW_HEAD_PX}px` } }),
      ...columns.map((col) => h("col", { attrs: { "data-col": String(col), style: `width:${axes.columns.size(col)}px` } })),
    );
    headRow.style.height = `${COLUMN_HEAD_PX}px`;
    headRow.replaceChildren(
      h("th", { class: "corner", attrs: { scope: "col", title: "選取使用範圍 (Ctrl+A)" } }),
      ...columns.map((col) => {
        const th = h(
          "th",
          { text: columnLetter(col), attrs: { scope: "col", "data-col": String(col) } },
          editable && h("span", { class: "col-resize", attrs: { "data-resize": String(col), "aria-hidden": "true" } }),
        );
        holdColumn(th, col);
        markHidden(th, "columns", col);
        return th;
      }),
    );
    table.style.width = tableWidth();
  }

  function fillCell(td: HTMLTableCellElement, pos: CellPos): void {
    const cell = cellAt(pos);
    const drawn = spans.get(td);
    const editingHere = editing !== null && editing.pos.row === pos.row && editing.pos.col === pos.col && drawn?.primary !== false;
    // Re-attaching an open editor would drop its focus and commit half-typed text.
    if (editingHere) {
      if (!td.contains(editor)) td.replaceChildren(editor);
    } else if (drawn?.span.piece) td.replaceChildren(mergeText(drawn.span, displayText(cell)));
    else td.textContent = displayText(cell);
    td.classList.toggle("num", alignsRight(cell));
    td.classList.toggle("bold", cell?.bold === true);
    td.classList.toggle("italic", cell?.italic === true);
    td.classList.toggle("formula", Boolean(cell?.formula));
    td.classList.toggle("error-value", cell?.type === "error");
    const fill = fillCss(cell?.fill_color);
    td.style.background = fill ?? "";
    td.style.textAlign = alignmentOf(cell) ?? "";
  }

  /** The text of a merge cut by frozen panes, laid out over the whole merge; each piece shows its part. */
  function mergeText({ anchor, piece }: MergeSpan, text: string): HTMLElement {
    const merge = mergeAt(merges, anchor)!;
    const { rows, columns } = axes;
    const el = h("div", { class: "merge-text", text });
    const box = {
      left: columns.offset(merge.left) - columns.offset(piece!.col),
      top: rows.offset(merge.top) - rows.offset(piece!.row),
      width: columns.offset(merge.right + 1) - columns.offset(merge.left) - 1,
      height: rows.offset(merge.bottom + 1) - rows.offset(merge.top) - 1,
    };
    for (const [name, px] of Object.entries(box)) el.style.setProperty(name, `${px}px`);
    el.style.lineHeight = `${box.height}px`;
    return el;
  }

  function viewportHeight(): number {
    return scroller.clientHeight || FALLBACK_VIEWPORT;
  }

  /** Set the height of a table row; low rows also need a lower line. */
  function setRowPx(tr: HTMLElement, px: number): void {
    tr.style.height = `${px}px`;
    tr.style.setProperty("--row-px", `${px}px`);
  }

  /** Render the frozen rows and those in (and near) the viewport, with spacer rows for the rest. */
  function renderRows(force = false): void {
    const { first, last } = visibleRows(axes.rows, scroller.scrollTop, viewportHeight() - COLUMN_HEAD_PX, extent.rows, frozen.rows);
    if (!force && first === renderedRows.first && last === renderedRows.last) return;
    renderedRows = { first, last };
    const range = selected();
    const cursor = active();
    const rowPanes = [axes.rows.visible(1, frozen.rows), axes.rows.visible(first, last)];
    const layout = mergeLayout(merges, rowPanes, columnPanes);
    const columns = columnPanes.flat();
    const drawn = new Set<string>();
    const rows: HTMLTableRowElement[] = [];
    const addSpacer = (height: number) => {
      if (height <= 0) return;
      const tr = h("tr", { class: "spacer", attrs: { "aria-hidden": "true" } });
      tr.style.height = `${height}px`;
      tr.append(h("td", { attrs: { colspan: String(columns.length + 1) } }));
      rows.push(tr);
    };
    const addRow = (row: number) => {
      const held = row <= frozen.rows;
      const tr = h("tr", { attrs: { "data-row": String(row) } });
      setRowPx(tr, axes.rows.size(row));
      const hold = (cell: HTMLElement, bottom = row) => {
        if (!held) return;
        cell.classList.add("frozen-row");
        cell.style.top = `${COLUMN_HEAD_PX + axes.rows.offset(row)}px`;
        if (bottom === rowPanes[0]!.at(-1)) cell.classList.add("frozen-bottom");
      };
      const th = h(
        "th",
        { text: String(row), class: "row-head", attrs: { scope: "row" } },
        editable && h("span", { class: "row-resize", attrs: { "data-resize-row": String(row), "aria-hidden": "true" } }),
      );
      hold(th);
      markHidden(th, "rows", row);
      tr.append(th);
      columns.forEach((col, at) => {
        const span = layout.get(cellName({ row, col }));
        if (span === null) return;
        const pos = span?.anchor ?? { row, col };
        const td = h("td", { attrs: { "data-row": String(pos.row), "data-col": String(pos.col), role: "gridcell" } });
        let [bottom, right] = [row, col];
        if (span) {
          td.classList.add("merged");
          td.rowSpan = span.rowSpan;
          td.colSpan = span.colSpan;
          const name = cellName(pos);
          spans.set(td, { span, primary: !drawn.has(name) });
          drawn.add(name);
          right = columns[at + span.colSpan - 1]!;
          const pane = rowPanes[held ? 0 : 1]!;
          bottom = pane[pane.indexOf(row) + span.rowSpan - 1]!;
          // The value of a tall merge may belong to a row that is not rendered.
          if (pos.row !== row) ensureBlocks([pos.row]);
        }
        hold(td, bottom);
        holdColumn(td, col, right);
        fillCell(td, pos);
        markCell(td, pos, range, cursor);
        tr.append(td);
      });
      rows.push(tr);
    };
    const { rows: axis } = axes;
    rowPanes[0]!.forEach(addRow);
    addSpacer(axis.offset(first) - axis.offset(frozen.rows + 1));
    rowPanes[1]!.forEach(addRow);
    addSpacer(axis.offset(extent.rows + 1) - axis.offset(last + 1));
    const editorFocused = document.activeElement === editor;
    body.replaceChildren(...rows);
    if (editorFocused && editor.isConnected) editor.focus();
    ensureBlocks(rowPanes.flat());
  }

  function markCell(td: HTMLElement, pos: CellPos, range: CellRange, cursor: CellPos): void {
    const on = inRange(range, pos);
    td.classList.toggle("selected", on);
    td.classList.toggle("active", pos.row === cursor.row && pos.col === cursor.col);
    td.classList.toggle("cut", cut !== null && cut.sheet === sheetIndex && inRange(cut.range, pos));
    td.setAttribute("aria-selected", String(on));
  }

  function cellElement(pos: CellPos): HTMLTableCellElement | null {
    return body.querySelector<HTMLTableCellElement>(`td[data-row="${pos.row}"][data-col="${pos.col}"]`);
  }

  function refreshMarks(): void {
    const range = selected();
    const cursor = active();
    for (const td of body.querySelectorAll<HTMLTableCellElement>("td[data-col]")) {
      markCell(td, { row: Number(td.dataset.row), col: Number(td.dataset.col) }, range, cursor);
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

  /** Fetch the data blocks covering `rows` that are not loaded yet. */
  function ensureBlocks(rows: readonly number[]): void {
    for (const block of new Set(rows.map(blockOf))) {
      if (blocks.has(block)) continue;
      const gen = generation;
      const columns = extent.columns;
      const task = ctx.api.cells(doc.id, sheetIndex, blockRange(block, columns)).then(
        (list) => {
          if (disposed || gen !== generation) return;
          for (const cell of list.cells) cells.set(cell.coordinate, cell);
          loaded.add(block);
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
    const range = selected();
    const cursor = active();
    const merge = merges.find((m) => m.top === cursor.row && m.left === cursor.col);
    // One merged cell is named by its top-left cell, like any other single cell.
    nameBox.value = merge && rangeName(merge) === rangeName(range) ? cellName(cursor) : rangeName(range);
    formulaInput.value = editing ? editor.value : editText(cellAt(active()));
    updateFormatState();
  }

  /** Show the active cell's formatting in the toolbar. */
  function updateFormatState(): void {
    const cell = cellAt(active());
    boldButton.setAttribute("aria-pressed", String(cell?.bold === true));
    italicButton.setAttribute("aria-pressed", String(cell?.italic === true));
    const align = alignmentOf(cell);
    for (const [name, el] of Object.entries(alignButtons)) el.setAttribute("aria-pressed", String(name === align));
    updateMergeButton();
    const code = cell?.number_format ?? "General";
    if (NUMBER_FORMATS.some((f) => f.code === code)) {
      customFormat.remove();
      formatSelect.value = code;
    } else {
      customFormat.value = code;
      customFormat.textContent = `其他 (${code})`;
      formatSelect.append(customFormat);
      formatSelect.value = code;
    }
  }

  /** The merge button splits when the selection touches merged cells, else merges. */
  function updateMergeButton(): void {
    const operation = mergeOperation(sheetIndex, selection, merges);
    const splits = operation?.op === "unmerge_cells";
    mergeButton.disabled = busy || !operation;
    mergeButton.setAttribute("aria-pressed", String(splits));
    mergeButton.title = splits ? "取消合併儲存格" : "合併儲存格";
    mergeButton.setAttribute("aria-label", mergeButton.title);
  }

  function updateControls(): void {
    undoButton.disabled = busy || !editable || !history?.can_undo;
    redoButton.disabled = busy || !editable || !history?.can_redo;
    const undoStep = history?.undo[history.undo.length - 1];
    const redoStep = history?.redo[history.redo.length - 1];
    undoButton.title = undoStep ? `復原：${describeOperations(undoStep.operations)}` : "沒有可復原的步驟";
    redoButton.title = redoStep ? `重做：${describeOperations(redoStep.operations)}` : "沒有可重做的步驟";
    readOnly.hidden = editable || sheets.length === 0;
    formatBar.hidden = !editable;
    sheetTools.hidden = !editable;
    for (const el of formatBar.querySelectorAll<HTMLButtonElement | HTMLInputElement | HTMLSelectElement>("button, input, select")) {
      el.disabled = busy;
    }
    updateMergeButton();
    addSheetButton.disabled = busy;
    sheetMenuButton.disabled = busy;
    formulaInput.readOnly = !editable || busy;
    versionText.textContent = editable && history ? `版本 ${history.version}` : "";
    const range = selected();
    const current = sheet();
    const parts = current ? [current.name, `已使用 ${current.dimensions ?? "（空白）"}`] : [];
    if (range.top !== range.bottom || range.left !== range.right) parts.push(`選取 ${rangeName(range)}`);
    const wanted = frozenCounts(current);
    if (wanted.rows || wanted.columns) {
      const held = wanted.rows === frozen.rows && wanted.columns === frozen.columns;
      parts.push(`${paneText(wanted.rows, wanted.columns)}${held ? "" : "（超出畫面，未全部固定）"}`);
    }
    if (cut) parts.push(`已剪下 ${rangeName(cut.range)}（貼上時移動，Esc 取消）`);
    root.dataset.cut = cut ? rangeName(cut.range) : "";
    statusText.textContent = current ? parts.join("｜") : "";
    root.dataset.frozen = current?.freeze_panes ?? "";
    root.dataset.sheet = String(sheetIndex);
    root.dataset.active = cellName(active());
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
          on: {
            click: () => switchSheet(s.index),
            dblclick: () => startRename(s.index),
            contextmenu: (event) => {
              if (!editable || busy) return;
              event.preventDefault();
              switchSheet(s.index);
              const { clientX, clientY } = event as MouseEvent;
              openSheetMenu(clientX, clientY);
            },
          },
        }),
      ),
    );
  }

  /** Rebuild the grid for the current sheet (layout, header, rows) and drop cached cells. */
  function rebuild(): void {
    generation += 1;
    cells = new Map();
    blocks.clear();
    loaded = new Set();
    computeLayout();
    if (atHome) {
      atHome = false;
      selection = selectCell({ row: axes.rows.first(), col: Math.min(axes.columns.first(), MAX_GRID_COLUMNS) });
      computeLayout();
    }
    buildHeader();
    renderRows(true);
    refreshMarks();
    updateFormulaBar();
    updateControls();
  }

  /** Scroll so that `pos` is inside the scrolling part of the viewport. */
  function scrollToCell(pos: CellPos): void {
    if (pos.row > frozen.rows) {
      const top = axes.rows.offset(pos.row);
      const end = top + axes.rows.size(pos.row) - (viewportHeight() - COLUMN_HEAD_PX);
      const start = top - axes.rows.offset(frozen.rows + 1);
      if (start < scroller.scrollTop) scroller.scrollTop = start;
      else if (end > scroller.scrollTop) scroller.scrollTop = Math.min(end, start);
    }
    if (pos.col > frozen.columns) {
      const left = axes.columns.offset(pos.col);
      const end = left + axes.columns.size(pos.col) - ((scroller.clientWidth || FALLBACK_VIEWPORT_WIDTH) - ROW_HEAD_PX);
      const start = left - axes.columns.offset(frozen.columns + 1);
      if (start < scroller.scrollLeft) scroller.scrollLeft = start;
      else if (end > scroller.scrollLeft) scroller.scrollLeft = Math.min(end, start);
    }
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
          loaded = new Set();
        }
      }
    }
    if (scroll) scrollToCell(active());
    renderRows(layoutChanged);
    refreshMarks();
    updateFormulaBar();
    updateControls();
  }

  // --- server round trips ---
  /**
   * Re-read the sheets (and history). The current sheet is followed by name, since
   * undo/redo may move, add or remove sheets; `open` names the index to show instead.
   */
  async function reloadMeta(open?: number): Promise<void> {
    const name = sheet()?.name;
    const list = await ctx.api.sheets(doc.id);
    if (disposed) return;
    sheets = list.sheets;
    editable = list.editable;
    const wanted = open ?? sheets.find((s) => s.name === name)?.index ?? sheetIndex;
    const shown = visibleSheets(sheets);
    const next = shown.find((s) => s.index === wanted) ?? shown.filter((s) => s.index < wanted).pop() ?? shown[0];
    sheetIndex = next?.index ?? 0;
    if (name !== undefined && next?.name !== name && (open !== undefined || sheetIndex !== wanted)) resetPosition();
    if (editable) {
      history = await ctx.api.history(doc.id);
    }
  }

  /** Select the first cell and scroll to the top left (when another sheet is shown). */
  function resetPosition(): void {
    atHome = true;
    selection = selectCell({ row: 1, col: 1 });
    scroller.scrollTop = 0;
    scroller.scrollLeft = 0;
  }

  /** Run a server change, then re-read everything; `open` is the sheet index to show afterwards. */
  async function run(action: () => Promise<unknown>, open?: number): Promise<void> {
    if (busy || disposed) return;
    busy = true;
    setCut(null);
    closeMenu();
    updateControls();
    try {
      await action();
      if (disposed) return;
      await reloadMeta(open);
      if (disposed) return;
      buildTabs();
      rebuild();
      scrollToCell(active());
    } catch (error) {
      if (disposed) return;
      ctx.notify(`操作失敗：${describeError(error)}`, "error");
      try {
        await reloadMeta();
        if (!disposed) {
          buildTabs();
          rebuild();
        }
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
    resetPosition();
    rebuild();
  }

  // --- sheet management ---
  function sheetOperation(op: string, params: Record<string, unknown>, open: number): void {
    if (!editable || busy) return;
    void run(() => ctx.api.edit(doc.id, [{ op, params }]), open);
  }

  /** Add an empty sheet after the current one and show it. */
  function addSheet(): void {
    const index = sheetIndex + 1;
    sheetOperation("add_sheet", { title: newSheetName(sheets), index }, index);
  }

  function copySheet(): void {
    const current = sheet();
    if (current) sheetOperation("copy_sheet", { sheet: sheetIndex, title: copySheetName(current.name, sheets) }, sheetIndex + 1);
  }

  function moveSheet(step: -1 | 1): void {
    const index = movedSheetIndex(sheets, sheetIndex, step);
    if (index !== null) sheetOperation("move_sheet", { sheet: sheetIndex, index }, index);
  }

  function deleteSheet(): void {
    sheetOperation("delete_sheet", { sheet: sheetIndex }, sheetIndex);
  }

  /** Replace the tab of sheet `index` by a text box holding its name. */
  function startRename(index: number): void {
    const current = sheets.find((s) => s.index === index);
    const tab = tabs.querySelector<HTMLElement>(`[data-sheet="${index}"]`);
    if (!editable || busy || !current || !tab) return;
    const input = h("input", {
      class: "sheet-rename",
      attrs: { type: "text", "aria-label": "工作表名稱", spellcheck: "false", "data-testid": "sheet-rename" },
    });
    input.value = current.name;
    let done = false;
    const finish = (focusGrid: boolean) => {
      done = true;
      input.replaceWith(tab);
      if (focusGrid) scroller.focus({ preventScroll: true });
    };
    /** Send the new name; an unusable one is reported and (with Enter) stays open. */
    const submit = (fromBlur: boolean) => {
      if (done) return;
      const title = input.value.trim();
      const problem = title === current.name ? null : sheetNameError(title, sheets, index);
      if (problem) {
        ctx.notify(problem, "error");
        if (fromBlur) finish(false);
        return;
      }
      finish(!fromBlur);
      if (title !== current.name) sheetOperation("rename_sheet", { sheet: index, title }, index);
    };
    input.addEventListener("keydown", (event) => {
      const key = event as KeyboardEvent;
      if (key.isComposing) return;
      if (key.key === "Enter") submit(false);
      else if (key.key === "Escape") finish(true);
      else return;
      event.preventDefault();
    });
    input.addEventListener("blur", () => submit(true));
    tab.replaceWith(input);
    input.focus();
    input.select();
  }

  function closeMenu(): void {
    menu?.remove();
    menu = null;
  }

  function menuItem(text: string, testid: string, action: () => void, disabled = false): HTMLButtonElement {
    const el = h("button", {
      text,
      attrs: { type: "button", role: "menuitem", "data-testid": testid },
      on: {
        click: () => {
          closeMenu();
          scroller.focus({ preventScroll: true });
          action();
        },
      },
    });
    el.disabled = disabled;
    return el;
  }

  /** Show a menu; `returnTo` gets the focus when it is closed with the keyboard. */
  function showMenu(label: string, testid: string, items: HTMLButtonElement[], returnTo: HTMLElement): HTMLElement {
    closeMenu();
    const opened = h("div", { class: "sheet-menu", attrs: { role: "menu", "aria-label": label, "data-testid": testid } }, ...items);
    opened.addEventListener("keydown", (event) => {
      const key = event as KeyboardEvent;
      const enabled = items.filter((el) => !el.disabled);
      const at = enabled.indexOf(document.activeElement as HTMLButtonElement);
      if (key.key === "ArrowDown") enabled[(at + 1) % enabled.length]?.focus();
      else if (key.key === "ArrowUp") enabled[(at - 1 + enabled.length) % enabled.length]?.focus();
      else if (key.key === "Escape" || key.key === "Tab") {
        closeMenu();
        returnTo.focus({ preventScroll: true });
      } else return;
      event.preventDefault();
    });
    menu = opened;
    root.append(opened);
    return opened;
  }

  /** Open the menu of the current sheet with its lower left corner at the given point. */
  function openSheetMenu(x: number, y: number): void {
    const item = menuItem;
    const items = [
      item("新增工作表", "sheet-menu-add", addSheet),
      item("重新命名…", "sheet-menu-rename", () => startRename(sheetIndex)),
      item("複製", "sheet-menu-copy", copySheet),
      item("向左移", "sheet-menu-left", () => moveSheet(-1), movedSheetIndex(sheets, sheetIndex, -1) === null),
      item("向右移", "sheet-menu-right", () => moveSheet(1), movedSheetIndex(sheets, sheetIndex, 1) === null),
      // A workbook needs at least one visible sheet.
      item("刪除", "sheet-menu-delete", deleteSheet, sheets.filter((s) => s.state === "visible").length < 2),
    ];
    const opened = showMenu("工作表選單", "sheet-menu", items, sheetMenuButton);
    opened.style.left = `${x}px`;
    opened.style.bottom = `${Math.max(0, window.innerHeight - y)}px`;
    items[0]!.focus();
  }

  // --- rows, columns and merged cells ---
  /** Insert or delete as many rows/columns as the selection covers. */
  function changeStructure(action: "insert" | "delete", axis: "rows" | "cols"): void {
    if (!editable || busy) return;
    const operations = structureOperations(sheetIndex, action, axis, selected());
    if (operations) void run(() => ctx.api.edit(doc.id, operations));
  }

  /** Merge the selection, or split the merged cells it touches. */
  function toggleMerge(): void {
    const operation = mergeOperation(sheetIndex, selection, merges);
    if (!editable || busy || !operation) return;
    const range = selected();
    const loses = operation.op === "merge_cells" && mergeLosesValues(range, cells);
    const { span } = selection;
    void run(async () => {
      await ctx.api.edit(doc.id, [operation]);
      // Keep the whole area selected once the merged cells are apart again.
      if (!span) selection = { anchor: { row: range.bottom, col: range.right }, focus: { row: range.top, col: range.left } };
      if (loses) ctx.notify("合併後只保留左上角儲存格的值，其他值已移除（可復原）。");
    });
  }

  /** Open the row/column menu of the selection with its upper left corner at the given point. */
  function openCellMenu(x: number, y: number): void {
    const range = selected();
    const { span } = selection;
    const [rows, columns] = [range.bottom - range.top + 1, range.right - range.left + 1];
    const tooMany = structureOperations(sheetIndex, "delete", "rows", range) === null;
    const items: HTMLButtonElement[] = [];
    if (span !== "cols") {
      items.push(
        menuItem(`在上方插入 ${rows} 列`, "cell-menu-insert-rows", () => changeStructure("insert", "rows"), tooMany),
        menuItem(`刪除 ${rows} 列`, "cell-menu-delete-rows", () => changeStructure("delete", "rows"), tooMany),
        ...hiddenItems("rows", range),
      );
    }
    if (span !== "rows") {
      items.push(
        menuItem(`在左側插入 ${columns} 欄`, "cell-menu-insert-cols", () => changeStructure("insert", "cols")),
        menuItem(`刪除 ${columns} 欄`, "cell-menu-delete-cols", () => changeStructure("delete", "cols")),
        ...hiddenItems("cols", range),
      );
    }
    const operation = mergeOperation(sheetIndex, selection, merges);
    if (operation) {
      items.push(menuItem(operation.op === "merge_cells" ? "合併儲存格" : "取消合併儲存格", "cell-menu-merge", toggleMerge));
    }
    items.push(menuItem("只貼上值 (Ctrl+Shift+V)", "cell-menu-paste-values", () => void pasteValues()));
    const opened = showMenu("列與欄選單", "cell-menu", items, scroller);
    // Keep the menu inside the window.
    opened.style.left = `${Math.max(0, Math.min(x, window.innerWidth - opened.offsetWidth))}px`;
    opened.style.top = `${Math.max(0, Math.min(y, window.innerHeight - opened.offsetHeight))}px`;
    items.find((el) => !el.disabled)?.focus();
  }

  mergeButton.addEventListener("click", toggleMerge);

  /** The row/column that becomes active when `first`..`last` are hidden; null when none is left. */
  function neighbour(axis: "rows" | "columns", first: number, last: number): number | null {
    const line = axes[axis];
    const after = line.step(last, 1, axis === "rows" ? MAX_ROW : MAX_GRID_COLUMNS);
    if (after !== last) return after;
    const before = line.step(first, -1);
    return before !== first ? before : null;
  }

  /** Menu items that hide the selected rows/columns and show hidden ones in or next to them. */
  function hiddenItems(span: "rows" | "cols", range: CellRange): HTMLButtonElement[] {
    const axis = span === "rows" ? "rows" : "columns";
    const unit = span === "rows" ? "列" : "欄";
    const [first, last] = span === "rows" ? [range.top, range.bottom] : [range.left, range.right];
    const items: HTMLButtonElement[] = [];
    if (selection.span === span) {
      const next = neighbour(axis, first, last);
      const count = last - first + 1;
      const hide = () => {
        if (busy || next === null) return;
        void run(async () => {
          await ctx.api.edit(doc.id, [hiddenOperation(sheetIndex, span, first, last, true)]);
          selection = selectSpan(span, next);
        });
      };
      items.push(menuItem(`隱藏 ${count} ${unit}`, `cell-menu-hide-${span}`, hide, next === null || (span === "rows" && count > MAX_HIDE_ROWS)));
    }
    const hidden = axes[axis].hiddenNear(first, last);
    if (hidden) {
      const show = () => {
        if (!busy) void run(() => ctx.api.edit(doc.id, [hiddenOperation(sheetIndex, span, hidden.first, hidden.last, false)]));
      };
      items.push(menuItem(`取消隱藏 ${hidden.count} ${unit}`, `cell-menu-unhide-${span}`, show));
    }
    return items;
  }

  function paneText(rows: number, columns: number): string {
    return `凍結${[rows && `前 ${rows} 列`, columns && `前 ${columns} 欄`].filter(Boolean).join("與")}`;
  }

  /** Open the menu that freezes panes at the selection, the first row or column, or unfreezes them. */
  function openFreezeMenu(): void {
    if (editing) finishEdit(0, 0);
    if (!editable || busy) return;
    const freeze = (cell: string | null) => () => {
      if (!busy) void run(() => ctx.api.edit(doc.id, [{ op: "freeze_panes", params: { sheet: sheetIndex, cell } }]));
    };
    const range = selected();
    const cell = freezeCell(range);
    const current = sheet()?.freeze_panes ?? null;
    const items = [
      menuItem(cell ? paneText(range.top - 1, range.left - 1) : "凍結窗格（先選取 A1 以外的儲存格）", "freeze-menu-here", freeze(cell), !cell || cell === current),
      menuItem("凍結首列", "freeze-menu-row", freeze("A2"), current === "A2"),
      menuItem("凍結首欄", "freeze-menu-col", freeze("B1"), current === "B1"),
      menuItem("取消凍結窗格", "freeze-menu-none", freeze(null), !current),
    ];
    const opened = showMenu("凍結窗格選單", "freeze-menu", items, freezeButton);
    const box = freezeButton.getBoundingClientRect();
    opened.style.left = `${Math.max(0, Math.min(box.left, window.innerWidth - opened.offsetWidth))}px`;
    opened.style.top = `${box.bottom}px`;
    items.find((el) => !el.disabled)?.focus();
  }
  freezeButton.addEventListener("click", openFreezeMenu);

  const closeMenuOutside = (event: Event) => {
    if (menu && !menu.contains(event.target as Node)) closeMenu();
  };
  document.addEventListener("mousedown", closeMenuOutside);

  addSheetButton.addEventListener("click", addSheet);
  sheetMenuButton.addEventListener("click", () => {
    const box = sheetMenuButton.getBoundingClientRect();
    openSheetMenu(box.left, box.top);
  });

  // --- formatting ---
  /** Apply a formatting change to the selection, writing a cell still being edited first. */
  function format(change: FormatChange): void {
    if (!editable || busy) return;
    const operations: EditOperation[] = [];
    if (editing || barEditing) {
      const pos = editing ? editing.pos : active();
      const pending = writeOperation(sheetIndex, pos, editing ? editor.value : formulaInput.value, cellAt(pos));
      if (pending) operations.push(pending);
      cancelEdit();
      barEditing = false;
    }
    operations.push(formatOperation(sheetIndex, selected(), change));
    void run(() => ctx.api.edit(doc.id, operations));
    scroller.focus({ preventScroll: true });
  }

  const toggleStyle = (kind: "bold" | "italic") => format({ kind, on: cellAt(active())?.[kind] !== true });

  formatBar.addEventListener("mousedown", (event) => {
    // Keep the focus (and an open cell editor) when a button is pressed.
    if ((event.target as HTMLElement).closest("button")) event.preventDefault();
  });
  boldButton.addEventListener("click", () => toggleStyle("bold"));
  italicButton.addEventListener("click", () => toggleStyle("italic"));
  fillButton.addEventListener("click", () => format({ kind: "fill", color: fillColor.value }));
  fillColor.addEventListener("change", () => format({ kind: "fill", color: fillColor.value }));
  noFillButton.addEventListener("click", () => format({ kind: "fill", color: null }));
  for (const [name, el] of Object.entries(alignButtons) as [Alignment, HTMLButtonElement][]) {
    el.addEventListener("click", () =>
      format({ kind: "align", align: alignmentOf(cellAt(active())) === name ? null : name }),
    );
  }
  formatSelect.addEventListener("change", () => format({ kind: "number", code: formatSelect.value }));

  // --- editing ---
  function startEdit(mode: EditMode, initial?: string): void {
    if (!editable || busy) return;
    const pos = active();
    if (!mergeAt(merges, pos) && (axes.rows.isHidden(pos.row) || axes.columns.isHidden(pos.col))) {
      // A hidden cell (reached through the name box) is edited in the formula bar.
      formulaInput.focus();
      if (initial !== undefined) formulaInput.value = initial;
      return;
    }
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
    const next = moveOverMerges(selectCell(pos), dRow, dCol, false, MAX_ROW, MAX_GRID_COLUMNS, merges, axes);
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
    edit(clearOperation(sheetIndex, selected(), cells, sheet()));
  }

  // --- copy and paste ---
  /** The merged range that is selected on its own, as one cell. */
  const selectedMerge = (): CellRange | undefined => merges.find((merge) => rangeName(merge) === rangeName(selected()));

  /** Whether clipboard events are for the grid: not while text is edited or a menu is open. */
  const gridHasFocus = () => document.activeElement === scroller;

  /** The cells to copy: whole rows/columns end at the used range, a merged cell counts as one. */
  function copyRange(): CellRange | null {
    const range = { ...selected() };
    if (selectedMerge()) return { ...range, bottom: range.top, right: range.left };
    if (selection.span) {
      const current = sheet();
      range.bottom = Math.min(range.bottom, current?.rows ?? 0);
      range.right = Math.min(range.right, current?.columns ?? 0);
      if (range.bottom < range.top || range.right < range.left) return null;
    }
    return range;
  }

  function setCut(next: typeof cut): void {
    if (cut === next) return;
    cut = next;
    refreshMarks();
    updateControls();
  }

  /** Copy `range`; the current state of the document has to match `source`. */
  function clipOf(range: CellRange, source: ReadonlyMap<string, CellData>): Clip {
    const clip = makeClip(doc.id, range, source);
    const merge = merges.find(({ top, left }) => top === range.top && left === range.left);
    if (merge && rangeSize(range) === 1) clip.merge = merge;
    const name = sheet()?.name;
    if (editable && history && name !== undefined) clip.formats = { sheet: name, version: history.version };
    return clip;
  }

  /** Remember what is on the clipboard now; with `moves` the next paste moves those cells. */
  function keepClip(clip: Clip, moves: CutCells | null): void {
    rememberClip(clip);
    setCut(moves && { ...moves, clip: clip.id });
  }

  /** Ctrl+C and, with `moves`, Ctrl+X: the cells change only when they are pasted. */
  function takeCells(event: ClipboardEvent, moves: CutCells | null): void {
    event.preventDefault();
    const verb = moves ? "剪下" : "複製";
    const range = copyRange();
    if (!range) {
      ctx.notify(`選取範圍沒有內容可${verb}`);
      return;
    }
    if (rangeSize(range) > MAX_CLIP_CELLS) {
      ctx.notify(`一次最多${verb} ${MAX_CLIP_CELLS.toLocaleString("en-US")} 個儲存格`, "error");
      return;
    }
    let clip: Clip | null = null;
    if (prepared?.generation === generation && rangeName(prepared.clip.range) === rangeName(range)) clip = { ...prepared.clip, textOnly: false };
    else if (range.right <= extent.columns && rowsLoaded(range)) clip = clipOf(range, cells);
    if (!clip) {
      void takeLater(range, moves);
      return;
    }
    event.clipboardData?.setData("text/plain", clip.text);
    event.clipboardData?.setData(CLIP_TYPE, clip.id);
    keepClip(clip, moves);
  }

  const onCopy = (event: ClipboardEvent) => {
    if (gridHasFocus() && sheets.length > 0) takeCells(event, null);
  };

  const onCut = (event: ClipboardEvent) => {
    if (gridHasFocus() && editable && !busy) takeCells(event, { sheet: sheetIndex, range: selected() });
  };

  function rowsLoaded(range: CellRange): boolean {
    for (let block = blockOf(range.top); block <= blockOf(range.bottom); block++) if (!loaded.has(block)) return false;
    return true;
  }

  /** Take cells that are not loaded yet: read them first, then write the clipboard. */
  async function takeLater(range: CellRange, moves: CutCells | null): Promise<void> {
    const [verb, keys] = moves ? ["剪下", "Ctrl+X"] : ["複製", "Ctrl+C"];
    const gen = generation;
    try {
      const corners = [cellName({ row: range.top, col: range.left }), cellName({ row: range.bottom, col: range.right })];
      const list = await ctx.api.cells(doc.id, sheetIndex, corners.join(":"));
      if (disposed || gen !== generation) return;
      const clip = { ...clipOf(range, new Map(list.cells.map((cell) => [cell.coordinate, cell]))), textOnly: true };
      try {
        await navigator.clipboard.writeText(clip.text);
      } catch {
        // Not allowed (any more), or no secure context: the event of another key press will do.
        if (disposed || gen !== generation) return;
        prepared = { generation, clip };
        ctx.notify(`資料已載入，請再按一次 ${keys} 完成${verb}`);
        return;
      }
      // The cells may have changed meanwhile; then they are pasted as they were.
      if (disposed || gen !== generation) rememberClip(clip);
      else keepClip(clip, moves);
      if (!disposed) ctx.notify(`已${verb} ${rangeName(range)}`);
    } catch (error) {
      if (!disposed) ctx.notify(`無法${verb}：${describeError(error)}`, "error");
    }
  }

  const onPaste = (event: ClipboardEvent) => {
    if (!gridHasFocus() || !editable) return;
    event.preventDefault();
    const [id, text] = [CLIP_TYPE, "text/plain"].map((type) => event.clipboardData?.getData(type) ?? "");
    pasteCells(id!, text!, valuesOnly);
    valuesOnly = false;
  };

  /** Paste values without formulas and formatting from the menu, where no paste event helps. */
  async function pasteValues(): Promise<void> {
    let text: string;
    try {
      text = await navigator.clipboard.readText();
    } catch {
      // Not allowed, or no secure context.
      if (!disposed) ctx.notify("瀏覽器不允許讀取剪貼簿，請改按 Ctrl+Shift+V", "error");
      return;
    }
    if (!disposed) pasteCells("", text, true);
  }

  /** Paste the clipboard (its {@link CLIP_TYPE} and text) at the selection. */
  function pasteCells(id: string, text: string, values: boolean): void {
    if (busy) return;
    const clip = copiedCells(id, text, values);
    if (!clip && text === "") {
      ctx.notify("剪貼簿沒有可貼上的文字");
      return;
    }
    if (clip && cut?.clip === clip.id) {
      if (values) ctx.notify("剪下的儲存格只能連同格式移動；要只貼上值請改用複製", "error");
      else moveCut(cut);
      return;
    }
    // The formatting is read from the sheet, so the cells must still be there.
    const moved = clip?.doc === doc.id && clip.formats !== undefined && !(history && samePlaces(history, clip.formats.version));
    if (moved) delete clip.formats;
    const block = clip ? clipBlock(clip, doc.id, values) : textBlock(text);
    const target = pasteRange(block, selected(), selection.span !== undefined || selectedMerge() !== undefined);
    const problem = pasteProblem(block, target, merges);
    if (problem) {
      ctx.notify(problem, "error");
      return;
    }
    void run(async () => {
      await ctx.api.edit(doc.id, pasteOperations(sheetIndex, block, target));
      if (clip && overwritesFormats(block, sheet()!.name, target)) delete clip.formats;
      if (moved && !values) ctx.notify("複製後工作表的結構已變更，因此只貼上內容，不含格式");
      // Show what was written; the top-left cell stays the active one.
      selection = { anchor: { row: target.bottom, col: target.right }, focus: { row: target.top, col: target.left } };
    });
  }

  /** Move the cells that were cut to the selection; everything that refers to them follows. */
  function moveCut(moved: NonNullable<typeof cut>): void {
    const { top, left } = selected();
    const problem = moveProblem(moved, { row: top, col: left });
    if (problem) {
      ctx.notify(problem, "error");
      return;
    }
    if (moved.sheet === sheetIndex && moved.range.top === top && moved.range.left === left) {
      setCut(null);
      return;
    }
    const target = movedRange(moved.range, { row: top, col: left });
    void run(async () => {
      try {
        await ctx.api.edit(doc.id, [moveOperation(moved, sheetIndex, { row: top, col: left })]);
      } catch (error) {
        cut = moved; // refused: the cells can still be pasted elsewhere
        throw error;
      }
      // They are no longer where they were copied from: pasting again inserts their text.
      forgetClip();
      selection = parseSelection(rangeName(target))!;
      if (!selection.span) selection = { anchor: selection.focus, focus: selection.anchor };
    });
  }

  // On the document: without a text selection browsers do not agree on the target.
  document.addEventListener("copy", onCopy);
  document.addEventListener("cut", onCut);
  document.addEventListener("paste", onPaste);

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
      const pos = editing ? editing.pos : active();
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
      const next = parseSelection(nameBox.value);
      if (!next || Math.max(next.anchor.col, next.focus.col) > MAX_GRID_COLUMNS) {
        ctx.notify(`無效的儲存格位址：${nameBox.value}`, "error");
        updateFormulaBar();
        return;
      }
      setSelection(next);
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

  /** The row or column header under the pointer. */
  function headerFromEvent(event: Event): { span: "rows" | "cols"; index: number } | null {
    const th = (event.target as HTMLElement | null)?.closest?.("th");
    if (!th) return null;
    if (th.dataset.col) return { span: "cols", index: Number(th.dataset.col) };
    return th.classList.contains("row-head") ? { span: "rows", index: Number(th.textContent) } : null;
  }

  /** Select from A1 to the last used cell. */
  function selectUsed(): void {
    const current = sheet();
    if (!current) return;
    const focus = { row: Math.max(1, current.rows), col: Math.min(Math.max(1, current.columns), MAX_GRID_COLUMNS) };
    setSelection({ anchor: focus, focus: { row: 1, col: 1 } }, false);
  }

  scroller.addEventListener("mousedown", (event) => {
    const mouse = event as MouseEvent;
    if (mouse.button !== 0) return;
    const target = event.target as HTMLElement;
    if (target.closest(".cell-editor")) return;
    const grip = target.closest<HTMLElement>("[data-resize], [data-resize-row]");
    if (grip) {
      event.preventDefault();
      if (busy) return;
      const axis = grip.dataset.resizeRow ? "rows" : "columns";
      const index = Number(grip.dataset.resizeRow ?? grip.dataset.resize);
      const px = axes[axis].size(index);
      resizing = { axis, index, start: axis === "rows" ? mouse.clientY : mouse.clientX, startPx: px, px };
      return;
    }
    const header = headerFromEvent(event);
    if (header || target.closest("th.corner")) {
      if (editing) finishEdit(0, 0);
      event.preventDefault();
      scroller.focus({ preventScroll: true });
      if (!header) {
        selectUsed();
        return;
      }
      const { span, index } = header;
      const from = mouse.shiftKey ? (span === "cols" ? selection.anchor.col : selection.anchor.row) : index;
      setSelection(selectSpan(span, from, index), false);
      dragging = span;
      return;
    }
    const pos = posFromEvent(event);
    if (!pos) return;
    if (editing) finishEdit(0, 0);
    event.preventDefault();
    scroller.focus({ preventScroll: true });
    setSelection(mouse.shiftKey ? { anchor: selection.anchor, focus: pos } : selectCell(pos), false);
    dragging = "cells";
  });

  scroller.addEventListener("mouseover", (event) => {
    if (!dragging) return;
    const pos = posFromEvent(event);
    if (dragging !== "cells") {
      const header = headerFromEvent(event);
      const index = pos ? (dragging === "cols" ? pos.col : pos.row) : header?.span === dragging ? header.index : null;
      const { anchor, focus } = selection;
      const [from, to] = dragging === "cols" ? [anchor.col, focus.col] : [anchor.row, focus.row];
      if (index !== null && index !== to) setSelection(selectSpan(dragging, from, index), false);
      return;
    }
    if (pos && (pos.row !== selection.focus.row || pos.col !== selection.focus.col)) {
      setSelection({ anchor: selection.anchor, focus: pos }, false);
    }
  });

  scroller.addEventListener("contextmenu", (event) => {
    const target = event.target as HTMLElement;
    if (!editable || target.closest(".cell-editor")) return;
    const header = headerFromEvent(event);
    const pos = posFromEvent(event);
    // The keyboard's menu key targets the grid itself: use the active cell.
    if (!header && !pos && target !== scroller) return;
    event.preventDefault();
    if (editing) finishEdit(0, 0);
    if (busy) return;
    const range = selected();
    if (header) {
      const { span, index } = header;
      const inside = span === "cols" ? index >= range.left && index <= range.right : index >= range.top && index <= range.bottom;
      if (selection.span !== span || !inside) setSelection(selectSpan(span, index), false);
    } else if (pos && !inRange(range, pos)) setSelection(selectCell(pos), false);
    scroller.focus({ preventScroll: true });
    const { clientX, clientY } = event as MouseEvent;
    const box = (header || pos ? null : cellElement(active()))?.getBoundingClientRect();
    openCellMenu(box ? box.left : clientX, box ? box.bottom : clientY);
  });

  /** Follow a column or row border being dragged. */
  const dragResize = (event: MouseEvent) => {
    if (!resizing) return;
    const { axis, index, start, startPx } = resizing;
    const [low, high] = axis === "rows" ? [MIN_ROW_PX, MAX_ROW_PX] : [MIN_COLUMN_PX, MAX_COLUMN_PX];
    const px = Math.min(Math.max(startPx + Math.round((axis === "rows" ? event.clientY : event.clientX) - start), low), high);
    if (px === resizing.px) return;
    resizing.px = px;
    axes = { ...axes, [axis]: axes[axis].resized(index, px) };
    if (index <= frozen[axis]) {
      // The frozen cells after this one move along.
      buildHeader();
      renderRows(true);
      refreshMarks();
    } else if (axis === "rows") {
      const tr = body.querySelector<HTMLElement>(`tr[data-row="${index}"]`);
      if (tr) setRowPx(tr, px);
    } else {
      colgroup.querySelector<HTMLElement>(`[data-col="${index}"]`)!.style.width = `${px}px`;
      table.style.width = tableWidth();
    }
  };
  const stopDrag = () => {
    dragging = null;
    if (!resizing) return;
    const { axis, index, startPx, px } = resizing;
    resizing = null;
    if (px === startPx) return;
    const resize = axis === "rows" ? rowHeightOperations : columnWidthOperations;
    const operations = resize(sheetIndex, index, px, selection);
    void run(() => ctx.api.edit(doc.id, operations));
  };
  /** Frozen panes may start or stop fitting when the window is resized. */
  const onResize = () => {
    if (sheets.length === 0) return;
    const held = heldPanes();
    if (held.rows !== frozen.rows || held.columns !== frozen.columns) {
      computeLayout();
      buildHeader();
      updateControls();
    }
    renderRows(true);
    refreshMarks();
  };
  window.addEventListener("resize", onResize);
  window.addEventListener("mousemove", dragResize);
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
    valuesOnly = mod && key.shiftKey && key.key.toLowerCase() === "v";
    const page = Math.max(1, Math.floor((viewportHeight() - axes.rows.offset(frozen.rows + 1)) / ROW_HEIGHT) - 1);
    const move = (dRow: number, dCol: number, extend = key.shiftKey) =>
      setSelection(moveOverMerges(selection, dRow, dCol, extend, MAX_ROW, MAX_GRID_COLUMNS, merges, axes));
    let handled = true;
    if (mod && !key.shiftKey && key.key.toLowerCase() === "z") undo();
    else if (mod && (key.key.toLowerCase() === "y" || (key.shiftKey && key.key.toLowerCase() === "z"))) redo();
    else if (mod && !key.shiftKey && key.key.toLowerCase() === "a") selectUsed();
    else if (mod && !key.shiftKey && key.key.toLowerCase() === "b") toggleStyle("bold");
    else if (mod && !key.shiftKey && key.key.toLowerCase() === "i") toggleStyle("italic");
    else if (mod && key.key === "Home") setSelection(selectCell({ row: axes.rows.first(), col: axes.columns.first() }));
    else if (key.key === "ArrowUp") move(-1, 0);
    else if (key.key === "ArrowDown") move(1, 0);
    else if (key.key === "ArrowLeft") move(0, -1);
    else if (key.key === "ArrowRight") move(0, 1);
    else if (key.key === "PageUp") move(-page, 0);
    else if (key.key === "PageDown") move(page, 0);
    else if (key.key === "Home") {
      const focus = { row: selection.focus.row, col: axes.columns.first() };
      setSelection({ anchor: key.shiftKey ? selection.anchor : focus, focus });
    } else if (key.key === "Tab") move(0, key.shiftKey ? -1 : 1, false);
    else if (key.key === "Enter") move(key.shiftKey ? -1 : 1, 0, false);
    else if (key.key === "F2") startEdit("edit");
    else if (key.key === "Delete" || key.key === "Backspace") clearSelection();
    else if (key.key === "Escape" && cut) setCut(null);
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
    window.removeEventListener("mousemove", dragResize);
    window.removeEventListener("mouseup", stopDrag);
    window.removeEventListener("resize", onResize);
    document.removeEventListener("mousedown", closeMenuOutside);
    document.removeEventListener("copy", onCopy);
    document.removeEventListener("cut", onCut);
    document.removeEventListener("paste", onPaste);
  };
}
