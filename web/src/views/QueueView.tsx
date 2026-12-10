import { useEffect, useState } from "react";
import { ApiError, get, post, type GaiaDr4LinkedEvidence, type LargeNQueueEvidence, type Queue, type ReplayResult, type RunResult, type RunSummary, type Tier0Job } from "../api";
import { evidenceLine, fmtRatio, isGaiaDr4Evidence, parity } from "../lib/gaiaDr4";
import { BoedScatter } from "../components/charts/BoedScatter";
import { ContractStrip, HashCopy, hasTypedSteps } from "../components/contract";
import { LookbackSweep } from "../components/charts/LookbackSweep";
import { Command, Control, ErrorBox, Hash, Loading, Panel, StatusPill, TierBadge, useApi } from "../components/ui";
import { AGENT_DOCS, ONBOARDING_MISSION_ID, ONBOARDING_PILL, fmtUtc, hexOrNull } from "../lib/contributions";
import { QUEUE_TAB_CONTROL, queueTabCaption, type QueueTab } from "../lib/controls";
import { fmtFalseAlarm, fmtInterval, fmtPValue } from "../lib/largeN";
import { shortestTValidKyr, sweepSeries, type SweepRow } from "../lib/lookback";
import { fmtLog10, fmtNum, isCleanGitSha, longRunLabel, tier0Gate } from "../lib/format";

const QUEUE_TABS: readonly QueueTab[] = ["t1", "t0"];

/** Which tab lists a job, or null when the queue does not hold it. */
export function tabOfJob(q: Queue, jobId: string | null | undefined): QueueTab | null {
  if (!jobId) return null;
  if (q.tier0_compute.some((j) => j.job_id === jobId)) return "t0";
  if (q.tier1_archival.some((j) => j.job_id === jobId)) return "t1";
  return null;
}

/**
 * Provenance strip of the queue (v0.3.0d): the database it lists and the commit its typed
 * contract (lanes, spec digests, assignments, evidence) was read at.
 */
export function QueueProvenance({ q }: { q: Queue }) {
  return (
    <p className="eyebrow queue-prov" data-contract-source={q.contract_source ?? "unknown"}>
      Split BOED action queue · {q.queue_path}
      {q.as_of_commit ? (
        <>
          {" "}
          ·{" "}
          <span className={hexOrNull(q.as_of_commit) ? "" : "warn"} title={hexOrNull(q.as_of_commit) ? undefined : "not a clean commit id: the tree has local changes or no git"}>
            <HashCopy label="as_of_commit" sha={q.as_of_commit} />
          </span>
        </>
      ) : null}
      {q.contract_source ? <> · contract {q.contract_source === "prebuilt_board" ? "from the prebuilt board" : "read live from the tree"}</> : null}
      {q.generated_at_utc ? <> · built {fmtUtc(q.generated_at_utc)}</> : null}
    </p>
  );
}

/**
 * `readOnly` is /api/health's flag; null while health is still loading. `focusJob` (set by
 * a jump from another view) opens the tab that lists that job and scrolls to it.
 */
