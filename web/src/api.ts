// Typed client for the offline FastAPI desk. Same-origin relative URLs only
// (/api/...): the production bundle is served by FastAPI; `npm run dev` proxies /api.

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  if (!path.startsWith("/api/")) throw new Error("only same-origin /api paths are allowed");
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail ?? body ?? res.statusText;
    throw new ApiError(res.status, detail);
  }
  return body as T;
}

export const get = <T,>(path: string) => call<T>(path);
export const post = <T,>(path: string, body: unknown) =>
  call<T>(path, { method: "POST", body: JSON.stringify(body) });

// ---------------------------------------------------------------- payloads
export interface Health {
  status: string;
  git_sha: string;
  git_head: string;
  validation_passed: boolean;
  validation_checks_passed: number;
  validation_checks_total: number;
  validation_failures: string[];
  catalog_sha256: string | null;
  wise_calibration_sha256: string | null;
  /** v0.1.2: live control-sample provenance, read from the verified calibration files. */
  n_controls: number | null;
  n_calibration: number | null;
  n_withheld: number | null;
  calibration_data_tier: string | null;
  fits_gate2_sha256: string | null;
  fits_gate2_data_tier: string | null;
  /** v0.2.2b: promoted unsmoothed unWISE W3 fresh-split gate (null until a survey pins it). */
  unwise_gate_sha256: string | null;
  unwise_gate_data_tier: string | null;
  unwise_n_controls: number | null;
  unwise_n_calibration: number | null;
  unwise_n_withheld: number | null;
  /** v0.2.1b: promoted Gaia DR3 background-field extension (null until a survey pins one). */
  background_survey_id: string | null;
  background_summary_sha256: string | null;
  background_summary_data_tier: string | null;
  background_summary_code_git_sha: string | null;
  n_background_stars: number | null;
  n_suspected_unmatched_primary: number | null;
  /** v0.2.1c (ruling v0.2.1-R5): pinned pointing-correction overlay and its state. */
  pointing_corrections_path: string | null;
  pointing_corrections_sha256: string | null;
  n_corrected_pointings: number | null;
  n_uncorrected_flipped_cones: number | null;
  /** v0.2.3: promoted large-N W3 centroid false-alarm campaign (null until a survey pins it). */
  large_n_control_sha256: string | null;
  large_n_control_data_tier: string | null;
  large_n_n_controls: number | null;
  large_n_false_alarm_3sigma: {
    n_flagged: number;
    n_stars: number;
    rate: number;
    clopper_pearson_95: [number, number];
    nominal_false_alarm: number;
  } | null;
  /** v0.3.0e: the pinned Gaia DR4 audit overlay (absent/null until a survey pins it). */
  gaia_dr4_overlay_path?: string | null;
  gaia_dr4_overlay_sha256?: string | null;
  gaia_dr4_overlay_data_tier?: string | null;
  gaia_dr4_decision?: string | null;
  gaia_dr4_mirror_status?: string | null;
  /** v0.4.0b-prep: active recovery tier for fixed_power_eirp (illustrative_calibration while unpinned). */
  fixed_power_recovery_tier?: string;
  /** v0.4.1: summary counts from the promoted blinded BL-692 HI-line recovery artifact. */
  fixed_power_recovery_summary?: {
    n_recovered: number;
    n_injected: number;
    n_decoy_false_positives: number;
    n_decoys: number;
    n_observed: number;
    n_targets: number;
    artifact_sha256: string;
  } | null;
  /** v0.5.0b: promoted Parkes UWL pathfinder sensitivity ledger & COSMIC Phase-0 gate status. */
  parkes_uwl_survey_id?: string | null;
  parkes_uwl_catalog_sha256?: string | null;
  parkes_uwl_ledger_sha256?: string | null;
  parkes_uwl_data_tier?: string | null;
  parkes_uwl_n_targets?: number | null;
  cosmic_ingest_gate_status?: string | null;
  receipt_schema_version: number;
  read_only: boolean;
  /** v0.2.3 public-host contract: seeds this server answers (null = any valid seed). */
  allowed_seeds: number[] | null;
  /** True once the seed-42 caches were filled at startup (`serve --prewarm`). */
  prewarmed: boolean;
  version: string;
}

export interface MonocultureAudit {
  required_compliance_fraction: number;
  timescale_gyr: number;
  defector_vulnerability: string;
}

export interface HypothesisDef {
  id: string;
  name: string;
  tier: number;
  summary: string;
  quarantine_reason: string | null;
  monoculture_audit: MonocultureAudit | null;
  is_quarantined: boolean;
  citations: string[];
}

export interface RadioSignalMarkMeta {
  id: string;
  name: string;
  summary: string;
  beacon_eirp_w: number;
  rest_frequency_mhz: number;
  frequency_frame: string;
  intrinsic_drift_hz_s: number;
  polarization: string;
  illumination: string;
  signal_class_sha256: string;
  applies_to: string[];
  null_interval_bounds: {
    method: string;
    lower_formula: string;
    upper_formula: string;
    distribution_free: boolean;
  };
  drift_rate_range_hz_s: [number, number] | null;
  citations: string[];
}

export interface Registry {
  parameters: { id: string; symbol: string; unit: string; default: number | null }[];
  hypotheses: { tier_1: HypothesisDef[]; tier_2: HypothesisDef[]; tier_3: HypothesisDef[] };
  surveys: {
    id: string;
    name: string;
    channel: string;
    data_tier: string;
    n_targets: number;
    /** v0.2.1: set on a declared pointing extension (e.g. the Gaia DR3 background field). */
    parent_pointing_survey_id?: string | null;
    /** v0.5.0: opt-in surveys (e.g. Parkes UWL) stay out of default single-survey runs. */
    opt_in_only?: boolean;
  }[];
  /** v0.4.0b-prep: hypothesis-owned narrowband beacon marks for fixed_power_eirp. */
  radio_marks?: RadioSignalMarkMeta[];
}

export type Geometry = "thin_disk_2d" | "thick_disk_3d" | "finite_disk_3d";
export type DiskProfile = "uniform" | "exponential";
export type RadioMode = "flat_probability" | "distance_scaled_eirp" | "fixed_power_eirp";
export type Channel = "radio" | "infrared" | "solar_system";
/** v0.2.1: how surveys sharing a pointing group are combined ("keep_first" is refused). */
export type PointingMergePolicy = "reject_duplicate_pointing_group" | "union_targets_by_pointing";

export interface CompareRequest {
  geometry_mode: Geometry;
  radio_mode: RadioMode;
  /** v0.4.0b-prep (ruling v0.4.0b-R4): single mark id, required iff radio_mode === "fixed_power_eirp". */
  radio_mark_id?: string | null;
  /** v0.5.0b (ruling v0.5.0-R2): opt-in multi-survey radio selection; omitted on default BL-692 runs. */
  radio_survey_ids?: string[] | null;
  condition_on_earth_unreached: boolean;
  channels: Channel[];
  include_illustrative: boolean;
  seed: number;
  /** v0.2.0: applied to finite_disk_3d only (server default "uniform"). */
  disk_profile: DiskProfile;
  /** v0.2.0: integrate the lookback window T over its log-uniform prior (default false). */
  marginalize_lookback: boolean;
  /** v0.2.1: default holds declared background extensions out of the run. */
  pointing_merge_policy: PointingMergePolicy;
}

/** v0.2.1: star-level audit of one union_targets_by_pointing merge. */
export interface MergeProvenance {
  pointing_group_id: string;
  policy: string;
  input_surveys: string[];
  input_sha256s: string[];
  n_raw_targets: number;
  n_merged_targets: number;
  n_dedup_gaia_id: number;
  n_dedup_angular_fallback: number;
  n_multi_beam_resolved: number;
  angular_fallback_arcsec: number;
  n_raw_by_survey: Record<string, number>;
  n_merged_by_role: Record<string, number>;
  n_background_absorbed_by_primary: number;
  n_angular_links_refused: number;
  n_duplicate_gaia_ids_post_merge: number;
}

export interface BackgroundDistanceCuts {
  d_max_pc: number;
  inverse_parallax_min_snr: number;
  bailer_jones_min_snr_exclusive: number;
  n_cone_sightings_raw: number;
  n_dropped_invalid_parallax: number;
  n_dropped_no_bailer_jones: number;
  n_dropped_beyond_d_max: number;
  n_dropped_outside_cone_recheck: number;
  n_sightings_with_distance: number;
  n_sightings_inverse_parallax: number;
  n_sightings_bailer_jones_geo: number;
  n_background_stars: number;
  n_background_inverse_parallax: number;
  n_background_bailer_jones_geo: number;
}

