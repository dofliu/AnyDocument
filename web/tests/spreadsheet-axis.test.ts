import { describe, expect, it } from "vitest";
import { Axis } from "../src/spreadsheet-axis";

describe("Axis", () => {
  // Sizes: 24, 24, 0, 0, 48, 10, 24, ...
  const axis = new Axis(1_048_576, 24, new Map([[5, 48], [3, 0], [4, 0], [6, 10], [7, 24], [0, 5]]));

  it("places items of unequal size", () => {
    expect([1, 2, 3, 4, 5, 6, 7, 8].map((i) => axis.offset(i))).toEqual([0, 24, 48, 48, 48, 96, 106, 130]);
    expect([axis.size(1), axis.size(5), axis.size(7)]).toEqual([24, 48, 24]);
    expect([axis.isHidden(3), axis.isHidden(5)]).toEqual([true, false]);
    expect(axis.offset(1_048_577)).toBe(1_048_576 * 24 - 48 + 24 - 14);
  });

  it("finds the visible item at a distance", () => {
    expect([-5, 0, 23, 24, 47, 48, 95, 96, 105, 106].map((px) => axis.at(px))).toEqual([1, 1, 1, 2, 2, 5, 5, 6, 6, 7]);
    expect(axis.at(1e9)).toBe(1_048_576);
    expect(axis.at(1e9, 4)).toBe(2); // 3 and 4 are hidden
    for (const i of [1, 2, 5, 6, 7, 500, 900_000]) expect(axis.at(axis.offset(i))).toBe(i);
  });

  it("steps over hidden items and stops at the last visible one", () => {
    expect(axis.step(2, 1)).toBe(5);
    expect(axis.step(5, -1)).toBe(2);
    expect(axis.step(2, 3)).toBe(7);
    expect(axis.step(1, -1)).toBe(1);
    expect(axis.step(2, 5, 4)).toBe(2);
    expect(axis.step(3, 0)).toBe(3);
    expect(axis.first()).toBe(1);
    expect(new Axis(5, 24, new Map([[1, 0], [2, 0]])).first()).toBe(3);
    expect(new Axis(2, 24, new Map([[1, 0], [2, 0]])).first()).toBe(1);
    expect(axis.visible(1, 6)).toEqual([1, 2, 5, 6]);
  });

  it("finds hidden items in or next to a range", () => {
    expect(axis.hiddenNear(2, 2)).toEqual({ first: 3, last: 4, count: 2 });
    expect(axis.hiddenNear(5, 9)).toEqual({ first: 3, last: 4, count: 2 });
    expect(axis.hiddenNear(3, 3)).toEqual({ first: 3, last: 4, count: 2 });
    expect(axis.hiddenNear(1, 1)).toBeNull();
    expect(axis.hiddenNear(6, 1_048_576)).toBeNull();
  });

  it("copies itself with one size changed", () => {
    const changed = axis.resized(1, 100);
    expect([changed.offset(2), changed.offset(6)]).toEqual([100, 172]);
    expect(axis.offset(2)).toBe(24);
  });
});
