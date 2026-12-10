// V8b (DESIGN.md Sec. 3): contamination flip strip. Two log-LR strips, each CENTRED on
// LR = 1: (1) the Suazo vs Zackrisson contamination conventions for every registration floor
// and screen, (2) the 15-point illustrative completeness x false-positive calibration
// bracket. Everything on it is illustrative_calibration: amber, dashed, hatched.
// Layout math lives in lib/psf.ts; this file only draws it.
import { flipHalfDecades, flipVerdict, flipX, fmtLr, fmtLrTick, type BracketPoint, type FlipPair } from "../../lib/psf";
import { px } from "../../lib/svg";
import { ChartFigure, useReadout } from "./common";

const W = 860;
const X0 = 232;
const X1 = 736;
const ROW = 17;

function Axis({ half, y0, y1, yLabel }: { half: number; y0: number; y1: number; yLabel: number }) {
  const ticks: number[] = [];
  for (let e = -half; e <= half; e++) ticks.push(e);
  return (
    <g>
      <rect x={X0} y={y0} width={(X1 - X0) / 2} height={y1 - y0} className="band-substantial" />
      {ticks.map((e) => {
        const x = flipX(10 ** e, half, X0, X1);
        return (
          <g key={e}>
            <line x1={px(x)} x2={px(x)} y1={y0} y2={y1} className={e === 0 ? "c-zero" : "c-grid"} strokeWidth={e === 0 ? 2 : 1} />
            <text x={px(x)} y={yLabel} textAnchor="middle" className={e === 0 ? "c-strong" : ""}>
              {e === 0 ? "LR = 1" : fmtLrTick(e)}
            </text>
          </g>
        );
      })}
    </g>
  );
}

const diamond = (x: number, y: number, r: number) => `M${px(x)} ${px(y - r)} L${px(x + r)} ${px(y)} L${px(x)} ${px(y + r)} L${px(x - r)} ${px(y)} Z`;

