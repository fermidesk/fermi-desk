// Compact V4 (DESIGN.md Sec. 3): the reported headline alone on the Jeffreys scale, for the
// Overview's Flagship Verdict Spotlight. Same layout math as the full channel bar
// (lib/jeffreys.ts), so the two can never disagree; only the headline marker is drawn.
import { fmtLog10 } from "../../lib/format";
import { jeffreysReading, layoutJeffreys } from "../../lib/jeffreys";
import { px } from "../../lib/svg";

const W = 360;
const X0 = 16;
const X1 = 344;
const BAND_TOP = 18;
const BAND_BOTTOM = 46;
const H = 72;

export function JeffreysGauge({
  value,
  illustrative,
  numerator,
  denominator,
}: {
  /** The REPORTED headline log10 BF (null while loading). */
  value: number | null;
  /** True when the headline folds illustrative channels in (drawn amber, never emerald). */
  illustrative: boolean;
  numerator: string | null;
  denominator: string | null;
}) {
  const L = layoutJeffreys([], value, { x0: X0, x1: X1, y0: BAND_TOP, rowHeight: 1, rowGap: 0 });
  const reading = jeffreysReading(value);
  const tone = illustrative ? "f-illustrative" : "f-published";
  const line = illustrative ? "s-illustrative" : "s-published";
  return (
    <figure className="chart-fig gauge" data-viz="V4-gauge">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="chart"
        role="img"
        aria-label={`Reported headline log10 Bayes factor ${fmtLog10(value, 4)} on the Jeffreys scale: ${reading.label}`}
        preserveAspectRatio="xMidYMid meet"
      >
        {L.bands.map((b, i) => (
          <rect key={i} x={px(b.x0)} y={BAND_TOP} width={px(b.x1 - b.x0)} height={BAND_BOTTOM - BAND_TOP} className={`band-${b.kind}`} />
        ))}
        {L.edges.map((e) => (
          <g key={e.value}>
            <line x1={px(e.x)} x2={px(e.x)} y1={BAND_TOP} y2={BAND_BOTTOM} className="c-guide" />
            <text x={px(e.x)} y={BAND_BOTTOM + 13} textAnchor="middle" className="c-small">
              {e.value > 0 ? `+${e.value}` : `−${Math.abs(e.value)}`}
            </text>
          </g>
        ))}
        <line x1={px(L.xZero)} x2={px(L.xZero)} y1={BAND_TOP - 2} y2={BAND_BOTTOM + 2} className="c-zero" />
        <text x={px(L.xZero)} y={BAND_TOP - 6} textAnchor="middle" className="c-small c-sans">
          null band
        </text>
        <line x1={X0} x2={X1} y1={BAND_BOTTOM} y2={BAND_BOTTOM} className="c-axis" />
        {denominator ? (
          <text x={X0} y={H - 2} className="c-small c-sans">
            ← {denominator}
          </text>
        ) : null}
        {numerator ? (
          <text x={X1} y={H - 2} textAnchor="end" className="c-small c-sans">
            {numerator} →
          </text>
        ) : null}
        {L.xHeadline !== null ? (
          <g data-marker="headline" className="gauge-marker">
            <line x1={px(L.xHeadline)} x2={px(L.xHeadline)} y1={BAND_TOP} y2={BAND_BOTTOM} className={line} strokeWidth={2} />
            <path d={`M${px(L.xHeadline)} ${BAND_TOP + 4} l8 10 l-8 10 l-8 -10 Z`} className={tone} stroke="var(--bg)" strokeWidth={1.5} />
          </g>
        ) : null}
      </svg>
    </figure>
  );
}
