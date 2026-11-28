// Formatting and extraction helpers for the large-N WISE W3 centroid false-alarm campaign
// card (v0.2.3b; unit-tested in largeN.test.ts). No I/O, no DOM. Every number shown on the
// card is read from the payload through these functions; nothing is remembered.
import type { LargeNCampaign, LargeNFloorRow, LargeNSampleEval, SigmaKey, SigmaLevelFa } from "../api";

export const SIGMA_KEYS: readonly SigmaKey[] = ["3", "4", "5"];

/** "1,248". */
export function fmtInt(n: number | null | undefined): string {
  return typeof n === "number" && Number.isFinite(n) ? Math.round(n).toLocaleString("en-US") : "—";
}

/** "41/1,248". */
export function fmtCount(fa: Pick<SigmaLevelFa, "n_flagged" | "n_stars">): string {
  return `${fmtInt(fa.n_flagged)}/${fmtInt(fa.n_stars)}`;
}

/** "3.29%" (two decimals: the rates here are a few per cent and below). */
export function fmtRatePct(rate: number | null | undefined, digits = 2): string {
  return typeof rate === "number" && Number.isFinite(rate) ? `${(100 * rate).toFixed(digits)}%` : "—";
}

/** "41/1,248 = 3.29%". */
export function fmtFalseAlarm(fa: Pick<SigmaLevelFa, "n_flagged" | "n_stars" | "rate">): string {
  return `${fmtCount(fa)} = ${fmtRatePct(fa.rate)}`;
}

/** Exact 95% Clopper-Pearson interval: "[2.37–4.43%]". */
export function fmtInterval(cp: readonly [number, number]): string {
  return `[${(100 * cp[0]).toFixed(2)}–${(100 * cp[1]).toFixed(2)}%]`;
}

/** p-value: "0.448", "0.014", "7.3e-8", "< 1e-300" (never a bare 0 for an underflow). */
export function fmtPValue(p: number | null | undefined): string {
  if (p === null || p === undefined || !Number.isFinite(p)) return "—";
  if (p === 0) return "< 1e-300";
  if (p >= 0.001) return String(Number(p.toPrecision(3)));
  const [mant, exp] = p.toExponential(1).split("e");
  return `${mant}e${Number(exp)}`;
}

/** Registration floor with four decimals and the arcsecond mark: "0.4356″". */
export function fmtFloor(arcsec: number): string {
  return `${arcsec.toFixed(4)}″`;
}

export type SampleKey = "gate1_withheld" | "large_n";

export interface CampaignRow {
  floor: string;
  floorLabel: string;
  sigmaSysArcsec: number;
  sample: SampleKey;
  sampleLabel: string;
  nStars: number;
  /** Count, rate and interval per sigma level. */
  levels: Record<SigmaKey, { count: string; text: string; interval: string; nFlagged: number }>;
  ksP: string;
  maxOffset: string;
  /** True for the primary row: the frozen Gate #1 floor on the large-N sample. */
  primary: boolean;
}

const FLOOR_ORDER = ["locked_gate1", "legacy_baseline", "zero_floor"];

const FLOOR_SHORT: Record<string, string> = {
  locked_gate1: "locked Gate #1 floor (frozen)",
  legacy_baseline: "legacy baseline (Suazo et al. 2024)",
  zero_floor: "no floor (statistical term only)",
};

function evalRow(f: LargeNFloorRow, sample: SampleKey, e: LargeNSampleEval, minAbsB: number): CampaignRow {
  const levels = {} as CampaignRow["levels"];
  for (const k of SIGMA_KEYS) {
    const fa = e.false_alarm[k];
    levels[k] = { count: fmtCount(fa), text: fmtFalseAlarm(fa), interval: fmtInterval(fa.clopper_pearson_95), nFlagged: fa.n_flagged };
  }
  return {
    floor: f.floor,
    floorLabel: FLOOR_SHORT[f.floor] ?? f.label,
    sigmaSysArcsec: f.sigma_sys_arcsec,
    sample,
    sampleLabel: `${sample === "gate1_withheld" ? "Gate #1" : "Large-N"} · n = ${fmtInt(e.n_stars)} · |b| > ${minAbsB.toFixed(0)}°`,
    nStars: e.n_stars,
    levels,
    ksP: fmtPValue(e.ks_rayleigh_p_value),
    maxOffset: e.max_normalized_offset.toFixed(2),
    primary: f.floor === "locked_gate1" && sample === "large_n",
  };
}

/**
 * Side-by-side rows: for each floor (locked, legacy 0.500, zero) the Gate #1 withheld half
 * and then the large-N sample. The locked floor comes first, whatever order the payload uses.
 */
export function campaignRows(c: LargeNCampaign): CampaignRow[] {
  const g = c.gate1_comparison;
  const floors = [...g.floors].sort((a, b) => {
    const ia = FLOOR_ORDER.indexOf(a.floor);
    const ib = FLOOR_ORDER.indexOf(b.floor);
    return (ia < 0 ? FLOOR_ORDER.length : ia) - (ib < 0 ? FLOOR_ORDER.length : ib);
  });
  return floors.flatMap((f) => [
    evalRow(f, "gate1_withheld", f.gate1_withheld, g.samples.gate1_withheld.min_abs_b_cut_deg),
    evalRow(f, "large_n", f.large_n, g.samples.large_n.min_abs_b_cut_deg),
  ]);
}

export function lockedFloor(c: LargeNCampaign): LargeNFloorRow | null {
  return c.gate1_comparison.floors.find((f) => f.floor === "locked_gate1") ?? null;
}

export interface BulkShift {
  lockedArcsec: number;
  freshArcsec: number;
  /** fresh / locked - 1 (e.g. 0.129 for a 13% wider core). */
  fraction: number;
  freshInterval68: [number, number];
}

