import { describe, expect, it } from "vitest";
import type {
  CosmicPhase0Gate,
  MultiSurveyRadioSummary,
  ParkesUwlPathfinder,
} from "../api";
import {
  BL692_SURVEY_ID,
  PARKES_UWL_SURVEY_ID,
  RADIO_SURVEYS_CONTROL,
  RADIO_SURVEY_OPTIONS,
  cosmicGateRows,
  multiSurveyBadgeTier,
  multiSurveyProvenanceRows,
  parkesPathfinderRows,
  radioSurveyIdsForSelection,
  radioSurveySelectionFromIds,
  radioSurveysCaption,
  radioSurveysWarn,
} from "./multiSurvey";

const SAMPLE_MULTI_SURVEY_FLAT: MultiSurveyRadioSummary = {
  survey_ids: [BL692_SURVEY_ID, PARKES_UWL_SURVEY_ID],
  pointing_group_ids: ["bl_gbt_lband_2017", "parkes_uwl_barrett_2025_eclipse"],
  one_latent_beacon_rule: "p_i = p_radio * [1 - prod_s (1 - eps_{i,s})]",
  merge_provenance: {
    survey_ids: [BL692_SURVEY_ID, PARKES_UWL_SURVEY_ID],
    pointing_group_ids: ["bl_gbt_lband_2017", "parkes_uwl_barrett_2025_eclipse"],
    n_raw_observations_by_survey: {
      bl_enriquez_2017_692: 692,
      parkes_uwl_barrett_2025: 28,
    },
    n_raw_observations_total: 720,
    n_unique_physical_stars: 714,
    n_cross_survey_overlaps: 0,
    n_multi_epoch_collapses: 2,
    n_shared_session_collapses: 4,
    n_dedup_gaia_id: 6,
    n_dedup_angular_fallback: 0,
    n_quarantined_extragalactic: 0,
    angular_fallback_arcsec: 3.0,
  },
  per_survey_tiers: {
    bl_enriquez_2017_692: ["published_catalog"],
    parkes_uwl_barrett_2025: ["published_catalog"],
  },
  effective_radio_tier: "verified",
  unverified_recovery_survey_ids: [],
  sensitivity_ledger_sha256s: {
    parkes_uwl_barrett_2025: "a".repeat(64),
  },
  recovery_models_by_survey: {},
};

const SAMPLE_MULTI_SURVEY_FP: MultiSurveyRadioSummary = {
  ...SAMPLE_MULTI_SURVEY_FLAT,
  effective_radio_tier: "illustrative_calibration",
  unverified_recovery_survey_ids: [PARKES_UWL_SURVEY_ID],
};

