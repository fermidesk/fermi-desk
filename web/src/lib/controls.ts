// V3 (DESIGN.md Sec. 2): control legibility copy. For every interactive control on the Macro
// Desk, Radio, Infrared and Action Queue views this module holds the plain-English label, the
// option labels (the exact API / CLI enum stays visible beneath them), the one-line caption
// that changes with the active option, and the `?` popover (trade-off, invariant or source,
// CLI flag). Pure data and pure functions (unit-tested in controls.test.ts). No I/O, no DOM.
//
// The merge-policy control and the earth_unreached term note live in merge.ts; the IR source
// and screen controls live in unwise.ts.
import type { Channel, DiskProfile, Geometry, RadioMode } from "../api";
import { LEDGER_FILTER_CONTROL } from "./contributions";
import { DISK_PROFILE_LABELS } from "./geometry";
import type { HelpContent } from "./merge";

export interface ControlCopy<T extends string> {
  /** Plain-English control label. */
  label: string;
  /** Plain-English option labels; the enum is rendered beneath in monospace. */
  options: Record<T, string>;
  help: HelpContent;
}

const kyr = (v: number | null | undefined): string | null => (typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(1)} kyr` : null);

// ------------------------------------------------------------------- geometry
export const GEOMETRY_CONTROL: ControlCopy<Geometry> = {
  label: "Shape of the Galaxy the fronts spread through",
  options: {
    thin_disk_2d: "Flat sheet (2D)",
    thick_disk_3d: "Thick slab (3D)",
    finite_disk_3d: "Finite Galaxy (3D)",
  },
  help: {
    title: "Which Galaxy do settlement fronts expand through?",
    tradeoff:
      "Flat sheet: origins on an infinite 2D plane — the simplest case, where doubling the speed and quartering the origin rate leaves P(Earth reached) unchanged. " +
      "Thick slab: an infinite slab |z| ≤ h_z = 300 pc, where small bubbles grow as spheres and large ones as disks. " +
      "Finite Galaxy: an axisymmetric disk of radius R_gal = 15 kpc centred on the Galactic Centre with the Sun 8.178 kpc out, so fronts can run out of Galaxy.",
    invariant:
      "The geometry is always explicit, never a hidden default (SPEC.md Sec. 2, invariant 5). The two infinite modes are a local approximation valid only while v_exp × T ≤ 8 kpc; " +
      "beyond that the receipt reports LOCAL APPROX VIOLATED. finite_disk_3d has no such limit and reports VALID (FINITE GALAXY). The two infinite modes are kept byte-identical for replay.",
    cli: ["--geometry thin_disk_2d", "--geometry thick_disk_3d", "--geometry finite_disk_3d"],
  },
};

/** Caption under the geometry control. `tValidKyr` is the shortest cutoff in the receipt. */
export function geometryCaption(geometry: Geometry, tValidKyr?: number | null): string {
  const t = kyr(tValidKyr);
  const limit = t ? ` The fastest front outgrows the 8 kpc local limit after T_valid = ${t}.` : "";
  if (geometry === "thin_disk_2d") {
    return `Infinite flat sheet: P(Earth reached) is identical for both regimes, so earth_unreached adds nothing and the verified headline rests on radio alone.${limit}`;
  }
  if (geometry === "thick_disk_3d") {
    return `Infinite slab 300 pc thick: the flat-sheet cancellation no longer holds exactly, so earth_unreached moves the verified headline slightly.${limit}`;
  }
  return "Finite disk, R_gal = 15 kpc, Sun at 8.178 kpc: fast fronts are bounded by the Galaxy's edge, so earth_unreached depends on Galactic structure and moves the verified headline. No infinite-disk limit applies.";
}

// --------------------------------------------------------------- disk profile
export const DISK_PROFILE_CONTROL: ControlCopy<DiskProfile> = {
  label: "How origin sites are spread through the disk",
  options: DISK_PROFILE_LABELS,
  help: {
    title: "Where in the finite Galaxy do civilizations arise?",
    tradeoff:
      "Uniform slab: the same origin density everywhere inside R ≤ R_gal, |z| ≤ h_z — identical to the thick slab wherever the Galactic edge is out of causal reach. " +
      "Exponential disk: density falls as exp(−R / R_d) with R_d = 2.6 kpc and as exp(−|z| / h_z), so most origins lie toward the Galactic Centre, inside the Sun's orbit.",
    invariant:
      "Both profiles are normalised to the same column-integrated origin rate at the Sun's radius, so the choice moves mass around the Galaxy without changing the local rate. " +
      "Only finite_disk_3d reads this option; it is sent as the default otherwise, so it never changes an infinite-disk result or its cache key.",
    cli: ["--geometry finite_disk_3d --disk-profile uniform", "--geometry finite_disk_3d --disk-profile exponential"],
  },
};

export function diskProfileCaption(profile: DiskProfile): string {
  return profile === "uniform"
    ? "Constant origin density out to the 15 kpc edge. Changes earth_unreached and radio (both verified), through the finite-Galaxy model."
    : "Origins concentrated toward the Galactic Centre (scale length 2.6 kpc), same local rate at the Sun. Changes earth_unreached and radio (both verified).";
}

// ------------------------------------------------------------------ radio mode
export const RADIO_MODE_CONTROL: ControlCopy<RadioMode> = {
  label: "How a reached star becomes a radio detection",
  options: {
    flat_probability: "Same chance for every star",
    distance_scaled_eirp: "Brightness needed grows with distance",
    fixed_power_eirp: "Fixed-Power EIRP",
  },
  help: {
    title: "What does a null radio result rule out?",
    tradeoff:
      "Same chance for every star: each reached star is detected with one fixed probability, whatever its distance. Nothing illustrative enters, but a star 800 pc away counts as much as one 5 pc away. " +
      "Brightness grows with distance: a transmitter is detected only above that star's own EIRP_min = 4π d² F_min, with transmitter power drawn from an assumed luminosity function. " +
      "Fixed-Power EIRP: tests three explicit narrowband beacon marks (10¹³ W, 10¹⁵ W, 10¹⁷ W) side by side with zero assumed transmitter power prior and zero combined headline.",
    invariant:
      "F_min is the Enriquez et al. (2017) sensitivity, so EIRP_min is verified per target; the transmitter luminosity function and ideal_radiometer step baseline are illustrative_calibration. " +
      "Under verified_channels_only, fixed_power_eirp primaries promote only once a blinded, signal-class-matched reproduced_archive recovery artifact is pinned (ruling v0.2.3-R7 / v0.4.0b-R2).",
    cli: [
      "--radio-mode flat_probability",
      "--radio-mode distance_scaled_eirp",
      "--radio-mode fixed_power_eirp --radio-mark beacon_1e13_w",
    ],
  },
};

export function radioModeCaption(mode: RadioMode, radioOn: boolean): string {
  if (!radioOn) return "Radio channel is off: this choice changes nothing in the current run.";
  if (mode === "flat_probability") {
    return "One flat detection probability per reached star, ignoring distance: no illustrative input, so radio stays IN the verified headline.";
  }
  if (mode === "fixed_power_eirp") {
    return "Evaluates three fixed beacon marks (10¹³ W, 10¹⁵ W, 10¹⁷ W) side by side with zero combined headline: HELD OUT as illustrative_calibration under ideal_radiometer until blinded stratified recovery is pinned.";
  }
  return "Each star needs its own EIRP_min = 4πd²F_min from an illustrative transmitter luminosity function: radio is HELD OUT of the verified headline.";
}

// ------------------------------------------------- Earth-unreached conditioning
export const EARTH_CONTROL = {
  label: "Use the fact that Earth is unreached",
  optionOn: "Condition on Earth unreached",
  help: {
    title: "Why condition on Earth being unreached?",
    tradeoff:
      "On: every count of settled neighbours is computed given that no front has reached Earth, and P(Earth unreached | H) enters as its own term. " +
      "Off: neighbours are counted as if we knew nothing about our own location, which makes the two flagship regimes predict the same number of reached targets.",
    invariant:
      "The conditioning is reported as a separate likelihood factor, never folded silently into a channel (SPEC.md Sec. 4.3). It is a model term: no survey data enter it, " +
      "so it counts as verified, and its Galactic-structure assumptions are stated on its row below.",
    cli: ["--earth-condition", "--no-earth-condition"],
  } satisfies HelpContent,
} as const;

export function earthCaption(on: boolean): string {
  return on
    ? "On: neighbour counts are conditioned on Earth being unreached, and earth_unreached enters the verified headline as a model term."
    : "Off: neighbours are counted unconditionally and the earth_unreached term is dropped from the headline — the one fact we know for certain goes unused.";
}

// -------------------------------------------------------------------- channels
export const CHANNEL_LABEL: Record<Channel, string> = {
  radio: "Radio (Breakthrough Listen)",
  infrared: "Mid-infrared (Hephaistos)",
  solar_system: "Solar System (no artifacts)",
};

export const CHANNELS_CONTROL = {
  label: "Evidence channels in this run",
  help: {
    title: "Which observations take part?",
    tradeoff:
      "Radio: zero detections among the Breakthrough Listen targets. Mid-infrared: the Project Hephaistos Dyson-candidate count, read through an illustrative completeness / false-positive bracket. " +
      "Solar System: no artifacts found nearby, with an illustrative detection probability. Switching a channel off removes its term from the run; at least one stays on.",
    invariant:
      "Bayes factors use only the channels both hypotheses share. A channel being active does not put it in the headline: infrared and Solar System carry illustrative_calibration inputs " +
      "and are held out of the verified headline unless you opt in.",
    cli: ["--channels radio,infrared,solar_system", "--channels radio"],
  } satisfies HelpContent,
} as const;

/** Caption under the channel checkboxes: what is active and what can reach the verified headline. */
export function channelsCaption(channels: readonly Channel[], radioMode: RadioMode): string {
  const order: Channel[] = ["radio", "infrared", "solar_system"];
  const active = order.filter((c) => channels.includes(c));
  const verified = active.filter((c) => c === "radio" && radioMode === "flat_probability");
  const held = active.filter((c) => !verified.includes(c));
  const list = (xs: Channel[]) => xs.join(", ");
  const tail =
    verified.length > 0
      ? `Verified headline uses: ${list(verified)}.${held.length ? ` Held out as illustrative: ${list(held)}.` : ""}`
      : `None of the active channels is verified-tier in this mode: the verified headline rests on the model term alone. Held out as illustrative: ${list(held)}.`;
  return `Active: ${list(active)}. ${tail}`;
}

// ------------------------------------------------------------------------ seed
export const SEED_CONTROL = {
  label: "Random seed",
  help: {
    title: "What does the seed change?",
    tradeoff:
      "The seed fixes every Monte Carlo draw (origin sites, importance samples, injection grids). The same seed and options replay the same numbers and the same results_sha256; " +
      "a different seed moves results only within their Monte Carlo error.",
    invariant:
      "Deterministic seeded replay is a core invariant (AGENTS.md Sec. 2): no code path draws unseeded random numbers, and the seed is written into every receipt. " +
      "A public read-only host answers an allowlist of seeds (default 42) so every request stays inside pre-computed caches.",
    cli: ["--seed 42"],
  } satisfies HelpContent,
} as const;

export function seedCaption(seed: number, allowedSeeds: readonly number[] | null | undefined): string {
  if (allowedSeeds && allowedSeeds.length > 0) {
    const served = allowedSeeds.join(", ");
    return allowedSeeds.includes(seed)
      ? `Seed ${seed}: served from this host's cache. This read-only host answers seed${allowedSeeds.length > 1 ? "s" : ""} ${served} only; run other seeds locally with the CLI.`
      : `Seed ${seed} is not served here (HTTP 400): this read-only host answers seed${allowedSeeds.length > 1 ? "s" : ""} ${served} only. Run it locally with the CLI.`;
  }
  return `Seed ${seed} fixes every Monte Carlo draw: the same seed and options replay the same results_sha256. Does not change which terms are verified.`;
}

