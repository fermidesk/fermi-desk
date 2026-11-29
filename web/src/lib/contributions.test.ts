import { describe, expect, it } from "vitest";
import { ApiError, boardNotPrebuilt, type Adversary, type IrDrill, type LedgerRow } from "../api";
import {
  ATTRIBUTION_PILLARS,
  HALL_ENTRY_RULE,
  LEDGER_FILTERS,
  LEDGER_FILTER_CONTROL,
  LEDGER_FILTER_ENUM,
  ONBOARDING_PILL,
  STATUS_FIELDS,
  filterLedger,
  fmtUtc,
  hallOfFindings,
  hexOrNull,
  issueLink,
  laneLabel,
  ledgerCaption,
  orcidUrl,
  statusChips,
  statusTone,
  supersededBy,
  tierLabel,
  witnessBadge,
} from "./contributions";

type Row = Pick<LedgerRow, "record_id" | "created_at_utc" | "operator" | "scientific_outcome" | "effective_supersession" | "author_role">;
const row = (record_id: string, created_at_utc: string, operator: string, scientific_outcome: string, effective_supersession = "active", author_role: Row["author_role"] = "contributor"): Row => ({
  record_id,
  created_at_utc,
  operator,
  scientific_outcome,
  effective_supersession,
  author_role,
});

// Oldest first, as the board serves them. "ada" has three records, "bo" one.
const ROWS: Row[] = [
  row("r1", "2026-12-03T10:00:00Z", "ada", "qualified_null", "superseded_by:r4"),
  row("r2", "2026-12-04T10:00:00Z", "bo", "underpowered"),
  row("r3", "2026-12-05T10:00:00Z", "ada", "qualified_failed_screen"),
  row("r4", "2026-12-06T10:00:00Z", "ada", "qualified_null", "active", "verifier"),
];

describe("ledger filter: hides rows, never reorders or scores them", () => {
  it("keeps the board's chronological order under every filter", () => {
    for (const f of LEDGER_FILTERS) {
      const ids = filterLedger(ROWS, f).map((r) => r.record_id);
      expect(ids, f).toEqual([...ids].sort());
    }
    expect(filterLedger(ROWS, "all").map((r) => r.record_id)).toEqual(["r1", "r2", "r3", "r4"]);
  });

  it("selects by one status field each", () => {
    expect(filterLedger(ROWS, "active").map((r) => r.record_id)).toEqual(["r2", "r3", "r4"]);
    expect(filterLedger(ROWS, "qualified").map((r) => r.record_id)).toEqual(["r1", "r3", "r4"]);
    expect(filterLedger(ROWS, "unsettled").map((r) => r.record_id)).toEqual(["r2"]);
    expect(filterLedger(ROWS, "verifier").map((r) => r.record_id)).toEqual(["r4"]);
  });

  it("does not put the operator with the most records first", () => {
    const reversed = [...ROWS].reverse();
    expect(filterLedger(reversed, "all").map((r) => r.operator)).toEqual(["ada", "ada", "bo", "ada"]);
  });

  it("gives a caption that changes with the filter and states the count", () => {
    const captions = LEDGER_FILTERS.map((f) => ledgerCaption(f, filterLedger(ROWS, f).length, ROWS.length));
    expect(new Set(captions).size).toBe(LEDGER_FILTERS.length);
    expect(ledgerCaption("qualified", 3, 4)).toContain("Showing 3 of 4 records");
    expect(ledgerCaption("all", 1, 1)).toContain("1 of 1 record:");
    for (const c of captions) expect(c).toContain("never reorders or scores");
  });

  it("explains the four orthogonal status fields in the popover and shows the enum under each label", () => {
    const help = LEDGER_FILTER_CONTROL.help;
    for (const field of STATUS_FIELDS) expect(help.tradeoff).toContain(field);
    expect(help.invariant).toContain("v0.3.0-P1");
    expect(help.invariant).toMatch(/no points and no ranked leaderboard/);
    expect(help.cli).toContain("uv run fermi-desk queue rebuild");
    for (const f of LEDGER_FILTERS) {
      expect(LEDGER_FILTER_CONTROL.options[f]).not.toMatch(/_/);
      expect(LEDGER_FILTER_ENUM[f].length).toBeGreaterThan(5);
    }
  });
});

