import { Suspense, lazy, useLayoutEffect, useRef, useState } from "react";
import { get, type Health } from "./api";
import { ObservatoryGlyph } from "./components/eggs";
import { ProvenancePopover } from "./components/ProvenancePopover";
import { ReferenceDrawer } from "./components/ReferenceDrawer";
import { Loading, useApi } from "./components/ui";
import type { View } from "./views/MacroDesk";
import { DEFAULT_COMPARE, Overview } from "./views/Overview";

// Mission Control loads with the page; every other view is its own same-origin chunk, fetched
// from this server on first visit (no CDN, no outside request), so first paint stays light.
const MacroDesk = lazy(() => import("./views/MacroDesk").then((m) => ({ default: m.MacroDesk })));
const RadioDrilldown = lazy(() => import("./views/RadioDrilldown").then((m) => ({ default: m.RadioDrilldown })));
const InfraredDrilldown = lazy(() => import("./views/InfraredDrilldown").then((m) => ({ default: m.InfraredDrilldown })));
const AdversaryShelf = lazy(() => import("./views/AdversaryShelf").then((m) => ({ default: m.AdversaryShelf })));
const QueueView = lazy(() => import("./views/QueueView").then((m) => ({ default: m.QueueView })));
const ContributionsView = lazy(() => import("./views/ContributionsView").then((m) => ({ default: m.ContributionsView })));

/** The seven views in three scannable clusters (DESIGN.md Sec. 1 law 4). */
const NAV_GROUPS: { label: string; items: { id: View; label: string; title?: string }[] }[] = [
  { label: "Mission Control", items: [{ id: "overview", label: "Overview" }] },
  {
    label: "Analysis & Data",
    items: [
      { id: "macro", label: "Macro Desk" },
      { id: "radio", label: "Radio" },
      { id: "infrared", label: "Infrared" },
    ],
  },
  {
    label: "Audit & Open Work",
    items: [
      { id: "adversary", label: "Adversary & Quarantine" },
      { id: "queue", label: "Action Queue" },
      { id: "contributions", label: "Contributions", title: "Contributions & Provenance" },
    ],
  },
];

/** Navigation and the last applied comparison belong to the desk across view mounts. */
export function useDesk() {
  const [view, setView] = useState<View>("overview");
  const [config, setConfig] = useState(DEFAULT_COMPARE);
  // Reset before QueueView's job-specific scroll effect runs.
  useLayoutEffect(() => {
    window.scrollTo(0, 0);
  }, [view]);
  // A jump to one job of the Action Queue (e.g. Pilot Mission 1 from the Contributions view).
  const [queueFocus, setQueueFocus] = useState<string | null>(null);
  const go = (v: View) => {
    setQueueFocus(null);
    setView(v);
  };
  const openJob = (jobId: string) => {
    setQueueFocus(jobId);
    setView("queue");
  };
  return { view, go, openJob, queueFocus, config, setConfig };
}

export function App() {
  const { view, go, openJob, queueFocus, config, setConfig } = useDesk();
  const { seed } = config;
  const header = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const bar = header.current!;
    // Health, the dirty-tree badge and text zoom can each add a row on mobile.
    const measure = () => bar.parentElement?.style.setProperty("--header-height", `${bar.offsetHeight}px`);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(bar);
    return () => observer.disconnect();
  }, []);
  const health = useApi(() => get<Health>("/api/health"), []);
  const h = health.data;
  const served = h?.allowed_seeds ?? null;
  return (
    <div className="app">
      <header ref={header} className="prov" aria-label="desk status">
        <div className="brand">
          <ObservatoryGlyph /> Fermi Constraint Desk
        </div>
        <div className="prov-items">
          <span
            className={h ? (h.validation_passed ? "status-pill valid-ok" : "status-pill valid-bad") : "status-pill muted"}
            data-pill="validation"
            title={h ? `fermi-desk validate: ${h.validation_checks_passed} of ${h.validation_checks_total} checks passed${h.validation_failures.length ? ` · failing: ${h.validation_failures.join(", ")}` : ""}` : "validating…"}
          >
            {h ? `${h.validation_checks_passed}/${h.validation_checks_total} ${h.validation_passed ? "OK" : "FAIL"}` : "validating…"}
          </span>
          {h?.read_only ? (
            <span className="ro-pill" data-pill="read-only" title="Queue run / replay are refused (HTTP 403) and only the listed seeds are answered; run anything else from a local clone.">
              read-only{served ? ` · seed${served.length > 1 ? "s" : ""} ${served.join(", ")}` : ""}
            </span>
          ) : null}
          <ProvenancePopover health={h} seed={seed} />
          <ReferenceDrawer />
        </div>
      </header>
      {health.error ? <div className="error-box">⚠ API unreachable — start it with `uv run fermi-desk serve`</div> : null}
      <nav className="nav" aria-label="views">
        {NAV_GROUPS.map((g) => (
          <div key={g.label} className="nav-group" role="group" aria-label={g.label}>
            <span className="nav-group-label" aria-hidden="true">
              {g.label}
            </span>
            <div className="nav-group-items">
              {g.items.map((n) => (
                <button
                  key={n.id}
                  type="button"
                  className={view === n.id ? "nav-btn on" : "nav-btn"}
                  aria-current={view === n.id ? "page" : undefined}
                  title={n.title}
                  data-nav={n.id}
                  onClick={() => go(n.id)}
                >
                  {n.label}
                </button>
              ))}
            </div>
          </div>
        ))}
      </nav>
      <main>
        <Suspense fallback={<Loading what="view" />}>
          {view === "overview" ? <Overview health={h} go={go} /> : null}
          {view === "macro" ? <MacroDesk config={config} setConfig={setConfig} go={go} allowedSeeds={served} /> : null}
          {view === "radio" ? <RadioDrilldown /> : null}
          {view === "infrared" ? <InfraredDrilldown seed={seed} /> : null}
          {view === "adversary" ? <AdversaryShelf seed={seed} /> : null}
          {view === "queue" ? <QueueView readOnly={h ? h.read_only : null} focusJob={queueFocus} /> : null}
          {view === "contributions" ? <ContributionsView openJob={openJob} /> : null}
        </Suspense>
      </main>
      <footer className="foot muted small">
        Every number is computed by the local fermi-desk engine (no network). Tier colours: <span className="tier tier-published">published_catalog</span>{" "}
        <span className="tier tier-archive">reproduced_archive</span> <span className="tier tier-illustrative">illustrative_calibration</span>
      </footer>
    </div>
  );
}
