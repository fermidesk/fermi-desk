import { useCallback, useEffect, useId, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react";
import { ApiError } from "../api";
import { shortSha, tierClass, worstTier, type TierClass } from "../lib/format";

const TIER_LABEL: Record<TierClass, string> = {
  published: "published_catalog",
  archive: "reproduced_archive",
  illustrative: "illustrative_calibration",
  model: "model term",
  unknown: "unclassified tier",
};

/** One data-tier badge. Illustrative badges are amber AND dashed, so they never read as verified. */
export function TierBadge({ tier, label }: { tier?: string | null; label?: string }) {
  const cls = tierClass(tier ?? null);
  return (
    <span className={`tier tier-${cls}`} title={tier ?? "model term (no data tier)"}>
      {label ?? (tier || TIER_LABEL[cls])}
    </span>
  );
}

/** Badge for a set of tiers, showing the least-verified class and listing all of them. */
export function TierSetBadge({ tiers }: { tiers: readonly string[] }) {
  const cls = worstTier(tiers);
  return (
    <span className={`tier tier-${cls}`} title={tiers.join(", ") || "model term"}>
      {cls === "illustrative" ? "ILLUSTRATIVE" : TIER_LABEL[cls]}
    </span>
  );
}

export function Hash({ sha, n = 8 }: { sha: string | null | undefined; n?: number }) {
  return (
    <code className="hash" title={sha ?? ""}>
      {shortSha(sha, n)}
    </code>
  );
}

export function CopyButton({ text, label = "copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-ghost btn-xs"
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          window.setTimeout(() => setDone(false), 1200);
        });
      }}
      title={text}
    >
      {done ? "copied" : label}
    </button>
  );
}

export function Command({ text }: { text: string }) {
  return (
    <div className="cmd">
      <code>{text}</code>
      <CopyButton text={text} />
    </div>
  );
}

/** Keep a wide table's horizontal scrolling local to its panel. */
export function ScrollTable({ className, children }: { className: string; children: ReactNode }) {
  return (
    <div className="scroll-x">
      <table className={className}>{children}</table>
    </div>
  );
}

export function Panel({
  title,
  aside,
  children,
  className = "",
}: {
  title: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <header className="panel-head">
        <h3>{title}</h3>
        {aside ? <div className="panel-aside">{aside}</div> : null}
      </header>
      <div className="panel-body">{children}</div>
    </section>
  );
}

/**
 * Inline `?` explanation (DESIGN.md Sec. 2): the physical trade-off, the invariant or
 * citation behind a control, and its CLI equivalent, at the point of interaction. Plain
 * text children only (no raw-HTML injection); closes on Escape, on the close button, or on a
 * second click of the trigger; no animation, so it is motion-safe by construction.
 */
export function HelpPopover({
  label,
  title,
  tradeoff,
  invariant,
  cli,
}: {
  /** What the popover explains (used for the accessible name). */
  label: string;
  title: string;
  tradeoff: string;
  invariant: string;
  cli: readonly string[];
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <span className="help">
      <button
        type="button"
        className={open ? "help-btn on" : "help-btn"}
        aria-label={`Explain: ${label}`}
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
      >
        ?
      </button>
      {open ? (
        <span role="dialog" id={id} className="help-pop" aria-label={title}>
          <span className="help-title">{title}</span>
          <span className="help-block">
            <span className="help-key">Trade-off</span>
            {tradeoff}
          </span>
          <span className="help-block">
            <span className="help-key">Invariant / source</span>
            {invariant}
          </span>
          <span className="help-block">
            <span className="help-key">CLI</span>
            {cli.map((c) => (
              <code key={c} className="help-cli">
                {c}
              </code>
            ))}
          </span>
          <button type="button" className="btn btn-ghost btn-xs help-close" onClick={() => setOpen(false)}>
            close (Esc)
          </button>
        </span>
      ) : null}
    </span>
  );
}

interface HelpProps {
  title: string;
  tradeoff: string;
  invariant: string;
  cli: readonly string[];
}

/**
 * One legible control (DESIGN.md Sec. 2): plain-English label, inline `?` popover, the
 * control itself, and a one-line caption (aria-live) that the caller recomputes whenever
 * the active option changes. `warn` turns the caption amber for an active warning state.
 */
export function Control({
  label,
  help,
  caption,
  warn = false,
  full = false,
  children,
}: {
  label: string;
  help: HelpProps;
  caption: string;
  warn?: boolean;
  /** Span the whole controls grid (for wide option groups). */
  full?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={full ? "ctl ctl-anchor ctl-full" : "ctl ctl-anchor"}>
      <span className="ctl-label">
        {label} <HelpPopover label={label} {...help} />
      </span>
      {children}
      <span className={warn ? "ctl-caption ctl-caption-warn" : "ctl-caption"} aria-live="polite">
        {caption}
      </span>
    </div>
  );
}

/**
 * Segmented single-choice control: each option shows its plain-English label with the exact
 * API / CLI enum beneath it in monospace, so runs stay reproducible from the page.
 */
export function SegOptions<T extends string>({
  label,
  value,
  options,
  labels,
  onChange,
  isDisabled,
}: {
  /** Accessible name of the group. */
  label: string;
  value: T;
  options: readonly T[];
  labels: Record<T, string>;
  onChange: (v: T) => void;
  isDisabled?: (v: T) => boolean;
}) {
  return (
    <div className="seg seg-tall" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button key={o} type="button" role="radio" aria-checked={o === value} className={o === value ? "on" : ""} disabled={isDisabled?.(o) ?? false} onClick={() => onChange(o)}>
          <span className="seg-plain">{labels[o]}</span>
          <span className="seg-enum">{o}</span>
        </button>
      ))}
    </div>
  );
}

