import { describe, expect, it } from "vitest";
import type { IrCalibrationPoint, IrDrill } from "../api";
import {
  CANDIDATE_D_OFFSET_ARCSEC,
  bracketPoints,
  flipHalfDecades,
  flipPairs,
  flipVerdict,
  flipX,
  fmtLr,
  fmtLrTick,
  gaussianProfile,
  overlapAtCentre,
  overlapRows,
  profileCurve,
  psfReading,
  psfSources,
  sideCounts,
} from "./psf";

const ATLAS = 13.69;
const UNWISE = 7.5;

describe("gaussianProfile", () => {
  it("is 1 at the centre and exactly one half at half the FWHM", () => {
    expect(gaussianProfile(0, ATLAS)).toBe(1);
    expect(gaussianProfile(ATLAS / 2, ATLAS)).toBeCloseTo(0.5, 14);
    expect(gaussianProfile(-ATLAS / 2, ATLAS)).toBeCloseTo(0.5, 14);
    expect(gaussianProfile(UNWISE, UNWISE)).toBeCloseTo(1 / 16, 14);
  });
  it("shifts with its centre", () => {
    expect(gaussianProfile(1, UNWISE, 1)).toBe(1);
    expect(gaussianProfile(0, UNWISE, 1)).toBe(gaussianProfile(1, UNWISE));
  });
  it("is narrower for the unsmoothed PSF and rejects a bad width", () => {
    expect(gaussianProfile(5, UNWISE)).toBeLessThan(gaussianProfile(5, ATLAS));
    expect(Number.isNaN(gaussianProfile(1, 0))).toBe(true);
  });
  it("samples a symmetric curve", () => {
    const c = profileCurve(UNWISE, 0, 15, 31);
    expect(c).toHaveLength(31);
    expect(c[0]![0]).toBe(-15);
    expect(c[30]![0]).toBe(15);
    expect(c[15]).toEqual([0, 1]);
    expect(c[0]![1]).toBeCloseTo(c[30]![1], 14);
  });
});

describe("overlap of a neighbour with the star's centre", () => {
  it("shows a 1″ source is one blob under the Atlas PSF (Candidate D)", () => {
    expect(CANDIDATE_D_OFFSET_ARCSEC).toBe(1);
    expect(overlapAtCentre(1, ATLAS)).toBeCloseTo(Math.exp((-4 * Math.LN2) / ATLAS ** 2), 14);
    expect(overlapAtCentre(1, ATLAS)).toBeGreaterThan(0.98);
  });
  it("shows a 3.25″ blend still overlaps on unWISE, less than on Atlas", () => {
    const u = overlapAtCentre(3.25, UNWISE);
    const a = overlapAtCentre(3.25, ATLAS);
    expect(u).toBeCloseTo(0.594, 3);
    expect(a).toBeCloseTo(0.855, 3);
    expect(u).toBeLessThan(a);
    expect(u).toBeGreaterThan(0.5); // still above half maximum: unresolved
  });
});

const results = (gate: boolean, unwise: boolean) =>
  ({
    real_fits_gate2: gate ? { data_tier: "reproduced_archive", empirical_psf: { fwhm_gaussian_arcsec: ATLAS, fwhm_halfmax_arcsec: 12.9, nominal_fwhm_arcsec: 6.5 } } : null,
    unwise_w3_gate: unwise ? { data_tier: "reproduced_archive", empirical_psf: { fwhm_gaussian_arcsec: UNWISE, fwhm_halfmax_arcsec: 6.44, nominal_fwhm_arcsec: 6.5 } } : null,
  }) as unknown as IrDrill["results"];

