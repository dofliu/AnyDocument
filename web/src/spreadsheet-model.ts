/**
 * Pure helpers of the spreadsheet view (T113): A1 cell names, the selection and its
 * movement, the grid extent and data blocks, the text typed into a cell turned into
 * a value for `set_cell`, the display text of a cell, sheet names and positions, and
 * the formatting operations of the toolbar. Kept free of DOM access so
 * they are unit-tested directly.
 */

import type { CellData, EditOperation, SheetInfo } from "./api";
import { Axis } from "./spreadsheet-axis";

/** Last row of a worksheet. */
export const MAX_ROW = 1_048_576;
/** Last column of a worksheet (`XFD`). */
export const MAX_COLUMN = 16_384;
/** Most columns the grid shows (the DOM renders every column of a visible row). */
export const MAX_GRID_COLUMNS = 256;
/** Rows fetched by one `/cells` request. */
export const BLOCK_ROWS = 100;
/** Height (CSS px) of a grid row without an explicit height (Excel's 15 points). */
export const ROW_HEIGHT = 24;
/** Lowest and highest row (CSS px; the highest is Excel's 409 points). */
export const MIN_ROW_PX = 4;
export const MAX_ROW_PX = 654;
/** CSS px per point of row height: rows are drawn a little taller than in print to stay readable. */
const PX_PER_POINT = ROW_HEIGHT / 15;
/** Width (CSS px) of a column without an explicit width (Excel's 8.43 characters). */
export const DEFAULT_COLUMN_PX = 64;
/** Narrowest and widest column (CSS px). */
export const MIN_COLUMN_PX = 24;
export const MAX_COLUMN_PX = 800;

/** A cell position (1-based row and column). */
export interface CellPos {
  row: number;
  col: number;
}

/** A rectangular block of cells (inclusive, 1-based). */
export interface CellRange {
  top: number;
  left: number;
  bottom: number;
  right: number;
}

/**
 * The selection: `anchor` is where it started, `focus` the active (cursor) cell. With
 * `span` it covers the whole columns (`"cols"`) or rows (`"rows"`) from anchor to focus.
 */
export interface SheetSelection {
  anchor: CellPos;
  focus: CellPos;
  span?: "rows" | "cols";
}

