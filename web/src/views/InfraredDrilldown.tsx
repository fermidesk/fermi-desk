import { useState } from "react";
import {
  get,
  post,
  type CompareRequest,
  type CompareResponse,
  type FalseAlarm,
  type Gate2,
  type IrDrill,
  type LargeNCampaign,
  type UnwiseGate,
  type UnwiseScreenName,
} from "../api";
import { FlipStrip } from "../components/charts/FlipStrip";
import { PsfCrossSection } from "../components/charts/PsfCrossSection";
import { Command, Control, Disclosure, ErrorBox, Hash, HelpPopover, Loading, Metric, Panel, ScrollTable, SegOptions, SubTabs, TabPanel, TierBadge, useApi } from "../components/ui";
import { INFRARED_TABS, INFRARED_TABS_HELP, type InfraredTab } from "../lib/disclosure";
import { FLOOR_VIEW_CONTROL, floorViewCaption, type FloorView } from "../lib/controls";
import {
  SIGMA_KEYS,
  campaignRows,
  campaignTitle,
  fmtFalseAlarm,
  fmtFloor,
  fmtInt,
  fmtInterval,
  fmtRatePct,
  lockedFloor,
  twoEffects,
  unpairedNote,
} from "../lib/largeN";
import { CANDIDATE_D_OFFSET_ARCSEC, bracketPoints, flipPairs, overlapAtCentre, psfSources } from "../lib/psf";
import { cellColor, fmtNum, fmtPct } from "../lib/format";
import {
  SCREEN_LABEL,
  SCREEN_ORDER,
  SOURCE_LABEL,
  SOURCE_TIER,
  defaultSource,
  kOverN,
  matchedControl,
  type HeatSource,
} from "../lib/gate2";
import {
  HEAT_SOURCES,
  LEGACY_SCREENS,
  LEGACY_SCREEN_ENUM,
  LEGACY_SCREEN_LABEL,
  SCREEN_CONTROL_LABEL,
  SOURCE_CONTROL_LABEL,
  SOURCE_ENUM,
  UNWISE_HEAT_SCREENS,
  UNWISE_SCREEN_LABEL,
  comparisonRows,
  conformalLevel,
  fmtRate,
  freezeLeadSeconds,
  lag1Text,
  legacyCounterpart,
  legacyScreenCaption,
  likeForLikeStatement,
  overlapStatement,
  psfRows,
  resolveSource,
  screenHelp,
  sourceAvailable,
  sourceCaption,
  sourceHelp,
  unwiseCounterpart,
  unwiseScreenCaption,
  type ComparisonCell,
  type LegacyScreen,
} from "../lib/unwise";

const LEGACY = "legacy_baseline";
const MEASURED = "measured_reproduced_archive";
const SCEN = {
  suazo: "suazo_2024_subsample_convention",
  zack: "zackrisson_2026_full_sample_critique",
} as const;

export function InfraredDrilldown({ seed }: { seed: number }) {
  const { data, error, loading } = useApi(() => get<IrDrill>(`/api/infrared/drilldown?seed=${seed}`), [seed]);
  const [tab, setTab] = useState<InfraredTab>("psf");
  if (error) return <ErrorBox error={error} />;
  if (loading || !data) return <Loading what={`IR blend-recovery grids (seed ${seed})`} />;
  const r = data.results;
  const meas = r.registration_floors.find((f) => f.label === MEASURED) ?? null;
  const leg = r.registration_floors.find((f) => f.label === LEGACY) ?? null;
  const campaign = r.large_n_control_campaign;
  const locked = campaign ? lockedFloor(campaign) : null;
  const fa3 = locked?.large_n.false_alarm["3"] ?? null;
  const psf = psfSources(r);
  const atlas = psf.find((x) => x.key === "atlas");
  const unwise = psf.find((x) => x.key === "unwise");
  return (
    <div className="view">
      <p className="eyebrow">
        Infrared drill-down · Project Hephaistos · seed <span className="num">{data.rng_seed}</span> · results{" "}
        <Hash sha={data.results_sha256} />
      </p>
      <div className="metric-strip" aria-label="infrared summary">
        <Metric
          data="floor"
          label="W3 centroid registration floor"
          value={meas ? `σ_sys = ${meas.sigma_sys_arcsec.toFixed(3)}″` : "—"}
          takeaway={meas ? `measured on archive controls${leg ? ` · legacy baseline ${leg.sigma_sys_arcsec.toFixed(3)}″` : ""}` : "no measured floor is pinned; only the legacy floor is shown"}
          extra={meas ? <TierBadge tier={meas.data_tier} /> : null}
        />
        <Metric
          data="large-n"
          label={
            <>
              Large-N 3<span className="nocase">σ</span> centroid false alarms
            </>
          }
          value={fa3 ? fmtFalseAlarm(fa3) : "—"}
          takeaway={
            fa3
              ? `${fmtInterval(fa3.clopper_pearson_95)} 95% CP at the locked floor (never refitted)${typeof fa3.excess_ratio === "number" ? ` · ${fa3.excess_ratio.toFixed(1)}× the nominal ${fmtRatePct(fa3.nominal_false_alarm)}` : ""}`
              : "no large-N campaign is pinned"
          }
          extra={campaign ? <TierBadge tier={campaign.data_tier} /> : null}
        />
        <Metric
          data="psf"
          label="W3 PSF width (FWHM)"
          value={atlas && unwise ? `${atlas.fwhmArcsec.toFixed(2)}″ → ${unwise.fwhmArcsec.toFixed(2)}″` : atlas ? `${atlas.fwhmArcsec.toFixed(2)}″` : "—"}
          takeaway={
            unwise
              ? `${atlas ? "smoothed Atlas → unsmoothed unWISE · " : ""}a source ${CANDIDATE_D_OFFSET_ARCSEC.toFixed(0)}″ off-star still puts ${(100 * overlapAtCentre(CANDIDATE_D_OFFSET_ARCSEC, unwise.fwhmArcsec)).toFixed(0)}% of its peak on the star`
              : "empirical PSF of the pinned W3 cutouts"
          }
          extra={unwise?.tier ? <TierBadge tier={unwise.tier} /> : atlas?.tier ? <TierBadge tier={atlas.tier} /> : null}
        />
      </div>
      <SubTabs label="Infrared section" idPrefix="infrared" tabs={INFRARED_TABS} value={tab} onChange={setTab} help={INFRARED_TABS_HELP} />
      <TabPanel idPrefix="infrared" value={tab}>
        {tab === "psf" ? (
          <>
            <PsfPanel d={data} />
            <AnchorCard d={data} />
            <HeatmapPanel d={data} />
            <FlipPanel d={data} seed={seed} />
          </>
        ) : null}
        {tab === "large_n" ? (
          <>
            <LargeNPanel c={campaign} />
            <CalibrationCard d={data} />
          </>
        ) : null}
        {tab === "gate2" ? (
          <>
            <UnwiseComparisonPanel d={data} />
            <MatchedControlCard d={data} />
          </>
        ) : null}
      </TabPanel>
    </div>
  );
}

