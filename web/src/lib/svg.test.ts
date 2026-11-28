import { describe, expect, it } from "vitest";
import { clamp, clipSegment, decadesWithin, linePath, linearScale, linspace, logScale, px, steppedTicks } from "./svg";

describe("scales", () => {
  it("maps a linear domain onto a range, including descending ranges", () => {
    const s = linearScale([0, 10], [100, 200]);
    expect(s(0)).toBe(100);
    expect(s(5)).toBe(150);
    expect(s(10)).toBe(200);
    const flipped = linearScale([0, 1], [300, 20]); // an SVG y axis
    expect(flipped(0)).toBe(300);
    expect(flipped(1)).toBe(20);
    expect(flipped(0.5)).toBe(160);
  });
  it("does not clamp, and survives a degenerate domain", () => {
    expect(linearScale([0, 10], [0, 100])(20)).toBe(200);
    expect(linearScale([3, 3], [0, 100])(3)).toBe(50);
  });
  it("maps decades to equal steps on a log scale", () => {
    const s = logScale([1, 1000], [0, 300]);
    expect(s(1)).toBeCloseTo(0, 9);
    expect(s(10)).toBeCloseTo(100, 9);
    expect(s(100)).toBeCloseTo(200, 9);
    expect(s(1000)).toBeCloseTo(300, 9);
    expect(Number.isNaN(s(0))).toBe(true);
    expect(Number.isNaN(s(-5))).toBe(true);
  });
});

describe("path and tick helpers", () => {
  it("rounds coordinates and clamps values", () => {
    expect(px(1.23456)).toBe(1.23);
    expect(clamp(5, 0, 3)).toBe(3);
    expect(clamp(-1, 0, 3)).toBe(0);
    expect(clamp(2, 0, 3)).toBe(2);
  });
  it("builds a polyline path and breaks it at non-finite points", () => {
    expect(linePath([[0, 0], [10, 5.555], [20, 0]])).toBe("M0 0 L10 5.56 L20 0");
    expect(linePath([[0, 0], [Number.NaN, 1], [20, 0], [30, 1]])).toBe("M0 0 M20 0 L30 1");
    expect(linePath([])).toBe("");
  });
  it("samples evenly, end points included", () => {
    expect(linspace(0, 1, 5)).toEqual([0, 0.25, 0.5, 0.75, 1]);
    expect(linspace(2, 4, 1)).toEqual([2, 4]);
  });
  it("lists the decades inside a domain", () => {
    expect(decadesWithin(1, 1000)).toEqual([1, 10, 100, 1000]);
    expect(decadesWithin(0.02, 5)).toEqual([0.1, 1]);
    expect(decadesWithin(2, 9)).toEqual([]);
  });
  it("steps ticks without floating-point drift", () => {
    expect(steppedTicks(-2.5, 2.5, 0.5)).toEqual([-2.5, -2, -1.5, -1, -0.5, 0, 0.5, 1, 1.5, 2, 2.5]);
    expect(steppedTicks(-0.6, 0.6, 0.5)).toEqual([-0.5, 0, 0.5]);
  });
});

describe("clipSegment", () => {
  it("returns the part of a segment inside the rectangle", () => {
    const seg = clipSegment([-5, 5], [15, 5], 0, 0, 10, 10);
    expect(seg).toEqual([
      [0, 5],
      [10, 5],
    ]);
  });
  it("clips a diagonal that crosses two edges", () => {
    const seg = clipSegment([0, -5], [10, 5], 0, 0, 10, 10)!;
    expect(seg[0][0]).toBeCloseTo(5, 9);
    expect(seg[0][1]).toBeCloseTo(0, 9);
    expect(seg[1][0]).toBeCloseTo(10, 9);
    expect(seg[1][1]).toBeCloseTo(5, 9);
  });
  it("returns null for a segment that misses the rectangle", () => {
    expect(clipSegment([-5, 20], [15, 20], 0, 0, 10, 10)).toBeNull();
    expect(clipSegment([20, 0], [30, 10], 0, 0, 10, 10)).toBeNull();
  });
  it("keeps a segment that is already inside", () => {
    expect(clipSegment([2, 2], [8, 8], 0, 0, 10, 10)).toEqual([
      [2, 2],
      [8, 8],
    ]);
  });
});