/** Column letters of 1-based column `index` (1 → `A`, 27 → `AA`). */
export function columnLetter(index: number): string {
  let n = Math.floor(index);
  if (n < 1) throw new RangeError(`Invalid column: ${index}`);
  let out = "";
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

/** 1-based index of column letters (`A` → 1); null when invalid or beyond `XFD`. */
export function columnIndex(letters: string): number | null {
  if (!/^[A-Za-z]{1,3}$/.test(letters)) return null;
  let n = 0;
  for (const ch of letters.toUpperCase()) n = n * 26 + (ch.charCodeAt(0) - 64);
  return n <= MAX_COLUMN ? n : null;
}

/** A1 name of a cell. */
export function cellName(pos: CellPos): string {
  return `${columnLetter(pos.col)}${pos.row}`;
}

/** Parse an A1 name such as `b12` or `$C$3`; null when invalid or outside the sheet. */
export function parseCellName(text: string): CellPos | null {
  const match = /^\s*\$?([A-Za-z]{1,3})\$?(\d{1,7})\s*$/.exec(text);
  if (!match) return null;
  const col = columnIndex(match[1]!);
  const row = Number(match[2]);
  if (col === null || row < 1 || row > MAX_ROW) return null;
  return { row, col };
}

/** Parse `A1`, `A1:C3` (any corner order), `B:D` or `2:4` into a selection; null when invalid. */
export function parseSelection(text: string): SheetSelection | null {
  const cols = /^\s*\$?([A-Za-z]{1,3})\s*:\s*\$?([A-Za-z]{1,3})\s*$/.exec(text);
  if (cols) {
    const a = columnIndex(cols[1]!);
    const b = columnIndex(cols[2]!);
    return a === null || b === null ? null : selectSpan("cols", a, b);
  }
  const rows = /^\s*\$?(\d{1,7})\s*:\s*\$?(\d{1,7})\s*$/.exec(text);
  if (rows) {
    const [a, b] = [Number(rows[1]), Number(rows[2])];
    return Math.min(a, b) < 1 || Math.max(a, b) > MAX_ROW ? null : selectSpan("rows", a, b);
  }
  const range = parseRange(text);
  if (!range) return null;
  return { anchor: { row: range.top, col: range.left }, focus: { row: range.bottom, col: range.right } };
}

/** Parse `A1`, `A1:C3` (any corner order) into a range; null when invalid. */
export function parseRange(text: string): CellRange | null {
  const parts = text.split(":");
  if (parts.length > 2) return null;
  const a = parseCellName(parts[0]!);
  const b = parts.length === 2 ? parseCellName(parts[1]!) : a;
  if (!a || !b) return null;
  return rangeOf({ anchor: a, focus: b });
}

/** The range covered by a selection. */
export function rangeOf(selection: SheetSelection): CellRange {
  const { anchor, focus, span } = selection;
  if (span === "cols") {
    return { top: 1, left: Math.min(anchor.col, focus.col), bottom: MAX_ROW, right: Math.max(anchor.col, focus.col) };
  }
  if (span === "rows") {
    return { top: Math.min(anchor.row, focus.row), left: 1, bottom: Math.max(anchor.row, focus.row), right: MAX_COLUMN };
  }
  return {
    top: Math.min(anchor.row, focus.row),
    left: Math.min(anchor.col, focus.col),
    bottom: Math.max(anchor.row, focus.row),
    right: Math.max(anchor.col, focus.col),
  };
}

/** A1 name of a range (`B2` for one cell, `B:D` whole columns, `2:4` whole rows, else `B2:D5`). */
export function rangeName(range: CellRange): string {
  if (range.top === 1 && range.bottom === MAX_ROW) return `${columnLetter(range.left)}:${columnLetter(range.right)}`;
  if (range.left === 1 && range.right === MAX_COLUMN) return `${range.top}:${range.bottom}`;
  const start = cellName({ row: range.top, col: range.left });
  if (range.top === range.bottom && range.left === range.right) return start;
  return `${start}:${cellName({ row: range.bottom, col: range.right })}`;
}

/** Number of cells in a range. */
export function rangeSize(range: CellRange): number {
  return (range.bottom - range.top + 1) * (range.right - range.left + 1);
}

/** Whether a cell lies in a range. */
export function inRange(range: CellRange, pos: CellPos): boolean {
  return pos.row >= range.top && pos.row <= range.bottom && pos.col >= range.left && pos.col <= range.right;
}

/** A selection of the single cell `pos`. */
export function selectCell(pos: CellPos): SheetSelection {
  return { anchor: { ...pos }, focus: { ...pos } };
}

/** A selection of whole columns or rows `from`..`to`; the active cell is in the first row/column. */
export function selectSpan(span: "rows" | "cols", from: number, to = from): SheetSelection {
  const at = (index: number): CellPos => (span === "cols" ? { row: 1, col: index } : { row: index, col: 1 });
  return { anchor: at(from), focus: at(to), span };
}

function clamp(value: number, low: number, high: number): number {
  return Math.min(Math.max(value, low), high);
}

/**
 * Move the active cell by `(dRow, dCol)` within `rows` × `columns`. With `extend`
 * (Shift) the anchor stays and the selection grows; otherwise it collapses.
 */
export function moveSelection(
  selection: SheetSelection,
  dRow: number,
  dCol: number,
  extend: boolean,
  rows: number,
  columns: number,
): SheetSelection {
  if (extend && selection.span) {
    // Whole rows/columns only grow along their own axis.
    const { span, anchor, focus } = selection;
    return span === "cols"
      ? selectSpan(span, anchor.col, clamp(focus.col + dCol, 1, columns))
      : selectSpan(span, anchor.row, clamp(focus.row + dRow, 1, rows));
  }
  const focus = {
    row: clamp(selection.focus.row + dRow, 1, rows),
    col: clamp(selection.focus.col + dCol, 1, columns),
  };
  return extend ? { anchor: { ...selection.anchor }, focus } : selectCell(focus);
}

/**
 * Rows and columns the grid shows for a sheet: the used range plus room to grow
 * (at least 100 × 26), and at least far enough to include `focus`.
 */
export function gridExtent(sheet: Pick<SheetInfo, "rows" | "columns">, focus?: CellPos): { rows: number; columns: number } {
  const rows = Math.max(100, sheet.rows + 50, (focus?.row ?? 0) + 20);
  const columns = Math.max(26, sheet.columns + 5, (focus?.col ?? 0) + 3);
  return { rows: Math.min(rows, MAX_ROW), columns: Math.min(columns, MAX_GRID_COLUMNS, MAX_COLUMN) };
}

/** Index of the data block that holds `row`. */
export function blockOf(row: number): number {
  return Math.floor((row - 1) / BLOCK_ROWS);
}

/** The `/cells` range of data block `block` across `columns` columns. */
export function blockRange(block: number, columns: number): string {
  const top = block * BLOCK_ROWS + 1;
  return `A${top}:${columnLetter(columns)}${top + BLOCK_ROWS - 1}`;
}

/** The merged ranges of a sheet; unreadable references are skipped. */
export function mergedRanges(sheet: Pick<SheetInfo, "merged"> | undefined): CellRange[] {
  return (sheet?.merged ?? []).map(parseRange).filter((range): range is CellRange => range !== null && rangeSize(range) > 1);
}

/** Whether two ranges share a cell. */
export function intersects(a: CellRange, b: CellRange): boolean {
  return a.top <= b.bottom && b.top <= a.bottom && a.left <= b.right && b.left <= a.right;
}

/** The merged range covering `pos`, if any. */
export function mergeAt(merges: readonly CellRange[], pos: CellPos): CellRange | undefined {
  return merges.find((merge) => inRange(merge, pos));
}

/** The cell that holds the value shown at `pos`: the top-left cell of a merge, else `pos`. */
export function anchorCell(merges: readonly CellRange[], pos: CellPos): CellPos {
  const merge = mergeAt(merges, pos);
  return merge ? { row: merge.top, col: merge.left } : { ...pos };
}

/** Grow `range` until it cuts no merged range (as Excel does while selecting). */
export function expandToMerges(range: CellRange, merges: readonly CellRange[]): CellRange {
  const out = { ...range };
  for (let grown = true; grown; ) {
    grown = false;
    for (const merge of merges) {
      if (!intersects(out, merge)) continue;
      if (merge.top >= out.top && merge.left >= out.left && merge.bottom <= out.bottom && merge.right <= out.right) continue;
      out.top = Math.min(out.top, merge.top);
      out.left = Math.min(out.left, merge.left);
      out.bottom = Math.max(out.bottom, merge.bottom);
      out.right = Math.max(out.right, merge.right);
      grown = true;
    }
  }
  return out;
}

/** The range a selection covers; only whole rows/columns may cut through merged cells. */
export function selectedRange(selection: SheetSelection, merges: readonly CellRange[]): CellRange {
  const range = rangeOf(selection);
  return selection.span ? range : expandToMerges(range, merges);
}

/** {@link moveSelection} that treats every merged range as one cell and, with `axes`, skips hidden rows/columns. */
export function moveOverMerges(
  selection: SheetSelection,
  dRow: number,
  dCol: number,
  extend: boolean,
  rows: number,
  columns: number,
  merges: readonly CellRange[],
  axes?: GridAxes,
): SheetSelection {
  const { row, col } = selection.focus;
  /** The distance to the item `delta` visible ones after `from`, seen from `origin`. */
  const skip = (axis: Axis | undefined, origin: number, from: number, delta: number, limit: number) =>
    axis && delta !== 0 ? axis.step(from, delta, limit) - origin : from - origin + delta;
  if (extend && selection.span) {
    return moveSelection(selection, skip(axes?.rows, row, row, dRow, rows), skip(axes?.columns, col, col, dCol, columns), extend, rows, columns);
  }
  const merge = mergeAt(merges, selection.focus);
  // Leave a merge from its edge in the direction of the move.
  const fromRow = !merge || dRow === 0 ? row : dRow > 0 ? merge.bottom : merge.top;
  const fromCol = !merge || dCol === 0 ? col : dCol > 0 ? merge.right : merge.left;
  const next = moveSelection(
    selection,
    skip(axes?.rows, row, fromRow, dRow, rows),
    skip(axes?.columns, col, fromCol, dCol, columns),
    extend,
    rows,
    columns,
  );
  const focus = anchorCell(merges, next.focus);
  return extend ? { anchor: next.anchor, focus } : selectCell(focus);
}

/** Rows and columns of the grid with their sizes. */
export interface GridAxes {
  rows: Axis;
  columns: Axis;
}

/** The row and column geometry of a sheet; hidden ones and those of size zero take no space. */
export function gridAxes(sheet: Partial<Pick<SheetInfo, "column_widths" | "row_heights" | "hidden_rows" | "hidden_columns">> | undefined): GridAxes {
  const rows = new Map<number, number>();
  for (const [row, height] of Object.entries(sheet?.row_heights ?? {})) rows.set(Number(row), rowPx(height));
  for (const row of sheet?.hidden_rows ?? []) rows.set(row, 0);
  const columns = new Map<number, number>();
  const put = (letter: string, px: number) => {
    const index = columnIndex(letter);
    if (index !== null) columns.set(index, px);
  };
  for (const [letter, width] of Object.entries(sheet?.column_widths ?? {})) put(letter, width === 0 ? 0 : columnPx(width));
  for (const letter of sheet?.hidden_columns ?? []) put(letter, 0);
  return { rows: new Axis(MAX_ROW, ROW_HEIGHT, rows), columns: new Axis(MAX_COLUMN, DEFAULT_COLUMN_PX, columns) };
}

/** Number of frozen leading rows and columns of a sheet. */
export function frozenCounts(sheet: Pick<SheetInfo, "freeze_panes"> | undefined): { rows: number; columns: number } {
  const cell = parseCellName(sheet?.freeze_panes ?? "");
  return cell ? { rows: cell.row - 1, columns: cell.col - 1 } : { rows: 0, columns: 0 };
}

/** A merged range as drawn in the rendered part of the grid. */
export interface MergeSpan {
  /** The cell holding the value (possibly above the rendered rows). */
  anchor: CellPos;
  rowSpan: number;
  colSpan: number;
  /** Set when frozen panes cut the merge: first row and column of this piece. */
  piece?: CellPos;
}

/**
 * How merges appear in the rendered cells, keyed by {@link cellName}: a
 * {@link MergeSpan} for the cell that draws the merge (its first rendered one) and null
 * for the cells it covers. `rowPanes` and `columnPanes` list the rendered rows/columns
 * of each pane (frozen, scrolling); every pane draws its own piece of a merge.
 */
export function mergeLayout(
  merges: readonly CellRange[],
  rowPanes: readonly (readonly number[])[],
  columnPanes: readonly (readonly number[])[],
): Map<string, MergeSpan | null> {
  const out = new Map<string, MergeSpan | null>();
  const pieces = (panes: readonly (readonly number[])[], from: number, to: number) =>
    panes
      .filter((pane) => pane.length > 0 && pane[0]! <= to && pane[pane.length - 1]! >= from)
      .map((pane) => pane.filter((index) => index >= from && index <= to))
      .filter((piece) => piece.length > 0);
  for (const merge of merges) {
    const rowPieces = pieces(rowPanes, merge.top, merge.bottom);
    const columnPieces = rowPieces.length ? pieces(columnPanes, merge.left, merge.right) : [];
    const split = rowPieces.length * columnPieces.length > 1;
    for (const rows of rowPieces) {
      for (const columns of columnPieces) {
        for (const row of rows) for (const col of columns) out.set(cellName({ row, col }), null);
        const first = { row: rows[0]!, col: columns[0]! };
        out.set(cellName(first), {
          anchor: { row: merge.top, col: merge.left },
          rowSpan: rows.length,
          colSpan: columns.length,
          ...(split ? { piece: first } : {}),
        });
      }
    }
  }
  return out;
}

/**
 * First and last (inclusive) row to render below `frozen` frozen rows for a scroll
 * position; `overscan` more visible rows are added at both ends.
 */
export function visibleRows(
  axis: Axis,
  scrollTop: number,
  viewportHeight: number,
  rows: number,
  frozen = 0,
  overscan = 10,
): { first: number; last: number } {
  const low = Math.min(frozen + 1, Math.max(rows, 1));
  const top = axis.at(scrollTop + axis.offset(frozen + 1), rows);
  const bottom = axis.at(Math.max(scrollTop + viewportHeight - 1, 0), rows);
  const first = Math.max(axis.step(top, -overscan, rows), low);
  return { first, last: Math.max(axis.step(bottom, overscan, rows), first) };
}

/** Height in CSS px of a row whose height is given in points; 0 (hidden) for zero. */
export function rowPx(points: number): number {
  if (!Number.isFinite(points)) return ROW_HEIGHT;
  return points <= 0 ? 0 : clamp(Math.round(points * PX_PER_POINT), MIN_ROW_PX, MAX_ROW_PX);
}

/** Height in points (two decimals) of a row `px` CSS px high. */
export function rowPoints(px: number): number {
  return Math.min(Math.round((clamp(px, MIN_ROW_PX, MAX_ROW_PX) / PX_PER_POINT) * 100) / 100, 409);
}

/** Width in CSS px of a column whose width is given in characters (Excel units). */
export function columnPx(widthChars: number | undefined): number {
  if (widthChars === undefined || !Number.isFinite(widthChars) || widthChars <= 0) return DEFAULT_COLUMN_PX;
  return clamp(Math.round(widthChars * 7 + 5), MIN_COLUMN_PX, MAX_COLUMN_PX);
}

/** Width in characters (Excel units, two decimals) of a column `px` CSS px wide. */
export function columnChars(px: number): number {
  return Math.round(((clamp(px, MIN_COLUMN_PX, MAX_COLUMN_PX) - 5) / 7) * 100) / 100;
}

/** A value accepted by the `set_cell` edit operation. */
export type CellValue = string | number | boolean | null;

const NUMBER_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

/**
 * Turn the text typed into a cell into the value written with `set_cell`:
 * empty → null (clear), `=...` → formula, numbers → number (`12%` → 0.12,
 * thousands separators allowed), `TRUE`/`FALSE` → boolean, a leading `'` keeps the
 * rest as literal text, anything else → text.
 */
export function parseInput(text: string): CellValue {
  if (text === "") return null;
  if (text.startsWith("'")) return text.slice(1);
  if (text.startsWith("=") && text.length > 1) return text;
  const trimmed = text.trim();
  const upper = trimmed.toUpperCase();
  if (upper === "TRUE") return true;
  if (upper === "FALSE") return false;
  const percent = trimmed.endsWith("%");
  const plain = (percent ? trimmed.slice(0, -1) : trimmed).replace(/,(?=\d{3}(\D|$))/g, "");
  if (NUMBER_RE.test(plain)) {
    const value = Number(plain);
    if (Number.isFinite(value)) return percent ? value / 100 : value;
  }
  return text;
}

/** The text shown in the formula bar / cell editor for a cell (formula or raw value). */
export function editText(cell: CellData | undefined): string {
  if (!cell) return "";
  if (cell.formula) return cell.formula;
  const { value } = cell;
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "TRUE" : "FALSE";
  if (typeof value === "string" && cell.type === "string" && (value.startsWith("=") || parseInput(value) !== value)) {
    // Text that would be read back as a number/formula/boolean keeps its quote.
    return `'${value}`;
  }
  return String(value);
}

function decimalsOf(format: string): number | null {
  const match = /0(?:\.(0+))?/.exec(format);
  if (!match) return null;
  return match[1]?.length ?? 0;
}

/** Format a number for display, honouring simple number formats (`0.00`, `#,##0`, `0%`). */
export function formatNumber(value: number, format = "General"): string {
  const fmt = format.split(";")[0] ?? "General";
  if (fmt !== "General" && !/[yYmMdDhHsS@]/.test(fmt.replace(/"[^"]*"/g, ""))) {
    const percent = fmt.includes("%");
    const decimals = decimalsOf(fmt);
    if (decimals !== null) {
      const scaled = percent ? value * 100 : value;
      const grouped = fmt.includes(",");
      const prefix = /^"([^"]*)"/.exec(fmt)?.[1] ?? "";
      const text = Math.abs(scaled).toLocaleString("en-US", {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
        useGrouping: grouped,
      });
      const sign = scaled < 0 && /[1-9]/.test(text) ? "-" : "";
      return `${sign}${prefix}${text}${percent ? "%" : ""}`;
    }
  }
  if (Number.isInteger(value)) return String(value);
  const text = Number(value.toPrecision(10)).toString();
  return text;
}