function Fa({ label, fa, note }: { label: string; fa: FalseAlarm; note?: string }) {
  return (
    <div className="fa">
      <p className="eyebrow">{label}</p>
      <p className="stat-big num">
        {fa.n_flagged}/{fa.n_stars}
      </p>
      <p className="num small">
        95% CP [{fmtPct(fa.clopper_pearson_95[0])}, {fmtPct(fa.clopper_pearson_95[1])}]
        {fa.ks_rayleigh_p_value !== null ? ` · KS p = ${fmtNum(fa.ks_rayleigh_p_value, 2)}` : ""}
        {fa.binomial_p_at_least_k_given_nominal !== null && fa.n_flagged > 0
          ? ` · P(≥k | nominal) = ${fmtNum(fa.binomial_p_at_least_k_given_nominal, 2)}`
          : ""}
      </p>
      {note ? <p className="muted small">{note}</p> : null}
    </div>
  );
}

function CalibrationCard({ d }: { d: IrDrill }) {
  const r = d.results;
  const b = r.small_sample_false_alarm_bounds;
  const ce = r.control_experiment;
  const floors = Object.fromEntries(r.registration_floors.map((f) => [f.label, f]));
  const meas = floors[MEASURED];
  const leg = floors[LEGACY];
  if (!b || !ce || !meas) {
    return (
      <Panel title="Empirical calibration">
        <p className="muted">No measured sigma_sys calibration is pinned; only the legacy floor is shown.</p>
      </Panel>
    );
  }
  return (
    <Panel
      title="Live empirical calibration — AllWISE W3 centroid registration floor"
      aside={<TierBadge tier="reproduced_archive" />}
      className="panel-archive"
    >
      <div className="cal-head">
        <div>
          <p className="eyebrow">measured floor (calibration half, n = {ce.n_calibration})</p>
          <p className="stat-big num">σ_sys = {meas.sigma_sys_arcsec.toFixed(3)}″</p>
          <p className="num small">
            68% bootstrap {meas.interval_68_arcsec ? `${meas.interval_68_arcsec[0].toFixed(3)}–${meas.interval_68_arcsec[1].toFixed(3)}″` : "—"}
          </p>
        </div>
        <div>
          <p className="eyebrow">legacy baseline</p>
          <p className="stat-big num">{leg ? leg.sigma_sys_arcsec.toFixed(3) : "—"}″</p>
          <p className="small">
            Suazo et al. 2024 §4 WISE astrometric precision <TierBadge tier={leg?.data_tier ?? null} />
          </p>
        </div>
        <div>
          <p className="eyebrow">control sample</p>
          <p className="stat-big num">
            {ce.n_controls} stars / {ce.n_patches_with_controls} patches
          </p>
          <p className="small num">
            |b| &gt; {ce.min_abs_b_deg}° · code <Hash sha={ce.code_git_sha} /> · file <Hash sha={ce.file_sha256} />
          </p>
        </div>
      </div>
      <div className="fa-row">
        <Fa label="withheld · measured floor (out-of-sample)" fa={b.withheld_at_measured_floor} />
        <Fa label="calibration half · in-sample tail" fa={b.calibration_in_sample_tail} note="tail hint, not a test" />
        <Fa label="withheld · legacy 0.5″ floor" fa={b.withheld_at_legacy_floor} />
        <Fa label="withheld · no floor" fa={b.withheld_with_no_floor} note="why a floor is needed" />
      </div>
      <p className="statement">{b.statement}</p>
      <div className="caveat">
        <b>Atlas smoothing caveat.</b> {r.atlas_smoothing_caveat}
      </div>
      <details>
        <summary>Patch breakdown ({ce.patches.length} patches)</summary>
        <ScrollTable className="tbl tbl-compact">
          <thead>
            <tr>
              <th>patch</th>
              <th className="r">l [°]</th>
              <th className="r">b [°]</th>
              <th className="r">measured</th>
              <th className="r">cal / withheld</th>
              <th className="r">rejected (Gaia neighbour &lt; 15″)</th>
            </tr>
          </thead>
          <tbody>
            {ce.patches.map((p) => (
              <tr key={p.patch_id}>
                <td>{p.patch_id}</td>
                <td className="r num">{p.l_deg.toFixed(2)}</td>
                <td className="r num">{p.b_deg.toFixed(2)}</td>
                <td className="r num">{p.measured_controls}</td>
                <td className="r num">
                  {p.n_calibration} / {p.n_withheld}
                </td>
                <td className="r num">{p.rejected_gaia_neighbour_within_15arcsec}</td>
              </tr>
            ))}
          </tbody>
        </ScrollTable>
      </details>
    </Panel>
  );
}

/**
 * v0.2.3b: the promoted large-N W3 centroid false-alarm campaign (reproduced_archive, cyan).
 * Every number is read from `results.large_n_control_campaign`; the locked Gate #1 floor is
 * shown as the threshold it is and is never refitted here.
 */
