import { describe, expect, it } from "vitest";
import type { BackgroundAttenuation, EigComparisonRow } from "../api";
import { attenuationTerms, beamCurve, beamResponse, beamVerdict, eigBars, fmtBits, fmtFactor, offsetForResponse } from "./beam";

const FWHM = 8.4;

// Values from the promoted background-field artifact (v0.2.1c).
const ATT = {
  beam_response_at_cone_edge: 0.5,
  decomposition_of_the_median_ratio: { distance_term: 11369.878413191114, beam_term: 1.4192336926165992, note: "" },
} as unknown as BackgroundAttenuation;

const ROWS: EigComparisonRow[] = [
  {
    radio_mode: "flat_probability",
    label: "unphysical",
    physical: false,
    predicted_eig_bits: 0.827341791920764,
    realized_eig_bits: 0.6506810175970102,
    realized_over_predicted: 0.7864718354023716,
    realized_eig_bits_range_fkg_to_frechet: [0, 0.7000895745511692],
    realized_eig_bits_excluding_suspected_unmatched_primary: 0.6506789898544011,
    realized_information_bits_from_observed_null: 0.4677372197026715,
    data_tiers: ["illustrative_calibration", "reproduced_archive"],
  },
  {
    radio_mode: "distance_scaled_eirp",
    label: "physical",
    physical: true,
    predicted_eig_bits: 0.014522573794389263,
    realized_eig_bits: 0.002347208580337587,
    realized_over_predicted: 0.1616248341078784,
    realized_eig_bits_range_fkg_to_frechet: [0, 0.0024282060286989968],
    realized_eig_bits_excluding_suspected_unmatched_primary: 0.00234311187697264,
    realized_information_bits_from_observed_null: 4.225385840754808e-6,
    data_tiers: ["illustrative_calibration", "reproduced_archive"],
  },
];

describe("beamResponse: B(theta) = 2^(-4 (theta / FWHM)^2)", () => {
  it("is 1 on axis and exactly one half at half the FWHM (the 4.2′ cone edge)", () => {
    expect(beamResponse(0, FWHM)).toBe(1);
    expect(beamResponse(4.2, FWHM)).toBeCloseTo(0.5, 15);
    expect(beamResponse(FWHM, FWHM)).toBeCloseTo(1 / 16, 15);
  });
  it("matches the artifact's median validation star (theta = 2.985′ -> B = 0.7046)", () => {
    // The artifact stores the median theta and the median B separately (an even sample
    // averages its two middle stars), so they agree to ~1e-7, not to machine precision.
    expect(beamResponse(2.9849899394446293, FWHM)).toBeCloseTo(0.7046059059345446, 6);
    expect(1 / beamResponse(2.9849899394446293, FWHM)).toBeCloseTo(1.4192336926165992, 5);
  });
  it("falls monotonically and symmetrically", () => {
    let prev = 2;
    for (let t = 0; t <= 4.2; t += 0.1) {
      const b = beamResponse(t, FWHM);
      expect(b).toBeLessThan(prev);
      prev = b;
    }
    expect(beamResponse(-3, FWHM)).toBe(beamResponse(3, FWHM));
  });
  it("rejects a non-positive beam width", () => {
    expect(Number.isNaN(beamResponse(1, 0))).toBe(true);
  });
  it("inverts back to the offset", () => {
    expect(offsetForResponse(0.5, FWHM)).toBeCloseTo(4.2, 12);
    expect(offsetForResponse(1, FWHM)).toBeCloseTo(0, 12);
    expect(offsetForResponse(beamResponse(2.5, FWHM), FWHM)).toBeCloseTo(2.5, 12);
    expect(Number.isNaN(offsetForResponse(0, FWHM))).toBe(true);
    expect(Number.isNaN(offsetForResponse(1.2, FWHM))).toBe(true);
  });
});

