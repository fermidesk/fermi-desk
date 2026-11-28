// Opt-in Easter eggs E1, E3 and E4 (DESIGN.md Sec. 4). Inline SVG and CSS only. Triggers,
// state machines and copy live in lib/eggs.ts (unit-tested).
//
// Guardrails: none of these components receives or renders a model output, changes a
// data_tier badge, or issues a request. Each starts hidden, appears only after an explicit
// gesture, is dismissed by a click or Escape, and its motion is disabled by
// `prefers-reduced-motion: reduce` (styles.css).
import { useEffect, useReducer, useRef, type ReactNode } from "react";
import {
  LOS_ALAMOS_SAYS,
  PULSE_IDLE,
  PULSE_SWEEP_MS,
  ZOO_ALIEN_RETREATS,
  ZOO_ALIEN_SAYS,
  ZOO_RETREAT_MS,
  ZOO_WORD,
  clickStreak,
  hipWink,
  isTypingTarget,
  pulseReducer,
  typedSequence,
  winkReducer,
  zooReducer,
  type ZooState,
} from "../lib/eggs";
import { fmtMultiplier } from "../lib/format";

/** Run `onKey` for every keydown while `active`. */
function useKeydown(active: boolean, onKey: (e: KeyboardEvent) => void) {
  const handler = useRef(onKey);
  handler.current = onKey;
  useEffect(() => {
    if (!active) return;
    const listener = (e: KeyboardEvent) => handler.current(e);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, [active]);
}

// ------------------------------------------------- E3: Los Alamos 1950 pulse
/**
 * Header observatory glyph. Double-clicking it runs ONE radar sweep (a static fade under
 * reduced motion) and shows a toast in the header flow, never over the data.
 */
export function ObservatoryGlyph() {
  const [state, dispatch] = useReducer(pulseReducer, PULSE_IDLE);
  useKeydown(state.toast || state.sweeping, (e) => dispatch({ type: "key", key: e.key }));
  useEffect(() => {
    if (!state.sweeping) return;
    // Ends the sweep even where the CSS animation is replaced or disabled.
    const t = window.setTimeout(() => dispatch({ type: "sweepEnd" }), PULSE_SWEEP_MS + 80);
    return () => window.clearTimeout(t);
  }, [state.sweeping, state.run]);
  return (
    <>
      <span className="brand-glyph" aria-hidden="true" data-egg="E3" onDoubleClick={() => dispatch({ type: "trigger" })}>
        <svg viewBox="0 0 18 18">
          <circle cx="9" cy="9" r="7" fill="none" stroke="currentColor" strokeWidth="1.8" />
          <circle cx="9" cy="9" r="1.9" fill="currentColor" />
          {state.sweeping ? (
            <g key={state.run} className="glyph-sweep" onAnimationEnd={() => dispatch({ type: "sweepEnd" })}>
              <path d="M9 9 L9 2 A7 7 0 0 1 14.6 4.8 Z" fill="currentColor" opacity="0.35" />
              <line x1="9" y1="9" x2="9" y2="2" stroke="currentColor" strokeWidth="1.4" />
            </g>
          ) : null}
        </svg>
      </span>
      {state.toast ? (
        <button type="button" className="egg-toast" data-egg-toast="E3" role="status" title="click or press Escape to dismiss" onClick={() => dispatch({ type: "dismiss" })}>
          {LOS_ALAMOS_SAYS}
        </button>
      ) : null}
    </>
  );
}

// ------------------------------------------------------------ E1: Zoo alien
/**
 * State of the Zoo alien for the Adversary & Quarantine view: triple-clicking any
 * QUARANTINED badge, or typing "zoo" outside a text field, makes it peek; a click on it or
 * Escape ducks it back down. Returns the state plus the badge click handler.
 */
export function useZooAlien(enabled: boolean): { state: ZooState; onBadgeClick: (timeStampMs: number) => void; dismiss: () => void } {
  const [state, dispatch] = useReducer(zooReducer, "hidden");
  const clicks = useRef<number[]>([]);
  const typed = useRef("");
  useKeydown(enabled, (e) => {
    if (state === "peeking") {
      dispatch({ type: "key", key: e.key });
      return;
    }
    const el = e.target as HTMLElement | null;
    if (e.ctrlKey || e.metaKey || e.altKey || isTypingTarget(el?.tagName, el?.isContentEditable ?? false)) return;
    const r = typedSequence(typed.current, e.key, ZOO_WORD);
    typed.current = r.buffer;
    if (r.fired) dispatch({ type: "trigger" });
  });
  useEffect(() => {
    if (state !== "retreated") return;
    const t = window.setTimeout(() => dispatch({ type: "settled" }), ZOO_RETREAT_MS);
    return () => window.clearTimeout(t);
  }, [state]);
  return {
    state,
    onBadgeClick: (timeStampMs) => {
      if (!enabled) return;
      const r = clickStreak(clicks.current, timeStampMs);
      clicks.current = r.times;
      if (r.fired) dispatch({ type: "trigger" });
    },
    dismiss: () => dispatch({ type: "dismiss" }),
  };
}

/** Wraps the Zoo hypothesis card; the alien sits behind the card's top edge. */
export function ZooPeek({ state, onDismiss, children }: { state: ZooState; onDismiss: () => void; children: ReactNode }) {
  const shown = state !== "hidden";
  return (
    <div className={shown ? "zoo-wrap zoo-open" : "zoo-wrap"} data-egg="E1" data-egg-state={state}>
      {shown ? (
        <>
          <p className="zoo-says" role="status">
            <span>{state === "peeking" ? ZOO_ALIEN_SAYS : ZOO_ALIEN_RETREATS}</span>
          </p>
          <button
            type="button"
            className={state === "peeking" ? "zoo-alien up" : "zoo-alien"}
            aria-label="Dismiss the Zoo alien (or press Escape)"
            tabIndex={state === "peeking" ? 0 : -1}
            onClick={onDismiss}
          >
            <svg viewBox="0 0 34 40" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
              <path d="M11 9 L8 2 M23 9 L26 2" />
              <circle cx="8" cy="2" r="1.4" fill="currentColor" />
              <circle cx="26" cy="2" r="1.4" fill="currentColor" />
              <path d="M17 7 C7 7 3 15 3 22 C3 31 10 38 17 38 C24 38 31 31 31 22 C31 15 27 7 17 7 Z" fill="var(--bg)" />
              <ellipse cx="11.5" cy="21" rx="3.4" ry="5" fill="currentColor" transform="rotate(-18 11.5 21)" />
              <ellipse cx="22.5" cy="21" rx="3.4" ry="5" fill="currentColor" transform="rotate(18 22.5 21)" />
              <path d="M14 31 Q17 33 20 31" />
            </svg>
          </button>
        </>
      ) : null}
      {children}
    </div>
  );
}

// ---------------------------------------------- E4: HIP 1692 neighbourhood wink
/**
 * The EIRP multiplier, rendered exactly as before but clickable: a click toggles a deadpan
 * footnote built from the same two distances the card shows. The multiplier text itself is
 * never changed by the egg.
 */
export function HipWink({ factor, legacyPc, canonicalPc }: { factor: number; legacyPc: number | null | undefined; canonicalPc: number | null | undefined }) {
  const [open, dispatch] = useReducer(winkReducer, false);
  useKeydown(open, (e) => dispatch({ type: "key", key: e.key }));
  const text = hipWink(legacyPc, canonicalPc);
  const label = fmtMultiplier(factor);
  if (!text) return <span className="num">{label}</span>;
  return (
    <>
      <button type="button" className="egg-badge num" data-egg="E4" aria-expanded={open} onClick={() => dispatch({ type: "toggle" })}>
        {label}
      </button>
      {open ? (
        <span className="egg-footnote" data-egg-note="E4" role="note">
          {text}
        </span>
      ) : null}
    </>
  );
}