// ------------------------------------------------- include illustrative channels
export const ILLUSTRATIVE_CONTROL = {
  label: "Headline policy",
  optionOn: "Include Illustrative Channels in Headline BF",
  help: {
    title: "Should assumed calibrations count toward the headline?",
    tradeoff:
      "Off (default): the headline sums verified terms only; illustrative terms are still computed and listed, hatched amber, beside it. " +
      "On: illustrative terms are added in. The total then reflects assumed calibrations — a sensitivity exercise that shows how far an assumption can move the answer.",
    invariant:
      "verified_channels_only is the default headline policy and illustrative data never blends into verified bounds (AGENTS.md law 1; DESIGN.md Sec. 1). " +
      "When this is on, the verdict turns amber and carries the red banner ILLUSTRATIVE CHANNELS INCLUDED — NOT AN OBSERVATIONAL BOUND.",
    cli: ["--include-illustrative"],
  } satisfies HelpContent,
} as const;

export function illustrativeCaption(on: boolean): string {
  return on
    ? "ON: illustrative calibrations are folded into the headline. The number below is a sensitivity exercise, NOT an observational bound."
    : "Off: the headline uses verified channels only. Illustrative terms are computed and shown hatched, but held out.";
}

// -------------------------------------------------------- lookback marginalisation
export const LOOKBACK_CONTROL = {
  label: "How long civilizations have had to spread (lookback T)",
  help: {
    title: "Fix the lookback window, or integrate over it?",
    tradeoff:
      "Off: T is fixed at the registry default (1 Myr), one number nobody knows. On: T is integrated over a log-uniform prior from 50 kyr to 10 Myr, " +
      "so the result no longer hangs on a single guess — at the cost of one full run per quadrature node (16 nodes, up to a few minutes).",
    invariant:
      "The integral is taken in likelihood space, P(data | H) = Σ_k w_k Π_c P_c(data_c | H, T_k); log-probabilities are never averaged (rulings v0.2.0-R1 and v0.2.0-R3). " +
      "Terms become chain-rule conditionals that sum exactly to the joint marginal. Under the infinite-disk geometries most nodes exceed T_valid and stay flagged VIOLATED.",
    cli: ["--marginalize-lookback"],
  } satisfies HelpContent,
} as const;