describe("status chips (ruling v0.3.0-P1: four fields, never one verdict)", () => {
  it("renders the four fields in a fixed order with the derived supersession", () => {
    const chips = statusChips({
      execution_status: "completed",
      scientific_outcome: "qualified_null",
      evidence_status: "offline_replayed",
      supersession: "active",
      effective_supersession: "superseded_by:rec-2",
    });
    expect(chips.map((c) => c.field)).toEqual(["execution_status", "scientific_outcome", "evidence_status", "supersession"]);
    expect(chips.map((c) => c.value)).toEqual(["completed", "qualified_null", "offline_replayed", "superseded_by:rec-2"]);
    expect(chips.map((c) => c.label)).toEqual(["Run", "Outcome", "Checked", "Standing"]);
  });

  it("is outcome-neutral: a qualified null and a qualified failed screen share one tone", () => {
    expect(statusTone("scientific_outcome", "qualified_null")).toBe(statusTone("scientific_outcome", "qualified_failed_screen"));
    expect(statusTone("scientific_outcome", "positive_candidate")).toBe("attention");
    expect(statusTone("scientific_outcome", "underpowered")).toBe("neutral");
  });

  it("separates a full audit from a partial one and flags drift and failures", () => {
    expect(statusTone("evidence_status", "archive_audited(6/6)")).toBe("settled");
    expect(statusTone("evidence_status", "archive_audited(0/6)")).toBe("neutral");
    expect(statusTone("evidence_status", "archive_drift")).toBe("attention");
    expect(statusTone("execution_status", "technical_failure")).toBe("problem");
    expect(statusTone("execution_status", "audit_pending")).toBe("attention");
    expect(statusTone("supersession", "corrected_by:rec-9")).toBe("attention");
    expect(statusTone("supersession", "superseded_by:rec-9")).toBe("neutral");
  });

  it("parses the derived supersession target", () => {
    expect(supersededBy("superseded_by:rec-2")).toEqual({ relation: "superseded_by", recordId: "rec-2" });
    expect(supersededBy("corrected_by:m2-fix_1")).toEqual({ relation: "corrected_by", recordId: "m2-fix_1" });
    expect(supersededBy("active")).toBeNull();
    expect(supersededBy("superseded_by:<script>")).toBeNull();
  });
});

