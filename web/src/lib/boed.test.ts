import { describe, expect, it } from "vitest";
import type { Tier1Job } from "../api";
import {
  decadeDomain,
  efficiencyContours,
  effortHours,
  fmtEig,
  fmtHours,
  fmtRate,
  pointSummary,
  realizedEig,
  realizedShare,
  scatterDomains,
  scatterPoints,
} from "./boed";

// The two Tier-1 jobs of the v0.2.3a queue (numbers from GET /api/queue).
const WISE = {
  job_id: "wise_independent_control_fields",
  status: "completed",
  expected_eig_bits: 1.0584046518865087,
  utility_score: 0.21168093037730173,
  est_cpu_seconds: 3600,
  est_reviewer_minutes: 240,
  eig_details: {},
  linked_evidence: {
    linked_archival_job: "wise_independent_control_fields",
    statement: "",
    large_n_control_campaign: {
      realized: {
        same_definition_at_realized_n: { eig_bits: 0.016440858609082024, fraction_of_prediction: 0.015533622778185747, n_control_stars: 1248, note: "" },
        screen_false_alarm_update: { realized_information_bits: 4.365655561199028, quantity: "", definition: "" },
        commensurability: { commensurable: false, note: "" },
      },
    },
  },
} as unknown as Tier1Job;

const BACKGROUND = {
  job_id: "wlodarczyk_sroka_288k_background_extension",
  status: "completed",
  expected_eig_bits: 0.014522573794389263,
  utility_score: 0.004586075935070294,
  est_cpu_seconds: 600,
  est_reviewer_minutes: 180,
  eig_details: { radio_mode_primary: "distance_scaled_eirp" },
  linked_evidence: {
    kind: "background_field_eig",
    comparison: [
      { radio_mode: "flat_probability", label: "unphysical", physical: false, realized_eig_bits: 0.6506810175970102 },
      { radio_mode: "distance_scaled_eirp", label: "physical", physical: true, realized_eig_bits: 0.002347208580337587 },
    ],
  },
} as unknown as Tier1Job;

const OPEN = { job_id: "future_job", status: "open", expected_eig_bits: 0.3, utility_score: 0.15, est_cpu_seconds: 3600, est_reviewer_minutes: 60, eig_details: {}, linked_evidence: null } as unknown as Tier1Job;

describe("effortHours", () => {
  it("adds CPU and reviewer time, reproducing the queue's bits/hr", () => {
    expect(effortHours(WISE)).toBe(5);
    expect(WISE.expected_eig_bits / effortHours(WISE)).toBeCloseTo(WISE.utility_score, 12);
    expect(effortHours(BACKGROUND)).toBeCloseTo(600 / 3600 + 3, 12);
    expect(BACKGROUND.expected_eig_bits / effortHours(BACKGROUND)).toBeCloseTo(BACKGROUND.utility_score, 12);
  });
});

describe("realizedEig", () => {
  it("uses the job's own definition at the realized sample size for the WISE campaign", () => {
    const r = realizedEig(WISE)!;
    expect(r.bits).toBe(0.016440858609082024);
    expect(r.basis).toBe("same definition at realized N = 1,248");
    // Never the KL update of the screen's rate: that is a different quantity.
    expect(r.bits).not.toBe(4.365655561199028);
  });
  it("uses the primary (physical) radio mode for the background field", () => {
    const r = realizedEig(BACKGROUND)!;
    expect(r.bits).toBe(0.002347208580337587);
    expect(r.basis).toBe("realized, distance_scaled_eirp (physical)");
  });
  it("falls back to the physical row when the primary mode is not named", () => {
    const j = { ...BACKGROUND, eig_details: {} } as Tier1Job;
    expect(realizedEig(j)!.bits).toBe(0.002347208580337587);
  });
  it("is null for open jobs and for completed jobs without comparable evidence", () => {
    expect(realizedEig(OPEN)).toBeNull();
    expect(realizedEig({ ...WISE, status: "open" } as Tier1Job)).toBeNull();
    expect(realizedEig({ ...WISE, linked_evidence: { linked_archival_job: "x", statement: "" } } as unknown as Tier1Job)).toBeNull();
    expect(realizedEig({ ...BACKGROUND, linked_evidence: { kind: "background_field_eig", comparison: [] } } as unknown as Tier1Job)).toBeNull();
  });
});

