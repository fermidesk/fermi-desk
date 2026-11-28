import { describe, expect, it } from "vitest";
import {
  CONSOLE_DISH,
  LOS_ALAMOS_SAYS,
  MULTI_CLICK_WINDOW_MS,
  PULSE_IDLE,
  PULSE_SWEEP_MS,
  ZOO_ALIEN_RETREATS,
  ZOO_ALIEN_SAYS,
  ZOO_WORD,
  bootGreeting,
  clickStreak,
  consoleGreeting,
  findZooId,
  hipWink,
  isTypingTarget,
  pulseReducer,
  typedSequence,
  winkReducer,
  zooReducer,
  type PulseAction,
  type PulseState,
  type ZooAction,
  type ZooState,
} from "./eggs";

describe("clickStreak (triple- and double-click triggers)", () => {
  const feed = (times: number[], needed = 3) => {
    let streak: number[] = [];
    const fired: boolean[] = [];
    for (const t of times) {
      const r = clickStreak(streak, t, needed);
      streak = r.times;
      fired.push(r.fired);
    }
    return fired;
  };
  it("fires on the third quick click and not before", () => {
    expect(feed([0, 150, 300])).toEqual([false, false, true]);
  });
  it("does not fire when the clicks are too far apart", () => {
    expect(feed([0, 150, 150 + MULTI_CLICK_WINDOW_MS + 1])).toEqual([false, false, false]);
    expect(feed([0, 700, 1400])).toEqual([false, false, false]);
  });
  it("restarts after firing, so six quick clicks fire twice", () => {
    expect(feed([0, 100, 200, 300, 400, 500])).toEqual([false, false, true, false, false, true]);
  });
  it("supports a double-click with needed = 2", () => {
    expect(feed([0, 200], 2)).toEqual([false, true]);
    expect(feed([0, 2000], 2)).toEqual([false, false]);
  });
  it("treats a clock that runs backwards as a new streak", () => {
    expect(feed([500, 400, 450])).toEqual([false, false, false]);
  });
});

describe("typedSequence ('zoo' outside inputs)", () => {
  const type = (keys: string[]) => {
    let buffer = "";
    const fired: boolean[] = [];
    for (const k of keys) {
      const r = typedSequence(buffer, k, ZOO_WORD);
      buffer = r.buffer;
      fired.push(r.fired);
    }
    return fired;
  };
  it("fires when the word is completed, case-insensitively", () => {
    expect(type(["z", "o", "o"])).toEqual([false, false, true]);
    expect(type(["Z", "O", "O"])).toEqual([false, false, true]);
    expect(type(["x", "z", "o", "o"])).toEqual([false, false, false, true]);
    expect(type(["z", "z", "o", "o"])).toEqual([false, false, false, true]);
  });
  it("does not fire on a broken sequence", () => {
    expect(type(["z", "o", "x", "o"])).toEqual([false, false, false, false]);
    expect(type(["o", "o", "z"])).toEqual([false, false, false]);
  });
  it("is reset by non-character keys", () => {
    expect(type(["z", "o", "Shift", "o"])).toEqual([false, false, false, false]);
    expect(type(["z", "o", "Escape", "z", "o", "o"])).toEqual([false, false, false, false, false, true]);
    expect(type(["z", "o", "ArrowLeft", "o"])).toEqual([false, false, false, false]);
  });
  it("starts over after firing", () => {
    expect(type(["z", "o", "o", "o"])).toEqual([false, false, true, false]);
  });
  it("never listens while the user types in a field", () => {
    expect(isTypingTarget("INPUT")).toBe(true);
    expect(isTypingTarget("textarea")).toBe(true);
    expect(isTypingTarget("SELECT")).toBe(true);
    expect(isTypingTarget("DIV", true)).toBe(true);
    expect(isTypingTarget("BODY")).toBe(false);
    expect(isTypingTarget("BUTTON")).toBe(false);
    expect(isTypingTarget(null)).toBe(false);
  });
});

describe("E1 — Zoo alien", () => {
  const run = (s: ZooState, ...a: ZooAction[]) => a.reduce(zooReducer, s);
  it("starts hidden and peeks only on an explicit trigger", () => {
    expect(run("hidden")).toBe("hidden");
    expect(run("hidden", { type: "key", key: "Escape" })).toBe("hidden");
    expect(run("hidden", { type: "dismiss" })).toBe("hidden");
    expect(run("hidden", { type: "trigger" })).toBe("peeking");
  });
  it("ducks back down on a click or on Escape, then hides completely", () => {
    expect(run("peeking", { type: "dismiss" })).toBe("retreated");
    expect(run("peeking", { type: "key", key: "Escape" })).toBe("retreated");
    expect(run("peeking", { type: "key", key: "Enter" })).toBe("peeking");
    expect(run("retreated", { type: "settled" })).toBe("hidden");
    expect(run("hidden", { type: "trigger" }, { type: "dismiss" }, { type: "settled" })).toBe("hidden");
  });
  it("ignores a repeated trigger and a stale settle, and can peek again", () => {
    expect(run("peeking", { type: "trigger" })).toBe("peeking");
    expect(run("peeking", { type: "settled" })).toBe("peeking");
    expect(run("retreated", { type: "trigger" })).toBe("peeking");
    expect(run("retreated", { type: "dismiss" })).toBe("retreated");
  });
  it("says exactly the registered lines", () => {
    expect(ZOO_ALIEN_SAYS).toBe("I'm not here. (Compliance: 100.0%. Please do not notify the Adversary.)");
    expect(ZOO_ALIEN_RETREATS).toBe("log10 BF = 0.000000 (still quarantined)");
  });
  it("finds the Zoo hypothesis card, or nothing", () => {
    const t3 = [
      { id: "dark_forest", name: "Dark Forest" },
      { id: "zoo_hypothesis", name: "Zoo Hypothesis" },
    ];
    expect(findZooId(t3)).toBe("zoo_hypothesis");
    expect(findZooId([{ id: "h3", name: "The Zoo hypothesis" }])).toBe("h3");
    expect(findZooId([{ id: "dark_forest", name: "Dark Forest" }])).toBeNull();
    expect(findZooId([{ id: "zoology_survey", name: "Zoology" }])).toBeNull();
    expect(findZooId([])).toBeNull();
  });
});

