import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { CompareRequest, CompareResponse } from "../api";
import { FixedPowerMarksPanel } from "../components/FixedPowerMarksPanel";
import {
  FIXED_POWER_MARK_IDS,
  VACUOUS_BOUND_HELP,
  comparePayloadForMark,
  comparePayloadStandard,
  extractMarkCardData,
  fmtInterval,
  fmtLog10Interval,
  fmtProb,
  formatEirpMarkLabel,
  isFixedPowerMode,
} from "./fixedPower";

function makeMarkResponse(opts: {
  markId: string;
  eirpW: number;
  nDetectable: number;
  nDr4Widened: number;
  vacuous?: boolean;
  recoveryKind?: string;
  recoveryTier?: string;
  sha?: string;
}): CompareResponse {
  const unionLower = opts.vacuous ? 0.0 : 0.999798;
  const frechetUpper = opts.vacuous ? 1.0 : 0.999999;
  const recoveryTier = opts.recoveryTier ?? "illustrative_calibration";
  const recoveryKind = opts.recoveryKind ?? "ideal_radiometer";
  return {
    cached: false,
    headline_policy: "verified_channels_only",
    headline_log10_bf: 0.0,
    headline_exclusion_notes: [],
    receipt: {
      git_sha: "b9ed3be1234567890abcdef1234567890abcdef0",
      rng_seed: 42,
      results_sha256: opts.sha ?? "a".repeat(64),
      radio_mark_id: opts.markId,
      data_tiers_used: ["published_catalog", recoveryTier],
      pointing_merge_policy: "reject_duplicate_pointing_group",
      merge_provenance: null,
      background_field: null,
      held_out_extension_surveys: [],
      results: {
        tier3_quarantine: [],
        hypotheses: {
          frequent_slow_expanders: {
            hypothesis_id: "frequent_slow_expanders",
            tier: 1,
            channels_evaluated: ["radio"],
            expansion: null,
            radio: {
              n_targets: 692,
              expected_reached: 0.10073,
              expected_reached_unconditional: 6.777,
              p_zero_exact_mc: 0.999815,
              p_zero_exact_mc_se: 0.000021,
              n_detectable_primaries: opts.nDetectable,
              radio_mark: {
                id: opts.markId,
                beacon_eirp_w: opts.eirpW,
                rest_frequency_mhz: 1420.405752,
                frequency_frame: "ssb",
                intrinsic_drift_hz_s: 0.0,
                polarization: "unpolarized",
                illumination: "continuous",
                signal_class_sha256: "1658ff602dea17dc782cfe09c5fd741cef7dc78a49d39f71c46d4443a1a2a4dc",
                null_interval_bounds: {
                  method: "frechet_union",
                  lower_formula: "max(0, 1 - sum_j u_j)",
                  upper_formula: "1 - max_j l_j",
                  distribution_free: true,
                },
              },
              recovery_model: {
                kind: recoveryKind,
                data_tier: recoveryTier,
                source_sha256: null,
                signal_class_sha256: "1658ff602dea17dc782cfe09c5fd741cef7dc78a49d39f71c46d4443a1a2a4dc",
                verified_eligible: recoveryTier === "reproduced_archive",
                off_axis_recovery_verified: false,
                merged_verified_eligible: false,
              },
              null_interval: {
                scope: "primary",
                distribution_free: {
                  union_lower: unionLower,
                  frechet_upper: frechetUpper,
                  sum_upper: opts.vacuous ? 1.2 : 0.000202,
                  max_lower: opts.vacuous ? 0.0 : 0.000001,
                  is_vacuous: Boolean(opts.vacuous),
                },
                model_conditional: { lower: 0.999814, upper: 0.999816 },
                point_mc: { p_zero: 0.999815, p_zero_primary_se: 0.000021 },
                dr4_overlay_sha256: "51ff0873" + "0".repeat(56),
                n_dr4_interval_widened: opts.nDr4Widened,
              },
            },
            components: {},
            own_joint: { terms: ["radio"], log10_lr_vs_null: -0.00008 },
          },
        },
        headline: {
          numerator: "frequent_slow_expanders",
          denominator: "rare_fast_expanders",
          terms: ["earth_unreached", "radio"],
          log10_bf_by_term: { earth_unreached: 0.0, radio: -0.00008 },
          term_data_tiers: { earth_unreached: [], radio: ["published_catalog", recoveryTier] },
          log10_bf: -0.00008,
          verified: { log10_bf: 0.0, terms: ["earth_unreached"], log10_bf_by_term: { earth_unreached: 0.0 } },
          radio_null_bf_interval: {
            distribution_free: { log10_bf_lower: -0.00009, log10_bf_upper: -0.00001, sign_determined: true },
            model_conditional: { log10_bf_lower: -0.00008, log10_bf_upper: -0.00008, sign_determined: true },
          },
          headline: {
            policy: "verified_channels_only",
            log10_bf: 0.0,
            terms: ["earth_unreached"],
            channels: [],
            data_tiers: [],
            warning: null,
            headline_exclusion_notes: [
              {
                channel: "radio",
                data_tiers: [recoveryTier],
                held_out_of_reported_headline: recoveryTier !== "reproduced_archive",
                log10_bf_term: -0.00008,
                reasons: ["ideal_radiometer is illustrative_calibration"],
                rulings: ["v0.2.3-R7"],
              },
            ],
          },
        },
      },
    },
  };
}