describe("typed contract helpers", () => {
  it("labels lanes and tiers in plain English and leaves unknown values unlabelled", () => {
    expect(laneLabel("data")).toBe("Data Lane");
    expect(laneLabel("methods")).toBe("Methods Lane");
    expect(laneLabel(null)).toBeNull();
    expect(laneLabel("admin")).toBeNull();
    expect(tierLabel("0_compute")).toBe("Tier-0 compute");
    expect(tierLabel("1_archival")).toBe("Tier-1 archival");
    expect(tierLabel(undefined)).toBeNull();
  });

  it("states the witnessed assignment from the served fields only", () => {
    expect(witnessBadge({ assignment_status: "witnessed", assignment_id: "m2-001", drand_round: 34385204, n_assigned_cones: 6 })).toEqual({
      state: "witnessed",
      label: "Witnessed Assignment",
      detail: "m2-001 · drand quicknet round 34385204 · BLS signature verified · 6 cones re-drawn",
    });
    // An older board without the v0.3.0d fields still gets the badge, with no invented round.
    const old = witnessBadge({ assignment_status: "witnessed" });
    expect(old?.detail).toBe("drand quicknet round · BLS signature verified · cones re-drawn");
    expect(witnessBadge({ assignment_status: "pending_witness" })?.state).toBe("pending");
    expect(witnessBadge({ assignment_status: "not_applicable" })).toBeNull();
    expect(witnessBadge({})).toBeNull();
  });

  it("links only issues of the desk's own repository", () => {
    const search = "https://github.com/fermidesk/fermi-desk/issues?q=is%3Aissue%20in%3Atitle%20%22mission%3A%20x%22";
    expect(issueLink({ issue_url: null, issue_search_url: search, issue_title: "mission: x" })).toEqual({ href: search, kind: "search" });
    expect(issueLink({ issue_url: "https://github.com/fermidesk/fermi-desk/issues/12", issue_search_url: search })).toEqual({
      href: "https://github.com/fermidesk/fermi-desk/issues/12",
      kind: "issue",
    });
    expect(issueLink({ issue_url: "https://evil.example/fermidesk/fermi-desk/issues/1", issue_search_url: null })).toBeNull();
    expect(issueLink({ issue_url: "javascript:alert(1)", issue_search_url: "http://github.com/fermidesk/fermi-desk/issues" })).toBeNull();
    expect(issueLink({ issue_url: null, issue_search_url: null })).toBeNull();
  });

  it("accepts only hex digests and formats UTC stamps", () => {
    expect(hexOrNull("969ae48")).toBe("969ae48");
    expect(hexOrNull("a".repeat(64))).toBe("a".repeat(64));
    expect(hexOrNull("unknown")).toBeNull();
    expect(hexOrNull("969ae48-dirty")).toBeNull();
    expect(hexOrNull(null)).toBeNull();
    expect(fmtUtc("2026-11-29T12:59:35Z")).toBe("2026-11-29 12:59:35 UTC");
    expect(fmtUtc("yesterday")).toBe("yesterday");
    expect(fmtUtc(null)).toBe("—");
  });

  it("links an ORCID iD only when its check character is right", () => {
    expect(orcidUrl("0000-0002-1825-0097")).toBe("https://orcid.org/0000-0002-1825-0097");
    expect(orcidUrl("0000-0002-1694-233X")).toBe("https://orcid.org/0000-0002-1694-233X");
    expect(orcidUrl("0000-0002-1825-0098")).toBeNull();
    expect(orcidUrl("0000000218250097")).toBeNull();
    expect(orcidUrl("https://orcid.org/0000-0002-1825-0097")).toBeNull();
    expect(orcidUrl(null)).toBeNull();
    expect(orcidUrl(undefined)).toBeNull();
  });
});

