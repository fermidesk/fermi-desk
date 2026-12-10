import { describe, expect, it } from "vitest";
import type { GaiaDr4Block, GaiaDr4LinkedEvidence, GaiaDr4Summary, Tier1Job } from "../api";
import { realizedEig } from "./boed";
import fixture from "./gaiaDr4.fixture.json";
import {
  diagnosticRows,
  evidenceLine,
  fmtNss,
  fmtPc,
  fmtRatio,
  fmtRuwe,
  gaiaId,
  healthGaia,
  isGaiaDr4Evidence,
  keyStats,
  magnitudeLine,
  parity,
  rowTone,
  shiftRows,
  shiftTitle,
  verdict,
} from "./gaiaDr4";

// Verbatim copy of GET /api/radio/gaia-dr4 (v0.3.0e): the read-only summary of the pinned,
// dual-mirror-verified overlay data/catalogs/bl_692_gaia_dr4_overlay.json.
const BLOCK = fixture as unknown as GaiaDr4Block;
if (!BLOCK.promoted) throw new Error("fixture is the promoted overlay");
const S: GaiaDr4Summary = BLOCK;

const ID_KEYS = new Set([
  "source_id",
  "dr3_source_id",
  "dr4_source_id",
  "layer_source_id",
  "bright_source_id",
  "matched_source_id",
  "source_id_secondary",
  "solution_id",
  "winning_source_id_astro",
  "catalog_dr3_source_id",
  "bridge_dr3_source_id",
]);

function* walkIds(obj: unknown, path = "$"): Generator<[string, unknown]> {
  if (Array.isArray(obj)) {
    for (let i = 0; i < obj.length; i++) yield* walkIds(obj[i], `${path}[${i}]`);
  } else if (obj && typeof obj === "object") {
    for (const [k, v] of Object.entries(obj)) {
      if (ID_KEYS.has(k)) yield [`${path}.${k}`, v];
      else yield* walkIds(v, `${path}.${k}`);
    }
  }
}

describe("fixture provenance", () => {
  it("is the pinned, dual-mirror-verified reproduced_archive overlay", () => {
    expect(S.provenance.file_sha256).toBe("51ff0873e48292e29c87c29f48897a80b7df891302828a2c5c295549fb035fa1");
    expect(S.provenance.content_sha256).toBe("3a3d7ba0e8b7d73de739133cb2c7ceb96a3164be5c74446b9f9bfe14c27a0977");
    expect(S.mirror_verification.report_sha256).toBe("d87561792acbbee451705676621dc94242f3cf52914079d49eccc73e14c7d898");
    expect(S.data_tier).toBe("reproduced_archive");
    expect(S.decision.outcome).toBe("qualified_null");
  });
});

describe("64-bit Gaia ids stay strings", () => {
  it("every id in the payload is a decimal string, never a number", () => {
    const ids = [...walkIds(S)];
    expect(ids.length).toBeGreaterThan(20);
    for (const [path, v] of ids) {
      expect(v === null || (typeof v === "string" && /^[1-9][0-9]{0,18}$/.test(v)), path).toBe(true);
    }
  });

  it("renders ids above 2^53 exactly as received", () => {
    const big = "6268621389766127872"; // HIP 77349's DR4 id: not representable in float64
    expect(Number(big).toString()).not.toBe(big); // what a numeric coercion would do
    expect(gaiaId(big)).toBe(big);
    const row = shiftRows(S).find((r) => r.target === "HIP 77349");
    expect(row?.dr4Id).toBe(big);
    expect(gaiaId(null)).toBe("—");
    expect(gaiaId(6268621389766127872 as unknown as string)).toBe("invalid id");
  });
});

describe("formatting", () => {
  it("formats distances, ratios, RUWE and NSS rows", () => {
    expect(fmtPc(18)).toBe("18.00");
    expect(fmtPc(null)).toBe("—");
    expect(fmtRatio(350.60434355005344)).toBe("350.60×");
    expect(fmtRatio(null)).toBe("—");
    const sb1 = S.major_eirp_shifts.find((r) => r.target_name === "HIP 77349")!;
    expect(fmtRuwe(sb1)).toBe("68.51 (core)");
    expect(fmtNss(sb1)).toBe("SB1 P = 3.609 d");
    const gj = S.major_eirp_shifts.find((r) => r.target_name === "HIP 39896")!;
    expect(fmtRuwe(gj)).toBe("73.67");
    expect(fmtNss(gj)).toBe("—");
  });
});