/** De-duplication counters, including the reported (never removed) suspected primaries. */
export interface BackgroundDedup {
  n_primary_targets: number;
  n_primary_with_gaia_id: number;
  n_primary_without_gaia_id: number;
  n_background_sightings_matched_to_primary_gaia_id: number;
  n_background_sightings_matched_to_primary_angular: number;
  n_duplicate_gaia_ids_vs_primary: number;
  n_duplicate_gaia_ids_within_background: number;
  angular_fallback_arcsec: number;
  angular_match_epoch: string;
  n_suspected_unmatched_primary: number;
  n_suspected_unmatched_primary_stars: number;
  n_primaries_with_a_suspected_counterpart: number;
  n_suspected_primaries_that_absorbed_a_sighting: number;
  n_suspected_primaries_that_absorbed_nothing: number;
  suspected_unmatched_primary_policy: string;
}

export interface PublishedCount {
  value: number;
  verified_against_paper: boolean;
  source: string;
}

export interface BackgroundScope {
  retrieved: {
    survey_id: string;
    data_tier: string;
    pointings: string;
    n_pointings: number;
    n_background_stars: number;
    gaia_release: string;
    distances: string;
    selection: string;
    source_service: string;
  };
  published: {
    citation: string;
    data_tier: string;
    pointings: string;
    n_pointings: number;
    n_stars_total: number;
    n_stars_gbt_l_plus_s_band: PublishedCount;
    n_stars_gbt_l_band: PublishedCount;
    gaia_release: string;
    distances: string;
    selection: string;
  };
  comparable: boolean;
  statement: string;
}

/** Verified provenance of the promoted background summary (reproduced_archive). */
export interface BackgroundProvenance {
  id: string;
  survey_id: string;
  parent_survey_id: string;
  path: string;
  file_sha256: string;
  content_sha256: string;
  data_tier: string;
  code_git_sha: string;
  fetched_at_utc: string;
  query_window_utc: string[];
  assembled_at_utc: string | null;
  cone_cache_manifest_sha256: string | null;
  cone_cache_code_git_shas: string[];
  source_service: string;
  n_pointings: number;
  n_background_stars: number;
  n_cells: number;
  beam_fwhm_arcmin: number;
  cone_radius_arcmin: number;
  distance_cuts: BackgroundDistanceCuts;
  merge_provenance: MergeProvenance;
  dedup_audit: BackgroundDedup;
  /** v0.2.1c (ruling v0.2.1-R5): overlay the survey pins vs. what the artifact was built with. */
  pointing_corrections: PointingCorrections;
  scope: BackgroundScope;
  methodology_note: string;
}

/** One cone re-centred by the pointing-correction overlay (the catalog row is unchanged). */
export interface CorrectedCone {
  target_name: string;
  pointing_index: number;
  catalog_ra_deg: number;
  catalog_dec_deg: number;
  cone_ra_deg: number;
  cone_dec_deg: number;
  truth_source: "gaia_dr3" | "hip2";
  adql_sha256: string | null;
  fetched_at_utc: string | null;
  code_git_sha: string | null;
}

export interface PointingCorrections {
  pointing_corrections_path: string | null;
  pointing_corrections_sha256: string | null;
  claim_id: string | null;
  ruling: string | null;
  locked_catalog_path: string;
  locked_catalog_sha256: string;
  locked_catalog_modified: boolean;
  n_pinned_corrections: number;
  artifact_built_with_overlay: boolean;
  n_corrected_pointings: number;
  corrected_target_names: string[];
  corrected_pointings: CorrectedCone[];
  n_uncorrected_pointings: number;
  uncorrected_target_names: string[];
}

export interface HeldOutSurvey {
  survey_id: string;
  pointing_group_id: string;
  parent_pointing_survey_id: string;
  reason: string;
}

/** v0.2.0: prior and grid of a lookback-marginalised run (absent on fixed-T receipts). */
export interface LookbackMarginalization {
  parameter: string;
  prior: { type: string; declared_bounds_gyr: [number, number]; effective_bounds_gyr: [number, number]; log_floor: number | null };
  quadrature: { rule: string; n_points: number; lookback_gyr: number[]; weights: number[] };
}

/** One Gauss-Legendre node of a lookback-marginalised run (per hypothesis, diagnostic). */
export interface LookbackNode {
  lookback_gyr: number;
  prior_weight: number;
  posterior_weight: number;
  /** log10 P(component data | H, T = this node), in chain order. */
  log10_p_by_component: Record<string, number | null>;
  p_earth_reached: number | null;
  /** "ok" | "VIOLATED" | "valid_finite_galaxy". */
  local_approx?: string | null;
  expected_reached?: number | null;
}

/** One point of the illustrative mid-IR completeness x false-positive calibration bracket. */
export interface IrCalibrationPoint {
  calibration_id: string;
  completeness: number;
  false_positive_rate: number;
  expected_false_positives: number;
  log10_lr: number | null;
  lr: number | null;
}

export interface IrCalibrationSweep {
  numerator: string;
  denominator: string;
  survey_id: string;
  calibration_data_tier: string | null;
  n_calibrations: number;
  min_lr: number | null;
  max_lr: number | null;
  preference_reverses: boolean;
  per_calibration: IrCalibrationPoint[];
}

export interface Component {
  log10_p_data_given_h: number | null;
  log10_lr_vs_null: number | null;
  data_tiers: string[];
  illustrative_inputs: string[];
}

export interface ExclusionNote {
  channel: string;
  held_out_of_reported_headline: boolean;
  illustrative_inputs?: string[];
  reasons: string[];
  data_tiers: string[];
  log10_bf_term: number | null;
  /** v0.2.1b: planning ruling(s) behind the exclusion (e.g. ["v0.2.1-R2"]); merged runs only. */
  rulings?: string[];
  /** v0.2.1b: where a merged radio term comes from; merged runs only. */
  merged_background?: {
    survey_id: string;
    data_tier: string;
    summary_sha256: string;
    n_background_stars: number;
    n_primary_targets: number;
    log10_bf_primary_targets_exact_mc?: number | null;
    log10_bf_background_shells_fkg_product?: number | null;
  };
}

/** v0.2.1: zero-detection term of the merged background shells (merged runs only). */
export interface RadioBackgroundTerm {
  survey_id: string;
  data_tier: string;
  n_stars: number;
  n_cells: number;
  expected_reached: number | null;
  expected_detections: number | null;
  log10_p_zero_independent_fkg_lower: number | null;
  p_zero_independent_fkg_lower: number | null;
  p_zero_markov_lower: number | null;
  p_zero_frechet_upper: number | null;
}

/** v0.4.0a/b-prep: fixed-power radio mark, recovery model, and three-layer null bounds. */
export interface RadioSignalMarkReceipt {
  id: string;
  beacon_eirp_w: number;
  rest_frequency_mhz: number;
  frequency_frame: string;
  intrinsic_drift_hz_s: number;
  polarization: string;
  illumination: string;
  signal_class_sha256: string;
  null_interval_bounds: {
    method: string;
    lower_formula: string;
    upper_formula: string;
    distribution_free: boolean;
  };
}

export interface RecoveryModelReceipt {
  kind: string;
  data_tier: string;
  source_sha256: string | null;
  signal_class_sha256: string | null;
  verified_eligible: boolean;
  off_axis_recovery_verified?: boolean;
  merged_verified_eligible?: boolean;
}

export interface NullIntervalBlock {
  scope: string;
  distribution_free: {
    union_lower: number;
    frechet_upper: number;
    sum_upper: number;
    max_lower: number;
    is_vacuous: boolean;
  };
  model_conditional: {
    lower: number;
    upper: number;
  };
  point_mc: {
    p_zero: number | null;
    p_zero_primary_se: number | null;
  };
  primary_only_distribution_free?: {
    union_lower: number;
    frechet_upper: number;
    sum_upper: number;
    max_lower: number;
    is_vacuous: boolean;
  };
  dr4_overlay_sha256: string | null;
  n_dr4_interval_widened: number;
}

export interface RadioNullBfInterval {
  distribution_free: {
    log10_bf_lower: number | null;
    log10_bf_upper: number | null;
    sign_determined: boolean;
  };
  model_conditional: {
    log10_bf_lower: number | null;
    log10_bf_upper: number | null;
    sign_determined: boolean;
  };
}

export interface ScoredHypothesis {
  hypothesis_id: string;
  tier: number;
  channels_evaluated: string[];
  expansion: {
    p_earth_reached: number | null;
    local_approximation_valid: boolean;
    max_bubble_radius_kpc: number | null;
    t_valid_kyr?: number | null;
    /** v0.2.0: "valid_finite_galaxy" under finite_disk_3d; "ok" | "VIOLATED" when marginalised. */
    local_approx?: string | null;
    finite_disk?: {
      disk_profile: string;
      galactic_disk_radius_kpc: number;
      density_normalisation: string;
      solar_galactocentric_distance_kpc?: number;
      solar_height_kpc?: number;
      scale_height_kpc?: number;
      radial_scale_length_kpc?: number | null;
    } | null;
  } | null;
  /** Resolved model parameters of this hypothesis (value is null for a marginalised T). */
  parameters?: Record<string, { value: number | null; unit: string }>;
  /** v0.2.0: per-node diagnostics of a lookback-marginalised run (absent at fixed T). */
  lookback_marginalization?: { marginalized: boolean; per_node?: LookbackNode[] } | null;
  radio?: {
    n_targets?: number;
    expected_reached: number | null;
    expected_reached_unconditional: number | null;
    p_zero_exact_mc: number | null;
    p_zero_exact_mc_se: number | null;
    background?: RadioBackgroundTerm;
    n_targets_merged?: number;
    /** v0.4.0a/b-prep: fixed_power_eirp mark, recovery model, detectable primaries & null bounds. */
    radio_mark?: RadioSignalMarkReceipt;
    recovery_model?: RecoveryModelReceipt;
    n_detectable_primaries?: number;
    null_interval?: NullIntervalBlock;
  };
  infrared?: { p_star_reached?: number | null };
  components: Record<string, Component>;
  own_joint: { terms: string[]; log10_lr_vs_null: number | null };
}

