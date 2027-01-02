/**
 * Copy, cut and paste of the spreadsheet view (T113f-T113h), free of DOM access: cells as tab
 * separated text (the clipboard format shared by spreadsheet applications), and the
 * `set_range` operations that paste them. Within a document the server also copies their
 * formatting (`copy_formats`). Cut cells are moved by the server (`move_range`).
 *
 * Copied cells are also remembered in this module, because text carries neither formulas
 * nor types. The clipboard gets the id of the remembered copy ({@link CLIP_TYPE}), so
 * something copied elsewhere in the meantime is never mistaken for it.
 */

import type { CellData, EditHistory, EditOperation } from "./api";
import {
  cellName,
  displayText,
  intersects,
  MAX_COLUMN,
  MAX_ROW,
  parseInput,
  rangeName,
  rangeSize,
  type CellPos,
  type CellRange,
  type CellValue,
} from "./spreadsheet-model";

/** Clipboard type that holds {@link Clip.id}. */
export const CLIP_TYPE = "application/x-anydoc-clip";
/** Most cells copied or pasted at once (the most one `/cells` request returns). */
export const MAX_CLIP_CELLS = 100_000;
/** Most rows one `set_range` operation takes. */
const MAX_RANGE_ROWS = 10_000;

/** A value in the rows of `set_range`: plain, or with the type that JSON lacks. */
export type PasteValue = CellValue | { type: "text" | "date"; value: string };

/** Where the formatting of copied cells is read from when they are pasted. */
export interface FormatSource {
  /** By name, because the position of a sheet changes more often. */
  sheet: string;
  /** Version of the document that the cells were copied from. */
  version: number;
}

/** Copied cells. */
export interface Clip {
  id: string;
  doc: string;
  range: CellRange;
  /** One merged cell was copied: its whole range, while `range` is its top-left cell. */
  merge?: CellRange;
  /** Unset when the formatting cannot be copied (any more). */
  formats?: FormatSource;
  /** What the clipboard holds as text. */
  text: string;
  cells: (CellData | undefined)[][];
  /** The clipboard could only be given the text, so the copy is recognised by it. */
  textOnly: boolean;
}

let remembered: Clip | null = null;

/** Make `clip` the copy that {@link copiedCells} finds. */
export function rememberClip(clip: Clip): void {
  remembered = clip;
}

/** Forget the remembered copy; its text on the clipboard is then like any other text. */
export function forgetClip(): void {
  remembered = null;
}

/**
 * The remembered copy when the clipboard (its {@link CLIP_TYPE} and text) still holds it.
 * With `byText` the text is enough: browsers withhold other types when pasting as plain text.
 */
export function copiedCells(id: string, text: string, byText = false): Clip | null {
  if (!remembered) return null;
  if (id) return id === remembered.id ? remembered : null;
  return (byText || remembered.textOnly) && remembered.text === text.replace(/\r\n?/g, "\n") ? remembered : null;
}

/** Copy the cells of `range`. */
export function makeClip(doc: string, range: CellRange, cells: ReadonlyMap<string, CellData>): Clip {
  const rows: (CellData | undefined)[][] = [];
  for (let row = range.top; row <= range.bottom; row++) {
    const line: (CellData | undefined)[] = [];
    for (let col = range.left; col <= range.right; col++) line.push(cells.get(cellName({ row, col })));
    rows.push(line);
  }
  const text = toTsv(rows.map((line) => line.map(displayText)));
  return { id: `${Date.now()}-${Math.random()}`, doc, range, text, cells: rows, textOnly: false };
}

/** Rows as tab separated text; fields with tabs or line breaks are quoted. */
export function toTsv(rows: readonly (readonly string[])[]): string {
  const field = (value: string) => {
    const text = value.replace(/\r\n?/g, "\n");
    return /[\t\n]|^"/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  };
  return rows.map((row) => row.map(field).join("\t")).join("\n");
}

/**
 * Split tab separated text into rows of equal length. A field in quotes may hold tabs and
 * line breaks; quotes that do not enclose a whole field are ordinary characters. One line
 * break at the end closes the last row.
 */
export function parseTsv(source: string): string[][] {
  const text = source.replace(/\r\n?/g, "\n").replace(/\n$/, "");
  // Sticky: a quoted field, else everything up to the next separator.
  const field = /"((?:[^"]|"")*)"(?=[\t\n]|$)|([^\t\n]*)/y;
  const rows: string[][] = [[]];
  for (let at = 0; ; ) {
    field.lastIndex = at;
    const match = field.exec(text)!;
    rows[rows.length - 1]!.push(match[1]?.replace(/""/g, '"') ?? match[2]!);
    at = field.lastIndex;
    if (at >= text.length) break;
    if (text[at] === "\n") rows.push([]);
    at += 1;
  }
  const width = rows.reduce((most, row) => Math.max(most, row.length), 0);
  return rows.map((row) => [...row, ...Array<string>(width - row.length).fill("")]);
}

