// V7 (DESIGN.md Sec. 3): GBT off-axis beam roll-off B(theta) and the d^2 attenuation. Pure
// math and layout helpers (unit-tested in beam.test.ts). No I/O, no DOM.
import type { BackgroundAttenuation, EigComparisonRow } from "../api";
import { linspace, type Point } from "./svg";

/**
 * Gaussian primary-beam power response at angular offset theta from the pointing centre:
 * B(theta) = 2^(-4 (theta / FWHM)^2), so B(0) = 1 and B(FWHM / 2) = 0.5 exactly. This is the
 * engine's formula (models/radio.py); a background star needs 1 / B times the on-axis EIRP.
 */
export function beamResponse(thetaArcmin: number, fwhmArcmin: number): number {
  if (!(fwhmArcmin > 0)) return Number.NaN;
  return 2 ** (-4 * (thetaArcmin / fwhmArcmin) ** 2);
}

/** Offset at which the beam response equals `b` (0 < b <= 1): theta = FWHM * sqrt(-log2(b)) / 2. */
export function offsetForResponse(b: number, fwhmArcmin: number): number {
  if (!(b > 0) || b > 1) return Number.NaN;
  return (fwhmArcmin * Math.sqrt(-Math.log2(b))) / 2;
}

/** Sampled B(theta) from 0 to `thetaMaxArcmin` inclusive. */
export function beamCurve(fwhmArcmin: number, thetaMaxArcmin: number, n = 43): Point[] {
  return linspace(0, thetaMaxArcmin, n).map((t) => [t, beamResponse(t, fwhmArcmin)] as const);
}

export interface AttenuationTerm {
  key: "beam" | "distance";
  label: string;
  /** Multiplicative increase of EIRP_min relative to a median on-axis primary. */
  factor: number;
  /** Bar length as a fraction of the longest bar, on a log10 axis starting at 1x. */
  fraction: number;
}

/**
 * The two factors that raise a median background star's EIRP_min above a median primary's:
 * the beam term 1 / B(theta) and the distance term (d_bg / d_primary)^2. Bars are log-scaled
 * from 1x because the two differ by four orders of magnitude.
 */
export function attenuationTerms(att: Pick<BackgroundAttenuation, "decomposition_of_the_median_ratio">): AttenuationTerm[] {
  const d = att.decomposition_of_the_median_ratio;
  const top = Math.log10(Math.max(d.beam_term, d.distance_term, 10));
  const frac = (f: number) => (f > 1 ? Math.log10(f) / top : 0);
  return [
    { key: "beam", label: "beam roll-off 1 / B(θ)", factor: d.beam_term, fraction: frac(d.beam_term) },
    { key: "distance", label: "distance (d_bg / d_primary)²", factor: d.distance_term, fraction: frac(d.distance_term) },
  ];
}

export interface EigBar {
  mode: string;
  physical: boolean;
  kind: "predicted" | "realized";
  bits: number;
  /** Bar length as a fraction of the longest bar (linear: bits are additive). */
  fraction: number;
}

/**
 * Predicted and realized EIG bars for both radio modes on ONE linear axis. The linear axis is
 * deliberate: it shows that the physical (distance-scaled) bars are almost invisible next to
 * the flat-probability ones. The physical mode is listed first.
 */
export function eigBars(rows: readonly EigComparisonRow[]): EigBar[] {
  const ordered = [...rows].sort((a, b) => Number(b.physical) - Number(a.physical));
  const max = Math.max(0, ...ordered.flatMap((r) => [r.predicted_eig_bits, r.realized_eig_bits]));
  const frac = (v: number) => (max > 0 ? v / max : 0);
  return ordered.flatMap((r): EigBar[] => [
    { mode: r.radio_mode, physical: r.physical, kind: "predicted", bits: r.predicted_eig_bits, fraction: frac(r.predicted_eig_bits) },
    { mode: r.radio_mode, physical: r.physical, kind: "realized", bits: r.realized_eig_bits, fraction: frac(r.realized_eig_bits) },
  ]);
}

/** "0.00235" / "0.651": bits with three significant figures, never scientific in this range. */
export function fmtBits(bits: number): string {
  if (!Number.isFinite(bits)) return "—";
  if (bits === 0) return "0";
  return bits < 1e-4 ? bits.toExponential(2) : String(Number(bits.toPrecision(3)));
}

/** "×11,370" / "×1.42". */
export function fmtFactor(f: number): string {
  if (!Number.isFinite(f)) return "—";
  return f >= 100 ? `×${Math.round(f).toLocaleString("en-US")}` : `×${Number(f.toPrecision(3))}`;
}

/**
 * One sentence tying the two panels together: why this many distant, off-axis stars move the
 * physical bound so little. Every number is read from the payload.
 */
export function beamVerdict(att: BackgroundAttenuation, rows: readonly EigComparisonRow[], nStars: number): string {
  const phys = rows.find((r) => r.physical);
  const flat = rows.find((r) => !r.physical);
  const d = att.decomposition_of_the_median_ratio;
  const head = `The beam costs a median background star only ${fmtFactor(d.beam_term)} (at most ×${Number((1 / att.beam_response_at_cone_edge).toPrecision(2))} at the cone edge); its distance costs ${fmtFactor(d.distance_term)}.`;
  if (!phys || !flat) return head;
  return (
    `${head} So ${nStars.toLocaleString("en-US")} extra stars realize ${fmtBits(phys.realized_eig_bits)} bits in the physical mode, ` +
    `against ${fmtBits(flat.realized_eig_bits)} bits if every star were (unphysically) equally detectable.`
  );
}
