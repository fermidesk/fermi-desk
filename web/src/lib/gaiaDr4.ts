// Pure helpers for the Gaia DR4 Astrometric Audit section (v0.3.0e, Pilot Mission 3).
//
// Every number shown comes from GET /api/radio/gaia-dr4 (or the queue's linked evidence),
// which is the read-only summary of the pinned, dual-mirror-verified overlay. Nothing here
// re-derives a distance or names a target: rows are selected by the server's rules and
// rendered as received. 64-bit Gaia ids stay strings end to end (ruling v0.2.1-R4).
import type { GaiaDr4LinkedEvidence, GaiaDr4MirrorVerification, GaiaDr4Row, GaiaDr4Summary, GaiaId } from "../api";
import { gaiaIdText } from "./background";

export const DASH = "—";

/** A Gaia DR4 / DR3 id as text, exactly as received ("—" when there is none). */
export function gaiaId(id: GaiaId | null | undefined): string {
  return id === null || id === undefined ? DASH : gaiaIdText(id);
}

const finite = (x: number | null | undefined): x is number => typeof x === "number" && Number.isFinite(x);

/** "18.00" (pc, two decimals) or "—". */
export function fmtPc(x: number | null | undefined): string {
  return finite(x) ? x.toFixed(2) : DASH;
}

/** "350.60×" or "—". */
export function fmtRatio(x: number | null | undefined): string {
  return finite(x) ? `${x.toFixed(2)}×` : DASH;
}

/** "73.67" or "68.51 (core)" when the basis layer has no RUWE and the core one is shown. */
export function fmtRuwe(row: Pick<GaiaDr4Row, "ruwe" | "ruwe_layer" | "dr4_basis">): string {
  if (!finite(row.ruwe)) return DASH;
  const other = row.ruwe_layer && row.ruwe_layer !== row.dr4_basis ? ` (${row.ruwe_layer})` : "";
  return `${row.ruwe.toFixed(2)}${other}`;
}

/** "SB1 P = 3.609 d" for each NSS row, or "—". */
export function fmtNss(row: Pick<GaiaDr4Row, "nss">): string {
  if (!row.nss.length) return DASH;
  return row.nss
    .map((n) => `${n.solution_type ?? n.table.replace("gaiadr4.", "")}${finite(n.period_days) ? ` P = ${Number(n.period_days.toPrecision(4))} d` : ""}`)
    .join("; ");
}

export interface Verdict {
  outcome: string;
  controlsPassed: boolean;
  headline: string;
  detail: string;
}

/** The mechanical decision, stated with the numbers the frozen rule compared. */
export function verdict(s: GaiaDr4Summary): Verdict {
  const d = s.decision;
  const dr3 = s.baselines.dr3_parallax;
  const c = s.controls;
  return {
    outcome: d.outcome,
    controlsPassed: d.controls_passed,
    headline:
      `${dr3.n_major_eirp_shift} of ${dr3.n_with_dr4_distance} DR3-parallax targets with a DR4 distance move EIRP_min by ` +
      `≥ ${s.rules["major_eirp_ratio"]}× (${dr3.n_hip1692_class_jump} HIP 1692-class, ≥ ${s.rules["hip1692_class_eirp_ratio"]}×)`,
    detail:
      `Frozen rule: ${d.n_established_identities} established identities (≥ ${d.min_established_identities}), ` +
      `${d.n_evaluable_dr3_baseline} evaluable DR3-parallax targets (≥ ${d.min_evaluable_dr3_baseline}), position control ` +
      `${c.n_controls_recovered}/${c.n_controls} (≥ ${c.min_controls} controls at ≥ ${Math.round(100 * c.min_recovery_rate)}%): ` +
      `controls ${d.controls_passed ? "passed" : "FAILED"}.`,
  };
}

export interface Parity {
  ok: boolean;
  label: string;
  mirrors: string;
  detail: string;
}

