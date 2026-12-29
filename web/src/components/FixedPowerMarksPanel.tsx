// Three-mark fixed_power_eirp side-by-side display (v0.4.0b-prep).
// Ruling v0.4.0b-R4: the three narrowband beacon marks (10^13 W, 10^15 W, 10^17 W) are
// computed by independent single-mark requests and displayed side by side with ZERO
// combined headline. Strict DESIGN.md data-tier colours: ideal_radiometer stays amber
// illustrative_calibration until a blinded reproduced_archive recovery artifact is pinned.
import { Hash, HelpPopover, Panel, TierBadge } from "./ui";
import {
  VACUOUS_BOUND_HELP,
  fmtInterval,
  fmtLog10Interval,
  fmtProb,
  type FixedPowerMarkCardData,
} from "../lib/fixedPower";
import { fmtLog10 } from "../lib/format";

export function FixedPowerMarksPanel({
  cards,
  geometryLabel,
  seed,
  driftRateRangeHzS = null,
}: {
  cards: readonly FixedPowerMarkCardData[];
  geometryLabel: string;
  seed: number;
  driftRateRangeHzS?: readonly [number, number] | null;
}) {
  const first = cards[0];
  const driftText = driftRateRangeHzS
    ? `[${driftRateRangeHzS[0].toFixed(1)}, ${driftRateRangeHzS[1].toFixed(1)}] Hz/s`
    : "[-2.0, 2.0] Hz/s";

  return (
    <Panel
      className={first?.recoveryTier === "reproduced_archive" ? "panel-archive" : "panel-illustrative"}
      title="Fixed-Power EIRP — Three Benchmark Marks Side by Side (Zero Combined Headline)"
      aside={
        <span className="legend">
          <TierBadge tier={first?.recoveryTier ?? "illustrative_calibration"} />
          <HelpPopover label="why a vacuous [0, 1] distribution-free bound is an honest result" {...VACUOUS_BOUND_HELP} />
        </span>
      }
    >
      <p className="muted small" data-fixed-power="policy-note">
        Each column is an independent single-mark run ({geometryLabel} · seed <span className="num">{seed}</span> ·
        HI rest line <span className="num">{first?.restFrequencyMhz ?? 1420.405752} MHz</span> SSB · searched drift{" "}
        <span className="num">{driftText}</span>). Marks are <b>never averaged, summed, or combined</b> into a single
        headline (ruling <span className="num">v0.4.0b-R4</span>).
      </p>

      <div className="fixed-power-grid" data-fixed-power="marks-grid">
        {cards.map((card) => (
          <article
            key={card.markId}
            className={`fp-card ${card.recoveryTier === "reproduced_archive" ? "fp-card-archive" : "fp-card-illustrative"}`}
            data-mark={card.markId}
            aria-label={`Fixed-power mark ${card.eirpLabel}`}
          >
            <header className="fp-card-head">
              <div>
                <p className="eyebrow">Beacon EIRP mark</p>
                <h3 className="fp-eirp num">{card.eirpLabel}</h3>
                <code className="seg-enum">{card.markId}</code>
              </div>
              <div className="fp-badges">
                <TierBadge tier={card.recoveryTier} />
                <span className="chip chip-neutral">
                  <span className="chip-key">recovery</span>
                  <span className="chip-val num">{card.recoveryKind}</span>
                </span>
              </div>
            </header>

            <div className="fp-kpis">
              <div className="fp-kpi" data-kpi="detectable">
                <span className="eyebrow">Detectable primaries</span>
                <span className="fp-kpi-val num">
                  {card.nDetectablePrimaries ?? "—"} / {card.nTargets ?? 692}
                </span>
              </div>
              <div className="fp-kpi" data-kpi="dr4-widened">
                <span className="eyebrow">DR4 interval-widened</span>
                <span className="fp-kpi-val num">{card.nDr4IntervalWidened ?? "—"}</span>
              </div>
              <div className="fp-kpi" data-kpi="radio-bf">
                <span className="eyebrow">Radio term log10 BF</span>
                <span className="fp-kpi-val num">{fmtLog10(card.radioLog10Bf, 5)}</span>
              </div>
            </div>

            <div className="fp-bounds" aria-label={`Three null-bound layers for ${card.markId}`}>
              <div className="fp-bounds-head">
                <span className="eyebrow">
                  P(no detection | {card.numeratorId}) — 3 bound layers
                </span>
                {card.distributionFree.isVacuous ? (
                  <span className="pill pill-warn" data-vacuous="true">
                    VACUOUS [0, 1] — honest null bound
                  </span>
                ) : (
                  <span className="pill pill-ok" data-vacuous="false">
                    non-vacuous
                  </span>
                )}
              </div>
              <dl className="fp-dl">
                <div className="fp-dl-row" data-layer="distribution-free">
                  <dt>Distribution-free [union, Fréchet]</dt>
                  <dd className="num">
                    {fmtInterval(card.distributionFree.unionLower, card.distributionFree.frechetUpper, 6)}
                  </dd>
                </div>
                <div className="fp-dl-row" data-layer="model-conditional">
                  <dt>Model-conditional [lo, hi]</dt>
                  <dd className="num">
                    {fmtInterval(card.modelConditional.lower, card.modelConditional.upper, 6)}
                  </dd>
                </div>
                <div className="fp-dl-row" data-layer="point-mc">
                  <dt>Point MC ± SE</dt>
                  <dd className="num">
                    {fmtProb(card.pointMc.pZero, 6)} ± {fmtProb(card.pointMc.se, 6)}
                  </dd>
                </div>
              </dl>
            </div>

            {card.bfDistributionFree || card.bfModelConditional ? (
              <div className="fp-bf-intervals">
                <span className="eyebrow">
                  Pairwise radio log10 BF interval ({card.numeratorId} : {card.denominatorId})
                </span>
                <dl className="fp-dl">
                  {card.bfDistributionFree ? (
                    <div className="fp-dl-row">
                      <dt>Distribution-free BF</dt>
                      <dd className="num">
                        {fmtLog10Interval(card.bfDistributionFree.lower, card.bfDistributionFree.upper, 5)}
                      </dd>
                    </div>
                  ) : null}
                  {card.bfModelConditional ? (
                    <div className="fp-dl-row">
                      <dt>Model-conditional BF</dt>
                      <dd className="num">
                        {fmtLog10Interval(card.bfModelConditional.lower, card.bfModelConditional.upper, 5)}
                      </dd>
                    </div>
                  ) : null}
                </dl>
              </div>
            ) : null}

            <p className="fp-status small muted">
              <b>{card.radioHeldOut ? "Held out of verified headline" : "Verified-eligible"}</b>
              {card.exclusionReasons.length > 0 ? ` — ${card.exclusionReasons[0]}` : ""}
            </p>

            <footer className="fp-card-foot muted small">
              <div>
                results_sha256 <Hash sha={card.resultsSha256} /> · cached: {String(card.cached)}
              </div>
              <code className="seg-enum">
                --radio-mode fixed_power_eirp --radio-mark {card.markId} --seed {seed}
              </code>
            </footer>
          </article>
        ))}
      </div>
    </Panel>
  );
}
