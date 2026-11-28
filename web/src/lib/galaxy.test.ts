import { describe, expect, it } from "vitest";
import type { ScoredHypothesis } from "../api";
import {
  GALAXY_REFERENCE,
  MAX_DRAWN_BUBBLES,
  expectedOriginsInDisk,
  expectedOriginsText,
  fmtExpected,
  fmtKpc,
  fmtLookback,
  originSites,
  regimeCaption,
  schematicModel,
} from "./galaxy";

const P = (value: number | null, unit = "") => ({ value, unit });

/** A scored hypothesis shaped like the receipt (values from the seed-42 default run). */
function hyp(id: string, speedC: number, rate: number, expansion: Partial<NonNullable<ScoredHypothesis["expansion"]>>, t: number | null = 0.001): ScoredHypothesis {
  return {
    hypothesis_id: id,
    tier: 1,
    channels_evaluated: ["radio"],
    expansion: { p_earth_reached: 0.0098, local_approximation_valid: true, max_bubble_radius_kpc: null, ...expansion },
    parameters: {
      expansion_speed_c: P(speedC),
      origin_rate_per_kpc2_gyr: P(rate),
      lookback_window_gyr: P(t, "Gyr"),
      disk_scale_height_pc: P(300, "pc"),
      solar_height_pc: P(20.8, "pc"),
    },
    components: {},
    own_joint: { terms: [], log10_lr_vs_null: null },
  };
}

const SLOW = hyp("frequent_slow_expanders", 0.005, 4, { max_bubble_radius_kpc: 1.5330069689277532, t_valid_kyr: 5218.502043467893 });
const FAST = hyp("rare_fast_expanders", 0.5, 0.0004, { max_bubble_radius_kpc: 153.3006968927753, local_approximation_valid: false, t_valid_kyr: 52.185020434678925 });
const FINITE_DISK = { disk_profile: "uniform", galactic_disk_radius_kpc: 15, density_normalisation: "", solar_galactocentric_distance_kpc: 8.178 };
const FAST_FINITE = hyp("rare_fast_expanders", 0.5, 0.0004, {
  max_bubble_radius_kpc: 153.3006968927753,
  local_approximation_valid: true,
  local_approx: "valid_finite_galaxy",
  t_valid_kyr: null,
  finite_disk: FINITE_DISK,
});

describe("expectedOriginsInDisk", () => {
  it("is rate x disk area x time for a uniform sheet", () => {
    const n = expectedOriginsInDisk({ ratePerKpc2Gyr: 4, lookbackGyr: 0.001, rGalKpc: 15, profile: "uniform" });
    expect(n).toBeCloseTo(4 * Math.PI * 225 * 0.001, 12);
    expect(n).toBeCloseTo(2.827, 3);
  });
  it("matches a numerical integral for the exponential disk normalised at the Sun", () => {
    const rd = 2.6;
    const rSun = 8.178;
    let sum = 0;
    const steps = 200_000;
    const dr = 15 / steps;
    for (let i = 0; i < steps; i++) {
      const r = (i + 0.5) * dr;
      sum += Math.exp(-(r - rSun) / rd) * 2 * Math.PI * r * dr;
    }
    const n = expectedOriginsInDisk({ ratePerKpc2Gyr: 4, lookbackGyr: 0.001, rGalKpc: 15, profile: "exponential", rSunKpc: rSun, radialScaleKpc: rd });
    expect(n).toBeCloseTo(4 * 0.001 * sum, 6);
    // More mass inside the Sun's orbit than a uniform sheet of the same local rate.
    expect(n).toBeGreaterThan(expectedOriginsInDisk({ ratePerKpc2Gyr: 4, lookbackGyr: 0.001, rGalKpc: 15, profile: "uniform" }));
  });
  it("scales linearly with rate and with time, and rejects bad input", () => {
    const base = { ratePerKpc2Gyr: 4, lookbackGyr: 0.001, rGalKpc: 15, profile: "uniform" as const };
    expect(expectedOriginsInDisk({ ...base, lookbackGyr: 0.01 })).toBeCloseTo(10 * expectedOriginsInDisk(base), 9);
    expect(expectedOriginsInDisk({ ...base, ratePerKpc2Gyr: 0.0004 })).toBeCloseTo(expectedOriginsInDisk(base) / 10000, 12);
    expect(Number.isNaN(expectedOriginsInDisk({ ...base, rGalKpc: 0 }))).toBe(true);
    expect(Number.isNaN(expectedOriginsInDisk({ ...base, ratePerKpc2Gyr: Number.NaN }))).toBe(true);
  });
});

