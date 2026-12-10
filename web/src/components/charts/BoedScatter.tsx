// V9 (DESIGN.md Sec. 3): BOED priority scatter. Tier-1 archival jobs by effort (hours) and
// expected information gain (bits) on log-log axes, with diagonal bits/hr contours. A
// completed job keeps its registered prediction and shows the realized value beside it.
// Math lives in lib/boed.ts; this file only draws it.
//
// Tier discipline: every EIG value here depends on an illustrative input (the calibration
// bracket or the transmitter model), so every marker is amber. Status is carried by shape:
// dashed ring = prediction of a completed job, filled diamond = its realized value, solid
// ring = prediction of an open job.
import type { Tier1Job } from "../../api";
import { efficiencyContours, fmtEig, fmtHours, fmtRate, pointSummary, realizedShare, scatterDomains, scatterPoints } from "../../lib/boed";
import { decadesWithin, logScale, px } from "../../lib/svg";
import { ChartFigure, useReadout } from "./common";

const W = 860;
const M = { l: 70, r: 290, t: 18, b: 46 };
const LABEL_STEP = 72;

const tick = (v: number) => (v >= 0.01 && v < 1000 ? String(v) : `1e${Math.round(Math.log10(v))}`);

export function BoedScatter({ jobs }: { jobs: readonly Tier1Job[] }) {
  const { bind, readout } = useReadout("Hover or Tab to a job for its predicted (and realized) EIG, effort and bits per hour.");
  const points = scatterPoints(jobs);
  if (points.length === 0) return null;
  const d = scatterDomains(points);
  const H = Math.max(312, M.t + 12 + points.length * LABEL_STEP + 84);
  const sx = logScale(d.hours, [M.l, W - M.r]);
  const sy = logScale(d.bits, [H - M.b, M.t]);
  const contours = efficiencyContours(d);
  return (
    <ChartFigure
      id="V9"
      label={`BOED priority scatter of ${points.length} Tier-1 archival jobs: effort in hours against expected information gain in bits`}
      width={W}
      height={H}
      readout={readout}
      caption={
        <>
          Up and to the left is better: more bits for less effort. Diagonals are lines of equal efficiency (bits per hour), the queue's ranking key.{" "}
          {points.map((p) => (
            <span key={p.jobId}>{pointSummary(p)}. </span>
          ))}
          All values rest on illustrative inputs (amber) and are not verified bounds; a completed job's prediction is kept, never overwritten.
        </>
      }
    >
      {decadesWithin(d.hours[0], d.hours[1]).map((v) => (
        <g key={`x${v}`}>
          <line x1={px(sx(v))} x2={px(sx(v))} y1={M.t} y2={H - M.b} className="c-grid" />
          <text x={px(sx(v))} y={H - M.b + 16} textAnchor="middle">
            {tick(v)} h
          </text>
        </g>
      ))}
      {decadesWithin(d.bits[0], d.bits[1]).map((v) => (
        <g key={`y${v}`}>
          <line x1={M.l} x2={W - M.r} y1={px(sy(v))} y2={px(sy(v))} className="c-grid" />
          <text x={M.l - 6} y={px(sy(v) + 4)} textAnchor="end">
            {tick(v)}
          </text>
        </g>
      ))}
      <text x={(M.l + W - M.r) / 2} y={H - 8} textAnchor="middle" className="c-sans">
        effort: CPU + reviewer time [hours, log]
      </text>
      <text x={14} y={(M.t + H - M.b) / 2} textAnchor="middle" transform={`rotate(-90 14 ${(M.t + H - M.b) / 2})`} className="c-sans">
        expected information gain [bits, log]
      </text>

      {contours.map((c) => {
        const x1 = sx(c.a[0]);
        const y1 = sy(c.a[1]);
        const x2 = sx(c.b[0]);
        const y2 = sy(c.b[1]);
        const angle = (Math.atan2(y2 - y1, x2 - x1) * 180) / Math.PI;
        const lx = x1 + (x2 - x1) * 0.06 + 4;
        const ly = y1 + (y2 - y1) * 0.06 - 4;
        return (
          <g key={c.bitsPerHour} data-contour={c.bitsPerHour}>
            <line x1={px(x1)} y1={px(y1)} x2={px(x2)} y2={px(y2)} className="c-guide" />
            <text x={px(lx)} y={px(ly)} transform={`rotate(${angle.toFixed(1)} ${px(lx)} ${px(ly)})`} className="c-small">
              {fmtRate(c.bitsPerHour)}
            </text>
          </g>
        );
      })}

      {points.map((p, i) => {
        const x = sx(p.hours);
        const yPred = sy(p.predictedBits);
        const yReal = p.realized ? sy(p.realized.bits) : null;
        const labelY = M.t + 12 + i * LABEL_STEP;
        return (
          <g key={p.jobId} data-job={p.jobId} data-status={p.status} {...bind(`job-${p.jobId}`, `#${p.rank} ${pointSummary(p)} · illustrative inputs`)}>
            <circle cx={px(x)} cy={px(yPred)} r={13} className="c-hit" />
            <rect x={W - M.r + 12} y={labelY - 14} width={M.r - 14} height={60} className="c-hit" />
            {yReal !== null ? <line x1={px(x)} x2={px(x)} y1={px(yPred)} y2={px(yReal)} className="s-illustrative" strokeWidth={1.5} /> : null}
            <circle cx={px(x)} cy={px(yPred)} r={7} className="s-illustrative f-bg" strokeWidth={2} {...(p.completed ? {} : { style: { strokeDasharray: "none" } })}>
              <title>{pointSummary(p)}</title>
            </circle>
            <text x={px(x)} y={px(yPred + 3.5)} textAnchor="middle" className="tx-illustrative c-small" fontWeight={700}>
              {p.rank}
            </text>
            {yReal !== null ? (
              <path d={`M${px(x)} ${px(yReal - 7)} l7 7 l-7 7 l-7 -7 Z`} className="f-illustrative" stroke="var(--bg)" strokeWidth={1}>
                <title>{pointSummary(p)}</title>
              </path>
            ) : null}
            {/* Direct label in the right gutter; the number in the ring ties it to its marker. */}
            <text x={W - M.r + 18} y={labelY} className="c-strong">
              #{p.rank} {p.jobId.length > 34 ? `${p.jobId.slice(0, 33)}…` : p.jobId}
            </text>
            <text x={W - M.r + 18} y={labelY + 14} className="tx-illustrative">
              predicted {fmtEig(p.predictedBits)} bits over {fmtHours(p.hours)}
            </text>
            <text x={W - M.r + 18} y={labelY + 28} className="tx-illustrative">
              = {fmtEig(p.bitsPerHour)} bits/hr
            </text>
            <text x={W - M.r + 18} y={labelY + 42} className="c-strong">
              {p.completed ? (p.realized ? `completed · realized ${fmtEig(p.realized.bits)} bits (${realizedShare(p)})` : "completed") : p.status}
            </text>
          </g>
        );
      })}

      <g transform={`translate(${W - M.r + 18}, ${H - M.b - 44})`} className="c-small">
        <circle cx={6} cy={-3} r={6} className="s-illustrative f-bg" strokeWidth={2} />
        <text x={18} y={0} className="c-sans">
          prediction (job completed)
        </text>
        <path d="M6 9 l6 6 l-6 6 l-6 -6 Z" className="f-illustrative" />
        <text x={18} y={19} className="c-sans">
          realized (job completed)
        </text>
        <circle cx={6} cy={34} r={6} className="s-illustrative f-bg" strokeWidth={2} style={{ strokeDasharray: "none" }} />
        <text x={18} y={38} className="c-sans">
          prediction (job open)
        </text>
      </g>
    </ChartFigure>
  );
}
