// V4 (DESIGN.md Sec. 3): diverging log10 BF channel bar on the Jeffreys scale.
// Layout math lives in lib/jeffreys.ts; this file only draws it.
import { fmtLog10 } from "../../lib/format";
import { JEFFREYS_BAND_LABEL, headlineSentence, layoutJeffreys, type TermInput } from "../../lib/jeffreys";
import { px } from "../../lib/svg";
import { AmberHatch, ChartFigure, TIER_FILL, useChartId } from "./common";

const W = 860;
const X0 = 176;
const X1 = 716;
const TOP = 44;
const ROW_H = 16;
const ROW_GAP = 9;

export function JeffreysBar({
  terms,
  headline,
  policy,
  numerator,
  denominator,
  headlineIllustrative,
}: {
  terms: readonly TermInput[];
  /** The REPORTED headline log10 BF (verified by default). */
  headline: number | null;
  policy: string | null;
  numerator: string;
  denominator: string;
  /** True when the reported headline folds illustrative channels in (drawn amber). */
  headlineIllustrative: boolean;
}) {
  const hatch = useChartId("v4-hatch");
  const L = layoutJeffreys(terms, headline, { x0: X0, x1: X1, y0: TOP, rowHeight: ROW_H, rowGap: ROW_GAP });
  const yHead = L.plot.y1 + 20;
  const yAxis = yHead + 22;
  const H = yAxis + 34;
  const bandTop = TOP - 8;
  const bandBottom = yAxis;
  const bandMid = (kind: string) => {
    const b = L.bands.find((x) => x.kind === kind && x.x0 >= L.xZero - 0.01);
    return b ? (b.x0 + b.x1) / 2 : null;
  };
  return (
    <ChartFigure
      id="V4"
      label={`Diverging log10 Bayes factor bar on the Jeffreys scale: reported headline ${fmtLog10(headline, 5)}`}
      width={W}
      height={H}
      caption={
        <>
          {headlineSentence(headline, numerator, denominator)} Bars are drawn to true scale on a fixed ±{L.halfWidth} axis: a bar too short to see{" "}
          <i>is</i> the result. Hatched amber terms are illustrative and enter the headline only when you opt in.
        </>
      }
    >
      <defs>
        <AmberHatch id={hatch} />
      </defs>
      {L.bands.map((b, i) => (
        <rect key={i} x={px(b.x0)} y={bandTop} width={px(b.x1 - b.x0)} height={bandBottom - bandTop} className={`band-${b.kind}`} />
      ))}
      {(["null", "substantial", "strong", "decisive"] as const).map((k) => {
        const x = k === "null" ? L.xZero : bandMid(k);
        return x === null ? null : (
          <text key={k} x={px(x)} y={bandTop - 6} textAnchor="middle" className="c-small c-sans">
            {k === "null" ? "null" : JEFFREYS_BAND_LABEL[k]}
          </text>
        );
      })}
      <text x={X0} y={14} className="c-sans">
        ← favours {denominator}
      </text>
      <text x={X1} y={14} textAnchor="end" className="c-sans">
        favours {numerator} →
      </text>
      {L.edges.map((e) => (
        <g key={e.value}>
          <line x1={px(e.x)} x2={px(e.x)} y1={bandTop} y2={bandBottom} className="c-guide" />
          <text x={px(e.x)} y={yAxis + 14} textAnchor="middle" className="c-strong">
            {e.value > 0 ? `+${e.value}` : `−${Math.abs(e.value)}`}
          </text>
        </g>
      ))}
      <line x1={px(L.xZero)} x2={px(L.xZero)} y1={bandTop} y2={bandBottom} className="c-zero" />
      <text x={px(L.xZero)} y={yAxis + 14} textAnchor="middle" className="c-strong">
        0
      </text>
      <line x1={X0} x2={X1} y1={yAxis} y2={yAxis} className="c-axis" />
      <text x={(X0 + X1) / 2} y={yAxis + 28} textAnchor="middle" className="c-sans">
        log10 Bayes factor · Jeffreys edges at ±0.5, ±1, ±2
      </text>

      {L.rows.map((r) => {
        const width = Math.max(0, r.x1 - r.x0);
        const illustrative = r.tier === "illustrative";
        return (
          <g key={r.term} data-term={r.term} data-tier={r.tier} data-in-headline={r.inHeadline}>
            <text x={X0 - 10} y={r.y + ROW_H - 4} textAnchor="end" className="c-strong">
              {r.term}
            </text>
            <rect
              x={px(r.x0)}
              y={r.y}
              width={px(width)}
              height={ROW_H}
              className={TIER_FILL[r.tier]}
              {...(illustrative ? { fill: `url(#${hatch})` } : {})}
            />
            {r.xValue !== null ? <line x1={px(r.xValue)} x2={px(r.xValue)} y1={r.y - 2} y2={r.y + ROW_H + 2} className={illustrative ? "s-illustrative" : r.tier === "model" ? "s-model" : r.tier === "published" ? "s-published" : "s-archive"} strokeWidth={2} /> : null}
            <text x={X1 + 10} y={r.y + ROW_H - 4} className={illustrative ? "tx-illustrative" : "c-strong"}>
              {fmtLog10(r.log10Bf, 4)}
            </text>
            <text x={W - 4} y={r.y + ROW_H - 4} textAnchor="end" className="c-small c-sans">
              {r.inHeadline ? "in headline" : "held out"}
            </text>
          </g>
        );
      })}

      {/* Reported headline: a diamond on its own row plus a hairline through the term rows. */}
      <text x={X0 - 10} y={yHead + 4} textAnchor="end" className={headlineIllustrative ? "tx-illustrative" : "tx-published"} fontWeight={700}>
        HEADLINE
      </text>
      {L.xHeadline !== null ? (
        <g data-marker="headline">
          <line x1={px(L.xHeadline)} x2={px(L.xHeadline)} y1={TOP - 4} y2={yHead} className={headlineIllustrative ? "s-illustrative" : "s-published"} strokeWidth={1} />
          <path
            d={`M${px(L.xHeadline)} ${yHead - 8} l8 8 l-8 8 l-8 -8 Z`}
            className={headlineIllustrative ? "f-illustrative" : "f-published"}
            stroke="var(--bg)"
            strokeWidth={1.5}
          />
        </g>
      ) : null}
      <text x={X1 + 10} y={yHead + 4} className={headlineIllustrative ? "tx-illustrative" : "tx-published"} fontWeight={700}>
        {fmtLog10(headline, 4)}
      </text>
      <text x={W - 4} y={yHead + 4} textAnchor="end" className="c-small c-sans">
        {policy === "verified_channels_only" ? "verified" : policy === "including_illustrative_channels" ? "illustrative" : ""}
      </text>
    </ChartFigure>
  );
}