export function lookbackCaption(on: boolean, nNodes?: number | null): string {
  if (!on) return "Off: T is fixed at the registry default (1 Myr). Turning this on changes the verified headline terms.";
  const nodes = typeof nNodes === "number" ? `${nNodes} quadrature nodes` : "16 quadrature nodes";
  return `On: T is integrated over a log-uniform prior, 50 kyr–10 Myr (${nodes}, one full run each). The verified headline is now a marginal over T; the sweep curve below shows each node.`;
}

// ------------------------------------------------------- hypothesis-table view tab
export type TableTab = "lr" | "raw";

export const TABLE_TAB_CONTROL: ControlCopy<TableTab> = {
  label: "Numbers shown per component",
  options: { lr: "Relative to “nothing there”", raw: "Raw probability of the data" },
  help: {
    title: "Likelihood ratio or raw probability?",
    tradeoff:
      "Relative to “nothing there”: each component divided by its hypothesis-independent null (no settlement, zero emission, silent sky). 0 means the hypothesis predicts the data exactly as well as an empty Galaxy. " +
      "Raw: log10 P(data | H) itself, which for the mid-IR count includes how likely the candidates are as pure false positives.",
    invariant:
      "For the zero-detection radio, Solar System and Earth-unreached terms the null probability is exactly 1, so the two views coincide; they differ only for the mid-IR count (SPEC.md Sec. 4.3). " +
      "This is a display choice: it changes no Bayes factor.",
    cli: ["receipt field: components.<term>.log10_lr_vs_null", "receipt field: components.<term>.log10_p_data_given_h"],
  },
};

