// V5 (DESIGN.md Sec. 3): reactive Galactic disk & bubble schematic. Pure geometry helpers
// (unit-tested in galaxy.test.ts). No I/O, no DOM, no random numbers.
//
// The schematic is a DRAWING of the model's geometry, not a data plot: bubble sizes and
// expected counts are computed from the receipt's parameters, bubble positions are a fixed
// low-discrepancy pattern drawn from the selected density profile. The component labels it so.
import type { DiskProfile, Geometry, ScoredHypothesis } from "../api";
import { FINITE_STATUS, isFiniteGeometry } from "./geometry";

/** Registry defaults (data/parameters.yaml), used only when the receipt carries no value. */
export const GALAXY_REFERENCE = {
  rGalKpc: 15.0,
  rSunKpc: 8.178,
  hZPc: 300.0,
  zSunPc: 20.8,
  radialScaleKpc: 2.6,
  /** Infinite-disk validity radius: the local approximation holds while v_exp * T <= 8 kpc. */
  localValidityKpc: 8.0,
} as const;

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

/** Enclosed fraction of an exponential surface density exp(-R / R_d) inside radius r. */
function expEnclosed(r: number, rd: number): number {
  const x = r / rd;
  return 1 - Math.exp(-x) * (1 + x);
}

/**
 * Expected number of origins founded inside R <= R_gal during a lookback window T.
 *
 * - uniform sheet / slab: Gamma_2d * pi * R_gal^2 * T;
 * - exponential disk, normalised (as the engine does) so that the column rate at the Sun's
 *   radius equals Gamma_2d: Sigma(R) = Gamma_2d * exp(-(R - R_sun) / R_d), whose integral is
 *   Gamma_2d * T * 2 pi R_d^2 * exp(R_sun / R_d) * [1 - exp(-R_gal / R_d) (1 + R_gal / R_d)].
 */
export function expectedOriginsInDisk(c: {
  ratePerKpc2Gyr: number;
  lookbackGyr: number;
  rGalKpc: number;
  profile: DiskProfile;
  rSunKpc?: number;
  radialScaleKpc?: number;
}): number {
  if (!(c.ratePerKpc2Gyr >= 0) || !(c.lookbackGyr >= 0) || !(c.rGalKpc > 0)) return Number.NaN;
  if (c.profile === "uniform") return c.ratePerKpc2Gyr * Math.PI * c.rGalKpc ** 2 * c.lookbackGyr;
  const rd = c.radialScaleKpc ?? GALAXY_REFERENCE.radialScaleKpc;
  const rSun = c.rSunKpc ?? GALAXY_REFERENCE.rSunKpc;
  return c.ratePerKpc2Gyr * c.lookbackGyr * 2 * Math.PI * rd * rd * Math.exp(rSun / rd) * expEnclosed(c.rGalKpc, rd);
}

export interface OriginSite {
  /** Galactocentric position in the disk plane [kpc]. */
  xKpc: number;
  yKpc: number;
  /** Height above the mid-plane as a fraction of the half-thickness, in [-1, 1]. */
  zFrac: number;
  /** Age as a fraction of the lookback window, in (0, 1]; the bubble radius is v * T * age. */
  ageFrac: number;
}

/**
 * `n` illustrative origin sites inside R <= rMaxKpc: a golden-angle spiral whose radial
 * distribution follows the selected profile (area-uniform, or exponential with scale R_d),
 * so the same inputs always give the same picture. Site 0 always has ageFrac = 1 (the oldest
 * possible bubble, radius v * T).
 */
export function originSites(n: number, profile: DiskProfile, rMaxKpc: number, radialScaleKpc: number = GALAXY_REFERENCE.radialScaleKpc): OriginSite[] {
  const count = Math.max(0, Math.floor(n));
  const out: OriginSite[] = [];
  const total = expEnclosed(rMaxKpc, radialScaleKpc);
  for (let i = 0; i < count; i++) {
    const u = (i + 0.5) / count;
    let r: number;
    if (profile === "uniform") {
      r = rMaxKpc * Math.sqrt(u);
    } else {
      // Invert the enclosed-fraction curve by bisection (monotone in r).
      let lo = 0;
      let hi = rMaxKpc;
      for (let k = 0; k < 40; k++) {
        const mid = (lo + hi) / 2;
        if (expEnclosed(mid, radialScaleKpc) / total < u) lo = mid;
        else hi = mid;
      }
      r = (lo + hi) / 2;
    }
    const phi = i * GOLDEN_ANGLE + 0.6;
    const frac = (i * 0.6180339887498949) % 1;
    out.push({
      xKpc: r * Math.cos(phi),
      yKpc: r * Math.sin(phi),
      zFrac: 2 * ((i * 0.7548776662466927 + 0.31) % 1) - 1,
      ageFrac: i === 0 ? 1 : 0.2 + 0.8 * frac,
    });
  }
  return out;
}