describe("fixedPower pure helpers (v0.4.0b-prep)", () => {
  it("lists the three benchmark marks in ascending EIRP order", () => {
    expect(FIXED_POWER_MARK_IDS).toEqual(["beacon_1e13_w", "beacon_1e15_w", "beacon_1e17_w"]);
  });

  it("formats powers of 10 cleanly with superscripts and handles edge values", () => {
    expect(formatEirpMarkLabel(1e13)).toBe("10¹³ W");
    expect(formatEirpMarkLabel(1e15)).toBe("10¹⁵ W");
    expect(formatEirpMarkLabel(1e17)).toBe("10¹⁷ W");
    expect(formatEirpMarkLabel(5.29e12)).toBe("5.29 × 10¹² W");
    expect(formatEirpMarkLabel(0)).toBe("—");
    expect(formatEirpMarkLabel(null)).toBe("—");
  });

  it("formats probabilities and closed intervals safely", () => {
    expect(fmtProb(0.999815, 6)).toBe("0.999815");
    expect(fmtProb(null)).toBe("—");
    expect(fmtInterval(0, 1, 2)).toBe("[0.00, 1.00]");
    expect(fmtInterval(null, 1)).toBe("—");
    expect(fmtLog10Interval(-0.0001, 0.0002, 4)).toBe("[-0.0001, +0.0002]");
  });

  it("builds single-mark fixed_power_eirp payloads and strips radio_mark_id in standard modes", () => {
    const base: CompareRequest = {
      geometry_mode: "thin_disk_2d",
      radio_mode: "flat_probability",
      radio_mark_id: "beacon_1e13_w",
      condition_on_earth_unreached: true,
      channels: ["radio", "infrared", "solar_system"],
      include_illustrative: false,
      seed: 42,
      disk_profile: "uniform",
      marginalize_lookback: false,
      pointing_merge_policy: "reject_duplicate_pointing_group",
    };
    const fp = comparePayloadForMark(base, {}, "beacon_1e15_w");
    expect(fp.radio_mode).toBe("fixed_power_eirp");
    expect(fp.radio_mark_id).toBe("beacon_1e15_w");
    expect(isFixedPowerMode("fixed_power_eirp")).toBe(true);
    expect(isFixedPowerMode("flat_probability")).toBe(false);

    const std = comparePayloadStandard(base, {});
    expect("radio_mark_id" in std).toBe(false);
  });

  it("provides a complete ? popover explainer for vacuous [0, 1] distribution-free bounds", () => {
    expect(VACUOUS_BOUND_HELP.title).toContain("[0, 1]");
    expect(VACUOUS_BOUND_HELP.tradeoff).toContain("max(0, 1 − Σ u_j)");
    expect(VACUOUS_BOUND_HELP.invariant).toContain("never averaged or combined");
    expect(VACUOUS_BOUND_HELP.cli).toHaveLength(3);
  });

  it("extracts independent per-mark summaries with tier, detectable count, DR4 widening and vacuous status", () => {
    const c13 = extractMarkCardData(
      "beacon_1e13_w",
      makeMarkResponse({ markId: "beacon_1e13_w", eirpW: 1e13, nDetectable: 691, nDr4Widened: 1, sha: "1".repeat(64) }),
    );
    expect(c13.eirpLabel).toBe("10¹³ W");
    expect(c13.nDetectablePrimaries).toBe(691);
    expect(c13.nDr4IntervalWidened).toBe(1);
    expect(c13.recoveryTier).toBe("illustrative_calibration");
    expect(c13.distributionFree.isVacuous).toBe(false);
    expect(c13.resultsSha256).toBe("1".repeat(64));

    const vac = extractMarkCardData(
      "beacon_1e17_w",
      makeMarkResponse({ markId: "beacon_1e17_w", eirpW: 1e17, nDetectable: 692, nDr4Widened: 0, vacuous: true }),
    );
    expect(vac.distributionFree.isVacuous).toBe(true);
    expect(vac.distributionFree.unionLower).toBe(0);
    expect(vac.distributionFree.frechetUpper).toBe(1);
  });
});

describe("FixedPowerMarksPanel rendering (DESIGN.md & ruling v0.4.0b-R4)", () => {
  const cards = [
    extractMarkCardData(
      "beacon_1e13_w",
      makeMarkResponse({ markId: "beacon_1e13_w", eirpW: 1e13, nDetectable: 691, nDr4Widened: 1, sha: "1".repeat(64) }),
    ),
    extractMarkCardData(
      "beacon_1e15_w",
      makeMarkResponse({ markId: "beacon_1e15_w", eirpW: 1e15, nDetectable: 691, nDr4Widened: 0, sha: "2".repeat(64) }),
    ),
    extractMarkCardData(
      "beacon_1e17_w",
      makeMarkResponse({ markId: "beacon_1e17_w", eirpW: 1e17, nDetectable: 692, nDr4Widened: 0, vacuous: true, sha: "3".repeat(64) }),
    ),
  ];

  const html = renderToStaticMarkup(
    <FixedPowerMarksPanel cards={cards} geometryLabel="Flat sheet (2D)" seed={42} driftRateRangeHzS={[-2.0, 2.0]} />,
  );

  it("renders all three marks side by side with amber illustrative_calibration badges and zero combined headline", () => {
    expect(html).toContain("Zero Combined Headline");
    expect(html).toContain("never averaged, summed, or combined");
    expect(html).toContain('data-mark="beacon_1e13_w"');
    expect(html).toContain('data-mark="beacon_1e15_w"');
    expect(html).toContain('data-mark="beacon_1e17_w"');
    expect(html).toContain("691 / 692");
    expect(html).toContain("692 / 692");
    expect(html).toContain("tier-illustrative");
    expect(html).toContain("VACUOUS [0, 1] — honest null bound");
    expect(html).toContain("[-2.0, 2.0] Hz/s");
    expect(html).toContain("11111111");
    expect(html).toContain("22222222");
    expect(html).toContain("33333333");
    expect(html).not.toMatch(/NaN|undefined|\[object Object\]/);
  });
});
