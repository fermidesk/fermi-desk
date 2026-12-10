// Contributions & Provenance (v0.3.0d; docs/V0_3_SPEC.md Section 8, pillars 3 and 4).
//
// A CHRONOLOGICAL ledger of merged contributions, served by GET /api/board, plus the
// Adversary Hall of Findings. By contract there is no ranking here: no points, no
// leaderboard, no per-person totals and no ordering other than time.
//
// `ContributionsView` only fetches. Everything below it is presentational and takes its
// data as props, so the empty launch state and a populated ledger are both unit-tested by
// rendering them to static markup (ContributionsView.test.tsx).
import { useState } from "react";
import { fetchBoard, get, type Adversary, type Board, type BoardMission, type IrDrill, type LedgerRow } from "../api";
import { HashCopy, LaneBadge, StatusChip } from "../components/contract";
import { Command, Control, Disclosure, ErrorBox, Hash, Loading, Panel, TierBadge, useApi } from "../components/ui";
import {
  AGENT_DOCS,
  ATTRIBUTION_PILLARS,
  HALL_ENTRY_RULE,
  LEDGER_FILTERS,
  LEDGER_FILTER_CONTROL,
  LEDGER_FILTER_ENUM,
  ONBOARDING_MISSION_ID,
  ONBOARDING_PILL,
  REBUILD_COMMAND,
  RELATION_LABEL,
  STATUS_FIELD_MEANING,
  filterLedger,
  fmtUtc,
  hallOfFindings,
  hexOrNull,
  ledgerCaption,
  orcidUrl,
  statusChips,
  supersededBy,
  tierLabel,
  type HallEntry,
  type LedgerFilter,
} from "../lib/contributions";
import { evidenceLine, parity } from "../lib/gaiaDr4";

// The Hall's numbers come from the same seed-42 payloads the other tabs use (and that a
// read-only host answers from its start-up caches).
const HALL_SEED = 42;

export function ContributionsView({ openJob }: { openJob: (jobId: string) => void }) {
  const board = useApi(fetchBoard, []);
  const adv = useApi(() => get<Adversary>(`/api/adversary?seed=${HALL_SEED}`), []);
  const ir = useApi(() => get<IrDrill>(`/api/infrared/drilldown?seed=${HALL_SEED}`), []);
  return (
    <div className="view contributions">
      <p className="eyebrow">Contributions &amp; provenance · chronological ledger · no ranking, no points</p>
      {board.error ? <ErrorBox error={board.error} /> : null}
      {board.data ? (
        board.data.kind === "not_prebuilt" ? (
          <BoardUnavailable message={board.data.message} />
        ) : (
          <ContributionsBoard board={board.data.board} openJob={openJob} />
        )
      ) : board.error ? null : (
        <Loading what="contributions board" />
      )}
      <HallOfFindings
        entries={hallOfFindings(adv.data, ir.data)}
        loading={(adv.loading && !adv.data) || (ir.loading && !ir.data)}
        errors={[adv.error, ir.error].filter((e) => e !== null && e !== undefined)}
      />
    </div>
  );
}

/** HTTP 503 `board_not_prebuilt`: an expected state of a read-only host, with its fix. */
export function BoardUnavailable({ message }: { message: string }) {
  return (
    <Panel title="The contributions board is not built on this server yet" className="board-missing">
      <p>
        This server is read-only and never writes <code>runs/board.json</code>. Build it once where <code>runs/</code> is writable (the image build or a local shell),
        then serve it read-only:
      </p>
      <Command text={REBUILD_COMMAND} />
      <p className="small muted" data-note="server-message">
        Server said: {message}
      </p>
    </Panel>
  );
}