/** Characters that a workbook cannot store. */
const CONTROL_RE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g;

/** The value of pasted text: like typed text, except that a leading `'` is kept. */
function textValue(raw: string): PasteValue {
  const text = raw.replace(CONTROL_RE, "");
  return text.startsWith("'") ? text : parseInput(text);
}

/** The value of a copied cell; formulas give their result unless `formulas` is set. */
function cellValue(cell: CellData | undefined, formulas: boolean): PasteValue {
  if (!cell) return null;
  if (cell.formula && formulas) return cell.formula;
  const { value, type } = cell;
  if (typeof value !== "string") return value;
  if (type === "date") return { type, value };
  // Text that the server would take for a formula or an error.
  return type !== "error" && /^[=#]/.test(value) ? { type: "text", value } : value;
}

/** Values to paste. */
export interface PasteBlock {
  rows: PasteValue[][];
  /** The range that the formulas were copied from. */
  source?: CellRange;
  /** The cells to copy the formatting and merged ranges from. */
  formats?: { sheet: string; range: CellRange };
}

/** The values of text copied in another program. */
export function textBlock(text: string): PasteBlock {
  return { rows: parseTsv(text).map((row) => row.map(textValue)) };
}

/**
 * The copied cells to paste into `doc`. Another document, and `valuesOnly`, get results
 * instead of formulas and no formatting.
 */
export function clipBlock(clip: Clip, doc: string, valuesOnly = false): PasteBlock {
  const whole = clip.doc === doc && !valuesOnly;
  let rows = clip.cells.map((row) => row.map((cell) => cellValue(cell, whole)));
  if (!whole) return { rows };
  const range = (clip.formats && clip.merge) ?? clip.range;
  if (range !== clip.range) {
    // The cells covered by a merge are empty.
    const value = rows[0]![0]!;
    rows = Array.from({ length: range.bottom - range.top + 1 }, (_, r) =>
      Array.from({ length: range.right - range.left + 1 }, (_, c) => (r || c ? null : value)),
    );
  }
  return {
    rows,
    ...(clip.cells.some((row) => row.some((cell) => cell?.formula)) && { source: range }),
    ...(clip.formats && { formats: { sheet: clip.formats.sheet, range } }),
  };
}

/** Operations that leave every cell, and the merged ranges, of an existing sheet where they are. */
const KEEPS_PLACES: ReadonlySet<string> = new Set([
  "set_cell",
  "set_range",
  "clear_range",
  "copy_formats",
  "add_sheet",
  "copy_sheet",
  "move_sheet",
  "set_font",
  "set_fill",
  "set_alignment",
  "set_number_format",
  "set_column_width",
  "set_row_height",
  "set_hidden",
  "freeze_panes",
]);

/** Whether the cells copied from `version` are certainly still in the same place. */
export function samePlaces(history: EditHistory, version: number): boolean {
  if (version === history.version) return true;
  for (const steps of [history.undo, history.redo]) {
    const at = steps.findIndex((step) => step.version === version);
    // The steps from there on lie between that version and the current one.
    if (at >= 0) return steps.slice(at).every((step) => step.operations.every((op) => KEEPS_PLACES.has(op)));
  }
  return false;
}

/** Whether pasting into `target` of the sheet named `sheet` leaves other formatting in the copied cells. */
export function overwritesFormats(block: PasteBlock, sheet: string, target: CellRange): boolean {
  if (block.formats?.sheet !== sheet || !intersects(block.formats.range, target)) return false;
  const { top, left } = block.formats.range;
  return (target.top - top) % block.rows.length !== 0 || (target.left - left) % block.rows[0]!.length !== 0;
}

/**
 * The range that pasting `block` at the selected `range` fills: the selection when it
 * holds the block a whole number of times, else the block once from the top-left cell.
 * With `once` (whole rows/columns or one merged cell selected) it is never repeated.
 */
export function pasteRange(block: PasteBlock, range: CellRange, once = false): CellRange {
  const [height, width] = [block.rows.length, block.rows[0]!.length];
  const [rows, columns] = [range.bottom - range.top + 1, range.right - range.left + 1];
  const repeats = !once && rows % height === 0 && columns % width === 0;
  return {
    top: range.top,
    left: range.left,
    bottom: range.top + (repeats ? rows : height) - 1,
    right: range.left + (repeats ? columns : width) - 1,
  };
}

/** Why `block` cannot be pasted into `target` (a message for the user), or null when it can. */
export function pasteProblem(block: PasteBlock, target: CellRange, merges: readonly CellRange[]): string | null {
  if (target.bottom > MAX_ROW || target.right > MAX_COLUMN) return "貼上的內容超出工作表範圍";
  if (rangeSize(target) > MAX_CLIP_CELLS) return `一次最多貼上 ${MAX_CLIP_CELLS.toLocaleString("en-US")} 個儲存格`;
  const [height, width] = [block.rows.length, block.rows[0]!.length];
  for (const merge of merges) {
    if (!intersects(merge, target)) continue;
    if (block.formats) {
      // Merged ranges are replaced as a whole; a single cell may be pasted into one.
      const inside = merge.top >= target.top && merge.bottom <= target.bottom && merge.left >= target.left && merge.right <= target.right;
      const single = rangeSize(target) === 1 && merge.top === target.top && merge.left === target.left;
      if (inside || single) continue;
      return `無法貼上：只會覆蓋合併儲存格 ${rangeName(merge)} 的一部分，請先取消合併`;
    }
    for (let row = Math.max(merge.top, target.top); row <= Math.min(merge.bottom, target.bottom); row++) {
      for (let col = Math.max(merge.left, target.left); col <= Math.min(merge.right, target.right); col++) {
        if (row === merge.top && col === merge.left) continue;
        if (block.rows[(row - target.top) % height]![(col - target.left) % width] !== null) {
          return `無法貼上：內容會落在合併儲存格 ${rangeName(merge)} 內，請先取消合併`;
        }
      }
    }
  }
  return null;
}

/** The operations that write `block`, repeated as needed, into `target` of sheet `sheet`; formatting comes first. */
export function pasteOperations(sheet: number, block: PasteBlock, target: CellRange): EditOperation[] {
  const { rows, source } = block;
  const height = rows.length;
  const across = (target.right - target.left + 1) / rows[0]!.length;
  const total = target.bottom - target.top + 1;
  const out: EditOperation[] = [];
  if (block.formats) {
    const { sheet: from, range } = block.formats;
    out.push({ op: "copy_formats", params: { sheet: from, range: rangeName(range), to: rangeName(target), to_sheet: sheet } });
  }
  for (let done = 0; done < total; ) {
    // Each operation starts a repetition, unless one is too long for an operation.
    const from = done % height;
    const whole = height <= MAX_RANGE_ROWS;
    const count = whole ? Math.min(total - done, Math.floor(MAX_RANGE_ROWS / height) * height) : Math.min(MAX_RANGE_ROWS, height - from);
    out.push({
      op: "set_range",
      params: {
        sheet,
        top_left: cellName({ row: target.top + done, col: target.left }),
        rows: Array.from({ length: count }, (_, i) => {
          const row = rows[(from + i) % height]!;
          return across === 1 ? row : Array.from({ length: across }, () => row).flat();
        }),
        ...(source && {
          source: rangeName(whole ? source : { ...source, top: source.top + from, bottom: source.top + from + count - 1 }),
        }),
      },
    });
    done += count;
  }
  return out;
}

/** Cells to move with the next paste; whole rows/columns reach to the end of the sheet. */
export interface CutCells {
  sheet: number;
  range: CellRange;
}

/** Where `range` is once its top-left cell is at `to`. */
export function movedRange(range: CellRange, to: CellPos): CellRange {
  return { top: to.row, left: to.col, bottom: to.row + range.bottom - range.top, right: to.col + range.right - range.left };
}

/** Why cut cells cannot be moved to `to` (a message for the user), or null when they can. */
export function moveProblem({ range }: CutCells, to: CellPos): string | null {
  if (range.top === 1 && range.bottom === MAX_ROW && to.row !== 1) return "剪下的整欄只能貼到整欄或第 1 列的儲存格";
  if (range.left === 1 && range.right === MAX_COLUMN && to.col !== 1) return "剪下的整列只能貼到整列或 A 欄的儲存格";
  const { bottom, right } = movedRange(range, to);
  return bottom > MAX_ROW || right > MAX_COLUMN ? "貼上的內容超出工作表範圍" : null;
}

/** The operation that moves cut cells to `to` on sheet `sheet`. */
export function moveOperation(cut: CutCells, sheet: number, to: CellPos): EditOperation {
  return {
    op: "move_range",
    params: {
      sheet: cut.sheet,
      range: rangeName(cut.range),
      top_left: cellName(to),
      ...(sheet !== cut.sheet && { to_sheet: sheet }),
    },
  };
}
