import { describe, expect, it } from "vitest";
import {
  CHANNEL_LABEL,
  CONTROL_HELP,
  DISK_PROFILE_CONTROL,
  EARTH_CONTROL,
  FLOOR_VIEW_CONTROL,
  GEOMETRY_CONTROL,
  ILLUSTRATIVE_CONTROL,
  QUEUE_TAB_CONTROL,
  RADIO_MODE_CONTROL,
  TABLE_TAB_CONTROL,
  channelsCaption,
  diskProfileCaption,
  earthCaption,
  floorViewCaption,
  geometryCaption,
  illustrativeCaption,
  lookbackCaption,
  pairFilterCaption,
  queueTabCaption,
  radioModeCaption,
  seedCaption,
  tableTabCaption,
} from "./controls";
import { DISK_PROFILE_OPTIONS, GEOMETRY_OPTIONS } from "./geometry";

describe("legibility audit (DESIGN.md Sec. 2)", () => {
  it("covers every control of the four views", () => {
    expect(Object.keys(CONTROL_HELP).sort()).toEqual(
      [
        "channels",
        "disk_profile",
        "earth_unreached",
        "geometry",
        "include_illustrative",
        "ir_floor_view",
        "ledger_filter",
        "marginalize_lookback",
        "queue_tab",
        "radio_mode",
        "radio_pair_filter",
        "seed",
        "table_tab",
      ].sort(),
    );
  });
  it("gives each control a plain-English label, a trade-off, an invariant and a CLI line", () => {
    for (const [key, c] of Object.entries(CONTROL_HELP)) {
      expect(c.label.length, key).toBeGreaterThan(5);
      expect(c.label, key).not.toMatch(/_/); // never a raw snake_case enum as the label
      expect(c.help.title.length, key).toBeGreaterThan(10);
      expect(c.help.tradeoff.length, key).toBeGreaterThan(80);
      expect(c.help.invariant.length, key).toBeGreaterThan(80);
      expect(c.help.cli.length, key).toBeGreaterThan(0);
      for (const line of c.help.cli) expect(line.length, key).toBeGreaterThan(3);
    }
  });
  it("cites the exact CLI flag of each model control", () => {
    expect(GEOMETRY_CONTROL.help.cli).toEqual(["--geometry thin_disk_2d", "--geometry thick_disk_3d", "--geometry finite_disk_3d"]);
    expect(DISK_PROFILE_CONTROL.help.cli.join(" ")).toContain("--disk-profile exponential");
    expect(RADIO_MODE_CONTROL.help.cli).toEqual([
      "--radio-mode flat_probability",
      "--radio-mode distance_scaled_eirp",
      "--radio-mode fixed_power_eirp --radio-mark beacon_1e13_w",
    ]);
    expect(EARTH_CONTROL.help.cli).toEqual(["--earth-condition", "--no-earth-condition"]);
    expect(ILLUSTRATIVE_CONTROL.help.cli).toEqual(["--include-illustrative"]);
    expect(CONTROL_HELP["marginalize_lookback"]!.help.cli).toEqual(["--marginalize-lookback"]);
    expect(CONTROL_HELP["seed"]!.help.cli).toEqual(["--seed 42"]);
    expect(CONTROL_HELP["channels"]!.help.cli[0]).toBe("--channels radio,infrared,solar_system");
    expect(QUEUE_TAB_CONTROL.help.cli[0]).toBe("uv run fermi-desk queue list");
    expect(FLOOR_VIEW_CONTROL.help.cli[1]).toContain("--sigma-sys 0.5");
  });
  it("labels every enum option in plain English", () => {
    for (const g of GEOMETRY_OPTIONS) expect(GEOMETRY_CONTROL.options[g]).not.toMatch(/_/);
    for (const p of DISK_PROFILE_OPTIONS) expect(DISK_PROFILE_CONTROL.options[p]).not.toMatch(/_/);
    expect(RADIO_MODE_CONTROL.options.flat_probability).toBe("Same chance for every star");
    expect(RADIO_MODE_CONTROL.options.distance_scaled_eirp).toBe("Brightness needed grows with distance");
    expect(RADIO_MODE_CONTROL.options.fixed_power_eirp).toBe("Fixed-Power EIRP");
    expect(Object.values(CHANNEL_LABEL).every((l) => !/_/.test(l))).toBe(true);
    expect(Object.values(TABLE_TAB_CONTROL.options)).toHaveLength(2);
  });
});

