// V5 (DESIGN.md Sec. 3): reactive Galactic disk & bubble schematic. Two regimes side by
// side, each as a top-down disk and an edge-on slice on the same horizontal scale. Geometry
// and counts come from lib/galaxy.ts (receipt-driven); this file only draws them.
import type { RegimeSchematic, SchematicModel } from "../../lib/galaxy";
import { expectedOriginsText, fmtKpc, fmtLookback, regimeCaption } from "../../lib/galaxy";
import { px } from "../../lib/svg";
import { ChartFigure, useChartId, useReadout, type HotProps } from "./common";

const W = 860;
const H = 392;
const PANEL_W = 412;
const GAP = 36;
/** Top-down view box of one panel (pixels). */
const TOP_Y = 34;
const TOP_H = 236;
/** Edge-on slice. */
const EDGE_Y = 322;
const EDGE_HALF = 36;
/** Horizontal half-extent shown in each panel [kpc]; the disk radius is 15 kpc. */
const VIEW_KPC = 28;

const VALIDITY_TEXT = { ok: "ok", violated: "LOCAL APPROX VIOLATED", finite: "VALID (FINITE GALAXY)" } as const;
const VALIDITY_CLASS = { ok: "", violated: "tx-warn", finite: "tx-archive" } as const;

function Panel({ m, r, x0, ids, hot }: { m: SchematicModel; r: RegimeSchematic; x0: number; ids: { view: string; disk: string; slab: string; fade: string }; hot: HotProps }) {
  const s = PANEL_W / 2 / VIEW_KPC; // px per kpc, shared by both projections
  const cx = x0 + PANEL_W / 2;
  const cy = TOP_Y + TOP_H / 2;
  const sunX = cx + m.rSunKpc * s;
  const rGal = m.rGalKpc * s;
  const thin = m.geometry === "thin_disk_2d";
  // Vertical exaggeration of the edge-on slice: the half-thickness h_z is drawn 11 px tall.
  const zScale = 11 / m.hZKpc;
  const exaggeration = zScale / s;
  const slabHalf = m.hZKpc * zScale;
  const slabX0 = m.finite ? cx - rGal : x0;
  const slabX1 = m.finite ? cx + rGal : x0 + PANEL_W;
  const rMax = r.rMaxKpc ?? 0;
  const rMin = r.rMinKpc;
  const bubbleClass = r.hypothetical ? "bubble-hypo" : "bubble";

  return (
    <g data-regime={r.hypothesisId} data-validity={r.validity} {...hot}>
      <rect x={x0} y={0} width={PANEL_W} height={EDGE_Y + EDGE_HALF} className="c-hit" />
      <defs>
        <clipPath id={ids.view}>
          <rect x={x0} y={TOP_Y} width={PANEL_W} height={TOP_H} />
        </clipPath>
        <clipPath id={ids.disk}>
          <circle cx={cx} cy={cy} r={rGal} />
        </clipPath>
        <clipPath id={ids.slab}>
          <rect x={slabX0} y={EDGE_Y - (m.profile === "exponential" ? 3 * slabHalf : slabHalf)} width={slabX1 - slabX0} height={2 * (m.profile === "exponential" ? 3 * slabHalf : slabHalf)} />
        </clipPath>
        <radialGradient id={ids.fade} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="rgb(135, 150, 168)" stopOpacity="0.42" />
          <stop offset="35%" stopColor="rgb(135, 150, 168)" stopOpacity="0.16" />
          <stop offset="100%" stopColor="rgb(135, 150, 168)" stopOpacity="0.03" />
        </radialGradient>
      </defs>

      {/* ------------------------------------------------ top-down projection */}
      <text x={x0} y={14} className="c-title">
        {r.hypothesisId}
      </text>
      <text x={x0} y={28} className="c-small">
        v = {r.speedC ?? "—"} c · front {m.marginalized && rMin !== null ? `${fmtKpc(rMin)}–${fmtKpc(r.rMaxKpc)}` : fmtKpc(r.rMaxKpc)} · E[origins in R_gal] = {expectedOriginsText(r)}
      </text>
      <text x={x0 + PANEL_W} y={14} textAnchor="end" className={VALIDITY_CLASS[r.validity]} fontWeight={700}>
        {VALIDITY_TEXT[r.validity]}
      </text>
      <rect x={x0} y={TOP_Y} width={PANEL_W} height={TOP_H} className="c-frame" />
      <g clipPath={`url(#${ids.view})`}>
        {m.finite ? null : <rect x={x0} y={TOP_Y} width={PANEL_W} height={TOP_H} className="galaxy-sheet" />}
        <circle cx={cx} cy={cy} r={rGal} className={m.finite && m.profile === "uniform" ? "galaxy-disk" : "f-none"} {...(m.finite && m.profile === "exponential" ? { fill: `url(#${ids.fade})` } : {})} />
        {/* Fronts: clipped to the disk when the Galaxy is finite (origins and fronts end at R_gal). */}
        <g clipPath={m.finite ? `url(#${ids.disk})` : undefined}>
          {r.sites.map((site, i) => {
            const bx = cx + site.xKpc * s;
            const by = cy - site.yKpc * s;
            return (
              <g key={i}>
                {m.marginalized && rMin !== null ? <circle cx={px(bx)} cy={px(by)} r={px(rMax * site.ageFrac * s)} className="bubble-outer" /> : null}
                <circle cx={px(bx)} cy={px(by)} r={px(Math.max(1.2, (m.marginalized && rMin !== null ? rMin : rMax) * site.ageFrac * s))} className={bubbleClass} />
                <circle cx={px(bx)} cy={px(by)} r={1.3} className="f-text" />
              </g>
            );
          })}
        </g>
        {/* Disk edge: a real boundary only under finite_disk_3d. */}
        <circle cx={cx} cy={cy} r={rGal} className={m.finite ? "s-archive" : "c-guide"} strokeWidth={m.finite ? 2 : 1} />
        {/* 8 kpc local validity radius around the Sun: only the infinite-disk modes have one. */}
        {m.finite ? null : (
          <circle cx={px(sunX)} cy={cy} r={px(m.localValidityKpc * s)} className={r.validity === "violated" ? "s-warn" : "c-guide"} strokeWidth={r.validity === "violated" ? 2 : 1} data-ring="local-validity" />
        )}
        <path d={`M${cx - 4} ${cy} h8 M${cx} ${cy - 4} v8`} className="c-axis" />
        <circle cx={px(sunX)} cy={cy} r={3.2} className="sun-dot" />
        <circle cx={px(sunX)} cy={cy} r={6} className="s-neutral" />
      </g>
      <text x={cx + 6} y={cy + 14} className="c-small">
        GC
      </text>
      <text x={px(sunX + 9)} y={cy - 8} className="c-small c-strong">
        Sun · {m.rSunKpc} kpc
      </text>
      <text x={x0 + PANEL_W - 8} y={TOP_Y + TOP_H - 8} textAnchor="end" className={m.finite ? "tx-archive" : "c-small"}>
        R_gal = {m.rGalKpc} kpc{m.finite ? " · disk edge" : " · reference only, no edge"}
      </text>
      {m.finite ? null : (
        <text x={px(sunX)} y={px(cy + m.localValidityKpc * s + 13)} textAnchor="middle" className={r.validity === "violated" ? "tx-warn" : "c-small"}>
          {m.localValidityKpc} kpc local limit{r.tValidKyr !== null ? ` · T_valid = ${r.tValidKyr.toFixed(1)} kyr` : ""}
        </text>
      )}
      {r.hypothetical ? (
        <text x={x0 + 8} y={TOP_Y + 15} className="c-small c-sans">
          dashed: one hypothetical origin (fewer than one expected)
        </text>
      ) : null}
      {rMax > 2 * VIEW_KPC ? (
        <text x={x0 + 8} y={TOP_Y + (r.hypothetical ? 29 : 15)} className="c-small c-sans">
          its {fmtKpc(r.rMaxKpc)} front covers this whole view{m.finite ? " (clipped to the disk)" : ""}
        </text>
      ) : null}

      {/* ---------------------------------------------------- edge-on slice */}
      <text x={x0} y={EDGE_Y - EDGE_HALF - 6} className="c-small c-sans">
        edge-on{thin ? " · 2D sheet, no thickness" : ` · h_z = ${Math.round(m.hZKpc * 1000)} pc, vertical ×${exaggeration.toFixed(0)}`}
        {m.profile === "exponential" ? " · exponential in R and |z|" : ""}
      </text>
      <rect x={x0} y={EDGE_Y - EDGE_HALF} width={PANEL_W} height={2 * EDGE_HALF} className="c-frame" />
      {thin ? null : m.profile === "exponential" ? (
        <>
          <rect x={slabX0} y={EDGE_Y - 3 * slabHalf} width={slabX1 - slabX0} height={6 * slabHalf} className="galaxy-sheet" />
          <rect x={slabX0} y={EDGE_Y - 2 * slabHalf} width={slabX1 - slabX0} height={4 * slabHalf} className="galaxy-sheet" />
          <rect x={slabX0} y={EDGE_Y - slabHalf} width={slabX1 - slabX0} height={2 * slabHalf} className="galaxy-disk" />
        </>
      ) : (
        <rect x={slabX0} y={EDGE_Y - slabHalf} width={slabX1 - slabX0} height={2 * slabHalf} className="galaxy-disk" />
      )}
      <line x1={slabX0} x2={slabX1} y1={EDGE_Y} y2={EDGE_Y} className={thin ? "s-neutral" : "c-guide"} strokeWidth={thin ? 2 : 1} />
      {m.finite ? (
        <>
          <line x1={slabX0} x2={slabX0} y1={EDGE_Y - EDGE_HALF + 4} y2={EDGE_Y + EDGE_HALF - 4} className="s-archive" strokeWidth={2} />
          <line x1={slabX1} x2={slabX1} y1={EDGE_Y - EDGE_HALF + 4} y2={EDGE_Y + EDGE_HALF - 4} className="s-archive" strokeWidth={2} />
        </>
      ) : null}
      <g clipPath={thin ? undefined : `url(#${ids.slab})`}>
        {r.sites.map((site, i) => {
          const bx = cx + site.xKpc * s;
          const radius = (m.marginalized && rMin !== null ? rMin : rMax) * site.ageFrac;
          if (thin) {
            const a = Math.max(slabX0, bx - radius * s);
            const b = Math.min(slabX1, bx + radius * s);
            return <line key={i} x1={px(a)} x2={px(Math.max(b, a + 2.4))} y1={EDGE_Y} y2={EDGE_Y} className="s-neutral" strokeWidth={5} strokeDasharray={r.hypothetical ? "6 4" : undefined} opacity={0.75} />;
          }
          const by = EDGE_Y - site.zFrac * slabHalf * 0.8;
          return <ellipse key={i} cx={px(bx)} cy={px(by)} rx={px(Math.max(1.2, radius * s))} ry={px(Math.max(1.2, radius * zScale))} className={bubbleClass} />;
        })}
      </g>
      <circle cx={px(sunX)} cy={px(EDGE_Y - m.zSunKpc * zScale)} r={3} className="sun-dot" />
      <text x={px(sunX + 7)} y={EDGE_Y - 14} className="c-small">
        Sun
      </text>
    </g>
  );
}