export function tableTabCaption(tab: TableTab): string {
  return tab === "lr"
    ? "Showing log10 [P(data | H) / P(data | empty Galaxy)] per component. Display only: the headline is unchanged."
    : "Showing raw log10 P(data | H) per component. Display only: the headline is unchanged.";
}

// ---------------------------------------------- infrared: synthetic-grid floor view
export type FloorView = "measured" | "legacy" | "delta";

export const FLOOR_VIEW_CONTROL: ControlCopy<FloorView> = {
  label: "Registration floor used in the synthetic grid",
  options: { measured: "Measured floor", legacy: "Legacy floor", delta: "Difference" },
  help: {
    title: "How well can a W3 centroid be pinned to a star?",
    tradeoff:
      "The centroid screen flags a source whose W3 position sits too far from its Gaia position; “too far” is set by a registration floor σ_sys added to the statistical error. " +
      "Measured: the floor this project measured on real AllWISE controls. Legacy: the 0.5″ value quoted by Suazo et al. (2024). Difference: measured minus legacy recovery, cell by cell.",
    invariant:
      "The measured floor is reproduced_archive and locked by SHA-256; it is never refitted. The grid it is applied to here is a synthetic Gaussian PSF (illustrative_calibration), " +
      "so the whole panel stays amber. Both grids share one seed, so the difference reflects σ_sys alone.",
    cli: ["uv run fermi-desk ir-drilldown --seed 42", "uv run fermi-desk ir-drilldown --seed 42 --sigma-sys 0.5"],
  },
};

export function floorViewCaption(view: FloorView, measuredArcsec: number | null | undefined, legacyArcsec: number | null | undefined): string {
  const m = typeof measuredArcsec === "number" ? `${measuredArcsec.toFixed(3)}″` : "the measured value";
  const l = typeof legacyArcsec === "number" ? `${legacyArcsec.toFixed(3)}″` : "the legacy value";
  if (view === "measured") return `Synthetic blends screened with the measured floor σ_sys = ${m}. Illustrative grid: not part of any verified headline.`;
  if (view === "legacy") return `Synthetic blends screened with the legacy floor σ_sys = ${l} (Suazo et al. 2024). Illustrative grid: not part of any verified headline.`;
  return `Measured (${m}) minus legacy (${l}) recovery: green cells are blends the tighter measured floor newly flags. Illustrative grid.`;
}