/**
 * Effect 1 - bulk width: the fresh-sample robust median floor (a DIAGNOSTIC, fitted on the
 * withheld stars themselves and never used as a threshold) against the locked Gate #1 floor.
 */
export function bulkShift(c: LargeNCampaign): BulkShift | null {
  const fresh = c.fresh_sigma_sys.by_estimator_arcsec["robust_median"];
  const locked = c.locked_sigma_sys_arcsec;
  if (typeof fresh !== "number" || !(locked > 0)) return null;
  return { lockedArcsec: locked, freshArcsec: fresh, fraction: fresh / locked - 1, freshInterval68: c.fresh_sigma_sys.bootstrap.p16_p84_arcsec };
}

export interface FarTail {
  /** Stars above 5 sigma at the locked floor, and the same count at the fresh diagnostic floor. */
  n5Locked: number;
  n5Fresh: number;
  nStars: number;
  rate5Locked: number;
  /** Stars whose W3 centroid lies farther than `minArcsec` from the Gaia position. */
  nFar: number;
  farMinArcsec: number | null;
  farMaxArcsec: number | null;
  /** Largest AllWISE-catalog-position offset among those far stars. */
  farMaxCatalogOffsetArcsec: number | null;
  minArcsec: number;
}

/**
 * Effect 2 - the non-Rayleigh tail: the > 5 sigma count barely moves when the floor is
 * re-fitted (so no single floor absorbs it), and a handful of centroids sit many PSF widths
 * from the star although the catalog position of the same source agrees with Gaia.
 */
export function farTail(c: LargeNCampaign, minArcsec = 10): FarTail | null {
  const locked = lockedFloor(c);
  if (!locked) return null;
  const fa5 = locked.large_n.false_alarm["5"];
  const far = c.outliers_above_3sigma_locked_floor.filter((o) => o.offset_arcsec >= minArcsec);
  const offsets = far.map((o) => o.offset_arcsec);
  return {
    n5Locked: fa5.n_flagged,
    n5Fresh: c.gate1_comparison.fresh_sigma_sys.large_n_in_sample_floor.false_alarm["5"].n_flagged,
    nStars: fa5.n_stars,
    rate5Locked: fa5.rate,
    nFar: far.length,
    farMinArcsec: far.length ? Math.min(...offsets) : null,
    farMaxArcsec: far.length ? Math.max(...offsets) : null,
    farMaxCatalogOffsetArcsec: far.length ? Math.max(...far.map((o) => o.allwise_catalog_offset_arcsec)) : null,
    minArcsec,
  };
}

/** Plain-English separation of the two effects (returned as two sentences). */
export function twoEffects(c: LargeNCampaign): { bulk: string; tail: string } | null {
  const b = bulkShift(c);
  const t = farTail(c);
  if (!b || !t) return null;
  const bulk =
    `Bulk width: the core of the offset distribution is about ${(100 * b.fraction).toFixed(0)}% wider than Gate #1 assumed ` +
    `(diagnostic fresh-sample median ${b.freshArcsec.toFixed(4)}″ vs the locked ${b.lockedArcsec.toFixed(4)}″). ` +
    "A wider floor would absorb this part; the locked floor was not refitted.";
  const far =
    t.nFar > 0 && t.farMinArcsec !== null && t.farMaxArcsec !== null && t.farMaxCatalogOffsetArcsec !== null
      ? ` ${fmtInt(t.nFar)} of them have W3 centroids ${t.farMinArcsec.toFixed(0)}″–${t.farMaxArcsec.toFixed(0)}″ off-star although the catalog position of the same source lies within ${t.farMaxCatalogOffsetArcsec < 0.2 ? "0.2" : t.farMaxCatalogOffsetArcsec.toFixed(1)}″ of Gaia.`
      : "";
  const tail =
    `Non-Rayleigh tail: ${fmtInt(t.n5Locked)} stars (${fmtRatePct(t.rate5Locked, 1)}) lie beyond 5σ at the locked floor and ${fmtInt(t.n5Fresh)} still do at the re-fitted diagnostic floor, ` +
    `so no single floor removes them.${far}`;
  return { bulk, tail };
}

/** The two samples share no star and no pairing: a statement, never a paired test. */
export function unpairedNote(c: LargeNCampaign): string {
  const s = c.gate1_comparison.samples;
  return (
    `Unpaired samples: ${fmtInt(s.gate1_withheld.n_stars)} Gate #1 stars (${fmtInt(s.gate1_withheld.n_patches)} patches, |b| > ${s.gate1_withheld.min_abs_b_cut_deg.toFixed(0)}°) and ` +
    `${fmtInt(s.large_n.n_stars)} large-N stars (${fmtInt(s.large_n.n_patches)} patches, |b| > ${s.large_n.min_abs_b_cut_deg.toFixed(0)}°) share ${fmtInt(c.n_shared_with_gate1)} stars. ` +
    "The rows are two independent measurements of the same frozen screen, not a paired comparison."
  );
}

/** Card title: "Large-N Independent Control Campaign (N = 1,248 / 60 patches)". */
export function campaignTitle(c: Pick<LargeNCampaign, "n_withheld" | "n_patches">): string {
  return `Large-N Independent Control Campaign (N = ${fmtInt(c.n_withheld)} / ${fmtInt(c.n_patches)} patches)`;
}

/** Overview one-liner from /api/health: "41/1,248 = 3.29% [2.37–4.43%]". */
export function healthLargeN(fa: Pick<SigmaLevelFa, "n_flagged" | "n_stars" | "rate" | "clopper_pearson_95"> | null | undefined): string | null {
  return fa ? `${fmtFalseAlarm(fa)} ${fmtInterval(fa.clopper_pearson_95)}` : null;
}
