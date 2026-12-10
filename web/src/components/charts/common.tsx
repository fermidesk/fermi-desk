// Shared pieces of the native-SVG charts (DESIGN.md Sec. 1 law 3: no charting library, no
// external assets). Tier colours come from CSS classes only (styles.css, "v0.2.3b" block).
import { useId, useState, type ReactNode } from "react";
import type { TierClass } from "../../lib/format";

/** A DOM-safe id for SVG <defs> (React's useId contains characters invalid in url(#...)). */
export function useChartId(prefix: string): string {
  return `${prefix}-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

/** Amber diagonal hatching: the fill of every illustrative_calibration mark. */
export function AmberHatch({ id }: { id: string }) {
  return (
    <pattern id={id} patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">
      <rect width="6" height="6" fill="rgba(245, 158, 11, 0.12)" />
      <rect width="2.4" height="6" fill="rgba(245, 158, 11, 0.6)" />
    </pattern>
  );
}

/** Fill class of a solid (verified or model) tier; illustrative marks use the hatch instead. */
export const TIER_FILL: Record<TierClass, string> = {
  published: "t-published",
  archive: "t-archive",
  illustrative: "t-illustrative",
  model: "t-model",
  unknown: "t-unknown",
};

export const TIER_STROKE: Record<TierClass, string> = {
  published: "s-published",
  archive: "s-archive",
  illustrative: "s-illustrative",
  model: "s-model",
  unknown: "s-warn",
};

export const TIER_TEXT: Record<TierClass, string> = {
  published: "tx-published",
  archive: "tx-archive",
  illustrative: "tx-illustrative",
  model: "",
  unknown: "tx-warn",
};

/** One exact-value readout: what the hovered / focused mark is, in words and numbers. */
export interface ReadoutItem {
  key: string;
  text: string;
}

/** Props spread onto a hoverable, keyboard-focusable SVG mark (usually a <g>). */
export interface HotProps {
  tabIndex: 0;
  className: string;
  "aria-label": string;
  "data-hot": string;
  onMouseEnter: () => void;
  onMouseLeave: () => void;
  onFocus: () => void;
  onBlur: () => void;
}

/**
 * Interactive readout of a chart (DESIGN.md Sec. 3): `bind(key, text)` makes a mark
 * pointer-hoverable and keyboard-focusable (Tab), and the figure's readout line shows its
 * exact value. The text is built by the caller from the same receipt values the SVG draws,
 * so a readout can never disagree with the chart. Existing SVG text and <title> elements are
 * kept; the readout adds to them.
 */
export function useReadout(hint: string) {
  const [active, setActive] = useState<ReadoutItem | null>(null);
  const clear = (key: string) => setActive((a) => (a?.key === key ? null : a));
  const bind = (key: string, text: string): HotProps => ({
    tabIndex: 0,
    className: active?.key === key ? "c-hot c-active" : "c-hot",
    "aria-label": text,
    "data-hot": key,
    onMouseEnter: () => setActive({ key, text }),
    onMouseLeave: () => clear(key),
    onFocus: () => setActive({ key, text }),
    onBlur: () => clear(key),
  });
  return { active, setActive, bind, readout: { active, hint } };
}

/** Map a pointer event onto the chart's viewBox coordinates (null outside a rendered SVG). */
export function svgPoint(e: { clientX: number; clientY: number; currentTarget: Element }): { x: number; y: number } | null {
  const svg = e.currentTarget instanceof SVGSVGElement ? e.currentTarget : (e.currentTarget as SVGElement).ownerSVGElement;
  const ctm = svg?.getScreenCTM();
  if (!svg || !ctm) return null;
  const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(ctm.inverse());
  return { x: p.x, y: p.y };
}

/** Figure wrapper: responsive SVG (viewBox), accessible name, and a plain-English caption. */
export function ChartFigure({
  id,
  label,
  width,
  height,
  caption,
  readout,
  children,
}: {
  /** Registry id from DESIGN.md Sec. 3 ("V4" ... "V9"), exposed as data-viz for audits. */
  id: string;
  label: string;
  width: number;
  height: number;
  caption?: ReactNode;
  /** Interactive readout state from `useReadout` (charts with focusable marks). */
  readout?: { active: ReadoutItem | null; hint: string };
  children: ReactNode;
}) {
  return (
    <figure className="chart-fig" data-viz={id}>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="chart"
        // A chart with focusable marks is a group (an img role would hide its marks from assistive tech).
        role={readout ? "group" : "img"}
        aria-label={label}
        preserveAspectRatio="xMidYMid meet"
      >
        {children}
      </svg>
      {readout ? (
        <p className={readout.active ? "chart-readout on" : "chart-readout"} aria-live="polite" data-readout={id}>
          {readout.active ? readout.active.text : <span className="muted">{readout.hint}</span>}
        </p>
      ) : null}
      {caption ? <figcaption>{caption}</figcaption> : null}
    </figure>
  );
}
