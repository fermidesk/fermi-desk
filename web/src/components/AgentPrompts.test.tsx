// v0.4.1 unit tests: AgentPrompts 1-click copy component, Overview "What Has It Found So Far?"
// callout strip, and AdversaryShelf rendering of bl692_pointing_headers & cosmic_table3_integrity.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { Bl692PointingHeadersDetails, CosmicTable3Details, Finding, Health } from "../api";
import { AGENT_PROMPTS, PROMPT_FIRST_PR, PROMPT_SKEPTIC_CHECK, copyPromptText } from "../lib/agentPrompts";
import { Bl692PointingHeadersDetail, CosmicTable3Detail } from "../views/AdversaryShelf";
import { Overview } from "../views/Overview";
import { OnboardingCallout } from "../views/QueueView";
import { AgentPromptCard, AgentPromptGrid } from "./AgentPrompts";

const noop = () => undefined;
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/&amp;/g, "&").replace(/\s+/g, " ");

describe("AgentPrompts (v0.4.1 Try It With Your Agent)", () => {
  it("exports Prompt A (60-second skeptic check) and Prompt B (15-minute first-PR mission)", () => {
    expect(AGENT_PROMPTS).toHaveLength(2);
    expect(PROMPT_SKEPTIC_CHECK.prompt).toContain("https://github.com/fermidesk/fermi-desk");
    expect(PROMPT_SKEPTIC_CHECK.prompt).toContain("uv run fermi-desk validate");
    expect(PROMPT_SKEPTIC_CHECK.prompt).toContain("uv run fermi-desk adversary run --seed 42");
    expect(PROMPT_FIRST_PR.prompt).toContain("AGENTS.md");
    expect(PROMPT_FIRST_PR.prompt).toContain("skills/contribute/SKILL.md");
    expect(PROMPT_FIRST_PR.prompt).toContain("finite_disk_prior_sensitivity_grid");
  });

  it("renders both prompt cards with 1-click copy buttons and queue jump action", () => {
    const html = renderToStaticMarkup(<AgentPromptGrid onOpenQueue={noop} />);
    expect(html).toContain('data-section="try-with-agent"');
    expect(html).toContain('data-prompt-card="skeptic_check"');
    expect(html).toContain('data-prompt-card="first_pr_mission"');
    expect(html).toContain('data-copy-prompt="skeptic_check"');
    expect(html).toContain('data-copy-prompt="first_pr_mission"');
    expect(text(html)).toContain("Copy Prompt");
    expect(text(html)).toContain("Open Pilot Mission 1 in Queue");
  });

  it("copies prompt text via Clipboard API and fails closed when clipboard is unavailable", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    await expect(copyPromptText(PROMPT_SKEPTIC_CHECK.prompt, { writeText })).resolves.toBe(true);
    expect(writeText).toHaveBeenCalledWith(PROMPT_SKEPTIC_CHECK.prompt);

    await expect(copyPromptText("x", undefined)).resolves.toBe(false);
    const rejecting = vi.fn().mockRejectedValue(new Error("denied"));
    await expect(copyPromptText("x", { writeText: rejecting })).resolves.toBe(false);
  });

  it("surfaces compact Prompt B inside Pilot Mission 1 OnboardingCallout on QueueView", () => {
    const html = renderToStaticMarkup(<OnboardingCallout estCpuSeconds={380} />);
    expect(html).toContain('data-callout="byoa"');
    expect(html).toContain('data-prompt-card="first_pr_mission"');
    expect(html).toContain("prompt-card-compact");
    expect(text(html)).toContain("finite_disk_prior_sensitivity_grid");
  });

  it("renders a standalone compact AgentPromptCard without requiring an action slot", () => {
    const html = renderToStaticMarkup(<AgentPromptCard prompt={PROMPT_SKEPTIC_CHECK} compact />);
    expect(html).toContain('data-prompt-card="skeptic_check"');
    expect(html).not.toContain("prompt-action");
  });
});