export function QueueView({ readOnly, focusJob = null }: { readOnly: boolean | null; focusJob?: string | null }) {
  const [tab, setTab] = useState<QueueTab>("t1");
  const q = useApi(() => get<Queue>("/api/queue"), []);
  const runs = useApi(() => get<{ runs: RunSummary[]; limit: number }>("/api/runs"), []);
  const focusTab = q.data ? tabOfJob(q.data, focusJob) : null;
  useEffect(() => {
    if (focusTab) setTab(focusTab);
  }, [focusTab, focusJob]);
  useEffect(() => {
    if (!focusJob || focusTab !== tab) return;
    // Instant jump (no smooth scrolling), so it is motion-safe by construction.
    document.getElementById(`job-${focusJob}`)?.scrollIntoView({ block: "start" });
  }, [focusJob, focusTab, tab]);
  const listed = q.data ? (tab === "t1" ? q.data.tier1_archival : q.data.tier0_compute) : null;
  const counts = listed
    ? { total: listed.length, completed: listed.filter((j) => j.status === "completed").length, open: listed.filter((j) => j.status === "open").length }
    : null;
  return (
    <div className="view">
      {q.data ? <QueueProvenance q={q.data} /> : <p className="eyebrow">Split BOED action queue</p>}
      <div className="controls controls-grid">
        <Control label={QUEUE_TAB_CONTROL.label} help={QUEUE_TAB_CONTROL.help} caption={queueTabCaption(tab, counts, readOnly)} full>
          <div className="tabs tabs-lg tabs-tall" role="radiogroup" aria-label={QUEUE_TAB_CONTROL.label}>
            {QUEUE_TABS.map((t) => (
              <button key={t} type="button" role="radio" aria-checked={tab === t} className={tab === t ? "tab on" : "tab"} onClick={() => setTab(t)}>
                <span className="seg-plain">{QUEUE_TAB_CONTROL.options[t]}</span>
                <span className="seg-enum">{t === "t1" ? "tier1_archival · ranked by EIG bits/hr" : "tier0_compute · ranked by diagnostic priority"}</span>
              </button>
            ))}
          </div>
        </Control>
      </div>
      {q.error ? <ErrorBox error={q.error} /> : null}
      {/* Keep stale data on screen during reloads: unmounting the rows would discard
          the inline run viewer and replay verdict the user just produced. */}
      {!q.data ? (
        <Loading what="queue" />
      ) : tab === "t1" ? (
        <Tier1 q={q.data} focusJob={focusJob} />
      ) : (
        <Tier0 q={q.data} readOnly={readOnly} focusJob={focusJob} onChange={() => (q.reload(), runs.reload())} />
      )}
      <Panel title="Recent receipts" aside={<button className="btn btn-xs" onClick={runs.reload}>refresh</button>}>
        {runs.error ? <ErrorBox error={runs.error} /> : null}
        {runs.data ? (
          runs.data.runs.length === 0 ? (
            <p className="muted">No receipts in runs/ yet.</p>
          ) : (
            <ol className="feed">
              {runs.data.runs.map((r) => (
                <li key={r.path}>
                  <span className="feed-kind">{r.kind}</span>
                  <span className="num muted">{r.created_at?.replace("T", " ").slice(0, 19) ?? "—"}</span>
                  <span>
                    git{" "}
                    <span className={isCleanGitSha(r.git_sha) ? "" : "warn"}>
                      <Hash sha={r.git_sha} />
                    </span>
                  </span>
                  <span>
                    seed <span className="num">{r.rng_seed ?? "—"}</span>
                  </span>
                  <span>
                    {r.sha256_kind === "results_sha256" ? "results" : "output"} <Hash sha={r.sha256} />
                  </span>
                  {r.headline_policy ? (
                    <span className={r.headline_policy === "verified_channels_only" ? "policy policy-verified" : "policy policy-illustrative"}>
                      {r.headline_policy} {fmtLog10(r.headline_log10_bf)}
                    </span>
                  ) : null}
                  <span className="muted small">{r.path}</span>
                </li>
              ))}
            </ol>
          )
        ) : (
          <Loading what="receipts" />
        )}
      </Panel>
    </div>
  );
}