export type ValidityKind = "ok" | "violated" | "finite";

export interface RegimeSchematic {
  hypothesisId: string;
  /** v_exp / c from the receipt. */
  speedC: number | null;
  /** Largest front radius v * T for the oldest possible origin [kpc]. */
  rMaxKpc: number | null;
  /** Front radius at the youngest lookback node (marginalised runs only) [kpc]. */
  rMinKpc: number | null;
  /** Expected origins inside R_gal over the window; a [lo, hi] range when T is marginalised. */
  expectedOrigins: [number, number] | null;
  /** Bubbles actually drawn (capped), and whether the single one drawn is hypothetical. */
  nDrawn: number;
  hypothetical: boolean;
  sites: OriginSite[];
  validity: ValidityKind;
  /** Infinite-disk cutoff T_valid [kyr] (null under finite_disk_3d). */
  tValidKyr: number | null;
  /** True when the front outgrows the 8 kpc local validity radius. */
  exceedsLocalLimit: boolean;
  /** True when the front is wider than the whole Galactic disk. */
  exceedsDisk: boolean;
  pEarthReached: number | null;
}

export interface SchematicModel {
  geometry: Geometry;
  profile: DiskProfile;
  finite: boolean;
  marginalized: boolean;
  rGalKpc: number;
  rSunKpc: number;
  hZKpc: number;
  zSunKpc: number;
  radialScaleKpc: number;
  localValidityKpc: number;
  /** Lookback window(s) the picture is drawn for [Gyr]: [T] or [T_lo, T_hi]. */
  lookbackGyr: [number, number] | null;
  regimes: RegimeSchematic[];
}

export const MAX_DRAWN_BUBBLES = 48;

const param = (h: ScoredHypothesis, id: string): number | null => {
  const v = h.parameters?.[id]?.value;
  return typeof v === "number" && Number.isFinite(v) ? v : null;
};

/**
 * Everything the schematic draws, derived from the comparison receipt. `lookbackNodesGyr`
 * is the quadrature grid of a marginalised run (null at fixed T): the receipt's
 * `max_bubble_radius_kpc` then belongs to the oldest node, and radii scale linearly in T.
 */
export function schematicModel(c: {
  geometry: Geometry;
  profile: DiskProfile;
  hypotheses: readonly ScoredHypothesis[];
  lookbackNodesGyr: readonly number[] | null;
}): SchematicModel {
  const finite = isFiniteGeometry(c.geometry);
  const first = c.hypotheses[0];
  const fd = c.hypotheses.map((h) => h.expansion?.finite_disk).find((x) => x) ?? null;
  const rGalKpc = fd?.galactic_disk_radius_kpc ?? GALAXY_REFERENCE.rGalKpc;
  const rSunKpc = fd?.solar_galactocentric_distance_kpc ?? GALAXY_REFERENCE.rSunKpc;
  const hZPc = first ? param(first, "disk_scale_height_pc") : null;
  const zSunPc = first ? param(first, "solar_height_pc") : null;
  const radialScaleKpc = fd?.radial_scale_length_kpc ?? GALAXY_REFERENCE.radialScaleKpc;
  const nodes = c.lookbackNodesGyr && c.lookbackNodesGyr.length > 0 ? [...c.lookbackNodesGyr].sort((a, b) => a - b) : null;
  const marginalized = nodes !== null;
  const fixedT = first ? param(first, "lookback_window_gyr") : null;
  const lookbackGyr: [number, number] | null = nodes ? [nodes[0]!, nodes[nodes.length - 1]!] : fixedT !== null ? [fixedT, fixedT] : null;
  // The profile only exists under finite_disk_3d; the infinite modes are uniform by definition.
  const profile: DiskProfile = finite ? c.profile : "uniform";

  const regimes = c.hypotheses.map((h): RegimeSchematic => {
    const e = h.expansion;
    const rMaxKpc = typeof e?.max_bubble_radius_kpc === "number" ? e.max_bubble_radius_kpc : null;
    const rMinKpc = rMaxKpc !== null && lookbackGyr && marginalized ? (rMaxKpc * lookbackGyr[0]) / lookbackGyr[1] : null;
    const rate = param(h, "origin_rate_per_kpc2_gyr");
    const count = (t: number) => expectedOriginsInDisk({ ratePerKpc2Gyr: rate ?? Number.NaN, lookbackGyr: t, rGalKpc, profile, rSunKpc, radialScaleKpc });
    const expectedOrigins: [number, number] | null = rate !== null && lookbackGyr ? [count(lookbackGyr[0]), count(lookbackGyr[1])] : null;
    const nExpected = expectedOrigins ? Math.round(expectedOrigins[1]) : 0;
    const hypothetical = nExpected < 1;
    const nDrawn = hypothetical ? 1 : Math.min(MAX_DRAWN_BUBBLES, nExpected);
    const validity: ValidityKind =
      e?.local_approx === FINITE_STATUS ? "finite" : e?.local_approx === "VIOLATED" || e?.local_approximation_valid !== true ? "violated" : "ok";
    const tValid = e?.t_valid_kyr;
    return {
      hypothesisId: h.hypothesis_id,
      speedC: param(h, "expansion_speed_c"),
      rMaxKpc,
      rMinKpc,
      expectedOrigins,
      nDrawn,
      hypothetical,
      sites: originSites(nDrawn, profile, rGalKpc, radialScaleKpc),
      validity,
      tValidKyr: typeof tValid === "number" && Number.isFinite(tValid) ? tValid : null,
      exceedsLocalLimit: rMaxKpc !== null && rMaxKpc > GALAXY_REFERENCE.localValidityKpc,
      exceedsDisk: rMaxKpc !== null && rMaxKpc > 2 * rGalKpc,
      pEarthReached: e?.p_earth_reached ?? null,
    };
  });

  return {
    geometry: c.geometry,
    profile,
    finite,
    marginalized,
    rGalKpc,
    rSunKpc,
    hZKpc: (hZPc ?? GALAXY_REFERENCE.hZPc) / 1000,
    zSunKpc: (zSunPc ?? GALAXY_REFERENCE.zSunPc) / 1000,
    radialScaleKpc,
    localValidityKpc: GALAXY_REFERENCE.localValidityKpc,
    lookbackGyr,
    regimes,
  };
}