const SAMPLE_PARKES: ParkesUwlPathfinder = {
  survey_id: PARKES_UWL_SURVEY_ID,
  name: "Parkes Murriyang UWL Exoplanet-Eclipse Search (Barrett et al. 2025)",
  data_tier: "published_catalog",
  opt_in_only: true,
  pointing_group_id: "parkes_uwl_barrett_2025_eclipse",
  frequency_ghz: [0.704, 4.032],
  catalog_path: "data/catalogs/parkes_uwl_barrett_2025_targets.csv",
  catalog_sha256: "b".repeat(64),
  n_targets: 22,
  sensitivity_ledger_path: "data/catalogs/parkes_uwl_barrett_2025_ledger.json",
  sensitivity_ledger_sha256: "c".repeat(64),
  fixed_power_recovery_tier: "illustrative_calibration",
  fixed_power_verified_eligible: false,
  citations: ["Barrett et al. 2025, arXiv:2506.13459"],
  fixed_power_tier_note: "Held out of verified_channels_only headlines in fixed_power_eirp.",
  ledger_summary: {
    file_sha256: "c".repeat(64),
    content_sha256: "d".repeat(64),
    data_tier: "published_catalog",
    code_git_sha: "e".repeat(40),
    n_beams: 24,
    n_target_beam_links: 28,
    n_unique_physical_stars: 22,
    n_multi_epoch_collapses: 2,
    n_shared_session_collapses: 4,
    n_quarantined_extragalactic: 0,
  },
  table1_counts: {
    n_table1_exoplanets: 27,
    n_table1_sessions: 25,
    n_table1_host_stars: 23,
    n_excluded_corrupt_targets: 1,
    n_analyzed_planet_epoch_rows: 28,
    n_analyzed_sessions: 24,
    n_analyzed_host_stars: 22,
  },
  excluded_corrupt_targets: [
    { host_target_name: "TIC 251852984", planet_label: "TIC 323.01", reason: "corrupt data" },
  ],
  bl692_overlap: {
    n_gaia_dr3_id_overlaps: 0,
    n_angular_overlaps_within_5arcsec: 0,
    nearest_bl692_star: {
      parkes_target_name: "TIC 33911302",
      bl692_target_name: "HIP 2",
      separation_arcsec: 21345.35,
    },
  },
  physics_integrity: {
    passed: true,
    n_unique_physical_stars: 22,
    n_multi_epoch_collapses: 2,
    n_shared_session_collapses: 4,
    n_quarantined_extragalactic: 0,
    n_pol_ratio_checks: [
      {
        star_key: "6468968316900356736",
        target_name: "TIC 370133522 / TOI 1078.01",
        beam_npol1: "B_TIC_370133522_E1_pol1",
        beam_npol2: "B_TIC_370133522_E2_pol2",
        computed_ratio_npol1_over_npol2: Math.SQRT2,
        printed_ratio_npol1_over_npol2: 1.34e12 / 9.46e11,
        expected_sqrt2: Math.SQRT2,
        passed: true,
      },
    ],
  },
};

const SAMPLE_COSMIC: CosmicPhase0Gate = {
  claim_id: "cosmic_table3_integrity",
  pointing_group_id: "vla_cosmic_commensal",
  ingest_gate_status: "hold_physical_eirp_ingest",
  data_tier: "published_catalog",
  claim_sha256: "f".repeat(64),
  survey_reference: "VLA COSMIC Table 3 (Myburgh et al. 2026)",
  citations: ["Myburgh et al. 2026, arXiv:2608.18275"],
  flux_eirp_anchor: {
    gaia_dr3_source_id: "3073619025268414208",
    printed_eirp_ratio_50_over_25: 0.683,
    flux_implied_ratio_50_over_25: 2.6,
    ratio_mismatch_tolerance: 0.05,
  },
  extragalactic_anomaly: {
    target_name: "QSO J0854+2006",
    printed_distance_pc: 90090.09,
    max_galactic_disk_distance_pc: 30000.0,
  },
  invariants: {
    require_pointing_group_deduplication: true,
    forbid_keep_first_merge: true,
    require_string_gaia_source_ids: true,
    require_per_beam_sensitivity_ledger: true,
    require_validated_recovery_for_verified_tier: true,
  },
};