/**
 * Section tabs of a dense drill-down (DESIGN.md Sec. 1 law 4 and Sec. 2). A legible control
 * like any other: plain-English label, `?` popover, and a one-line caption that follows the
 * active tab. WAI-ARIA tab pattern with a roving tabindex: Left / Right / Home / End move
 * between tabs. Switching a tab only changes what is shown, never a number.
 */
export function SubTabs<T extends string>({
  label,
  idPrefix,
  tabs,
  value,
  onChange,
  help,
}: {
  label: string;
  /** Prefix of the tab / panel ids (one per view). */
  idPrefix: string;
  tabs: readonly { id: T; label: string; sub: string; caption: string }[];
  value: T;
  onChange: (v: T) => void;
  help: HelpProps;
}) {
  const active = tabs.find((t) => t.id === value) ?? tabs[0];
  const move = (e: ReactKeyboardEvent<HTMLButtonElement>, i: number) => {
    const n = tabs.length;
    const to = e.key === "ArrowRight" ? (i + 1) % n : e.key === "ArrowLeft" ? (i - 1 + n) % n : e.key === "Home" ? 0 : e.key === "End" ? n - 1 : null;
    if (to === null) return;
    e.preventDefault();
    const next = tabs[to]!;
    onChange(next.id);
    document.getElementById(`${idPrefix}-tab-${next.id}`)?.focus();
  };
  return (
    <div className="subtabs ctl-anchor" data-subtabs={idPrefix}>
      <span className="ctl-label">
        {label} <HelpPopover label={label} {...help} />
      </span>
      <div className="subtab-row" role="tablist" aria-label={label}>
        {tabs.map((t, i) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`${idPrefix}-tab-${t.id}`}
            aria-selected={t.id === value}
            aria-controls={`${idPrefix}-panel`}
            tabIndex={t.id === value ? 0 : -1}
            className={t.id === value ? "subtab on" : "subtab"}
            data-tab={t.id}
            onClick={() => onChange(t.id)}
            onKeyDown={(e) => move(e, i)}
          >
            <span className="seg-plain">{t.label}</span>
            <span className="seg-enum">{t.sub}</span>
          </button>
        ))}
      </div>
      <span className="ctl-caption" aria-live="polite">
        {active?.caption}
      </span>
    </div>
  );
}

/** The panel a `SubTabs` row controls (keyed by the active tab so it re-enters on switch). */
export function TabPanel({ idPrefix, value, children }: { idPrefix: string; value: string; children: ReactNode }) {
  return (
    <div key={value} role="tabpanel" id={`${idPrefix}-panel`} aria-labelledby={`${idPrefix}-tab-${value}`} className="tabpanel" data-panel={value}>
      {children}
    </div>
  );
}

/**
 * Progressive disclosure: a native <details>. Its content stays in the document (searchable
 * with Ctrl+F, present in static markup), it is keyboard-operable by default, and it changes
 * only what is shown. `lazy` defers rendering of heavy content until first opened.
 */
export function Disclosure({
  summary,
  children,
  className = "",
  defaultOpen = false,
  lazy = false,
  data,
}: {
  summary: ReactNode;
  children: ReactNode;
  className?: string;
  defaultOpen?: boolean;
  /** Render children only once the panel has been opened (for very long tables). */
  lazy?: boolean;
  /** Value of the data-disclosure attribute (a stable hook for audits and tests). */
  data?: string;
}) {
  const [opened, setOpened] = useState(defaultOpen);
  return (
    <details
      className={`disclose ${className}`}
      open={defaultOpen || undefined}
      data-disclosure={data}
      onToggle={(e) => {
        if ((e.currentTarget as HTMLDetailsElement).open) setOpened(true);
      }}
    >
      <summary>{summary}</summary>
      <div className="disclose-body">{!lazy || opened ? children : null}</div>
    </details>
  );
}

/** One compact metric of a summary strip: eyebrow, primary value, one-line takeaway. */
export function Metric({ label, value, takeaway, extra, data, className = "" }: { label: ReactNode; value: ReactNode; takeaway: ReactNode; extra?: ReactNode; data?: string; className?: string }) {
  return (
    <article className={`metric ${className}`} data-metric={data}>
      <p className="eyebrow">{label}</p>
      <p className="metric-value num">{value}</p>
      <p className="metric-take small">{takeaway}</p>
      {extra ? <p className="metric-extra">{extra}</p> : null}
    </article>
  );
}

export function StatusPill({ status }: { status: string }) {
  return <span className={`pill pill-${status}`}>{status}</span>;
}

export function ErrorBox({ error }: { error: unknown }) {
  let msg = error instanceof Error ? error.message : String(error);
  if (error instanceof ApiError) {
    const { detail } = error;
    if (detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string") {
      msg = detail.message;
    }
    msg = `HTTP ${error.status}: ${msg}`;
  }
  return <div className="error-box">⚠ {msg}</div>;
}

export function Loading({ what }: { what: string }) {
  return <div className="loading">computing {what}…</div>;
}

/** Fetch-on-deps hook with stale-response protection. */
export function useApi<T>(fetcher: () => Promise<T>, deps: readonly unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    fetcher()
      .then((d) => live && setData(d))
      .catch((e: unknown) => live && setError(e))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return { data, error, loading, reload };
}