/** The text a grid cell shows (formula results and simple number formats applied). */
export function displayText(cell: CellData | undefined): string {
  if (!cell) return "";
  const { value } = cell;
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "TRUE" : "FALSE";
  if (typeof value === "number") return formatNumber(value, cell.number_format ?? "General");
  if (cell.type === "date" || /^\d{4}-\d{2}-\d{2}T00:00:00$/.test(value)) {
    return value.replace(/T00:00:00$/, "").replace("T", " ");
  }
  return value;
}

/** The explicit alignment of a cell the toolbar can show; null for the default. */
export function alignmentOf(cell: CellData | undefined): Alignment | null {
  const value = cell?.horizontal;
  return value === "left" || value === "center" || value === "right" ? value : null;
}

/** Whether a cell's text is right-aligned: explicitly, else numbers and dates (as in Excel). */
export function alignsRight(cell: CellData | undefined): boolean {
  if (!cell) return false;
  const explicit = alignmentOf(cell);
  if (explicit) return explicit === "right";
  return typeof cell.value === "number" || cell.type === "date";
}

/** CSS colour of an ARGB/RGB hex fill such as `FFFFFF00`; null when not usable. */
export function fillCss(argb: string | null | undefined): string | null {
  if (!argb || !/^([0-9A-Fa-f]{2})?[0-9A-Fa-f]{6}$/.test(argb)) return null;
  return `#${argb.slice(-6).toUpperCase()}`;
}

