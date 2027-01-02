// Pure formatting & extraction helpers for fixed_power_eirp three-mark views (v0.4.0b-prep).
// Ruling v0.4.0b-R4: marks (10^13 W, 10^15 W, 10^17 W) are ALWAYS rendered side by side as
// independent single-mark requests — never averaged, summed, or chained into one headline.
// No I/O, no DOM; unit-tested in fixedPower.test.ts.
import type { CompareRequest, CompareResponse, RadioMode } from "../api";
import type { HelpContent } from "./merge";

export const FIXED_POWER_MARK_IDS = [
  "beacon_1e13_w",
  "beacon_1e15_w",
  "beacon_1e17_w",
] as const;

export type FixedPowerMarkId = (typeof FIXED_POWER_MARK_IDS)[number];

const SUPERSCRIPTS: Record<string, string> = {
  "0": "⁰",
  "1": "¹",
  "2": "²",
  "3": "³",
  "4": "⁴",
  "5": "⁵",
  "6": "⁶",
  "7": "⁷",
  "8": "⁸",
  "9": "⁹",
  "-": "⁻",
};

function toSuperscript(n: number): string {
  return String(n)
    .split("")
    .map((ch) => SUPERSCRIPTS[ch] ?? ch)
    .join("");
}

/** Human-readable power label (e.g. 1e13 -> "10¹³ W", 5.29e12 -> "5.29 × 10¹² W"). */
export function formatEirpMarkLabel(eirpW: number | null | undefined): string {
  if (typeof eirpW !== "number" || !Number.isFinite(eirpW) || eirpW <= 0) return "—";
  const exp = Math.floor(Math.log10(eirpW));
  const mantissa = eirpW / 10 ** exp;
  if (Math.abs(mantissa - 1) < 1e-6) return `10${toSuperscript(exp)} W`;
  return `${mantissa.toFixed(2)} × 10${toSuperscript(exp)} W`;
}

/** Plain-English `?` explainer for vacuous [0, 1] distribution-free null bounds. */
export const VACUOUS_BOUND_HELP: HelpContent = {
  title: "Why is a vacuous [0, 1] distribution-free bound an honest result?",
  tradeoff:
    "The distribution-free interval [max(0, 1 − Σ u_j), 1 − max l_j] makes zero assumptions about how target detections correlate across the sky. " +
    "Whenever the sum of per-target upper detection probabilities Σ u_j reaches 1 while no single star alone guarantees detection (max l_j = 0), " +
    "the distribution-free bound widens to [0, 1] — meaning the null cannot be bounded without an explicit correlation model.",
  invariant:
    "A vacuous [0, 1] bound is reported verbatim as a first-class scientific output, never hidden or replaced by the model-conditional interval or point MC estimate. " +
    "Marks at 10¹³ W, 10¹⁵ W, and 10¹⁷ W are evaluated strictly side by side and are never averaged or combined into one headline (ruling v0.4.0b-R4; SPEC.md Sec. 4.3).",
  cli: [
    "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode fixed_power_eirp --radio-mark beacon_1e13_w --seed 42",
    "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode fixed_power_eirp --radio-mark beacon_1e15_w --seed 42",
    "uv run fermi-desk compare --geometry thin_disk_2d --radio-mode fixed_power_eirp --radio-mark beacon_1e17_w --seed 42",
  ],
};

export interface FixedPowerMarkCardData {
  markId: string;
  eirpLabel: string;
  beaconEirpW: number | null;
  restFrequencyMhz: number | null;
  intrinsicDriftHzS: number | null;
  signalClassSha256: string | null;
  nDetectablePrimaries: number | null;
  nTargets: number | null;
  recoveryKind: string;
  recoveryTier: string;
  verifiedEligible: boolean;
  offAxisRecoveryVerified: boolean;
  mergedVerifiedEligible: boolean;
  nDr4IntervalWidened: number | null;
  numeratorId: string;
  denominatorId: string;
  distributionFree: {
    unionLower: number | null;
    frechetUpper: number | null;
    isVacuous: boolean;
  };
  modelConditional: {
    lower: number | null;
    upper: number | null;
  };
  pointMc: {
    pZero: number | null;
    se: number | null;
  };
  bfDistributionFree: {
    lower: number | null;
    upper: number | null;
    signDetermined: boolean;
  } | null;
  bfModelConditional: {
    lower: number | null;
    upper: number | null;
    signDetermined: boolean;
  } | null;
  radioLog10Bf: number | null;
  headlineLog10Bf: number | null;
  headlinePolicy: string;
  radioHeldOut: boolean;
  exclusionReasons: string[];
  resultsSha256: string | null;
  cached: boolean;
}

/** Format a probability in [0, 1] with fixed decimal precision or a dash when absent. */
export function fmtProb(v: number | null | undefined, digits = 6): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

/** Format a closed interval `[lo, hi]` with fixed decimal precision. */
export function fmtInterval(
  lo: number | null | undefined,
  hi: number | null | undefined,
  digits = 6,
): string {
  if (typeof lo !== "number" || typeof hi !== "number" || !Number.isFinite(lo) || !Number.isFinite(hi)) {
    return "—";
  }
  return `[${lo.toFixed(digits)}, ${hi.toFixed(digits)}]`;
}

