// V6 (DESIGN.md Sec. 3): lookback-time (T) sweep curve with the T_valid cutoff. Pure series
// builders and scales (unit-tested in lookback.test.ts). No I/O, no DOM.
import type { HeadlineBlock, LookbackNode, ScoredHypothesis } from "../api";
import { FINITE_STATUS } from "./geometry";
import { logScale, type Range } from "./svg";

/** Registry prior bounds of the lookback window: 50 kyr to 10 Myr (data/parameters.yaml). */
export const LOOKBACK_DOMAIN_KYR: Range = [50, 10_000];

export interface SweepPoint {
  tKyr: number;
  /** Fixed-T log10 BF (numerator : denominator) over the verified terms; null if undefined. */
  log10Bf: number | null;
  /** True when either hypothesis breaks the infinite-disk approximation at this T. */
  violated: boolean;
  /** True when the receipt reports a finite Galactic disk at this T. */
  finite: boolean;
  /** Prior quadrature weight of the node (marginalised runs only). */
  priorWeight?: number;
  /** Posterior weight given Earth unreached, per hypothesis (marginalised runs only). */
  posteriorWeight?: { numerator: number; denominator: number };
}

export interface SweepSeries {
  /** Geometry (queue sweep) or "receipt" (Macro Desk). */
  key: string;
  label: string;
  points: SweepPoint[];
}

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/**
 * Per-node diagnostic curve of a lookback-marginalised comparison: at each quadrature node
 * T_k, log10 BF_k = sum over the verified terms of
 * [log10 P(term | numerator, T_k) - log10 P(term | denominator, T_k)].
 *
 * This is the integrand's view, NOT the headline: the marginal Bayes factor is a ratio of
 * prior-weighted sums of likelihoods and is not the average of these values. Returns [] when
 * the receipt carries no per-node grid (a fixed-T run) or the two grids differ.
 */
export function nodeSeries(
  numerator: ScoredHypothesis | null | undefined,
  denominator: ScoredHypothesis | null | undefined,
  verifiedTerms: readonly string[],
): SweepPoint[] {
  const a: LookbackNode[] = numerator?.lookback_marginalization?.per_node ?? [];
  const b: LookbackNode[] = denominator?.lookback_marginalization?.per_node ?? [];
  if (a.length === 0 || a.length !== b.length) return [];
  const out: SweepPoint[] = [];
  for (let k = 0; k < a.length; k++) {
    const na = a[k]!;
    const nb = b[k]!;
    if (Math.abs(na.lookback_gyr - nb.lookback_gyr) > 1e-12 * Math.max(na.lookback_gyr, nb.lookback_gyr)) return [];
    let sum: number | null = 0;
    for (const t of verifiedTerms) {
      const pa = na.log10_p_by_component[t];
      const pb = nb.log10_p_by_component[t];
      if (!finite(pa) || !finite(pb)) {
        sum = null;
        break;
      }
      sum += pa - pb;
    }
    out.push({
      tKyr: na.lookback_gyr * 1e6,
      log10Bf: verifiedTerms.length === 0 ? null : sum,
      violated: na.local_approx === "VIOLATED" || nb.local_approx === "VIOLATED",
      finite: na.local_approx === FINITE_STATUS && nb.local_approx === FINITE_STATUS,
      priorWeight: na.prior_weight,
      posteriorWeight: { numerator: na.posterior_weight, denominator: nb.posterior_weight },
    });
  }
  return out.sort((p, q) => p.tKyr - q.tKyr);
}

/** Verified terms of a headline block (what the per-node curve sums over). */
export function verifiedTerms(headline: Pick<HeadlineBlock, "verified"> | null | undefined): string[] {
  return headline?.verified?.terms ?? [];
}

/** One row of the `lookback_window_t_sweep` Tier-0 job output. */
export interface SweepRow {
  geometry: string;
  lookback_gyr: number;
  hypotheses: Record<string, { local_approx: string }>;
  log10_bf_headline_verified: number | null;
}