describe("attribution contract and Hall of Findings", () => {
  it("lists the five pillars of V0_3_SPEC Section 8 and promises no ranking", () => {
    expect(ATTRIBUTION_PILLARS).toHaveLength(5);
    const text = ATTRIBUTION_PILLARS.map((p) => `${p.title} ${p.body}`).join(" ");
    for (const needle of ["CRediT", "ORCID", "Zenodo DOI", "qualified null", "qualified failed screen", "no ranked leaderboard", "offline regression test", "Pilot Mission 1"]) {
      expect(text).toContain(needle);
    }
    expect(text).toMatch(/none is minted before a release exists/);
    expect(ONBOARDING_PILL).toBe("$0 Offline Onboarding (~10–15 min)");
  });

  it("states the entry rule: a minimal offline regression test for one of three kinds of finding", () => {
    expect(HALL_ENTRY_RULE).toContain("minimal offline regression test");
    expect(HALL_ENTRY_RULE).toContain("upstream catalog erratum");
    expect(HALL_ENTRY_RULE).toContain("geometric flaw");
    expect(HALL_ENTRY_RULE).toContain("soundness bug in `fermi-desk validate`");
    expect(HALL_ENTRY_RULE).toContain("No test, no entry");
  });

  it("shows dashes, not remembered numbers, until the payloads arrive", () => {
    const hall = hallOfFindings(null, null);
    expect(hall.map((f) => f.id)).toEqual(["hip1692_parallax_revision", "isaacson_2017_dec_sign_flip", "gate2_atlas_delta_chi2", "large_n_non_rayleigh_tail"]);
    for (const f of hall) {
      expect(f.headline, f.id).toBeNull();
      expect(f.detail, f.id).toBeNull();
      expect(f.regressionTest, f.id).toMatch(/^tests\/test_[a-z0-9_]+\.py$/);
      // The titles name the catalogs only; the measured figures are never baked in.
      expect(f.title, f.id).not.toMatch(/1,176|14 of|6\.5%|1\.20%|5\/77/);
    }
  });

  it("computes every headline from the adversary and IR drill-down payloads", () => {
    const adv = {
      results: {
        findings: [
          {
            check: "hip1692_distance_revision",
            details: {
              claim_path: "data/adversary_claims/hip_1692.yaml",
              canonical_label: "gaia_dr3",
              distances: { gaia_dr3: { distance_pc: 789.4, eirp_factor_vs_legacy: 1176.2 }, isaacson_2017_legacy: { distance_pc: 23.02 } },
            },
            repro_command: "uv run fermi-desk adversary run --seed 42",
          },
          {
            check: "catalog_dec_sign_audit",
            details: {
              claim_path: "data/adversary_claims/isaacson_2017_dec_sign_flip.yaml",
              claim_sha256: "ab".repeat(32),
              n_affected_targets: 14,
              n_catalog_targets: 692,
              affected_targets: [],
              northern_controls: [],
              band_census: {},
              locked_catalog: {},
            },
            repro_command: "uv run fermi-desk adversary run --seed 42",
          },
        ],
      },
    } as unknown as Adversary;
    const fa = (n_flagged: number, n_stars: number) => ({ n_flagged, n_stars, rate: n_flagged / n_stars });
    const ir = {
      results: {
        real_fits_gate2: {
          path: "data/calibrations/wise_fits_gate2_withheld.json",
          file_sha256: "d4".repeat(32),
          data_tier: "reproduced_archive",
          n_calibration: 77,
          n_withheld: 77,
          frozen_screens: { target_false_alarm: 0.01 },
          screens: { image: { null_false_alarm: { k: 5, n: 77, rate: 5 / 77 } } },
        },
        large_n_control_campaign: {
          path: "data/calibrations/wise_large_n_false_alarm.json",
          file_sha256: "dd".repeat(32),
          data_tier: "reproduced_archive",
          outliers_above_3sigma_locked_floor: [],
          gate1_comparison: {
            floors: [{ floor: "locked_gate1", large_n: { false_alarm: { "5": fa(15, 1248) } } }],
            fresh_sigma_sys: { large_n_in_sample_floor: { false_alarm: { "5": fa(13, 1248) } } },
          },
        },
      },
    } as unknown as IrDrill;
    const [hip, dec, gate, tail] = hallOfFindings(adv, ir);
    expect(hip!.headline).toBe("1,176× higher minimum detectable EIRP");
    expect(hip!.detail).toContain("23 pc");
    expect(hip!.detail).toContain("789 pc");
    expect(hip!.sourcePath).toBe("data/adversary_claims/hip_1692.yaml");
    expect(dec!.headline).toBe("14 of 692 targets catalogued with the wrong declination sign");
    expect(dec!.sourceSha256).toBe("ab".repeat(32));
    expect(gate!.headline).toBe("5/77 = 6.5% withheld null false alarms against a 1% target");
    expect(gate!.tier).toBe("reproduced_archive");
    expect(tail!.headline).toBe("1.20% > 5σ (15 of 1,248 withheld controls at the locked floor)");
    expect(tail!.detail).toContain("13 still lie beyond 5σ");
    expect(tail!.sourcePath).toBe("data/calibrations/wise_large_n_false_alarm.json");
  });
});

describe("board not prebuilt (HTTP 503 on a read-only host)", () => {
  it("recognises exactly the server's board_not_prebuilt answer", () => {
    const e = new ApiError(503, { error: "board_not_prebuilt", message: "board.json does not exist: run `uv run fermi-desk queue rebuild`" });
    expect(boardNotPrebuilt(e)).toEqual({ kind: "not_prebuilt", message: "board.json does not exist: run `uv run fermi-desk queue rebuild`" });
    expect(boardNotPrebuilt(new ApiError(503, { error: "queue_not_preseeded", message: "x" }))).toBeNull();
    expect(boardNotPrebuilt(new ApiError(500, { error: "board_not_prebuilt" }))).toBeNull();
    expect(boardNotPrebuilt(new ApiError(503, "Service Unavailable"))).toBeNull();
    expect(boardNotPrebuilt(new Error("network"))).toBeNull();
  });
});