/** Provenance header plus the ledger (or its launch empty state). */
export function ContributionsBoard({ board, openJob, initialFilter = "all" }: { board: Board; openJob: (jobId: string) => void; initialFilter?: LedgerFilter }) {
  return (
    <>
      <BoardProvenance board={board} />
      <ArtifactCompletions missions={board.missions} />
      {board.ledger.length === 0 ? (
        <LaunchEmptyState mission={board.missions.find((m) => m.job_id === ONBOARDING_MISSION_ID) ?? null} openJob={openJob} />
      ) : (
        <LedgerList rows={board.ledger} initialFilter={initialFilter} />
      )}
    </>
  );
}

export function BoardProvenance({ board }: { board: Board }) {
  const c = board.counts;
  // v0.3.0e: a fixed-catalog Methods-Lane audit is completed by its pinned artifact, never by
  // the ledger; it is listed below, not under "closed by the ledger". An older board has no
  // completed_by and only ledger closings.
  const closed = board.missions.filter((m) => m.status === "completed" && (m.completed_by ?? "ledger_record") === "ledger_record");
  const byLedger = c.missions_closed_by_ledger ?? c.missions_completed;
  const cleanCommit = hexOrNull(board.as_of_commit) !== null;
  return (
    <section className="board-prov" aria-label="board provenance" data-board-source={board.source}>
      <div className="board-stat">
        <p className="eyebrow">Board as of commit</p>
        <p className={cleanCommit ? "" : "warn"}>
          <HashCopy label="as_of_commit" sha={board.as_of_commit} />
        </p>
        <p className="small muted">{cleanCommit ? "the accepted tree this board was built from" : "not a clean commit id: built from a tree with local changes or without git"}</p>
      </div>
      <div className="board-stat">
        <p className="eyebrow">Generated</p>
        <p className="num" data-stat="generated-at">
          {fmtUtc(board.generated_at_utc)}
        </p>
        <p className="small muted">
          {board.source === "prebuilt" ? "prebuilt runs/board.json (fermi-desk queue rebuild)" : "assembled live from the tree; not written to disk"}
          {board.queue_consistent === false ? <span className="warn"> · runs/queue.sqlite is from another rebuild</span> : null}
        </p>
      </div>
      <div className="board-stat">
        <p className="eyebrow">Active ledger records</p>
        <p className="board-big num" data-stat="active-records">
          {c.ledger_records_active}
          <span className="tele-unit"> of {c.ledger_records} recorded</span>
        </p>
        <p className="small muted">active = not superseded or corrected by a later verifier record</p>
      </div>
      <div className="board-stat">
        <p className="eyebrow">Missions closed by the ledger</p>
        <p className="board-big num" data-stat="missions-closed">
          {byLedger}
          <span className="tele-unit"> of {c.missions} registered</span>
        </p>
        <p className="small muted">
          {closed.length > 0
            ? closed.map((m) => `${m.job_id}${m.closed_by_record_id ? ` (record ${m.closed_by_record_id})` : ""}`).join(" · ")
            : "only an active qualified null with passing controls closes a mission"}
          {c.missions_completed_by_artifact ? (
            <span data-stat="missions-by-artifact">
              {" "}
              · +{c.missions_completed_by_artifact} completed by a pinned Methods-Lane artifact (below)
            </span>
          ) : null}
        </p>
      </div>
    </section>
  );
}

/**
 * v0.3.0e: missions completed by a pinned, verified artifact instead of a ledger record (a
 * fixed-catalog Methods-Lane audit: nothing is drawn or claimed, a maintainer runs the
 * opt-in script). Shown beside the ledger, never inside it, and never ranked.
 */