export function Tier1({ q, focusJob = null }: { q: Queue; focusJob?: string | null }) {
  return (
    <Panel
      title="Tier-1 archival jobs (live data; run from a terminal, never from the desk)"
      aside={<TierBadge tier="illustrative_calibration" label="EIG values: ILLUSTRATIVE inputs" />}
    >
      <BoedScatter jobs={q.tier1_archival} />
      {q.tier1_archival.map((j, i) => {
        const modes = (j.eig_details["by_radio_mode"] ?? null) as Record<string, { eig_bits: number }> | null;
        return (
          <article key={j.job_id} id={`job-${j.job_id}`} className={j.job_id === focusJob ? "job job-focus" : "job"}>
            <header>
              <span className="rank num">#{i + 1}</span> <b>{j.job_id}</b> <StatusPill status={j.status} />
            </header>
            <p>{j.title}</p>
            <ContractStrip job={j} />
            <div className="job-stats num">
              <span>EIG {fmtNum(j.expected_eig_bits, 4)} bits</span>
              <span>utility {fmtNum(j.utility_score, 4)} bits/hr</span>
              <span>cpu {j.est_cpu_seconds.toFixed(0)} s</span>
              <span>review {j.est_reviewer_minutes.toFixed(0)} min</span>
            </div>
            {modes ? (
              <p className="small num">
                by radio mode: distance_scaled_eirp (physical) {fmtNum(modes["distance_scaled_eirp"]?.eig_bits, 3)} bits · flat_probability{" "}
                {fmtNum(modes["flat_probability"]?.eig_bits, 3)} bits
              </p>
            ) : null}
            <p className="muted small">{j.eig_basis}</p>
            {j.linked_evidence ? (
              <div className="linked">
                {isGaiaDr4Evidence(j.linked_evidence) ? (
                  <GaiaDr4Evidence ev={j.linked_evidence} />
                ) : "kind" in j.linked_evidence ? (
                  <>
                    <p className="eyebrow">
                      linked evidence — completed by the promoted artifact <TierBadge tier={j.linked_evidence.summary_data_tier} />{" "}
                      <Hash sha={j.linked_evidence.summary_sha256} n={16} />
                    </p>
                    <p className="small">{j.linked_evidence.statement}</p>
                    <p className="small muted">
                      EIG above stays the registered prediction. {j.linked_evidence.tier_note}
                    </p>
                  </>
                ) : (
                  <>
                    {j.linked_evidence.large_n_control_campaign ? (
                      <LargeNEvidence ev={j.linked_evidence.large_n_control_campaign} />
                    ) : null}
                    <p className="eyebrow">linked small-sample evidence (Launch Gate #1)</p>
                    <p className="small">{j.linked_evidence.statement}</p>
                  </>
                )}
              </div>
            ) : null}
            {j.commands.report ? <Command text={j.commands.report} /> : null}
            {/* The typed steps above already carry the claim; the raw string is a fallback
                for a server that predates them. */}
            {hasTypedSteps(j) ? null : <Command text={j.commands.claim} />}
            {j.commands.script ? <Command text={j.commands.script} /> : <p className="muted small">script: {j.archival_script}</p>}
          </article>
        );
      })}
    </Panel>
  );
}

/**
 * v0.3.0e: realized outcome of `gaia_dr4_bl692_astrometric_audit` (Methods Lane). It is
 * completed by its pinned, dual-mirror-verified overlay, not by a ledger record; the
 * registered 0-bit prediction is kept and no realized EIG is claimed.
 */
export function GaiaDr4Evidence({ ev }: { ev: GaiaDr4LinkedEvidence }) {
  const p = parity(ev.mirror_verification);
  return (
    <div data-evidence="gaia-dr4">
      <p className="eyebrow">
        linked evidence — completed by the pinned overlay <TierBadge tier={ev.artifact_data_tier} /> <Hash sha={ev.artifact_sha256} n={16} />{" "}
        <span className={p.ok ? "chip chip-settled" : "chip chip-problem"}>
          <span className="chip-key">mirrors</span>
          <span className="chip-val">
            {p.ok ? "✓ " : ""}
            {p.label}
          </span>
        </span>
      </p>
      <p className="small num">{evidenceLine(ev)}</p>
      <p className="small num">{p.detail}</p>
      {ev.major_eirp_shifts.length ? (
        <p className="small num">
          Legacy-baseline major shifts:{" "}
          {ev.major_eirp_shifts
            .map((r) => `${r.target_name} ${fmtRatio(r.eirp_ratio_dr4_vs_baseline)}${r.flags.includes("high_ruwe_without_nss") ? " (high-RUWE binary caveat)" : ""}`)
            .join(" · ")}
        </p>
      ) : null}
      <p className="small muted">
        Registered prediction {fmtNum(ev.registered_expected_eig_bits, 3)} bits kept (no prior over DR3 → DR4 revisions is registered). {ev.tier_note}
      </p>
    </div>
  );
}

/** v0.2.3b: realized outcome of `wise_independent_control_fields` (reproduced_archive). */
function LargeNEvidence({ ev }: { ev: LargeNQueueEvidence }) {
  const fa = ev.false_alarm_locked_floor["3"];
  const same = ev.realized.same_definition_at_realized_n;
  return (
    <div data-evidence="large-n">
      <p className="eyebrow">
        linked evidence — completed by the promoted large-N campaign <TierBadge tier={ev.artifact_data_tier} /> <Hash sha={ev.artifact_sha256} n={16} />
      </p>
      <p className="small num">
        <b>{fmtFalseAlarm(fa)}</b> {fmtInterval(fa.clopper_pearson_95)} withheld 3σ centroid false alarms at the locked {ev.locked_sigma_sys_arcsec.toFixed(4)}″ floor ·
        4σ {ev.false_alarm_locked_floor["4"].n_flagged} · 5σ {ev.false_alarm_locked_floor["5"].n_flagged} · Rayleigh KS p = {fmtPValue(ev.ks_rayleigh_p_value)} ·{" "}
        {ev.n_withheld.toLocaleString("en-US")} stars / {ev.n_patches} patches
      </p>
      <p className="small">{ev.statement}</p>
      <p className="small num">
        Registered prediction <b>{fmtNum(ev.predicted_eig_bits, 4)} bits</b> at n = {ev.predicted_n_control_stars.toLocaleString("en-US")} (kept, not overwritten) · same
        definition at the realized n = {same.n_control_stars.toLocaleString("en-US")}: <b>{fmtNum(same.eig_bits, 3)} bits</b> ({(100 * same.fraction_of_prediction).toFixed(1)}% of
        the prediction)
      </p>
      <p className="small muted">{ev.tier_note}</p>
    </div>
  );
}

export function Tier0({ q, readOnly, onChange, focusJob = null }: { q: Queue; readOnly: boolean | null; onChange: () => void; focusJob?: string | null }) {
  return (
    <Panel title="Tier-0 compute jobs (offline, deterministic; EIG = 0.0 bits by construction)">
      {q.tier0_compute.map((j) => (
        <Tier0Row key={j.job_id} j={j} readOnly={readOnly} onChange={onChange} focused={j.job_id === focusJob} />
      ))}
    </Panel>
  );
}

/**
 * Pilot Mission 1 call-out (docs/V0_3_SPEC.md Sec. 7 and 8): the $0 offline way in, and
 * the two files an operator's own agent reads to do it.
 */
export function OnboardingCallout({ estCpuSeconds }: { estCpuSeconds: number }) {
  const minutes = Math.round((2 * estCpuSeconds) / 60);
  return (
    <div className="callout" data-callout="byoa">
      <p className="callout-title">Contribute with Your Agent</p>
      <p className="small">
        Point your coding agent at <code>{AGENT_DOCS[0]}</code> and <code>{AGENT_DOCS[1]}</code>. The loop is claim → run → validate → replay → submit, all offline:
        no API key, no archive query, no cost. The replay is the mission's recovery control, so one pass is a run plus a replay
        {Number.isFinite(minutes) && minutes > 0 ? <span className="num"> (registered estimate 2 × {estCpuSeconds.toFixed(0)} s ≈ {minutes} min)</span> : null}.
      </p>
    </div>
  );
}

function Tier0Row({ j, readOnly, onChange, focused = false }: { j: Tier0Job; readOnly: boolean | null; onChange: () => void; focused?: boolean }) {
  const [busy, setBusy] = useState<"" | "run" | "replay">("");
  const [run, setRun] = useState<RunResult | null>(null);
  const [rep, setRep] = useState<ReplayResult | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const act = async (kind: "run" | "replay") => {
    setBusy(kind);
    setErr(null);
    try {
      if (kind === "run") setRun(await post<RunResult>(`/api/queue/${j.job_id}/run`, { seed: 42, contributor: "local-desk-ui" }));
      else setRep(await post<ReplayResult>(`/api/queue/${j.job_id}/replay`, {}));
      onChange();
    } catch (e) {
      setErr(e);
    } finally {
      setBusy("");
    }
  };
  const gate = tier0Gate(readOnly, j.status, busy !== "");
  const longRun = longRunLabel(j.est_cpu_seconds);
  const onboarding = j.job_id === ONBOARDING_MISSION_ID;
  return (
    <article id={`job-${j.job_id}`} className={focused ? "job job-focus" : "job"}>
      <header>
        <span className="rank num">P{j.diagnostic_priority}</span> <b>{j.job_id}</b> <StatusPill status={j.status} />{" "}
        <span className="muted small">EIG = {j.expected_eig_bits.toFixed(1)} bits</span>
        {onboarding ? (
          <span className="onboard-pill" data-pill="onboarding" title="Pilot Mission 1: 100% offline, no API spend; run plus replay">
            {ONBOARDING_PILL}
          </span>
        ) : null}
      </header>
      <p>{j.diagnostic_impact}</p>
      <p className="muted small">{j.eig_note}</p>
      {onboarding ? <OnboardingCallout estCpuSeconds={j.est_cpu_seconds} /> : null}
      <ContractStrip job={j} />
      <div className="job-stats num">
        <span>cpu ≈ {j.est_cpu_seconds.toFixed(0)} s</span>
        <span>
          output <Hash sha={j.output_sha256} />
        </span>
        <span>seed {j.rng_seed ?? "—"}</span>
      </div>
      <div className="row-btns">
        <button className="btn" disabled={gate.runDisabled} onClick={() => void act("run")}>
          {busy === "run" ? "running…" : "Run (seed 42)"}
        </button>
        {longRun ? (
          <span className={`long-run ${busy !== "" ? "long-run-active" : ""}`} title="the request blocks until the job finishes">
            ⏱ {longRun}
            {busy !== "" ? " — in progress, not frozen" : ""}
          </span>
        ) : null}
        <button className="btn" disabled={gate.replayDisabled} onClick={() => void act("replay")}>
          {busy === "replay" ? "replaying…" : "Verify Replay"}
        </button>
        {gate.notice ? <span className="ro-notice">{gate.notice}</span> : null}
      </div>
      {/* The typed steps above already carry run and replay; the raw strings are a
          fallback for a server that predates them. */}
      {!hasTypedSteps(j) && readOnly === true ? <Command text={j.commands.run} /> : null}
      {hasTypedSteps(j) ? null : <Command text={j.commands.replay} />}
      {err ? <ErrorBox error={err instanceof ApiError ? err : err} /> : null}
      {rep ? (
        <p className={rep.match ? "ok" : "bad"}>
          replay {rep.match ? "MATCH" : "MISMATCH"} · recorded <Hash sha={rep.recorded_sha256} n={16} /> · replayed{" "}
          <Hash sha={rep.replayed_sha256} n={16} />
        </p>
      ) : null}
      {run ? <RunViewer r={run} /> : null}
    </article>
  );
}

interface LookbackRow extends SweepRow {
  hypotheses: Record<string, { p_earth_reached: number; local_approx: string }>;
}

function RunViewer({ r }: { r: RunResult }) {
  const res = r.output_json.results;
  const thresholds = res["thresholds"] as Record<string, { t_valid_gyr: number; expansion_speed_c: number }> | undefined;
  const rows = res["rows"] as LookbackRow[] | undefined;
  return (
    <div className="run-viewer">
      <p className="small">
        completed · output_sha256 <Hash sha={r.output_sha256} n={16} /> · {r.output_path}
      </p>
      {thresholds && rows ? (
        <>
          <ul className="thresholds">
            {Object.entries(thresholds).map(([h, t]) => (
              <li key={h} className="num">
                T_valid({h}) = 8 kpc / ({t.expansion_speed_c} c) = <b>{(t.t_valid_gyr * 1e6).toFixed(1)} kyr</b>
              </li>
            ))}
          </ul>
          <LookbackSweep
            series={sweepSeries(rows)}
            tValidKyr={shortestTValidKyr(Object.values(thresholds).map((t) => t.t_valid_gyr * 1e6))}
            tier="archive"
            caption="Each line is one geometry: the verified headline log10 BF recomputed with T fixed at each grid value. Red-ringed points are beyond that hypothesis pair's infinite-disk validity limit."
          />
          <table className="tbl tbl-compact">
            <thead>
              <tr>
                <th>geometry</th>
                <th className="r">T [kyr]</th>
                {Object.keys(thresholds).map((h) => (
                  <th key={h}>local approx · {h}</th>
                ))}
                <th className="r">verified headline log10 BF</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={`${row.geometry}-${row.lookback_gyr}`}>
                  <td>{row.geometry}</td>
                  <td className="r num">{(row.lookback_gyr * 1e6).toFixed(1)}</td>
                  {Object.keys(thresholds).map((h) => (
                    <td key={h}>
                      {row.hypotheses[h]?.local_approx === "ok" ? <span className="ok">ok</span> : <span className="badge-violated">VIOLATED</span>}
                    </td>
                  ))}
                  <td className="r num">{fmtLog10(row.log10_bf_headline_verified)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ) : (
        <p className="muted small">result keys: {Object.keys(res).join(", ")}</p>
      )}
    </div>
  );
}
