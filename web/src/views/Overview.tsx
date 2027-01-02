import { get, post, type Adversary, type CompareRequest, type CompareResponse, type Health, type Queue, type Registry } from "../api";
import { AgentPromptGrid } from "../components/AgentPrompts";
import { JeffreysGauge } from "../components/charts/JeffreysGauge";
import { Disclosure, ErrorBox, StatusPill, TierBadge, TierSetBadge, useApi } from "../components/ui";
import { realizedEig } from "../lib/boed";
import { queueTally } from "../lib/disclosure";
import { bfReading, fmtLog10, fmtMultiplier, fmtNum } from "../lib/format";
import { healthGaia } from "../lib/gaiaDr4";
import { localApproxBadge } from "../lib/geometry";
import { jeffreysReading } from "../lib/jeffreys";
import { fmtInt, healthLargeN } from "../lib/largeN";
import { shortestTValidKyr } from "../lib/lookback";
import { adversaryFacts, archivalSummary } from "../lib/overview";
import type { View } from "./MacroDesk";

// The Overview's fixed reference run: the Macro Desk defaults at seed 42 (the same request
// body, so the server's compare cache is shared with the Macro Desk's first render).
const OVERVIEW_SEED = 42;
export const DEFAULT_COMPARE: CompareRequest = {
  geometry_mode: "thin_disk_2d",
  radio_mode: "flat_probability",
  condition_on_earth_unreached: true,
  channels: ["radio", "infrared", "solar_system"],
  include_illustrative: false,
  seed: OVERVIEW_SEED,
  disk_profile: "uniform",
  marginalize_lookback: false,
  pointing_merge_policy: "reject_duplicate_pointing_group",
};

const dash = "—";

/** Title-case reading for the spotlight pill ("Null Separation", "Strong Evidence"). */
const READING_TITLE: Record<string, string> = { null: "Null Separation", weak: "Substantial Evidence", strong: "Strong Evidence", unknown: "Not Available" };