/** Format a signed `log10 BF` interval `[lo, hi]`. */
export function fmtLog10Interval(
  lo: number | null | undefined,
  hi: number | null | undefined,
  digits = 5,
): string {
  if (typeof lo !== "number" || typeof hi !== "number" || !Number.isFinite(lo) || !Number.isFinite(hi)) {
    return "—";
  }
  const s = (x: number) => `${x >= 0 ? "+" : ""}${x.toFixed(digits)}`;
  return `[${s(lo)}, ${s(hi)}]`;
}

/** Build the single-mark `/api/compare` payload for one fixed-power mark. */
export function comparePayloadForMark(
  config: CompareRequest,
  geo: Partial<CompareRequest>,
  markId: string,
): CompareRequest {
  const payload: CompareRequest = {
    ...config,
    ...geo,
    radio_mode: "fixed_power_eirp",
    radio_mark_id: markId,
  };
  if (!payload.radio_survey_ids || payload.radio_survey_ids.length === 0) {
    delete payload.radio_survey_ids;
  }
  return payload;
}

/** Build the standard `/api/compare` payload for non-fixed-power modes (omits radio_mark_id). */
export function comparePayloadStandard(
  config: CompareRequest,
  geo: Partial<CompareRequest>,
): Omit<CompareRequest, "radio_mark_id"> {
  const { radio_mark_id: _omitted, ...rest } = { ...config, ...geo };
  void _omitted;
  if (!rest.radio_survey_ids || rest.radio_survey_ids.length === 0) {
    delete rest.radio_survey_ids;
  }
  return rest;
}

export function isFixedPowerMode(mode: RadioMode): boolean {
  return mode === "fixed_power_eirp";
}

/**
 * Extract one independent mark's side-by-side summary from its `/api/compare` receipt.
 * Never combines, averages, or chains values across marks.
 */
export function extractMarkCardData(markId: string, resp: CompareResponse): FixedPowerMarkCardData {
  const res = resp.receipt.results;
  const hl = res.headline;
  const numId = hl.numerator;
  const denId = hl.denominator;
  const numRadio = res.hypotheses[numId]?.radio;
  const mark = numRadio?.radio_mark;
  const rec = numRadio?.recovery_model;
  const ni = numRadio?.null_interval;
  const bf = hl.radio_null_bf_interval;
  const radioNote = (hl.headline.headline_exclusion_notes ?? []).find((n) => n.channel === "radio");
  const ms = resp.multi_survey_radio ?? res.multi_survey_radio ?? null;
  const weakestLinkIllustrative = ms?.effective_radio_tier === "illustrative_calibration";

  const recoveryTier = weakestLinkIllustrative
    ? "illustrative_calibration"
    : (rec?.data_tier ?? "illustrative_calibration");
  const radioHeldOut = radioNote ? radioNote.held_out_of_reported_headline : !hl.headline.terms.includes("radio");

  return {
    markId: mark?.id ?? resp.receipt.radio_mark_id ?? markId,
    eirpLabel: formatEirpMarkLabel(mark?.beacon_eirp_w),
    beaconEirpW: mark?.beacon_eirp_w ?? null,
    restFrequencyMhz: mark?.rest_frequency_mhz ?? null,
    intrinsicDriftHzS: mark?.intrinsic_drift_hz_s ?? null,
    signalClassSha256: mark?.signal_class_sha256 ?? null,
    nDetectablePrimaries: numRadio?.n_detectable_primaries ?? null,
    nTargets: ms?.merge_provenance.n_unique_physical_stars ?? numRadio?.n_targets ?? 692,
    recoveryKind: rec?.kind ?? "ideal_radiometer",
    recoveryTier,
    verifiedEligible: weakestLinkIllustrative ? false : Boolean(rec?.verified_eligible),
    offAxisRecoveryVerified: Boolean(rec?.off_axis_recovery_verified),
    mergedVerifiedEligible: Boolean(rec?.merged_verified_eligible),
    nDr4IntervalWidened: ni?.n_dr4_interval_widened ?? null,
    numeratorId: numId,
    denominatorId: denId,
    distributionFree: {
      unionLower: ni?.distribution_free.union_lower ?? null,
      frechetUpper: ni?.distribution_free.frechet_upper ?? null,
      isVacuous: Boolean(ni?.distribution_free.is_vacuous),
    },
    modelConditional: {
      lower: ni?.model_conditional.lower ?? null,
      upper: ni?.model_conditional.upper ?? null,
    },
    pointMc: {
      pZero: ni?.point_mc.p_zero ?? numRadio?.p_zero_exact_mc ?? null,
      se: ni?.point_mc.p_zero_primary_se ?? numRadio?.p_zero_exact_mc_se ?? null,
    },
    bfDistributionFree: bf
      ? {
          lower: bf.distribution_free.log10_bf_lower,
          upper: bf.distribution_free.log10_bf_upper,
          signDetermined: bf.distribution_free.sign_determined,
        }
      : null,
    bfModelConditional: bf
      ? {
          lower: bf.model_conditional.log10_bf_lower,
          upper: bf.model_conditional.log10_bf_upper,
          signDetermined: bf.model_conditional.sign_determined,
        }
      : null,
    radioLog10Bf: hl.log10_bf_by_term["radio"] ?? null,
    headlineLog10Bf: hl.headline.log10_bf,
    headlinePolicy: hl.headline.policy,
    radioHeldOut,
    exclusionReasons: radioNote?.reasons ?? [],
    resultsSha256: resp.receipt.results_sha256 ?? null,
    cached: resp.cached,
  };
}