function LargeNPanel({ c }: { c: LargeNCampaign | null }) {
  if (!c) {
    return (
      <Panel title="Large-N Independent Control Campaign">
        <p className="muted">No large-N false-alarm artifact is pinned in the IR survey.</p>
      </Panel>
    );
  }
  const rows = campaignRows(c);
  const effects = twoEffects(c);
  const fresh = c.gate1_comparison.fresh_sigma_sys.large_n_in_sample_floor;
  const locked = lockedFloor(c);
  const primary = rows.find((r) => r.primary);
  const fa3 = locked?.large_n.false_alarm["3"];
  const nGate1 = locked?.gate1_withheld.n_stars ?? null;
  return (
    <Panel title={campaignTitle(c)} aside={<TierBadge tier={c.data_tier} />} className="panel-archive">
      <p className="statement">
        Does the centroid screen's false-alarm rate, tested on {fmtInt(nGate1)} withheld stars in Gate #1, hold on a sample
        {nGate1 ? ` ${Math.round(c.n_withheld / nGate1)} times` : ""} larger? At the locked floor <b className="num">{fmtFloor(c.locked_sigma_sys_arcsec)}</b>{" "}
        (never refitted) the 3σ screen flags <b className="num">{primary?.levels["3"].text ?? "—"}</b>{" "}
        <span className="num">{primary?.levels["3"].interval}</span> of clean, isolated stars
        {fa3 && typeof fa3.excess_ratio === "number" ? (
          <>
            {" "}
            — <span className="num">{fa3.excess_ratio.toFixed(1)}</span> times the nominal <span className="num">{fmtRatePct(fa3.nominal_false_alarm)}</span>
          </>
        ) : null}
        . A negative result for the screen, reported as measured.
      </p>
      {primary ? (
        <div className="gaia-stats ln-cards">
          {SIGMA_KEYS.map((k) => (
            <div key={k} className={k === "3" ? "stat-card stat-canonical" : "stat-card"} data-stat={`large-n-${k}sigma`}>
              <p className="eyebrow">
                {k}
                <span className="nocase">σ</span> false alarms · locked floor
              </p>
              <p className="stat-big num">{primary.levels[k].text}</p>
              <p className="small muted num">95% CP {primary.levels[k].interval}</p>
            </div>
          ))}
        </div>
      ) : null}
      {effects ? (
        <>
          <p className="eyebrow">Two separate effects, in plain English</p>
          <div className="effects">
            <div className="effect" data-effect="bulk">
              <p>
                <b>1 · The core is wider.</b>
              </p>
              <p>{effects.bulk}</p>
            </div>
            <div className="effect" data-effect="tail">
              <p>
                <b>2 · A tail no floor removes.</b>
              </p>
              <p>{effects.tail}</p>
            </div>
          </div>
        </>
      ) : null}
      <p className="caveat small">{c.tier_note}</p>
      <Disclosure
        data="large-n-floors"
        summary={
          <>
            Inspect every floor × sample <span className="muted small">· locked, legacy and zero floors on Gate #1 and the large-N sample, plus the in-sample diagnostic</span>
          </>
        }
      >
        <div className="scroll-x">
          <table className="tbl tbl-compact ln-table" data-table="large-n">
            <thead>
              <tr>
                <th>registration floor σ_sys</th>
                <th>sample</th>
                <th className="r">3σ false alarms</th>
                <th className="r">4σ</th>
                <th className="r">5σ</th>
                <th className="r">Rayleigh KS p</th>
                <th className="r">largest r / σ</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={`${r.floor}-${r.sample}`} className={`${r.primary ? "ln-primary" : ""} ${r.sample === "gate1_withheld" ? "ln-group" : ""}`} data-floor={r.floor} data-sample={r.sample}>
                  <td className="num">
                    {r.sample === "gate1_withheld" ? (
                      <>
                        <b>{fmtFloor(r.sigmaSysArcsec)}</b> <span className="muted small">{r.floorLabel}</span>
                      </>
                    ) : null}
                  </td>
                  <td className="num">{r.sampleLabel}</td>
                  <td className="r num">
                    {r.levels["3"].text} <span className="ln-ci">{r.levels["3"].interval}</span>
                  </td>
                  <td className="r num" title={`95% CP ${r.levels["4"].interval}`}>
                    {r.levels["4"].count}
                  </td>
                  <td className="r num" title={`95% CP ${r.levels["5"].interval}`}>
                    {r.levels["5"].count}
                  </td>
                  <td className="r num">{r.ksP}</td>
                  <td className="r num">{r.maxOffset}</td>
                </tr>
              ))}
              <tr className="ln-group" data-floor="fresh_diagnostic">
                <td className="num">
                  <b>{fmtFloor(fresh.sigma_sys_arcsec)}</b> <span className="warn small">DIAGNOSTIC — fitted on these same stars, never a threshold</span>
                </td>
                <td className="num">Large-N · n = {fmtInt(fresh.n_stars)} · in sample</td>
                {SIGMA_KEYS.map((k) => (
                  <td key={k} className="r num muted">
                    {fmtInt(fresh.false_alarm[k].n_flagged)}/{fmtInt(fresh.false_alarm[k].n_stars)}
                  </td>
                ))}
                <td className="r num muted">{fresh.ks_rayleigh_p_value === null ? "—" : Number(fresh.ks_rayleigh_p_value.toPrecision(3))}</td>
                <td className="r num muted">{fresh.max_normalized_offset.toFixed(2)}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="muted small">
          Brackets are exact 95% Clopper–Pearson intervals; hover the 4σ / 5σ counts for theirs. “r / σ” is the centroid offset divided by its total error;
          a clean sample follows a Rayleigh distribution, whose largest value among {fmtInt(c.n_withheld)} draws has a median of{" "}
          {locked ? locked.large_n.rayleigh_expected_quantiles.max.toFixed(2) : "—"}.
        </p>
        <p className="small">{unpairedNote(c)}</p>
      </Disclosure>
      <Disclosure data="large-n-provenance" summary="Show CLI steps & digests">
        <p className="small num">
          <b>Provenance.</b> pinned SHA-256 <Hash sha={c.file_sha256} n={16} /> · code <Hash sha={c.code_git_sha} n={12} /> · rule{" "}
          <span className="num">{c.rule_version}</span> · locked floor file <Hash sha={c.locked_sigma_sys_sha256} n={12} /> · {fmtInt(c.n_patches)} patches at |b| ≥{" "}
          {c.min_abs_b_deg.toFixed(2)}° · shares {fmtInt(c.n_shared_with_gate1)} stars with Gate #1 and {fmtInt(c.n_shared_with_unwise)} with the unWISE sample ·
          archive window {c.query_window_utc[0]?.slice(0, 19)}Z to {c.query_window_utc[1]?.slice(0, 19)}Z
        </p>
        <Command text="uv run fermi-desk ir-drilldown --seed 42" />
      </Disclosure>
      <details>
        <summary>Caveats ({c.caveats.length})</summary>
        <ul className="small">
          {c.caveats.map((cv) => (
            <li key={cv}>{cv}</li>
          ))}
        </ul>
      </details>
    </Panel>
  );
}

