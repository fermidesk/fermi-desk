// V4 (DESIGN.md Sec. 3): diverging log10 BF channel bar on the Jeffreys scale. Pure layout
// and reading helpers (unit-tested in jeffreys.test.ts). No I/O, no DOM.
//
// Sign convention: log10 BF = log10 [P(data | numerator) / P(data | denominator)]. A positive
// value favours the numerator and is drawn to the RIGHT; a negative value favours the
// denominator and is drawn to the LEFT. For the flagship pair that is Frequent/Slow on the
// right and Rare/Fast on the left.
import { worstTier, type TierClass } from "./format";
import { linearScale, steppedTicks } from "./svg";

/** Jeffreys thresholds on |log10 BF| (Jeffreys 1961, App. B; Kass & Raftery 1995). */
export const JEFFREYS_EDGES = [0.5, 1, 2] as const;

export type JeffreysKind = "null" | "substantial" | "strong" | "decisive" | "unknown";

export interface JeffreysReading {
  kind: JeffreysKind;
  /** Short band name. */
  label: string;
  /** Which side the value favours ("neither" inside the null band or at exactly 0). */
  side: "numerator" | "denominator" | "neither";
}

export const JEFFREYS_BAND_LABEL: Record<Exclude<JeffreysKind, "unknown">, string> = {
  null: "null · barely worth mentioning",
  substantial: "substantial",
  strong: "strong",
  decisive: "decisive",
};

/**
 * Band of a log10 Bayes factor. |log10 BF| < 0.5 is a NULL separation: it is reported as a
 * result in its own right and never dressed up as a preference (AGENTS.md law 5).
 */
export function jeffreysReading(log10Bf: number | null | undefined): JeffreysReading {
  if (log10Bf === null || log10Bf === undefined || !Number.isFinite(log10Bf)) {
    return { kind: "unknown", label: "not available", side: "neither" };
  }
  const a = Math.abs(log10Bf);
  const kind: JeffreysKind = a < 0.5 ? "null" : a < 1 ? "substantial" : a < 2 ? "strong" : "decisive";
  const side = kind === "null" || log10Bf === 0 ? "neither" : log10Bf > 0 ? "numerator" : "denominator";
  return { kind, label: JEFFREYS_BAND_LABEL[kind], side };
}

/**
 * Half-width of the symmetric axis: 2.5 by default (so the ±2 decisive edge is always on
 * screen), widened in whole units when any value lies beyond it. Never narrowed to make a
 * small number look large.
 */
export function jeffreysHalfWidth(values: readonly (number | null | undefined)[]): number {
  let max = 0;
  for (const v of values) if (typeof v === "number" && Number.isFinite(v)) max = Math.max(max, Math.abs(v));
  return max <= 2.3 ? 2.5 : Math.ceil(max * 1.1);
}

export interface TermInput {
  term: string;
  log10Bf: number | null;
  /** Data tiers of the term (empty = a model term such as earth_unreached). */
  tiers: readonly string[];
  inHeadline: boolean;
}

export interface BarRow extends TermInput {
  tier: TierClass;
  /** Bar extent in pixels (x0 <= x1); both equal the zero line for a null / missing value. */
  x0: number;
  x1: number;
  /** Pixel of the value itself (the end-cap tick); null when the value is missing. */
  xValue: number | null;
  y: number;
  height: number;
}

export interface Band {
  kind: Exclude<JeffreysKind, "unknown">;
  x0: number;
  x1: number;
}

export interface JeffreysLayout {
  halfWidth: number;
  xZero: number;
  /** Shaded bands, mirrored on both sides of zero (the null band is one centred strip). */
  bands: Band[];
  /** Pixels of the labelled thresholds: -2, -1, -0.5, 0.5, 1, 2 (those inside the axis). */
  edges: { value: number; x: number }[];
  ticks: { value: number; x: number }[];
  rows: BarRow[];
  /** Pixel of the reported headline value (null when unavailable). */
  xHeadline: number | null;
  plot: { x0: number; x1: number; y0: number; y1: number };
}