export function Overview({ health, go }: { health: Health | null; go: (v: View) => void }) {
  const cmp = useApi(() => post<CompareResponse>("/api/compare", DEFAULT_COMPARE), []);
  const adv = useApi(() => get<Adversary>(`/api/adversary?seed=${OVERVIEW_SEED}`), []);
  const queue = useApi(() => get<Queue>("/api/queue"), []);
  const reg = useApi(() => get<Registry>("/api/registry"), []);

  // The default primary radio survey (pointing extensions and opt-in surveys excluded).
  const radioSurvey = reg.data?.surveys.find(
    (s) => s.channel === "radio" && !s.parent_pointing_survey_id && !s.opt_in_only,
  );
  // Live provenance straight from /api/health (read from the verified calibration file).
  const nControls = health?.n_controls ?? null;
  const facts = adversaryFacts(adv.data);
  const archival = archivalSummary(queue.data);
  const tally = queueTally(queue.data);
  const top = archival?.topOpen ?? null;
  const largeN = healthLargeN(health?.large_n_false_alarm_3sigma);
  const gaia = healthGaia(health);
  const servedSeeds = health?.allowed_seeds ?? null;
  const hl = cmp.data?.receipt.results.headline;
  const head = hl?.headline;
  const violations = hl ? [hl.numerator, hl.denominator]
    .map((id) => localApproxBadge(cmp.data?.receipt.results.hypotheses[id]?.expansion))
    .filter((badge) => badge?.kind === "violated") : [];
  const cutoff = shortestTValidKyr(violations.map((badge) => badge?.tValidKyr));
  const reading = bfReading(head?.log10_bf);
  const band = jeffreysReading(head?.log10_bf);
  const verified = head?.policy === "verified_channels_only";
  const nQuarantined = cmp.data?.receipt.results.tier3_quarantine.length ?? null;
  const nExcluded = cmp.data?.headline_exclusion_notes.filter((n) => n.held_out_of_reported_headline).length ?? 0;

  return (
    <div className="view overview">
      {/* 1 - hero + live verdict, above the fold */}
      <div className="hero-split">
        <section className="hero" aria-label="what this desk does">
          <p className="eyebrow">Overview · offline instrument · seed {OVERVIEW_SEED}</p>
          <h1>Fermi Paradox Empirical Constraint Desk</h1>
          <p className="hero-mission">
            This desk tests physical explanations of the Fermi paradox against survey catalogs.
            It audits each verdict and ranks follow-up experiments by how much we could learn per hour.
          </p>
          <div className="hero-actions">
            <button className="btn btn-primary" onClick={() => go("macro")}>
              Open Macro Desk →
            </button>
            <button className="btn" onClick={() => go("queue")}>
              View Open Experiments{tally ? <span className="num muted"> · {tally.open} open</span> : null}
            </button>
          </div>
          {health?.read_only ? (
            <p className="ro-notice" data-note="read-only">
              Read-only public host{servedSeeds ? `: it answers seed${servedSeeds.length > 1 ? "s" : ""} ${servedSeeds.join(", ")} only` : ""}
              {health.prewarmed ? ", from caches filled at startup" : ""}. Queue runs, replays and other seeds need a local clone (<code>uv run fermi-desk serve</code>).
            </p>
          ) : null}
        </section>

        <section className={`spotlight ${verified ? "spotlight-verified" : ""}`} aria-label="flagship verdict" data-card="flagship-verdict">
          <p className="eyebrow">Flagship verdict · live from the local engine</p>
          <h2>
            Given that Earth remains unreached, can Breakthrough Listen’s {radioSurvey ? `${radioSurvey.n_targets}-star ` : ""}survey
            distinguish frequent, slow expanders from rare, fast ones?
          </h2>
          <div className="spotlight-main">
            <p className="spotlight-number num">{head ? fmtLog10(head.log10_bf, 4) : cmp.loading ? "…" : dash}</p>
            <div className="spotlight-meta">
              <span className="small muted">HEADLINE log10 BF</span>
              {head ? (
                <span className={`reading-pill reading-${reading.kind}`} data-reading={reading.kind}>
                  {READING_TITLE[reading.kind]}
                </span>
              ) : null}
            </div>
          </div>
          {head ? (
            <p className="spotlight-say">
              {reading.kind === "null"
                ? "The survey’s lack of detections is about equally likely under both models."
                : reading.kind === "unknown" || head.log10_bf === null ? reading.text
                : `The survey favors ${head.log10_bf > 0 ? "frequent, slow" : "rare, fast"} expanders.`}
            </p>
          ) : null}
          {violations.length > 0 ? (
            <p className="badge-violated spotlight-warning" role="alert">
              LOCAL APPROX VIOLATED{cutoff !== null ? ` · ${cutoff.toFixed(1)} kyr cutoff` : ""}
            </p>
          ) : null}
          <JeffreysGauge value={head?.log10_bf ?? null} illustrative={!!head && !verified} numerator={hl?.numerator ?? null} denominator={hl?.denominator ?? null} />
          <p className="spotlight-tags">
            {head ? <span className={verified ? "policy policy-verified" : "policy policy-illustrative"}>{head.policy}</span> : null}{" "}
            {head ? <TierSetBadge tiers={head.data_tiers} /> : null}{" "}
            {head ? <span className="small muted">Jeffreys: {band.label}</span> : null}
          </p>
          {nExcluded > 0 ? <p className="small muted">{nExcluded} illustrative channel(s) held out of this headline.</p> : null}
          {cmp.error ? <ErrorBox error={cmp.error} /> : null}
        </section>
      </div>

      {/* 2 - four-card telemetry strip: one metric, one takeaway each */}
      <section className="telemetry" aria-label="live status">
        <article className="tele-card" data-card="targets">
          <p className="eyebrow">Verified substrate</p>
          <p className="tele-big num">{radioSurvey ? radioSurvey.n_targets : reg.loading ? "…" : dash}</p>
          <p className="tele-label">Breakthrough Listen targets</p>
          <p className="small muted">Every star in the radio null, each with its distance and minimum detectable EIRP.</p>
          <p className="tele-foot">
            {radioSurvey ? <TierBadge tier={radioSurvey.data_tier} /> : null} {health?.calibration_data_tier ? <TierBadge tier={health.calibration_data_tier} /> : null}
          </p>
        </article>

        <article className="tele-card" data-card="hip1692">
          <p className="eyebrow">Active adversary finding</p>
          <p className="tele-big num">{adv.data ? fmtMultiplier(facts.hipMultiplier) : adv.loading ? "…" : dash}</p>
          <p className="tele-label">HIP 1692 EIRP-floor revision</p>
          <p className="small muted">How far one catalog distance error moved a target's sensitivity floor vs the legacy value.</p>
          {adv.error ? <ErrorBox error={adv.error} /> : null}
        </article>

        <article className="tele-card" data-card="queue">
          <p className="eyebrow">Open work</p>
          <p className="tele-big num">{tally ? `${tally.closed}/${tally.total}` : queue.loading ? "…" : dash}</p>
          <p className="tele-label">Queue jobs closed</p>
          <p className="small muted">
            {tally ? (
              <>
                <span className="num">
                  {tally.tier1.closed}/{tally.tier1.total}
                </span>{" "}
                Tier-1 archival ·{" "}
                <span className="num">
                  {tally.tier0.closed}/{tally.tier0.total}
                </span>{" "}
                Tier-0 compute · <span className="num">{tally.open}</span> open
              </>
            ) : (
              "Tier-1 archival and Tier-0 compute experiments, ranked by information gain."
            )}
          </p>
          {queue.error ? <p className="bad small">Queue unavailable. Open Action Queue for recovery steps.</p> : null}
        </article>

        <article className={`tele-card ${health?.validation_passed ? "tele-verified" : ""}`} data-card="validation">
          <p className="eyebrow">Self-checks</p>
          <p className={health ? (health.validation_passed ? "tele-big num valid-ok" : "tele-big num valid-bad") : "tele-big num muted"}>
            {health ? `${health.validation_checks_passed}/${health.validation_checks_total}` : "…"}
          </p>
          <p className="tele-label">Validation checks passing</p>
          <p className="small muted">
            Schemas, units and pinned catalog checksums, re-verified by <code>fermi-desk validate</code>.
          </p>
        </article>
      </section>

      <Disclosure summary="Inspect substrate & audit details" className="tele-details" data="overview-details">
        <div className="detail-grid">
          <div className="detail-card">
            <p className="eyebrow">Control samples</p>
            <p>
              + <span className="num">{nControls ?? dash}</span> <span className="muted">AllWISE multi-patch controls</span>
            </p>
            {health?.large_n_n_controls ? (
              <p data-stat="large-n">
                + <span className="num">{fmtInt(health.large_n_n_controls)}</span> <span className="muted">large-N withheld controls</span>{" "}
                {health.large_n_control_data_tier ? <TierBadge tier={health.large_n_control_data_tier} /> : null}
                {largeN ? (
                  <span className="small num muted">
                    {" "}
                    · 3σ false alarms {largeN}
                  </span>
                ) : null}
              </p>
            ) : null}
            {gaia ? (
              <p data-stat="gaia-dr4">
                + <span className="muted">Gaia DR4 audit of the</span> <span className="num">{radioSurvey ? radioSurvey.n_targets : dash}</span>{" "}
                <span className="muted">primaries</span> {gaia.tier ? <TierBadge tier={gaia.tier} /> : null}
                <span className="small num muted">
                  {" "}
                  · {gaia.decision} · {gaia.mirrors}
                </span>
              </p>
            ) : null}
          </div>
          <div className="detail-card">
            <p className="eyebrow">Adversary audit</p>
            <p>
              <span className="num">{facts.beamPairs ?? dash}</span> <span className="muted">beam-sharing pointing pairs (each counted once)</span>
            </p>
            <p>
              {facts.tValidKyr !== null ? <span className="badge-violated">{facts.tValidKyr.toFixed(1)} kyr</span> : dash}{" "}
              <span className="muted">local-disk validity cutoff{facts.tValidHypothesis ? ` (${facts.tValidHypothesis})` : ""}</span>
            </p>
            <p className="small muted">{adv.data ? `${facts.nFindings} checks in the latest adversary receipt` : "loading the adversary receipt…"}</p>
          </div>
          {top || !archival ? (
            <div className="detail-card" data-card="top-target">
              <p className="eyebrow">Top ignorance-shrinking target</p>
              <p className="tele-id">{top ? top.job_id : queue.loading ? "…" : dash}</p>
              <p className="num">
                {top ? fmtNum(top.expected_eig_bits, 4) : dash} <span className="tele-unit">expected bits</span>
              </p>
              <p className="small muted">
                Tier-1 archival · <span className="num">{top ? `${fmtNum(top.utility_score, 3)} bits/hr` : dash}</span>
                {archival ? ` · ${archival.completed} of ${archival.total} archival jobs completed` : ""}
              </p>
            </div>
          ) : (
            <div className="detail-card" data-card="archival-completed">
              <p className="eyebrow">Tier-1 archival experiments</p>
              <p className="num">
                {archival.completed}/{archival.total} <span className="tele-unit">completed</span>
              </p>
              {archival.done.map((j) => {
                const realized = realizedEig(j);
                return (
                  <p key={j.job_id} className="small">
                    <span className="tele-id">{j.job_id}</span> <StatusPill status={j.status} />
                    <br />
                    <span className="num muted">
                      predicted {fmtNum(j.expected_eig_bits, 3)} bits{realized ? ` · realized ${fmtNum(realized.bits, 3)} bits (${realized.basis})` : ""}
                    </span>
                  </p>
                );
              })}
              <p className="small muted">No archival job is open: every registered prediction above has its realized evidence in the Action Queue.</p>
            </div>
          )}
        </div>
      </Disclosure>

      {/* 2b - "What Has It Found So Far?" callout */}
      <section className="findings-strip" aria-label="What has it found so far?" data-section="findings-callout">
        <div className="section-head">
          <p className="eyebrow">What has it found so far?</p>
          <h2>Has it found anything yet?</h2>
        </div>
        <ul className="findings-grid">
          <li className="finding-callout" data-finding-bullet="null-verdict">
            <p>
              <b>Zero alien signals</b> — and a verified proof that BL-692 radio data alone cannot yet separate{" "}
              <em>Frequent &amp; Slow</em> from <em>Rare &amp; Fast</em> (
              <span className="num">log10 BF ≈ {head?.log10_bf !== undefined && head?.log10_bf !== null ? fmtLog10(head.log10_bf, 4) : "0"}</span>, honest null).
            </p>
            <div className="finding-callout-foot">
              <TierBadge tier="published_catalog" />
              <button type="button" className="btn btn-xs" onClick={() => go("macro")}>
                Open Macro Desk →
              </button>
            </div>
          </li>
          <li className="finding-callout" data-finding-bullet="catalog-errata">
            <p>
              <b>HIP 1692 ({facts.hipMultiplier ? fmtMultiplier(facts.hipMultiplier) : "1,176×"} EIRP shift)</b> &amp;{" "}
              <b>Isaacson 2017 ({facts.decSignAffected ?? 14} −10° sign-flipped stars)</b> +{" "}
              <b>BL-692 GBT header audit ({facts.pointingHeaderAnomalies.length ? facts.pointingHeaderAnomalies.join(", ") : "HIP 76219"} anomaly)</b>.
            </p>
            <div className="finding-callout-foot">
              <TierBadge tier="published_catalog" />
              <button type="button" className="btn btn-xs" onClick={() => go("adversary")}>
                Inspect Adversary Feed →
              </button>
            </div>
          </li>
          <li className="finding-callout" data-finding-bullet="wise-large-n">
            <p>
              <b>
                AllWISE Large-N (
                {health?.large_n_false_alarm_3sigma
                  ? `${(health.large_n_false_alarm_3sigma.rate * 100).toFixed(2)}%`
                  : "3.29%"}{" "}
                3σ false-alarm rate,{" "}
                {health?.large_n_false_alarm_3sigma && health.large_n_false_alarm_3sigma.nominal_false_alarm > 0
                  ? `${(health.large_n_false_alarm_3sigma.rate / health.large_n_false_alarm_3sigma.nominal_false_alarm).toFixed(1)}×`
                  : "12.2×"}{" "}
                nominal)
              </b>{" "}
              — proving why mid-IR stays quarantined.
            </p>
            <div className="finding-callout-foot">
              <TierBadge tier="reproduced_archive" />
              <button type="button" className="btn btn-xs" onClick={() => go("infrared")}>
                Inspect Infrared Drill-Down →
              </button>
            </div>
          </li>
          <li className="finding-callout" data-finding-bullet="bl692-recovery">
            <p>
              <b>
                Blinded BL-692 HI-line recovery (
                {health?.fixed_power_recovery_summary
                  ? `${health.fixed_power_recovery_summary.n_recovered}/${health.fixed_power_recovery_summary.n_injected}`
                  : "309/900"}
                ,{" "}
                {health?.fixed_power_recovery_summary
                  ? `${health.fixed_power_recovery_summary.n_decoy_false_positives}/${health.fixed_power_recovery_summary.n_decoys}`
                  : "2/90"}{" "}
                decoys)
              </b>{" "}
              — measuring real Galactic-plane sensitivity loss.
            </p>
            <div className="finding-callout-foot">
              <TierBadge tier={health?.fixed_power_recovery_tier ?? "reproduced_archive"} />
              <button type="button" className="btn btn-xs" onClick={() => go("radio")}>
                Inspect Radio Drill-Down →
              </button>
            </div>
          </li>
        </ul>
      </section>

      {/* 2c - "Try It With Your Agent" 1-click copyable prompts */}
      <AgentPromptGrid onOpenQueue={() => go("queue")} />

      {/* 3 - how the desk works, compact */}
      <section className="how" aria-label="how the desk works">
        <article>
          <h3>Strict provenance</h3>
          <p className="how-badges">
            <TierBadge tier="published_catalog" /> <TierBadge tier="reproduced_archive" /> <TierBadge tier="illustrative_calibration" />
          </p>
          <p className="small">
            Every dataset declares its tier. Illustrative inputs are drawn dashed amber and are held out of the verified headline unless you opt in. Tier-3
            monoculture hypotheses are quarantined with no empirical score
            {nQuarantined !== null ? <span className="num"> — {nQuarantined} quarantined in this run</span> : null}.
          </p>
        </article>
        <article>
          <h3>Adversarial self-auditing</h3>
          <p className="small">
            The desk attacks its own result: zero-emission invariance, explicit 2D-vs-3D geometry, double-counting of beam-sharing pointings, and catalog-error
            audits such as the HIP 1692 distance revision
            {adv.data ? <span className="num"> — {facts.nFindings} checks in the latest receipt</span> : null}.
          </p>
        </article>
        <article>
          <h3>Active experiment queue (BOED)</h3>
          <p className="small">
            Tier-1 archival jobs are ranked by expected information gain per hour; Tier-0 compute sweeps add no sky photons (0 bits by construction) and are ranked
            by diagnostic priority, with seeded, byte-for-byte replay.
          </p>
        </article>
      </section>

      {/* 4 - guided entry doors */}
      <section aria-label="start here">
        <p className="eyebrow">Start here</p>
        <div className="doors">
          <button className="door" onClick={() => go("macro")}>
            <span className="door-q">Can real survey data tell frequent, slow expanders from rare, fast ones?</span>
            <span className="door-to">
              Macro Desk <span className="door-arrow">→</span>
            </span>
          </button>
          <div className="door door-split">
            <span className="door-q">Which stars were actually searched, and could a "Dyson sphere" just be a background galaxy?</span>
            <span className="door-links">
              <button className="btn btn-xs" onClick={() => go("radio")}>
                Radio drill-down →
              </button>
              <button className="btn btn-xs" onClick={() => go("infrared")}>
                Infrared drill-down →
              </button>
            </span>
          </div>
          <button className="door" onClick={() => go("adversary")}>
            <span className="door-q">Where does this analysis break, and which ideas can no data test at all?</span>
            <span className="door-to">
              Adversary &amp; Quarantine <span className="door-arrow">→</span>
            </span>
          </button>
          <button className="door" onClick={() => go("queue")}>
            <span className="door-q">Which experiment would shrink our ignorance the most, per hour of work?</span>
            <span className="door-to">
              Action Queue <span className="door-arrow">→</span>
            </span>
          </button>
          <button className="door" data-door="contributions" onClick={() => go("contributions")}>
            <span className="door-q">Who ran which experiment, how was it checked, and how is the work credited?</span>
            <span className="door-to">
              Contributions &amp; Provenance <span className="door-arrow">→</span>
            </span>
          </button>
        </div>
      </section>
    </div>
  );
}
