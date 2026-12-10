import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Board, BoardMission, LedgerRow } from "../api";
import { hallOfFindings } from "../lib/contributions";
import { BoardUnavailable, ContributionsBoard, HallOfFindings, LedgerList } from "./ContributionsView";

const SPEC_M1 = "cf3766958b4160dd2f69696c860e2980db98c00e6c84a2f0250960edffd625d4";
const SPEC_M2 = "c3fad9d76514cd9fc36d8ebfd4dd8491771560ff1837c5540e1936832d892abd";
const COMMIT = "969ae48e0a2f3f4b5c6d7e8f9a0b1c2d3e4f5a6b";
const noop = () => undefined;

const mission = (over: Partial<BoardMission>): BoardMission => ({
  job_id: "finite_disk_prior_sensitivity_grid",
  title: "Finite-disk prior-sensitivity grid of the verified headline",
  question: "q",
  tier: "0_compute",
  hypothesis_id: "a",
  competing_hypothesis_id: "b",
  spec_path: "data/missions/finite_disk_prior_sensitivity_grid/spec.json",
  assignment_path: null,
  assigned_cones: [],
  n_candidate_cones: 0,
  max_cones: null,
  status: "open",
  n_records: 0,
  n_active_records: 0,
  lane: "data",
  mission_registered: true,
  spec_sha256: SPEC_M1,
  ...over,
});

const board = (ledger: LedgerRow[], over: Partial<Board> = {}): Board => ({
  schema: "fermi-desk/v0.3/p1/board/1",
  as_of_commit: COMMIT,
  generated_at_utc: "2026-11-29T15:04:05Z",
  source: "prebuilt",
  queue_consistent: true,
  missions: [
    mission({}),
    mission({ job_id: "wise_low_latitude_crowding_boundary", tier: "1_archival", spec_sha256: SPEC_M2, title: "W3 centroid false-alarm control at low Galactic latitude" }),
  ],
  jobs: [],
  ledger,
  counts: {
    missions: 2,
    missions_completed: 0,
    jobs: 8,
    jobs_completed: 2,
    ledger_records: ledger.length,
    ledger_records_active: ledger.filter((r) => r.effective_supersession === "active").length,
  },
  ...over,
});

const record = (over: Partial<LedgerRow>): LedgerRow => ({
  record_id: "rec-a",
  path: "ledger/rec-a.json",
  sha256: "1".repeat(64),
  job_id: "finite_disk_prior_sensitivity_grid",
  attempt_id: "ada-0a1b2c3d",
  operator: "ada-l",
  author_role: "contributor",
  created_at_utc: "2026-12-03T10:00:00Z",
  code_git_sha: COMMIT,
  execution_status: "completed",
  scientific_outcome: "qualified_null",
  evidence_status: "offline_replayed",
  supersession: "active",
  effective_supersession: "active",
  subject_record_id: null,
  supersedes_record_id: null,
  supersedes_as: null,
  qualified_null_controls_passed: true,
  closes_job: true,
  closes_job_effective: true,
  closing_refusal: null,
  harness_telemetry: null,
  artifact_paths: ["artifacts/finite_disk_prior_sensitivity_grid/ada-0a1b2c3d/manifest.json", "ledger/rec-a.json"],
  tier: "0_compute",
  credit_roles: ["Investigation"],
  output_sha256: "2".repeat(64),
  referenced_by: [],
  ...over,
});