export interface HeadlineBlock {
  numerator: string;
  denominator: string;
  terms: string[];
  log10_bf_by_term: Record<string, number | null>;
  term_data_tiers: Record<string, string[]>;
  log10_bf: number | null;
  verified: { log10_bf: number | null; terms: string[]; log10_bf_by_term: Record<string, number | null> };
  /** v0.4.0a/b-prep: pairwise radio null Bayes-factor intervals in fixed_power_eirp mode. */
  radio_null_bf_interval?: RadioNullBfInterval;
  headline: {
    policy: string;
    log10_bf: number | null;
    terms: string[];
    channels: string[];
    data_tiers: string[];
    warning: string | null;
    headline_exclusion_notes: ExclusionNote[];
  };
}

/** v0.5.0: cross-survey star union and one-latent-beacon merge provenance (ruling v0.5.0-R2). */
export interface MultiSurveyMergeProvenance {
  survey_ids: string[];
  pointing_group_ids: string[];
  n_raw_observations_by_survey: Record<string, number>;
  n_raw_observations_total: number;
  n_unique_physical_stars: number;
  n_cross_survey_overlaps: number;
  n_multi_epoch_collapses: number;
  n_shared_session_collapses: number;
  n_dedup_gaia_id: number;
  n_dedup_angular_fallback: number;
  n_quarantined_extragalactic: number;
  angular_fallback_arcsec: number;
}

export interface MultiSurveyRadioSummary {
  survey_ids: string[];
  pointing_group_ids: string[];
  one_latent_beacon_rule: string;
  merge_provenance: MultiSurveyMergeProvenance;
  per_survey_tiers: Record<string, string[]>;
  effective_radio_tier: string;
  unverified_recovery_survey_ids: string[];
  sensitivity_ledger_sha256s: Record<string, string>;
  recovery_models_by_survey: Record<
    string,
    {
      kind: string;
      data_tier: string;
      source_sha256: string | null;
      signal_class_sha256: string | null;
      verified_eligible: boolean;
      off_axis_recovery_verified: boolean;
      merged_verified_eligible: boolean;
    }
  >;
}

export interface CompareResponse {
  cached: boolean;
  headline_policy: string;
  headline_log10_bf: number | null;
  headline_exclusion_notes: ExclusionNote[];
  /** v0.5.0b: present when multi-survey or non-default radio selection is active. */
  multi_survey_radio?: MultiSurveyRadioSummary | null;
  receipt: {
    git_sha: string;
    rng_seed: number;
    results_sha256?: string;
    radio_mark_id?: string | null;
    data_tiers_used: string[];
    geometry_mode?: string;
    disk_profile?: string;
    lookback_marginalization?: LookbackMarginalization;
    /** Receipt schema v5 (v0.2.1). */
    pointing_merge_policy: string;
    merge_provenance: MergeProvenance | null;
    background_field: BackgroundProvenance | null;
    held_out_extension_surveys: HeldOutSurvey[];
    results: {
      hypotheses: Record<string, ScoredHypothesis>;
      tier3_quarantine: {
        hypothesis_id: string;
        quarantine_reason: string;
        monoculture_audit: MonocultureAudit;
        empirical_score: null;
      }[];
      headline: HeadlineBlock;
      /** 15-point illustrative IR calibration bracket (present when the IR channel is active). */
      ir_calibration_sweep?: IrCalibrationSweep | null;
      /** v0.5.0: multi-survey radio provenance (emitted only when non-default/multi-survey active). */
      multi_survey_radio?: MultiSurveyRadioSummary | null;
    };
  };
}

export interface Target {
  target_name: string;
  ra_deg: number;
  dec_deg: number;
  dist_pc: number;
  dist_source: string;
  dist_legacy_pc: number | null;
  eirp_min_w: number;
  eirp_revision_factor: number | null;
}

export interface BeamPair {
  pair_id: string;
  a: string;
  b: string;
  separation_arcmin: number;
  separation_over_beam_fwhm: number;
  dist_a_pc: number;
  dist_b_pc: number;
  counted_once_each: boolean;
}

export interface RegisteredRadioSurvey {
  survey_id: string;
  name: string;
  data_tier: string;
  opt_in_only: boolean;
  pointing_group_id: string;
  frequency_ghz: [number, number] | null;
  catalog_path: string | null;
  catalog_sha256: string | null;
  n_targets: number;
  sensitivity_ledger_path: string | null;
  sensitivity_ledger_sha256: string | null;
  fixed_power_recovery_tier: string;
  fixed_power_verified_eligible: boolean;
  citations: string[];
  ledger_summary?: {
    file_sha256: string;
    content_sha256: string;
    data_tier: string;
    code_git_sha: string | null;
    n_beams: number;
    n_target_beam_links: number;
    n_unique_physical_stars: number;
    n_multi_epoch_collapses: number;
    n_shared_session_collapses: number;
    n_quarantined_extragalactic: number;
  };
  table1_counts?: {
    n_table1_exoplanets: number;
    n_table1_sessions: number;
    n_table1_host_stars: number;
    n_excluded_corrupt_targets: number;
    n_analyzed_planet_epoch_rows: number;
    n_analyzed_sessions: number;
    n_analyzed_host_stars: number;
  };
  excluded_corrupt_targets?: {
    host_target_name: string;
    planet_label: string;
    reason: string;
  }[];
  bl692_overlap?: {
    n_gaia_dr3_id_overlaps: number;
    n_angular_overlaps_within_5arcsec: number;
    nearest_bl692_star: {
      parkes_target_name: string;
      bl692_target_name: string;
      separation_arcsec: number;
    } | null;
  };
  physics_integrity?: {
    passed: boolean;
    n_unique_physical_stars: number;
    n_multi_epoch_collapses: number;
    n_shared_session_collapses: number;
    n_quarantined_extragalactic: number;
    n_pol_ratio_checks: {
      star_key: string;
      target_name: string;
      beam_npol1: string;
      beam_npol2: string;
      computed_ratio_npol1_over_npol2: number;
      printed_ratio_npol1_over_npol2: number | null;
      expected_sqrt2: number;
      passed: boolean;
    }[];
  };
}

export interface ParkesUwlPathfinder extends RegisteredRadioSurvey {
  fixed_power_tier_note: string;
}

export interface CosmicPhase0Gate {
  claim_id: string;
  pointing_group_id: string;
  ingest_gate_status: string;
  data_tier: string;
  claim_sha256: string;
  survey_reference: string;
  citations: string[];
  flux_eirp_anchor: {
    gaia_dr3_source_id: string;
    printed_eirp_ratio_50_over_25: number;
    flux_implied_ratio_50_over_25: number;
    ratio_mismatch_tolerance: number;
  };
  extragalactic_anomaly: {
    target_name: string;
    printed_distance_pc: number;
    max_galactic_disk_distance_pc: number;
  };
  invariants: Record<string, boolean>;
}

export interface RadioDrill {
  survey_id: string;
  data_tier: string;
  catalog_sha256: string;
  f_min_w_m2: number;
  beam_fwhm_arcmin: number;
  n_targets: number;
  targets: Target[];
  hip1692_audit: {
    status: string;
    summary: string;
    target_name: string;
    canonical_label: string;
    historical_anchor_label: string;
    threshold: number;
    distances: Record<
      string,
      { distance_pc: number; data_tier: string; eirp_min_w: number; eirp_factor_vs_legacy: number; exceeds_threshold: boolean }
    >;
  };
  hip1692_citations: string[];
  beam_sharing_pairs: BeamPair[];
  beam_sharing_interpretation: string;
  /** v0.2.1b: promoted Gaia DR3 background-field extension. */
  background_field: BackgroundFieldBlock;
  /** v0.5.0b: registered radio surveys, Parkes UWL pathfinder, and COSMIC Phase-0 gate. */
  registered_radio_surveys?: RegisteredRadioSurvey[];
  parkes_uwl_pathfinder?: ParkesUwlPathfinder | null;
  cosmic_phase0_gate?: CosmicPhase0Gate | null;
}

/** One suspected unmatched primary (ruling v0.2.1-R3: listed, never removed). */
export interface SuspectedPrimary {
  primary_target_name: string;
  /** Always a decimal STRING (ruling v0.2.1-R4): 64-bit ids exceed 2^53. Never Number() it. */
  gaia_dr3_source_id: string;
  separation_arcsec: number;
  distance_pc: number;
  primary_distance_pc: number;
  pointing_index: number;
  theta_arcmin: number;
}