type Screen = "centroid" | "image";
const FLOOR_VIEWS: readonly FloorView[] = ["measured", "legacy", "delta"];

function HeatmapPanel({ d }: { d: IrDrill }) {
  const r = d.results;
  const gate = r.real_fits_gate2;
  const unwise = r.unwise_w3_gate;
  const [requested, setRequested] = useState<HeatSource>(defaultSource(gate));
  const [screen, setScreen] = useState<Screen>("centroid");
  const [unwiseScreen, setUnwiseScreen] = useState<UnwiseScreenName>("centroid_locked");
  const [floor, setFloor] = useState<FloorView>(r.floor_shift ? "measured" : "legacy");
  // A source whose artifact is not pinned falls back to the synthetic grid (never to another archive).
  const src = resolveSource(requested, gate, unwise);
  const real = src === "real";
  const synGrid = (r.by_floor[MEASURED] ?? r.by_floor[LEGACY]!).grid;
  const ctx = {
    gate2: gate,
    unwise,
    synthetic: { psfFwhmArcsec: synGrid.spec.psf_fwhm_arcsec, snr: synGrid.spec.snr, nTrials: synGrid.n_trials_per_cell },
  };
  // Keep the same rule selected across sources where one exists (GLS / conformal are unWISE-only).
  const pickSource = (next: HeatSource) => {
    if (next === "unwise" && src !== "unwise") setUnwiseScreen(unwiseCounterpart(screen));
    if (next !== "unwise" && src === "unwise") setScreen(legacyCounterpart(unwiseScreen));
    setRequested(next);
  };
  return (
    <Panel
      title="Blend-recovery heatmap — P(blend flagged)"
      aside={<TierBadge tier={SOURCE_TIER[src]} label={SOURCE_LABEL[src]} />}
      className={src === "synthetic" ? "panel-illustrative" : "panel-archive"}
    >
      <div className="controls controls-inline controls-grid">
        <div className="ctl ctl-wide ctl-full">
          <span className="ctl-label">
            {SOURCE_CONTROL_LABEL} <HelpPopover label="the three image sources" {...sourceHelp(unwise, gate)} />
          </span>
          <div className="seg seg-tall" role="radiogroup" aria-label={SOURCE_CONTROL_LABEL}>
            {HEAT_SOURCES.map((s) => (
              <button
                key={s}
                role="radio"
                aria-checked={s === src}
                className={s === src ? "on" : ""}
                disabled={!sourceAvailable(s, gate, unwise)}
                onClick={() => pickSource(s)}
              >
                <span className="seg-plain">{SOURCE_LABEL[s]}</span>
                <span className="seg-enum">{SOURCE_ENUM[s]}</span>
              </button>
            ))}
          </div>
          <span className="ctl-caption" aria-live="polite">
            {sourceCaption(src, ctx)}
          </span>
        </div>
        <div className="ctl ctl-wide ctl-full">
          <span className="ctl-label">
            {SCREEN_CONTROL_LABEL} <HelpPopover label="the blend screens" {...screenHelp(unwise)} />
          </span>
          <div className="seg seg-tall" role="radiogroup" aria-label={SCREEN_CONTROL_LABEL}>
            {src === "unwise"
              ? UNWISE_HEAT_SCREENS.map((s) => (
                  <button
                    key={s}
                    role="radio"
                    aria-checked={s === unwiseScreen}
                    className={s === unwiseScreen ? "on" : ""}
                    onClick={() => setUnwiseScreen(s)}
                  >
                    <span className="seg-plain">{UNWISE_SCREEN_LABEL[s]}</span>
                    <span className="seg-enum">{s}</span>
                  </button>
                ))
              : LEGACY_SCREENS.map((s: LegacyScreen) => (
                  <button
                    key={s}
                    role="radio"
                    aria-checked={s === screen}
                    className={s === screen ? "on" : ""}
                    onClick={() => setScreen(s)}
                  >
                    <span className="seg-plain">{LEGACY_SCREEN_LABEL[s]}</span>
                    <span className="seg-enum">{LEGACY_SCREEN_ENUM[s]}</span>
                  </button>
                ))}
          </div>
          <span className="ctl-caption" aria-live="polite">
            {src === "unwise" && unwise ? unwiseScreenCaption(unwise, unwiseScreen) : legacyScreenCaption(screen, real ? "real" : "synthetic")}
          </span>
        </div>
        {src === "synthetic" ? (
          <Control
            label={FLOOR_VIEW_CONTROL.label}
            help={FLOOR_VIEW_CONTROL.help}
            caption={floorViewCaption(floor, r.by_floor[MEASURED]?.registration_floor.sigma_sys_arcsec, r.by_floor[LEGACY]?.registration_floor.sigma_sys_arcsec)}
            full
          >
            <SegOptions
              label={FLOOR_VIEW_CONTROL.label}
              value={floor}
              options={FLOOR_VIEWS}
              labels={FLOOR_VIEW_CONTROL.options}
              onChange={setFloor}
              isDisabled={(v) => v !== "legacy" && !r.floor_shift}
            />
          </Control>
        ) : null}
      </div>
      {src === "unwise" && unwise ? (
        <UnwiseGrid g={unwise} screen={unwiseScreen} />
      ) : real && gate ? (
        <RealGrid g={gate} screen={screen} />
      ) : (
        <SyntheticGrid d={d} screen={screen} floor={floor} />
      )}
    </Panel>
  );
}