describe("originSites", () => {
  it("is deterministic and keeps every site inside the disk", () => {
    const a = originSites(40, "uniform", 15);
    const b = originSites(40, "uniform", 15);
    expect(a).toEqual(b);
    expect(a).toHaveLength(40);
    for (const s of a) {
      expect(Math.hypot(s.xKpc, s.yKpc)).toBeLessThanOrEqual(15);
      expect(s.ageFrac).toBeGreaterThan(0);
      expect(s.ageFrac).toBeLessThanOrEqual(1);
      expect(Math.abs(s.zFrac)).toBeLessThanOrEqual(1);
    }
    expect(a[0]!.ageFrac).toBe(1); // the oldest possible bubble is always drawn
  });
  it("is area-uniform for the uniform profile", () => {
    const radii = originSites(400, "uniform", 15).map((s) => Math.hypot(s.xKpc, s.yKpc));
    const inner = radii.filter((r) => r < 15 / Math.SQRT2).length; // half the area
    expect(inner).toBe(200);
  });
  it("concentrates the exponential profile toward the Galactic Centre", () => {
    const med = (xs: number[]) => [...xs].sort((p, q) => p - q)[Math.floor(xs.length / 2)]!;
    const uni = med(originSites(400, "uniform", 15).map((s) => Math.hypot(s.xKpc, s.yKpc)));
    const exp = med(originSites(400, "exponential", 15, 2.6).map((s) => Math.hypot(s.xKpc, s.yKpc)));
    expect(exp).toBeLessThan(uni);
    expect(exp).toBeGreaterThan(3.5); // median of R exp(-R / 2.6) truncated at 15 kpc is ~4.3 kpc
    expect(exp).toBeLessThan(5);
  });
  it("returns nothing for a non-positive count", () => {
    expect(originSites(0, "uniform", 15)).toEqual([]);
    expect(originSites(-3, "uniform", 15)).toEqual([]);
  });
});

describe("schematicModel", () => {
  const infinite = schematicModel({ geometry: "thin_disk_2d", profile: "exponential", hypotheses: [SLOW, FAST], lookbackNodesGyr: null });

  it("reads the Galaxy constants and the fixed lookback from the receipt", () => {
    expect(infinite.rGalKpc).toBe(15);
    expect(infinite.rSunKpc).toBe(8.178);
    expect(infinite.hZKpc).toBeCloseTo(0.3, 12);
    expect(infinite.zSunKpc).toBeCloseTo(0.0208, 12);
    expect(infinite.lookbackGyr).toEqual([0.001, 0.001]);
    expect(infinite.finite).toBe(false);
    expect(infinite.marginalized).toBe(false);
    expect(GALAXY_REFERENCE.localValidityKpc).toBe(8);
  });
  it("ignores the disk profile outside finite_disk_3d", () => {
    expect(infinite.profile).toBe("uniform");
    expect(schematicModel({ geometry: "finite_disk_3d", profile: "exponential", hypotheses: [SLOW], lookbackNodesGyr: null }).profile).toBe("exponential");
  });
  it("contrasts a few small slow bubbles with one hypothetical Galaxy-sized fast front", () => {
    const [slow, fast] = infinite.regimes;
    expect(slow!.expectedOrigins![0]).toBeCloseTo(2.827, 3);
    expect(slow!.nDrawn).toBe(3);
    expect(slow!.hypothetical).toBe(false);
    expect(slow!.exceedsLocalLimit).toBe(false);
    expect(slow!.validity).toBe("ok");
    expect(fast!.expectedOrigins![0]).toBeCloseTo(2.827e-4, 6);
    expect(fast!.nDrawn).toBe(1);
    expect(fast!.hypothetical).toBe(true);
    expect(fast!.exceedsLocalLimit).toBe(true);
    expect(fast!.exceedsDisk).toBe(true);
    expect(fast!.validity).toBe("violated");
    expect(fast!.tValidKyr).toBeCloseTo(52.185, 3);
  });
  it("takes validity from the receipt, never from the selected geometry", () => {
    // A stale infinite-disk receipt shown while finite_disk_3d is selected stays violated.
    const stale = schematicModel({ geometry: "finite_disk_3d", profile: "uniform", hypotheses: [FAST], lookbackNodesGyr: null });
    expect(stale.regimes[0]!.validity).toBe("violated");
    const fin = schematicModel({ geometry: "finite_disk_3d", profile: "uniform", hypotheses: [FAST_FINITE], lookbackNodesGyr: null });
    expect(fin.regimes[0]!.validity).toBe("finite");
    expect(fin.regimes[0]!.tValidKyr).toBeNull();
  });
  it("turns a marginalised run into a range of front sizes and origin counts", () => {
    const nodes = [0.0069, 0.00007, 0.0003, 0.0017];
    const slowMarg = hyp("frequent_slow_expanders", 0.005, 4, { max_bubble_radius_kpc: 10.578, local_approximation_valid: false, local_approx: "VIOLATED", t_valid_kyr: 5218.5 }, null);
    const m = schematicModel({ geometry: "thin_disk_2d", profile: "uniform", hypotheses: [slowMarg], lookbackNodesGyr: nodes });
    expect(m.marginalized).toBe(true);
    expect(m.lookbackGyr).toEqual([0.00007, 0.0069]);
    const r = m.regimes[0]!;
    expect(r.rMinKpc).toBeCloseTo((10.578 * 0.00007) / 0.0069, 9);
    expect(r.expectedOrigins![1] / r.expectedOrigins![0]).toBeCloseTo(0.0069 / 0.00007, 6);
    expect(r.nDrawn).toBe(Math.round(r.expectedOrigins![1]));
    expect(r.validity).toBe("violated");
  });
  it("caps the number of bubbles drawn", () => {
    const busy = hyp("busy", 0.005, 4000, { max_bubble_radius_kpc: 1.5 });
    const m = schematicModel({ geometry: "thin_disk_2d", profile: "uniform", hypotheses: [busy], lookbackNodesGyr: null });
    expect(m.regimes[0]!.nDrawn).toBe(MAX_DRAWN_BUBBLES);
    expect(m.regimes[0]!.sites).toHaveLength(MAX_DRAWN_BUBBLES);
  });
  it("degrades to reference constants and dashes when the receipt lacks parameters", () => {
    const bare: ScoredHypothesis = { hypothesis_id: "x", tier: 1, channels_evaluated: [], expansion: null, components: {}, own_joint: { terms: [], log10_lr_vs_null: null } };
    const m = schematicModel({ geometry: "thin_disk_2d", profile: "uniform", hypotheses: [bare], lookbackNodesGyr: null });
    expect(m.rGalKpc).toBe(GALAXY_REFERENCE.rGalKpc);
    expect(m.lookbackGyr).toBeNull();
    expect(m.regimes[0]!.expectedOrigins).toBeNull();
    expect(expectedOriginsText(m.regimes[0]!)).toBe("—");
  });
});