export function ArtifactCompletions({ missions }: { missions: readonly BoardMission[] }) {
  const done = missions.filter((m) => m.completed_by === "pinned_artifact" && m.artifact_completion);
  if (!done.length) return null;
  return (
    <Panel title="Methods-Lane audits completed by a pinned artifact" aside={<span className="small muted">no ledger record by construction · not ranked</span>}>
      {done.map((m) => {
        const a = m.artifact_completion!;
        const ev = m.artifact_evidence ?? null;
        const p = ev ? parity(ev.mirror_verification) : null;
        return (
          <article key={m.job_id} className="artifact-mission" data-mission={m.job_id}>
            <p>
              <code>{m.job_id}</code> <LaneBadge lane={m.lane} /> {ev ? <TierBadge tier={ev.artifact_data_tier} /> : null}{" "}
              {p ? (
                <span className={p.ok ? "chip chip-settled" : "chip chip-problem"}>
                  <span className="chip-key">mirrors</span>
                  <span className="chip-val">
                    {p.ok ? "✓ " : ""}
                    {p.label}
                  </span>
                </span>
              ) : null}
            </p>
            <p className="small">{m.title}</p>
            {ev ? <p className="small num">{evidenceLine(ev)}</p> : <p className="small muted">evidence not served by this board</p>}
            {ev ? <p className="small muted">{p?.detail}</p> : null}
            <Disclosure data="artifact-digests" summary="Show artifact digests">
              <p className="small num">
                artifact <code>{a.output_path}</code> <HashCopy label="output_sha256" sha={a.output_sha256} />{" "}
                {a.code_git_sha ? <HashCopy label="code_git_sha" sha={a.code_git_sha} /> : null}
              </p>
            </Disclosure>
          </article>
        );
      })}
    </Panel>
  );
}

/** Pre-launch (zero records): the attribution contract and the $0 way in, not a blank table. */
export function LaunchEmptyState({ mission, openJob }: { mission: BoardMission | null; openJob: (jobId: string) => void }) {
  return (
    <section className="panel launch-empty" data-state="launch-empty" aria-label="the ledger is empty">
      <header className="panel-head">
        <h3>The ledger is open and empty: no contribution has been merged yet</h3>
        <div className="panel-aside">
          <span className="onboard-pill">{ONBOARDING_PILL}</span>
        </div>
      </header>
      <div className="panel-body">
        <p>
          When the first record lands it appears here in time order, with the human operator as its accountable author. This is the attribution contract every
          record gets (docs/V0_3_SPEC.md §8):
        </p>
        <ul className="pillars">
          {ATTRIBUTION_PILLARS.map((p) => (
            <li key={p.id} data-pillar={p.id}>
              <b>{p.title}</b>
              <span className="small">{p.body}</span>
            </li>
          ))}
        </ul>
        <div className="launch-cta">
          <button type="button" className="btn btn-primary" onClick={() => openJob(ONBOARDING_MISSION_ID)}>
            Open Pilot Mission 1 in the Action Queue →
          </button>
          <span className="small muted">
            <code>{ONBOARDING_MISSION_ID}</code> · no API key, no network, no cost{mission ? <> · {mission.title}</> : null}
          </span>
        </div>
        {mission ? (
          <p className="small launch-mission">
            <LaneBadge lane={mission.lane} /> {mission.spec_sha256 ? <HashCopy label="spec_sha256" sha={mission.spec_sha256} /> : null}
          </p>
        ) : null}
        <p className="small muted">
          Bringing your own agent? Point it at {AGENT_DOCS.map((d, i) => (
            <span key={d}>
              {i > 0 ? " and " : ""}
              <code>{d}</code>
            </span>
          ))}
          : claim → run → validate → replay → submit.
        </p>
      </div>
    </section>
  );
}