/** The dual-mirror parity badge: "dual-mirror verified" only for a clean, recorded re-query. */
export function parity(mv: GaiaDr4MirrorVerification): Parity {
  const mirrors = mv.verifier_mirror ? `${mv.primary_mirror} + ${mv.verifier_mirror}` : mv.primary_mirror;
  if (mv.status !== "dual_mirror_verified" || mv.identical !== true) {
    return {
      ok: false,
      label: mv.status === "single_mirror" ? "single mirror" : "MIRRORS DIFFER",
      mirrors,
      detail: mv.status === "single_mirror" ? "no verification re-query is recorded" : "the re-query found differences",
    };
  }
  const diffs = [mv.n_identity_differences, mv.n_astrometry_differences, mv.n_batch_count_differences];
  const clean = diffs.every((n) => n === 0);
  return {
    ok: clean,
    label: clean ? "dual-mirror verified" : "MIRRORS DIFFER",
    mirrors,
    detail:
      `${diffs[0]} identity · ${diffs[1]} astrometry · ${diffs[2]} batch-count differences over ` +
      `${mv.n_targets_compared ?? DASH} targets (primary ${mv.primary_mirror}, re-query on ${mv.verifier_mirror})`,
  };
}

export interface Stat {
  key: string;
  label: string;
  value: string;
  sub: string;
}

/** The five headline counts of the section, each from the stored summary. */
export function keyStats(s: GaiaDr4Summary): Stat[] {
  const c = s.counts;
  const id = c.identity_status;
  const stageA = c.resolution_stage["A"] ?? 0;
  const stageC = c.resolution_stage["C"] ?? 0;
  const dist = c.dr4_dist_source;
  const dr3 = s.baselines.dr3_parallax;
  const ctl = s.controls;
  return [
    {
      key: "matched",
      label: "DR4 identities matched",
      value: `${id.matched}/${c.n_distinct_targets}`,
      sub: `${stageA} Stage A (DR3 id bridge) · ${id.matched - stageA - stageC} Stage B (position)${stageC ? ` · ${stageC} Stage C` : ""} · ${id.ambiguous_match} ambiguous · ${id.unmatched} unmatched`,
    },
    {
      key: "distances",
      label: "Gaia DR4 distances",
      value: `${dist.gaia_dr4_inverse_parallax}`,
      sub: `+${c.n_first_gaia_parallax} first Gaia parallaxes · ${dist.legacy_fallback} keep the legacy distance`,
    },
    {
      key: "nss",
      label: "NSS rows",
      value: `${c.n_nss_rows}`,
      sub: `non-single-star solutions across ${c.n_with_nss_evidence} targets`,
    },
    {
      key: "control",
      label: "Position control",
      value: `${ctl.n_controls_recovered}/${ctl.n_controls}`,
      sub: `Stage A identities re-found at their J2000 position (needs ≥ ${ctl.min_controls} at ≥ ${Math.round(100 * ctl.min_recovery_rate)}%)`,
    },
    {
      key: "dr3_shifts",
      label: "DR3-baseline major shifts",
      value: `${dr3.n_major_eirp_shift}`,
      sub: `of ${dr3.n_with_dr4_distance} DR3-parallax targets with a DR4 distance (${dr3.n_targets} on that baseline)`,
    },
  ];
}

export type RowTone = "binary" | "nss" | "clean" | "miss" | "plain";

/** How a row's caveat is drawn: a high-RUWE source without an NSS solution is an attention state. */
export function rowTone(row: Pick<GaiaDr4Row, "flags">): RowTone {
  if (row.flags.includes("high_ruwe_without_nss")) return "binary";
  if (row.flags.includes("position_inconsistent")) return "miss";
  if (row.flags.includes("nss_solution")) return "nss";
  if (row.flags.includes("clean_single_star_fit")) return "clean";
  return "plain";
}

export interface TableRow {
  key: string;
  target: string;
  dr4Id: string;
  stage: string;
  dOld: string;
  baseline: "DR3" | "legacy";
  dDr4: string;
  ratio: string;
  hip1692Class: boolean;
  ruwe: string;
  nss: string;
  tone: RowTone;
  note: string;
  tags: string[];
}