export function FlipStrip({ pairs, bracket, numerator, denominator }: { pairs: readonly FlipPair[]; bracket: readonly BracketPoint[]; numerator: string; denominator: string }) {
  const halfA = flipHalfDecades(pairs.flatMap((p) => [p.suazo, p.zackrisson]));
  const halfB = flipHalfDecades(bracket.map((b) => b.lr));
  const aTop = 42;
  const aBottom = aTop + pairs.length * ROW + 4;
  const lanes = [...new Set(bracket.map((b) => b.completeness))].sort((a, b) => a - b);
  const bTop = aBottom + 62;
  const bBottom = bTop + Math.max(1, lanes.length) * ROW + 4;
  const H = bracket.length > 0 ? bBottom + 30 : aBottom + 30;
  const { bind, readout } = useReadout("Hover or Tab to a row or a bracket point for its exact likelihood ratio (all illustrative_calibration).");
  return (
    <ChartFigure
      id="V8-flip"
      label={`Likelihood-ratio flip strip centred at LR = 1: ${pairs.length} contamination-convention pairs and a ${bracket.length}-point calibration bracket`}
      width={W}
      height={H}
      readout={readout}
      caption={
        <>
          {flipVerdict(pairs, bracket)} Left of the centre line the data favour <code>{denominator}</code>, right of it <code>{numerator}</code>.
          Every point is <code>illustrative_calibration</code> and stays out of the verified headline.
        </>
      }
    >
      <text x={X0} y={14} className="c-sans">
        ← LR &lt; 1 favours {denominator}
      </text>
      <text x={X1} y={14} textAnchor="end" className="c-sans">
        LR &gt; 1 favours {numerator} →
      </text>

      {/* --------------------------- (1) Suazo vs Zackrisson, per floor and screen */}
      <text x={0} y={aTop - 12} className="tx-illustrative c-title">
        Contamination convention
      </text>
      <Axis half={halfA} y0={aTop - 4} y1={aBottom} yLabel={aBottom + 14} />
      {pairs.map((p, i) => {
        const y = aTop + i * ROW + ROW / 2;
        const xs = p.suazo !== null ? flipX(p.suazo, halfA, X0, X1) : null;
        const xz = p.zackrisson !== null ? flipX(p.zackrisson, halfA, X0, X1) : null;
        return (
          <g
            key={p.label}
            data-pair={p.label}
            data-flips={p.flips}
            {...bind(
              `pair-${p.label}`,
              `${p.label}: Suazo (2024) LR = ${fmtLr(p.suazo)} → Zackrisson (2026) LR = ${fmtLr(p.zackrisson)}${p.flips ? " · flips across LR = 1" : " · same side of LR = 1"} · illustrative_calibration`,
            )}
          >
            <rect x={0} y={y - ROW / 2} width={W} height={ROW} className="c-hit" />
            <text x={X0 - 10} y={y + 4} textAnchor="end">
              {p.label}
            </text>
            {xs !== null && xz !== null ? <line x1={px(xs)} x2={px(xz)} y1={y} y2={y} className="s-illustrative" strokeWidth={1.5} /> : null}
            {xs !== null ? (
              <circle cx={px(xs)} cy={y} r={5} className="s-illustrative f-bg" strokeWidth={2}>
                <title>{`Suazo (2024) subsample convention · ${p.label} · LR = ${fmtLr(p.suazo)}`}</title>
              </circle>
            ) : null}
            {xz !== null ? (
              <path d={diamond(xz, y, 6)} className="f-illustrative">
                <title>{`Zackrisson (2026) full-sample critique · ${p.label} · LR = ${fmtLr(p.zackrisson)}`}</title>
              </path>
            ) : null}
            <text x={X1 + 10} y={y + 4} className="tx-illustrative">
              {fmtLr(p.suazo)} → {fmtLr(p.zackrisson)}
            </text>
          </g>
        );
      })}
      <g transform={`translate(${X0}, ${aBottom + 32})`}>
        <circle cx={6} cy={-4} r={5} className="s-illustrative f-bg" strokeWidth={2} />
        <text x={16} y={0} className="c-sans">
          Suazo et al. (2024) subsample convention
        </text>
        <path d={diamond(276, -4, 6)} className="f-illustrative" />
        <text x={286} y={0} className="c-sans">
          Zackrisson et al. (2026) full-sample critique
        </text>
      </g>

      {/* --------------------------------- (2) the calibration bracket, if loaded */}
      {bracket.length > 0 ? (
        <g data-strip="bracket">
          <text x={0} y={bTop - 12} className="tx-illustrative c-title">
            {bracket.length}-point calibration bracket
          </text>
          <Axis half={halfB} y0={bTop - 4} y1={bBottom} yLabel={bBottom + 14} />
          {lanes.map((c, i) => (
            <text key={c} x={X0 - 10} y={bTop + i * ROW + ROW / 2 + 4} textAnchor="end">
              completeness {c.toFixed(2)}
            </text>
          ))}
          {bracket.map((b) => {
            const y = bTop + lanes.indexOf(b.completeness) * ROW + ROW / 2;
            return (
              <g key={b.id} {...bind(`cal-${b.id}`, `${b.id} · completeness ${b.completeness} · false-positive rate ${b.falsePositiveRate.toExponential(1)} · LR = ${fmtLr(b.lr)} · illustrative_calibration`)}>
                <circle cx={px(flipX(b.lr, halfB, X0, X1))} cy={y} r={8} className="c-hit" />
                <circle cx={px(flipX(b.lr, halfB, X0, X1))} cy={y} r={4.5} className="s-illustrative f-bg" strokeWidth={2} data-calibration={b.id}>
                  <title>{`${b.id} · completeness ${b.completeness} · false-positive rate ${b.falsePositiveRate.toExponential(1)} · LR = ${fmtLr(b.lr)}`}</title>
                </circle>
              </g>
            );
          })}
          <text x={X1 + 10} y={bTop + ROW / 2 + 4} className="tx-illustrative">
            {fmtLr(Math.min(...bracket.map((b) => b.lr)))} … {fmtLr(Math.max(...bracket.map((b) => b.lr)))}
          </text>
        </g>
      ) : null}
    </ChartFigure>
  );
}
