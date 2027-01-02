import { useState, type Dispatch, type SetStateAction } from "react";
import {
  post,
  type Channel,
  type CompareRequest,
  type CompareResponse,
  type RadioMode,
} from "../api";
import { GalaxySchematic } from "../components/charts/GalaxySchematic";
import { JeffreysBar } from "../components/charts/JeffreysBar";
import { LookbackSweep } from "../components/charts/LookbackSweep";
import { FixedPowerMarksPanel } from "../components/FixedPowerMarksPanel";
import { Control, Disclosure, ErrorBox, Hash, HelpPopover, Loading, Panel, ScrollTable, SegOptions, TierBadge, TierSetBadge, useApi } from "../components/ui";
import { advancedOverrides } from "../lib/disclosure";
import {
  FIXED_POWER_MARK_IDS,
  comparePayloadForMark,
  comparePayloadStandard,
  extractMarkCardData,
  isFixedPowerMode,
} from "../lib/fixedPower";
import {
  CHANNELS_CONTROL,
  CHANNEL_LABEL,
  DISK_PROFILE_CONTROL,
  EARTH_CONTROL,
  GEOMETRY_CONTROL,
  ILLUSTRATIVE_CONTROL,
  LOOKBACK_CONTROL,
  RADIO_MODE_CONTROL,
  SEED_CONTROL,
  TABLE_TAB_CONTROL,
  channelsCaption,
  diskProfileCaption,
  earthCaption,
  geometryCaption,
  illustrativeCaption,
  lookbackCaption,
  radioModeCaption,
  seedCaption,
  tableTabCaption,
  type TableTab,
} from "../lib/controls";
import { schematicModel } from "../lib/galaxy";
import { termInputs } from "../lib/jeffreys";
import { fmtTKyr, nodeSeries, shortestTValidKyr, sweepSummary, verifiedTerms } from "../lib/lookback";
import { fmtCount } from "../lib/background";
import {
  CORRELATION_CAVEAT,
  EARTH_UNREACHED_HELP,
  MERGE_POLICY_CONTROL_LABEL,
  MERGE_POLICY_HELP,
  MERGE_POLICY_LABELS,
  MERGE_POLICY_OPTIONS,
  earthUnreachedNote,
  flatBackgroundGuardActive,
  isEarthTerm,
  mergePolicyCaption,
  mergeProvenanceRows,
  noteRulingTag,
} from "../lib/merge";
import {
  ILLUSTRATIVE_BANNER,
  fmtLog10,
  fmtNum,
  isIllustrative,
  parseSeed,
  showIllustrativeBanner,
  worstTier,
} from "../lib/format";
import {
  DISK_PROFILE_OPTIONS,
  GEOMETRY_OPTIONS,
  MARGINALIZE_LABEL,
  geometryRequest,
  localApproxBadge,
  lookbackSummary,
  showDiskProfile,
} from "../lib/geometry";
import {
  RADIO_SURVEYS_CONTROL,
  RADIO_SURVEY_OPTIONS,
  multiSurveyBadgeTier,
  multiSurveyProvenanceRows,
  radioSurveyIdsForSelection,
  radioSurveySelectionFromIds,
  radioSurveysCaption,
  radioSurveysWarn,
  type RadioSurveySelection,
} from "../lib/multiSurvey";

export type View = "overview" | "macro" | "radio" | "infrared" | "adversary" | "queue" | "contributions";

const COMPONENT_ORDER = ["earth_unreached", "radio", "solar_system", "radio+solar_system", "infrared"];
const CHANNELS: readonly Channel[] = ["radio", "infrared", "solar_system"];
const RADIO_MODES: readonly RadioMode[] = ["flat_probability", "distance_scaled_eirp", "fixed_power_eirp"];
const TABLE_TABS: readonly TableTab[] = ["lr", "raw"];