// Three records, oldest first as the board serves them. "ada-l" has two; nobody is ranked.
const POPULATED: LedgerRow[] = [
  record({
    record_id: "m2-ada-1",
    path: "ledger/m2-ada-1.json",
    job_id: "wise_low_latitude_crowding_boundary",
    attempt_id: "ada-m2-1",
    created_at_utc: "2026-12-04T09:00:00Z",
    scientific_outcome: "qualified_failed_screen",
    evidence_status: "archive_audited(0/6)",
    effective_supersession: "corrected_by:m2-ver-1",
    closes_job: false,
    closes_job_effective: false,
    tier: "1_archival",
    credit_roles: ["Investigation", "Data Curation"],
    output_sha256: "3".repeat(64),
    harness_telemetry: { harness: "claude-code", model: "claude-fable-5-2", model_family: "claude" },
    referenced_by: [{ record_id: "m2-ver-1", relation: "corrected_by" }],
    orcid: "0000-0002-1825-0097",
  }),
  record({
    record_id: "m1-bo-1",
    path: "ledger/m1-bo-1.json",
    operator: "bo-k",
    attempt_id: "bo-9f8e7d6c",
    created_at_utc: "2026-12-05T09:00:00Z",
    scientific_outcome: "underpowered",
    qualified_null_controls_passed: false,
    closes_job: true,
    closes_job_effective: false,
    closing_refusal: "the record was made against another spec or assignment than the one registered",
    output_sha256: null,
    credit_roles: ["Investigation"],
    orcid: "0000-0002-1825-0098", // wrong check digit: must not be linked
  }),
  record({
    record_id: "m2-ver-1",
    path: "ledger/m2-ver-1.json",
    job_id: "wise_low_latitude_crowding_boundary",
    operator: "maintainer-v",
    author_role: "verifier",
    attempt_id: "ver-m2-1",
    created_at_utc: "2026-12-06T09:00:00Z",
    execution_status: "audit_pending",
    scientific_outcome: "not_applicable",
    evidence_status: "archive_drift",
    subject_record_id: "m2-ada-1",
    supersedes_record_id: "m2-ada-1",
    supersedes_as: "corrected_by",
    closes_job: false,
    closes_job_effective: false,
    tier: "1_archival",
    credit_roles: ["Validation"],
    output_sha256: null,
  }),
];

const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