describe("psfSources and overlapRows", () => {
  it("lists Atlas, unWISE and the nominal beam with their tiers", () => {
    const s = psfSources(results(true, true));
    expect(s.map((x) => x.key)).toEqual(["atlas", "unwise", "nominal"]);
    expect(s.map((x) => x.fwhmArcsec)).toEqual([13.69, 7.5, 6.5]);
    expect(s[1]!.halfmaxArcsec).toBe(6.44);
    expect(s.map((x) => x.tier)).toEqual(["reproduced_archive", "reproduced_archive", null]);
  });
  it("omits a source whose artifact is not pinned", () => {
    expect(psfSources(results(true, false)).map((x) => x.key)).toEqual(["atlas", "nominal"]);
    expect(psfSources(results(false, false))).toEqual([]);
  });
  it("computes both overlaps per source and reads them in plain English", () => {
    const rows = overlapRows(psfSources(results(true, true)), 3.25);
    expect(rows[0]!.atCandidateD).toBeCloseTo(0.985, 3);
    expect(rows[1]!.atBlendLimit).toBeCloseTo(0.594, 3);
    const text = psfReading(rows, 3.25);
    expect(text).toContain("99% of its peak");
    expect(text).toContain("13.69″ Atlas PSF");
    expect(text).toContain("3.25″ limit still overlaps at 59% of peak (Atlas: 86%)");
    expect(psfReading([], 3.25)).toBe("");
  });
});

// The six (floor, screen) rows of the seed-42 drill-down.
const FLIP_ROWS = [
  ["legacy_baseline", "none", 0.4933748341529407, 1.3805017016354584],
  ["legacy_baseline", "centroid", 0.3608070396579698, 1.3656527066054],
  ["legacy_baseline", "image", 0.41094641487277034, 1.3717949064405794],
  ["measured_reproduced_archive", "none", 0.4933748341529407, 1.3805017016354584],
  ["measured_reproduced_archive", "centroid", 0.30783580252026066, 1.3582016467926787],
  ["measured_reproduced_archive", "image", 0.3912534727850024, 1.36947225544194],
].map(([registration_floor, screen, s, z]) => ({
  registration_floor,
  screen,
  suazo_2024_subsample_convention: { lr: s, log10_lr: Math.log10(s as number) },
  zackrisson_2026_full_sample_critique: { lr: z, log10_lr: Math.log10(z as number) },
})) as unknown as IrDrill["results"]["contamination_flip"]["rows"];

const BRACKET: IrCalibrationPoint[] = [
  { calibration_id: "c25_fp0p1x", completeness: 0.25, false_positive_rate: 1.1e-6, expected_false_positives: 0.22, log10_lr: -2.418, lr: 0.0038186273525729095 },
  { calibration_id: "c75_fp0p1x", completeness: 0.75, false_positive_rate: 1.1e-6, expected_false_positives: 0.22, log10_lr: -4.567, lr: 2.7126093666736714e-5 },
  { calibration_id: "c75_fp5x", completeness: 0.75, false_positive_rate: 5.5e-5, expected_false_positives: 11, log10_lr: 0.0936, lr: 1.2404532491186913 },
  { calibration_id: "broken", completeness: 0.5, false_positive_rate: 1e-5, expected_false_positives: 2, log10_lr: null, lr: null },
];

describe("flipPairs", () => {
  const pairs = flipPairs(FLIP_ROWS);
  it("builds one Suazo / Zackrisson pair per floor and screen", () => {
    expect(pairs).toHaveLength(6);
    expect(pairs[4]).toEqual({
      label: "measured floor · centroid screen",
      registrationFloor: "measured_reproduced_archive",
      screen: "centroid",
      suazo: 0.30783580252026066,
      zackrisson: 1.3582016467926787,
      flips: true,
    });
    expect(pairs[0]!.label).toBe("legacy floor · no screen");
  });
  it("detects that every pair crosses LR = 1", () => {
    expect(pairs.every((p) => p.flips)).toBe(true);
    expect(pairs.every((p) => p.suazo! < 1 && p.zackrisson! > 1)).toBe(true);
  });
  it("does not call a same-side or incomplete pair a flip", () => {
    const same = flipPairs([{ registration_floor: "legacy_baseline", screen: "none", suazo_2024_subsample_convention: { lr: 0.4 }, zackrisson_2026_full_sample_critique: { lr: 0.9 } }] as never);
    expect(same[0]!.flips).toBe(false);
    const missing = flipPairs([{ registration_floor: "legacy_baseline", screen: "none", suazo_2024_subsample_convention: { lr: 0.4 } }] as never);
    expect(missing[0]!.zackrisson).toBeNull();
    expect(missing[0]!.flips).toBe(false);
    const atOne = flipPairs([{ registration_floor: "x", screen: "none", suazo_2024_subsample_convention: { lr: 1 }, zackrisson_2026_full_sample_critique: { lr: 2 } }] as never);
    expect(atOne[0]!.flips).toBe(false);
  });
});