export type Quantiles = Record<"p05" | "p25" | "p50" | "p75" | "p95", number>;

export interface EigComparisonRow {
  radio_mode: RadioMode;
  label: string;
  physical: boolean;
  predicted_eig_bits: number;
  realized_eig_bits: number;
  realized_over_predicted: number | null;
  realized_eig_bits_range_fkg_to_frechet: [number, number];
  realized_eig_bits_excluding_suspected_unmatched_primary: number;
  realized_information_bits_from_observed_null: number;
  data_tiers: string[];
}

export interface BackgroundEig {
  job_id: string;
  summary_sha256: string;
  n_background_stars: number;
  definition: { prior: { type: string; over: string[] }; geometry: string; outcome: string };
  predicted: { data_tier: string; population: string; n_stars: number };
  realized_excluding_suspected_unmatched_primary: { n_stars_removed: number; n_stars: number; policy: string };
  comparison: EigComparisonRow[];
  scope: BackgroundScope;
  statement: string;
  tier_note: string;
}

export interface BoundsRow {
  radio_mode: RadioMode;
  radio_mode_label: string;
  hypothesis_id: string;
  expected_reached: number;
  expected_detections: number;
  p_zero_markov_lower: number;
  p_zero_fkg_lower: number;
  p_zero_frechet_upper: number;
  data_tiers: string[];
}

/** Where the overlay comes from, and proof that the locked catalog was only read. */
export interface OverlayRef {
  overlay_path: string | null;
  overlay_sha256: string | null;
  claim_id: string | null;
  ruling: string | null;
  locked_catalog_path: string;
  locked_catalog_sha256: string;
  locked_catalog_modified: boolean;
}

export interface PointingCentreAudit {
  /** v0.2.1c: overlay entries this artifact still centres on the (wrong) catalog declination. */
  uncorrected_flipped_cones: OverlayRef & {
    n: number;
    targets: string[];
    n_background_stars_in_those_pointings: number;
    fraction_of_background_stars: number;
    reading: string;
  };
  /** v0.2.1c: cones fetched at the overlay's J2000 centre (catalog untouched). */
  corrected_via_overlay: OverlayRef & {
    n: number;
    n_pinned_corrections: number;
    targets: string[];
    n_absorbed_by_gaia_id: number;
    n_absorbed_by_angular_fallback: number;
    not_absorbed: string[];
    not_absorbed_reading: string;
    n_listed_as_suspected_unmatched_primary: number;
    cones: CorrectedCone[];
    policy: string;
  };
  n_primaries: number;
  n_with_gaia_id: number;
  n_with_gaia_id_sighted_in_own_cone: number;
  with_gaia_id_not_sighted_in_own_cone: string[];
  n_without_gaia_id: number;
  n_no_counterpart_in_own_cone: number;
  densest_band_of_unfound_primaries: {
    declination_band_deg: [number, number];
    mirror_band_deg: [number, number];
    n_targets: number;
    n_targets_in_mirror_band: number;
    n_no_counterpart: number;
    targets_no_counterpart: string[];
    n_background_stars_in_those_pointings: number;
    fraction_of_background_stars: number;
    /** True only for an empty mirror band with most of the band unfound (a sign-error signature). */
    sign_flip_signature: boolean;
    reading: string;
  } | null;
  policy: string;
}

export interface BackgroundAttenuation {
  formula: string;
  f_min_w_m2: number;
  beam_fwhm_arcmin: number;
  cone_radius_arcmin: number;
  beam_response_at_cone_edge: number;
  validation_sample: {
    n_stars: number;
    theta_arcmin: { median: number; max: number };
    beam_response: { min: number; median: number; mean: number };
    beam_attenuation_factor: { median: number; mean: number; max: number };
  };
  background_eirp_min_w: Quantiles;
  background_distance_pc: Quantiles;
  primary_eirp_min_w: Quantiles & { max: number; n_targets: number };
  primary_median_distance_pc: number;
  median_eirp_min_ratio_background_over_primary: number;
  decomposition_of_the_median_ratio: { distance_term: number; beam_term: number; note: string };
}

export interface BackgroundShellSummary {
  n_cells: number;
  n_stars: number;
  stars_per_pointing: { min: number; median: number; max: number; n_pointings: number; n_pointings_with_stars: number };
  distance_cumulative: { d_max_pc: number; n_stars: number }[];
  distance_quantiles_pc: Quantiles;
  eirp_min_cumulative_by_decade: { eirp_min_max_w: number; n_stars: number }[];
  eirp_min_quantiles_w: Quantiles;
}

export interface BackgroundFieldPromoted {
  promoted: true;
  provenance: BackgroundProvenance;
  validation_detail: string;
  shells: BackgroundShellSummary;
  attenuation: BackgroundAttenuation;
  pointing_centre_audit: PointingCentreAudit;
  suspected_unmatched_primary: SuspectedPrimary[];
  eig: BackgroundEig;
  bounds: BoundsRow[];
  correlation_assumption: string;
  commands: { report: string; merged_physical: string; validate: string };
}

export type BackgroundFieldBlock = BackgroundFieldPromoted | { promoted: false; reason: string };

export interface Grid {
  separations_arcsec: number[];
  flux_fractions: number[];
  centroid_recovery: number[][];
  image_recovery: number[][];
  centroid_false_alarm_empirical: number;
  image_false_alarm_empirical: number;
  n_null_trials: number;
  n_trials_per_cell: number;
  spec: { sigma_sys_arcsec: number; snr: number; false_alarm_nominal: number; psf_fwhm_arcsec: number };
}

export interface FalseAlarm {
  n_flagged: number;
  n_stars: number;
  rate: number;
  clopper_pearson_95: [number, number];
  clopper_pearson_95_upper: number;
  ks_rayleigh_p_value: number | null;
  binomial_p_at_least_k_given_nominal: number | null;
  sigma_sys_arcsec: number | null;
}

export interface SmallSampleBounds {
  linked_archival_job: string;
  withheld_at_measured_floor: FalseAlarm;
  withheld_at_legacy_floor: FalseAlarm;
  withheld_with_no_floor: FalseAlarm;
  calibration_in_sample_tail: FalseAlarm;
  statement: string;
  /** v0.2.3a: realized outcome of the job, added by GET /api/queue once the artifact is pinned. */
  large_n_control_campaign?: LargeNQueueEvidence;
}

// ------------------------------------------- v0.2.3: large-N W3 centroid false-alarm campaign
export type SigmaKey = "3" | "4" | "5";

/** Flag count of one k-sigma centroid screen with its exact 95% Clopper-Pearson interval. */
export interface SigmaLevelFa {
  n_flagged: number;
  n_stars: number;
  rate: number;
  clopper_pearson_95: [number, number];
  nominal_false_alarm: number;
  threshold_normalized_offset?: number;
  expected_count_under_rayleigh?: number;
  excess_ratio?: number | null;
  binomial_p_at_least_k_given_nominal?: number | null;
}

export type OffsetQuantiles = Record<"p50" | "p95" | "p99" | "p99p5" | "max", number>;

/** One sample evaluated at one registration floor. */
export interface LargeNSampleEval {
  sigma_sys_arcsec: number;
  n_stars: number;
  false_alarm: Record<SigmaKey, SigmaLevelFa>;
  ks_rayleigh_p_value: number | null;
  normalized_offset_quantiles: OffsetQuantiles;
  rayleigh_expected_quantiles: OffsetQuantiles;
  max_normalized_offset: number;
}

export interface LargeNFloorRow {
  /** "locked_gate1" | "legacy_baseline" | "zero_floor". */
  floor: string;
  label: string;
  sigma_sys_arcsec: number;
  gate1_withheld: LargeNSampleEval;
  large_n: LargeNSampleEval;
}

export interface LargeNSampleInfo {
  label: string;
  data_tier: string;
  path: string;
  file_sha256: string;
  code_git_sha: string;
  n_stars: number;
  n_patches: number;
  min_abs_b_cut_deg: number;
}

/** Audit row of one star above 3 sigma at the locked floor. */
export interface LargeNOutlier {
  /** Decimal string (ruling v0.2.1-R4). */
  gaia_dr3_source_id: string;
  patch_id: string;
  offset_arcsec: number;
  normalized_offset_locked_floor: number;
  allwise_catalog_offset_arcsec: number;
  exceeds_sigma_levels: number[];
  w3snr: number;
}