/** No ranked-leaderboard structure: no rank / score / points element, ordinal or per-person total. */
function expectNoLeaderboard(html: string) {
  expect(html).not.toMatch(/class="[^"]*\b(rank|leader|leaderboard|score|points|podium|medal|top-)[^"]*"/i);
  expect(html).not.toMatch(/<ol[\s>]/); // no numbered list
  expect(html).not.toMatch(/<table[\s>]/); // no sortable standings table
  const t = text(html);
  expect(t).not.toMatch(/#\s?\d+\b/); // no "#1"
  expect(t).not.toMatch(/\b\d+(st|nd|rd|th)\b/i); // no "1st"
  expect(t).not.toMatch(/\b\d+\s*(pts|points)\b/i); // no point totals
  expect(t).not.toMatch(/\btop\s+\d+\b|\btop contributors?\b|\bmost (records|contributions)\b/i);
  expect(t).not.toMatch(/\b\d+\s+(contributions|records)\s+by\b/i); // no per-operator tally
  // Wherever the word appears it is a denial ("no ranked leaderboard", "never ranked").
  for (const m of t.matchAll(/\b(leaderboard|ranked|ranking)\b/gi)) {
    const before = t.slice(Math.max(0, m.index - 40), m.index);
    expect(before, `"${before}${m[0]}"`).toMatch(/\b(no|never|nobody is|zero)\b/i);
  }
}

describe("Contributions & Provenance: launch empty state (0 ledger records)", () => {
  const html = renderToStaticMarkup(<ContributionsBoard board={board([])} openJob={noop} />);
  const t = text(html);

  it("shows the board provenance header", () => {
    expect(html).toContain('data-board-source="prebuilt"');
    expect(t).toContain("969ae48e0a2f"); // as_of_commit, truncated monospace
    expect(html).toContain(`title="${COMMIT}"`); // full value on hover / copy
    expect(t).toContain("2026-11-29 15:04:05 UTC");
    expect(html).toContain('data-stat="active-records">0<span');
    expect(t).toContain("Active ledger records 0 of 0 recorded");
    expect(html).toContain('data-stat="missions-closed">0<span');
    expect(t).toContain("Missions closed by the ledger 0 of 2 registered");
  });

  it("explains the five-pillar attribution contract instead of a blank table", () => {
    expect(html).toContain('data-state="launch-empty"');
    expect(html.match(/data-pillar="/g)).toHaveLength(5);
    for (const needle of [
      "no contribution has been merged yet",
      "CRediT roles",
      "ORCID",
      "Zenodo DOI",
      "qualified null and a qualified failed screen earn full, equal attribution",
      "no ranked leaderboard",
      "minimal offline regression test",
    ]) {
      expect(t).toContain(needle);
    }
    expect(html).not.toContain('data-ledger="chronological"');
    expect(html).not.toMatch(/<table/);
  });

  it("offers a direct jump to Pilot Mission 1 ($0 offline onboarding)", () => {
    expect(t).toContain("$0 Offline Onboarding (~10–15 min)");
    expect(t).toContain("Open Pilot Mission 1 in the Action Queue");
    expect(t).toContain("finite_disk_prior_sensitivity_grid");
    expect(t).toContain("AGENTS.md");
    expect(t).toContain("skills/contribute/SKILL.md");
    expect(html).toContain('data-lane="data"');
    expect(html).toContain(`title="${SPEC_M1}"`);
  });

  it("holds no leaderboard", () => expectNoLeaderboard(html));

  it("flags a board that was not built from a clean commit, without inventing one", () => {
    const dirty = renderToStaticMarkup(<ContributionsBoard board={board([], { as_of_commit: "unknown", source: "live", queue_consistent: null })} openJob={noop} />);
    expect(text(dirty)).toContain("not a clean commit id");
    expect(text(dirty)).toContain("assembled live from the tree");
    expect(dirty).toContain('data-board-source="live"');
  });
});

describe("Contributions & Provenance: populated chronological ledger", () => {
  const html = renderToStaticMarkup(<ContributionsBoard board={board(POPULATED)} openJob={noop} />);
  const t = text(html);
  const cardOf = (id: string) => html.slice(html.indexOf(`data-record="${id}"`), html.indexOf("</details>", html.indexOf(`data-record="${id}"`)));

  it("lists the records oldest first, exactly in board order", () => {
    const order = [...html.matchAll(/data-record="([^"]+)"/g)].map((m) => m[1]);
    expect(order).toEqual(["m2-ada-1", "m1-bo-1", "m2-ver-1"]);
    expect(html).toContain('data-ledger="chronological"');
    expect(html).not.toContain('data-state="launch-empty"');
    expect(t).toContain("Showing 3 of 3 records");
  });

  it("names the human operator as accountable author with the record's role", () => {
    const ada = text(cardOf("m2-ada-1"));
    expect(ada).toContain("ada-l accountable author (human operator)");
    expect(cardOf("m2-ada-1")).toContain('class="role-badge role-contributor"');
    expect(cardOf("m2-ver-1")).toContain('class="role-badge role-verifier"');
    expect(text(cardOf("m2-ver-1"))).toContain("maintainer-v accountable author");
  });

  it("shows the four orthogonal status fields as four separate chips on every record", () => {
    for (const id of ["m2-ada-1", "m1-bo-1", "m2-ver-1"]) {
      const card = cardOf(id);
      expect(card.match(/class="chip chip-/g), id).toHaveLength(4);
      for (const label of ["Run", "Outcome", "Checked", "Standing"]) expect(card, id).toContain(`<span class="chip-key">${label}</span>`);
    }
    const ada = cardOf("m2-ada-1");
    expect(ada).toContain('<span class="chip-val">completed</span>');
    expect(ada).toContain('<span class="chip-val">qualified_failed_screen</span>');
    expect(ada).toContain('<span class="chip-val">archive_audited(0/6)</span>');
    expect(ada).toContain('<span class="chip-val">corrected_by:m2-ver-1</span>'); // derived, not the stored "active"
    const ver = cardOf("m2-ver-1");
    expect(ver).toContain('<span class="chip-val">audit_pending</span>');
    expect(ver).toContain('<span class="chip-val">archive_drift</span>');
    for (const field of ["execution_status", "scientific_outcome", "evidence_status", "supersession"]) expect(ada).toContain(`title="${field}: `);
  });

  it("shows CRediT role badges as derived, and links only a well-formed ORCID", () => {
    const ada = cardOf("m2-ada-1");
    expect(text(ada)).toContain("CRediT · Investigation");
    expect(text(ada)).toContain("CRediT · Data Curation");
    expect(ada.match(/class="credit-badge"/g)).toHaveLength(2);
    expect(text(ada)).toContain("not self-declared");
    expect(ada).toContain('href="https://orcid.org/0000-0002-1825-0097"');
    expect(text(cardOf("m2-ver-1"))).toContain("CRediT · Validation");
    expect(cardOf("m1-bo-1")).not.toContain("orcid.org");
    expect(html).not.toContain("0000-0002-1825-0098");
  });

  it("shows code_git_sha and output_sha256 in monospace with the full value for copying", () => {
    const ada = cardOf("m2-ada-1");
    expect(ada).toContain(`<code class="hash" title="${COMMIT}">969ae48e0a2f</code>`);
    expect(ada).toContain(`<code class="hash" title="${"3".repeat(64)}">333333333333</code>`);
    expect(ada).toContain("copy output_sha256");
    expect(text(cardOf("m1-bo-1"))).toContain("no result payload digest on this record");
  });

  it("shows opt-in harness / model telemetry as self-reported, and says when there is none", () => {
    const ada = cardOf("m2-ada-1");
    expect(ada).toContain('data-telemetry="reported"');
    expect(ada).toContain("<code>claude-code</code>");
    expect(ada).toContain("<code>claude-fable-5-2</code>");
    expect(text(ada)).toContain("never proof of independent replication");
    expect(cardOf("m1-bo-1")).toContain('data-telemetry="none"');
    expect(text(cardOf("m1-bo-1"))).toContain("it is opt-in");
  });

  it("links supersession and audit references between records", () => {
    const ada = cardOf("m2-ada-1");
    expect(text(ada)).toContain("corrected by m2-ver-1");
    expect(ada).toContain('href="#rec-m2-ver-1"');
    expect(ada.match(/href="#rec-m2-ver-1"/g)).toHaveLength(1); // the derived state is not listed twice
    const ver = text(cardOf("m2-ver-1"));
    expect(ver).toContain("about record m2-ada-1");
    expect(ver).toContain("corrects m2-ada-1");
    expect(html).toContain('id="rec-m2-ada-1"');
  });

  it("states a closing claim that is not honoured, with the reason", () => {
    const bo = text(cardOf("m1-bo-1"));
    expect(bo).toContain("Declares closes_job but does not close the mission");
    expect(bo).toContain("another spec or assignment");
    expect(bo).toContain("controls not passed");
    expect(cardOf("m1-bo-1")).not.toContain("rec-closes");
  });

  it("counts active records in the header and holds no leaderboard", () => {
    expect(t).toContain("Active ledger records 2 of 3 recorded");
    expectNoLeaderboard(html);
    // The operator with two records is listed twice in time order, never tallied.
    expect(t).not.toMatch(/ada-l\s*[·:(]?\s*2\b/);
  });

  it("filters without reordering, and says so in the caption", () => {
    const only = renderToStaticMarkup(<LedgerList rows={POPULATED} initialFilter="verifier" />);
    expect([...only.matchAll(/data-record="([^"]+)"/g)].map((m) => m[1])).toEqual(["m2-ver-1"]);
    expect(text(only)).toContain("Showing 1 of 3 records: audit, confirmation and correction records");
    expect(only).toContain('aria-checked="true" class="on"><span class="seg-plain">Verifier audits</span><span class="seg-enum">author_role = verifier</span>');
    expect(only).toContain('aria-label="Explain: Which records to show"'); // the `?` popover trigger
    const none = renderToStaticMarkup(<LedgerList rows={POPULATED.slice(1, 2)} initialFilter="qualified" />);
    expect(none).toContain('data-state="filter-empty"');
  });
});

describe("Contributions & Provenance: board not prebuilt and Hall of Findings", () => {
  it("names `fermi-desk queue rebuild` when a read-only server has no board", () => {
    const html = renderToStaticMarkup(<BoardUnavailable message="board.json does not exist and a read-only server never builds it" />);
    expect(html).toContain("<code>uv run fermi-desk queue rebuild</code>");
    expect(text(html)).toContain("not built on this server yet");
    expect(text(html)).toContain("Server said: board.json does not exist");
  });

  it("lists the four promoted findings with dashes until the engine has answered, plus the entry rule", () => {
    const html = renderToStaticMarkup(<HallOfFindings entries={hallOfFindings(null, null)} />);
    const t = text(html);
    expect(html.match(/data-finding="/g)).toHaveLength(4);
    for (const title of ["HIP 1692 parallax revision", "Isaacson 2017 declination sign-flip erratum", "Gate #2 Atlas Δχ² screen fails out of sample", "Large-N WISE W3 non-Rayleigh tail"]) {
      expect(t).toContain(title);
    }
    expect(html.match(/class="hall-headline num">—</g)).toHaveLength(4);
    expect(t).not.toMatch(/1,176|6\.5%|1\.20%/); // no remembered numbers
    expect(html).toContain('data-note="entry-rule"');
    expect(t).toContain("minimal offline regression test");
    expect(t).toContain("upstream catalog erratum");
    expect(t).toContain("geometric flaw");
    expect(t).toContain("soundness bug");
    expect(t).toContain("tests/test_gate2_artifact.py");
  });

  it("says computing while the payloads load", () => {
    const html = renderToStaticMarkup(<HallOfFindings entries={hallOfFindings(null, null)} loading />);
    expect(html.match(/class="hall-headline num">computing…</g)).toHaveLength(4);
  });
});

// ------------------------------------------------------------------ v0.3.0e
describe("a Methods-Lane audit completed by its pinned artifact", () => {
  const SHA = "51ff0873e48292e29c87c29f48897a80b7df891302828a2c5c295549fb035fa1";
  const mv = {
    status: "dual_mirror_verified" as const,
    primary_mirror: "aip_gaia_tap",
    verifier_mirror: "esa_gaia_tap",
    identical: true,
    n_targets_compared: 692,
    n_identity_differences: 0,
    n_astrometry_differences: 0,
    n_batch_count_differences: 0,
  };
  const split = (n: number, d: number, m: number, h: number) => ({ n_targets: n, n_with_dr4_distance: d, n_major_eirp_shift: m, n_hip1692_class_jump: h });
  const gaia = mission({
    job_id: "gaia_dr4_bl692_astrometric_audit",
    tier: "1_archival",
    lane: "methods",
    title: "Gaia DR4 astrometric audit of the 692 Breakthrough Listen primaries",
    status: "completed",
    completed_by: "pinned_artifact",
    closed_by_record_id: null,
    artifact_completion: {
      completed_by: "pinned_artifact",
      output_path: "data/catalogs/bl_692_gaia_dr4_overlay.json",
      output_sha256: SHA,
      code_git_sha: "71ac39c5feb5c1bf117e0010a2c59f8ed7a5d03e",
      completed_at: "2026-12-09T14:45:27Z",
    },
    artifact_evidence: {
      kind: "gaia_dr4_astrometric_audit",
      linked_archival_job: "gaia_dr4_bl692_astrometric_audit",
      artifact_path: "data/catalogs/bl_692_gaia_dr4_overlay.json",
      artifact_sha256: SHA,
      artifact_content_sha256: "3a3d7ba0e8b7d73de739133cb2c7ceb96a3164be5c74446b9f9bfe14c27a0977",
      artifact_data_tier: "reproduced_archive",
      artifact_code_git_sha: "71ac39c5feb5c1bf117e0010a2c59f8ed7a5d03e",
      assembled_at_utc: "2026-12-09T14:45:27Z",
      query_window_utc: ["2026-12-03T01:59:22Z", "2026-12-03T19:22:09Z"],
      decision: {
        outcome: "qualified_null",
        n_established_identities: 618,
        min_established_identities: 554,
        n_evaluable_dr3_baseline: 475,
        min_evaluable_dr3_baseline: 414,
        n_major_eirp_shift_dr3_baseline: 0,
        controls_passed: true,
      },
      controls: { n_controls: 479, n_controls_recovered: 478, recovery_rate: 478 / 479, min_controls: 400, min_recovery_rate: 0.9, controls_passed: true },
      mirror_verification: mv,
      counts: {},
      baselines: { dr3_parallax: split(517, 475, 0, 0), legacy_distance: split(175, 109, 3, 1) },
      major_eirp_shifts: [],
      registered_expected_eig_bits: 0,
      statement: "s",
      tier_note: "t",
      commands: { report: "uv run fermi-desk gaia-dr4-audit", validate: "uv run fermi-desk validate" },
    },
  });
  const b = board([], {
    missions: [mission({}), gaia],
    counts: { missions: 2, missions_completed: 1, missions_closed_by_ledger: 0, missions_completed_by_artifact: 1, jobs: 9, jobs_completed: 3, ledger_records: 0, ledger_records_active: 0 },
  });
  const html = renderToStaticMarkup(<ContributionsBoard board={b} openJob={noop} />);

  it("keeps 'closed by the ledger' exact and lists the artifact completion separately", () => {
    expect(html).toContain('data-stat="missions-closed">0<span');
    expect(html).toContain('data-stat="missions-by-artifact"');
    expect(html).toContain("+1 completed by a pinned Methods-Lane artifact");
    expect(html).toContain('data-mission="gaia_dr4_bl692_astrometric_audit"');
    expect(html).toContain("data/catalogs/bl_692_gaia_dr4_overlay.json");
    expect(html).toContain("✓ dual-mirror verified");
    expect(html).toContain("qualified_null (controls passed, position control 478/479)");
    expect(html).toContain("legacy-distance baseline 3 of 109 (1 HIP 1692-class)");
    // The ledger stays empty: the launch state is still shown, and nothing is ranked.
    expect(html).toContain('data-state="launch-empty"');
  });

  it("renders nothing extra for an older board without completed_by", () => {
    const old = renderToStaticMarkup(<ContributionsBoard board={board([])} openJob={noop} />);
    expect(old).not.toContain("artifact-mission");
    expect(old).not.toContain("missions-by-artifact");
  });
});