/**
 * The edit operation that writes `text` into `pos` of sheet `sheet`, or null when the
 * text equals what the cell already holds (nothing to do).
 */
export function writeOperation(sheet: number, pos: CellPos, text: string, current: CellData | undefined): EditOperation | null {
  if (text === editText(current)) return null;
  return { op: "set_cell", params: { sheet, cell: cellName(pos), value: parseInput(text) } };
}

/**
 * The edit operation that clears the values of `range` (formatting kept); null when
 * already empty. Whole rows/columns are cut to `used`, the extent of the used range.
 */
export function clearOperation(
  sheet: number,
  selected: CellRange,
  cells: ReadonlyMap<string, CellData>,
  used?: { rows: number; columns: number },
): EditOperation | null {
  const range = { ...selected };
  let any = false;
  if (range.bottom === MAX_ROW || range.right === MAX_COLUMN) {
    range.bottom = Math.min(range.bottom, used?.rows ?? 0);
    range.right = Math.min(range.right, used?.columns ?? 0);
    if (range.bottom < range.top || range.right < range.left) return null;
    any = true; // rows further down may not be loaded, so leave the check to the server
  }
  for (const cell of cells.values()) {
    if (cell.type !== "blank" && inRange(range, { row: cell.row, col: cell.column })) {
      any = true;
      break;
    }
  }
  if (!any) return null;
  if (rangeSize(range) === 1) {
    return { op: "set_cell", params: { sheet, cell: rangeName(range), value: null } };
  }
  return { op: "clear_range", params: { sheet, range: rangeName(range) } };
}

