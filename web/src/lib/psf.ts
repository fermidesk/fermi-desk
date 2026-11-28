// V8 (DESIGN.md Sec. 3): 1D PSF cross-section and the contamination flip strip. Pure math
// and layout helpers (unit-tested in psf.test.ts). No I/O, no DOM.
import type { IrCalibrationPoint, IrDrill } from "../api";
import { linspace, type Point } from "./svg";

const FOUR_LN2 = 4 * Math.LN2;

/**
 * Normalised Gaussian profile with the given FWHM, centred on `centre`: 1 at the centre and
 * exactly 0.5 at centre +- FWHM / 2. The chart draws Gaussians with the MEASURED widths to
 * show how wide each PSF is; they are not the stacked empirical PSFs themselves.
 */
export function gaussianProfile(xArcsec: number, fwhmArcsec: number, centre = 0): number {
  if (!(fwhmArcsec > 0)) return Number.NaN;
  return Math.exp((-FOUR_LN2 * (xArcsec - centre) ** 2) / fwhmArcsec ** 2);
}

/**
 * How much of a neighbour's peak falls on the star's own centre when the two are
 * `separationArcsec` apart: 1 = indistinguishable from on-star, 0 = fully resolved.
 */
export function overlapAtCentre(separationArcsec: number, fwhmArcsec: number): number {
  return gaussianProfile(separationArcsec, fwhmArcsec);
}

export function profileCurve(fwhmArcsec: number, centre: number, halfSpanArcsec: number, n = 121): Point[] {
  return linspace(-halfSpanArcsec, halfSpanArcsec, n).map((x) => [x, gaussianProfile(x, fwhmArcsec, centre)] as const);
}

/** JWST/MIRI resolved Candidate D's contaminant ~1 arcsec from the star (Ren et al. 2026). */
export const CANDIDATE_D_OFFSET_ARCSEC = 1.0;

export interface PsfSource {
  key: "atlas" | "unwise" | "nominal";
  label: string;
  fwhmArcsec: number;
  /** Direct half-maximum width of the stacked PSF, where the artifact reports one. */
  halfmaxArcsec: number | null;
  /** Data tier of the width (null = a reference value, not a measurement). */
  tier: string | null;
}

/** PSF widths available in the drill-down payload, widest first (Atlas, unWISE, nominal). */
export function psfSources(results: IrDrill["results"]): PsfSource[] {
  const out: PsfSource[] = [];
  const gate = results.real_fits_gate2;
  const unwise = results.unwise_w3_gate;
  if (gate) {
    out.push({
      key: "atlas",
      label: "AllWISE Atlas W3 (smoothed coadd)",
      fwhmArcsec: gate.empirical_psf.fwhm_gaussian_arcsec,
      halfmaxArcsec: gate.empirical_psf.fwhm_halfmax_arcsec,
      tier: gate.data_tier,
    });
  }
  if (unwise) {
    out.push({
      key: "unwise",
      label: "unWISE W3 (unsmoothed coadd)",
      fwhmArcsec: unwise.empirical_psf.fwhm_gaussian_arcsec,
      halfmaxArcsec: unwise.empirical_psf.fwhm_halfmax_arcsec,
      tier: unwise.data_tier,
    });
  }
  const nominal = unwise?.empirical_psf.nominal_fwhm_arcsec ?? gate?.empirical_psf.nominal_fwhm_arcsec;
  if (typeof nominal === "number") out.push({ key: "nominal", label: "nominal W3 beam", fwhmArcsec: nominal, halfmaxArcsec: null, tier: null });
  return out;
}

export interface OverlapRow {
  key: PsfSource["key"];
  label: string;
  fwhmArcsec: number;
  /** Fraction of a neighbour's peak landing on the star's centre, per separation. */
  atCandidateD: number;
  atBlendLimit: number;
}

/** Overlap of a neighbour at the Candidate-D offset and at the close-blend limit, per PSF. */
export function overlapRows(sources: readonly PsfSource[], blendLimitArcsec: number): OverlapRow[] {
  return sources.map((s) => ({
    key: s.key,
    label: s.label,
    fwhmArcsec: s.fwhmArcsec,
    atCandidateD: overlapAtCentre(CANDIDATE_D_OFFSET_ARCSEC, s.fwhmArcsec),
    atBlendLimit: overlapAtCentre(blendLimitArcsec, s.fwhmArcsec),
  }));
}

/** Plain-English reading of the cross-section, built from the measured widths. */
export function psfReading(rows: readonly OverlapRow[], blendLimitArcsec: number): string {
  const atlas = rows.find((r) => r.key === "atlas");
  const unwise = rows.find((r) => r.key === "unwise");
  const pct = (v: number) => `${(100 * v).toFixed(0)}%`;
  const parts: string[] = [];
  if (atlas) {
    parts.push(
      `A source ${CANDIDATE_D_OFFSET_ARCSEC.toFixed(0)}″ off-star (Candidate D's JWST-resolved galaxy) still puts ${pct(atlas.atCandidateD)} of its peak on the star's centre under the ${atlas.fwhmArcsec.toFixed(2)}″ Atlas PSF: the two profiles are one blob.`,
    );
  }
  if (unwise) {
    parts.push(
      `The unsmoothed unWISE PSF (${unwise.fwhmArcsec.toFixed(2)}″) is narrower, but a blend at the ${blendLimitArcsec}″ limit still overlaps at ${pct(unwise.atBlendLimit)} of peak` +
        (atlas ? ` (Atlas: ${pct(atlas.atBlendLimit)})` : "") +
        ", so close blends stay unresolved.",
    );
  }
  return parts.join(" ");
}