/** "2.8", "0.00028", "28" — expected counts span many decades. */
export function fmtExpected(n: number): string {
  if (!Number.isFinite(n)) return "—";
  if (n === 0) return "0";
  return n >= 100 ? Math.round(n).toLocaleString("en-US") : n >= 0.1 ? n.toPrecision(2) : n.toExponential(1);
}

/** Expected-origins text for one regime: a single value, or a range when T is marginalised. */
export function expectedOriginsText(r: Pick<RegimeSchematic, "expectedOrigins">): string {
  if (!r.expectedOrigins) return "—";
  const [lo, hi] = r.expectedOrigins;
  return lo === hi ? fmtExpected(lo) : `${fmtExpected(lo)}–${fmtExpected(hi)}`;
}

/** "1 Myr", "52.2 kyr", "72 kyr". */
export function fmtLookback(gyr: number): string {
  const kyr = gyr * 1e6;
  return kyr < 1000 ? `${Number(kyr.toPrecision(3))} kyr` : `${Number((kyr / 1000).toPrecision(3))} Myr`;
}

/** "1.53 kpc", "153 kpc", "77 pc". */
export function fmtKpc(kpc: number | null | undefined): string {
  if (kpc === null || kpc === undefined || !Number.isFinite(kpc)) return "—";
  if (kpc < 1) return `${Number((kpc * 1000).toPrecision(2))} pc`;
  return `${Number(kpc.toPrecision(3)).toLocaleString("en-US")} kpc`;
}

/**
 * One-line reading of a regime, used as the caption under its panel. It states the validity
 * exactly as the receipt reports it; nothing is inferred from the selected geometry.
 */
export function regimeCaption(m: SchematicModel, r: RegimeSchematic): string {
  const size = r.rMaxKpc === null ? "front size unavailable" : m.marginalized && r.rMinKpc !== null ? `fronts ${fmtKpc(r.rMinKpc)}–${fmtKpc(r.rMaxKpc)}` : `fronts up to ${fmtKpc(r.rMaxKpc)}`;
  const count = `${expectedOriginsText(r)} origin${r.expectedOrigins && r.expectedOrigins[1] === 1 ? "" : "s"} expected inside R_gal`;
  if (r.validity === "finite") return `${size}; ${count}. Bounded by the disk edge: VALID (FINITE GALAXY).`;
  if (r.validity === "violated") {
    const t = r.tValidKyr !== null ? ` beyond T_valid = ${r.tValidKyr.toFixed(1)} kyr` : "";
    return `${size}; ${count}. Front crosses the ${m.localValidityKpc} kpc infinite-disk limit${t}: LOCAL APPROX VIOLATED.`;
  }
  return `${size}; ${count}. Inside the ${m.localValidityKpc} kpc infinite-disk limit: ok.`;
}