/** Sheets shown as tabs: visible ones (all sheets when none is visible). */
export function visibleSheets(sheets: readonly SheetInfo[]): SheetInfo[] {
  const shown = sheets.filter((s) => s.state === "visible");
  return shown.length ? shown : [...sheets];
}

/** Longest sheet name. */
export const MAX_SHEET_NAME = 31;

/** Why `name` cannot be used for a sheet (a message for the user), or null when it can. */
export function sheetNameError(name: string, sheets: readonly SheetInfo[], ignoreIndex?: number): string | null {
  if (name.trim() === "") return "工作表名稱不可空白";
  if ([...name].length > MAX_SHEET_NAME) return `工作表名稱最多 ${MAX_SHEET_NAME} 個字元`;
  if (/[[\]:*?/\\]/.test(name)) return "工作表名稱不可包含 [ ] : * ? / \\";
  if (name.startsWith("'") || name.endsWith("'")) return "工作表名稱不可以單引號開頭或結尾";
  const lower = name.toLowerCase();
  if (sheets.some((s) => s.index !== ignoreIndex && s.name.toLowerCase() === lower)) return `已有名為「${name}」的工作表`;
  return null;
}

/** The first free name `工作表1`, `工作表2`, ... for a new sheet. */
export function newSheetName(sheets: readonly SheetInfo[]): string {
  for (let n = 1; ; n++) {
    const name = `工作表${n}`;
    if (!sheetNameError(name, sheets)) return name;
  }
}