describe("captions and formatting", () => {
  it("states each regime's validity as the receipt reports it", () => {
    const m = schematicModel({ geometry: "thin_disk_2d", profile: "uniform", hypotheses: [SLOW, FAST], lookbackNodesGyr: null });
    expect(regimeCaption(m, m.regimes[0]!)).toBe("fronts up to 1.53 kpc; 2.8 origins expected inside R_gal. Inside the 8 kpc infinite-disk limit: ok.");
    expect(regimeCaption(m, m.regimes[1]!)).toBe(
      "fronts up to 153 kpc; 2.8e-4 origins expected inside R_gal. Front crosses the 8 kpc infinite-disk limit beyond T_valid = 52.2 kyr: LOCAL APPROX VIOLATED.",
    );
    const f = schematicModel({ geometry: "finite_disk_3d", profile: "uniform", hypotheses: [FAST_FINITE], lookbackNodesGyr: null });
    expect(regimeCaption(f, f.regimes[0]!)).toContain("VALID (FINITE GALAXY)");
    expect(regimeCaption(f, f.regimes[0]!)).not.toContain("VIOLATED");
  });
  it("formats counts, lengths and times across many decades", () => {
    expect(fmtExpected(2.827)).toBe("2.8");
    expect(fmtExpected(0.00028274)).toBe("2.8e-4");
    expect(fmtExpected(1234.6)).toBe("1,235");
    expect(fmtExpected(0)).toBe("0");
    expect(fmtExpected(Number.NaN)).toBe("—");
    expect(fmtKpc(1.533)).toBe("1.53 kpc");
    expect(fmtKpc(153.3)).toBe("153 kpc");
    expect(fmtKpc(0.0767)).toBe("77 pc");
    expect(fmtKpc(1533)).toBe("1,530 kpc");
    expect(fmtKpc(null)).toBe("—");
    expect(fmtLookback(0.001)).toBe("1 Myr");
    expect(fmtLookback(0.00005)).toBe("50 kyr");
    expect(fmtLookback(0.01)).toBe("10 Myr");
    expect(fmtLookback(5.2185e-5)).toBe("52.2 kyr");
  });
});