/** `results.large_n_control_campaign` of the IR drill-down (reproduced_archive). */
export interface LargeNCampaign {
  id: string;
  path: string;
  file_sha256: string;
  content_sha256: string;
  data_tier: string;
  rule_version: string;
  code_git_sha: string;
  rng_seed: number;
  query_window_utc: string[];
  locked_sigma_sys_arcsec: number;
  locked_sigma_sys_sha256: string;
  n_gate1_stars: number;
  n_unwise_stars: number;
  n_shared_with_gate1: number;
  n_shared_with_unwise: number;
  n_patches: number;
  n_withheld: number;
  min_abs_b_deg: number;
  min_cone_abs_b_deg: number;
  n_centroid_diverged: number;
  fresh_sigma_sys: {
    by_estimator_arcsec: Record<string, number>;
    bootstrap: { p16_p84_arcsec: [number, number] };
    median_offset_arcsec: number;
    median_sigma_stat_arcsec: number;
    diagnostic_only: boolean;
    note: string;
  };
  outliers_above_3sigma_locked_floor: LargeNOutlier[];
  gate1_comparison: {
    samples: { gate1_withheld: LargeNSampleInfo; large_n: LargeNSampleInfo };
    floors: LargeNFloorRow[];
    fresh_sigma_sys: {
      large_n_in_sample_floor: LargeNSampleEval;
      large_n_robust_median_68_arcsec: [number, number];
      note: string;
    };
    note: string;
  };
  caveats: string[];
  statement: string;
  tier_note: string;
}

/** `linked_evidence.large_n_control_campaign` of the completed Tier-1 job in GET /api/queue. */
export interface LargeNQueueEvidence {
  kind: "large_n_false_alarm";
  artifact_path: string;
  artifact_sha256: string;
  artifact_data_tier: string;
  artifact_code_git_sha: string;
  n_withheld: number;
  n_patches: number;
  locked_sigma_sys_arcsec: number;
  false_alarm_locked_floor: Record<SigmaKey, SigmaLevelFa>;
  ks_rayleigh_p_value: number | null;
  max_normalized_offset: number;
  predicted_eig_bits: number;
  predicted_n_control_stars: number;
  realized: {
    same_definition_at_realized_n: { eig_bits: number; fraction_of_prediction: number; n_control_stars: number; note: string };
    commensurability: { commensurable: boolean; note: string };
    screen_false_alarm_update: { realized_information_bits: number; quantity: string; definition: string };
  };
  statement: string;
  tier_note: string;
  commands: { report: string; validate: string };
}

export interface FloorBlock {
  registration_floor: RegistrationFloor;
  grid: Grid;
  screens_within_3p25_arcsec: Record<string, { survival: number; false_alarm: number }>;
}

export interface RegistrationFloor {
  label: string;
  sigma_sys_arcsec: number;
  data_tier: string;
  source: string;
  interval_68_arcsec: [number, number] | null;
}

export interface AnchorBenchmark {
  candidate: string;
  /** Decimal string (ruling v0.2.1-R4): Gaia DR3 ids exceed 2^53. */
  gaia_dr3_source_id: string;
  measured_w3_offset_arcsec: number;
  measured_err_arcsec: number;
  predicted_photocentre_shift_arcsec: [number, number];
  shift_tension_sigma: number;
  published_verdict: string;
  by_floor: Record<
    string,
    {
      sigma_sys_arcsec: number;
      combined_sigma_arcsec: number;
      offset_significance_sigma: number;
      centroid_screen_p_value: number;
      reproduced_verdict: string;
      verdict_matches_published: boolean;
    }
  >;
}

export interface Rate {
  k: number;
  n: number;
  rate: number;
  clopper_pearson_95: [number, number];
}

export type Gate2ScreenName = "centroid" | "image" | "naive_flux_excess";

export interface Gate2Screen {
  n_stars: number;
  null_false_alarm: Rate;
  arm_a_blend_recovery: number[][];
  arm_a_k: number[][];
  arm_a_clopper_pearson_95: [number, number][][];
  arm_b_false_rejection: number[];
  arm_b_k: number[];
  arm_b_clopper_pearson_95: [number, number][];
  arm_b_false_rejection_pooled: Rate;
  blend_survival_within_3p25_arcsec: number;
  centered_excess_retained_pooled: number;
}

/** Promoted Launch Gate #2 result (real AllWISE W3 FITS, reproduced_archive). */
export interface Gate2 {
  id: string;
  path: string;
  file_sha256: string;
  content_sha256: string;
  data_tier: string;
  code_git_sha: string;
  rng_seed: number;
  query_window_utc: string[];
  frozen_at_utc: string;
  n_requested: number;
  n_fetched_ok: number;
  n_calibration: number;
  n_withheld: number;
  locked_sigma_sys_arcsec: number;
  empirical_psf: {
    fwhm_gaussian_arcsec: number;
    fwhm_halfmax_arcsec: number;
    nominal_fwhm_arcsec: number;
    n_stars: number;
    pixel_scale_arcsec: number;
  };
  frozen_screens: {
    rule_version: string;
    target_false_alarm: number;
    centroid_multiplier: number;
    centroid_threshold_arcsec_at_calibration_median_snr: number;
    delta_chi2_scale: number;
    delta_chi2_threshold: number;
    calibration_false_alarm_in_sample: Record<string, Rate>;
    snr_eff_rule: string | null;
  };
  separations_arcsec: number[];
  flux_fractions: number[];
  screens: Record<Gate2ScreenName, Gate2Screen>;
  survival_weighting: string;
  caveats: string[];
}

/** v0.2.2b: screens of the unsmoothed unWISE W3 gate (rule version unwise-gate-v1). */
export type UnwiseScreenName =
  | "centroid_locked"
  | "centroid_fresh"
  | "image_scalar_chi2"
  | "image_gls_chi2"
  | "image_scalar_conformal"
  | "image_gls_conformal"
  | "naive_flux_excess";

export interface UnwiseScreen extends Gate2Screen {
  role: string;
}

/** One reproduced_archive screen result on withheld real cutouts. */
export interface UnwiseArchiveCell {
  n_stars: number;
  null_false_alarm: Rate;
  blend_survival_within_3p25_arcsec: number;
  arm_b_false_rejection_pooled: Rate;
}

/** The synthetic Gaussian grid's screen result (illustrative_calibration; it has no Arm B). */
export interface UnwiseSyntheticCell {
  n_null_trials: number;
  null_false_alarm_rate: number;
  blend_survival_within_3p25_arcsec: number;
  arm_b_false_rejection_pooled: null;
  registration_floor: string;
}

export interface UnwiseComparisonRow {
  screen: UnwiseScreenName;
  kind: "image" | "centroid";
  label: string;
  role: string;
  /** Image screens only. */
  statistic?: "scalar" | "gls";
  threshold_rule?: "chi2" | "conformal";
  threshold?: number;
  delta_chi2_scale?: number | null;
  alpha_guaranteed?: number | null;
  k_exceedances?: number | null;
  /** Centroid screens only. */
  sigma_sys_arcsec?: number;
  sigma_sys_source?: string;
  threshold_arcsec_at_calibration_median_snr?: number;
  calibration_false_alarm_in_sample: Rate;
  unwise_w3: UnwiseArchiveCell;
  /** Null unless Gate #2 applied the same rule (scalar chi2 image, locked-floor centroid). */
  allwise_atlas_gate2: UnwiseArchiveCell | null;
  synthetic_gaussian: UnwiseSyntheticCell | null;
  counterpart: "image" | "centroid" | null;
}

export interface UnwiseSourceInfo {
  label: string;
  data_tier: string;
  psf_fwhm_arcsec: number;
  psf_fwhm_halfmax_arcsec: number | null;
  pixel_scale_arcsec: number | null;
  n_psf_stars: number | null;
  n_controls: number | null;
  n_calibration: number | null;
  n_withheld: number | null;
  pixel_covariance_lag1_correlation: [number, number] | null;
  noise_model: string;
  code_git_sha: string | null;
  file_sha256: string | null;
}

export interface UnwiseProvenance {
  pinned_by_survey: string;
  path: string;
  file_sha256: string;
  content_sha256: string;
  code_git_sha: string;
  rule_version: string;
  frozen_at_utc: string;
  latest_calibration_fetch_utc: string;
  earliest_withheld_fetch_utc: string;
  frozen_before_withheld_fetch: boolean;
  disjoint_from_gate1_path: string;
  disjoint_from_gate1_sha256: string;
  n_gate1_stars: number;
  n_fresh_stars: number;
  n_gate1_star_overlap: number;
  min_abs_b_deg: number;
  n_patches: number;
}

/** Three-source comparison: unWISE W3 vs AllWISE W3 Atlas (Gate #2) vs synthetic Gaussian. */
export interface UnwiseComparison {
  max_separation_arcsec: number;
  weighting: string;
  nominal_w3_fwhm_arcsec: number;
  sources: {
    unwise_w3: UnwiseSourceInfo;
    allwise_atlas_gate2: UnwiseSourceInfo | null;
    synthetic_gaussian: UnwiseSourceInfo;
  };
  image_screens: UnwiseComparisonRow[];
  centroid_floors: UnwiseComparisonRow[];
  provenance: UnwiseProvenance;
  note: string;
}

