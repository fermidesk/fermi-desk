import { describe, expect, it } from "vitest";
import type { LargeNCampaign } from "../api";
import fixture from "./largeN.fixture.json";
import {
  bulkShift,
  campaignRows,
  campaignTitle,
  farTail,
  fmtCount,
  fmtFalseAlarm,
  fmtFloor,
  fmtInt,
  fmtInterval,
  fmtPValue,
  fmtRatePct,
  healthLargeN,
  lockedFloor,
  twoEffects,
  unpairedNote,
} from "./largeN";

// Trimmed verbatim copy of results.large_n_control_campaign from GET /api/infrared/drilldown
// (seed 42): the promoted artifact data/calibrations/wise_large_n_false_alarm.json.
const C = fixture as unknown as LargeNCampaign;

describe("fixture provenance", () => {
  it("is the pinned reproduced_archive artifact", () => {
    expect(C.file_sha256).toBe("dd4f1b35d89435e23f34354e67b37b8d6674d0dd91162f9d87b14443d31ca7a0");
    expect(C.data_tier).toBe("reproduced_archive");
    expect(C.n_withheld).toBe(1248);
    expect(C.n_patches).toBe(60);
  });
});

describe("number formatting", () => {
  it("formats counts with thousands separators", () => {
    expect(fmtInt(1248)).toBe("1,248");
    expect(fmtInt(77)).toBe("77");
    expect(fmtInt(null)).toBe("—");
    expect(fmtCount({ n_flagged: 41, n_stars: 1248 })).toBe("41/1,248");
  });
  it("formats rates, false alarms and exact intervals", () => {
    expect(fmtRatePct(41 / 1248)).toBe("3.29%");
    expect(fmtRatePct(15 / 1248, 1)).toBe("1.2%");
    expect(fmtRatePct(null)).toBe("—");
    expect(fmtFalseAlarm({ n_flagged: 41, n_stars: 1248, rate: 41 / 1248 })).toBe("41/1,248 = 3.29%");
    expect(fmtFalseAlarm({ n_flagged: 0, n_stars: 77, rate: 0 })).toBe("0/77 = 0.00%");
    expect(fmtInterval([0.02367662996904816, 0.0443060916715265])).toBe("[2.37–4.43%]");
    expect(fmtInterval([0, 0.0467780681604041])).toBe("[0.00–4.68%]");
  });
  it("formats p-values without ever printing a bare zero", () => {
    expect(fmtPValue(7.331690745976346e-8)).toBe("7.3e-8");
    expect(fmtPValue(0.4480710794859113)).toBe("0.448");
    expect(fmtPValue(0.014)).toBe("0.014");
    expect(fmtPValue(1.51e-14)).toBe("1.5e-14");
    expect(fmtPValue(0)).toBe("< 1e-300");
    expect(fmtPValue(null)).toBe("—");
  });
  it("prints the floor to four decimals", () => {
    expect(fmtFloor(C.locked_sigma_sys_arcsec)).toBe("0.4356″");
    expect(fmtFloor(0.5)).toBe("0.5000″");
    expect(fmtFloor(0)).toBe("0.0000″");
  });
});

describe("campaignRows", () => {
  const rows = campaignRows(C);
  it("lists Gate #1 then large-N for the locked, legacy and zero floors", () => {
    expect(rows.map((r) => `${r.floor}:${r.sample}`)).toEqual([
      "locked_gate1:gate1_withheld",
      "locked_gate1:large_n",
      "legacy_baseline:gate1_withheld",
      "legacy_baseline:large_n",
      "zero_floor:gate1_withheld",
      "zero_floor:large_n",
    ]);
    expect(rows.map((r) => r.sigmaSysArcsec.toFixed(4))).toEqual(["0.4356", "0.4356", "0.5000", "0.5000", "0.0000", "0.0000"]);
  });
  it("reproduces the primary row verbatim", () => {
    const p = rows.find((r) => r.primary)!;
    expect(p.sampleLabel).toBe("Large-N · n = 1,248 · |b| > 30°");
    expect(p.levels["3"].text).toBe("41/1,248 = 3.29%");
    expect(p.levels["3"].interval).toBe("[2.37–4.43%]");
    expect(p.levels["4"].count).toBe("20/1,248");
    expect(p.levels["4"].nFlagged).toBe(20);
    expect(p.levels["5"].nFlagged).toBe(15);
    expect(p.ksP).toBe("7.3e-8");
    expect(p.maxOffset).toBe("39.50");
    expect(rows.filter((r) => r.primary)).toHaveLength(1);
  });
  it("reproduces the Gate #1 reference row", () => {
    const g = rows[0]!;
    expect(g.sampleLabel).toBe("Gate #1 · n = 77 · |b| > 20°");
    expect(g.levels["3"].text).toBe("0/77 = 0.00%");
    expect(g.levels["3"].interval).toBe("[0.00–4.68%]");
    expect(g.ksP).toBe("0.448");
  });
  it("reproduces the legacy 0.500″ and zero-floor rows", () => {
    const legacy = rows.find((r) => r.floor === "legacy_baseline" && r.sample === "large_n")!;
    expect(legacy.levels["3"].text).toBe("30/1,248 = 2.40%");
    expect(legacy.levels["5"].nFlagged).toBe(14);
    const zero = rows.find((r) => r.floor === "zero_floor" && r.sample === "large_n")!;
    expect(zero.levels["3"].text).toBe("425/1,248 = 34.05%");
    expect(zero.ksP).toBe("< 1e-300");
    const zeroGate = rows.find((r) => r.floor === "zero_floor" && r.sample === "gate1_withheld")!;
    expect(zeroGate.levels["3"].text).toBe("11/77 = 14.29%");
  });
  it("puts the locked floor first whatever order the payload uses", () => {
    const shuffled = { ...C, gate1_comparison: { ...C.gate1_comparison, floors: [...C.gate1_comparison.floors].reverse() } };
    expect(campaignRows(shuffled)[0]!.floor).toBe("locked_gate1");
    expect(lockedFloor(shuffled)!.sigma_sys_arcsec).toBeCloseTo(0.4356, 4);
  });
});