/** The first free name `<name> (2)`, `<name> (3)`, ... for a copy (shortened to fit). */
export function copySheetName(name: string, sheets: readonly SheetInfo[]): string {
  for (let n = 2; ; n++) {
    const suffix = ` (${n})`;
    const copy = [...name].slice(0, MAX_SHEET_NAME - suffix.length).join("") + suffix;
    if (!sheetNameError(copy, sheets)) return copy;
  }
}

/**
 * The position sheet `index` takes when moved one tab left (-1) or right (1), stepping
 * over hidden sheets; null at the end of the tabs.
 */
export function movedSheetIndex(sheets: readonly SheetInfo[], index: number, step: -1 | 1): number | null {
  const shown = visibleSheets(sheets);
  const at = shown.findIndex((s) => s.index === index);
  return at < 0 ? null : (shown[at + step]?.index ?? null);
}

/** Alignments offered by the toolbar. */
export type Alignment = "left" | "center" | "right";

/** Number formats offered by the toolbar: format code and label. */
export const NUMBER_FORMATS: readonly { code: string; label: string }[] = [
  { code: "General", label: "通用格式" },
  { code: "0", label: "整數 (0)" },
  { code: "0.00", label: "數值 (0.00)" },
  { code: "#,##0", label: "千分位 (#,##0)" },
  { code: "#,##0.00", label: "千分位 (#,##0.00)" },
  { code: "0%", label: "百分比 (0%)" },
  { code: "0.00%", label: "百分比 (0.00%)" },
  { code: '"$"#,##0.00', label: "貨幣 ($#,##0.00)" },
  { code: "yyyy-mm-dd", label: "日期 (yyyy-mm-dd)" },
  { code: "@", label: "文字 (@)" },
];

