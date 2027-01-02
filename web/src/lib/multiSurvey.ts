// Pure UI legibility & formatting helpers for v0.5.0 multi-survey radio selection,
// Parkes UWL (Barrett et al. 2025) pathfinder telemetry, and COSMIC Phase-0 unlock gate
// (DESIGN.md Sec. 2: plain-English label, dynamic 1-line caption, inline ? popover; no DOM/I/O).
import type {
  CosmicPhase0Gate,
  MultiSurveyRadioSummary,
  ParkesUwlPathfinder,
  RadioMode,
} from "../api";
import type { ControlCopy } from "./controls";

export type RadioSurveySelection = "bl_692_default" | "bl_692_plus_parkes";

export const RADIO_SURVEY_OPTIONS: readonly RadioSurveySelection[] = [
  "bl_692_default",
  "bl_692_plus_parkes",
];

export const BL692_SURVEY_ID = "bl_enriquez_2017_692";
export const PARKES_UWL_SURVEY_ID = "parkes_uwl_barrett_2025";

export const RADIO_SURVEYS_CONTROL: ControlCopy<RadioSurveySelection> = {
  label: "Radio surveys included",
  options: {
    bl_692_default: "BL-692 (Default)",
    bl_692_plus_parkes: "BL-692 + Parkes UWL (Barrett 2025)",
  },
  help: {
    title: "How are multiple radio surveys combined without double-counting?",
    tradeoff:
      "BL-692 (Default) evaluates the 692 Breakthrough Listen GBT L-band primaries alone, reproducing every canonical v0.4.x digest. " +
      "BL-692 + Parkes UWL adds the opt-in Barrett et al. (2025, arXiv:2506.13459) Murriyang UWL exoplanet-eclipse catalog (27 exoplanets / 25 sessions; 22 analyzed physical host stars across 24 sessions excluding corrupt TIC 251852984).",
    invariant:
      "Stars shared across surveys or epochs are deduplicated by canonical string Gaia ID under the one-latent-beacon rule p_i = p_radio [1 − Π_s (1 − ε_{i,s})] (ruling v0.5.0-R2). " +
      "Weakest-link provenance applies (ruling v0.5.0-R4 / v0.2.3-R7): BL-692 + Parkes UWL is published_catalog (verified) in flat_probability, " +
      "but drops to illustrative_calibration and is held out of verified_channels_only headlines in fixed_power_eirp because Parkes UWL lacks a blinded cadence injection-recovery artifact.",
    cli: [
      "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode flat_probability --seed 42",
      "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode flat_probability --radio-surveys bl_enriquez_2017_692,parkes_uwl_barrett_2025 --seed 42",
      "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode fixed_power_eirp --radio-mark beacon_1e15_w --radio-surveys bl_enriquez_2017_692,parkes_uwl_barrett_2025 --seed 42",
    ],
  },
};

/** Map CompareRequest.radio_survey_ids onto the two-state desk preset. */
export function radioSurveySelectionFromIds(ids?: readonly string[] | null): RadioSurveySelection {
  if (!ids || ids.length === 0) return "bl_692_default";
  if (ids.includes(PARKES_UWL_SURVEY_ID)) return "bl_692_plus_parkes";
  return "bl_692_default";
}

/** Map a desk preset to the API radio_survey_ids value (undefined keeps the default path). */
export function radioSurveyIdsForSelection(sel: RadioSurveySelection): string[] | undefined {
  return sel === "bl_692_plus_parkes" ? [BL692_SURVEY_ID, PARKES_UWL_SURVEY_ID] : undefined;
}

/** Dynamic 1-line caption under the Radio Surveys control (DESIGN.md Sec. 2). */
export function radioSurveysCaption(
  sel: RadioSurveySelection,
  radioMode: RadioMode,
  radioOn: boolean,
): string {
  if (!radioOn) {
    return "Radio channel is off: survey selection changes nothing in the current run.";
  }
  if (sel === "bl_692_default") {
    return "Default single-survey Breakthrough Listen GBT L-band catalog (692 primaries); preserves every canonical single-survey digest.";
  }
  if (radioMode === "flat_probability") {
    return "Combines BL-692 + Parkes UWL under one latent beacon per star (714 unique stars, 0 cross-survey overlap): published_catalog, so radio stays IN the verified headline.";
  }
  if (radioMode === "fixed_power_eirp") {
    return "BL-692 + Parkes UWL under fixed_power_eirp: weakest-link tiering drops the combined radio term to illustrative_calibration (HELD OUT of verified headlines until Parkes cadence recovery is audited).";
  }
  return "BL-692 + Parkes UWL under distance_scaled_eirp: illustrative transmitter luminosity function keeps radio HELD OUT of the verified headline.";
}

/** Amber warning state when multi-survey selection forces radio out of verified headlines. */
export function radioSurveysWarn(
  sel: RadioSurveySelection,
  radioMode: RadioMode,
  radioOn: boolean,
): boolean {
  return radioOn && sel === "bl_692_plus_parkes" && radioMode !== "flat_probability";
}

/** Badge tier for the multi-survey provenance summary strip (never blends tiers). */
export function multiSurveyBadgeTier(ms: MultiSurveyRadioSummary): string {
  if (ms.effective_radio_tier === "illustrative_calibration") return "illustrative_calibration";
  if (ms.effective_radio_tier === "reproduced_archive") return "reproduced_archive";
  return "published_catalog";
}

export interface ProvenanceStatRow {
  label: string;
  value: string;
  note?: string;
}