/** Promoted unsmoothed unWISE W3 fresh-split gate (reproduced_archive, v0.2.2b). */
export interface UnwiseGate {
  id: string;
  path: string;
  file_sha256: string;
  content_sha256: string;
  data_tier: string;
  rule_version: string;
  code_git_sha: string;
  rng_seed: number;
  query_window_utc: string[];
  frozen_at_utc: string;
  frozen_state_sha256: string;
  frozen_before_withheld_fetch: boolean;
  disjoint_from_gate1_sha256: string;
  latest_calibration_fetch_utc: string;
  earliest_withheld_fetch_utc: string;
  n_patches: number;
  n_controls: number;
  n_calibration: number;
  n_withheld: number;
  min_abs_b_deg: number;
  patches: {
    patch_id: string;
    l_deg: number;
    b_deg: number;
    radius_deg: number;
    n_calibration_controls: number;
    n_withheld_controls: number;
    nearest_locked_patch_id: string;
    nearest_locked_patch_separation_deg: number;
  }[];
  n_requested: number;
  n_fetched_ok: number;
  n_failed: number;
  /** Cutouts that could not be used; every id is a decimal string (ruling v0.2.1-R4). */
  unusable_cutouts: { gaia_dr3_source_id: string; split: string; kind: string; reason: string }[];
  target_false_alarm: number;
  conformal_alpha_requested: number;
  conformal_alpha_nominal: number;
  /** True when the frozen level is the v0.2.2-R3 fallback 1 / (n_cal + 1). */
  conformal_alpha_fallback: boolean;
  empirical_psf: {
    fwhm_gaussian_arcsec: number;
    fwhm_halfmax_arcsec: number;
    nominal_fwhm_arcsec: number;
    n_stars: number;
    pixel_scale_arcsec: number;
  };
  noise_model: {
    variance_inflation: number;
    correlation_lag1: [number, number];
    shrinkage: number;
    minimum_eigenvalue_bound: number;
  };
  locked_sigma_sys_arcsec: number;
  fresh_sigma_sys: {
    primary_estimator: string;
    sigma_sys_arcsec: number;
    sigma_sys_by_estimator_arcsec: Record<string, number>;
    n_stars: number;
  };
  frozen_screens: Record<UnwiseScreenName, Record<string, string | number | null>>;
  calibration_false_alarm_in_sample: Record<string, Rate>;
  separations_arcsec: number[];
  flux_fractions: number[];
  screens: Record<UnwiseScreenName, UnwiseScreen>;
  survival_weighting: string;
  caveats: string[];
  comparison: UnwiseComparison;
}

export interface SurvivalSideBySide {
  max_separation_arcsec: number;
  weighting: string;
  real_fits: { label: string; data_tier: string; psf_fwhm_arcsec: number; sigma_sys_arcsec: number; n_stars: number };
  synthetic: {
    label: string;
    data_tier: string;
    psf_fwhm_arcsec: number;
    sigma_sys_arcsec: number;
    registration_floor: string;
    snr: number;
  };
  rows: {
    screen: string;
    real_fits_survival: number;
    synthetic_survival: number;
    real_fits_null_false_alarm: Rate;
    synthetic_null_false_alarm: number;
    real_fits_centered_excess_false_rejection: Rate;
  }[];
  note: string;
}

export interface IrDrill {
  git_sha: string;
  rng_seed: number;
  results_sha256: string;
  config: { n_trials: number; snr: number };
  results: {
    data_tier: string;
    real_fits_gate2: Gate2 | null;
    blend_survival_side_by_side: SurvivalSideBySide | null;
    /** v0.2.2b: null until the IR survey pins the promoted unWISE W3 gate. */
    unwise_w3_gate: UnwiseGate | null;
    /** v0.2.3a: null until the IR survey pins the promoted large-N campaign. */
    large_n_control_campaign: LargeNCampaign | null;
    registration_floors: RegistrationFloor[];
    small_sample_false_alarm_bounds: SmallSampleBounds | null;
    control_experiment: {
      n_controls: number;
      n_patches_with_controls: number;
      n_calibration: number;
      n_withheld: number;
      min_abs_b_deg: number;
      code_git_sha: string;
      file_sha256: string;
      query_window_utc: string[];
      patches: {
        patch_id: string;
        l_deg: number;
        b_deg: number;
        measured_controls: number;
        rejected_gaia_neighbour_within_15arcsec: number;
        n_calibration: number;
        n_withheld: number;
      }[];
    } | null;
    atlas_smoothing_caveat: string;
    anchor_benchmarks: AnchorBenchmark[];
    contamination_flip: {
      scenarios: Record<string, number>;
      rows: ({ registration_floor: string; screen: string } & Record<string, unknown>)[];
      policy: string;
      lr_reading: string;
    };
    by_floor: Record<string, FloorBlock>;
    floor_shift: {
      centroid_recovery_delta: number[][];
      image_recovery_delta: number[][];
      centroid_recovery_mean_delta: number;
      image_recovery_mean_delta: number;
      survival_delta: Record<string, number>;
    } | null;
    likelihood_ratio: { numerator: string; denominator: string; observed_candidates: number; n_targets: number };
  };
}

export interface Finding {
  check: string;
  status: "pass" | "finding" | "fail";
  severity: string;
  summary: string;
  details: Record<string, unknown>;
  citations: string[];
  repro_command: string;
}

/** `details` of the `catalog_dec_sign_audit` finding (ruling v0.2.1-R5). */
export interface DecSignAuditDetails {
  claim_path: string;
  claim_sha256: string;
  ruling: string;
  locked_catalog: { path: string; sha256: string; checksum_verified: boolean; modified_by_this_audit: boolean };
  band_census: {
    flipped_band_deg: [number, number];
    n_targets_in_flipped_band: number;
    mirror_band_deg: [number, number];
    n_targets_in_mirror_band: number;
  };
  match_tolerance_arcsec: number;
  n_affected_targets: number;
  n_catalog_targets: number;
  affected_targets: {
    target_name: string;
    /** Decimal STRING (ruling v0.2.1-R4), or null when the catalog has no Gaia DR3 id. */
    gaia_dr3_source_id: string | null;
    catalog_dec_deg: number;
    true_dec_deg: number;
    truth_source: string;
    truth_data_tier: string;
    offset_deg: number;
    sign_restored_separation_arcsec: number;
    raw_isaacson_dec: string;
    raw_692stars_dec: string;
  }[];
  northern_controls: { target_name: string; catalog_dec_deg: number; corrected: boolean }[];
  secondary_discrepancies: {
    id: string;
    data_tier: string;
    description: string;
    inherited_by_locked_catalog: boolean;
    telescope_pointing_claim: string;
    records: { target_name: string; catalog_dec_deg: number; raw_isaacson_dec: string; raw_692stars_dec: string }[];
  }[];
}

/** One row of the archived GBT filterbank pointing-header audit (v0.4.1). */
export interface Bl692PointingHeaderRow {
  target_name: string;
  audit_group: string;
  catalog_ra_deg: number;
  catalog_dec_deg: number;
  true_ra_deg: number;
  true_dec_deg: number;
  header_ra_deg: number;
  header_src_dej_deg: number;
  sep_from_true_arcsec: number;
  sep_from_catalog_arcsec: number;
  source_url: string;
  header_hemisphere: "north" | "south";
  is_header_anomaly: boolean;
  anomaly_reason?: string;
}

/** `details` of the `bl692_pointing_headers` finding (v0.4.1). */
export interface Bl692PointingHeadersDetails {
  artifact_path: string;
  artifact_sha256: string;
  artifact_data_tier: string;
  artifact_code_git_sha: string;
  n_total_audited: number;
  isaacson_minus_10: {
    n_total: number;
    n_confirmed_south: number;
    n_anomalies: number;
    confirmed_south_dec_range_deg: number[];
    anomalies: Bl692PointingHeaderRow[];
    rows: Bl692PointingHeaderRow[];
  };
  enriquez_minus_00: {
    n_total: number;
    n_positive_header_dec: number;
    n_negative_header_dec: number;
    rows: Bl692PointingHeaderRow[];
  };
  recomputation_problems: string[];
  note: string;
}

/** `details` of the `cosmic_table3_integrity` finding (v0.4.1). */
export interface CosmicTable3Details {
  claim_path: string;
  claim_id: string;
  claim_sha256: string;
  data_tier: string;
  survey_reference: string;
  pointing_group_id: string;
  ingest_gate_status: string;
  target_milestone: string;
  active_surveys_ingesting: string[];
  flux_eirp_consistency: {
    target_gaia_dr3_source_id: string;
    band_a_ghz: number;
    band_b_ghz: number;
    flux_limit_band_a_jy: number;
    flux_limit_band_b_jy: number;
    printed_eirp_ratio_b_over_a: number;
    implied_eirp_ratio_b_over_a: number;
    recomputed_flux_ratio_b_over_a: number;
    discrepancy_factor: number;
    equation_reference: string;
  };
  ra_header_unit_anomaly: {
    declared_column_unit: string;
    valid_hourangle_bounds: [number, number];
    observed_values_exceed_24: boolean;
    note: string;
  };
  extragalactic_distance_anomaly: {
    target_name: string;
    printed_distance_pc: number;
    max_galactic_disk_distance_pc: number;
    source_class: string;
    exceeds_galactic_disk_bound: boolean;
    note: string;
  };
  commensal_ingest_invariants: {
    required_flags: Record<string, boolean>;
    invariants: { id: string; description: string }[];
  };
  problems: string[];
}