/** A formatting change of the toolbar. */
export type FormatChange =
  | { kind: "bold" | "italic"; on: boolean }
  | { kind: "fill"; color: string | null }
  | { kind: "align"; align: Alignment | null }
  | { kind: "number"; code: string };

/** The edit operation that applies `change` to `range` of sheet `sheet`. */
export function formatOperation(sheet: number, range: CellRange, change: FormatChange): EditOperation {
  const target = { sheet, range: rangeName(range) };
  switch (change.kind) {
    case "bold":
      return { op: "set_font", params: { ...target, bold: change.on } };
    case "italic":
      return { op: "set_font", params: { ...target, italic: change.on } };
    case "fill":
      return { op: "set_fill", params: { ...target, color: change.color?.replace("#", "").toUpperCase() ?? null } };
    case "align":
      return { op: "set_alignment", params: { ...target, horizontal: change.align ?? "general" } };
    case "number":
      return { op: "set_number_format", params: { ...target, format: change.code } };
  }
}

/** Most operations one `/edit` request may carry. */
const MAX_OPERATIONS = 100;

/**
 * Operations that set column `col` to `px` CSS px wide — together with every selected
 * column when `col` is one of several whole selected columns (as in Excel).
 */
export function columnWidthOperations(sheet: number, col: number, px: number, selection: SheetSelection): EditOperation[] {
  const range = rangeOf(selection);
  const all = selection.span === "cols" && col >= range.left && col <= range.right && range.right - range.left < MAX_OPERATIONS;
  const [first, last] = all ? [range.left, range.right] : [col, col];
  const width = columnChars(px);
  return Array.from({ length: last - first + 1 }, (_, i) => ({
    op: "set_column_width",
    params: { sheet, column: columnLetter(first + i), width },
  }));
}