/** Arm A recovery grid of one frozen unWISE screen (withheld real cutouts, reproduced_archive). */
function UnwiseGrid({ g, screen }: { g: UnwiseGate; screen: UnwiseScreenName }) {
  const s = g.screens[screen];
  const cal = g.calibration_false_alarm_in_sample[screen];
  const level = conformalLevel(g);
  return (
    <>
      <HeatTable
        seps={g.separations_arcsec}
        fracs={g.flux_fractions}
        values={s.arm_a_blend_recovery}
        mode="prob"
        title={(i, j) => {
          const cp = s.arm_a_clopper_pearson_95[i]?.[j];
          const cpText = cp ? ` (95% CP ${fmtPct(cp[0])}–${fmtPct(cp[1])})` : "";
          return `θ=${g.separations_arcsec[i]}″ f_bg=${g.flux_fractions[j]}: ${kOverN(s.arm_a_k[i]?.[j], s.n_stars)} flagged${cpText}`;
        }}
      />
      <p className="muted small num">
        Arm A off-center injections into {s.n_stars} withheld unWISE W3 cutouts (one seeded azimuth per star and cell; exact 95%
        intervals on hover) · empirical unWISE PSF FWHM {g.empirical_psf.fwhm_gaussian_arcsec.toFixed(2)}″ (nominal{" "}
        {g.empirical_psf.nominal_fwhm_arcsec}″) on {g.empirical_psf.pixel_scale_arcsec}″ pixels · frozen on {g.n_calibration}{" "}
        calibration stars · conformal level {level.text}
        {level.fallback ? ` (fallback: ${fmtPct(level.requested)} was requested)` : ""} · calibration in-sample false alarm{" "}
        {cal ? `${cal.k}/${cal.n}` : "—"} · withheld null false alarm {fmtRate(s.null_false_alarm)} (95% CP ≤{" "}
        {fmtPct(s.null_false_alarm.clopper_pearson_95[1])}) · blend survival within 3.25″{" "}
        <b>{s.blend_survival_within_3p25_arcsec.toFixed(3)}</b> · file <Hash sha={g.file_sha256} /> · code <Hash sha={g.code_git_sha} />
      </p>
    </>
  );
}

function CmpCells({ cell, n, illustrative = false }: { cell: ComparisonCell | null; n: 2 | 3; illustrative?: boolean }) {
  const edge = illustrative ? "cmp-edge cmp-illustrative" : "cmp-edge";
  if (!cell) {
    return (
      <td colSpan={n} className={`muted small ${edge}`} title="This source never applied this rule; the cell is empty by construction.">
        — no counterpart
      </td>
    );
  }
  return (
    <>
      <td className={`r num ${edge}`} title={cell.nullFaNote}>
        {cell.nullFa}
        <br />
        <span className="muted small">{cell.nullFaBelow}</span>
      </td>
      <td className={illustrative ? "r num cmp-illustrative" : "r num"}>{fmtPct(cell.survival)}</td>
      {n === 3 ? (
        <td className="r num" title={cell.armBNote ?? ""}>
          {cell.armB ?? "—"}
          <br />
          <span className="muted small">{cell.armBBelow ?? ""}</span>
        </td>
      ) : null}
    </>
  );
}

/**
 * V8a: the measured W3 PSF widths and the 1D cross-section, the physics behind every blend
 * screen below. Widths are read from the unWISE comparison payload (reproduced_archive).
 */
function PsfPanel({ d }: { d: IrDrill }) {
  const g = d.results.unwise_w3_gate;
  if (!g) {
    return (
      <Panel title="W3 PSF width and cross-section">
        <p className="muted">No unWISE W3 gate result is pinned in the IR survey, so no measured PSF comparison is available.</p>
      </Panel>
    );
  }
  const c = g.comparison;
  const psf = psfRows(c);
  const widest = Math.max(...psf.map((x) => x.fwhmArcsec));
  return (
    <Panel title="Why a 1″ galaxy hides inside the W3 PSF" aside={<TierBadge tier={g.data_tier} />} className="panel-archive">
      <p className="eyebrow">Empirical W3 PSF width (FWHM of a Gaussian fit to the stacked calibration stars)</p>
      <ScrollTable className="tbl tbl-compact cmp-psf">
        <tbody>
          {psf.map((x) => (
            <tr key={x.key}>
              <td>
                {x.label} {x.tier ? <TierBadge tier={x.tier} /> : <span className="muted small">reference value</span>}
              </td>
              <td className="r num">
                <b>{x.fwhmArcsec.toFixed(2)}″</b>
              </td>
              <td className="num small muted">{x.key === "nominal" ? "1.00 ×" : `${x.ratioToNominal.toFixed(2)} × nominal`}</td>
              <td className="cmp-bar-cell" aria-hidden="true">
                <div className={x.tier ? "cmp-bar cmp-bar-archive" : "cmp-bar"} style={{ width: `${(100 * x.fwhmArcsec) / widest}%` }} />
              </td>
              <td className="small muted">{x.detail}</td>
            </tr>
          ))}
        </tbody>
      </ScrollTable>
      <PsfCrossSection sources={psfSources(d.results)} blendLimitArcsec={c.max_separation_arcsec} />
    </Panel>
  );
}

/**
 * AllWISE Atlas (Gate #2) vs unsmoothed unWISE W3 (fresh split), with the synthetic grid in
 * its own amber column group. Native HTML / CSS only; every number is read from the payload.
 */