describe("beamCurve", () => {
  it("samples from 0′ to the cone edge, ending at B = 0.5", () => {
    const c = beamCurve(FWHM, 4.2);
    expect(c[0]).toEqual([0, 1]);
    const last = c[c.length - 1]!;
    expect(last[0]).toBeCloseTo(4.2, 12);
    expect(last[1]).toBeCloseTo(0.5, 12);
    expect(c).toHaveLength(43);
  });
});

describe("attenuationTerms", () => {
  it("reports the beam and distance factors from the artifact", () => {
    const [beam, dist] = attenuationTerms(ATT);
    expect(beam!.key).toBe("beam");
    expect(beam!.factor).toBeCloseTo(1.4192, 4);
    expect(dist!.key).toBe("distance");
    expect(dist!.factor).toBeCloseTo(11369.88, 2);
  });
  it("scales the bars on a log axis from 1x, so the distance bar dwarfs the beam bar", () => {
    const [beam, dist] = attenuationTerms(ATT);
    expect(dist!.fraction).toBe(1);
    expect(beam!.fraction).toBeCloseTo(Math.log10(1.4192336926165992) / Math.log10(11369.878413191114), 12);
    expect(beam!.fraction).toBeLessThan(0.05);
  });
  it("gives a factor of 1 or less a zero-length bar", () => {
    const flat = { decomposition_of_the_median_ratio: { distance_term: 1, beam_term: 0.9, note: "" } } as unknown as BackgroundAttenuation;
    expect(attenuationTerms(flat).map((t) => t.fraction)).toEqual([0, 0]);
  });
});

describe("eigBars", () => {
  const bars = eigBars(ROWS);
  it("lists the physical mode first, predicted before realized", () => {
    expect(bars.map((b) => `${b.mode}:${b.kind}`)).toEqual([
      "distance_scaled_eirp:predicted",
      "distance_scaled_eirp:realized",
      "flat_probability:predicted",
      "flat_probability:realized",
    ]);
  });
  it("uses one linear axis, so the physical bars are nearly invisible beside the flat ones", () => {
    const by = (mode: string, kind: string) => bars.find((b) => b.mode === mode && b.kind === kind)!;
    expect(by("flat_probability", "predicted").fraction).toBe(1);
    expect(by("flat_probability", "realized").fraction).toBeCloseTo(0.6506810175970102 / 0.827341791920764, 12);
    expect(by("distance_scaled_eirp", "realized").fraction).toBeCloseTo(0.002347208580337587 / 0.827341791920764, 12);
    expect(by("distance_scaled_eirp", "realized").fraction).toBeLessThan(0.003);
  });
  it("handles an empty comparison", () => {
    expect(eigBars([])).toEqual([]);
  });
});

describe("formatting and verdict", () => {
  it("formats bits and factors", () => {
    expect(fmtBits(0.002347208580337587)).toBe("0.00235");
    expect(fmtBits(0.6506810175970102)).toBe("0.651");
    expect(fmtBits(0.014522573794389263)).toBe("0.0145");
    expect(fmtBits(0)).toBe("0");
    expect(fmtBits(4.2e-6)).toBe("4.20e-6");
    expect(fmtFactor(11369.878)).toBe("×11,370");
    expect(fmtFactor(1.4192)).toBe("×1.42");
  });
  it("explains the result from payload numbers only", () => {
    const s = beamVerdict(ATT, ROWS, 119947);
    expect(s).toContain("×1.42");
    expect(s).toContain("at most ×2 at the cone edge");
    expect(s).toContain("×11,370");
    expect(s).toContain("119,947 extra stars realize 0.00235 bits in the physical mode");
    expect(s).toContain("0.651 bits");
  });
  it("still states the attenuation when a mode is missing", () => {
    const s = beamVerdict(ATT, [ROWS[0]!], 10);
    expect(s).toContain("×11,370");
    expect(s).not.toContain("extra stars");
  });
});
