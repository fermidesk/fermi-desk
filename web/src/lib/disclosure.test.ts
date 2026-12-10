import { describe, expect, it } from "vitest";
import type { Health, Queue } from "../api";
import { INFRARED_TABS, RADIO_TABS, advancedOverrides, provenanceAlert, provenanceRows, queueTally } from "./disclosure";

const CLEAN = "969ae48e0a2f3f4b5c6d7e8f9a0b1c2d3e4f5a6b";
const health = (over: Partial<Health> = {}): Health =>
  ({
    git_sha: CLEAN,
    git_head: "main",
    catalog_sha256: "a".repeat(64),
    wise_calibration_sha256: "b".repeat(64),
    gaia_dr4_overlay_sha256: "51ff0873" + "0".repeat(56),
    receipt_schema_version: 5,
    ...over,
  }) as Health;

describe("header provenance popover rows", () => {
  it("lists git, catalog, WISE σ_sys, Gaia DR4, rng_seed and receipt, in that order", () => {
    const rows = provenanceRows(health(), 42);
    expect(rows.map((r) => r.key)).toEqual(["git", "catalog", "wise", "gaia_dr4", "seed", "receipt"]);
    expect(rows.find((r) => r.key === "seed")?.text).toBe("42");
    expect(rows.find((r) => r.key === "receipt")?.text).toBe("v5 · offline");
    expect(rows.find((r) => r.key === "gaia_dr4")?.sha).toBe("51ff0873" + "0".repeat(56));
    expect(rows.every((r) => !r.warn)).toBe(true);
  });

  it("flags a dirty tree on the git row and on the closed button, never hiding it", () => {
    const dirty = health({ git_sha: "dirty" });
    expect(provenanceRows(dirty, 42).find((r) => r.key === "git")?.warn).toBe(true);
    expect(provenanceAlert(dirty)).toBe("git tree not clean");
    expect(provenanceAlert(health())).toBeNull();
    expect(provenanceAlert(null)).toBeNull();
  });

  it("says 'not pinned' for a missing Gaia DR4 overlay and invents no digest", () => {
    const row = provenanceRows(health({ gaia_dr4_overlay_sha256: null }), 7).find((r) => r.key === "gaia_dr4");
    expect(row?.sha).toBeNull();
    expect(row?.text).toBe("not pinned");
  });

  it("shows dashes, not remembered values, while health is loading", () => {
    const rows = provenanceRows(null, 42);
    expect(rows.find((r) => r.key === "catalog")?.sha).toBeNull();
    expect(rows.find((r) => r.key === "receipt")?.text).toBe("v— · offline");
    expect(rows.find((r) => r.key === "git")?.warn).toBe(false);
  });
});

describe("Macro Desk advanced-control summary pills", () => {
  const base = {
    geometry: "thin_disk_2d" as const,
    diskProfile: "uniform" as const,
    marginalize: false,
    mergePolicy: "reject_duplicate_pointing_group" as const,
    earth: true,
    channels: ["radio", "infrared", "solar_system"] as const,
    seed: 42,
  };

  it("is empty when every secondary control is at its default", () => {
    expect(advancedOverrides({ ...base, channels: [...base.channels] })).toEqual([]);
  });

  it("names every active override so a collapsed drawer hides none", () => {
    const pills = advancedOverrides({
      ...base,
      geometry: "finite_disk_3d",
      diskProfile: "exponential",
      marginalize: true,
      mergePolicy: "union_targets_by_pointing",
      earth: false,
      channels: ["radio"],
      seed: 7,
    });
    expect(pills.map((p) => p.key)).toEqual(["disk", "lookback", "merge", "earth", "channels", "seed"]);
    expect(pills.find((p) => p.key === "disk")?.text).toContain("Exponential");
    expect(pills.find((p) => p.key === "channels")?.text).toBe("channels off: infrared, solar_system");
    expect(pills.every((p) => p.tone === "neutral")).toBe(true);
  });

  it("lists the disk profile under the finite Galaxy even at its default (it is live there)", () => {
    expect(advancedOverrides({ ...base, channels: [...base.channels], geometry: "finite_disk_3d" }).map((p) => p.key)).toEqual(["disk"]);
  });

  it("carries the amber warning states of the drawer's captions", () => {
    const unserved = advancedOverrides({ ...base, channels: [...base.channels], seed: 7, allowedSeeds: [42] });
    expect(unserved).toEqual([{ key: "seed", text: "seed 7 not served here", tone: "warn" }]);
    const guard = advancedOverrides({ ...base, channels: [...base.channels], mergePolicy: "union_targets_by_pointing", mergeGuardActive: true });
    expect(guard.find((p) => p.key === "merge")?.tone).toBe("warn");
    expect(advancedOverrides({ ...base, channels: [...base.channels], seed: 42, allowedSeeds: [42] })).toEqual([]);
  });
});

describe("Overview queue tally", () => {
  const job = (status: string) => ({ job_id: status + Math.random(), status });
  it("counts completed jobs over both queues and open ones separately", () => {
    const q = {
      tier1_archival: [job("completed"), job("completed"), job("open")],
      tier0_compute: [job("completed"), job("open"), job("claimed"), job("open")],
    } as unknown as Queue;
    expect(queueTally(q)).toEqual({ closed: 3, total: 7, open: 3, tier1: { closed: 2, total: 3 }, tier0: { closed: 1, total: 4 } });
    expect(queueTally(null)).toBeNull();
  });
});

describe("section tab copy", () => {
  it("gives every Radio and Infrared tab a plain-English label, a registry sub-label and a caption", () => {
    expect(RADIO_TABS.map((t) => t.id)).toEqual(["survey", "gaia", "beam"]);
    expect(INFRARED_TABS.map((t) => t.id)).toEqual(["psf", "large_n", "gate2"]);
    for (const t of [...RADIO_TABS, ...INFRARED_TABS]) {
      expect(t.label.length).toBeGreaterThan(5);
      expect(t.sub.length).toBeGreaterThan(2);
      expect(t.caption.length).toBeGreaterThan(40);
      expect(t.label).not.toMatch(/_/); // not a raw enum
    }
  });
});
