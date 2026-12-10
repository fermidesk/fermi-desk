// V7 (DESIGN.md Sec. 3): GBT off-axis beam roll-off B(theta) and the d^2 attenuation, beside
// the realized vs predicted EIG bars. Math lives in lib/beam.ts; this file only draws it.
//
// Tier discipline: the beam geometry and the star distances are reproduced_archive (cyan);
// every EIG bar depends on an illustrative transmitter / detection-probability input and is
// drawn amber, dashed and hatched. The two never share a panel.
import { useState, type KeyboardEvent, type PointerEvent } from "react";
import type { BackgroundAttenuation, EigComparisonRow } from "../../api";
import { attenuationTerms, beamCurve, beamResponse, beamVerdict, eigBars, fmtBits, fmtFactor } from "../../lib/beam";
import { clamp, linePath, linearScale, px } from "../../lib/svg";
import { AmberHatch, ChartFigure, svgPoint, useChartId, useReadout } from "./common";

const W = 860;
const H = 318;
/** Panel (a): beam curve. */
const A = { x0: 56, x1: 396, y0: 34, y1: 196 };
/** Panel (b): EIG bars. */
const B = { x0: 600, x1: 800, y0: 58 };
const BAR_H = 20;

export function BeamRolloff({ att, rows, nStars }: { att: BackgroundAttenuation; rows: readonly EigComparisonRow[]; nStars: number }) {
  const hatch = useChartId("v7-hatch");
  const fwhm = att.beam_fwhm_arcmin;
  const edge = att.cone_radius_arcmin;
  const sx = linearScale([0, edge], [A.x0, A.x1]);
  const sy = linearScale([0, 1], [A.y1, A.y0]);
  const curve = beamCurve(fwhm, edge).map(([t, b]) => [sx(t), sy(b)] as const);
  const med = att.validation_sample.theta_arcmin.median;
  const medB = att.validation_sample.beam_response.median;
  const terms = attenuationTerms(att);
  const bars = eigBars(rows);
  const barW = B.x1 - B.x0;
  const termY = [A.y1 + 62, A.y1 + 90];
  const { bind, readout, setActive } = useReadout("Hover the beam curve (or Tab to it and use ← →) for B(θ) at any offset; hover a bar for its exact value.");
  // Crosshair on panel (a): B(θ) is recomputed from the same formula that draws the curve.
  const [theta, setTheta] = useState<number | null>(null);
  const showTheta = (t: number | null) => {
    setTheta(t);
    if (t === null) {
      setActive((a) => (a?.key === "beam-cursor" ? null : a));
      return;
    }
    const b = beamResponse(t, fwhm);
    setActive({ key: "beam-cursor", text: `θ = ${t.toFixed(2)}′ off-axis · B(θ) = ${b.toFixed(3)} · beam term 1 / B = ${fmtFactor(1 / b)} on EIRP_min (same distance) · GBT FWHM ${fwhm}′` });
  };
  const onMove = (e: PointerEvent<SVGRectElement>) => {
    const p = svgPoint(e);
    if (p) showTheta(Math.round(clamp(((p.x - A.x0) / (A.x1 - A.x0)) * edge, 0, edge) * 100) / 100);
  };
  const onKey = (e: KeyboardEvent<SVGRectElement>) => {
    const step = e.shiftKey ? 0.5 : 0.1;
    const cur = theta ?? med;
    const next = e.key === "ArrowRight" ? cur + step : e.key === "ArrowLeft" ? cur - step : e.key === "Home" ? 0 : e.key === "End" ? edge : null;
    if (next === null) return;
    e.preventDefault();
    showTheta(Math.round(clamp(next, 0, edge) * 100) / 100);
  };
  return (
    <ChartFigure
      id="V7"
      label={`GBT ${fwhm} arcminute beam roll-off from 0 to ${edge} arcminutes, and realized versus predicted information gain of the background-field null`}
      width={W}
      height={H}
      readout={readout}
      caption={
        <>
          {beamVerdict(att, rows, nStars)} EIG bars share one linear axis on purpose. They are amber because both modes rest on an illustrative input
          (the transmitter luminosity function, or a flat detection probability): they are not verified bounds.
        </>
      }
    >
      <defs>
        <AmberHatch id={hatch} />
      </defs>

      {/* ---------------------------------------------- (a) beam response */}
      <text x={A.x0} y={16} className="c-title">
        (a) Off-axis beam response B(θ) = 2^(−4(θ / {fwhm}′)²)
      </text>
      {[0, 0.25, 0.5, 0.75, 1].map((v) => (
        <g key={v}>
          <line x1={A.x0} x2={A.x1} y1={px(sy(v))} y2={px(sy(v))} className={v === 0.5 ? "c-guide" : "c-grid"} />
          <text x={A.x0 - 6} y={px(sy(v) + 4)} textAnchor="end">
            {v.toFixed(2)}
          </text>
        </g>
      ))}
      {[0, 1, 2, 3, edge].map((t) => (
        <g key={t}>
          <line x1={px(sx(t))} x2={px(sx(t))} y1={A.y1} y2={A.y1 + 5} className="c-axis" />
          <text x={px(sx(t))} y={A.y1 + 17} textAnchor={t === edge ? "start" : "middle"} className={t === edge ? "c-strong" : ""}>
            {t === edge ? `${edge}′ edge` : `${t}′`}
          </text>
        </g>
      ))}
      <line x1={A.x0} x2={A.x1} y1={A.y1} y2={A.y1} className="c-axis" />
      <line x1={A.x0} x2={A.x0} y1={A.y0} y2={A.y1} className="c-axis" />
      <text x={(A.x0 + A.x1) / 2} y={A.y1 + 32} textAnchor="middle" className="c-sans">
        offset from pointing centre θ
      </text>
      <path d={linePath(curve)} className="s-archive" strokeWidth={2.5} data-curve="beam" />
      {/* Median validation star and the cone edge, both read from the artifact. */}
      <line x1={px(sx(med))} x2={px(sx(med))} y1={px(sy(medB))} y2={A.y1} className="c-guide" />
      <circle cx={px(sx(med))} cy={px(sy(medB))} r={4} className="f-archive" />
      <text x={px(sx(med) - 8)} y={px(sy(medB) + 18)} textAnchor="end" className="tx-archive">
        median star θ = {med.toFixed(2)}′, B = {medB.toFixed(3)}
      </text>
      <circle cx={px(sx(edge))} cy={px(sy(beamResponse(edge, fwhm)))} r={4} className="f-archive" />
      <text x={px(sx(edge) - 8)} y={px(sy(att.beam_response_at_cone_edge) + 16)} textAnchor="end" className="tx-archive">
        B = {att.beam_response_at_cone_edge} at the cone edge
      </text>
      {theta !== null ? (
        <g data-cursor="beam" pointerEvents="none">
          <line x1={px(sx(theta))} x2={px(sx(theta))} y1={A.y0} y2={A.y1} className="c-cursor" />
          <circle cx={px(sx(theta))} cy={px(sy(beamResponse(theta, fwhm)))} r={5} className="f-archive" stroke="var(--text)" strokeWidth={1.5} />
        </g>
      ) : null}
      <rect
        x={A.x0}
        y={A.y0}
        width={A.x1 - A.x0}
        height={A.y1 - A.y0}
        className={theta !== null ? "c-hit c-hot c-active" : "c-hit c-hot"}
        tabIndex={0}
        aria-label={`Beam response B(θ) for a ${fwhm} arcminute FWHM beam: use the left and right arrow keys to move the offset θ`}
        data-hot="beam-cursor"
        onPointerMove={onMove}
        onPointerDown={onMove}
        // A touch keeps its reading after the finger lifts; a mouse clears it on leaving.
        onPointerLeave={(e) => e.pointerType !== "touch" && showTheta(null)}
        onFocus={() => showTheta(theta ?? med)}
        onBlur={() => showTheta(null)}
        onKeyDown={onKey}
      />

      {/* Median EIRP_min penalty, split into its two factors (log axis from 1x). */}
      <text x={A.x0} y={termY[0]! - 16} className="c-sans">
        EIRP_min penalty of a median background star vs a median primary (log scale)
      </text>
      {terms.map((t, i) => (
        <g key={t.key} data-term={t.key} {...bind(`term-${t.key}`, `${t.label}: raises a median background star's EIRP_min by ${fmtFactor(t.factor)} over a median on-axis primary`)}>
          <rect x={6} y={termY[i]! - 4} width={A.x1 + 300} height={22} className="c-hit" />
          <rect x={A.x0} y={termY[i]!} width={px(Math.max(1.5, t.fraction * (A.x1 - A.x0)))} height={14} className="t-archive" />
          <text x={px(A.x0 + Math.max(1.5, t.fraction * (A.x1 - A.x0)) + 6)} y={termY[i]! + 11} className="c-strong">
            {fmtFactor(t.factor)}
          </text>
          <text x={A.x1 + 96} y={termY[i]! + 11} className="c-sans">
            {t.label}
          </text>
        </g>
      ))}

      {/* -------------------------------------------- (b) EIG, illustrative */}
      <text x={B.x0 - 130} y={16} className="c-title">
        (b) Information gained from the null [bits]
      </text>
      <text x={B.x0 - 130} y={32} className="tx-illustrative c-small">
        ILLUSTRATIVE inputs in both modes — not a verified bound
      </text>
      {bars.map((bar, i) => {
        const y = B.y0 + i * (BAR_H + 10) + (i >= 2 ? 22 : 0);
        const w = Math.max(1.5, bar.fraction * barW);
        return (
          <g
            key={`${bar.mode}-${bar.kind}`}
            data-mode={bar.mode}
            data-kind={bar.kind}
            {...bind(
              `eig-${bar.mode}-${bar.kind}`,
              `${bar.mode} (${bar.physical ? "physical" : "unphysical"}) · ${bar.kind} EIG = ${fmtBits(bar.bits)} bits · ILLUSTRATIVE inputs, not a verified bound`,
            )}
          >
            <rect x={B.x0 - 130} y={y - 2} width={W - (B.x0 - 130)} height={BAR_H + 4} className="c-hit" />
            {bar.kind === "predicted" ? (
              <text x={B.x0 - 130} y={y - 6} className="c-strong">
                {bar.mode} · {bar.physical ? "physical" : "unphysical"}
              </text>
            ) : null}
            <text x={B.x0 - 8} y={y + BAR_H - 6} textAnchor="end" className="c-sans">
              {bar.kind}
            </text>
            <rect x={B.x0} y={y} width={px(w)} height={BAR_H} className="t-illustrative" fill={`url(#${hatch})`} opacity={bar.kind === "predicted" ? 0.6 : 1} />
            <text x={px(B.x0 + w + 6)} y={y + BAR_H - 6} className="tx-illustrative" fontWeight={bar.kind === "realized" ? 700 : 400}>
              {fmtBits(bar.bits)}
            </text>
          </g>
        );
      })}
      <line x1={B.x0} x2={B.x0} y1={B.y0 - 14} y2={B.y0 + 4 * (BAR_H + 10) + 18} className="c-axis" />
    </ChartFigure>
  );
}