/**
 * Operations that make row `row` `px` CSS px high — together with every selected row
 * when `row` is one of several whole selected rows.
 */
export function rowHeightOperations(sheet: number, row: number, px: number, selection: SheetSelection): EditOperation[] {
  const range = rangeOf(selection);
  const all = selection.span === "rows" && row >= range.top && row <= range.bottom && range.bottom - range.top < MAX_OPERATIONS;
  const [first, last] = all ? [range.top, range.bottom] : [row, row];
  const height = rowPoints(px);
  return Array.from({ length: last - first + 1 }, (_, i) => ({ op: "set_row_height", params: { sheet, row: first + i, height } }));
}

/** Most rows hidden at once (each one is stored in the file). */
export const MAX_HIDE_ROWS = 10_000;

/** The operation that hides or shows rows/columns `first`..`last`. */
export function hiddenOperation(sheet: number, axis: "rows" | "cols", first: number, last: number, hidden: boolean): EditOperation {
  const span = axis === "rows" ? [first, last] : [columnLetter(first), columnLetter(last)];
  return { op: "set_hidden", params: { sheet, [axis]: span, hidden } };
}

/**
 * The first cell left unfrozen when freezing at a selection: rows above and columns
 * left of its top-left cell stay in view (only rows for whole selected rows, only
 * columns for whole columns). Null when nothing would be frozen.
 */
export function freezeCell(range: CellRange): string | null {
  const cell = cellName({ row: range.top, col: range.left });
  return cell === "A1" ? null : cell;
}

/** Most rows / columns one insert or delete operation accepts. */
const MAX_SHIFT = { rows: 10_000, cols: 1_000 } as const;

/**
 * Operations that insert blank rows/columns before `range`, or delete the rows/columns
 * it covers: as many as the range has. Null when that needs more than one request.
 */
export function structureOperations(
  sheet: number,
  action: "insert" | "delete",
  axis: "rows" | "cols",
  range: CellRange,
): EditOperation[] | null {
  const [first, last] = axis === "rows" ? [range.top, range.bottom] : [range.left, range.right];
  const at = axis === "rows" ? first : columnLetter(first);
  const out: EditOperation[] = [];
  for (let left = last - first + 1; left > 0; left -= MAX_SHIFT[axis]) {
    if (out.length === MAX_OPERATIONS) return null;
    out.push({ op: `${action}_${axis}`, params: { sheet, at, amount: Math.min(left, MAX_SHIFT[axis]) } });
  }
  return out;
}

/**
 * The operation of the merge button: split the merged cells the selection touches, or
 * merge the selection when it touches none. Null for one cell or whole rows/columns.
 */
export function mergeOperation(sheet: number, selection: SheetSelection, merges: readonly CellRange[]): EditOperation | null {
  const range = selectedRange(selection, merges);
  if (merges.some((merge) => intersects(merge, range))) {
    // Always both corners: the operation takes no `B:D` or `2:4`.
    const corners = [cellName({ row: range.top, col: range.left }), cellName({ row: range.bottom, col: range.right })];
    return { op: "unmerge_cells", params: { sheet, range: corners.join(":") } };
  }
  if (selection.span || rangeSize(range) < 2) return null;
  return { op: "merge_cells", params: { sheet, range: rangeName(range) } };
}

/** Whether merging `range` drops values: loaded non-empty cells besides the top-left one. */
export function mergeLosesValues(range: CellRange, cells: ReadonlyMap<string, CellData>): boolean {
  for (const cell of cells.values()) {
    if (cell.type === "blank" || (cell.row === range.top && cell.column === range.left)) continue;
    if (inRange(range, { row: cell.row, col: cell.column })) return true;
  }
  return false;
}