/** Group the Tier-0 sweep rows by geometry, sorted by T. */
export function sweepSeries(rows: readonly SweepRow[]): SweepSeries[] {
  const by = new Map<string, SweepPoint[]>();
  for (const r of rows) {
    const states = Object.values(r.hypotheses).map((h) => h.local_approx);
    const list = by.get(r.geometry) ?? [];
    list.push({
      tKyr: r.lookback_gyr * 1e6,
      log10Bf: finite(r.log10_bf_headline_verified) ? r.log10_bf_headline_verified : null,
      violated: states.some((s) => s === "VIOLATED"),
      finite: states.length > 0 && states.every((s) => s === FINITE_STATUS),
    });
    by.set(r.geometry, list);
  }
  return [...by.entries()].map(([key, points]) => ({ key, label: key, points: points.sort((p, q) => p.tKyr - q.tKyr) }));
}

/**
 * Shortest infinite-disk cutoff among the hypotheses [kyr]: the first T at which a front
 * outgrows the 8 kpc validity radius. Null when no hypothesis has one (finite_disk_3d).
 */
export function shortestTValidKyr(values: readonly (number | null | undefined)[]): number | null {
  let best: number | null = null;
  for (const v of values) if (finite(v) && (best === null || v < best)) best = v;
  return best;
}

/** T axis: log10 over the registry prior bounds, widened only if a point lies outside. */
export function lookbackDomainKyr(points: readonly SweepPoint[]): Range {
  let [lo, hi] = LOOKBACK_DOMAIN_KYR;
  for (const p of points) {
    if (p.tKyr > 0 && p.tKyr < lo) lo = p.tKyr;
    if (p.tKyr > hi) hi = p.tKyr;
  }
  return [lo, hi];
}

/**
 * Symmetric log10 BF axis around 0. Never tighter than +-0.6, so the Jeffreys null band
 * (|log10 BF| < 0.5) is always fully visible and a tiny wiggle is never magnified into a
 * dramatic-looking curve.
 */
export function bfAxisHalfRange(points: readonly SweepPoint[]): number {
  let max = 0;
  for (const p of points) if (finite(p.log10Bf)) max = Math.max(max, Math.abs(p.log10Bf));
  return Math.max(0.6, max * 1.15);
}

export function tScale(domainKyr: Range, range: Range): (tKyr: number) => number {
  return logScale(domainKyr, range);
}

/** "50 kyr", "1 Myr", "10 Myr" axis labels. */
export function fmtTKyr(kyr: number): string {
  return kyr >= 1000 ? `${Number((kyr / 1000).toPrecision(3))} Myr` : `${Number(kyr.toPrecision(3))} kyr`;
}

/** Ticks at 50 kyr, 100 kyr, 1 Myr, 10 Myr (and any decade inside a wider domain). */
export function tTicksKyr(domainKyr: Range): number[] {
  const out = new Set<number>([domainKyr[0], domainKyr[1]]);
  for (let e = Math.ceil(Math.log10(domainKyr[0])); e <= Math.floor(Math.log10(domainKyr[1])); e++) out.add(10 ** e);
  return [...out].sort((a, b) => a - b);
}

/** Spread of a fixed-T curve: min, max and the T where |log10 BF| peaks. */
export function sweepSummary(points: readonly SweepPoint[]): { min: number; max: number; peakTKyr: number; nViolated: number } | null {
  const ok = points.filter((p): p is SweepPoint & { log10Bf: number } => finite(p.log10Bf));
  if (ok.length === 0) return null;
  let peak = ok[0]!;
  for (const p of ok) if (Math.abs(p.log10Bf) > Math.abs(peak.log10Bf)) peak = p;
  return {
    min: Math.min(...ok.map((p) => p.log10Bf)),
    max: Math.max(...ok.map((p) => p.log10Bf)),
    peakTKyr: peak.tKyr,
    nViolated: points.filter((p) => p.violated).length,
  };
}