function tableRow(row: GaiaDr4Row, tags: string[] = [], extraNote: string | null = null): TableRow {
  const fallback = row.d_dr4_pc === null && row.identity_status === "matched" ? `keeps its ${row.d_old_pc} pc legacy distance (${row.outcome_class})` : null;
  const status = row.identity_status === "matched" ? null : `${row.identity_status}: no DR4 number is reported`;
  const note = [row.caveat, extraNote, row.caveat ? null : status ?? fallback].filter(Boolean).join(" ");
  return {
    key: row.target_name,
    target: row.target_name,
    dr4Id: gaiaId(row.dr4_source_id),
    stage: row.resolution_stage ?? DASH,
    dOld: fmtPc(row.d_old_pc),
    baseline: row.baseline_dist_source === "gaia_dr3_parallax" ? "DR3" : "legacy",
    dDr4: fmtPc(row.d_dr4_pc),
    ratio: fmtRatio(row.eirp_ratio_dr4_vs_baseline),
    hip1692Class: row.is_hip1692_class_jump,
    ruwe: fmtRuwe(row),
    nss: fmtNss(row),
    tone: rowTone(row),
    note,
    tags,
  };
}

/** "3 legacy-baseline major EIRP shifts (≥ 2×) · 0 on the DR3-parallax baseline". */
export function shiftTitle(s: GaiaDr4Summary): string {
  const legacy = s.baselines.legacy_distance;
  const dr3 = s.baselines.dr3_parallax;
  return (
    `${legacy.n_major_eirp_shift} legacy-baseline major EIRP shift${legacy.n_major_eirp_shift === 1 ? "" : "s"} ` +
    `(≥ ${s.rules["major_eirp_ratio"]}×, ${legacy.n_hip1692_class_jump} HIP 1692-class, of ${legacy.n_with_dr4_distance} first Gaia parallaxes) · ` +
    `${dr3.n_major_eirp_shift} on the DR3-parallax baseline`
  );
}

/** The major EIRP shifts, in the server's order (largest ratio first). */
export function shiftRows(s: GaiaDr4Summary): TableRow[] {
  return s.major_eirp_shifts.map((r) => tableRow(r, r.is_hip1692_class_jump ? ["HIP 1692-class"] : []));
}

const ROLE_LABEL: Record<string, string> = {
  dr3_distance_reference: "sentinel · DR3 distance reference",
  two_parameter_dr3: "sentinel · two-parameter DR3",
  dr3_id_legacy_fallback: "sentinel · DR3 id on a legacy distance",
};

/**
 * One table of sentinels and catalog diagnostics. The pre-registered sentinels come first in
 * spec order; position-control misses, shared DR4 ids and core-only / bright-table targets
 * follow by catalog order. A target in several lists is one row with every tag.
 */
export function diagnosticRows(s: GaiaDr4Summary): TableRow[] {
  const tags = new Map<string, string[]>();
  const notes = new Map<string, string[]>();
  const rows = new Map<string, GaiaDr4Row>();
  const add = (row: GaiaDr4Row, tag: string, note?: string) => {
    if (!rows.has(row.target_name)) rows.set(row.target_name, row);
    const t = tags.get(row.target_name) ?? [];
    if (!t.includes(tag)) t.push(tag);
    tags.set(row.target_name, t);
    if (note) notes.set(row.target_name, [...(notes.get(row.target_name) ?? []), note]);
  };
  for (const r of s.sentinels) add(r, ROLE_LABEL[r.role ?? ""] ?? `sentinel · ${r.role}`, r.verdict ? `Verdict: ${r.verdict}.` : undefined);
  const rest: GaiaDr4Row[] = [];
  const later = (r: GaiaDr4Row, tag: string, note?: string) => {
    if (!rows.has(r.target_name)) rest.push(r);
    add(r, tag, note);
  };
  for (const r of s.diagnostics.position_control_misses) later(r, "position-control miss");
  for (const sh of s.diagnostics.shared_dr4_source_ids) {
    for (const r of sh.rows) {
      const others = sh.targets.filter((t) => t !== r.target_name);
      later(r, "shared DR4 source_id", `Shares DR4 source_id ${gaiaId(sh.dr4_source_id)} with ${others.join(", ")}.`);
    }
  }
  for (const r of s.diagnostics.core_or_bright_layer_targets) {
    later(r, r.dr4_basis === "core" ? "core-only layer" : "bright-star table");
  }
  const ordered = [
    ...s.sentinels.map((r) => r.target_name),
    ...rest.sort((a, b) => a.target_index - b.target_index).map((r) => r.target_name),
  ];
  return [...new Set(ordered)].map((name) => tableRow(rows.get(name)!, tags.get(name) ?? [], (notes.get(name) ?? []).join(" ") || null));
}

