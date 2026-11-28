import { describe, expect, it } from "vitest";
import type { LookbackNode, ScoredHypothesis } from "../api";
import {
  LOOKBACK_DOMAIN_KYR,
  bfAxisHalfRange,
  fmtTKyr,
  lookbackDomainKyr,
  nodeSeries,
  shortestTValidKyr,
  sweepSeries,
  sweepSummary,
  tScale,
  tTicksKyr,
  verifiedTerms,
  type SweepRow,
} from "./lookback";

const node = (gyr: number, earth: number, radio: number, approx = "ok", w = 0.25, post = 0.25): LookbackNode => ({
  lookback_gyr: gyr,
  prior_weight: w,
  posterior_weight: post,
  log10_p_by_component: { earth_unreached: earth, radio, infrared: -1.5 },
  p_earth_reached: 0.01,
  local_approx: approx,
});

const hyp = (per_node: LookbackNode[] | undefined): ScoredHypothesis => ({
  hypothesis_id: "h",
  tier: 1,
  channels_evaluated: [],
  expansion: null,
  components: {},
  own_joint: { terms: [], log10_lr_vs_null: null },
  lookback_marginalization: per_node ? { marginalized: true, per_node } : null,
});

// Four-node grid shaped like a real marginalised receipt (numerator slow, denominator fast).
const NUM = hyp([node(7.22e-5, -1.0e-6, -1.0e-9), node(2.87e-4, -1.0e-4, -2.0e-8), node(1.74e-3, -0.02, -7.6e-7, "ok"), node(6.92e-3, -0.9, -1.4e-5, "VIOLATED")]);
const DEN = hyp([node(7.22e-5, -1.6e-6, -1.3e-9, "VIOLATED"), node(2.87e-4, -1.0e-4, -2.1e-8, "VIOLATED"), node(1.74e-3, -0.0225, -7.6e-7, "VIOLATED"), node(6.92e-3, -1.418, -1.4e-5, "VIOLATED")]);

describe("nodeSeries", () => {
  it("sums numerator minus denominator over the verified terms at each node", () => {
    const s = nodeSeries(NUM, DEN, ["earth_unreached", "radio"]);
    expect(s).toHaveLength(4);
    expect(s.map((p) => p.tKyr)).toEqual([72.2, 287, 1740, 6920].map((v) => expect.closeTo(v, 6)));
    expect(s[0]!.log10Bf).toBeCloseTo(-1.0e-6 - -1.6e-6 + (-1.0e-9 - -1.3e-9), 15);
    expect(s[3]!.log10Bf).toBeCloseTo(-0.9 + 1.418, 12);
  });
  it("excludes illustrative terms that are not in the verified list", () => {
    const withIr = nodeSeries(NUM, DEN, ["earth_unreached", "radio", "infrared"]);
    const without = nodeSeries(NUM, DEN, ["earth_unreached", "radio"]);
    // infrared is identical in both fixtures, so adding it changes nothing; dropping a
    // verified term does.
    expect(withIr[3]!.log10Bf).toBeCloseTo(without[3]!.log10Bf!, 12);
    expect(nodeSeries(NUM, DEN, ["radio"])[3]!.log10Bf).toBeCloseTo(0, 12);
  });
  it("flags a node violated when either hypothesis is", () => {
    expect(nodeSeries(NUM, DEN, ["radio"]).map((p) => p.violated)).toEqual([true, true, true, true]);
    expect(nodeSeries(NUM, NUM, ["radio"]).map((p) => p.violated)).toEqual([false, false, false, true]);
  });
  it("marks finite-Galaxy nodes only when both hypotheses report them", () => {
    const fin = hyp([node(1e-3, 0, 0, "valid_finite_galaxy")]);
    const inf = hyp([node(1e-3, 0, 0, "ok")]);
    expect(nodeSeries(fin, fin, ["radio"])[0]!.finite).toBe(true);
    expect(nodeSeries(fin, inf, ["radio"])[0]!.finite).toBe(false);
    expect(nodeSeries(fin, fin, ["radio"])[0]!.violated).toBe(false);
  });
  it("carries the prior and both posterior weights", () => {
    const a = hyp([node(1e-3, 0, 0, "ok", 0.3, 0.6)]);
    const b = hyp([node(1e-3, 0, 0, "ok", 0.3, 0.1)]);
    const p = nodeSeries(a, b, ["radio"])[0]!;
    expect(p.priorWeight).toBe(0.3);
    expect(p.posteriorWeight).toEqual({ numerator: 0.6, denominator: 0.1 });
  });
  it("returns nothing for a fixed-T receipt or mismatched grids", () => {
    expect(nodeSeries(hyp(undefined), DEN, ["radio"])).toEqual([]);
    expect(nodeSeries(null, null, ["radio"])).toEqual([]);
    expect(nodeSeries(NUM, hyp([node(1e-3, 0, 0)]), ["radio"])).toEqual([]);
    const shifted = hyp(NUM.lookback_marginalization!.per_node!.map((n) => ({ ...n, lookback_gyr: n.lookback_gyr * 2 })));
    expect(nodeSeries(NUM, shifted, ["radio"])).toEqual([]);
  });
  it("reports null, not zero, when a term is missing or nothing is verified", () => {
    const hole = hyp([{ ...node(1e-3, 0, 0), log10_p_by_component: { earth_unreached: null, radio: 0 } }]);
    expect(nodeSeries(hole, hole, ["earth_unreached", "radio"])[0]!.log10Bf).toBeNull();
    expect(nodeSeries(NUM, DEN, [])[0]!.log10Bf).toBeNull();
  });
  it("reads the verified terms from the headline block", () => {
    expect(verifiedTerms({ verified: { log10_bf: 0, terms: ["earth_unreached", "radio"], log10_bf_by_term: {} } })).toEqual(["earth_unreached", "radio"]);
    expect(verifiedTerms(null)).toEqual([]);
  });
});

