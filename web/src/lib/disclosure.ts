// Progressive disclosure (DESIGN.md Sec. 1 law 4 and Sec. 2): the pure logic behind the
// header Provenance popover, the Macro Desk's Advanced & Sensitivity drawer summary, the
// Overview's queue tally and the Radio / Infrared sub-tabs. Pure data and pure functions
// (unit-tested in disclosure.test.ts). No I/O, no DOM.
//
// A disclosure only changes what is on screen. Nothing here reads, rounds or re-derives a
// model output: every value is passed through from /api/health, /api/queue or the control
// state the caller already holds.
import type { Channel, DiskProfile, Geometry, Health, PointingMergePolicy, Queue } from "../api";
import { DISK_PROFILE_LABELS, isFiniteGeometry } from "./geometry";
import { DEFAULT_MERGE_POLICY, type HelpContent } from "./merge";
import { isCleanGitSha } from "./format";

// ------------------------------------------------------------ header provenance
export interface ProvenanceRow {
  key: "git" | "catalog" | "wise" | "gaia_dr4" | "seed" | "receipt";
  label: string;
  /** A SHA-256 / git digest rendered as a truncated hash, or null for a plain value. */
  sha: string | null;
  /** Plain value (seed, receipt version) when `sha` is null. */
  text: string | null;
  /** True when the value needs the reader's attention (a git tree with local changes). */
  warn: boolean;
  /** Plain-English line shown beside the value. */
  note: string;
}

/**
 * Rows of the header Provenance popover, in a fixed order. Missing values stay missing ("—")
 * rather than being filled from memory; the Gaia DR4 row says "not pinned" until a survey
 * pins the overlay.
 */
export function provenanceRows(h: Health | null | undefined, seed: number): ProvenanceRow[] {
  const gitClean = isCleanGitSha(h?.git_sha);
  return [
    {
      key: "git",
      label: "git",
      sha: h?.git_sha ?? null,
      text: null,
      warn: !!h && !gitClean,
      note: h ? (gitClean ? "commit the server is running" : "not a clean commit: the served tree has local changes") : "loading…",
    },
    { key: "catalog", label: "catalog", sha: h?.catalog_sha256 ?? null, text: null, warn: false, note: "locked Breakthrough Listen target catalog (SHA-256)" },
    { key: "wise", label: "WISE σ_sys", sha: h?.wise_calibration_sha256 ?? null, text: null, warn: false, note: "pinned AllWISE W3 centroid calibration (SHA-256)" },
    {
      key: "gaia_dr4",
      label: "Gaia DR4",
      sha: h?.gaia_dr4_overlay_sha256 ?? null,
      text: h && !h.gaia_dr4_overlay_sha256 ? "not pinned" : null,
      warn: false,
      note: "dual-mirror audit overlay (SHA-256); no likelihood reads it",
    },
    { key: "seed", label: "rng_seed", sha: null, text: String(seed), warn: false, note: "seed of the Macro Desk, Infrared and Adversary views" },
    {
      key: "receipt",
      label: "receipt",
      sha: null,
      text: `v${h?.receipt_schema_version ?? "—"} · offline`,
      warn: false,
      note: "receipt schema version; every number is computed locally, no network",
    },
  ];
}

/** Short flag shown on the closed Provenance button, so a problem is never hidden by folding. */
export function provenanceAlert(h: Health | null | undefined): string | null {
  if (!h) return null;
  return isCleanGitSha(h.git_sha) ? null : "git tree not clean";
}

// --------------------------------------------- Macro Desk: advanced control summary
export interface OverridePill {
  key: string;
  text: string;
  /** "warn" mirrors an amber caption inside the drawer (e.g. a seed this host does not serve). */
  tone: "neutral" | "warn";
}

export const ALL_CHANNELS: readonly Channel[] = ["radio", "infrared", "solar_system"];

/**
 * One pill per secondary control that differs from its default, so a collapsed drawer never
 * hides an active override. Under the finite Galaxy the disk profile is always listed (it is
 * live there even at its default); a warning state is always listed.
 */
export function advancedOverrides(s: {
  geometry: Geometry;
  diskProfile: DiskProfile;
  marginalize: boolean;
  mergePolicy: PointingMergePolicy;
  earth: boolean;
  channels: readonly Channel[];
  seed: number;
  defaultSeed?: number;
  allowedSeeds?: readonly number[] | null;
  /** True when the merge-policy caption is amber (union + flat probability + radio on). */
  mergeGuardActive?: boolean;
}): OverridePill[] {
  const out: OverridePill[] = [];
  if (isFiniteGeometry(s.geometry)) out.push({ key: "disk", text: `disk: ${DISK_PROFILE_LABELS[s.diskProfile]}`, tone: "neutral" });
  if (s.marginalize) out.push({ key: "lookback", text: "T marginalised (50 kyr–10 Myr)", tone: "neutral" });
  if (s.mergePolicy !== DEFAULT_MERGE_POLICY) {
    out.push({ key: "merge", text: "+ Gaia DR3 background stars", tone: s.mergeGuardActive ? "warn" : "neutral" });
  }
  if (!s.earth) out.push({ key: "earth", text: "Earth-unreached conditioning off", tone: "neutral" });
  const off = ALL_CHANNELS.filter((c) => !s.channels.includes(c));
  if (off.length > 0) out.push({ key: "channels", text: `channels off: ${off.join(", ")}`, tone: "neutral" });
  const defaultSeed = s.defaultSeed ?? 42;
  const unserved = !!s.allowedSeeds && s.allowedSeeds.length > 0 && !s.allowedSeeds.includes(s.seed);
  if (unserved) out.push({ key: "seed", text: `seed ${s.seed} not served here`, tone: "warn" });
  else if (s.seed !== defaultSeed) out.push({ key: "seed", text: `seed ${s.seed}`, tone: "neutral" });
  return out;
}