describe("verdict and parity", () => {
  it("states the mechanical decision with the numbers the rule compared", () => {
    const v = verdict(S);
    expect(v.outcome).toBe("qualified_null");
    expect(v.controlsPassed).toBe(true);
    expect(v.headline).toBe(
      "0 of 475 DR3-parallax targets with a DR4 distance move EIRP_min by ≥ 2× (0 HIP 1692-class, ≥ 10×)",
    );
    expect(v.detail).toContain("618 established identities (≥ 554)");
    expect(v.detail).toContain("475 evaluable DR3-parallax targets (≥ 414)");
    expect(v.detail).toContain("position control 478/479");
    expect(v.detail).toContain("controls passed");
  });

  it("shows dual-mirror parity only for a clean recorded re-query", () => {
    const p = parity(S.mirror_verification);
    expect(p).toEqual({
      ok: true,
      label: "dual-mirror verified",
      mirrors: "aip_gaia_tap + esa_gaia_tap",
      detail: "0 identity · 0 astrometry · 0 batch-count differences over 692 targets (primary aip_gaia_tap, re-query on esa_gaia_tap)",
    });
    expect(parity({ ...S.mirror_verification, n_astrometry_differences: 1 }).ok).toBe(false);
    expect(parity({ ...S.mirror_verification, status: "differs", identical: false }).label).toBe("MIRRORS DIFFER");
    expect(parity({ status: "single_mirror", primary_mirror: "esa_gaia_tap", verifier_mirror: null, identical: null })).toMatchObject({
      ok: false,
      label: "single mirror",
    });
  });
});

describe("key counts", () => {
  it("reports the five headline counts from the stored summary", () => {
    const by = Object.fromEntries(keyStats(S).map((s) => [s.key, s]));
    expect(by["matched"]!.value).toBe("618/692");
    expect(by["matched"]!.sub).toBe("479 Stage A (DR3 id bridge) · 139 Stage B (position) · 57 ambiguous · 17 unmatched");
    expect(by["distances"]!.value).toBe("584");
    expect(by["distances"]!.sub).toBe("+109 first Gaia parallaxes · 108 keep the legacy distance");
    expect(by["nss"]!.value).toBe("206");
    expect(by["nss"]!.sub).toContain("139 targets");
    expect(by["control"]!.value).toBe("478/479");
    expect(by["dr3_shifts"]!.value).toBe("0");
    expect(by["dr3_shifts"]!.sub).toContain("of 475 DR3-parallax targets");
  });

  it("states the magnitude diagnostic as a display line beside the frozen rule", () => {
    expect(magnitudeLine(S)).toBe(
      "|V − G| ≤ 2.07 mag for all 584 of 584 DR4-distance targets (display line 3 mag; the frozen Stage B rule is 4 mag)",
    );
  });
});

describe("legacy-baseline major EIRP shifts", () => {
  it("lists exactly the stored major shifts, largest ratio first", () => {
    expect(shiftTitle(S)).toBe(
      "3 legacy-baseline major EIRP shifts (≥ 2×, 1 HIP 1692-class, of 109 first Gaia parallaxes) · 0 on the DR3-parallax baseline",
    );
    const rows = shiftRows(S);
    expect(rows.map((r) => [r.target, r.dr4Id, r.dOld, r.dDr4, r.ratio, r.baseline])).toEqual([
      ["HIP 30756", "3375636800495628160", "18.00", "337.04", "350.60×", "legacy"],
      ["HIP 77349", "6268621389766127872", "15.50", "24.50", "2.50×", "legacy"],
      ["HIP 39896", "902175202130167936", "20.70", "31.32", "2.29×", "legacy"],
    ]);
    expect(rows[0]!.hip1692Class).toBe(true);
    expect(rows[0]!.tags).toEqual(["HIP 1692-class"]);
    expect(rows[0]!.tone).toBe("clean");
    expect(rows[1]!.tone).toBe("nss");
    expect(rows[1]!.note).toContain("the core solution gives 18.82 pc");
  });

  it("never presents the high-RUWE source without NSS as a clean single-star shift", () => {
    const gj = shiftRows(S).find((r) => r.target === "HIP 39896")!;
    expect(gj.tone).toBe("binary");
    expect(gj.note).toContain("High-RUWE binary caveat: RUWE 73.67");
    expect(gj.note).toContain("not a clean single-star distance shift");
    expect(rowTone({ flags: ["high_ruwe", "high_ruwe_without_nss"] })).toBe("binary");
  });
});