/** Structured summary rows for the Macro Desk multi-survey provenance strip. */
export function multiSurveyProvenanceRows(ms: MultiSurveyRadioSummary): ProvenanceStatRow[] {
  const mp = ms.merge_provenance;
  const perSurvey = Object.entries(mp.n_raw_observations_by_survey)
    .map(([sid, n]) => `${sid}: ${n}`)
    .join(" · ");
  const rows: ProvenanceStatRow[] = [
    {
      label: "Surveys combined",
      value: ms.survey_ids.join(" + "),
      note: perSurvey,
    },
    {
      label: "Unique physical stars",
      value: String(mp.n_unique_physical_stars),
      note: `from ${mp.n_raw_observations_total} raw observations`,
    },
    {
      label: "Cross-survey overlaps",
      value: String(mp.n_cross_survey_overlaps),
      note: "matched by string Gaia ID",
    },
    {
      label: "Within-survey collapses",
      value: `${mp.n_multi_epoch_collapses} multi-epoch · ${mp.n_shared_session_collapses} shared-session`,
      note: `${mp.n_quarantined_extragalactic} extragalactic quarantined`,
    },
  ];
  if (ms.unverified_recovery_survey_ids.length > 0) {
    rows.push({
      label: "Unverified fixed-power recovery",
      value: ms.unverified_recovery_survey_ids.join(", "),
      note: "holds combined radio term out of verified_channels_only (v0.5.0-R4)",
    });
  }
  return rows;
}

/** Structured summary rows for the Radio Drill-Down Parkes UWL pathfinder panel. */
export function parkesPathfinderRows(p: ParkesUwlPathfinder): ProvenanceStatRow[] {
  const led = p.ledger_summary;
  const t1 = p.table1_counts;
  const pol = p.physics_integrity?.n_pol_ratio_checks?.[0];
  const ov = p.bl692_overlap;
  const rows: ProvenanceStatRow[] = [
    {
      label: "Table 1 census",
      value: t1
        ? `${t1.n_table1_exoplanets} exoplanets · ${t1.n_table1_sessions} sessions · ${t1.n_analyzed_host_stars} analyzed stars`
        : `${p.n_targets} physical host stars`,
      note:
        t1 && t1.n_excluded_corrupt_targets > 0
          ? `${t1.n_excluded_corrupt_targets} corrupt unanalyzed target excluded (${(p.excluded_corrupt_targets ?? []).map((x) => x.host_target_name).join(", ")})`
          : undefined,
    },
    {
      label: "Ledger deduplication",
      value: led
        ? `${led.n_target_beam_links} links → ${led.n_beams} beams → ${led.n_unique_physical_stars} physical stars`
        : `${p.n_targets} stars`,
      note: led
        ? `${led.n_shared_session_collapses} shared-session collapses (TOI 836.01/.02, HD 108236 b–e) · ${led.n_multi_epoch_collapses} multi-epoch collapses · ${led.n_quarantined_extragalactic} extragalactic quarantined`
        : undefined,
    },
  ];
  if (pol) {
    const printed =
      pol.printed_ratio_npol1_over_npol2 !== null
        ? pol.printed_ratio_npol1_over_npol2.toFixed(4)
        : "—";
    rows.push({
      label: "Polarization √2 check",
      value: `${pol.target_name}: printed ${printed} vs computed ${pol.computed_ratio_npol1_over_npol2.toFixed(4)}`,
      note: pol.passed ? "single-pol vs dual-pol matches √2 within tolerance" : "FAILED polarization check",
    });
  }
  if (ov) {
    const nearestDeg = ov.nearest_bl692_star
      ? `${(ov.nearest_bl692_star.separation_arcsec / 3600).toFixed(2)}° (${ov.nearest_bl692_star.parkes_target_name} ↔ ${ov.nearest_bl692_star.bl692_target_name})`
      : "—";
    rows.push({
      label: "Overlap with BL-692",
      value: `${ov.n_gaia_dr3_id_overlaps} Gaia DR3 ID overlaps (${ov.n_angular_overlaps_within_5arcsec} within 5″)`,
      note: `nearest BL-692 star: ${nearestDeg}`,
    });
  }
  return rows;
}

/** Structured summary rows for the COSMIC Phase-0 unlock contract strip. */
export function cosmicGateRows(g: CosmicPhase0Gate): ProvenanceStatRow[] {
  const f = g.flux_eirp_anchor;
  const e = g.extragalactic_anomaly;
  const invKeys = Object.keys(g.invariants).filter((k) => g.invariants[k]);
  return [
    {
      label: "Ingest gate status",
      value: g.ingest_gate_status,
      note: `pointing group ${g.pointing_group_id} · ${g.survey_reference}`,
    },
    {
      label: "Flux vs EIRP anchor",
      value: `printed ${f.printed_eirp_ratio_50_over_25.toFixed(3)} vs flux-implied ${f.flux_implied_ratio_50_over_25.toFixed(3)}`,
      note: `Gaia DR3 ${f.gaia_dr3_source_id} (tolerance ±${(f.ratio_mismatch_tolerance * 100).toFixed(0)}%)`,
    },
    {
      label: "Extragalactic quarantine gate",
      value: `${e.target_name} at ${e.printed_distance_pc.toFixed(2)} pc`,
      note: `exceeds Galactic domain ceiling (${e.max_galactic_disk_distance_pc.toFixed(0)} pc)`,
    },
    {
      label: "Active commensal invariants",
      value: `${invKeys.length} / ${Object.keys(g.invariants).length} enforced`,
      note: "beam/star dedup · per-beam sensitivity ledger · coordinate/distance quarantine",
    },
  ];
}