describe("scatterPoints", () => {
  const pts = scatterPoints([BACKGROUND, OPEN, WISE]);
  it("ranks by predicted bits per hour", () => {
    expect(pts.map((p) => p.jobId)).toEqual(["wise_independent_control_fields", "future_job", "wlodarczyk_sroka_288k_background_extension"]);
    expect(pts.map((p) => p.rank)).toEqual([1, 2, 3]);
    expect(pts[0]!.bitsPerHour).toBeCloseTo(0.2117, 4);
  });
  it("separates completed jobs (prediction + realized) from open ones", () => {
    expect(pts[0]!.completed).toBe(true);
    expect(pts[0]!.realized!.bits).toBeCloseTo(0.01644, 5);
    expect(pts[0]!.predictedBits).toBeCloseTo(1.0584, 4); // the prediction is kept, not overwritten
    expect(pts[1]!.completed).toBe(false);
    expect(pts[1]!.realized).toBeNull();
  });
  it("skips jobs that cannot be placed on log axes", () => {
    const zero = { ...OPEN, job_id: "zero_bits", expected_eig_bits: 0 } as Tier1Job;
    const free = { ...OPEN, job_id: "no_effort", est_cpu_seconds: 0, est_reviewer_minutes: 0 } as Tier1Job;
    expect(scatterPoints([zero, free])).toEqual([]);
  });
});

describe("axes and contours", () => {
  it("encloses values in whole decades", () => {
    expect(decadeDomain([3.17, 5])).toEqual([1, 10]);
    expect(decadeDomain([0.00235, 1.058])).toEqual([0.001, 10]);
    expect(decadeDomain([1, 10])).toEqual([1, 10]);
    expect(decadeDomain([5])).toEqual([1, 10]);
    expect(decadeDomain([])).toEqual([0.1, 10]);
    expect(decadeDomain([3, 5], 1)).toEqual([0.1, 100]);
  });
  it("covers predicted and realized values", () => {
    const d = scatterDomains(scatterPoints([BACKGROUND, WISE]));
    expect(d.hours).toEqual([1, 10]);
    expect(d.bits).toEqual([0.001, 10]);
  });
  it("draws one iso-efficiency line per decade of bits/hr that crosses the plot", () => {
    const d = { hours: [1, 10] as const, bits: [0.001, 10] as const };
    const c = efficiencyContours(d);
    expect(c.map((x) => x.bitsPerHour)).toEqual([0.001, 0.01, 0.1, 1].map((v) => expect.closeTo(v, 12)));
    for (const line of c) {
      // Every point of a contour has the same bits / hour.
      expect(line.a[1] / line.a[0]).toBeCloseTo(line.bitsPerHour, 9);
      expect(line.b[1] / line.b[0]).toBeCloseTo(line.bitsPerHour, 9);
      for (const p of [line.a, line.b]) {
        expect(p[0]).toBeGreaterThanOrEqual(1 - 1e-9);
        expect(p[0]).toBeLessThanOrEqual(10 + 1e-9);
        expect(p[1]).toBeGreaterThanOrEqual(0.001 - 1e-12);
        expect(p[1]).toBeLessThanOrEqual(10 + 1e-9);
      }
    }
  });
  it("clips a contour that leaves through the top of the plot", () => {
    const top = efficiencyContours({ hours: [1, 10], bits: [0.001, 10] }).find((x) => Math.abs(x.bitsPerHour - 1) < 1e-9)!;
    expect(top.a[0]).toBeCloseTo(1, 9);
    expect(top.a[1]).toBeCloseTo(1, 9);
    expect(top.b[0]).toBeCloseTo(10, 9);
    expect(top.b[1]).toBeCloseTo(10, 9);
    const steep = efficiencyContours({ hours: [1, 100], bits: [0.1, 10] }).find((x) => Math.abs(x.bitsPerHour - 1) < 1e-9)!;
    expect(steep.b[0]).toBeCloseTo(10, 9); // leaves at bits = 10, i.e. 10 hours
    expect(steep.b[1]).toBeCloseTo(10, 9);
  });
});

describe("formatting", () => {
  it("formats hours, bits, rates and shares", () => {
    expect(fmtHours(5)).toBe("5 h");
    expect(fmtHours(3.1666)).toBe("3.2 h");
    expect(fmtEig(1.0584046518865087)).toBe("1.06");
    expect(fmtEig(0.014522573794389263)).toBe("0.0145");
    expect(fmtEig(0.002347208580337587)).toBe("0.00235");
    expect(fmtEig(4.2e-6)).toBe("4.2e-6");
    expect(fmtRate(0.1)).toBe("0.1 bits/hr");
    expect(fmtRate(1)).toBe("1 bits/hr");
    expect(fmtRate(0.001)).toBe("1e-3 bits/hr");
  });
  it("summarises a completed job with its prediction and its realized value", () => {
    const [wise, , bg] = scatterPoints([BACKGROUND, OPEN, WISE]);
    expect(realizedShare(wise!)).toBe("1.6%");
    expect(realizedShare(bg!)).toBe("16%");
    expect(pointSummary(wise!)).toBe(
      "wise_independent_control_fields: 1.06 bits predicted over 5 h (0.212 bits/hr) — completed: 0.0164 bits realized (1.6% of the prediction; same definition at realized N = 1,248)",
    );
  });
  it("summarises an open job without inventing a realized value", () => {
    const open = scatterPoints([OPEN])[0]!;
    expect(realizedShare(open)).toBeNull();
    expect(pointSummary(open)).toBe("future_job: 0.3 bits predicted over 2 h (0.15 bits/hr) — open");
  });
});