// ------------------------------------------------------------ Overview: queue tally
export interface QueueTally {
  closed: number;
  total: number;
  open: number;
  tier1: { closed: number; total: number };
  tier0: { closed: number; total: number };
}

/** Completed / registered jobs over both queues (a job counts as closed only when "completed"). */
export function queueTally(q: Queue | null | undefined): QueueTally | null {
  if (!q) return null;
  const count = (jobs: readonly { status: string }[]) => ({ closed: jobs.filter((j) => j.status === "completed").length, total: jobs.length });
  const tier1 = count(q.tier1_archival);
  const tier0 = count(q.tier0_compute);
  const open = [...q.tier1_archival, ...q.tier0_compute].filter((j) => j.status === "open").length;
  return { closed: tier1.closed + tier0.closed, total: tier1.total + tier0.total, open, tier1, tier0 };
}

// ------------------------------------------------------ Radio / Infrared sub-tabs
export interface SubTab<T extends string> {
  id: T;
  /** Plain-English tab label. */
  label: string;
  /** Registry ids / headline the tab carries, in subtle monospace beneath the label. */
  sub: string;
  /** One-line caption shown under the tab row while this tab is active. */
  caption: string;
}

export type RadioTab = "survey" | "gaia" | "beam";

export const RADIO_TABS: readonly SubTab<RadioTab>[] = [
  {
    id: "survey",
    label: "692-Target Survey & HIP 1692",
    sub: "V1 · distance vs EIRP_min",
    caption: "The primary Breakthrough Listen survey: every target's distance and minimum detectable EIRP, the HIP 1692 distance revision, and the full target table.",
  },
  {
    id: "gaia",
    label: "Gaia DR4 Audit",
    sub: "qualified_null · dual-mirror",
    caption: "Pilot Mission 3: the Gaia DR4 astrometric audit of the 692 primaries. A non-destructive overlay — no likelihood reads it, so the verified headline is unchanged.",
  },
  {
    id: "beam",
    label: "Off-Axis Beam & Background Shells",
    sub: "V7 · Gaia DR3 field",
    caption: "The Gaia DR3 background stars inside the GBT beams, the catalog pointing-centre corrections, the V7 beam roll-off and the illustrative EIG of the background null.",
  },
];

export const RADIO_TABS_HELP: HelpContent = {
  title: "What the three Radio sections hold",
  tradeoff:
    "Switching sections only changes what is on screen. Every value comes from the same local payloads (GET /api/radio/drilldown and GET /api/radio/gaia-dr4); no section re-runs the engine, " +
    "and none of them changes the verified headline on the Macro Desk.",
  invariant:
    "Tier colours stay tier colours in every section: emerald published_catalog, cyan reproduced_archive, dashed amber illustrative_calibration. Dense tables are folded, never dropped: " +
    "each one is a click away and still carries its own provenance.",
  cli: ["uv run fermi-desk adversary run --seed 42", "uv run fermi-desk gaia-dr4-audit", "uv run fermi-desk background-field"],
};

export type InfraredTab = "psf" | "large_n" | "gate2";

export const INFRARED_TABS: readonly SubTab<InfraredTab>[] = [
  {
    id: "psf",
    label: "PSF & Blend Physics",
    sub: "V2 + V8 · Candidates D & E",
    caption: "Why a 1″ background galaxy hides inside the W3 PSF: the PSF cross-section, the JWST anchors, the blend-recovery heatmap and the illustrative contamination flip strip.",
  },
  {
    id: "large_n",
    label: "Large-N Campaign",
    sub: "centroid false alarms · Gate #1",
    caption: "Does the centroid screen's false-alarm rate hold on a much larger withheld sample? The large-N campaign at the locked floor, then the Gate #1 calibration it tests.",
  },
  {
    id: "gate2",
    label: "Gate #2 & unWISE Comparison",
    sub: "Atlas vs unWISE · Arm A / Arm B",
    caption: "Side by side: the smoothed AllWISE Atlas and the unsmoothed unWISE W3 coadds under the same screens, then the matched centered-excess control.",
  },
];

export const INFRARED_TABS_HELP: HelpContent = {
  title: "What the three Infrared sections hold",
  tradeoff:
    "Switching sections only changes what is on screen. Every value comes from one seeded payload (GET /api/infrared/drilldown at the current seed); no section re-runs a grid, " +
    "and none of them changes the verified headline on the Macro Desk.",
  invariant:
    "Archive-measured results are cyan (reproduced_archive); the synthetic grid and the contamination flip are dashed amber (illustrative_calibration) and stay out of the verified headline. " +
    "Dense tables are folded, never dropped.",
  cli: ["uv run fermi-desk ir-drilldown --seed 42"],
};
