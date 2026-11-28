import { useState } from "react";
import { ApiError, get, post, type LargeNQueueEvidence, type Queue, type ReplayResult, type RunResult, type RunSummary, type Tier0Job } from "../api";
import { BoedScatter } from "../components/charts/BoedScatter";
import { LookbackSweep } from "../components/charts/LookbackSweep";
import { Command, Control, ErrorBox, Hash, Loading, Panel, StatusPill, TierBadge, useApi } from "../components/ui";
import { QUEUE_TAB_CONTROL, queueTabCaption, type QueueTab } from "../lib/controls";
import { fmtFalseAlarm, fmtInterval, fmtPValue } from "../lib/largeN";
import { shortestTValidKyr, sweepSeries, type SweepRow } from "../lib/lookback";
import { fmtLog10, fmtNum, isCleanGitSha, longRunLabel, tier0Gate } from "../lib/format";

const QUEUE_TABS: readonly QueueTab[] = ["t1", "t0"];

/** `readOnly` is /api/health's flag; null while health is still loading. */
export function QueueView({ readOnly }: { readOnly: boolean | null }) {
  const [tab, setTab] = useState<QueueTab>("t1");
  const q = useApi(() => get<Queue>("/api/queue"), []);
  const runs = useApi(() => get<{ runs: RunSummary[]; limit: number }>("/api/runs"), []);
  const listed = q.data ? (tab === "t1" ? q.data.tier1_archival : q.data.tier0_compute) : null;
  const counts = listed
    ? { total: listed.length, completed: listed.filter((j) => j.status === "completed").length, open: listed.filter((j) => j.status === "open").length }
    : null;
  return (
    <div className="view">
      <p className="eyebrow">Split BOED action queue {q.data ? <>· {q.data.queue_path}</> : null}</p>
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
        <Tier1 q={q.data} />
      ) : (
        <Tier0 q={q.data} readOnly={readOnly} onChange={() => (q.reload(), runs.reload())} />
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

function Tier1({ q }: { q: Queue }) {
  return (
    <Panel
      title="Tier-1 archival jobs (live data; run from a terminal, never from the desk)"
      aside={<TierBadge tier="illustrative_calibration" label="EIG values: ILLUSTRATIVE inputs" />}
    >
      <BoedScatter jobs={q.tier1_archival} />
      {q.tier1_archival.map((j, i) => {
        const modes = (j.eig_details["by_radio_mode"] ?? null) as Record<string, { eig_bits: number }> | null;
        return (
          <article key={j.job_id} className="job">
            <header>
              <span className="rank num">#{i + 1}</span> <b>{j.job_id}</b> <StatusPill status={j.status} />
            </header>
            <p>{j.title}</p>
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
                {"kind" in j.linked_evidence ? (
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
            <Command text={j.commands.claim} />
            {j.commands.script ? <Command text={j.commands.script} /> : <p className="muted small">script: {j.archival_script}</p>}
          </article>
        );
      })}
    </Panel>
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

function Tier0({ q, readOnly, onChange }: { q: Queue; readOnly: boolean | null; onChange: () => void }) {
  return (
    <Panel title="Tier-0 compute jobs (offline, deterministic; EIG = 0.0 bits by construction)">
      {q.tier0_compute.map((j) => (
        <Tier0Row key={j.job_id} j={j} readOnly={readOnly} onChange={onChange} />
      ))}
    </Panel>
  );
}

function Tier0Row({ j, readOnly, onChange }: { j: Tier0Job; readOnly: boolean | null; onChange: () => void }) {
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
  return (
    <article className="job">
      <header>
        <span className="rank num">P{j.diagnostic_priority}</span> <b>{j.job_id}</b> <StatusPill status={j.status} />{" "}
        <span className="muted small">EIG = {j.expected_eig_bits.toFixed(1)} bits</span>
      </header>
      <p>{j.diagnostic_impact}</p>
      <p className="muted small">{j.eig_note}</p>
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
      {readOnly === true ? <Command text={j.commands.run} /> : null}
      <Command text={j.commands.replay} />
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
