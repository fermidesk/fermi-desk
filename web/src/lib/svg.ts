// Shared scale and path helpers for the native-SVG charts (DESIGN.md Sec. 1, law 3: no
// charting library). Pure functions, unit-tested in svg.test.ts. No I/O, no DOM.

export type Range = readonly [number, number];
export type Point = readonly [number, number];

/** Affine map of `domain` onto `range` (either may be descending). Not clamped. */
export function linearScale(domain: Range, range: Range): (v: number) => number {
  const [d0, d1] = domain;
  const [r0, r1] = range;
  const span = d1 - d0;
  if (span === 0) return () => (r0 + r1) / 2;
  return (v) => r0 + ((v - d0) / span) * (r1 - r0);
}

/** log10 map of a strictly positive `domain` onto `range`. Non-positive input gives NaN. */
export function logScale(domain: Range, range: Range): (v: number) => number {
  const lo = Math.log10(domain[0]);
  const hi = Math.log10(domain[1]);
  const lin = linearScale([lo, hi], range);
  return (v) => (v > 0 ? lin(Math.log10(v)) : Number.NaN);
}

export function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

/** Coordinate rounded for compact, stable SVG attributes. */
export function px(v: number): number {
  return Math.round(v * 100) / 100;
}

/** "M x y L x y ..." through the finite points; a gap (non-finite point) starts a new subpath. */
export function linePath(points: readonly Point[]): string {
  let out = "";
  let pen = false;
  for (const [x, y] of points) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) {
      pen = false;
      continue;
    }
    out += `${pen ? "L" : "M"}${px(x)} ${px(y)} `;
    pen = true;
  }
  return out.trim();
}

/** `n` evenly spaced values from `lo` to `hi` inclusive (n >= 2). */
export function linspace(lo: number, hi: number, n: number): number[] {
  const m = Math.max(2, Math.floor(n));
  return Array.from({ length: m }, (_, i) => lo + ((hi - lo) * i) / (m - 1));
}

/** Decade ticks 10^e with lo <= 10^e <= hi (tolerant of floating-point edges). */
export function decadesWithin(lo: number, hi: number): number[] {
  const out: number[] = [];
  const eps = 1e-9;
  for (let e = Math.ceil(Math.log10(lo) - eps); e <= Math.floor(Math.log10(hi) + eps); e++) out.push(10 ** e);
  return out;
}

/** Evenly stepped ticks covering [lo, hi] at a fixed step (e.g. 0.5 on a log10 BF axis). */
export function steppedTicks(lo: number, hi: number, step: number): number[] {
  const out: number[] = [];
  const start = Math.ceil(lo / step - 1e-9);
  const end = Math.floor(hi / step + 1e-9);
  for (let i = start; i <= end; i++) out.push(Number((i * step).toFixed(10)));
  return out;
}

/**
 * Clip the segment a-b to the axis-aligned rectangle [x0, x1] x [y0, y1] (Liang-Barsky).
 * Returns null when the segment misses the rectangle entirely.
 */
export function clipSegment(a: Point, b: Point, x0: number, y0: number, x1: number, y1: number): [Point, Point] | null {
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  let t0 = 0;
  let t1 = 1;
  const edges: [number, number][] = [
    [-dx, a[0] - x0],
    [dx, x1 - a[0]],
    [-dy, a[1] - y0],
    [dy, y1 - a[1]],
  ];
  for (const [p, q] of edges) {
    if (p === 0) {
      if (q < 0) return null;
      continue;
    }
    const r = q / p;
    if (p < 0) {
      if (r > t1) return null;
      if (r > t0) t0 = r;
    } else {
      if (r < t0) return null;
      if (r < t1) t1 = r;
    }
  }
  return [
    [a[0] + t0 * dx, a[1] + t0 * dy],
    [a[0] + t1 * dx, a[1] + t1 * dy],
  ];
}