describe("Overview: What Has It Found So Far? callout & agent prompts", () => {
  const health = {
    validation_passed: true,
    validation_checks_passed: 57,
    validation_checks_total: 57,
    read_only: false,
    allowed_seeds: null,
    large_n_false_alarm_3sigma: {
      n_flagged: 41,
      n_stars: 1248,
      rate: 41 / 1248,
      clopper_pearson_95: [0.0237, 0.0443],
      nominal_false_alarm: 0.0027,
    },
    fixed_power_recovery_tier: "reproduced_archive",
    fixed_power_recovery_summary: {
      n_recovered: 309,
      n_injected: 900,
      n_decoy_false_positives: 2,
      n_decoys: 90,
      n_observed: 649,
      n_targets: 692,
      artifact_sha256: "60dc302d0afa0a25af24dbf2288e1f2cc5168f3397952aeef4db2e6dd891a0cd",
    },
  } as unknown as Health;

  const html = renderToStaticMarkup(<Overview health={health} go={noop} />);
  const t = text(html);

  it("renders all four findings bullets with plain-English takeaways and tab links", () => {
    expect(html).toContain('data-section="findings-callout"');
    expect(t).toContain("Has it found anything yet?");
    expect(t).toContain("Zero alien signals");
    expect(t).toContain("HIP 1692 (1,176× EIRP shift)");
    expect(t).toContain("Isaacson 2017 (14 −10° sign-flipped stars)");
    expect(t).toContain("BL-692 GBT header audit (HIP 76219 anomaly)");
    expect(t).toContain("AllWISE Large-N (3.29% 3σ false-alarm rate, 12.2× nominal)");
    expect(t).toContain("Blinded BL-692 HI-line recovery (309/900, 2/90 decoys)");
    expect(t).toContain("Open Macro Desk");
    expect(t).toContain("Inspect Adversary Feed");
    expect(t).toContain("Inspect Infrared Drill-Down");
    expect(t).toContain("Inspect Radio Drill-Down");
  });

  it("places both Try It With Your Agent prompt cards on the Overview tab", () => {
    expect(html).toContain('data-section="try-with-agent"');
    expect(html).toContain('data-prompt-card="skeptic_check"');
    expect(html).toContain('data-prompt-card="first_pr_mission"');
  });
});

