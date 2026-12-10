// Header "Provenance ▾" popover (DESIGN.md Sec. 1 law 4): the digests that used to sit across
// the top bar, one click away. Opens and closes from its button; closes on Escape (focus
// returns to the button) and on a click outside it. No animation, so it is motion-safe by
// construction. Rows come from lib/disclosure.ts (unit-tested); nothing here is computed.
import { useEffect, useId, useRef, useState } from "react";
import type { Health } from "../api";
import { provenanceAlert, provenanceRows } from "../lib/disclosure";
import { Hash } from "./ui";

export function ProvenancePopover({ health, seed }: { health: Health | null; seed: number }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const alert = provenanceAlert(health);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      button.current?.focus();
    };
    const onDown = (e: PointerEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [open]);

  return (
    <div className="prov-pop-wrap" ref={wrap}>
      <button
        ref={button}
        type="button"
        className={open ? "prov-btn on" : "prov-btn"}
        aria-expanded={open}
        aria-controls={id}
        data-prov="toggle"
        title={alert ?? "git, catalog and calibration digests, seed and receipt version"}
        onClick={() => setOpen((o) => !o)}
      >
        Provenance <span aria-hidden="true">▾</span>
        {alert ? (
          <span className="prov-alert" data-prov-alert="">
            {alert}
          </span>
        ) : null}
      </button>
      {open ? (
        <div role="dialog" id={id} className="prov-pop" aria-label="Provenance of this desk" data-prov="panel">
          <p className="prov-lead">Every number on this desk is computed by the local engine from these pinned inputs.</p>
          <dl className="prov-list">
            {provenanceRows(health, seed).map((r) => (
              <div key={r.key} className="prov-row" data-prov-row={r.key}>
                <dt>{r.label}</dt>
                <dd>
                  {r.sha ? (
                    <span className={r.warn ? "warn" : ""} title={r.key === "git" ? health?.git_head : undefined}>
                      <Hash sha={r.sha} n={r.key === "git" ? 12 : 16} />
                    </span>
                  ) : (
                    <span className="num">{r.text ?? "—"}</span>
                  )}
                  <span className={r.warn ? "prov-note warn" : "prov-note"}>{r.note}</span>
                </dd>
              </div>
            ))}
          </dl>
          <p className="prov-cli small">
            Re-verify locally: <code>uv run fermi-desk validate</code>
          </p>
          <button type="button" className="btn btn-ghost btn-xs help-close" onClick={() => (setOpen(false), button.current?.focus())}>
            close (Esc)
          </button>
        </div>
      ) : null}
    </div>
  );
}