export function GalaxySchematic({ model }: { model: SchematicModel }) {
  const base = useChartId("v5");
  const { bind, readout } = useReadout("Hover or Tab to a regime for its front size, expected origins and validity verdict.");
  const t = model.lookbackGyr;
  const windowText = t ? (t[0] === t[1] ? `T = ${fmtLookback(t[0])}` : `T from ${fmtLookback(t[0])} to ${fmtLookback(t[1])} (marginalised; solid = youngest node, dashed = oldest)`) : "T unavailable";
  return (
    <ChartFigure
      id="V5"
      label={`Galactic disk and settlement-front schematic for ${model.regimes.map((r) => r.hypothesisId).join(" and ")} under ${model.geometry}`}
      width={W}
      height={H}
      readout={readout}
      caption={
        <>
          Schematic, drawn to scale horizontally for {windowText}. Front sizes, expected origin counts and the validity verdict are read from the receipt;
          origin positions are a fixed illustrative pattern drawn from the selected density profile, not data.{" "}
          {model.regimes.map((r) => (
            <span key={r.hypothesisId}>
              <b>{r.hypothesisId}:</b> {regimeCaption(model, r)}{" "}
            </span>
          ))}
        </>
      }
    >
      {model.regimes.slice(0, 2).map((r, i) => (
        <Panel
          key={r.hypothesisId}
          m={model}
          r={r}
          x0={i * (PANEL_W + GAP)}
          ids={{ view: `${base}-view${i}`, disk: `${base}-disk${i}`, slab: `${base}-slab${i}`, fade: `${base}-fade${i}` }}
          hot={bind(`regime-${r.hypothesisId}`, `${r.hypothesisId} · v = ${r.speedC ?? "—"} c · ${regimeCaption(model, r)}`)}
        />
      ))}
    </ChartFigure>
  );
}
