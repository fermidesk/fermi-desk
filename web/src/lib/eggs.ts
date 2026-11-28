// Opt-in Easter eggs E1-E4 (DESIGN.md Sec. 4): triggers, state machines and copy. Pure
// functions (unit-tested in eggs.test.ts). No I/O, no DOM, no network.
//
// Guardrails enforced by construction: nothing here reads or writes a model output, an API
// payload, a receipt or a data_tier badge; every egg starts hidden, appears only after an
// explicit user gesture, and has a dismiss action for a click and for Escape.

// ----------------------------------------------------------------- shared triggers
/** Clicks closer together than this count as one multi-click gesture. */
export const MULTI_CLICK_WINDOW_MS = 600;

export interface ClickStreak {
  /** Timestamps [ms] of the clicks in the current streak. */
  times: number[];
  /** True exactly on the click that completes the streak. */
  fired: boolean;
}

/**
 * Feed one click at time `now` into a streak that fires on the `needed`-th click, each
 * within `windowMs` of the previous one. After firing, the streak starts again from zero.
 */
export function clickStreak(prev: readonly number[], now: number, needed = 3, windowMs = MULTI_CLICK_WINDOW_MS): ClickStreak {
  const last = prev[prev.length - 1];
  const times = last !== undefined && now - last <= windowMs && now >= last ? [...prev, now] : [now];
  return times.length >= needed ? { times: [], fired: true } : { times, fired: false };
}

/** True when a key event comes from a place where the user is typing text. */
export function isTypingTarget(tagName: string | null | undefined, isContentEditable = false): boolean {
  const tag = (tagName ?? "").toUpperCase();
  return isContentEditable || tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
}

export interface TypedSequence {
  buffer: string;
  fired: boolean;
}

/**
 * Feed one key into a rolling buffer; fires when the buffer ends with `target`. Only single
 * printable characters count; any other key (arrows, Escape, modifiers) clears the buffer.
 */
export function typedSequence(buffer: string, key: string, target: string): TypedSequence {
  if (key.length !== 1) return { buffer: "", fired: false };
  const next = (buffer + key.toLowerCase()).slice(-target.length);
  return next === target ? { buffer: "", fired: true } : { buffer: next, fired: false };
}

// ------------------------------------------------------------- E1: Zoo alien
export const ZOO_WORD = "zoo";
export const ZOO_ALIEN_SAYS = "I'm not here. (Compliance: 100.0%. Please do not notify the Adversary.)";
export const ZOO_ALIEN_RETREATS = "log10 BF = 0.000000 (still quarantined)";
/** How long the retreat line stays up before the egg is fully hidden again [ms]. */
export const ZOO_RETREAT_MS = 2600;

export type ZooState = "hidden" | "peeking" | "retreated";
export type ZooAction = { type: "trigger" } | { type: "dismiss" } | { type: "key"; key: string } | { type: "settled" };

/**
 * hidden --trigger--> peeking --dismiss / Escape--> retreated --settled--> hidden.
 * A trigger while already peeking is ignored; dismissing when hidden is a no-op.
 */
export function zooReducer(state: ZooState, action: ZooAction): ZooState {
  switch (action.type) {
    case "trigger":
      return state === "peeking" ? state : "peeking";
    case "dismiss":
      return state === "peeking" ? "retreated" : state;
    case "key":
      return state === "peeking" && action.key === "Escape" ? "retreated" : state;
    case "settled":
      return state === "retreated" ? "hidden" : state;
  }
}

/** The Zoo hypothesis among the quarantined ones (matched on id or name), if registered. */
export function findZooId(hypotheses: readonly { id: string; name: string }[]): string | null {
  return hypotheses.find((h) => /\bzoo\b/i.test(h.id.replace(/_/g, " ")) || /\bzoo\b/i.test(h.name))?.id ?? null;
}

// ------------------------------------------------------ E2: console radio dish
export const CONSOLE_DISH: readonly string[] = [
  "        \\   |   /            fermi-desk | 1.42 GHz | offline",
  "     ---( (o) )---           Listening. Still 0 detections.",
  "         \\_|_/               Building an agent? Read AGENTS.md first,",
  "           |                 then ask the queue what to do next:",
  "       ____|____             GET /api/queue",
];

/** The whole greeting as one string (5 lines). */
export function consoleGreeting(): string {
  return CONSOLE_DISH.join("\n");
}

const BOOT_FLAG = "__fermiDeskGreeted";

/**
 * Print the greeting once per page load. Uses console.info ONLY: never warn or error, so a
 * headless run's console-error count stays at zero. Returns true when it printed.
 */
export function bootGreeting(sink: { info: (...args: unknown[]) => void }, scope: Record<string, unknown>): boolean {
  if (scope[BOOT_FLAG] === true) return false;
  scope[BOOT_FLAG] = true;
  sink.info(consoleGreeting());
  return true;
}

// --------------------------------------------------- E3: Los Alamos 1950 pulse
export const LOS_ALAMOS_SAYS = "Where is everybody? — Los Alamos, 1950 (still 0 detections).";
/** One radar sweep [ms]; under prefers-reduced-motion the CSS swaps it for a static fade. */
export const PULSE_SWEEP_MS = 1500;

export interface PulseState {
  /** Toast visible. */
  toast: boolean;
  /** Sweep animation running. */
  sweeping: boolean;
  /** Incremented per trigger so the CSS animation restarts. */
  run: number;
}

export type PulseAction = { type: "trigger" } | { type: "sweepEnd" } | { type: "dismiss" } | { type: "key"; key: string };

export const PULSE_IDLE: PulseState = { toast: false, sweeping: false, run: 0 };

/** Double-click starts ONE sweep and shows the toast; a click on it or Escape dismisses. */
export function pulseReducer(state: PulseState, action: PulseAction): PulseState {
  switch (action.type) {
    case "trigger":
      return state.sweeping ? { ...state, toast: true } : { toast: true, sweeping: true, run: state.run + 1 };
    case "sweepEnd":
      return state.sweeping ? { ...state, sweeping: false } : state;
    case "dismiss":
      return state.toast || state.sweeping ? { ...state, toast: false, sweeping: false } : state;
    case "key":
      return action.key === "Escape" && (state.toast || state.sweeping) ? { ...state, toast: false, sweeping: false } : state;
  }
}

// ----------------------------------------------- E4: HIP 1692 neighbourhood wink
/**
 * "23 pc and 789 pc are slightly different neighborhoods." The two distances are the legacy
 * and the canonical catalog distance of the star, rounded from the live audit payload, so
 * the joke can never state a number the desk does not report. Null if either is missing.
 */
export function hipWink(legacyPc: number | null | undefined, canonicalPc: number | null | undefined): string | null {
  const ok = (v: number | null | undefined): v is number => typeof v === "number" && Number.isFinite(v) && v > 0;
  if (!ok(legacyPc) || !ok(canonicalPc)) return null;
  const fmt = (v: number) => Math.round(v).toLocaleString("en-US");
  return `${fmt(legacyPc)} pc and ${fmt(canonicalPc)} pc are slightly different neighborhoods.`;
}

/** The wink is a plain toggle: click shows it, click or Escape hides it. */
export function winkReducer(open: boolean, action: { type: "toggle" } | { type: "key"; key: string }): boolean {
  if (action.type === "toggle") return !open;
  return open && action.key === "Escape" ? false : open;
}