export function MacroDesk({
  config,
  setConfig,
  go,
  allowedSeeds = null,
}: {
  config: CompareRequest;
  setConfig: Dispatch<SetStateAction<CompareRequest>>;
  go: (v: View) => void;
  /** Seeds a read-only host answers (/api/health); null on a local read-write server. */
  allowedSeeds?: readonly number[] | null;
}) {
  const {
    geometry_mode: geometry, disk_profile: diskProfile, marginalize_lookback: marginalize,
    radio_mode: radioMode, pointing_merge_policy: mergePolicy, condition_on_earth_unreached: earth,
    channels, include_illustrative: illustrative, seed,
  } = config;
  const change = <K extends keyof CompareRequest,>(key: K) => (value: CompareRequest[K]) =>
    setConfig((prev) => prev[key] === value ? prev : { ...prev, [key]: value });
  const [seedText, setSeedText] = useState(String(seed));
  const [tab, setTab] = useState<TableTab>("lr");

  const unserved = !!allowedSeeds && !allowedSeeds.includes(seed);
  const isFixedPower = isFixedPowerMode(radioMode);
  // useApi retains the last success during reloads. Match the exact configuration even
  // on the first render after a change, before its fetch effect has started.
  const comparison = useApi(async () => {
    // Avoid a known rejection. If the host refuses an apparently valid seed,
    // the same failure path still handles the server's HTTP 400.
    if (unserved) return null;
    const geo = geometryRequest({ geometry, diskProfile, marginalizeLookback: marginalize });
    if (isFixedPower) {
      // Ruling v0.4.0b-R4: issue independent single-mark requests sequentially so the 3-mark
      // view never exceeds the 2-slot cold-compute budget and never combines marks.
      const markResponses: { markId: string; response: CompareResponse }[] = [];
      for (const markId of FIXED_POWER_MARK_IDS) {
        const resp = await post<CompareResponse>("/api/compare", comparePayloadForMark(config, geo, markId));
        markResponses.push({ markId, response: resp });
      }
      return { config, response: null as CompareResponse | null, markResponses };
    }
    const response = await post<CompareResponse>("/api/compare", comparePayloadStandard(config, geo));
    return { config, response, markResponses: null as { markId: string; response: CompareResponse }[] | null };
  }, [config, unserved, isFixedPower]);
  const { error } = comparison;
  const matched = !unserved && !error && !comparison.loading && comparison.data?.config === config ? comparison.data : null;
  const data = matched?.response ?? null;
  const markResponses = matched?.markResponses ?? null;
  const markCards = markResponses ? markResponses.map(({ markId, response }) => extractMarkCardData(markId, response)) : null;
  const loading = !unserved && !error && !data && !markCards;

  const toggleChannel = (c: Channel) =>
    change("channels")(
      channels.includes(c) ? (channels.length > 1 ? channels.filter((x) => x !== c) : channels) : [...channels, c].sort(),
    );
  const commitSeed = () => {
    const s = parseSeed(seedText);
    if (s === null) setSeedText(String(seed));
    else change("seed")(s);
  };

  const res = data?.receipt.results;
  const marg = data?.receipt.lookback_marginalization ?? null;
  const hl = res?.headline;
  const head = hl?.headline;
  const banner = showIllustrativeBanner(head?.policy, head?.data_tiers, illustrative);
  const hyps = res ? Object.values(res.hypotheses) : [];
  const present = COMPONENT_ORDER.filter((c) => hyps.some((h) => c in h.components));
  const colTiers = (c: string) =>
    [...new Set(hyps.flatMap((h) => h.components[c]?.data_tiers ?? []))].sort();
  // Merge-policy read-outs come from the receipt (what the server actually did), never
  // from the selected option alone.
  const radioOn = channels.includes("radio");
  const mergeProv = data?.receipt.merge_provenance ?? null;
  const bgField = data?.receipt.background_field ?? null;
  const heldOut = data?.receipt.held_out_extension_surveys ?? [];
  const mergeCaption = mergePolicyCaption({
    policy: mergePolicy,
    radioMode,
    radioOn,
    nBackground: bgField?.n_background_stars ?? null,
    heldOutSurveys: heldOut.map((h) => h.survey_id),
  });
  const guardActive = flatBackgroundGuardActive(mergePolicy, radioMode, radioOn);
  const earthNote = earthUnreachedNote({ geometry, diskProfile, marginalized: marg !== null });
  const bgHyps = hyps.filter((h) => h.radio?.background);
  // Chart inputs: all read from the receipt, so a chart can never disagree with the tables.
  const numHyp = hl ? res?.hypotheses[hl.numerator] : undefined;
  const denHyp = hl ? res?.hypotheses[hl.denominator] : undefined;
  const pair = [numHyp, denHyp].filter((h): h is NonNullable<typeof h> => !!h);
  const tValidKyr = shortestTValidKyr(pair.map((h) => h.expansion?.t_valid_kyr));
  const schematic = pair.length === 2 ? schematicModel({ geometry, profile: diskProfile, hypotheses: pair, lookbackNodesGyr: marg?.quadrature.lookback_gyr ?? null }) : null;
  const vTerms = verifiedTerms(hl);
  const sweep = marg ? nodeSeries(numHyp, denHyp, vTerms) : [];
  const sweepStats = sweepSummary(sweep);
  const sweepTier = worstTier(vTerms.flatMap((t) => hl?.term_data_tiers[t] ?? []));

  const radioSurveySel = radioSurveySelectionFromIds(config.radio_survey_ids);
  const setRadioSurveySel = (sel: RadioSurveySelection) => {
    const nextIds = radioSurveyIdsForSelection(sel);
    setConfig((prev) => {
      const curSel = radioSurveySelectionFromIds(prev.radio_survey_ids);
      if (curSel === sel) return prev;
      if (nextIds === undefined) {
        const { radio_survey_ids: _drop, ...rest } = prev;
        void _drop;
        return rest;
      }
      return { ...prev, radio_survey_ids: nextIds };
    });
  };
  const multiSurvey =
    data?.multi_survey_radio ??
    data?.receipt.results.multi_survey_radio ??
    markResponses?.[0]?.response.multi_survey_radio ??
    markResponses?.[0]?.response.receipt.results.multi_survey_radio ??
    null;

  const overrides = advancedOverrides({
    geometry,
    diskProfile,
    marginalize,
    mergePolicy,
    earth,
    channels,
    seed,
    allowedSeeds,
    mergeGuardActive: guardActive,
  });
  const termTable = hl ? (
    <ScrollTable className="tbl">
      <thead>
        <tr>
          <th>term</th>
          <th>data tier</th>
          <th className="r">log10 BF</th>
          <th>in headline</th>
        </tr>
      </thead>
      <tbody>
        {Object.entries(hl.log10_bf_by_term).map(([t, v]) => {
          const tiers = hl.term_data_tiers[t] ?? [];
          return (
            <tr key={t} className={isIllustrative(tiers) ? "row-illustrative" : ""}>
              <td>
                {t}
                {isEarthTerm(t) ? (
                  <>
                    {" "}
                    <HelpPopover label="earth_unreached model term" {...EARTH_UNREACHED_HELP} />
                    <span className="term-caption" aria-live="polite">
                      {earthNote}
                    </span>
                  </>
                ) : null}
              </td>
              <td>
                <TierSetBadge tiers={tiers} />
              </td>
              <td className="r num">{fmtLog10(v)}</td>
              <td>{head?.terms.includes(t) ? "yes" : "no"}</td>
            </tr>
          );
        })}
      </tbody>
    </ScrollTable>
  ) : null;

  const multiSurveyPanel = multiSurvey ? (
    <Panel
      title="Multi-Survey Radio Union Provenance"
      aside={
        <>
          <TierBadge tier={multiSurveyBadgeTier(multiSurvey)} />{" "}
          {Object.entries(multiSurvey.sensitivity_ledger_sha256s).map(([sid, sha]) => (
            <span key={sid} className="muted small">
              ledger ({sid}) <Hash sha={sha} />
            </span>
          ))}
        </>
      }
    >
      <p className="small muted">
        One-latent-beacon rule (ruling <code>v0.5.0-R2</code>):{" "}
        <code className="num">{multiSurvey.one_latent_beacon_rule}</code>
      </p>
      <ScrollTable className="tbl tbl-compact">
        <thead>
          <tr>
            <th>field</th>
            <th>value</th>
            <th>provenance note</th>
          </tr>
        </thead>
        <tbody>
          {multiSurveyProvenanceRows(multiSurvey).map((row) => (
            <tr key={row.label}>
              <td>{row.label}</td>
              <td className="num">{row.value}</td>
              <td className="small muted">{row.note ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </ScrollTable>
    </Panel>
  ) : null;

  return (
    <div className="view">
      <div className="flagship">
        <p className="eyebrow">Macro Desk · flagship question</p>
        <h1>
          Can Breakthrough Listen's 692-star survey separate frequent/slow expanders from
          rare/fast expanders—once we condition on Earth remaining unreached?
        </h1>
        <aside className="why" aria-label="why this question">
          <p className="eyebrow">Why this question?</p>
          <p>
            In a flat Galactic disk, doubling expansion speed while quartering civilization origin rates leaves the odds
            of reaching Earth identical—but predicts different numbers of settled neighbors around an unreached Earth.
            Use the controls below to test how much real survey data separates those two regimes, and how quickly
            illustrative assumptions can distort the verdict if mixed in.
          </p>
        </aside>
      </div>

      {/* Primary controls: always visible. */}
      <div className="controls controls-grid controls-primary" role="group" aria-label="primary comparison controls">
        <Control label={GEOMETRY_CONTROL.label} help={GEOMETRY_CONTROL.help} caption={geometryCaption(geometry, tValidKyr)}>
          <SegOptions label={GEOMETRY_CONTROL.label} value={geometry} options={GEOMETRY_OPTIONS} labels={GEOMETRY_CONTROL.options} onChange={change("geometry_mode")} />
        </Control>
        <Control
          label={RADIO_MODE_CONTROL.label}
          help={RADIO_MODE_CONTROL.help}
          caption={radioModeCaption(radioMode, radioOn)}
          warn={radioOn && (radioMode === "distance_scaled_eirp" || radioMode === "fixed_power_eirp")}
        >
          <SegOptions label={RADIO_MODE_CONTROL.label} value={radioMode} options={RADIO_MODES} labels={RADIO_MODE_CONTROL.options} onChange={change("radio_mode")} />
        </Control>
        <Control
          label={RADIO_SURVEYS_CONTROL.label}
          help={RADIO_SURVEYS_CONTROL.help}
          caption={radioSurveysCaption(radioSurveySel, radioMode, radioOn)}
          warn={radioSurveysWarn(radioSurveySel, radioMode, radioOn)}
        >
          <SegOptions
            label={RADIO_SURVEYS_CONTROL.label}
            value={radioSurveySel}
            options={RADIO_SURVEY_OPTIONS}
            labels={RADIO_SURVEYS_CONTROL.options}
            onChange={setRadioSurveySel}
          />
        </Control>
        <Control label={ILLUSTRATIVE_CONTROL.label} help={ILLUSTRATIVE_CONTROL.help} caption={illustrativeCaption(illustrative)} warn={illustrative}>
          <label className={`illus-toggle ${illustrative ? "on" : ""}`}>
            <input type="checkbox" checked={illustrative} onChange={(e) => change("include_illustrative")(e.target.checked)} />
            <span>{ILLUSTRATIVE_CONTROL.optionOn}</span>
            <span className="seg-enum">include_illustrative</span>
          </label>
        </Control>
      </div>

      {/* Secondary / sensitivity controls: collapsed, with every active override summarised. */}
      <Disclosure
        className="adv"
        data="advanced-controls"
        summary={
          <span className="adv-summary">
            <span className="adv-title">Advanced &amp; Sensitivity Controls</span>
            <span className="adv-pills" aria-live="polite" data-overrides={overrides.length}>
              {overrides.length === 0 ? (
                <span className="ovr-pill ovr-default">all at defaults</span>
              ) : (
                overrides.map((o) => (
                  <span key={o.key} className={o.tone === "warn" ? "ovr-pill ovr-warn" : "ovr-pill"} data-override={o.key}>
                    {o.text}
                  </span>
                ))
              )}
            </span>
            <span className="adv-hint small muted">disk profile · lookback T · pointing merge · Earth conditioning · channels · seed</span>
          </span>
        }
      >
        <div className="controls controls-grid controls-inline" role="group" aria-label="advanced and sensitivity controls">
          {showDiskProfile(geometry) ? (
            <Control label={DISK_PROFILE_CONTROL.label} help={DISK_PROFILE_CONTROL.help} caption={diskProfileCaption(diskProfile)}>
              <SegOptions label={DISK_PROFILE_CONTROL.label} value={diskProfile} options={DISK_PROFILE_OPTIONS} labels={DISK_PROFILE_CONTROL.options} onChange={change("disk_profile")} />
            </Control>
          ) : null}
          <Control label={LOOKBACK_CONTROL.label} help={LOOKBACK_CONTROL.help} caption={lookbackCaption(marginalize, marg?.quadrature.n_points)}>
            <label className={`marg-toggle ${marginalize ? "on" : ""}`}>
              <input type="checkbox" checked={marginalize} onChange={(e) => change("marginalize_lookback")(e.target.checked)} />
              <span>{MARGINALIZE_LABEL}</span>
              <span className="seg-enum">marginalize_lookback</span>
            </label>
          </Control>
          <Control label={MERGE_POLICY_CONTROL_LABEL} help={MERGE_POLICY_HELP} caption={mergeCaption} warn={guardActive}>
            <SegOptions label={MERGE_POLICY_CONTROL_LABEL} value={mergePolicy} options={MERGE_POLICY_OPTIONS} labels={MERGE_POLICY_LABELS} onChange={change("pointing_merge_policy")} />
          </Control>
          <Control label={EARTH_CONTROL.label} help={EARTH_CONTROL.help} caption={earthCaption(earth)}>
            <label className={`marg-toggle ${earth ? "on" : ""}`}>
              <input type="checkbox" checked={earth} onChange={(e) => change("condition_on_earth_unreached")(e.target.checked)} />
              <span>{EARTH_CONTROL.optionOn}</span>
              <span className="seg-enum">condition_on_earth_unreached</span>
            </label>
          </Control>
          <Control label={CHANNELS_CONTROL.label} help={CHANNELS_CONTROL.help} caption={channelsCaption(channels, radioMode)}>
            <div className="checks">
              {CHANNELS.map((c) => (
                <label key={c}>
                  <input type="checkbox" checked={channels.includes(c)} disabled={channels.length === 1 && channels.includes(c)} onChange={() => toggleChannel(c)} />{" "}
                  {CHANNEL_LABEL[c]} <span className="seg-enum">{c}</span>
                </label>
              ))}
            </div>
          </Control>
          <Control label={SEED_CONTROL.label} help={SEED_CONTROL.help} caption={seedCaption(seed, allowedSeeds)} warn={unserved}>
            <div className="ctl-row">
              <input
                className="seed-input num"
                value={seedText}
                inputMode="numeric"
                aria-label="rng seed"
                onChange={(e) => setSeedText(e.target.value)}
                onBlur={commitSeed}
                onKeyDown={(e) => e.key === "Enter" && commitSeed()}
              />
              <span className="seg-enum">seed · press Enter to apply</span>
            </div>
          </Control>
        </div>
      </Disclosure>

      {unserved ? (
        <div className="error-box" role="alert">
          <strong>No verdict for seed {seed}.</strong> This host serves only {allowedSeeds.join(", ")}.
          Choose a supported seed or run the comparison locally.
        </div>
      ) : error ? (
        <div role="alert">
          <strong className="bad">No verdict for seed {seed}. Comparison failed.</strong>
          <ErrorBox error={error} />
        </div>
      ) : null}

      {/* Visual stage: verdict + V4 beside V5 on wide screens, stacked below. */}
      <div className={`stage ${schematic ? "" : "stage-single"}`} data-stage="macro" aria-busy={loading}>
        {loading ? (
          <Loading
            what={
              isFixedPower
                ? `three fixed-power marks (10¹³ W, 10¹⁵ W, 10¹⁷ W) sequentially for seed ${seed}`
                : `Bayes factors for seed ${seed}${marginalize ? " over the lookback grid (one full run per T node — may take minutes)" : ""}`
            }
          />
        ) : null}
        {markCards ? (
          <div className="stage-col">
            <FixedPowerMarksPanel
              cards={markCards}
              geometryLabel={GEOMETRY_CONTROL.options[geometry]}
              seed={seed}
            />
            {multiSurveyPanel}
          </div>
        ) : null}
        {data ? (
          <div className="stage-col">
            <div className={`verdict ${banner ? "verdict-illustrative" : "verdict-verified"}`}>
              {banner ? <div className="banner-illustrative">{ILLUSTRATIVE_BANNER}</div> : null}
              <div className="verdict-main">
                <div>
                  <p className="eyebrow">HEADLINE log10 BF</p>
                  <p className="verdict-number num">{head ? fmtLog10(head.log10_bf, 5) : "…"}</p>
                  <p className="muted">
                    {hl ? (
                      <>
                        <b>{hl.numerator}</b> : <b>{hl.denominator}</b>
                      </>
                    ) : null}
                  </p>
                </div>
                <div className="verdict-meta">
                  <div>
                    policy{" "}
                    <span className={`policy ${banner ? "policy-illustrative" : "policy-verified"}`}>
                      {head?.policy ?? "verified_channels_only"}
                    </span>
                  </div>
                  <div>
                    terms entered:{" "}
                    {(head?.terms ?? []).map((t) => (
                      <span key={t} className="term">
                        {t} <TierSetBadge tiers={hl?.term_data_tiers[t] ?? []} />
                      </span>
                    ))}
                  </div>
                  <div className="muted small">
                    cached: {data ? String(data.cached) : "—"} · receipt git <Hash sha={data?.receipt.git_sha} /> ·
                    seed <span className="num">{data?.receipt.rng_seed ?? seed}</span>
                  </div>
                  <div className="muted small">
                    {data ? lookbackSummary(marg) : "—"}
                    {marg ? " · terms are chain-rule conditionals that sum to the joint marginal" : null}
                  </div>
                </div>
              </div>
              {(head?.headline_exclusion_notes ?? []).length > 0 ? (
                <ul className="notes">
                  {head!.headline_exclusion_notes.map((n) => (
                    <li key={n.channel}>
                      <TierBadge tier="illustrative_calibration" label={n.channel} />{" "}
                      <b>{n.held_out_of_reported_headline ? "held out of this headline" : "INCLUDED in this headline"}</b>
                      {" — "}
                      {n.reasons.join("; ")}
                      {n.log10_bf_term !== null ? (
                        <span className="muted num"> (its term: {fmtLog10(n.log10_bf_term)})</span>
                      ) : null}
                      {noteRulingTag(n) ? <span className="ruling-tag"> ruling {noteRulingTag(n)}</span> : null}
                      {n.merged_background ? (
                        <span className="muted small num">
                          {" "}
                          · {fmtCount(n.merged_background.n_primary_targets)} primaries (exact MC){" "}
                          {fmtLog10(n.merged_background.log10_bf_primary_targets_exact_mc)} +{" "}
                          {fmtCount(n.merged_background.n_background_stars)} background stars (FKG product){" "}
                          {fmtLog10(n.merged_background.log10_bf_background_shells_fkg_product)}
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
            {multiSurveyPanel}

            {hl ? (
              <Panel
                title="Where each term lands on the Jeffreys scale"
                aside={
                  <span className="chart-key">
                    <span>
                      <i className="key-published" />
                      published
                    </span>
                    <span>
                      <i className="key-archive" />
                      archive
                    </span>
                    <span>
                      <i className="key-model" />
                      model term
                    </span>
                    <span>
                      <i className="key-illustrative" />
                      illustrative (hatched)
                    </span>
                  </span>
                }
              >
                <JeffreysBar
                  terms={termInputs(hl.log10_bf_by_term, hl.term_data_tiers, head?.terms ?? [], COMPONENT_ORDER)}
                  headline={head?.log10_bf ?? null}
                  policy={head?.policy ?? null}
                  numerator={hl.numerator}
                  denominator={hl.denominator}
                  headlineIllustrative={banner}
                />
              </Panel>
            ) : null}
          </div>
        ) : null}
        {schematic ? (
          <div className="stage-col">
            <Panel
              title="What the two regimes look like in the Galaxy"
              aside={
                <span className="chart-key">
                  <span>
                    <i className="key-neutral" />
                    settlement front (model)
                  </span>
                  <span>
                    <i className="key-archive" />
                    finite disk edge
                  </span>
                  <span>
                    <i className="key-warn" />
                    validity limit exceeded
                  </span>
                </span>
              }
            >
              <GalaxySchematic model={schematic} />
            </Panel>
          </div>
        ) : null}
      </div>

      {marg && sweep.length > 0 ? (
        <Panel title="Lookback sweep — what each T node says on its own" aside={<span className="muted small">per-node diagnostic · not the marginal headline</span>}>
          <LookbackSweep
            series={[{ key: "receipt", label: `${sweep.length} nodes`, points: sweep }]}
            tValidKyr={tValidKyr}
            tier={sweepTier}
            caption={
              <>
                Each point is the Bayes factor the verified terms ({vTerms.join(" + ") || "none"}) would give if T were fixed at that quadrature node
                {sweepStats ? (
                  <>
                    : from <span className="num">{fmtLog10(sweepStats.min, 3)}</span> to <span className="num">{fmtLog10(sweepStats.max, 3)}</span>, largest in
                    magnitude at T = {fmtTKyr(sweepStats.peakTKyr)}; {sweepStats.nViolated} of {sweep.length} nodes break the infinite-disk approximation
                  </>
                ) : null}
                . The headline above is the prior-weighted marginal in likelihood space, not an average of these points. Hover a point for its value.
              </>
            }
          />
        </Panel>
      ) : null}

      {mergeProv && bgField ? (
        <Panel
          className="panel-archive"
          title={`Merged radio targets — ${mergeProv.policy}`}
          aside={
            <span className="legend">
              <TierBadge tier={bgField.data_tier} /> background field <Hash sha={bgField.file_sha256} /> · git{" "}
              <Hash sha={bgField.code_git_sha} />
            </span>
          }
        >
          <div className="cards2">
            <ScrollTable className="tbl tbl-compact">
              <tbody>
                {mergeProvenanceRows(mergeProv, bgField.dedup_audit.n_suspected_unmatched_primary_stars).map((r) => (
                  <tr key={r.label} className={r.flag ? "row-flag" : ""}>
                    <td>{r.label}</td>
                    <td className="r num">{fmtCount(r.value)}</td>
                  </tr>
                ))}
              </tbody>
            </ScrollTable>
            <div>
              <ScrollTable className="tbl tbl-compact">
                <thead>
                  <tr>
                    <th>background shells · hypothesis</th>
                    <th className="r">E[N reached]</th>
                    <th className="r">E[detections]</th>
                    <th className="r">P0 Harris–FKG lower</th>
                    <th className="r">P0 Fréchet upper</th>
                  </tr>
                </thead>
                <tbody>
                  {bgHyps.map((h) => (
                    <tr key={h.hypothesis_id} className={guardActive || radioMode === "distance_scaled_eirp" ? "row-illustrative" : ""}>
                      <td>{h.hypothesis_id}</td>
                      <td className="r num">{fmtNum(h.radio?.background?.expected_reached)}</td>
                      <td className="r num">{fmtNum(h.radio?.background?.expected_detections)}</td>
                      <td className="r num">{fmtNum(h.radio?.background?.p_zero_independent_fkg_lower, 8)}</td>
                      <td className="r num">{fmtNum(h.radio?.background?.p_zero_frechet_upper, 8)}</td>
                    </tr>
                  ))}
                </tbody>
              </ScrollTable>
              <p className="muted small">{CORRELATION_CAVEAT}</p>
            </div>
          </div>
          <p className="muted small">{bgField.scope.statement}</p>
          <p className="caveat small">
            <b>suspected_unmatched_primary:</b> {bgField.dedup_audit.n_suspected_unmatched_primary} row(s),{" "}
            {bgField.dedup_audit.n_suspected_unmatched_primary_stars} distinct stars —{" "}
            {bgField.dedup_audit.suspected_unmatched_primary_policy}. Details in the Radio drill-down.
          </p>
        </Panel>
      ) : heldOut.length > 0 && radioOn ? (
        <p className="muted small held-out">
          Held out of this run:{" "}
          {heldOut.map((h) => (
            <span key={h.survey_id}>
              <code>{h.survey_id}</code> (extension of <code>{h.parent_pointing_survey_id}</code>){" "}
            </span>
          ))}
          — its stars are not in the radio term. Open “Advanced &amp; Sensitivity Controls” and select “{MERGE_POLICY_LABELS.union_targets_by_pointing}” to merge them.
        </p>
      ) : null}

      {termTable ? (
        <Disclosure
          className="panel-disclose"
          data="term-table"
          summary={
            <>
              Inspect the Bayes-factor term table <span className="muted small">· every term, its data tier and whether it enters the headline</span>
            </>
          }
        >
          {termTable}
        </Disclosure>
      ) : null}

      {!isFixedPower ? (
        <Disclosure
          className="panel-disclose"
          data="hypothesis-table"
          summary={
            <>
              Inspect full hypothesis likelihood table <span className="muted small">· per-hypothesis log10 P and LR by channel</span>
            </>
          }
        >
          <div className="controls controls-inline controls-grid">
            <Control label={TABLE_TAB_CONTROL.label} help={TABLE_TAB_CONTROL.help} caption={tableTabCaption(tab)} full>
              <div className="tabs tabs-tall" role="radiogroup" aria-label={TABLE_TAB_CONTROL.label}>
                {TABLE_TABS.map((t) => (
                  <button key={t} type="button" role="radio" aria-checked={tab === t} className={tab === t ? "tab on" : "tab"} onClick={() => setTab(t)}>
                    <span className="seg-plain">{TABLE_TAB_CONTROL.options[t]}</span>
                    <span className="seg-enum">{t === "lr" ? "log10_lr_vs_null" : "log10_p_data_given_h"}</span>
                  </button>
                ))}
              </div>
            </Control>
          </div>
          <div className="scroll-x">
            <table className="tbl">
              <thead>
                <tr>
                  <th>hypothesis</th>
                  <th>tier</th>
                  <th className="r">P(Earth reached)</th>
                  <th className="r">E[N | Earth unreached]</th>
                  <th className="r">P0 (MC ± se)</th>
                  <th>local approx</th>
                  {present.map((c) => (
                    <th key={c} className="r">
                      {c}
                      <br />
                      <TierSetBadge tiers={colTiers(c)} />
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {hyps.map((h) => {
                  const badge = localApproxBadge(h.expansion);
                  return (
                  <tr key={h.hypothesis_id}>
                    <td>{h.hypothesis_id}</td>
                    <td className="num">{h.tier}</td>
                    <td className="r num">{fmtNum(h.expansion?.p_earth_reached)}</td>
                    <td className="r num">{fmtNum(h.radio?.expected_reached)}</td>
                    <td className="r num">
                      {h.radio ? `${fmtNum(h.radio.p_zero_exact_mc, 8)} ± ${fmtNum(h.radio.p_zero_exact_mc_se, 2)}` : "—"}
                    </td>
                    <td>
                      {!badge ? (
                        "—"
                      ) : (
                        <span className={badge.className} title={badge.title}>
                          {badge.label}
                          {badge.tValidKyr !== null ? (
                            <span className="num"> · T_valid = {badge.tValidKyr.toFixed(1)} kyr</span>
                          ) : null}
                        </span>
                      )}
                    </td>
                    {present.map((c) => {
                      const comp = h.components[c];
                      const v = comp ? (tab === "lr" ? comp.log10_lr_vs_null : comp.log10_p_data_given_h) : null;
                      return (
                        <td key={c} className={`r num ${comp && isIllustrative(comp.data_tiers) ? "cell-illustrative" : ""}`}>
                          {comp ? fmtNum(v, 5) : "—"}
                        </td>
                      );
                    })}
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="muted small">
            LR = P(data|H) / P(data|component null). For zero-detection radio / Solar System / Earth-unreached the null
            probability is exactly 1 (raw = LR); for the mid-IR count it is the silent-sky model. Tier-3 hypotheses are
            never scored here — see the Quarantine Shelf.
            {marg
              ? " With the lookback marginalised, P(Earth reached) is prior-weighted over T, E[N] and P0 are weighted by the lookback posterior given Earth unreached, and each component is conditional on the components to its left."
              : null}
          </p>
        </Disclosure>
      ) : null}

      <div className="quick">
        <button className="btn" onClick={() => go("radio")}>→ Radio drill-down</button>
        <button className="btn" onClick={() => go("infrared")}>→ Infrared drill-down</button>
        <button className="btn" onClick={() => go("adversary")}>→ Tier-3 Quarantine &amp; Adversary</button>
      </div>
    </div>
  );
}