export interface Adversary {
  git_sha: string;
  rng_seed: number;
  results_sha256: string;
  results: { findings: Finding[] };
}

/**
 * One typed CLI step (v0.3.0c): an executable, a verb, known argument values and the names
 * of the arguments the caller must supply. Never a shell string; render it for copying with
 * `formatCliInvocation` (lib/cliInvocation.ts), which validates every field first.
 */
export interface CliInvocation {
  step?: string;
  executable: string;
  verb: string[];
  args: Record<string, unknown>;
  inputs?: string[];
}

export type Lane = "data" | "methods";
export type AssignmentStatus = "not_applicable" | "pending_witness" | "witnessed";

/**
 * The typed v0.3 fields of one queue job (`GET /api/queue` rows, board `jobs` and
 * `missions`). Every key is optional: a prebuilt board or a server from before a field was
 * added still renders. `null` means "this job has none" (a built-in desk job that is not a
 * registered mission has no lane and no spec digest).
 */
export interface JobContract {
  lane?: Lane | null;
  mission_registered?: boolean;
  /** SHA-256 of the frozen data/missions/<job_id>/spec.json bytes. */
  spec_sha256?: string | null;
  /** SHA-256 of the witnessed assignment.json bytes (Tier-1, once drawn). */
  assignment_sha256?: string | null;
  assignment_status?: AssignmentStatus | null;
  /** v0.3.0d: identity of the sky draw, its drand quicknet round and the cones drawn. */
  assignment_id?: string | null;
  drand_round?: number | null;
  n_assigned_cones?: number | null;
  /** How far the result has been checked, per the newest relevant active ledger record. */
  evidence_status?: string | null;
  closed_by_record_id?: string | null;
  /** Canonical GitHub issue; null until one is recorded (then title + search are given). */
  issue_url?: string | null;
  issue_title?: string | null;
  issue_search_url?: string | null;
  as_of_commit?: string;
  cli_invocation?: CliInvocation;
  cli_steps?: CliInvocation[];
}

export interface JobCore extends JobContract {
  job_id: string;
  tier: string;
  title: string;
  status: string;
  expected_eig_bits: number;
  est_cpu_seconds: number;
  est_reviewer_minutes: number;
  source: string;
  rng_seed: number | null;
  code_git_sha: string | null;
  output_sha256: string | null;
  completed_at?: string | null;
  parameters: Record<string, unknown>;
}

export interface Tier1Job extends JobCore {
  utility_score: number;
  eig_basis: string;
  eig_details: Record<string, unknown>;
  archival_script: string | null;
  commands: { claim: string; script: string | null; report?: string | null };
  linked_evidence: SmallSampleBounds | BackgroundLinkedEvidence | GaiaDr4LinkedEvidence | null;
}

// ------------------------------------- GET /api/radio/gaia-dr4 (v0.3.0e, Pilot Mission 3)
/**
 * A 64-bit Gaia identifier (source_id, solution_id ...). ALWAYS the decimal string the
 * server sends (ruling v0.2.1-R4): a 19-digit id does not survive a JavaScript number, so it
 * is rendered as text and never passed through Number(...).
 */
export type GaiaId = string;

export interface GaiaDr4Nss {
  table: string;
  matched_role: "primary" | "secondary";
  source_id: GaiaId;
  solution_id: GaiaId | null;
  solution_type: string | null;
  period_days: number | null;
}

/** One target of the audit as the summary shows it (stored values + rule-derived flags). */
export interface GaiaDr4Row {
  target_index: number;
  target_name: string;
  sentinel_role: string | null;
  vmag: number | null;
  pointing_corrected: boolean;
  baseline_dist_source: "gaia_dr3_parallax" | "isaacson_2017_vizier";
  d_old_pc: number;
  dist_legacy_pc: number | null;
  catalog_dr3_source_id: GaiaId | null;
  bridge_dr3_source_id: GaiaId | null;
  bridge_id_origin: string | null;
  stage_a_topology: string | null;
  dr4_id_changed: boolean;
  identity_status: "matched" | "ambiguous_match" | "unmatched";
  resolution_stage: "A" | "B" | "C" | null;
  dr4_source_id: GaiaId | null;
  layer_source_id: GaiaId | null;
  bright_source_id: GaiaId | null;
  dr4_basis: "consolidated" | "core" | "bright" | null;
  dr4_dist_source: "gaia_dr4_inverse_parallax" | "legacy_fallback";
  parallax_mas: number | null;
  parallax_error_mas: number | null;
  parallax_snr: number | null;
  d_dr4_pc: number | null;
  dr4_adopted_dist_pc: number;
  eirp_ratio_dr4_vs_baseline: number | null;
  is_major_eirp_shift: boolean;
  is_hip1692_class_jump: boolean;
  outcome_class: string;
  consolidated_differs_from_core: boolean | null;
  d_dr4_core_pc: number | null;
  eirp_ratio_core_vs_baseline: number | null;
  ruwe: number | null;
  ruwe_layer: string | null;
  core_ruwe: number | null;
  consolidated_ruwe: number | null;
  g_mag: number | null;
  v_minus_g_mag: number | null;
  identity_position_separation_arcsec: number | null;
  identity_position_consistent: boolean | null;
  n_nss_rows: number;
  nss: GaiaDr4Nss[];
  flags: string[];
  caveat: string | null;
  /** Sentinel rows only: the frozen spec's role and the overlay's verdict. */
  role?: string;
  verdict?: string;
}

export interface GaiaDr4MirrorVerification {
  status: "dual_mirror_verified" | "single_mirror" | "differs";
  primary_mirror: string;
  verifier_mirror: string | null;
  identical: boolean | null;
  report_sha256?: string;
  subject_content_sha256?: string;
  verified_at_utc?: string;
  n_targets_compared?: number;
  n_identity_differences?: number;
  n_astrometry_differences?: number;
  n_batch_count_differences?: number;
}

export interface GaiaDr4Decision {
  outcome: "qualified_null" | "qualified_failed_screen" | "inconclusive" | "underpowered";
  n_established_identities: number;
  min_established_identities: number;
  n_evaluable_dr3_baseline: number;
  min_evaluable_dr3_baseline: number;
  n_major_eirp_shift_dr3_baseline: number;
  controls_passed: boolean;
}

export interface GaiaDr4Controls {
  n_controls: number;
  n_controls_recovered: number;
  recovery_rate: number | null;
  min_controls: number;
  min_recovery_rate: number;
  controls_passed: boolean;
}

export interface GaiaDr4BaselineSplit {
  n_targets: number;
  n_with_dr4_distance: number;
  n_major_eirp_shift: number;
  n_hip1692_class_jump: number;
}

export interface GaiaDr4Summary {
  schema: string;
  job_id: string;
  survey_id: string;
  data_tier: string;
  provenance: {
    path: string;
    file_sha256: string;
    content_sha256: string;
    data_tier: string;
    code_git_sha: string;
    rule_version: string;
    mission_spec_sha256: string;
    bl_692_csv_sha256: string;
    isaacson_overlay_sha256: string;
    cache_manifest_sha256: string;
    fetched_at_utc: string;
    assembled_at_utc: string;
    query_window_utc: string[];
    reference_epoch: string;
    n_query_batches: number;
    pinned_tables: string[];
    endpoints: Record<string, string>;
  };
  mirror_verification: GaiaDr4MirrorVerification;
  validation_detail: string;
  decision: GaiaDr4Decision;
  controls: GaiaDr4Controls;
  counts: {
    n_targets: number;
    n_distinct_targets: number;
    n_pointing_corrected: number;
    n_bridge_dr3_ids: number;
    identity_status: Record<"matched" | "ambiguous_match" | "unmatched", number>;
    resolution_stage: Record<string, number>;
    dr4_dist_source: Record<"gaia_dr4_inverse_parallax" | "legacy_fallback", number>;
    dr4_basis: Record<string, number>;
    outcome_class: Record<string, number>;
    n_first_gaia_parallax: number;
    n_with_nss_evidence: number;
    n_nss_rows: number;
    n_core_only: number;
    n_dr4_id_changed: number;
    n_shared_dr4_source_ids: number;
    n_identity_position_inconsistent: number;
    [key: string]: unknown;
  };
  baselines: { dr3_parallax: GaiaDr4BaselineSplit; legacy_distance: GaiaDr4BaselineSplit };
  rules: Record<string, number>;
  magnitude_consistency: {
    n_with_dr4_distance: number;
    n_with_v_and_g: number;
    max_abs_v_minus_g_mag: number | null;
    diagnostic_threshold_mag: number;
    n_within_diagnostic_threshold: number;
    frozen_stage_b_tolerance_mag: number;
    note: string;
  };
  major_eirp_shifts: GaiaDr4Row[];
  sentinels: GaiaDr4Row[];
  diagnostics: {
    position_control_misses: GaiaDr4Row[];
    shared_dr4_source_ids: { dr4_source_id: GaiaId; targets: string[]; rows: GaiaDr4Row[] }[];
    core_or_bright_layer_targets: GaiaDr4Row[];
  };
  display_flags: { ruwe_flag: number; note: string };
  caveats: string[];
  statement: string;
  tier_note: string;
  commands: { report: string; validate: string };
}