describe("sentinel and catalog diagnostics", () => {
  it("merges sentinels, the position-control miss, the shared id and core/bright targets", () => {
    const rows = diagnosticRows(S);
    const names = rows.map((r) => r.target);
    // The eight pre-registered sentinels in spec order, then the rest in catalog order.
    expect(names).toEqual([
      "HIP 1692",
      "HIP 34104",
      "HIP 77349",
      "HIP 14669",
      "HIP 28614",
      "HIP 36850",
      "HIP 76603",
      "HIP 77052",
      "GJ 702A",
      "GJ 702B",
      "HIP 54061",
      "HIP 62956",
      "HIP 72607",
    ]);
    const by = Object.fromEntries(rows.map((r) => [r.target, r]));
    expect(by["HIP 1692"]!.dOld).toBe("788.71");
    expect(by["HIP 1692"]!.dDr4).toBe("791.76");
    expect(by["HIP 1692"]!.ratio).toBe("1.01×");
    expect(by["HIP 1692"]!.ruwe).toBe("1.01");
    expect(by["HIP 1692"]!.baseline).toBe("DR3");
    expect(by["HIP 34104"]!.nss).toContain("Orbital P = 1323 d");
    expect(by["HIP 14669"]!.tags).toEqual(["sentinel · DR3 id on a legacy distance", "position-control miss"]);
    expect(by["HIP 14669"]!.tone).toBe("miss");
    expect(by["HIP 14669"]!.dr4Id).toBe("434690036551517952");
    expect(by["HIP 14669"]!.note).toContain("5.58 arcsec");
    expect(by["HIP 14669"]!.note).toContain("G = 17.71 beside V = 10.10");
    expect(by["HIP 14669"]!.note).toContain("15.4 pc legacy distance");
    expect(by["HIP 36850"]!.tags).toContain("core-only layer");
    expect(by["HIP 54061"]!.tags).toEqual(["core-only layer"]);
    expect(by["HIP 62956"]!.tags).toEqual(["bright-star table"]);
    expect(by["GJ 702A"]!.tags).toEqual(["shared DR4 source_id"]);
    expect(by["GJ 702A"]!.note).toContain("Shares DR4 source_id 4468557611984384512 with GJ 702B.");
    expect(by["GJ 702B"]!.dr4Id).toBe("4468557611984384512");
    expect(by["HIP 28614"]!.dr4Id).toBe("—");
    expect(by["HIP 28614"]!.note).toContain("ambiguous_match: no DR4 number is reported");
  });
});

describe("queue evidence and overview", () => {
  const ev: GaiaDr4LinkedEvidence = {
    kind: "gaia_dr4_astrometric_audit",
    linked_archival_job: S.job_id,
    artifact_path: S.provenance.path,
    artifact_sha256: S.provenance.file_sha256,
    artifact_content_sha256: S.provenance.content_sha256,
    artifact_data_tier: S.data_tier,
    artifact_code_git_sha: S.provenance.code_git_sha,
    assembled_at_utc: S.provenance.assembled_at_utc,
    query_window_utc: S.provenance.query_window_utc,
    decision: S.decision,
    controls: S.controls,
    mirror_verification: S.mirror_verification,
    counts: {},
    baselines: S.baselines,
    major_eirp_shifts: S.major_eirp_shifts,
    registered_expected_eig_bits: 0,
    statement: S.statement,
    tier_note: S.tier_note,
    commands: S.commands,
  };

  it("summarises the completed job in one line", () => {
    expect(isGaiaDr4Evidence(ev)).toBe(true);
    expect(isGaiaDr4Evidence({ kind: "background_field_eig" })).toBe(false);
    expect(isGaiaDr4Evidence(null)).toBe(false);
    expect(evidenceLine(ev)).toBe(
      "qualified_null (controls passed, position control 478/479) · dual-mirror verified (aip_gaia_tap + esa_gaia_tap) · " +
        "DR3-parallax baseline 0 major EIRP shift(s) of 475 · legacy-distance baseline 3 of 109 (1 HIP 1692-class)",
    );
  });

  it("claims no realized EIG for the audit (and does not crash on its evidence)", () => {
    const job = { status: "completed", linked_evidence: ev, eig_details: {} } as unknown as Tier1Job;
    expect(realizedEig(job)).toBeNull();
  });

  it("reads the Overview line from /api/health", () => {
    expect(
      healthGaia({
        gaia_dr4_overlay_sha256: S.provenance.file_sha256,
        gaia_dr4_decision: "qualified_null",
        gaia_dr4_mirror_status: "dual_mirror_verified",
        gaia_dr4_overlay_data_tier: "reproduced_archive",
      }),
    ).toEqual({ decision: "qualified_null", mirrors: "dual-mirror verified", tier: "reproduced_archive", sha256: S.provenance.file_sha256 });
    expect(healthGaia({ gaia_dr4_overlay_sha256: null })).toBeNull();
    expect(healthGaia(null)).toBeNull();
  });
});