function UnwiseComparisonPanel({ d }: { d: IrDrill }) {
  const g = d.results.unwise_w3_gate;
  if (!g) {
    return (
      <Panel title="AllWISE Atlas vs. Unsmoothed unWISE W3 Comparison">
        <p className="muted">No unWISE W3 gate result is pinned in the IR survey.</p>
      </Panel>
    );
  }
  const c = g.comparison;
  const p = c.provenance;
  const rows = comparisonRows(c);
  const level = conformalLevel(g);
  const statement = likeForLikeStatement(c);
  const src = c.sources;
  return (
    <Panel
      title="AllWISE Atlas vs. Unsmoothed unWISE W3 Comparison"
      aside={<TierBadge tier={g.data_tier} />}
      className="panel-archive"
    >
      {statement ? <p className="statement">{statement}</p> : null}
      <p className="muted small num">
        Stars: unWISE {src.unwise_w3.n_calibration} calibration / {src.unwise_w3.n_withheld} withheld
        {src.allwise_atlas_gate2
          ? ` · Atlas ${src.allwise_atlas_gate2.n_calibration} calibration / ${src.allwise_atlas_gate2.n_withheld} withheld`
          : ""}{" "}
        · pixel-noise lag-1 correlation (x / y): unWISE {lag1Text(src.unwise_w3.pixel_covariance_lag1_correlation)}, Atlas{" "}
        {src.allwise_atlas_gate2?.pixel_covariance_lag1_correlation ? lag1Text(src.allwise_atlas_gate2.pixel_covariance_lag1_correlation) : "not measured"}
      </p>

      <p className="eyebrow">
        2 × 2 image screens and both centroid floors — withheld stars only, blends within {c.max_separation_arcsec}″
      </p>
      <div className="scroll-x">
        <table className="tbl tbl-compact cmp-table">
          <thead>
            <tr>
              <th rowSpan={2}>screen</th>
              <th rowSpan={2}>frozen cutoff</th>
              <th colSpan={3} className="cmp-edge">
                {SOURCE_LABEL.unwise} <TierBadge tier={src.unwise_w3.data_tier} />
              </th>
              <th colSpan={3} className="cmp-edge">
                {SOURCE_LABEL.real} {src.allwise_atlas_gate2 ? <TierBadge tier={src.allwise_atlas_gate2.data_tier} /> : null}
              </th>
              <th colSpan={2} className="cmp-edge cmp-illustrative">
                {SOURCE_LABEL.synthetic} <TierBadge tier={src.synthetic_gaussian.data_tier} />
              </th>
            </tr>
            <tr>
              <th className="r cmp-edge">null false alarm</th>
              <th className="r">blends surviving</th>
              <th className="r">centered excess rejected</th>
              <th className="r cmp-edge">null false alarm</th>
              <th className="r">blends surviving</th>
              <th className="r">centered excess rejected</th>
              <th className="r cmp-edge cmp-illustrative">null false alarm</th>
              <th className="r cmp-illustrative">blends surviving</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.screen} className={row.kind === "centroid" ? "cmp-centroid" : ""}>
                <td>
                  {row.label}
                  <br />
                  <span className="seg-enum">{row.screen}</span>
                </td>
                <td className="num small">
                  {row.frozen.split(" · ").map((part) => (
                    <div key={part}>{part}</div>
                  ))}
                </td>
                <CmpCells cell={row.unwise} n={3} />
                <CmpCells cell={row.atlas} n={3} />
                <CmpCells cell={row.synthetic} n={2} illustrative />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted small">
        "Null false alarm" = clean stars wrongly flagged (lower is better). "Blends surviving" = Arm A blends within{" "}
        {c.max_separation_arcsec}″ the screen misses (lower is better). "Centered excess rejected" = Arm B, a genuine on-star excess
        wrongly flagged (lower is better). The range under each archive rate is its exact 95% Clopper–Pearson interval. {c.note}
      </p>
      <p className="small num">
        <b>Centroid floors.</b> Locked Gate #1 σ_sys = {g.locked_sigma_sys_arcsec.toFixed(4)}″ (never overwritten) · fresh |b| &gt; 30°
        σ_sys = {g.fresh_sigma_sys.sigma_sys_arcsec.toFixed(4)}″ ({g.fresh_sigma_sys.primary_estimator}, {g.fresh_sigma_sys.n_stars}{" "}
        calibration stars). <b>Conformal level.</b> {level.text}
        {level.fallback ? ` — v0.2.2-R3 fallback (${fmtPct(level.requested)} requested)` : ` (requested ≤ ${fmtPct(level.requested)})`}.
      </p>
      <Disclosure data="unwise-provenance" summary="Show digests & provenance">
        <p className="small num">
          <b>Provenance.</b> code <Hash sha={p.code_git_sha} n={12} /> · pinned SHA-256 <Hash sha={p.file_sha256} n={16} /> ·{" "}
          {overlapStatement(p)} (<Hash sha={p.disjoint_from_gate1_sha256} />) · {p.n_patches} patches, min |b| {p.min_abs_b_deg.toFixed(2)}°
          · frozen {p.frozen_at_utc}, {freezeLeadSeconds(p).toFixed(1)} s before the first withheld fetch · rule{" "}
          <span className="num">{p.rule_version}</span>
        </p>
      </Disclosure>
      <details>
        <summary>Caveats ({g.caveats.length})</summary>
        <ul className="small">
          {g.caveats.map((cv) => (
            <li key={cv}>{cv}</li>
          ))}
        </ul>
      </details>
    </Panel>
  );
}

