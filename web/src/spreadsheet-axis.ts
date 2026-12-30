/**
 * Geometry of the rows or columns of the spreadsheet grid (T113e): positions of items
 * of unequal size, hidden items and stepping over them. Only the items that differ from
 * the default size are stored, so an axis can span all 1,048,576 rows. Free of DOM
 * access so it is unit-tested directly.
 */

export class Axis {
  /** Number of items (1-based indices `1..count`). */
  readonly count: number;
  readonly defaultPx: number;
  /** Indices that differ from the default, ascending, with the sum of the differences up to each. */
  private readonly indices: number[];
  private readonly sums: number[] = [];
  private readonly sizes: Map<number, number>;

  /** `sizes` holds the CSS px of the items that differ from `defaultPx`; 0 means hidden. */
  constructor(count: number, defaultPx: number, sizes: ReadonlyMap<number, number> = new Map()) {
    this.count = count;
    this.defaultPx = defaultPx;
    this.sizes = new Map([...sizes].filter(([index, px]) => index >= 1 && index <= count && px !== defaultPx));
    this.indices = [...this.sizes.keys()].sort((a, b) => a - b);
    let sum = 0;
    for (const index of this.indices) {
      sum += this.sizes.get(index)! - defaultPx;
      this.sums.push(sum);
    }
  }

  /** The same axis with item `index` `px` CSS px large. */
  resized(index: number, px: number): Axis {
    return new Axis(this.count, this.defaultPx, new Map(this.sizes).set(index, px));
  }

  size(index: number): number {
    return this.sizes.get(index) ?? this.defaultPx;
  }

  isHidden(index: number): boolean {
    return this.size(index) === 0;
  }

  /** Distance from the start of the axis to the start of item `index` (`count + 1` gives the total). */
  offset(index: number): number {
    // Number of exceptions before `index`.
    let low = 0;
    let high = this.indices.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (this.indices[middle]! < index) low = middle + 1;
      else high = middle;
    }
    return (index - 1) * this.defaultPx + (low > 0 ? this.sums[low - 1]! : 0);
  }

  /** The visible item at distance `px`, clamped to the visible items of `1..limit`. */
  at(px: number, limit = this.count): number {
    let low = 1;
    let high = Math.max(1, limit);
    // The last item starting at or before `px`; items of size zero start where the next one does.
    while (low < high) {
      const middle = Math.ceil((low + high) / 2);
      if (this.offset(middle) <= px) low = middle;
      else high = middle - 1;
    }
    return this.isHidden(low) ? this.step(low, -1) : low;
  }

  /**
   * Move `delta` visible items from `index`, stopping at the last visible one within
   * `1..limit`; `index` itself when there is none in that direction.
   */
  step(index: number, delta: number, limit = this.count): number {
    const direction = Math.sign(delta);
    let left = Math.abs(delta);
    let found = index;
    for (let i = index + direction; left > 0 && i >= 1 && i <= limit; i += direction) {
      if (this.isHidden(i)) continue;
      found = i;
      left -= 1;
    }
    return found;
  }

  /** First visible item (1 when everything is hidden). */
  first(): number {
    return this.step(0, 1) || 1;
  }

  /** The visible items of `first..last`. */
  visible(first: number, last: number): number[] {
    const out: number[] = [];
    for (let i = Math.max(1, first); i <= Math.min(last, this.count); i++) if (!this.isHidden(i)) out.push(i);
    return out;
  }

  /**
   * First and last hidden item in `first..last` or directly next to it (so that a header
   * beside a hidden run can show it again); null when there is none.
   */
  hiddenNear(first: number, last: number): { first: number; last: number; count: number } | null {
    let low = first;
    let high = last;
    while (low > 1 && this.isHidden(low - 1)) low -= 1;
    while (high < this.count && this.isHidden(high + 1)) high += 1;
    const hidden = this.indices.filter((i) => i >= low && i <= high && this.isHidden(i));
    return hidden.length ? { first: hidden[0]!, last: hidden[hidden.length - 1]!, count: hidden.length } : null;
  }
}
