// V6 (DESIGN.md Sec. 3): lookback-time (T) sweep curve with the T_valid cutoff. Used on the
// Macro Desk (per-node diagnostic of a marginalised receipt) and in the Action Queue (output
// of the lookback_window_t_sweep Tier-0 job). Series math lives in lib/lookback.ts.
import type { ReactNode } from "react";
import type { TierClass } from "../../lib/format";
import { fmtLog10 } from "../../lib/format";
import { bfAxisHalfRange, fmtTKyr, lookbackDomainKyr, tScale, tTicksKyr, type SweepSeries } from "../../lib/lookback";
import { linePath, linearScale, px, steppedTicks } from "../../lib/svg";
import { ChartFigure, TIER_STROKE, TIER_TEXT, useReadout } from "./common";

const W = 860;
const H = 280;
const M = { l: 64, r: 150, t: 20, b: 44 };
const DASH = [undefined, "7 4", "2 4"];

export function LookbackSweep({
  series,
  tValidKyr,
  tier,
  caption,
  yLabel = "fixed-T log10 BF (verified terms)",
}: {
  series: readonly SweepSeries[];
  /** Shortest infinite-disk cutoff [kyr]; null when no hypothesis has one (finite Galaxy). */
  tValidKyr: number | null;
  /** Least-verified tier of the plotted terms (sets the line colour). */
  tier: TierClass;
  caption?: ReactNode;
  yLabel?: string;
}) {
  const all = series.flatMap((s) => s.points);
  const domain = lookbackDomainKyr(all);
  const half = bfAxisHalfRange(all);
  const sx = tScale(domain, [M.l, W - M.r]);
  const sy = linearScale([-half, half], [H - M.b, M.t]);
  const yStep = half <= 0.8 ? 0.5 : half <= 3 ? 1 : Math.ceil(half / 3);
  const cut = tValidKyr !== null && tValidKyr >= domain[0] && tValidKyr <= domain[1] ? sx(tValidKyr) : null;
  const anyFinite = all.some((p) => p.finite);
  const { bind, readout } = useReadout("Hover or Tab to a T node for its fixed-T log10 BF and validity.");
  return (
    <ChartFigure
      id="V6"
      label={`Lookback-time sweep: log10 Bayes factor against T from ${fmtTKyr(domain[0])} to ${fmtTKyr(domain[1])}${tValidKyr !== null ? `, with the T_valid = ${tValidKyr.toFixed(1)} kyr cutoff` : ""}`}
      width={W}
      height={H}
      caption={caption}
      readout={readout}
    >
      {/* Jeffreys null band: anything inside it does not separate the two regimes. */}
      <rect x={M.l} y={px(sy(Math.min(0.5, half)))} width={W - M.r - M.l} height={px(sy(-Math.min(0.5, half)) - sy(Math.min(0.5, half)))} className="band-null" />
      <text x={W - M.r - 6} y={px(sy(Math.min(0.5, half)) + 12)} textAnchor="end" className="c-small c-sans">
        null band |log10 BF| &lt; 0.5
      </text>
      {cut !== null ? (
        <g data-marker="t-valid">
          <rect x={px(cut)} y={M.t} width={px(W - M.r - cut)} height={H - M.b - M.t} className="warn-zone" />
          <line x1={px(cut)} x2={px(cut)} y1={M.t - 6} y2={H - M.b} className="s-warn" strokeWidth={2} />
          <text x={px(cut + 6)} y={M.t + 4} className="tx-warn">
            T_valid = {tValidKyr!.toFixed(1)} kyr
          </text>
          <text x={px(cut + 6)} y={M.t + 17} className="c-small c-sans">
            beyond: fastest front &gt; 8 kpc, infinite-disk approximation violated
          </text>
        </g>
      ) : anyFinite ? (
        <text x={M.l + 8} y={M.t + 6} className="tx-archive" fontWeight={700}>
          VALID (FINITE GALAXY): no T_valid cutoff
        </text>
      ) : null}
      {steppedTicks(-half, half, yStep).map((v) => (
        <g key={v}>
          <line x1={M.l} x2={W - M.r} y1={px(sy(v))} y2={px(sy(v))} className={v === 0 ? "c-zero" : "c-grid"} />
          <text x={M.l - 6} y={px(sy(v) + 4)} textAnchor="end">
            {v === 0 ? "0" : v > 0 ? `+${v}` : `−${Math.abs(v)}`}
          </text>
        </g>
      ))}
      {tTicksKyr(domain).map((t) => (
        <g key={t}>
          <line x1={px(sx(t))} x2={px(sx(t))} y1={H - M.b} y2={H - M.b + 5} className="c-axis" />
          <text x={px(sx(t))} y={H - M.b + 18} textAnchor="middle">
            {fmtTKyr(t)}
          </text>
        </g>
      ))}
      <line x1={M.l} x2={W - M.r} y1={H - M.b} y2={H - M.b} className="c-axis" />
      <line x1={M.l} x2={M.l} y1={M.t} y2={H - M.b} className="c-axis" />
      <text x={(M.l + W - M.r) / 2} y={H - 6} textAnchor="middle" className="c-sans">
        lookback window T (log scale)
      </text>
      <text x={14} y={(M.t + H - M.b) / 2} textAnchor="middle" transform={`rotate(-90 14 ${(M.t + H - M.b) / 2})`} className="c-sans">
        {yLabel}
      </text>

      {series.map((s, i) => {
        const pts = s.points.map((p) => [sx(p.tKyr), p.log10Bf === null ? Number.NaN : sy(p.log10Bf)] as const);
        const last = [...s.points].reverse().find((p) => p.log10Bf !== null);
        return (
          <g key={s.key} data-series={s.key}>
            <path d={linePath(pts)} className={TIER_STROKE[tier]} strokeWidth={2} strokeDasharray={DASH[i % DASH.length]} />
            {s.points.map((p) =>
              p.log10Bf === null ? null : (
                <g key={p.tKyr} data-node={p.tKyr} {...bind(`${s.key}-${p.tKyr}`, `${s.label} · T = ${fmtTKyr(p.tKyr)} · log10 BF = ${fmtLog10(p.log10Bf, 5)}${p.violated ? " · LOCAL APPROX VIOLATED" : p.finite ? " · finite Galaxy" : " · within the local limit"}`)}>
                  <circle cx={px(sx(p.tKyr))} cy={px(sy(p.log10Bf))} r={9} className="c-hit" />
                  <circle cx={px(sx(p.tKyr))} cy={px(sy(p.log10Bf))} r={p.violated ? 4 : 3.4} className={p.violated ? "node-violated" : "node-ok"}>
                    <title>{`${s.label} · T = ${fmtTKyr(p.tKyr)} · log10 BF = ${fmtLog10(p.log10Bf, 4)}${p.violated ? " · LOCAL APPROX VIOLATED" : p.finite ? " · finite Galaxy" : ""}`}</title>
                  </circle>
                </g>
              ),
            )}
            {last && last.log10Bf !== null ? (
              <text x={W - M.r + 8} y={px(sy(last.log10Bf) + 4 + i * 13)} className={TIER_TEXT[tier] || "c-strong"}>
                {s.label}
              </text>
            ) : null}
          </g>
        );
      })}
      <g>
        <circle cx={W - M.r + 14} cy={H - M.b - 22} r={3.4} className="node-ok" />
        <text x={W - M.r + 24} y={H - M.b - 18} className="c-small c-sans">
          within limit
        </text>
        <circle cx={W - M.r + 14} cy={H - M.b - 6} r={4} className="node-violated" />
        <text x={W - M.r + 24} y={H - M.b - 2} className="c-small c-sans">
          approx. violated
        </text>
      </g>
    </ChartFigure>
  );
}
