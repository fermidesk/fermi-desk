import { describe, expect, it } from "vitest";
import { JEFFREYS_EDGES, headlineSentence, jeffreysHalfWidth, jeffreysReading, layoutJeffreys, termInputs, type TermInput } from "./jeffreys";

const GEOM = { x0: 100, x1: 600, y0: 20, rowHeight: 16, rowGap: 8 };

// The seed-42 default comparison (thin_disk_2d, flat_probability), values from the receipt.
const DEFAULT_TERMS: TermInput[] = [
  { term: "earth_unreached", log10Bf: -8.673617379884035e-19, tiers: [], inHeadline: true },
  { term: "radio", log10Bf: -6.617240939523576e-5, tiers: ["published_catalog", "reproduced_archive"], inHeadline: true },
  { term: "solar_system", log10Bf: 0, tiers: ["illustrative_calibration"], inHeadline: false },
  { term: "infrared", log10Bf: 0.12884298921632542, tiers: ["illustrative_calibration", "published_catalog"], inHeadline: false },
];
const DEFAULT_HEADLINE = -6.617240939523663e-5;

describe("jeffreysReading", () => {
  it("uses the ±0.5 / ±1 / ±2 edges", () => {
    expect(JEFFREYS_EDGES).toEqual([0.5, 1, 2]);
    expect(jeffreysReading(0).kind).toBe("null");
    expect(jeffreysReading(0.499).kind).toBe("null");
    expect(jeffreysReading(-0.499).kind).toBe("null");
    expect(jeffreysReading(0.5).kind).toBe("substantial");
    expect(jeffreysReading(-0.99).kind).toBe("substantial");
    expect(jeffreysReading(1).kind).toBe("strong");
    expect(jeffreysReading(-1.99).kind).toBe("strong");
    expect(jeffreysReading(2).kind).toBe("decisive");
    expect(jeffreysReading(-7).kind).toBe("decisive");
  });
  it("never assigns a side inside the null band", () => {
    expect(jeffreysReading(0.3).side).toBe("neither");
    expect(jeffreysReading(-0.3).side).toBe("neither");
    expect(jeffreysReading(0.7).side).toBe("numerator");
    expect(jeffreysReading(-0.7).side).toBe("denominator");
  });
  it("reports a missing value as unknown, not as a null result", () => {
    expect(jeffreysReading(null).kind).toBe("unknown");
    expect(jeffreysReading(undefined).kind).toBe("unknown");
    expect(jeffreysReading(Number.NaN).kind).toBe("unknown");
    expect(jeffreysReading(Number.POSITIVE_INFINITY).kind).toBe("unknown");
  });
});

describe("jeffreysHalfWidth", () => {
  it("keeps the ±2 decisive edge on screen and never zooms in on small values", () => {
    expect(jeffreysHalfWidth([DEFAULT_HEADLINE, 0.1288])).toBe(2.5);
    expect(jeffreysHalfWidth([])).toBe(2.5);
    expect(jeffreysHalfWidth([null, undefined, Number.NaN])).toBe(2.5);
    expect(jeffreysHalfWidth([2.3])).toBe(2.5);
  });
  it("widens for values beyond the default axis", () => {
    expect(jeffreysHalfWidth([-4.57])).toBe(6);
    expect(jeffreysHalfWidth([3, -1])).toBe(4);
  });
});