describe("sweepSeries (Tier-0 lookback_window_t_sweep output)", () => {
  const row = (geometry: string, gyr: number, bf: number | null, slow: string, fast: string): SweepRow => ({
    geometry,
    lookback_gyr: gyr,
    hypotheses: { frequent_slow_expanders: { local_approx: slow }, rare_fast_expanders: { local_approx: fast } },
    log10_bf_headline_verified: bf,
  });
  const rows = [
    row("thin_disk_2d", 0.01, -2e-4, "VIOLATED", "VIOLATED"),
    row("thin_disk_2d", 5e-5, -2.2e-7, "ok", "ok"),
    row("thick_disk_3d", 5e-5, 1e-7, "ok", "ok"),
    row("thin_disk_2d", 1e-3, -6.6e-5, "ok", "VIOLATED"),
    row("finite_disk_3d", 1e-3, null, "valid_finite_galaxy", "valid_finite_galaxy"),
  ];
  it("groups by geometry and sorts each series by T", () => {
    const s = sweepSeries(rows);
    expect(s.map((x) => x.key)).toEqual(["thin_disk_2d", "thick_disk_3d", "finite_disk_3d"]);
    expect(s[0]!.points.map((p) => p.tKyr)).toEqual([50, 1000, 10000].map((v) => expect.closeTo(v, 6)));
    expect(s[0]!.points.map((p) => p.violated)).toEqual([false, true, true]);
    expect(s[0]!.points[1]!.log10Bf).toBe(-6.6e-5);
  });
  it("keeps a missing Bayes factor as null and recognises the finite disk", () => {
    const fin = sweepSeries(rows)[2]!.points[0]!;
    expect(fin.log10Bf).toBeNull();
    expect(fin.finite).toBe(true);
    expect(fin.violated).toBe(false);
  });
});

describe("axes", () => {
  it("uses the registry prior bounds, 50 kyr to 10 Myr, as the T domain", () => {
    expect(LOOKBACK_DOMAIN_KYR).toEqual([50, 10_000]);
    expect(lookbackDomainKyr([])).toEqual([50, 10_000]);
    expect(lookbackDomainKyr(nodeSeries(NUM, DEN, ["radio"]))).toEqual([50, 10_000]);
  });
  it("widens the T domain only for a point outside it", () => {
    const p = (tKyr: number) => ({ tKyr, log10Bf: 0, violated: false, finite: false });
    expect(lookbackDomainKyr([p(20), p(20_000)])).toEqual([20, 20_000]);
  });
  it("places T on a log axis with the 52.2 kyr cutoff just inside the left edge", () => {
    const sx = tScale([50, 10_000], [0, 1000]);
    expect(sx(50)).toBeCloseTo(0, 9);
    expect(sx(10_000)).toBeCloseTo(1000, 9);
    expect(sx(1000)).toBeCloseTo((1000 * Math.log10(20)) / Math.log10(200), 9);
    const cut = sx(52.185);
    expect(cut).toBeGreaterThan(0);
    expect(cut).toBeLessThan(10);
  });
  it("labels ticks at the bounds and at each decade", () => {
    expect(tTicksKyr([50, 10_000])).toEqual([50, 100, 1000, 10_000]);
    expect(tTicksKyr([50, 10_000]).map(fmtTKyr)).toEqual(["50 kyr", "100 kyr", "1 Myr", "10 Myr"]);
    expect(fmtTKyr(52.185)).toBe("52.2 kyr");
  });
  it("never zooms the BF axis tighter than the Jeffreys null band", () => {
    const tiny = nodeSeries(NUM, NUM, ["radio"]);
    expect(bfAxisHalfRange(tiny)).toBe(0.6);
    expect(bfAxisHalfRange([])).toBe(0.6);
    expect(bfAxisHalfRange([{ tKyr: 100, log10Bf: -2, violated: false, finite: false }])).toBeCloseTo(2.3, 12);
    expect(bfAxisHalfRange([{ tKyr: 100, log10Bf: null, violated: false, finite: false }])).toBe(0.6);
  });
  it("picks the shortest T_valid and ignores missing ones", () => {
    expect(shortestTValidKyr([5218.5, 52.185, null, undefined])).toBe(52.185);
    expect(shortestTValidKyr([null, undefined])).toBeNull();
    expect(shortestTValidKyr([])).toBeNull();
  });
  it("summarises a curve: range, peak and violated count", () => {
    const s = sweepSummary(nodeSeries(NUM, DEN, ["earth_unreached", "radio"]))!;
    expect(s.max).toBeCloseTo(0.518, 6);
    expect(s.peakTKyr).toBeCloseTo(6920, 6);
    expect(s.nViolated).toBe(4);
    expect(sweepSummary([])).toBeNull();
    expect(sweepSummary([{ tKyr: 1, log10Bf: null, violated: true, finite: false }])).toBeNull();
  });
});
