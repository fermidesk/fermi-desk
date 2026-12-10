// V9 (DESIGN.md Sec. 3): BOED priority scatter (effort hours vs expected EIG bits). Pure
// extraction and layout helpers (unit-tested in boed.test.ts). No I/O, no DOM.
import type { Tier1Job } from "../api";
import { clipSegment, decadesWithin, type Point, type Range } from "./svg";

/**
 * Effort of one job in hours: CPU time plus reviewer time. This is the denominator of the
 * queue's utility score (bits / hour), so expected bits / effort reproduces `utility_score`.
 */
export function effortHours(job: Pick<Tier1Job, "est_cpu_seconds" | "est_reviewer_minutes">): number {
  return job.est_cpu_seconds / 3600 + job.est_reviewer_minutes / 60;
}

export interface Realized {
  /** Realized information under the SAME definition as the registered prediction [bits]. */
  bits: number;
  /** What the value is, in a few words. */
  basis: string;
}

/**
 * Realized counterpart of a completed job's registered EIG, taken from its linked evidence:
 *
 * - background-field job: the realized EIG of the job's primary radio mode (physical);
 * - WISE control-fields job: the job's own definition evaluated at the realized sample size
 *   (the KL-divergence update of the screen's rate is a different quantity and is never
 *   plotted on this axis).
 *
 * Null for an open job or a completed one without comparable evidence.
 */
export function realizedEig(job: Tier1Job): Realized | null {
  const ev = job.linked_evidence;
  if (!ev || job.status !== "completed") return null;
  if ("kind" in ev) {
    // v0.3.0e: the Gaia DR4 audit claims no bits (no registered prior over DR3 -> DR4
    // revisions); its evidence is a decision and a mirror parity, not a realized EIG.
    if (ev.kind !== "background_field_eig") return null;
    const primary = job.eig_details["radio_mode_primary"];
    const row = ev.comparison.find((r) => r.radio_mode === primary) ?? ev.comparison.find((r) => r.physical);
    return row ? { bits: row.realized_eig_bits, basis: `realized, ${row.radio_mode} (${row.label})` } : null;
  }
  const same = ev.large_n_control_campaign?.realized.same_definition_at_realized_n;
  if (!same) return null;
  return { bits: same.eig_bits, basis: `same definition at realized N = ${same.n_control_stars.toLocaleString("en-US")}` };
}

export interface ScatterPoint {
  jobId: string;
  status: string;
  completed: boolean;
  hours: number;
  /** Registered prediction [bits]. */
  predictedBits: number;
  /** Predicted bits per hour (the queue's ranking key). */
  bitsPerHour: number;
  realized: Realized | null;
  /** 1-based rank by utility among the plotted jobs. */
  rank: number;
}

/** Plottable Tier-1 jobs (positive effort and prediction), ranked by bits per hour. */
export function scatterPoints(jobs: readonly Tier1Job[]): ScatterPoint[] {
  const pts = jobs
    .map((j) => ({ j, hours: effortHours(j) }))
    .filter(({ j, hours }) => hours > 0 && j.expected_eig_bits > 0 && Number.isFinite(hours))
    .map(({ j, hours }) => ({
      jobId: j.job_id,
      status: j.status,
      completed: j.status === "completed",
      hours,
      predictedBits: j.expected_eig_bits,
      bitsPerHour: j.expected_eig_bits / hours,
      realized: realizedEig(j),
      rank: 0,
    }))
    .sort((a, b) => b.bitsPerHour - a.bitsPerHour);
  pts.forEach((p, i) => (p.rank = i + 1));
  return pts;
}

/** Whole-decade log domain enclosing the values, padded by `pad` decades on each side. */
export function decadeDomain(values: readonly number[], pad = 0): Range {
  const pos = values.filter((v) => v > 0 && Number.isFinite(v));
  if (pos.length === 0) return [0.1, 10];
  const lo = Math.floor(Math.log10(Math.min(...pos)) + 1e-9) - pad;
  let hi = Math.ceil(Math.log10(Math.max(...pos)) - 1e-9) + pad;
  if (hi <= lo) hi = lo + 1;
  return [10 ** lo, 10 ** hi];
}

export interface ScatterDomains {
  hours: Range;
  bits: Range;
}

/** Axis domains covering every predicted and realized value. */
export function scatterDomains(points: readonly ScatterPoint[]): ScatterDomains {
  return {
    hours: decadeDomain(points.map((p) => p.hours)),
    bits: decadeDomain(points.flatMap((p) => [p.predictedBits, ...(p.realized ? [p.realized.bits] : [])])),
  };
}

export interface Contour {
  /** Constant efficiency of this line [bits / hour]. */
  bitsPerHour: number;
  /** End points in DATA coordinates (hours, bits), clipped to the plot domain. */
  a: Point;
  b: Point;
}

/**
 * Iso-efficiency contours bits = rate * hours for each decade of `rate` that crosses the
 * plot. On log-log axes each is a straight line; it is clipped in log space to the domain.
 */
export function efficiencyContours(d: ScatterDomains): Contour[] {
  const [h0, h1] = d.hours;
  const [b0, b1] = d.bits;
  const out: Contour[] = [];
  for (const rate of decadesWithin(b0 / h1, b1 / h0)) {
    const seg = clipSegment(
      [Math.log10(h0), Math.log10(rate * h0)],
      [Math.log10(h1), Math.log10(rate * h1)],
      Math.log10(h0),
      Math.log10(b0),
      Math.log10(h1),
      Math.log10(b1),
    );
    if (!seg) continue;
    const [a, b] = seg;
    if (Math.abs(a[0] - b[0]) < 1e-9 && Math.abs(a[1] - b[1]) < 1e-9) continue; // touches a corner only
    out.push({ bitsPerHour: rate, a: [10 ** a[0], 10 ** a[1]], b: [10 ** b[0], 10 ** b[1]] });
  }
  return out;
}

/** "5 h", "3.2 h". */
export function fmtHours(h: number): string {
  return `${Number(h.toPrecision(2))} h`;
}

/** "1.06", "0.0145", "0.00235". */
export function fmtEig(bits: number): string {
  if (!Number.isFinite(bits)) return "—";
  return bits >= 1e-4 ? String(Number(bits.toPrecision(3))) : bits.toExponential(1);
}

/** "0.1 bits/hr", "1e-3 bits/hr". */
export function fmtRate(rate: number): string {
  const e = Math.round(Math.log10(rate));
  return `${Math.abs(e) <= 2 ? String(10 ** e) : `1e${e}`} bits/hr`;
}

/** Realized / predicted as a percentage, e.g. "16%" or "1.6%". */
export function realizedShare(p: ScatterPoint): string | null {
  if (!p.realized || !(p.predictedBits > 0)) return null;
  const share = (100 * p.realized.bits) / p.predictedBits;
  return `${Number(share.toPrecision(2))}%`;
}

/** One line per job for the legend / accessible description. */
export function pointSummary(p: ScatterPoint): string {
  const base = `${p.jobId}: ${fmtEig(p.predictedBits)} bits predicted over ${fmtHours(p.hours)} (${fmtEig(p.bitsPerHour)} bits/hr)`;
  if (!p.completed) return `${base} — ${p.status}`;
  if (!p.realized) return `${base} — completed`;
  return `${base} — completed: ${fmtEig(p.realized.bits)} bits realized (${realizedShare(p)} of the prediction; ${p.realized.basis})`;
}
