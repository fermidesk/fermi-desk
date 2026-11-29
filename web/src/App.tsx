import { useState } from "react";
import { get, type Health } from "./api";
import { ObservatoryGlyph } from "./components/eggs";
import { ReferenceDrawer } from "./components/ReferenceDrawer";
import { Hash, useApi } from "./components/ui";
import { isCleanGitSha } from "./lib/format";
import { AdversaryShelf } from "./views/AdversaryShelf";
import { ContributionsView } from "./views/ContributionsView";
import { InfraredDrilldown } from "./views/InfraredDrilldown";
import { MacroDesk, type View } from "./views/MacroDesk";
import { Overview } from "./views/Overview";
import { QueueView } from "./views/QueueView";
import { RadioDrilldown } from "./views/RadioDrilldown";

const NAV: { id: View; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "macro", label: "Macro Desk" },
  { id: "radio", label: "Radio" },
  { id: "infrared", label: "Infrared" },
  { id: "adversary", label: "Adversary & Quarantine" },
  { id: "queue", label: "Action Queue" },
  { id: "contributions", label: "Contributions & Provenance" },
];

export function App() {
  const [view, setView] = useState<View>("overview");
  const [seed, setSeed] = useState(42);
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
  const health = useApi(() => get<Health>("/api/health"), []);
  const h = health.data;
  const served = h?.allowed_seeds ?? null;
  return (
    <div className="app">
      <header className="prov" aria-label="provenance">
        <div className="brand">
          <ObservatoryGlyph /> Fermi Constraint Desk
        </div>
        <div className="prov-items">
          <ReferenceDrawer />
          <span>
            git{" "}
            <span className={isCleanGitSha(h?.git_sha) ? "" : "warn"} title={h?.git_head}>
              <Hash sha={h?.git_sha} />
            </span>
          </span>
          <span className={h ? (h.validation_passed ? "valid-ok" : "valid-bad") : ""}>
            {h ? `${h.validation_checks_passed}/${h.validation_checks_total} ${h.validation_passed ? "OK" : "FAIL"}` : "validating…"}
          </span>
          <span>
            catalog <Hash sha={h?.catalog_sha256} />
          </span>
          <span>
            WISE σ_sys <Hash sha={h?.wise_calibration_sha256} />
          </span>
          <span>
            rng_seed <span className="num">{seed}</span>
          </span>
          {h?.read_only ? (
            <span className="ro-pill" title="Queue run / replay are refused (HTTP 403) and only the listed seeds are answered; run anything else from a local clone.">
              read-only{served ? ` · seed${served.length > 1 ? "s" : ""} ${served.join(", ")}` : ""}
            </span>
          ) : null}
          <span className="muted">receipt v{h?.receipt_schema_version ?? "—"} · offline</span>
        </div>
      </header>
      {health.error ? <div className="error-box">⚠ API unreachable — start it with `uv run fermi-desk serve`</div> : null}
      <nav className="nav">
        {NAV.map((n) => (
          <button key={n.id} className={view === n.id ? "nav-btn on" : "nav-btn"} onClick={() => go(n.id)}>
            {n.label}
          </button>
        ))}
      </nav>
      <main>
        {view === "overview" ? <Overview health={h} go={go} /> : null}
        {view === "macro" ? <MacroDesk seed={seed} setSeed={setSeed} go={go} allowedSeeds={served} /> : null}
        {view === "radio" ? <RadioDrilldown /> : null}
        {view === "infrared" ? <InfraredDrilldown seed={seed} /> : null}
        {view === "adversary" ? <AdversaryShelf seed={seed} /> : null}
        {view === "queue" ? <QueueView readOnly={h ? h.read_only : null} focusJob={queueFocus} /> : null}
        {view === "contributions" ? <ContributionsView openJob={openJob} /> : null}
      </main>
      <footer className="foot muted small">
        Every number is computed by the local fermi-desk engine (no network). Tier colours: <span className="tier tier-published">published_catalog</span>{" "}
        <span className="tier tier-archive">reproduced_archive</span> <span className="tier tier-illustrative">illustrative_calibration</span>
      </footer>
    </div>
  );
}