export interface JeffreysGeometry {
  /** Left and right pixel of the plotting area. */
  x0: number;
  x1: number;
  /** Top pixel of the first row. */
  y0: number;
  rowHeight: number;
  rowGap: number;
}

/** Deterministic layout of the diverging bar: every pixel is a linear function of its value. */
export function layoutJeffreys(terms: readonly TermInput[], headline: number | null | undefined, g: JeffreysGeometry): JeffreysLayout {
  const halfWidth = jeffreysHalfWidth([...terms.map((t) => t.log10Bf), headline]);
  const sx = linearScale([-halfWidth, halfWidth], [g.x0, g.x1]);
  const xZero = sx(0);
  const finite = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v);
  const rows: BarRow[] = terms.map((t, i) => {
    const v = finite(t.log10Bf) ? t.log10Bf : null;
    const xv = v === null ? null : sx(v);
    return {
      ...t,
      tier: worstTier(t.tiers),
      x0: xv === null ? xZero : Math.min(xZero, xv),
      x1: xv === null ? xZero : Math.max(xZero, xv),
      xValue: xv,
      y: g.y0 + i * (g.rowHeight + g.rowGap),
      height: g.rowHeight,
    };
  });
  const y1 = g.y0 + Math.max(1, terms.length) * (g.rowHeight + g.rowGap) - g.rowGap;
  const outer = [...JEFFREYS_EDGES, halfWidth];
  const kinds = ["substantial", "strong", "decisive"] as const;
  const bands: Band[] = [{ kind: "null", x0: sx(-0.5), x1: sx(0.5) }];
  kinds.forEach((kind, i) => {
    const lo = outer[i]!;
    const hi = outer[i + 1]!;
    bands.push({ kind, x0: sx(lo), x1: sx(hi) }, { kind, x0: sx(-hi), x1: sx(-lo) });
  });
  const edges = JEFFREYS_EDGES.flatMap((e) => [-e, e])
    .sort((a, b) => a - b)
    .map((value) => ({ value, x: sx(value) }));
  const step = halfWidth <= 2.5 ? 0.5 : halfWidth <= 6 ? 1 : Math.ceil(halfWidth / 6);
  return {
    halfWidth,
    xZero,
    bands,
    edges,
    ticks: steppedTicks(-halfWidth, halfWidth, step).map((value) => ({ value, x: sx(value) })),
    rows,
    xHeadline: finite(headline) ? sx(headline) : null,
    plot: { x0: g.x0, x1: g.x1, y0: g.y0, y1 },
  };
}

/** Terms of a headline block in display order, with their tiers and headline membership. */
export function termInputs(
  byTerm: Record<string, number | null>,
  termTiers: Record<string, string[]>,
  headlineTerms: readonly string[],
  order: readonly string[],
): TermInput[] {
  const known = order.filter((t) => t in byTerm);
  const rest = Object.keys(byTerm).filter((t) => !order.includes(t));
  return [...known, ...rest].map((term) => ({
    term,
    log10Bf: byTerm[term] ?? null,
    tiers: termTiers[term] ?? [],
    inHeadline: headlineTerms.includes(term),
  }));
}

/** One sentence under the chart: what the reported headline says on the Jeffreys scale. */
export function headlineSentence(log10Bf: number | null | undefined, numerator: string, denominator: string): string {
  const r = jeffreysReading(log10Bf);
  if (r.kind === "unknown") return "Headline not available yet.";
  if (r.kind === "null") {
    return `Inside the null band (|log10 BF| < 0.5): the data in this headline do not separate ${numerator} from ${denominator}. A null verdict is a first-class result.`;
  }
  const favoured = r.side === "numerator" ? numerator : denominator;
  return `${r.label[0]!.toUpperCase()}${r.label.slice(1)} evidence for ${favoured} on the Jeffreys scale.`;
}