function HeatTable({
  seps,
  fracs,
  values,
  mode,
  title,
}: {
  seps: number[];
  fracs: number[];
  values: number[][];
  mode: "prob" | "delta";
  title: (i: number, j: number) => string;
}) {
  return (
    <div className="scroll-x">
      <table className="heat">
        <thead>
          <tr>
            <th>θ \ f_bg</th>
            {fracs.map((f) => (
              <th key={f} className="num">
                {f.toFixed(1)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {seps.map((th, i) => (
            <tr key={th}>
              <th className="num">{th.toFixed(1)}″</th>
              {(values[i] ?? []).map((v, j) => (
                <td key={j} className="num" style={{ background: cellColor(v, mode) }} title={title(i, j)}>
                  {mode === "delta" ? (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(3) : v.toFixed(3)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RealGrid({ g, screen }: { g: Gate2; screen: Screen }) {
  const s = g.screens[screen];
  const fz = g.frozen_screens;
  const cal = fz.calibration_false_alarm_in_sample[screen];
  return (
    <>
      <HeatTable
        seps={g.separations_arcsec}
        fracs={g.flux_fractions}
        values={s.arm_a_blend_recovery}
        mode="prob"
        title={(i, j) => {
          const cp = s.arm_a_clopper_pearson_95[i]?.[j];
          const cpText = cp ? ` (95% CP ${fmtPct(cp[0])}–${fmtPct(cp[1])})` : "";
          return `θ=${g.separations_arcsec[i]}″ f_bg=${g.flux_fractions[j]}: ${kOverN(s.arm_a_k[i]?.[j], s.n_stars)} flagged${cpText}`;
        }}
      />
      <p className="muted small num">
        Arm A off-center injections into {s.n_stars} withheld real cutouts (one seeded azimuth per star and cell; exact 95%
        intervals on hover) · empirical Atlas PSF FWHM {g.empirical_psf.fwhm_gaussian_arcsec.toFixed(2)}″ (nominal{" "}
        {g.empirical_psf.nominal_fwhm_arcsec}″) · frozen on {g.n_calibration} calibration stars:{" "}
        {screen === "centroid"
          ? `offset > ${fz.centroid_multiplier.toFixed(2)} × hypot(σ_stat, ${g.locked_sigma_sys_arcsec.toFixed(4)}″)`
          : `Δχ² > ${fz.delta_chi2_threshold.toFixed(2)} (scale ${fz.delta_chi2_scale.toFixed(2)} × χ²₃ tail)`}{" "}
        · calibration in-sample false alarm {cal ? `${cal.k}/${cal.n}` : "—"} · withheld null false alarm{" "}
        {s.null_false_alarm.k}/{s.null_false_alarm.n} (95% CP ≤ {fmtPct(s.null_false_alarm.clopper_pearson_95[1])}) · blend
        survival within 3.25″ <b>{s.blend_survival_within_3p25_arcsec.toFixed(3)}</b> · file <Hash sha={g.file_sha256} /> · code{" "}
        <Hash sha={g.code_git_sha} />
      </p>
    </>
  );
}

function SyntheticGrid({ d, screen, floor }: { d: IrDrill; screen: Screen; floor: FloorView }) {
  const r = d.results;
  const base = r.by_floor[LEGACY]!;
  const grid = (floor === "measured" ? r.by_floor[MEASURED] ?? base : base).grid;
  const key = screen === "centroid" ? "centroid_recovery" : "image_recovery";
  const values: number[][] =
    floor === "delta" && r.floor_shift
      ? screen === "centroid"
        ? r.floor_shift.centroid_recovery_delta
        : r.floor_shift.image_recovery_delta
      : grid[key];
  const mode = floor === "delta" ? "delta" : "prob";
  const fa = screen === "centroid" ? grid.centroid_false_alarm_empirical : grid.image_false_alarm_empirical;
  return (
    <>
      <HeatTable
        seps={grid.separations_arcsec}
        fracs={grid.flux_fractions}
        values={values}
        mode={mode}
        title={(i, j) => `θ=${grid.separations_arcsec[i]}″ f_bg=${grid.flux_fractions[j]}`}
      />
      <p className="muted small num">
        {grid.n_trials_per_cell} injections/cell (MC error ≈ ±{(Math.sqrt(0.25 / grid.n_trials_per_cell)).toFixed(2)} at p = 0.5) · W3 SNR{" "}
        {grid.spec.snr} · simulated blend-free false-alarm rate {fmtNum(fa, 3)} (nominal {grid.spec.false_alarm_nominal}) · both floors use
        the same seed, so deltas reflect σ_sys alone
        {r.floor_shift
          ? ` · mean shift ${screen}: ${fmtNum(screen === "centroid" ? r.floor_shift.centroid_recovery_mean_delta : r.floor_shift.image_recovery_mean_delta, 3)}`
          : ""}
      </p>
    </>
  );
}

function MatchedControlCard({ d }: { d: IrDrill }) {
  const g = d.results.real_fits_gate2;
  const side = d.results.blend_survival_side_by_side;
  if (!g) {
    return (
      <Panel title="Matched Centered-Excess Adversarial Control">
        <p className="muted">No real-FITS Gate #2 result is pinned in the IR survey.</p>
      </Panel>
    );
  }
  return (
    <Panel
      title="Matched Centered-Excess Adversarial Control — Arm A blends vs Arm B centered excess"
      aside={<TierBadge tier={g.data_tier} />}
      className="panel-archive"
    >
      <p className="small">
        The same excess flux is injected into the same {g.n_withheld} withheld real cutouts either off-center (Arm A, a background
        blend) or at θ = 0″ on the star itself (Arm B, what a genuine circumstellar excess looks like). A screen earns its blend
        recall only if it does not also reject the matched centered excess. Arm A here is area-weighted over θ ≤ 3.25″.
      </p>
      <div className="scroll-x">
        <table className="tbl tbl-compact">
          <thead>
            <tr>
              <th>screen</th>
              <th>row</th>
              {g.flux_fractions.map((f) => (
                <th key={f} className="r num">
                  f_bg {f.toFixed(1)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {SCREEN_ORDER.flatMap((name) => {
              const cells = matchedControl(g, name);
              return [
                <tr key={`${name}-a`}>
                  <td rowSpan={3}>
                    {SCREEN_LABEL[name]}
                    {name === "naive_flux_excess" ? <span className="muted small"> — not a proposed screen</span> : null}
                  </td>
                  <td className="small">Arm A blend recovery</td>
                  {cells.map((c) => (
                    <td key={c.fBg} className="r num">
                      {c.armA.toFixed(3)}
                    </td>
                  ))}
                </tr>,
                <tr key={`${name}-b`}>
                  <td className="small">Arm B centered-excess false rejection</td>
                  {cells.map((c) => (
                    <td key={c.fBg} className="r num" title={`95% CP ${fmtPct(c.armBcp[0])}–${fmtPct(c.armBcp[1])}`}>
                      {c.armB.toFixed(3)}{" "}
                      <span className="muted small">
                        ({c.armBk}/{c.n})
                      </span>
                    </td>
                  ))}
                </tr>,
                <tr key={`${name}-n`}>
                  <td className="small">net (A − B)</td>
                  {cells.map((c) => (
                    <td key={c.fBg} className={`r num ${c.net > 0 ? "ok" : "bad"}`}>
                      {(c.net >= 0 ? "+" : "−") + Math.abs(c.net).toFixed(3)}
                    </td>
                  ))}
                </tr>,
              ];
            })}
          </tbody>
        </table>
      </div>
      {side ? (
        <>
          <p className="eyebrow">Blend survival within 3.25″ — real FITS vs synthetic Gaussian</p>
          <ScrollTable className="tbl tbl-compact">
            <thead>
              <tr>
                <th>screen</th>
                <th className="r">
                  real FITS withheld <TierBadge tier={side.real_fits.data_tier} />
                </th>
                <th className="r">
                  synthetic Gaussian <TierBadge tier={side.synthetic.data_tier} />
                </th>
                <th className="r">real Arm B rejected (pooled)</th>
              </tr>
            </thead>
            <tbody>
              {side.rows.map((row) => (
                <tr key={row.screen}>
                  <td>{row.screen}</td>
                  <td className="r num">{row.real_fits_survival.toFixed(3)}</td>
                  <td className="r num">{row.synthetic_survival.toFixed(3)}</td>
                  <td className="r num">
                    {row.real_fits_centered_excess_false_rejection.k}/{row.real_fits_centered_excess_false_rejection.n} ={" "}
                    {row.real_fits_centered_excess_false_rejection.rate.toFixed(3)}
                  </td>
                </tr>
              ))}
            </tbody>
          </ScrollTable>
          <p className="muted small num">
            PSF FWHM {side.real_fits.psf_fwhm_arcsec.toFixed(2)}″ (empirical Atlas) vs {side.synthetic.psf_fwhm_arcsec.toFixed(2)}″
            (synthetic, SNR {side.synthetic.snr}, σ_sys {side.synthetic.sigma_sys_arcsec.toFixed(3)}″). {side.note}
          </p>
        </>
      ) : null}
      <details>
        <summary>Caveats ({g.caveats.length})</summary>
        <ul className="small">
          {g.caveats.map((c) => (
            <li key={c}>{c}</li>
          ))}
        </ul>
      </details>
    </Panel>
  );
}

function AnchorCard({ d }: { d: IrDrill }) {
  const rows = d.results.anchor_benchmarks;
  const labels = d.results.registration_floors.map((f) => f.label);
  return (
    <Panel title="Candidates D & E — JWST/MIRI anchors vs the catalog centroid screen" aside={<TierBadge tier="published_catalog" />}>
      <div className="cards2">
        {rows.map((a) => (
          <div key={a.candidate} className="stat-card">
            <p className="eyebrow">
              Candidate {a.candidate} · Gaia DR3 <span className="num">{a.gaia_dr3_source_id}</span>
            </p>
            <p className="num">
              measured W3 offset {a.measured_w3_offset_arcsec.toFixed(2)} ± {a.measured_err_arcsec.toFixed(2)}″ · blend model predicts{" "}
              {a.predicted_photocentre_shift_arcsec[0].toFixed(2)}–{a.predicted_photocentre_shift_arcsec[1].toFixed(2)}″ (tension{" "}
              {a.shift_tension_sigma.toFixed(2)}σ)
            </p>
            <ScrollTable className="tbl tbl-compact">
              <thead>
                <tr>
                  <th>floor</th>
                  <th className="r">offset / σ</th>
                  <th className="r">p (Rayleigh)</th>
                  <th>verdict</th>
                </tr>
              </thead>
              <tbody>
                {labels.map((lb) => {
                  const f = a.by_floor[lb];
                  if (!f) return null;
                  return (
                    <tr key={lb}>
                      <td>
                        {f.sigma_sys_arcsec.toFixed(3)}″ <span className="muted small">{lb === MEASURED ? "measured" : "legacy"}</span>
                      </td>
                      <td className="r num">{f.offset_significance_sigma.toFixed(2)}σ</td>
                      <td className="r num">{fmtNum(f.centroid_screen_p_value, 3)}</td>
                      <td>
                        {f.reproduced_verdict} {f.verdict_matches_published ? <span className="ok">= published</span> : <span className="bad">≠ published</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </ScrollTable>
            <p className="small">
              {a.candidate === "D"
                ? `JWST/MIRI resolved a ~1″ background galaxy carrying ≥85% of the mid-IR flux. At WISE resolution (6.5″ FWHM) its photocentre pull is comparable to the measured offset, yet the offset is only ${(a.by_floor[MEASURED] ?? a.by_floor[LEGACY])?.offset_significance_sigma.toFixed(2) ?? "—"}σ against the screen's noise budget (p = ${fmtNum((a.by_floor[MEASURED] ?? a.by_floor[LEGACY])?.centroid_screen_p_value, 3)}), so the catalog centroid screen cannot flag it.`
                : "E shows a marginal centroid offset; its extended clumpy galaxy (~1″) is in >2σ tension with a point-blend photocentre model, as expected for an extended source."}{" "}
              Published verdict: <b>{a.published_verdict}</b>.
            </p>
          </div>
        ))}
      </div>
    </Panel>
  );
}

/** The Macro Desk's default comparison: the same body, so the server cache is shared. */
const bracketRequest = (seed: number): CompareRequest => ({
  geometry_mode: "thin_disk_2d",
  radio_mode: "flat_probability",
  condition_on_earth_unreached: true,
  channels: ["radio", "infrared", "solar_system"],
  include_illustrative: false,
  seed,
  disk_profile: "uniform",
  marginalize_lookback: false,
  pointing_merge_policy: "reject_duplicate_pointing_group",
});

function FlipPanel({ d, seed }: { d: IrDrill; seed: number }) {
  const f = d.results.contamination_flip;
  const lr = d.results.likelihood_ratio;
  // The 15-point calibration bracket lives in the comparison receipt (ir_calibration_sweep).
  // If it cannot be loaded the strip simply shows the contamination pairs alone.
  const cmp = useApi(() => post<CompareResponse>("/api/compare", bracketRequest(seed)), [seed]);
  const sweep = cmp.data?.receipt.results.ir_calibration_sweep ?? null;
  const val = (row: Record<string, unknown>, k: string) => (row[k] as { lr: number } | undefined)?.lr;
  return (
    <Panel
      title={`Contamination convention flip — LR [${lr.numerator} : ${lr.denominator}]`}
      aside={<TierBadge tier="illustrative_calibration" label="illustrative completeness 0.5" />}
      className="panel-illustrative"
    >
      <p className="small">
        Both published conventions side by side, no preferred convention. {f.lr_reading}. k = {lr.observed_candidates} candidates among
        n = {lr.n_targets.toLocaleString("en-US")}.
      </p>
      <FlipStrip pairs={flipPairs(f.rows, MEASURED)} bracket={bracketPoints(sweep?.per_calibration)} numerator={lr.numerator} denominator={lr.denominator} />
      {cmp.loading ? <p className="muted small">loading the calibration bracket from the comparison receipt…</p> : null}
      <ScrollTable className="tbl">
        <thead>
          <tr>
            <th>floor</th>
            <th>screen</th>
            <th className="r">
              Suazo (2024) subsample
              <br />
              <span className="muted small num">rate {fmtNum(f.scenarios[SCEN.suazo], 3)}</span>
            </th>
            <th className="r">
              Zackrisson (2026) full sample
              <br />
              <span className="muted small num">rate {fmtNum(f.scenarios[SCEN.zack], 3)}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {f.rows.map((row) => (
            <tr key={`${row.registration_floor}-${row.screen}`}>
              <td>{row.registration_floor === MEASURED ? "measured" : "legacy"}</td>
              <td>{row.screen}</td>
              <td className="r num">{fmtNum(val(row, SCEN.suazo), 3)}</td>
              <td className="r num">{fmtNum(val(row, SCEN.zack), 3)}</td>
            </tr>
          ))}
        </tbody>
      </ScrollTable>
    </Panel>
  );
}