describe("log LR strip centred at LR = 1", () => {
  it("drops unusable bracket points", () => {
    const b = bracketPoints(BRACKET);
    expect(b.map((x) => x.id)).toEqual(["c25_fp0p1x", "c75_fp0p1x", "c75_fp5x"]);
    expect(bracketPoints(null)).toEqual([]);
  });
  it("chooses a symmetric whole-decade half-width", () => {
    expect(flipHalfDecades(flipPairs(FLIP_ROWS).flatMap((p) => [p.suazo, p.zackrisson]))).toBe(1);
    expect(flipHalfDecades(bracketPoints(BRACKET).map((b) => b.lr))).toBe(5);
    expect(flipHalfDecades([])).toBe(1);
    expect(flipHalfDecades([0.1, 10])).toBe(1);
    expect(flipHalfDecades([null, 100.5])).toBe(3);
  });
  it("puts LR = 1 exactly in the middle and decades at equal steps", () => {
    expect(flipX(1, 1, 100, 500)).toBe(300);
    expect(flipX(10, 1, 100, 500)).toBeCloseTo(500, 9);
    expect(flipX(0.1, 1, 100, 500)).toBeCloseTo(100, 9);
    expect(flipX(1, 5, 100, 500)).toBe(300);
    expect(flipX(1e-5, 5, 100, 500)).toBeCloseTo(100, 9);
    // Suazo left of centre, Zackrisson right of centre.
    expect(flipX(0.30783580252026066, 1, 100, 500)).toBeLessThan(300);
    expect(flipX(1.3582016467926787, 1, 100, 500)).toBeGreaterThan(300);
  });
  it("counts points on each side of LR = 1", () => {
    expect(sideCounts([0.5, 0.2, 1.4, 1])).toEqual({ below: 2, above: 1, at: 1 });
  });
  it("states the reversal, and that the bracket straddles LR = 1", () => {
    const v = flipVerdict(flipPairs(FLIP_ROWS), bracketPoints(BRACKET));
    expect(v).toContain("All 6 floor / screen pairs flip");
    expect(v).toContain("3-point calibration bracket also straddles LR = 1 (2 below, 1 above)");
    expect(v).toContain("illustrative assumption, not by data");
  });
  it("reports partial and one-sided cases without overstating them", () => {
    const pairs = flipPairs(FLIP_ROWS).map((p, i) => (i === 0 ? { ...p, flips: false } : p));
    expect(flipVerdict(pairs, [])).toBe("5 of 6 floor / screen pairs flip across LR = 1.");
    expect(flipVerdict([], [])).toBe("No contamination pairs available.");
    const oneSided = flipVerdict(flipPairs(FLIP_ROWS), bracketPoints(BRACKET.slice(0, 2)));
    expect(oneSided).toContain("stays on one side of LR = 1 (2 below, 0 above)");
  });
  it("formats LR values and decade ticks", () => {
    expect(fmtLr(0.30783580252026066)).toBe("0.308");
    expect(fmtLr(1.3582016467926787)).toBe("1.36");
    expect(fmtLr(2.7126093666736714e-5)).toBe("2.7e-5");
    expect(fmtLr(null)).toBe("—");
    expect(fmtLrTick(0)).toBe("1");
    expect(fmtLrTick(1)).toBe("10");
    expect(fmtLrTick(-1)).toBe("0.1");
    expect(fmtLrTick(-5)).toBe("1e-5");
  });
});