export function LedgerList({ rows, initialFilter = "all" }: { rows: readonly LedgerRow[]; initialFilter?: LedgerFilter }) {
  const [filter, setFilter] = useState<LedgerFilter>(initialFilter);
  const shown = filterLedger(rows, filter);
  return (
    <Panel title="Chronological ledger (oldest first)" aside={<span className="small muted">one immutable record per attempt · never edited · never ranked</span>}>
      <div className="controls controls-inline controls-grid">
        <Control label={LEDGER_FILTER_CONTROL.label} help={LEDGER_FILTER_CONTROL.help} caption={ledgerCaption(filter, shown.length, rows.length)} full>
          <div className="seg seg-tall" role="radiogroup" aria-label={LEDGER_FILTER_CONTROL.label}>
            {LEDGER_FILTERS.map((f) => (
              <button key={f} type="button" role="radio" aria-checked={f === filter} className={f === filter ? "on" : ""} onClick={() => setFilter(f)}>
                <span className="seg-plain">{LEDGER_FILTER_CONTROL.options[f]}</span>
                <span className="seg-enum">{LEDGER_FILTER_ENUM[f]}</span>
              </button>
            ))}
          </div>
        </Control>
      </div>
      {shown.length === 0 ? (
        <p className="muted" data-state="filter-empty">
          No record matches this filter. The ledger still holds {rows.length}.
        </p>
      ) : (
        <ul className="ledger" data-ledger="chronological">
          {shown.map((row) => (
            <LedgerRecord key={row.record_id} row={row} />
          ))}
        </ul>
      )}
    </Panel>
  );
}

export function LedgerRecord({ row }: { row: LedgerRow }) {
  const replaced = supersededBy(row.effective_supersession);
  const orcid = orcidUrl(row.orcid);
  const credit = row.credit_roles ?? [];
  const t = row.harness_telemetry;
  const references = row.referenced_by ?? [];
  return (
    <li className={replaced ? "ledger-rec ledger-rec-replaced" : "ledger-rec"} id={`rec-${row.record_id}`} data-record={row.record_id}>
      <header>
        <time className="num rec-time" dateTime={row.created_at_utc}>
          {fmtUtc(row.created_at_utc)}
        </time>
        <span className="rec-author">
          <b>{row.operator}</b> <span className="muted small">accountable author (human operator)</span>
        </span>
        <span className={`role-badge role-${row.author_role}`} title={`author_role = ${row.author_role}`}>
          {row.author_role}
        </span>
        {orcid ? (
          <a className="orcid" href={orcid} target="_blank" rel="noopener noreferrer">
            ORCID {row.orcid}
          </a>
        ) : null}
      </header>
      <p className="small rec-ids">
        <span className="tele-id">{row.job_id}</span>
        {tierLabel(row.tier) ? <span className="muted"> · {tierLabel(row.tier)}</span> : null} · attempt <code>{row.attempt_id}</code> · record <code>{row.record_id}</code>
      </p>
      {credit.length > 0 ? (
        <p className="credit" data-credit="derived">
          {credit.map((role) => (
            <span key={role} className="credit-badge" title="CRediT contributor role">
              CRediT · {role}
            </span>
          ))}
          <span className="muted small">derived from the record's role and tier, not self-declared</span>
        </p>
      ) : null}
      <div className="chips" aria-label="four independent status fields">
        {statusChips(row).map((c) => (
          <StatusChip key={c.field} label={c.label} value={c.value} tone={c.tone} title={`${c.field}: ${STATUS_FIELD_MEANING[c.field]}`} />
        ))}
        <span className="small muted">{row.qualified_null_controls_passed ? "controls passed" : "controls not passed"}</span>
        {row.closes_job_effective ? <span className="small rec-closes">closes the mission</span> : null}
      </div>
      {row.closing_refusal ? (
        <p className="small warn" data-note="closing-refusal">
          Declares closes_job but does not close the mission: {row.closing_refusal}.
        </p>
      ) : null}
      <p className="small rec-telemetry" data-telemetry={t ? "reported" : "none"}>
        {t ? (
          <>
            harness <code>{t.harness}</code>
            {t.model ? (
              <>
                {" "}
                · model <code>{t.model}</code>
              </>
            ) : null}
            {t.model_family ? (
              <>
                {" "}
                · family <code>{t.model_family}</code>
              </>
            ) : null}
            <span className="muted"> · self-reported, opt-in; never proof of independent replication</span>
          </>
        ) : (
          <span className="muted">no harness / model telemetry (it is opt-in)</span>
        )}
      </p>
      {replaced || row.subject_record_id || row.supersedes_record_id || references.length > 0 ? (
        <ul className="rec-links small" data-links="references">
          {replaced ? (
            <li>
              {RELATION_LABEL[replaced.relation]} <RecordLink id={replaced.recordId} />
            </li>
          ) : null}
          {row.subject_record_id ? (
            <li>
              about record <RecordLink id={row.subject_record_id} />
            </li>
          ) : null}
          {row.supersedes_record_id ? (
            <li>
              {row.supersedes_as === "corrected_by" ? "corrects" : "supersedes"} <RecordLink id={row.supersedes_record_id} />
            </li>
          ) : null}
          {references
            .filter((r) => !(replaced && r.record_id === replaced.recordId && r.relation === replaced.relation))
            .map((r) => (
              <li key={`${r.relation}-${r.record_id}`}>
                {RELATION_LABEL[r.relation] ?? "referenced by"} <RecordLink id={r.record_id} />
              </li>
            ))}
        </ul>
      ) : null}
      <details className="rec-files disclose small" data-disclosure="record-digests">
        <summary>
          Show digests &amp; {row.artifact_paths.length} artifact file{row.artifact_paths.length === 1 ? "" : "s"} · <code>{row.path}</code>
        </summary>
        <p className="rec-hashes">
          <HashCopy label="code_git_sha" sha={row.code_git_sha} />
          {row.output_sha256 ? <HashCopy label="output_sha256" sha={row.output_sha256} /> : <span className="small muted">output_sha256 — (no result payload digest on this record)</span>}
          <span className="small muted">
            record file <Hash sha={row.sha256} n={12} />
          </span>
        </p>
        <ul>
          {row.artifact_paths.map((p) => (
            <li key={p}>
              <code>{p}</code>
            </li>
          ))}
        </ul>
      </details>
    </li>
  );
}