describe("dynamic captions change with the active option", () => {
  it("geometry: states what happens to earth_unreached and the validity limit", () => {
    const thin = geometryCaption("thin_disk_2d", 52.185);
    const thick = geometryCaption("thick_disk_3d", 52.185);
    const finite = geometryCaption("finite_disk_3d", null);
    expect(new Set([thin, thick, finite]).size).toBe(3);
    expect(thin).toContain("earth_unreached adds nothing");
    expect(thin).toContain("T_valid = 52.2 kyr");
    expect(thick).toContain("no longer holds exactly");
    expect(thick).toContain("T_valid = 52.2 kyr");
    expect(finite).toContain("R_gal = 15 kpc");
    expect(finite).toContain("No infinite-disk limit applies");
    expect(finite).not.toContain("T_valid");
    // The cutoff is quoted only when the receipt provides it.
    expect(geometryCaption("thin_disk_2d")).not.toContain("T_valid");
    expect(geometryCaption("thin_disk_2d", null)).not.toContain("kyr");
  });
  it("disk profile: both options affect verified terms", () => {
    expect(diskProfileCaption("uniform")).not.toBe(diskProfileCaption("exponential"));
    expect(diskProfileCaption("exponential")).toContain("2.6 kpc");
    for (const p of DISK_PROFILE_OPTIONS) expect(diskProfileCaption(p)).toContain("verified");
  });
  it("radio mode: says whether radio is in or out of the verified headline", () => {
    expect(radioModeCaption("flat_probability", true)).toContain("stays IN the verified headline");
    expect(radioModeCaption("distance_scaled_eirp", true)).toContain("HELD OUT of the verified headline");
    expect(radioModeCaption("fixed_power_eirp", true)).toContain("zero combined headline");
    expect(radioModeCaption("fixed_power_eirp", true)).toContain("illustrative_calibration");
    expect(radioModeCaption("flat_probability", false)).toBe("Radio channel is off: this choice changes nothing in the current run.");
    expect(radioModeCaption("distance_scaled_eirp", false)).toBe(radioModeCaption("flat_probability", false));
    expect(radioModeCaption("fixed_power_eirp", false)).toBe(radioModeCaption("flat_probability", false));
  });
  it("earth conditioning: on vs off", () => {
    expect(earthCaption(true)).toContain("enters the verified headline as a model term");
    expect(earthCaption(false)).toContain("dropped from the headline");
  });
  it("channels: lists what is active and what can reach the verified headline", () => {
    expect(channelsCaption(["radio", "infrared", "solar_system"], "flat_probability")).toBe(
      "Active: radio, infrared, solar_system. Verified headline uses: radio. Held out as illustrative: infrared, solar_system.",
    );
    expect(channelsCaption(["radio"], "flat_probability")).toBe("Active: radio. Verified headline uses: radio.");
    expect(channelsCaption(["solar_system", "radio"], "distance_scaled_eirp")).toBe(
      "Active: radio, solar_system. None of the active channels is verified-tier in this mode: the verified headline rests on the model term alone. Held out as illustrative: radio, solar_system.",
    );
    expect(channelsCaption(["radio"], "fixed_power_eirp")).toContain("Held out as illustrative: radio.");
    expect(channelsCaption(["infrared"], "flat_probability")).toContain("Held out as illustrative: infrared.");
  });
  it("seed: explains replay locally and the allowlist on a read-only host", () => {
    expect(seedCaption(42, null)).toContain("Seed 42 fixes every Monte Carlo draw");
    expect(seedCaption(7, null)).toContain("Seed 7");
    expect(seedCaption(42, [42])).toContain("served from this host's cache");
    expect(seedCaption(42, [42])).toContain("answers seed 42 only");
    expect(seedCaption(7, [42])).toContain("Seed 7 is not served here (HTTP 400)");
    expect(seedCaption(7, [7, 42])).toContain("answers seeds 7, 42 only");
    expect(seedCaption(42, [])).toContain("fixes every Monte Carlo draw");
  });
  it("include illustrative: off is the verified default, on is loudly not a bound", () => {
    expect(illustrativeCaption(false)).toContain("verified channels only");
    expect(illustrativeCaption(true)).toContain("NOT an observational bound");
  });
  it("lookback: fixed default vs the marginal over the prior", () => {
    expect(lookbackCaption(false)).toContain("fixed at the registry default (1 Myr)");
    expect(lookbackCaption(true, 16)).toContain("50 kyr–10 Myr (16 quadrature nodes");
    expect(lookbackCaption(true, 4)).toContain("(4 quadrature nodes");
    expect(lookbackCaption(true)).toContain("16 quadrature nodes");
  });
  it("table tab: both captions say the headline is unchanged", () => {
    expect(tableTabCaption("lr")).not.toBe(tableTabCaption("raw"));
    for (const t of ["lr", "raw"] as const) expect(tableTabCaption(t)).toContain("headline is unchanged");
  });
  it("IR floor view: quotes the live floors and keeps the grid illustrative", () => {
    expect(floorViewCaption("measured", 0.43558, 0.5)).toContain("σ_sys = 0.436″");
    expect(floorViewCaption("legacy", 0.43558, 0.5)).toContain("σ_sys = 0.500″");
    expect(floorViewCaption("delta", 0.43558, 0.5)).toContain("Measured (0.436″) minus legacy (0.500″)");
    for (const v of ["measured", "legacy", "delta"] as const) expect(floorViewCaption(v, 0.43558, 0.5)).toContain("Illustrative grid");
    expect(floorViewCaption("measured", null, null)).toContain("the measured value");
  });
  it("queue tab: counts jobs and reflects the server mode", () => {
    const counts = { open: 0, completed: 2, total: 2 };
    expect(queueTabCaption("t1", counts, true)).toContain("2 jobs (2 completed, 0 open) that need live archive data");
    expect(queueTabCaption("t0", { open: 4, completed: 0, total: 4 }, true)).toContain("This host is read-only");
    expect(queueTabCaption("t0", { open: 4, completed: 0, total: 4 }, false)).toContain("enabled on this local server");
    expect(queueTabCaption("t0", null, null)).toContain("Checking whether this server allows runs");
    expect(queueTabCaption("t1", { open: 1, completed: 0, total: 1 }, null)).toContain("1 job (0 completed, 1 open)");
  });
  it("radio pair filter: reports the match count and the sort", () => {
    expect(pairFilterCaption(9, 9, "", "separation_arcmin", true)).toBe(
      "All 9 pairs, sorted by separation (ascending). Display only: every star is still counted once.",
    );
    expect(pairFilterCaption(2, 9, " HIP ", "a", false)).toBe(
      "2 of 9 pairs match “HIP”, sorted by target name (descending). Display only: every star is still counted once.",
    );
  });
});
