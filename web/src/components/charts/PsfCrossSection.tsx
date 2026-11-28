// V8a (DESIGN.md Sec. 3): 1D PSF cross-section. Gaussians with the MEASURED widths of the
// AllWISE Atlas and unsmoothed unWISE W3 PSFs, each with a neighbour 1 arcsec off-star, to
// show why Candidate D hides inside the Atlas PSF and why close blends stay unresolved.
// Math lives in lib/psf.ts; this file only draws it.
import { CANDIDATE_D_OFFSET_ARCSEC, overlapRows, profileCurve, psfReading, type PsfSource } from "../../lib/psf";
import { linePath, linearScale, px } from "../../lib/svg";
import { ChartFigure } from "./common";

const W = 860;
const H = 284;
const M = { l: 56, r: 196, t: 22, b: 44 };
const SPAN = 16;

const WIDTH: Record<PsfSource["key"], number> = { atlas: 3, unwise: 2, nominal: 1.2 };

export function PsfCrossSection({ sources, blendLimitArcsec }: { sources: readonly PsfSource[]; blendLimitArcsec: number }) {
  const sx = linearScale([-SPAN, SPAN], [M.l, W - M.r]);
  const sy = linearScale([0, 1.08], [H - M.b, M.t]);
  const rows = overlapRows(sources, blendLimitArcsec);
  const measured = sources.filter((s) => s.key !== "nominal");
  const nominal = sources.find((s) => s.key === "nominal");
  return (
    <ChartFigure
      id="V8-psf"
      label={`One-dimensional W3 point-spread-function cross-sections: ${sources.map((s) => `${s.label} ${s.fwhmArcsec.toFixed(2)} arcsec`).join(", ")}`}
      width={W}
      height={H}
      caption={
        <>
          {psfReading(rows, blendLimitArcsec)} Curves are Gaussians with the measured FWHM (cyan, <code>reproduced_archive</code>); dashed curves are
          the same PSF centred on a source {CANDIDATE_D_OFFSET_ARCSEC.toFixed(0)}″ away.
        </>
      }
    >
      {[0, 0.5, 1].map((v) => (
        <g key={v}>
          <line x1={M.l} x2={W - M.r} y1={px(sy(v))} y2={px(sy(v))} className={v === 0.5 ? "c-guide" : "c-grid"} />
          <text x={M.l - 6} y={px(sy(v) + 4)} textAnchor="end">
            {v === 0.5 ? "½ max" : v.toFixed(1)}
          </text>
        </g>
      ))}
      {[-15, -10, -5, 0, 5, 10, 15].map((t) => (
        <g key={t}>
          <line x1={px(sx(t))} x2={px(sx(t))} y1={H - M.b} y2={H - M.b + 5} className="c-axis" />
          <text x={px(sx(t))} y={H - M.b + 18} textAnchor="middle">
            {t === 0 ? "0″ (star)" : `${t > 0 ? "+" : "−"}${Math.abs(t)}″`}
          </text>
        </g>
      ))}
      <line x1={M.l} x2={W - M.r} y1={H - M.b} y2={H - M.b} className="c-axis" />
      <text x={(M.l + W - M.r) / 2} y={H - 6} textAnchor="middle" className="c-sans">
        offset across the star
      </text>
      <text x={14} y={(M.t + H - M.b) / 2} textAnchor="middle" transform={`rotate(-90 14 ${(M.t + H - M.b) / 2})`} className="c-sans">
        normalised W3 profile
      </text>

      {/* Where the neighbours sit: Candidate D's galaxy and the close-blend limit. */}
      {[
        { x: CANDIDATE_D_OFFSET_ARCSEC, label: `${CANDIDATE_D_OFFSET_ARCSEC.toFixed(0)}″ · Candidate D galaxy`, dy: 0 },
        { x: blendLimitArcsec, label: `${blendLimitArcsec}″ · close-blend limit`, dy: 13 },
      ].map((g) => (
        <g key={g.x} data-guide={g.x}>
          <line x1={px(sx(g.x))} x2={px(sx(g.x))} y1={M.t + 18} y2={H - M.b} className="s-warn" strokeWidth={1} strokeDasharray="2 3" />
          <text x={px(sx(g.x) + 5)} y={M.t + 6 + g.dy} className="tx-warn c-small">
            {g.label}
          </text>
        </g>
      ))}

      {nominal ? <path d={linePath(profileCurve(nominal.fwhmArcsec, 0, SPAN).map(([x, y]) => [sx(x), sy(y)] as const))} className="s-model" strokeWidth={WIDTH.nominal} strokeDasharray="1 4" data-profile="nominal" /> : null}
      {measured.map((s) => (
        <g key={s.key} data-profile={s.key}>
          <path d={linePath(profileCurve(s.fwhmArcsec, CANDIDATE_D_OFFSET_ARCSEC, SPAN).map(([x, y]) => [sx(x), sy(y)] as const))} className="s-archive" strokeWidth={1.2} strokeDasharray="5 4" opacity={0.75} />
          <path d={linePath(profileCurve(s.fwhmArcsec, 0, SPAN).map(([x, y]) => [sx(x), sy(y)] as const))} className="s-archive" strokeWidth={WIDTH[s.key]} />
          {/* FWHM bracket at half maximum. */}
          <line x1={px(sx(-s.fwhmArcsec / 2))} x2={px(sx(s.fwhmArcsec / 2))} y1={px(sy(0.5))} y2={px(sy(0.5))} className="s-archive" strokeWidth={1} opacity={0.5} />
        </g>
      ))}

      {/* Direct labels in the right gutter. */}
      {sources.map((s, i) => (
        <g key={s.key} transform={`translate(${W - M.r + 14}, ${M.t + 14 + i * 46})`}>
          <line x1={0} x2={26} y1={-4} y2={-4} className={s.key === "nominal" ? "s-model" : "s-archive"} strokeWidth={WIDTH[s.key]} strokeDasharray={s.key === "nominal" ? "1 4" : undefined} />
          <text x={32} y={0} className={s.key === "nominal" ? "c-strong" : "tx-archive"} fontWeight={700}>
            {s.fwhmArcsec.toFixed(2)}″ FWHM
          </text>
          <text x={0} y={14} className="c-small c-sans">
            {s.label}
          </text>
          {s.halfmaxArcsec !== null ? (
            <text x={0} y={27} className="c-small">
              {s.halfmaxArcsec.toFixed(2)}″ direct half-max
            </text>
          ) : (
            <text x={0} y={27} className="c-small c-sans">
              reference value
            </text>
          )}
        </g>
      ))}
    </ChartFigure>
  );
}
