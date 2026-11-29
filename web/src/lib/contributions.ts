// Pure helpers for the Contributions & Provenance view and the typed Action Queue strip
// (v0.3.0d; docs/V0_3_SPEC.md Sections 5.3 and 8). No I/O, no DOM; unit-tested in
// contributions.test.ts.
//
// Two rules shape everything here:
// - the ledger is CHRONOLOGICAL. Nothing in this module sorts, counts or scores by person:
//   there is no rank, no points and no leaderboard (V0_3_SPEC Section 8, pillar 3);
// - the four status fields of a record are orthogonal (ruling v0.3.0-P1) and are shown as
//   four separate chips, never merged into one verdict.
import type { Adversary, IrDrill, JobContract, LedgerRow } from "../api";
import { hipRevision, decSignAudit } from "./adversary";
import type { ControlCopy } from "./controls";
import { fmtMultiplier } from "./format";
import { farTail, fmtInt, fmtRatePct } from "./largeN";

// ------------------------------------------------------------------ identifiers
/** The $0 offline onboarding mission (docs/V0_3_SPEC.md Section 7, Pilot Mission 1). */
export const ONBOARDING_MISSION_ID = "finite_disk_prior_sensitivity_grid";
/** Pill wording of V0_3_SPEC Section 7 ("~10-15 minutes", run plus replay). */
export const ONBOARDING_PILL = "$0 Offline Onboarding (~10–15 min)";
export const AGENT_DOCS = ["AGENTS.md", "skills/contribute/SKILL.md"] as const;
export const REBUILD_COMMAND = "uv run fermi-desk queue rebuild";
/** The only repository an issue link may point at. */
export const REPOSITORY_URL = "https://github.com/fermidesk/fermi-desk";

// ---------------------------------------------------------------------- lanes
export function laneLabel(lane: string | null | undefined): string | null {
  if (lane === "data") return "Data Lane";
  if (lane === "methods") return "Methods Lane";
  return null;
}

export function laneTitle(lane: string | null | undefined): string {
  if (lane === "data") return "lane = data: execution of an already-frozen mission spec; accepted by owner-dispatched validation and exact-tree import";
  if (lane === "methods") return "lane = methods: changes methods, schemas or what counts as evidence; needs issue sponsorship and human review";
  return "not a registered v0.3 mission";
}

/** "0_compute" -> "Tier-0 compute", "1_archival" -> "Tier-1 archival". */
export function tierLabel(tier: string | null | undefined): string | null {
  if (tier === "0_compute") return "Tier-0 compute";
  if (tier === "1_archival") return "Tier-1 archival";
  return null;
}

// --------------------------------------------------------------------- hashes
const HEX_RE = /^[0-9a-f]{7,64}$/;

/** A lower-case hex digest or commit id, or null for anything else ("unknown", "dirty", ...). */
export function hexOrNull(value: string | null | undefined): string | null {
  return typeof value === "string" && HEX_RE.test(value) ? value : null;
}

/** "2026-11-29T12:59:35Z" -> "2026-11-29 12:59:35 UTC"; anything else is returned unchanged. */
export function fmtUtc(stamp: string | null | undefined): string {
  if (!stamp) return "—";
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?Z$/.exec(stamp);
  return m ? `${m[1]} ${m[2]} UTC` : stamp;
}

// ----------------------------------------------------------------- issue links
/**
 * The link shown for a job's coordination issue: the canonical issue when one is recorded,
 * otherwise the search for its title. Only https links inside the desk's own repository are
 * returned; anything else gives null and the view prints the title as text.
 */