describe("the two observed effects", () => {
  it("measures the bulk width shift against the locked floor", () => {
    const b = bulkShift(C)!;
    expect(b.lockedArcsec).toBeCloseTo(0.4356, 4);
    expect(b.freshArcsec).toBeCloseTo(0.4917, 4);
    expect(b.fraction).toBeCloseTo(0.1289, 3); // ~13% wider
    expect(b.freshInterval68[0]).toBeCloseTo(0.478, 3);
    expect(b.freshInterval68[1]).toBeCloseTo(0.501, 3);
  });
  it("isolates the tail that no floor absorbs", () => {
    const t = farTail(C)!;
    expect(t.n5Locked).toBe(15);
    expect(t.n5Fresh).toBe(15); // unchanged when the floor is re-fitted
    expect(t.rate5Locked).toBeCloseTo(15 / 1248, 12);
    expect(t.nFar).toBe(5);
    expect(t.farMinArcsec).toBeCloseTo(16.96, 2);
    expect(t.farMaxArcsec).toBeCloseTo(21.12, 2);
    expect(t.farMaxCatalogOffsetArcsec).toBeLessThan(0.2);
  });
  it("counts far centroids relative to the chosen cut", () => {
    expect(farTail(C, 5)!.nFar).toBe(7);
    expect(farTail(C, 100)!.nFar).toBe(0);
    expect(farTail(C, 100)!.farMinArcsec).toBeNull();
  });
  it("states both effects separately in plain English", () => {
    const e = twoEffects(C)!;
    expect(e.bulk).toContain("about 13% wider");
    expect(e.bulk).toContain("0.4917″ vs the locked 0.4356″");
    expect(e.bulk).toContain("not refitted");
    expect(e.tail).toContain("15 stars (1.2%) lie beyond 5σ at the locked floor and 15 still do");
    expect(e.tail).toContain("5 of them have W3 centroids 17″–21″ off-star");
    expect(e.tail).toContain("within 0.2″ of Gaia");
  });
  it("returns null rather than guessing when the payload lacks a piece", () => {
    const noFloor = { ...C, gate1_comparison: { ...C.gate1_comparison, floors: [] } };
    expect(farTail(noFloor)).toBeNull();
    expect(twoEffects(noFloor)).toBeNull();
    const noFresh = { ...C, fresh_sigma_sys: { ...C.fresh_sigma_sys, by_estimator_arcsec: {} } };
    expect(bulkShift(noFresh)).toBeNull();
  });
});

describe("labels", () => {
  it("builds the card title from the payload", () => {
    expect(campaignTitle(C)).toBe("Large-N Independent Control Campaign (N = 1,248 / 60 patches)");
  });
  it("says the samples are unpaired", () => {
    const n = unpairedNote(C);
    expect(n).toContain("77 Gate #1 stars (12 patches, |b| > 20°)");
    expect(n).toContain("1,248 large-N stars (60 patches, |b| > 30°)");
    expect(n).toContain("share 0 stars");
    expect(n).toContain("not a paired comparison");
  });
  it("formats the /api/health summary", () => {
    expect(healthLargeN({ n_flagged: 41, n_stars: 1248, rate: 41 / 1248, clopper_pearson_95: [0.02367662996904816, 0.0443060916715265] })).toBe("41/1,248 = 3.29% [2.37–4.43%]");
    expect(healthLargeN(null)).toBeNull();
  });
});