function RecordLink({ id }: { id: string }) {
  return (
    <a href={`#rec-${id}`}>
      <code>{id}</code>
    </a>
  );
}

export function HallOfFindings({ entries, loading = false, errors = [] }: { entries: readonly HallEntry[]; loading?: boolean; errors?: readonly unknown[] }) {
  return (
    <Panel
      title="Adversary Hall of Findings"
      aside={<span className="small muted">{entries.length} findings promoted by the desk's own audits · credited, never ranked</span>}
      className="hall"
    >
      {errors.map((e, i) => (
        <ErrorBox key={i} error={e} />
      ))}
      <ul className="hall-list">
        {entries.map((f) => (
          <li key={f.id} className="hall-entry" data-finding={f.id}>
            <p className="eyebrow">
              {f.kind} {f.tier ? <TierBadge tier={f.tier} /> : null}
            </p>
            <h4>{f.title}</h4>
            <p className="hall-headline num">{f.headline ?? (loading ? "computing…" : "—")}</p>
            {f.detail ? <p className="small">{f.detail}</p> : null}
            <Disclosure data="finding-evidence" summary="Show evidence, test & CLI">
              <p className="small muted">
                {f.sourcePath ? (
                  <>
                    evidence <code>{f.sourcePath}</code> {f.sourceSha256 ? <Hash sha={f.sourceSha256} n={12} /> : null} ·{" "}
                  </>
                ) : null}
                offline regression test <code>{f.regressionTest}</code>
              </p>
              {f.repro ? <Command text={f.repro} /> : null}
            </Disclosure>
          </li>
        ))}
      </ul>
      <div className="hall-rule" data-note="entry-rule">
        <p className="eyebrow">How an outside agent enters the Hall</p>
        <p>{HALL_ENTRY_RULE}</p>
        <p className="small muted">The four entries above were found by the desk's own adversary audits. An outside entry names its human operator here.</p>
      </div>
    </Panel>
  );
}