// ------------------------------------------------------------------ flip strip
export const FLIP_SCENARIOS = {
  suazo: "suazo_2024_subsample_convention",
  zackrisson: "zackrisson_2026_full_sample_critique",
} as const;

export type FlipScenario = keyof typeof FLIP_SCENARIOS;

export interface FlipPair {
  /** "measured · centroid" etc. */
  label: string;
  registrationFloor: string;
  screen: string;
  suazo: number | null;
  zackrisson: number | null;
  /** True when the two conventions land on opposite sides of LR = 1. */
  flips: boolean;
}

type FlipRow = IrDrill["results"]["contamination_flip"]["rows"][number];

const lrOf = (row: FlipRow, key: string): number | null => {
  const v = (row[key] as { lr?: unknown } | undefined)?.lr;
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? v : null;
};

const sideOfOne = (lr: number | null): -1 | 0 | 1 => (lr === null || lr === 1 ? 0 : lr > 1 ? 1 : -1);

/** One Suazo / Zackrisson pair per (registration floor, screen) row of the drill-down. */
export function flipPairs(rows: readonly FlipRow[], measuredLabel = "measured_reproduced_archive"): FlipPair[] {
  return rows.map((row) => {
    const suazo = lrOf(row, FLIP_SCENARIOS.suazo);
    const zackrisson = lrOf(row, FLIP_SCENARIOS.zackrisson);
    const floor = row.registration_floor === measuredLabel ? "measured floor" : "legacy floor";
    return {
      label: `${floor} · ${row.screen === "none" ? "no screen" : `${row.screen} screen`}`,
      registrationFloor: row.registration_floor,
      screen: row.screen,
      suazo,
      zackrisson,
      flips: sideOfOne(suazo) * sideOfOne(zackrisson) === -1,
    };
  });
}

export interface BracketPoint {
  id: string;
  lr: number;
  completeness: number;
  falsePositiveRate: number;
}

/** Finite, positive LR points of the illustrative completeness x false-positive bracket. */
export function bracketPoints(points: readonly IrCalibrationPoint[] | null | undefined): BracketPoint[] {
  return (points ?? [])
    .filter((p): p is IrCalibrationPoint & { lr: number } => typeof p.lr === "number" && Number.isFinite(p.lr) && p.lr > 0)
    .map((p) => ({ id: p.calibration_id, lr: p.lr, completeness: p.completeness, falsePositiveRate: p.false_positive_rate }));
}

/**
 * Half-width, in decades, of a log10 LR axis CENTRED on LR = 1: the smallest whole number of
 * decades covering every value (at least one). Symmetric by construction, so LR = 1 is
 * always the middle of the strip.
 */
export function flipHalfDecades(values: readonly (number | null)[]): number {
  let max = 0;
  for (const v of values) if (v !== null && v > 0 && Number.isFinite(v)) max = Math.max(max, Math.abs(Math.log10(v)));
  return Math.max(1, Math.ceil(max - 1e-9));
}

/** Pixel of an LR value on a strip centred at LR = 1 spanning +-halfDecades. */
export function flipX(lr: number, halfDecades: number, x0: number, x1: number): number {
  const t = (Math.log10(lr) + halfDecades) / (2 * halfDecades);
  return x0 + t * (x1 - x0);
}

/** Counts on each side of LR = 1. */
export function sideCounts(values: readonly number[]): { below: number; above: number; at: number } {
  return {
    below: values.filter((v) => v < 1).length,
    above: values.filter((v) => v > 1).length,
    at: values.filter((v) => v === 1).length,
  };
}

/** One-line verdict of the strip: how many pairs flip, and whether the bracket straddles 1. */
export function flipVerdict(pairs: readonly FlipPair[], bracket: readonly BracketPoint[]): string {
  const complete = pairs.filter((p) => p.suazo !== null && p.zackrisson !== null);
  const nFlip = complete.filter((p) => p.flips).length;
  const head =
    complete.length === 0
      ? "No contamination pairs available."
      : nFlip === complete.length
        ? `All ${complete.length} floor / screen pairs flip: the Suazo convention gives LR < 1, the Zackrisson convention LR > 1.`
        : `${nFlip} of ${complete.length} floor / screen pairs flip across LR = 1.`;
  if (bracket.length === 0) return head;
  const c = sideCounts(bracket.map((b) => b.lr));
  const tail =
    c.below > 0 && c.above > 0
      ? `The ${bracket.length}-point calibration bracket also straddles LR = 1 (${c.below} below, ${c.above} above): the preference is set by an illustrative assumption, not by data.`
      : `The ${bracket.length}-point calibration bracket stays on one side of LR = 1 (${c.below} below, ${c.above} above).`;
  return `${head} ${tail}`;
}

/** "0.31", "1.36", "2.7e-5". */
export function fmtLr(lr: number | null): string {
  if (lr === null || !Number.isFinite(lr)) return "—";
  return lr >= 0.01 && lr < 1000 ? String(Number(lr.toPrecision(3))) : lr.toExponential(1);
}

/** Decade tick label on an LR axis: "1", "10", "0.1", "1e-5". */
export function fmtLrTick(exponent: number): string {
  if (exponent === 0) return "1";
  return Math.abs(exponent) <= 2 ? String(10 ** exponent) : `1e${exponent}`;
}