export function issueLink(job: Pick<JobContract, "issue_url" | "issue_search_url" | "issue_title">): { href: string; kind: "issue" | "search" } | null {
  const inRepo = (url: string | null | undefined): url is string => typeof url === "string" && url.startsWith(`${REPOSITORY_URL}/issues`) && !/[\s"'<>]/.test(url);
  if (inRepo(job.issue_url)) return { href: job.issue_url, kind: "issue" };
  if (inRepo(job.issue_search_url)) return { href: job.issue_search_url, kind: "search" };
  return null;
}

// ------------------------------------------------------------ witnessed assignment
export interface WitnessBadge {
  state: "witnessed" | "pending";
  label: string;
  detail: string;
}

/**
 * Badge of a Tier-1 mission's sky draw. `witnessed` is only ever reported by the server
 * after the mission registry re-verified the drand pulse's BLS signature and re-drew the
 * cones from it, so the badge states that check rather than a claim of its own.
 */
export function witnessBadge(job: Pick<JobContract, "assignment_status" | "assignment_id" | "drand_round" | "n_assigned_cones">): WitnessBadge | null {
  if (job.assignment_status === "witnessed") {
    const round = typeof job.drand_round === "number" ? `drand quicknet round ${job.drand_round}` : "drand quicknet round";
    const cones = typeof job.n_assigned_cones === "number" ? `${job.n_assigned_cones} cones re-drawn` : "cones re-drawn";
    return {
      state: "witnessed",
      label: "Witnessed Assignment",
      detail: `${job.assignment_id ? `${job.assignment_id} · ` : ""}${round} · BLS signature verified · ${cones}`,
    };
  }
  if (job.assignment_status === "pending_witness") {
    return { state: "pending", label: "Assignment pending witness", detail: "the cones are drawn by a drand round at least 30 minutes after the frozen spec reached main" };
  }
  return null;
}

// ------------------------------------------------------------------ status chips
export type ChipTone = "neutral" | "settled" | "attention" | "problem";
export type StatusField = "execution_status" | "scientific_outcome" | "evidence_status" | "supersession";

export const STATUS_FIELDS: readonly StatusField[] = ["execution_status", "scientific_outcome", "evidence_status", "supersession"];

export const STATUS_FIELD_LABEL: Record<StatusField, string> = {
  execution_status: "Run",
  scientific_outcome: "Outcome",
  evidence_status: "Checked",
  supersession: "Standing",
};

export const STATUS_FIELD_MEANING: Record<StatusField, string> = {
  execution_status: "did the run finish",
  scientific_outcome: "what the frozen decision rule gave",
  evidence_status: "how far it has been independently checked",
  supersession: "whether a later verifier record replaced or corrected it",
};

const AUDITED_RE = /^archive_audited\((\d+)\/(\d+)\)$/;

/**
 * Tone of one status value. Deliberately outcome-neutral: a qualified null and a qualified
 * failed screen get the same tone (equal attribution, V0_3_SPEC Section 8 pillar 2). Tones
 * never use the data-tier colours (DESIGN.md Section 1).
 */
export function statusTone(field: StatusField, value: string): ChipTone {
  if (field === "execution_status") {
    if (value === "completed") return "settled";
    if (value === "technical_failure") return "problem";
    if (value === "audit_pending") return "attention";
    return "neutral";
  }
  if (field === "scientific_outcome") {
    if (value === "qualified_null" || value === "qualified_failed_screen") return "settled";
    if (value === "positive_candidate") return "attention";
    return "neutral";
  }
  if (field === "evidence_status") {
    if (value === "archive_drift") return "attention";
    if (value === "independent_confirmation" || value === "independently_retrieved") return "settled";
    const m = AUDITED_RE.exec(value);
    if (m) return m[1] === m[2] ? "settled" : "neutral";
    return "neutral";
  }
  if (value === "active") return "settled";
  return value.startsWith("corrected_by:") ? "attention" : "neutral";
}

/** The four chips of one record; `supersession` shows the derived (effective) state. */
export function statusChips(row: Pick<LedgerRow, StatusField | "effective_supersession">): { field: StatusField; label: string; value: string; tone: ChipTone }[] {
  return STATUS_FIELDS.map((field) => {
    const value = field === "supersession" ? row.effective_supersession || row.supersession : row[field];
    return { field, label: STATUS_FIELD_LABEL[field], value, tone: statusTone(field, value) };
  });
}

/** `superseded_by:rec-2` -> { relation: "superseded_by", recordId: "rec-2" }; null when active. */
export function supersededBy(effective: string): { relation: "superseded_by" | "corrected_by"; recordId: string } | null {
  const m = /^(superseded_by|corrected_by):([a-z0-9][a-z0-9_-]{0,95})$/.exec(effective);
  return m ? { relation: m[1] as "superseded_by" | "corrected_by", recordId: m[2]! } : null;
}

export const RELATION_LABEL: Record<string, string> = {
  subject_of: "audited or confirmed by",
  superseded_by: "superseded by",
  corrected_by: "corrected by",
};

// ------------------------------------------------------------------------ ORCID
/**
 * `https://orcid.org/<id>` for a well-formed ORCID iD (16 digits in four groups, ISO 7064
 * mod 11-2 check character), null otherwise. The ledger schema has no ORCID field yet: the
 * view links one only when the board supplies it and it passes this check.
 */
export function orcidUrl(orcid: string | null | undefined): string | null {
  if (typeof orcid !== "string" || !/^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$/.test(orcid)) return null;
  const digits = orcid.replace(/-/g, "");
  let total = 0;
  for (const ch of digits.slice(0, 15)) total = (total + Number(ch)) * 2;
  const check = (12 - (total % 11)) % 11;
  return (check === 10 ? "X" : String(check)) === digits[15] ? `https://orcid.org/${orcid}` : null;
}

// ---------------------------------------------------------------- ledger filter
export type LedgerFilter = "all" | "active" | "qualified" | "unsettled" | "verifier";
export const LEDGER_FILTERS: readonly LedgerFilter[] = ["all", "active", "qualified", "unsettled", "verifier"];

/** The exact field test behind each option, shown beneath its plain-English label. */
export const LEDGER_FILTER_ENUM: Record<LedgerFilter, string> = {
  all: "every ledger/<record_id>.json",
  active: "supersession = active",
  qualified: "scientific_outcome = qualified_*",
  unsettled: "inconclusive · underpowered · not_applicable",
  verifier: "author_role = verifier",
};

export const LEDGER_FILTER_CONTROL: ControlCopy<LedgerFilter> = {
  label: "Which records to show",
  options: {
    all: "Every record",
    active: "Still standing",
    qualified: "Qualified results",
    unsettled: "Did not settle the question",
    verifier: "Verifier audits",
  },
  help: {
    title: "Four independent status fields, one timeline",
    tradeoff:
      "A filter only hides rows: the order stays oldest to newest and nothing is scored or ranked. Every record carries four separate fields. " +
      "Run (execution_status): did the run finish. Outcome (scientific_outcome): what the mission's frozen decision rule gave. " +
      "Checked (evidence_status): how far the result has been independently checked. Standing (supersession): whether a later verifier record replaced or corrected it.",
    invariant:
      "Ruling v0.3.0-P1 (docs/V0_3_SPEC.md Section 5.3): the four fields are never collapsed into one label. A ledger file is never edited; a superseded state is derived from the later record that names it. " +
      "A qualified null and a qualified failed screen earn equal attribution, and there are no points and no ranked leaderboard (Section 8).",
    cli: [REBUILD_COMMAND, "GET /api/board"],
  },
};

const QUALIFIED = new Set(["qualified_null", "qualified_failed_screen"]);
const UNSETTLED = new Set(["inconclusive", "underpowered", "not_applicable"]);

export function matchesFilter(row: Pick<LedgerRow, "scientific_outcome" | "effective_supersession" | "author_role">, filter: LedgerFilter): boolean {
  switch (filter) {
    case "all":
      return true;
    case "active":
      return row.effective_supersession === "active";
    case "qualified":
      return QUALIFIED.has(row.scientific_outcome);
    case "unsettled":
      return UNSETTLED.has(row.scientific_outcome);
    case "verifier":
      return row.author_role === "verifier";
  }
}

/** Rows that pass the filter, in the order given (the board's order: oldest first). Never re-sorted. */
export function filterLedger<T extends Pick<LedgerRow, "scientific_outcome" | "effective_supersession" | "author_role">>(rows: readonly T[], filter: LedgerFilter): T[] {
  return rows.filter((row) => matchesFilter(row, filter));
}

const FILTER_SENTENCE: Record<LedgerFilter, string> = {
  all: "every record in the ledger",
  active: "records no later verifier record has superseded or corrected",
  qualified: "qualified nulls and qualified failed screens (equal attribution; both needed passing controls)",
  unsettled: "runs that were inconclusive, underpowered or not applicable (kept on the record; they close no question)",
  verifier: "audit, confirmation and correction records admitted by a maintainer",
};

export function ledgerCaption(filter: LedgerFilter, shown: number, total: number): string {
  const n = `${shown} of ${total} record${total === 1 ? "" : "s"}`;
  return `Showing ${n}: ${FILTER_SENTENCE[filter]}. Oldest first; a filter hides rows and never reorders or scores them.`;
}

// ------------------------------------------------- five-pillar attribution contract
export interface Pillar {
  id: string;
  title: string;
  body: string;
}

/** docs/V0_3_SPEC.md Section 8, in its own order. */
export const ATTRIBUTION_PILLARS: readonly Pillar[] = [
  {
    id: "citable_credit",
    title: "Citable scholarly credit",
    body: "Merged contributors are attributed with standard CRediT roles and an optional ORCID. A versioned Zenodo DOI is archived with each milestone release; none is minted before a release exists.",
  },
  {
    id: "outcome_neutral",
    title: "Outcome-neutral attribution",
    body: "A qualified null and a qualified failed screen earn full, equal attribution. Expected information gain orders the queue only; it is never paid out as points.",
  },
  {
    id: "chronological_ledger",
    title: "Chronological ledger, no ranked leaderboard",
    body: "This page lists records in time order with the human operator as accountable author, beside opt-in harness and model telemetry. Nobody is ranked.",
  },
  {
    id: "hall_of_findings",
    title: "Adversary Hall of Findings",
    body: "Exposing a real upstream catalog erratum, a geometric flaw or a validator soundness bug is credited prominently, once it ships with a minimal offline regression test.",
  },
  {
    id: "zero_cost_on_ramp",
    title: "$0 on-ramp, visible deltas",
    body: "Pilot Mission 1 costs nothing and runs offline. Every merged Tier-1 or Methods contribution carries a concrete note of what changed on the desk.",
  },
];

// ------------------------------------------------------------- Hall of Findings
export const HALL_ENTRY_RULE =
  "To enter the Hall of Findings a contribution must ship a minimal offline regression test (it runs under the socket-blocked `uv run pytest`) that proves one of three things: " +
  "an upstream catalog erratum, a geometric flaw in a forward model, or a soundness bug in `fermi-desk validate` itself. No test, no entry. " +
  "It is a Methods-Lane change: issue sponsorship first, then human methods review.";

export interface HallEntry {
  id: string;
  kind: "Upstream catalog erratum" | "Out-of-sample screen failure" | "Distribution finding";
  title: string;
  /** The number the desk computes for this finding; null while loading or when unavailable. */
  headline: string | null;
  detail: string | null;
  /** Data tier of the evidence (null when the payload does not state one). */
  tier: string | null;
  /** Evidence file as the API reports it, with its SHA-256 when given. */
  sourcePath: string | null;
  sourceSha256: string | null;
  /** The offline regression test module that keeps the finding honest. */
  regressionTest: string;
  /** Command that reproduces the number. */
  repro: string | null;
}

const str = (v: unknown): string | null => (typeof v === "string" && v.length > 0 ? v : null);
const pct = (rate: number, digits = 1) => `${(100 * rate).toFixed(digits)}%`;

/**
 * The four findings already promoted on the desk, each with the number the engine reports
 * for it right now (`GET /api/adversary`, `GET /api/infrared/drilldown`). Nothing is filled
 * in from memory: a missing payload leaves `headline` null and the view shows a dash.
 */
export function hallOfFindings(adv: Adversary | null | undefined, ir: IrDrill | null | undefined): HallEntry[] {
  const findings = adv?.results.findings ?? [];
  const hipFinding = findings.find((f) => f.check === "hip1692_distance_revision");
  const hip = hipFinding ? hipRevision(hipFinding) : null;
  const decFinding = findings.find((f) => f.check === "catalog_dec_sign_audit");
  const dec = decFinding ? decSignAudit(decFinding) : null;
  const gate = ir?.results.real_fits_gate2 ?? null;
  const image = gate?.screens.image ?? null;
  const campaign = ir?.results.large_n_control_campaign ?? null;
  const tail = campaign ? farTail(campaign) : null;

  return [
    {
      id: "hip1692_parallax_revision",
      kind: "Upstream catalog erratum",
      title: "HIP 1692 parallax revision",
      headline: hip ? `${fmtMultiplier(hip.factor)} higher minimum detectable EIRP` : null,
      detail: hip ? `The legacy table places the star at ${hip.legacyPc.toFixed(0)} pc; the canonical catalog distance is ${hip.canonicalPc.toFixed(0)} pc, and the EIRP floor scales with distance squared.` : null,
      tier: null,
      sourcePath: str(hipFinding?.details["claim_path"]),
      sourceSha256: str(hipFinding?.details["claim_sha256"]),
      regressionTest: "tests/test_adversary.py",
      repro: hipFinding?.repro_command ?? null,
    },
    {
      id: "isaacson_2017_dec_sign_flip",
      kind: "Upstream catalog erratum",
      title: "Isaacson 2017 declination sign-flip erratum",
      headline: dec ? `${fmtInt(dec.n_affected_targets)} of ${fmtInt(dec.n_catalog_targets)} targets catalogued with the wrong declination sign` : null,
      detail: dec ? "Handled as a SHA-256-pinned correction overlay; the locked catalog itself is never edited." : null,
      tier: null,
      sourcePath: dec?.claim_path ?? null,
      sourceSha256: dec?.claim_sha256 ?? null,
      regressionTest: "tests/test_adversary.py",
      repro: decFinding?.repro_command ?? null,
    },
    {
      id: "gate2_atlas_delta_chi2",
      kind: "Out-of-sample screen failure",
      title: "Gate #2 Atlas Δχ² screen fails out of sample",
      headline:
        gate && image
          ? `${image.null_false_alarm.k}/${image.null_false_alarm.n} = ${pct(image.null_false_alarm.rate)} withheld null false alarms against a ${pct(gate.frozen_screens.target_false_alarm, 0)} target`
          : null,
      detail: gate
        ? `The image-level Δχ² threshold was frozen on ${gate.n_calibration} calibration stars before the ${gate.n_withheld} withheld cutouts were scored; the failure is kept as a negative result, not tuned away.`
        : null,
      tier: gate?.data_tier ?? null,
      sourcePath: gate?.path ?? null,
      sourceSha256: gate?.file_sha256 ?? null,
      regressionTest: "tests/test_gate2_artifact.py",
      repro: "uv run fermi-desk ir-drilldown --seed 42",
    },
    {
      id: "large_n_non_rayleigh_tail",
      kind: "Distribution finding",
      title: "Large-N WISE W3 non-Rayleigh tail",
      headline: tail ? `${fmtRatePct(tail.rate5Locked, 2)} > 5σ (${fmtInt(tail.n5Locked)} of ${fmtInt(tail.nStars)} withheld controls at the locked floor)` : null,
      detail: tail
        ? `${fmtInt(tail.n5Fresh)} still lie beyond 5σ at the re-fitted diagnostic floor, so no single registration floor absorbs the tail.`
        : null,
      tier: campaign?.data_tier ?? null,
      sourcePath: campaign?.path ?? null,
      sourceSha256: campaign?.file_sha256 ?? null,
      regressionTest: "tests/test_wise_large_n_artifact.py",
      repro: "uv run fermi-desk ir-drilldown --seed 42",
    },
  ];
}