describe("layoutJeffreys", () => {
  const L = layoutJeffreys(DEFAULT_TERMS, DEFAULT_HEADLINE, GEOM);

  it("centres zero and places the Jeffreys edges linearly", () => {
    expect(L.halfWidth).toBe(2.5);
    expect(L.xZero).toBe(350);
    const at = (v: number) => L.edges.find((e) => e.value === v)!.x;
    expect(at(0.5)).toBe(400);
    expect(at(-0.5)).toBe(300);
    expect(at(1)).toBe(450);
    expect(at(-2)).toBe(150);
    expect(L.edges.map((e) => e.value)).toEqual([-2, -1, -0.5, 0.5, 1, 2]);
  });
  it("draws one centred null band and mirrored outer bands", () => {
    const nulls = L.bands.filter((b) => b.kind === "null");
    expect(nulls).toEqual([{ kind: "null", x0: 300, x1: 400 }]);
    for (const kind of ["substantial", "strong", "decisive"] as const) {
      const [right, left] = L.bands.filter((b) => b.kind === kind);
      expect(right!.x0 - 350).toBeCloseTo(350 - left!.x1, 9);
      expect(right!.x1 - 350).toBeCloseTo(350 - left!.x0, 9);
    }
    const decisive = L.bands.filter((b) => b.kind === "decisive");
    expect(decisive[0]).toEqual({ kind: "decisive", x0: 550, x1: 600 });
  });
  it("draws each term to true scale: positive right of zero, negative left", () => {
    const ir = L.rows.find((r) => r.term === "infrared")!;
    expect(ir.x0).toBe(350);
    expect(ir.x1).toBeCloseTo(350 + 0.12884298921632542 * 100, 9);
    expect(ir.tier).toBe("illustrative");
    const radio = L.rows.find((r) => r.term === "radio")!;
    expect(radio.x1).toBe(350);
    expect(radio.x0).toBeLessThan(350);
    expect(350 - radio.x0).toBeLessThan(0.01); // a real null: sub-pixel, not padded
    expect(radio.tier).toBe("archive");
  });
  it("classifies tiers per row and keeps headline membership", () => {
    expect(L.rows.map((r) => r.tier)).toEqual(["model", "archive", "illustrative", "illustrative"]);
    expect(L.rows.map((r) => r.inHeadline)).toEqual([true, true, false, false]);
  });
  it("stacks rows top to bottom and marks the headline", () => {
    expect(L.rows.map((r) => r.y)).toEqual([20, 44, 68, 92]);
    expect(L.plot.y1).toBe(108);
    expect(L.xHeadline).toBeCloseTo(350 + DEFAULT_HEADLINE * 100, 9);
  });
  it("handles a missing term value and a missing headline", () => {
    const M = layoutJeffreys([{ term: "radio", log10Bf: null, tiers: [], inHeadline: false }], null, GEOM);
    expect(M.rows[0]!.xValue).toBeNull();
    expect(M.rows[0]!.x0).toBe(M.xZero);
    expect(M.rows[0]!.x1).toBe(M.xZero);
    expect(M.xHeadline).toBeNull();
  });
  it("rescales every element together when a value exceeds the default axis", () => {
    const W = layoutJeffreys([{ term: "infrared", log10Bf: -4.57, tiers: ["illustrative_calibration"], inHeadline: true }], -4.57, GEOM);
    expect(W.halfWidth).toBe(6);
    expect(W.rows[0]!.x0).toBeCloseTo(350 - (4.57 / 6) * 250, 9);
    expect(W.edges.find((e) => e.value === 2)!.x).toBeCloseTo(350 + (2 / 6) * 250, 9);
    expect(W.ticks.map((t) => t.value)).toEqual([-6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6]);
  });
});

describe("termInputs", () => {
  const order = ["earth_unreached", "radio", "solar_system", "radio+solar_system", "infrared"];
  it("orders the terms and marks which ones are in the reported headline", () => {
    const t = termInputs({ infrared: 0.13, radio: -6e-5, earth_unreached: 0 }, { radio: ["published_catalog"], infrared: ["illustrative_calibration"] }, ["earth_unreached", "radio"], order);
    expect(t.map((x) => x.term)).toEqual(["earth_unreached", "radio", "infrared"]);
    expect(t.map((x) => x.inHeadline)).toEqual([true, true, false]);
    expect(t[0]!.tiers).toEqual([]);
  });
  it("keeps a term the order list does not know (no silent drop)", () => {
    const t = termInputs({ radio: 0, laser: 0.2 }, {}, [], order);
    expect(t.map((x) => x.term)).toEqual(["radio", "laser"]);
  });
  it("handles the joint radio + Solar System term of an unconditioned run", () => {
    const t = termInputs({ "radio+solar_system": 3.6e-5, infrared: 0 }, {}, ["radio+solar_system"], order);
    expect(t.map((x) => x.term)).toEqual(["radio+solar_system", "infrared"]);
  });
});

describe("headlineSentence", () => {
  it("calls the default verified headline a null and a first-class result", () => {
    const s = headlineSentence(DEFAULT_HEADLINE, "frequent_slow_expanders", "rare_fast_expanders");
    expect(s).toContain("null band");
    expect(s).toContain("first-class result");
    expect(s).not.toContain("evidence for");
  });
  it("names the favoured hypothesis outside the null band", () => {
    expect(headlineSentence(1.2, "A", "B")).toBe("Strong evidence for A on the Jeffreys scale.");
    expect(headlineSentence(-0.7, "A", "B")).toBe("Substantial evidence for B on the Jeffreys scale.");
    expect(headlineSentence(-3, "A", "B")).toBe("Decisive evidence for B on the Jeffreys scale.");
  });
  it("does not invent a verdict for a missing headline", () => {
    expect(headlineSentence(null, "A", "B")).toBe("Headline not available yet.");
  });
});