/** "|V − G| ≤ 2.07 mag for all 584 DR4-distance targets (display line 3 mag; frozen Stage B rule 4 mag)". */
export function magnitudeLine(s: GaiaDr4Summary): string {
  const m = s.magnitude_consistency;
  const all = m.n_within_diagnostic_threshold === m.n_with_dr4_distance && m.n_with_v_and_g === m.n_with_dr4_distance;
  return (
    `|V − G| ≤ ${finite(m.max_abs_v_minus_g_mag) ? m.max_abs_v_minus_g_mag.toFixed(2) : DASH} mag for ` +
    `${all ? "all " : ""}${m.n_within_diagnostic_threshold} of ${m.n_with_dr4_distance} DR4-distance targets ` +
    `(display line ${m.diagnostic_threshold_mag} mag; the frozen Stage B rule is ${m.frozen_stage_b_tolerance_mag} mag)`
  );
}

export interface HealthGaia {
  decision: string;
  mirrors: string;
  tier: string | null;
  sha256: string;
}

/** The Overview's Gaia DR4 line, from /api/health (null until a survey pins the overlay). */
export function healthGaia(h: {
  gaia_dr4_overlay_sha256?: string | null;
  gaia_dr4_decision?: string | null;
  gaia_dr4_mirror_status?: string | null;
  gaia_dr4_overlay_data_tier?: string | null;
} | null | undefined): HealthGaia | null {
  if (!h?.gaia_dr4_overlay_sha256 || !h.gaia_dr4_decision) return null;
  return {
    decision: h.gaia_dr4_decision,
    mirrors: h.gaia_dr4_mirror_status === "dual_mirror_verified" ? "dual-mirror verified" : (h.gaia_dr4_mirror_status ?? "mirror status unknown").replace(/_/g, " "),
    tier: h.gaia_dr4_overlay_data_tier ?? null,
    sha256: h.gaia_dr4_overlay_sha256,
  };
}

/** Narrowing guard for the queue's linked evidence of the Gaia DR4 audit. */
export function isGaiaDr4Evidence(ev: unknown): ev is GaiaDr4LinkedEvidence {
  return typeof ev === "object" && ev !== null && (ev as { kind?: unknown }).kind === "gaia_dr4_astrometric_audit";
}

/** One line for the Action Queue / Contributions card: decision, parity, shifts. */
export function evidenceLine(ev: GaiaDr4LinkedEvidence): string {
  const p = parity(ev.mirror_verification);
  const dr3 = ev.baselines.dr3_parallax;
  const legacy = ev.baselines.legacy_distance;
  return (
    `${ev.decision.outcome} (controls ${ev.decision.controls_passed ? "passed" : "FAILED"}, position control ` +
    `${ev.controls.n_controls_recovered}/${ev.controls.n_controls}) · ${p.label} (${p.mirrors}) · DR3-parallax baseline ` +
    `${dr3.n_major_eirp_shift} major EIRP shift(s) of ${dr3.n_with_dr4_distance} · legacy-distance baseline ` +
    `${legacy.n_major_eirp_shift} of ${legacy.n_with_dr4_distance} (${legacy.n_hip1692_class_jump} HIP 1692-class)`
  );
}
