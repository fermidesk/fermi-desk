import { describe, expect, it } from "vitest";
import { DRAWER_CLOSED, DRAWER_SECTIONS, DRAWER_TITLE, drawerReducer, type DrawerAction, type DrawerState } from "./drawer";

const run = (state: DrawerState, ...actions: DrawerAction[]) => actions.reduce(drawerReducer, state);
const OPEN: DrawerState = { open: true };

describe("drawer state", () => {
  it("starts closed: it never covers the desk unprompted", () => {
    expect(DRAWER_CLOSED).toEqual({ open: false });
  });
  it("opens from the header button and toggles", () => {
    expect(run(DRAWER_CLOSED, { type: "open" })).toEqual(OPEN);
    expect(run(DRAWER_CLOSED, { type: "toggle" })).toEqual(OPEN);
    expect(run(OPEN, { type: "toggle" })).toEqual(DRAWER_CLOSED);
    expect(run(OPEN, { type: "open" })).toBe(OPEN); // already open: same state object
  });
  it("closes on the close button, a backdrop click and Escape", () => {
    expect(run(OPEN, { type: "close" })).toEqual(DRAWER_CLOSED);
    expect(run(OPEN, { type: "backdrop" })).toEqual(DRAWER_CLOSED);
    expect(run(OPEN, { type: "key", key: "Escape" })).toEqual(DRAWER_CLOSED);
  });
  it("ignores other keys and ignores Escape while closed", () => {
    expect(run(OPEN, { type: "key", key: "Enter" })).toBe(OPEN);
    expect(run(OPEN, { type: "key", key: "a" })).toBe(OPEN);
    expect(run(DRAWER_CLOSED, { type: "key", key: "Escape" })).toBe(DRAWER_CLOSED);
    expect(run(DRAWER_CLOSED, { type: "close" })).toBe(DRAWER_CLOSED);
    expect(run(DRAWER_CLOSED, { type: "backdrop" })).toBe(DRAWER_CLOSED);
  });
  it("survives an open / Escape / reopen sequence", () => {
    expect(run(DRAWER_CLOSED, { type: "open" }, { type: "key", key: "Escape" }, { type: "open" })).toEqual(OPEN);
  });
});

describe("drawer content", () => {
  const text = (id: string) => {
    const s = DRAWER_SECTIONS.find((x) => x.id === id)!;
    return [s.title, s.lead, ...s.items.map((i) => `${i.term} ${i.text}`), s.rule].join(" ");
  };

  it("is titled as in the header and covers the four recurring concepts in order", () => {
    expect(DRAWER_TITLE).toBe("How to Read This Desk");
    expect(DRAWER_SECTIONS.map((s) => s.id)).toEqual(["bayes", "tiers", "earth", "quarantine"]);
    for (const s of DRAWER_SECTIONS) {
      expect(s.title.length).toBeGreaterThan(0);
      expect(s.lead.length).toBeGreaterThan(40);
      expect(s.items.length).toBeGreaterThanOrEqual(2);
      expect(s.rule.length).toBeGreaterThan(40);
    }
  });
  it("explains log10 BF with the ±0.5 / ±1 / ±2 Jeffreys edges and null results", () => {
    const t = text("bayes");
    expect(t).toContain("|log10 BF| < 0.5");
    expect(t).toContain("0.5 to 1");
    expect(t).toContain("1 to 2");
    expect(t).toContain("above 2");
    expect(t).toContain("Null separation");
    expect(t).toContain("A null is a result, not a failure");
  });
  it("names the three data tiers with their colours and the hold-out rule", () => {
    const s = DRAWER_SECTIONS.find((x) => x.id === "tiers")!;
    expect(s.items.map((i) => [i.term, i.tier])).toEqual([
      ["published_catalog", "published"],
      ["reproduced_archive", "archive"],
      ["illustrative_calibration", "illustrative"],
    ]);
    const t = text("tiers");
    expect(t).toContain("Emerald");
    expect(t).toContain("Cyan");
    expect(t).toContain("Amber");
    expect(t).toContain("held out of the verified headline");
  });
  it("explains Earth-unreached conditioning and its finite-Galaxy assumptions", () => {
    const t = text("earth");
    expect(t).toContain("no settlement front has reached Earth");
    expect(t).toContain("finite_disk_3d");
    expect(t).toContain("R_gal (15 kpc)");
    expect(t).toContain("density profile");
    expect(t).toContain("lookback window T");
  });
  it("explains the Tier-3 quarantine, zero score and the fragility audit", () => {
    const t = text("quarantine");
    expect(t).toContain("Zoo");
    expect(t).toContain("Dark Forest");
    expect(t).toContain("ZERO EMPIRICAL SCORE");
    expect(t).toContain("compliance-fragility audit");
    expect(t).toContain("monoculture");
  });
  it("states no model result: every number in it is a fixed threshold or registry constant", () => {
    const all = DRAWER_SECTIONS.map((s) => text(s.id)).join(" ");
    // Headline values, counts and campaign rates live in the views, never in the drawer.
    for (const live of ["692", "1,248", "3.29", "52.2", "0.4356", "1,176"]) expect(all).not.toContain(live);
  });
});