describe("v0.5.0 multi-survey radio control & provenance helpers (DESIGN.md Sec. 2)", () => {
  it("provides plain-English label, options, and CLI help popover", () => {
    expect(RADIO_SURVEYS_CONTROL.label).toBe("Radio surveys included");
    expect(RADIO_SURVEY_OPTIONS).toEqual(["bl_692_default", "bl_692_plus_parkes"]);
    expect(RADIO_SURVEYS_CONTROL.options.bl_692_default).toBe("BL-692 (Default)");
    expect(RADIO_SURVEYS_CONTROL.options.bl_692_plus_parkes).toContain("Parkes UWL");
    expect(RADIO_SURVEYS_CONTROL.help.cli.some((c) => c.includes("--radio-surveys"))).toBe(true);
    expect(RADIO_SURVEYS_CONTROL.help.invariant).toContain("v0.5.0-R4");
  });

  it("maps selection presets cleanly to/from radio_survey_ids", () => {
    expect(radioSurveySelectionFromIds(undefined)).toBe("bl_692_default");
    expect(radioSurveySelectionFromIds(null)).toBe("bl_692_default");
    expect(radioSurveySelectionFromIds([BL692_SURVEY_ID])).toBe("bl_692_default");
    expect(radioSurveySelectionFromIds([BL692_SURVEY_ID, PARKES_UWL_SURVEY_ID])).toBe("bl_692_plus_parkes");
    expect(radioSurveyIdsForSelection("bl_692_default")).toBeUndefined();
    expect(radioSurveyIdsForSelection("bl_692_plus_parkes")).toEqual([BL692_SURVEY_ID, PARKES_UWL_SURVEY_ID]);
  });

  it("updates 1-line dynamic captions and amber warning state by radio mode", () => {
    expect(radioSurveysCaption("bl_692_plus_parkes", "flat_probability", false)).toContain("Radio channel is off");
    expect(radioSurveysWarn("bl_692_plus_parkes", "fixed_power_eirp", false)).toBe(false);

    const flatCap = radioSurveysCaption("bl_692_plus_parkes", "flat_probability", true);
    expect(flatCap).toContain("published_catalog");
    expect(flatCap).toContain("IN the verified headline");
    expect(radioSurveysWarn("bl_692_plus_parkes", "flat_probability", true)).toBe(false);

    const fpCap = radioSurveysCaption("bl_692_plus_parkes", "fixed_power_eirp", true);
    expect(fpCap).toContain("illustrative_calibration");
    expect(fpCap).toContain("HELD OUT");
    expect(radioSurveysWarn("bl_692_plus_parkes", "fixed_power_eirp", true)).toBe(true);
    expect(radioSurveysWarn("bl_692_default", "fixed_power_eirp", true)).toBe(false);
  });

  it("maps weakest-link multi-survey tiers strictly without blending", () => {
    expect(multiSurveyBadgeTier(SAMPLE_MULTI_SURVEY_FLAT)).toBe("published_catalog");
    expect(multiSurveyBadgeTier(SAMPLE_MULTI_SURVEY_FP)).toBe("illustrative_calibration");
  });

  it("formats multi-survey provenance, Parkes pathfinder, and COSMIC Phase-0 gate rows", () => {
    const msRows = multiSurveyProvenanceRows(SAMPLE_MULTI_SURVEY_FP);
    expect(msRows.find((r) => r.label === "Unique physical stars")?.value).toBe("714");
    expect(msRows.find((r) => r.label === "Cross-survey overlaps")?.value).toBe("0");
    expect(msRows.find((r) => r.label === "Within-survey collapses")?.value).toContain("2 multi-epoch");
    expect(msRows.find((r) => r.label === "Within-survey collapses")?.value).toContain("4 shared-session");
    expect(msRows.find((r) => r.label === "Unverified fixed-power recovery")?.value).toContain(PARKES_UWL_SURVEY_ID);

    const pRows = parkesPathfinderRows(SAMPLE_PARKES);
    expect(pRows.find((r) => r.label === "Table 1 census")?.value).toContain("27 exoplanets");
    expect(pRows.find((r) => r.label === "Table 1 census")?.note).toContain("TIC 251852984");
    expect(pRows.find((r) => r.label === "Polarization √2 check")?.value).toContain("1.4165");
    expect(pRows.find((r) => r.label === "Overlap with BL-692")?.value).toContain("0 Gaia DR3 ID overlaps");

    const cRows = cosmicGateRows(SAMPLE_COSMIC);
    expect(cRows.find((r) => r.label === "Ingest gate status")?.value).toBe("hold_physical_eirp_ingest");
    expect(cRows.find((r) => r.label === "Extragalactic quarantine gate")?.value).toContain("QSO J0854+2006");
    expect(cRows.find((r) => r.label === "Active commensal invariants")?.value).toBe("5 / 5 enforced");
  });
});