// ------------------------------------------------------------- queue: tier tabs
export type QueueTab = "t1" | "t0";

export const QUEUE_TAB_CONTROL: ControlCopy<QueueTab> = {
  label: "Which experiments to list",
  options: { t1: "New sky data (Tier-1 archival)", t0: "Offline compute (Tier-0)" },
  help: {
    title: "Two kinds of experiment, two rankings",
    tradeoff:
      "Tier-1 archival jobs fetch new data from public archives; they are ranked by expected information gain per hour of effort (bits/hr) and run only from a terminal, never from this page. " +
      "Tier-0 compute jobs are deterministic offline sweeps; they add no sky photons, so their expected information gain is 0 bits by construction, and they are ranked by diagnostic priority.",
    invariant:
      "A registered prediction is never overwritten by its outcome: a completed job keeps expected_eig_bits and links the realized evidence beside it. " +
      "Run and Verify Replay execute engine code and are refused (HTTP 403) on a read-only host; replay must reproduce the recorded output_sha256 byte for byte.",
    cli: ["uv run fermi-desk queue list", "uv run fermi-desk queue run <job_id> --seed 42", "uv run fermi-desk queue replay <job_id>"],
  },
};

export function queueTabCaption(tab: QueueTab, counts: { open: number; completed: number; total: number } | null, readOnly: boolean | null): string {
  const n = counts ? `${counts.total} job${counts.total === 1 ? "" : "s"} (${counts.completed} completed, ${counts.open} open)` : "jobs";
  if (tab === "t1") return `${n} that need live archive data, ranked by expected bits per hour. They run from a terminal only; the scatter below plots effort against information.`;
  const mode = readOnly === true ? "This host is read-only: copy the CLI command to run one locally." : readOnly === false ? "Run and Verify Replay are enabled on this local server." : "Checking whether this server allows runs.";
  return `${n} that run offline and add 0 bits by construction, ranked by diagnostic priority. ${mode}`;
}

// ----------------------------------------------------- radio: beam-pair filter
export const PAIR_FILTER_CONTROL = {
  label: "Find a beam-sharing pair",
  help: {
    title: "Why list stars that share a telescope beam?",
    tradeoff:
      "Two catalogued targets closer than one beam width were observed in the same pointing. Typing here filters the list by target name; clicking a column header sorts it. " +
      "Neither changes any result: it is a way to inspect the pairs the engine found.",
    invariant:
      "Strict non-double-counting (SPEC.md Sec. 2, invariant 4): each star enters the likelihood once, and a shared pointing is never counted as two independent observations. " +
      "The same audit runs in the adversary feed (duplicate_pointings).",
    cli: ["uv run fermi-desk adversary run --seed 42"],
  } satisfies HelpContent,
} as const;

const SORT_LABEL: Record<string, string> = {
  pair_id: "pair id",
  a: "target name",
  separation_arcmin: "separation",
  separation_over_beam_fwhm: "fraction of the beam width",
};

export function pairFilterCaption(shown: number, total: number, query: string, sortKey: string, ascending: boolean): string {
  const which = query.trim() ? `${shown} of ${total} pairs match “${query.trim()}”` : `All ${total} pairs`;
  return `${which}, sorted by ${SORT_LABEL[sortKey] ?? sortKey} (${ascending ? "ascending" : "descending"}). Display only: every star is still counted once.`;
}

// ---------------------------------------------------------------- audit registry
/**
 * Every control the views expose, for the legibility audit test: each must have a
 * non-empty label, at least one CLI line and a caption function that reacts to its state.
 */
export const CONTROL_HELP: Record<string, { label: string; help: HelpContent }> = {
  geometry: GEOMETRY_CONTROL,
  disk_profile: DISK_PROFILE_CONTROL,
  radio_mode: RADIO_MODE_CONTROL,
  earth_unreached: EARTH_CONTROL,
  channels: CHANNELS_CONTROL,
  seed: SEED_CONTROL,
  include_illustrative: ILLUSTRATIVE_CONTROL,
  marginalize_lookback: LOOKBACK_CONTROL,
  table_tab: TABLE_TAB_CONTROL,
  ir_floor_view: FLOOR_VIEW_CONTROL,
  queue_tab: QUEUE_TAB_CONTROL,
  ledger_filter: LEDGER_FILTER_CONTROL,
  radio_pair_filter: PAIR_FILTER_CONTROL,
};