describe("AdversaryShelf: v0.4.1 pointing-header and COSMIC Table 3 rendering", () => {
  const headerDetails: Bl692PointingHeadersDetails = {
    artifact_path: "data/calibrations/bl692_fixed_power_recovery.json",
    artifact_sha256: "60dc302d0afa0a25af24dbf2288e1f2cc5168f3397952aeef4db2e6dd891a0cd",
    artifact_data_tier: "reproduced_archive",
    artifact_code_git_sha: "64e561578418a988898e1d8bcd18c3264e0ee587",
    n_total_audited: 17,
    isaacson_minus_10: {
      n_total: 14,
      n_confirmed_south: 13,
      n_anomalies: 1,
      confirmed_south_dec_range_deg: [-10.495, -9.744],
      anomalies: [
        {
          target_name: "HIP 76219",
          audit_group: "isaacson_minus_10",
          catalog_ra_deg: 233.5446,
          catalog_dec_deg: 10.0644,
          true_ra_deg: 233.5446,
          true_dec_deg: -10.0645,
          header_ra_deg: 223.6229,
          header_src_dej_deg: 16.1003,
          sep_from_true_arcsec: 100609.3,
          sep_from_catalog_arcsec: 41001.3,
          source_url: "https://example.invalid/Hip72944.h5",
          header_hemisphere: "north",
          is_header_anomaly: true,
        },
      ],
      rows: [
        {
          target_name: "HIP 76219",
          audit_group: "isaacson_minus_10",
          catalog_ra_deg: 233.5446,
          catalog_dec_deg: 10.0644,
          true_ra_deg: 233.5446,
          true_dec_deg: -10.0645,
          header_ra_deg: 223.6229,
          header_src_dej_deg: 16.1003,
          sep_from_true_arcsec: 100609.3,
          sep_from_catalog_arcsec: 41001.3,
          source_url: "https://example.invalid/Hip72944.h5",
          header_hemisphere: "north",
          is_header_anomaly: true,
        },
      ],
    },
    enriquez_minus_00: {
      n_total: 3,
      n_positive_header_dec: 3,
      n_negative_header_dec: 0,
      rows: [
        {
          target_name: "HIP 12530",
          audit_group: "enriquez_minus_00",
          catalog_ra_deg: 40.3083,
          catalog_dec_deg: -0.6956,
          true_ra_deg: 40.3083,
          true_dec_deg: -0.6956,
          header_ra_deg: 40.3091,
          header_src_dej_deg: 0.6961,
          sep_from_true_arcsec: 5010.0,
          sep_from_catalog_arcsec: 5010.0,
          source_url: "https://example.invalid/HIP12530.h5",
          header_hemisphere: "north",
          is_header_anomaly: true,
        },
      ],
    },
    recomputation_problems: [],
    note: "Measured from GBT filterbank headers.",
  };

  const cosmicDetails: CosmicTable3Details = {
    claim_path: "data/adversary_claims/cosmic_table3.yaml",
    claim_id: "cosmic_table3_integrity",
    claim_sha256: "a".repeat(64),
    data_tier: "published_catalog",
    survey_reference: "Myburgh et al. 2026, arXiv:2608.18275, VLA COSMIC Table 3",
    pointing_group_id: "vla_cosmic_commensal_table3",
    ingest_gate_status: "hold_physical_eirp_ingest",
    target_milestone: "v0.5.0",
    active_surveys_ingesting: [],
    flux_eirp_consistency: {
      target_gaia_dr3_source_id: "3073619025268414208",
      band_a_ghz: 25,
      band_b_ghz: 50,
      flux_limit_band_a_jy: 74.24,
      flux_limit_band_b_jy: 193.02,
      printed_eirp_ratio_b_over_a: 0.683,
      implied_eirp_ratio_b_over_a: 2.6,
      recomputed_flux_ratio_b_over_a: 193.02 / 74.24,
      discrepancy_factor: (193.02 / 74.24) / 0.683,
      equation_reference: "Eq. 3",
    },
    ra_header_unit_anomaly: {
      declared_column_unit: "hourangle",
      valid_hourangle_bounds: [0, 24],
      observed_values_exceed_24: true,
      note: "RA > 24",
    },
    extragalactic_distance_anomaly: {
      target_name: "QSO J0854+2006",
      printed_distance_pc: 90090.09,
      max_galactic_disk_distance_pc: 30000,
      source_class: "extragalactic_quasar",
      exceeds_galactic_disk_bound: true,
      note: "quasar",
    },
    commensal_ingest_invariants: {
      required_flags: { require_pointing_group_deduplication: true },
      invariants: [
        { id: "multi_beam_pointing_accounting", description: "Deduplicate stars." },
        { id: "sensitivity_ledger_provenance", description: "Pin per-beam sensitivity." },
      ],
    },
    problems: [],
  };

  const mk = (check: string, details: unknown): Finding => ({
    check,
    status: "finding",
    severity: "warning",
    summary: "summary",
    details: details as Record<string, unknown>,
    citations: [],
    repro_command: "uv run fermi-desk adversary run --seed 42",
  });

  it("renders BL-692 pointing-header audit with HIP 76219 anomaly outside the fold and reproduced_archive badge", () => {
    const html = renderToStaticMarkup(<Bl692PointingHeadersDetail finding={mk("bl692_pointing_headers", headerDetails)} />);
    expect(html).toContain('data-detail="bl692-pointing-headers"');
    expect(html).toContain("tier-archive");
    expect(html).toContain('data-anomaly="pointing-header"');
    // Anomaly appears BEFORE the <details> fold (DESIGN.md Sec. 1.1: a fold never hides a problem).
    expect(html.indexOf('data-anomaly="pointing-header"')).toBeLessThan(html.indexOf("<details>"));
    const t = text(html);
    expect(t).toContain("13 of 14 isaacson_minus_10 stars");
    expect(t).toContain("HIP 76219");
    expect(t).toContain("+16.100°");
    expect(t).toContain("100,609.3″");
    expect(t).toContain("HIP 12530 (+0.696°)");
  });

  it("renders COSMIC Table 3 integrity finding with published_catalog badge, gate chip, and invariants", () => {
    const html = renderToStaticMarkup(<CosmicTable3Detail finding={mk("cosmic_table3_integrity", cosmicDetails)} />);
    expect(html).toContain('data-detail="cosmic-table3"');
    expect(html).toContain("tier-published");
    expect(html).toContain("hold_physical_eirp_ingest");
    const t = text(html);
    expect(t).toContain("3073619025268414208");
    expect(t).toContain("2.600");
    expect(t).toContain("0.683");
    expect(t).toContain("QSO J0854+2006");
    expect(t).toContain("90,090.09 pc");
    expect(t).toContain("multi_beam_pointing_accounting");
  });
});