describe("E2 — console radio dish", () => {
  it("is a five-line pure-ASCII dish pointing to AGENTS.md and GET /api/queue", () => {
    expect(CONSOLE_DISH).toHaveLength(5);
    const text = consoleGreeting();
    expect(text.split("\n")).toHaveLength(5);
    expect(text).toContain("AGENTS.md");
    expect(text).toContain("GET /api/queue");
    expect(text).toContain("1.42 GHz");
    expect(/^[\x20-\x7e\n]*$/.test(text)).toBe(true);
    expect(text).not.toMatch(/https?:\/\//); // no outbound link
  });
  it("prints once per page load, through console.info only", () => {
    const calls: unknown[][] = [];
    const sink = {
      info: (...a: unknown[]) => void calls.push(a),
      warn: () => {
        throw new Error("console.warn must not be used");
      },
      error: () => {
        throw new Error("console.error must not be used");
      },
    };
    const scope: Record<string, unknown> = {};
    expect(bootGreeting(sink, scope)).toBe(true);
    expect(bootGreeting(sink, scope)).toBe(false);
    expect(bootGreeting(sink, scope)).toBe(false);
    expect(calls).toEqual([[consoleGreeting()]]);
    expect(bootGreeting(sink, {})).toBe(true); // a fresh page load greets again
  });
});

describe("E3 — Los Alamos 1950 pulse", () => {
  const run = (s: PulseState, ...a: PulseAction[]) => a.reduce(pulseReducer, s);
  it("is idle until triggered", () => {
    expect(PULSE_IDLE).toEqual({ toast: false, sweeping: false, run: 0 });
    expect(run(PULSE_IDLE, { type: "key", key: "Escape" })).toBe(PULSE_IDLE);
    expect(run(PULSE_IDLE, { type: "dismiss" })).toBe(PULSE_IDLE);
    expect(run(PULSE_IDLE, { type: "sweepEnd" })).toBe(PULSE_IDLE);
  });
  it("runs a single 1.5 s sweep and shows the toast", () => {
    expect(PULSE_SWEEP_MS).toBe(1500);
    const s = run(PULSE_IDLE, { type: "trigger" });
    expect(s).toEqual({ toast: true, sweeping: true, run: 1 });
    // A second double-click during the sweep does not stack a second sweep.
    expect(run(s, { type: "trigger" })).toEqual({ toast: true, sweeping: true, run: 1 });
    // The sweep ends on its own; the toast stays until dismissed.
    expect(run(s, { type: "sweepEnd" })).toEqual({ toast: true, sweeping: false, run: 1 });
  });
  it("dismisses on a click or Escape, and can be triggered again", () => {
    const shown = run(PULSE_IDLE, { type: "trigger" }, { type: "sweepEnd" });
    expect(run(shown, { type: "dismiss" })).toEqual({ toast: false, sweeping: false, run: 1 });
    expect(run(shown, { type: "key", key: "Escape" })).toEqual({ toast: false, sweeping: false, run: 1 });
    expect(run(shown, { type: "key", key: "x" })).toBe(shown);
    expect(run(shown, { type: "dismiss" }, { type: "trigger" })).toEqual({ toast: true, sweeping: true, run: 2 });
  });
  it("stops the sweep when dismissed mid-way", () => {
    expect(run(PULSE_IDLE, { type: "trigger" }, { type: "key", key: "Escape" })).toEqual({ toast: false, sweeping: false, run: 1 });
  });
  it("says exactly the registered line", () => {
    expect(LOS_ALAMOS_SAYS).toBe("Where is everybody? — Los Alamos, 1950 (still 0 detections).");
  });
});

describe("E4 — HIP 1692 neighbourhood wink", () => {
  it("builds the footnote from the live distances", () => {
    expect(hipWink(23.0, 788.7067)).toBe("23 pc and 789 pc are slightly different neighborhoods.");
  });
  it("follows the data instead of repeating a remembered number", () => {
    expect(hipWink(23.0, 752.614616349562)).toBe("23 pc and 753 pc are slightly different neighborhoods.");
    expect(hipWink(5, 1234.4)).toBe("5 pc and 1,234 pc are slightly different neighborhoods.");
  });
  it("stays silent when a distance is missing", () => {
    expect(hipWink(null, 788.7)).toBeNull();
    expect(hipWink(23, undefined)).toBeNull();
    expect(hipWink(0, 788.7)).toBeNull();
    expect(hipWink(23, Number.NaN)).toBeNull();
  });
  it("toggles on click and closes on Escape", () => {
    expect(winkReducer(false, { type: "toggle" })).toBe(true);
    expect(winkReducer(true, { type: "toggle" })).toBe(false);
    expect(winkReducer(true, { type: "key", key: "Escape" })).toBe(false);
    expect(winkReducer(true, { type: "key", key: "a" })).toBe(true);
    expect(winkReducer(false, { type: "key", key: "Escape" })).toBe(false);
  });
});