export type GaiaDr4Block = ({ promoted: true } & GaiaDr4Summary) | { promoted: false; reason: string };

/** v0.3.0e: realized evidence of the completed Gaia DR4 audit (Methods Lane, no ledger record). */
export interface GaiaDr4LinkedEvidence {
  kind: "gaia_dr4_astrometric_audit";
  linked_archival_job: string;
  artifact_path: string;
  artifact_sha256: string;
  artifact_content_sha256: string;
  artifact_data_tier: string;
  artifact_code_git_sha: string;
  assembled_at_utc: string;
  query_window_utc: string[];
  decision: GaiaDr4Decision;
  controls: GaiaDr4Controls;
  mirror_verification: GaiaDr4MirrorVerification;
  counts: Record<string, unknown>;
  baselines: { dr3_parallax: GaiaDr4BaselineSplit; legacy_distance: GaiaDr4BaselineSplit };
  major_eirp_shifts: Pick<
    GaiaDr4Row,
    "target_name" | "dr4_source_id" | "d_old_pc" | "d_dr4_pc" | "eirp_ratio_dr4_vs_baseline" | "is_hip1692_class_jump" | "ruwe" | "n_nss_rows" | "flags"
  >[];
  registered_expected_eig_bits: number;
  statement: string;
  tier_note: string;
  commands: { report: string; validate: string };
}

/** v0.2.1b: realized-vs-predicted EIG linked to the completed background-field job. */
export interface BackgroundLinkedEvidence {
  kind: "background_field_eig";
  linked_archival_job: string;
  statement: string;
  tier_note: string;
  summary_path: string;
  summary_sha256: string;
  summary_data_tier: string;
  summary_code_git_sha: string;
  n_background_stars: number;
  comparison: EigComparisonRow[];
  scope: BackgroundScope;
}

export interface Tier0Job extends JobCore {
  diagnostic_priority: number;
  diagnostic_impact: string;
  eig_note: string;
  commands: { claim: string; run: string; replay: string };
}

export interface Queue {
  queue_path: string;
  tier1_archival: Tier1Job[];
  tier0_compute: Tier0Job[];
  /** v0.3.0c typed surface. */
  schema_version?: string;
  as_of_commit?: string;
  generated_at_utc?: string | null;
  /** "prebuilt_board": the contract comes from runs/board.json; "live": read from the tree. */
  contract_source?: "prebuilt_board" | "live";
}

// ------------------------------------------------- GET /api/board (v0.3.0c / v0.3.0d)
export interface BoardJob extends JobContract {
  job_id: string;
  tier: string;
  title: string;
  status: string;
  expected_eig_bits: number;
  eig_bits_per_hr: number;
  diagnostic_priority: number | null;
  est_cpu_seconds: number;
  est_reviewer_minutes: number;
  source: string;
  code_git_sha: string | null;
  output_sha256: string | null;
  completed_at: string | null;
}

export interface BoardMission extends JobContract {
  job_id: string;
  title: string;
  question: string;
  tier: string;
  hypothesis_id: string;
  competing_hypothesis_id: string;
  spec_path: string;
  assignment_path: string | null;
  assigned_cones: string[];
  n_candidate_cones: number;
  max_cones: number | null;
  status: string;
  n_records: number;
  n_active_records: number;
  /**
   * v0.3.0e (optional: an older board lacks them). How the mission was completed: by an
   * active closing ledger record, or (a fixed-catalog Methods-Lane audit, which has no
   * ledger record) by its pinned, verified artifact.
   */
  completed_by?: "ledger_record" | "pinned_artifact" | null;
  artifact_completion?: {
    completed_by: "pinned_artifact";
    output_path: string | null;
    output_sha256: string;
    code_git_sha: string | null;
    completed_at: string | null;
  } | null;
  artifact_evidence?: GaiaDr4LinkedEvidence | null;
}

export type AuthorRole = "contributor" | "verifier";
export type RecordRelation = "subject_of" | "superseded_by" | "corrected_by";

/** Opt-in, self-reported reproducibility telemetry. Never proof of independence. */
export interface HarnessTelemetry {
  harness: string;
  model?: string | null;
  model_family?: string | null;
}

/**
 * One append-only ledger record as the board materialises it. The four status fields are
 * orthogonal (ruling v0.3.0-P1): `execution_status`, `scientific_outcome`,
 * `evidence_status` and `supersession` (`effective_supersession` is the derived state: a
 * ledger file is never edited, a later verifier record names the one it replaces).
 */
export interface LedgerRow {
  record_id: string;
  path: string;
  sha256: string;
  job_id: string;
  attempt_id: string;
  /** GitHub login of the accountable human operator. */
  operator: string;
  author_role: AuthorRole;
  created_at_utc: string;
  code_git_sha: string;
  execution_status: string;
  scientific_outcome: string;
  evidence_status: string;
  supersession: string;
  effective_supersession: string;
  subject_record_id: string | null;
  supersedes_record_id: string | null;
  supersedes_as: string | null;
  qualified_null_controls_passed: boolean;
  closes_job: boolean;
  closes_job_effective: boolean;
  closing_refusal: string | null;
  harness_telemetry: HarnessTelemetry | null;
  artifact_paths: string[];
  // v0.3.0d additions (optional: an older prebuilt board lacks them).
  tier?: string | null;
  /** CRediT roles derived by rule from author_role and tier; never self-declared. */
  credit_roles?: string[];
  /** Digest of the attempt's result payload (null for a record with none). */
  output_sha256?: string | null;
  /** Later records that name this one (audit / confirmation subject, or supersession). */
  referenced_by?: { record_id: string; relation: RecordRelation }[];
  /** Not in the ledger schema yet; rendered only when present and well-formed. */
  orcid?: string | null;
}

export interface BoardCounts {
  missions: number;
  /** Every completed mission (since v0.3.0e: ledger-closed + artifact-completed). */
  missions_completed: number;
  /** v0.3.0e (optional on older boards, where missions_completed meant exactly this). */
  missions_closed_by_ledger?: number;
  missions_completed_by_artifact?: number;
  jobs: number;
  jobs_completed: number;
  ledger_records: number;
  ledger_records_active: number;
}

export interface Board {
  schema: string;
  as_of_commit: string;
  as_of_head?: string;
  /** Prebuilt boards only: the commit stamped at build time ("unknown" in a git-less image). */
  as_of_commit_built?: string;
  generated_at_utc: string;
  repository?: string;
  /** "prebuilt": runs/board.json as `queue rebuild` wrote it; "live": assembled in memory. */
  source: "prebuilt" | "live";
  /** True when queue.sqlite was written by the same rebuild as this board (null when live). */
  queue_consistent?: boolean | null;
  missions: BoardMission[];
  jobs: BoardJob[];
  ledger: LedgerRow[];
  counts: BoardCounts;
}

/** Outcome of loading the board: the document, or "not prebuilt" (HTTP 503, read-only host). */
export type BoardLoad = { kind: "ok"; board: Board } | { kind: "not_prebuilt"; message: string };

/**
 * A read-only server that has no runs/board.json answers HTTP 503 `board_not_prebuilt`.
 * That is an expected deployment state, not a fault: it is returned as a value so the view
 * can name the fix (`fermi-desk queue rebuild`). Any other error gives null.
 */
export function boardNotPrebuilt(error: unknown): { kind: "not_prebuilt"; message: string } | null {
  if (!(error instanceof ApiError) || error.status !== 503) return null;
  const d = error.detail as { error?: unknown; message?: unknown } | null;
  if (!d || typeof d !== "object" || d.error !== "board_not_prebuilt") return null;
  return { kind: "not_prebuilt", message: typeof d.message === "string" ? d.message : "runs/board.json is not prebuilt" };
}

export async function fetchBoard(): Promise<BoardLoad> {
  try {
    return { kind: "ok", board: await get<Board>("/api/board") };
  } catch (e) {
    const missing = boardNotPrebuilt(e);
    if (missing) return missing;
    throw e;
  }
}

export interface RunResult {
  job: JobCore;
  output_json: { job_id: string; rng_seed: number; results: Record<string, unknown> };
  output_sha256: string;
  output_path: string;
}

export interface ReplayResult {
  job_id: string;
  rng_seed: number;
  recorded_sha256: string;
  replayed_sha256: string;
  match: boolean;
}

export interface RunSummary {
  path: string;
  kind: string;
  run_id: string;
  created_at: string | null;
  git_sha: string | null;
  rng_seed: number | null;
  sha256: string | null;
  sha256_kind: string;
  headline_policy: string | null;
  headline_log10_bf: number | null;
  data_tier: string | null;
}
