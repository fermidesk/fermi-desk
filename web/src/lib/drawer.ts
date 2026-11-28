// Global "How to Read This Desk" reference drawer (DESIGN.md Sec. 2): content and state.
// Pure data and a pure reducer (unit-tested in drawer.test.ts). No I/O, no DOM.
//
// The drawer holds definitions, not results: it states thresholds and rules that are fixed
// by the method (Jeffreys edges, tier meanings, registry constants) and points to the views
// for every live number.

export const DRAWER_TITLE = "How to Read This Desk";

export type DrawerSectionId = "bayes" | "tiers" | "earth" | "quarantine";

export interface DrawerItem {
  /** Leading term, rendered in monospace when `mono` is set. */
  term: string;
  mono?: boolean;
  /** Data-tier class for a colour chip beside the term (tiers section only). */
  tier?: "published" | "archive" | "illustrative" | "quarantine";
  text: string;
}

export interface DrawerSection {
  id: DrawerSectionId;
  title: string;
  lead: string;
  items: DrawerItem[];
  /** One closing sentence: the rule the desk follows because of this concept. */
  rule: string;
}

export const DRAWER_SECTIONS: readonly DrawerSection[] = [
  {
    id: "bayes",
    title: "Bayes factors (log10 BF) and Jeffreys' scale",
    lead:
      "A Bayes factor compares how well two hypotheses predicted the same data: BF = P(data | A) / P(data | B). " +
      "The desk reports its base-10 logarithm, so +1 means the data were ten times more probable under A, −1 ten times more probable under B, and 0 means no preference.",
    items: [
      { term: "|log10 BF| < 0.5", mono: true, text: "Null separation — “barely worth mentioning”. The data do not tell the two hypotheses apart." },
      { term: "0.5 to 1", mono: true, text: "Substantial: a factor of 3 to 10. Worth noting, not a verdict." },
      { term: "1 to 2", mono: true, text: "Strong: a factor of 10 to 100." },
      { term: "above 2", mono: true, text: "Decisive: more than a factor of 100." },
    ],
    rule:
      "A null is a result, not a failure. When the verified data cannot separate two regimes the desk says exactly that; it never tunes priors, thresholds or seeds to make a number look exciting.",
  },
  {
    id: "tiers",
    title: "Data-tier colour badges",
    lead: "Every number carries the tier of the weakest input behind it. The colour tells you how far to trust it before you read the value.",
    items: [
      { term: "published_catalog", mono: true, tier: "published", text: "Emerald. Taken as printed from a peer-reviewed catalog, pinned by SHA-256." },
      { term: "reproduced_archive", mono: true, tier: "archive", text: "Cyan. Re-measured by this project from public archives, with the query receipt and the commit that ran it." },
      { term: "illustrative_calibration", mono: true, tier: "illustrative", text: "Amber, dashed and hatched. A plausible assumption or sensitivity bracket, not a measurement." },
    ],
    rule:
      "Illustrative channels are computed and shown, but held out of the verified headline: one assumed calibration can flip a preference, so it must never be read as an observational bound. Opting in turns the headline amber with a red banner.",
  },
  {
    id: "earth",
    title: "Earth-unreached conditioning",
    lead:
      "We know one thing for certain: no settlement front has reached Earth. Conditioning on that fact changes how many settled neighbours each hypothesis predicts around us — " +
      "many slow, small bubbles leave room for settled stars nearby, while a few fast fronts that have not reached Earth have reached almost nothing near it either.",
    items: [
      { term: "earth_unreached", mono: true, text: "P(Earth unreached | H) enters the headline as its own verified model term. It uses no survey, so no illustrative calibration can leak into it." },
      { term: "thin_disk_2d", mono: true, text: "On an infinite flat sheet, doubling the expansion speed while quartering the origin rate leaves P(Earth reached) unchanged, so the term cancels between the two flagship regimes." },
      {
        term: "finite_disk_3d",
        mono: true,
        text: "A real Galaxy has an edge. The term then depends on assumed Galactic structure: the disk radius R_gal (15 kpc), the density profile (uniform slab or exponential disk) and the prior on the lookback window T.",
      },
    ],
    rule: "The term is labelled “verified (model term)” and its assumptions are stated wherever it is shown. Switch geometry on the Macro Desk to see it move.",
  },
  {
    id: "quarantine",
    title: "Tier-3 quarantine",
    lead:
      "Some resolutions of the paradox predict silence no matter what is observed — the Zoo hypothesis, the Dark Forest. A null result is equally expected whether or not anyone is out there, so no survey can count for or against them.",
    items: [
      { term: "ZERO EMPIRICAL SCORE", mono: true, tier: "quarantine", text: "Quarantined hypotheses never receive a likelihood ratio, a Bayes factor or an exclusion score. The engine refuses to compute one." },
      {
        term: "compliance-fragility audit",
        text: "Each one needs every civilization to behave alike for the whole timescale (a monoculture). The audit states the compliance fraction required, for how long, and how a single defector breaks it.",
      },
    ],
    rule: "They are kept on a separate shelf in muted violet-grey, physically apart from the empirical desk, so an unfalsifiable idea can never borrow the look of a tested one.",
  },
];

export interface DrawerState {
  open: boolean;
}

export type DrawerAction =
  | { type: "open" }
  | { type: "close" }
  | { type: "toggle" }
  /** A click on the backdrop outside the panel. */
  | { type: "backdrop" }
  | { type: "key"; key: string };

export const DRAWER_CLOSED: DrawerState = { open: false };

/** Open / close logic: the button toggles; the close button, the backdrop and Escape close. */
export function drawerReducer(state: DrawerState, action: DrawerAction): DrawerState {
  switch (action.type) {
    case "open":
      return state.open ? state : { open: true };
    case "toggle":
      return { open: !state.open };
    case "close":
    case "backdrop":
      return state.open ? { open: false } : state;
    case "key":
      return state.open && action.key === "Escape" ? { open: false } : state;
  }
}
