// Shared pieces of the native-SVG charts (DESIGN.md Sec. 1 law 3: no charting library, no
// external assets). Tier colours come from CSS classes only (styles.css, "v0.2.3b" block).
import { useId, type ReactNode } from "react";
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

/** Figure wrapper: responsive SVG (viewBox), accessible name, and a plain-English caption. */
export function ChartFigure({
  id,
  label,
  width,
  height,
  caption,
  children,
}: {
  /** Registry id from DESIGN.md Sec. 3 ("V4" ... "V9"), exposed as data-viz for audits. */
  id: string;
  label: string;
  width: number;
  height: number;
  caption?: ReactNode;
  children: ReactNode;
}) {
  return (
    <figure className="chart-fig" data-viz={id}>
      <svg viewBox={`0 0 ${width} ${height}`} className="chart" role="img" aria-label={label} preserveAspectRatio="xMidYMid meet">
        {children}
      </svg>
      {caption ? <figcaption>{caption}</figcaption> : null}
    </figure>
  );
}
