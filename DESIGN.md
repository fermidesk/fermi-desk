# UI Legibility, Visualization & Experience Bible (`DESIGN.md`)

Living design contract for `web/` (the Fermi Paradox Empirical Constraint Desk frontend). Read alongside `AGENTS.md`, `SPEC.md`, and `docs/PLANNING_LEDGER.md` before modifying any frontend view, copy, or visual component.

---

## 1. Design North Star & Non-Negotiable Visual Laws

`fermi-desk` is a **scientific instrument and live observatory**, not a marketing landing page or a Drake Equation toy. It should feel immediately legible to a curious newcomer while remaining unimpeachable to a working astronomer.

1. **Instrument Aesthetic:** High-contrast dark/slate observatory palette, crisp borders, and monospace `tabular-nums` on every probability, `log10 BF`, coordinate, distance, and SHA-256 hash.
2. **Strict Data-Tier Color Separation (Never Blend):**
   - `published_catalog` → **Emerald**
   - `reproduced_archive` → **Cyan**
   - `illustrative_calibration` → **Amber**
   - `quarantined` (Tier 3) → **Muted Slate / Violet-Gray** with explicit `ZERO EMPIRICAL SCORE` tag
   - Active warnings (`LOCAL APPROX VIOLATED`, `ILLUSTRATIVE CHANNELS INCLUDED`) → **High-Contrast Red/Amber**
   - V2 cells use a slate-to-violet lightness scale for probability and positive shifts, with rose for negative shifts. White labels maintain at least 4.5:1 contrast. Source badges identify the tier. The finite-disk validity badge is neutral slate.
3. **100% Offline & Lightweight Native Visuals:**
   - All charts, schematics, and micro-illustrations use **native SVG/HTML/CSS** (zero external CDN fonts/images, zero heavy charting bundles, zero outbound network requests).
   - Never use `dangerouslySetInnerHTML`.
4. **Progressive Disclosure Over Walls of Text:**
   - Keep `Overview` tight as Mission Control.
   - Explain controls *at the point of interaction* rather than forcing users to hunt through a separate glossary page.
   - The layout rules of the shipped progressive-disclosure pass are in Section 1.1.

### 1.1 Progressive-Disclosure Layout (Shipped — `v0.3.1` pre-launch pass)
A first-time visitor sees the physical question, the live verdict and the visuals first; every hash, diagnostic table and CLI recipe stays one click away.

- **Slim header:** brand + `ObservatoryGlyph` (`E3`), the live validation pill, the `read-only` pill when the host is read-only, a `Provenance ▾` popover, and the `How to Read This Desk` drawer button. The popover holds the `git`, `catalog`, `WISE σ_sys` and `Gaia DR4` digests, `rng_seed` and the receipt version; it closes on its button, on an outside click and on `Escape` (focus returns to the button). A tree that is not a clean commit is flagged *on the closed button*, never only inside the popover.
- **Grouped navigation:** three labelled clusters (`Mission Control` · `Analysis & Data` · `Audit & Open Work`) with subtle dividers; it scrolls horizontally on narrow screens.
- **Overview:** hero thesis and calls to action beside a live Flagship Verdict Spotlight (the reported headline `log10 BF`, its Jeffreys reading, policy pill, tier badge and a compact `V4` gauge); then four telemetry cards, one metric and one takeaway each; the detailed sub-lines fold behind `Inspect substrate & audit details`.
- **Macro Desk:** primary controls (`geometry`, `radio_mode`, `include_illustrative`) are always visible; secondary controls (`disk_profile`, lookback `T`, `pointing_merge_policy`, Earth conditioning, channels, seed) sit in a collapsed `Advanced & Sensitivity Controls` drawer whose summary shows one pill per active override and an amber pill for any amber caption inside it. The verdict + `V4` and `V5` share a two-column stage from `1200px` (stacked below that, so SVG labels stay legible); the term and hypothesis tables fold below it.
- **Radio / Infrared:** a three-metric summary strip, then three section tabs (WAI-ARIA tabs, roving tabindex, `←` `→` `Home` `End`). Each tab row is a control under Section 2 (label, `?`, live caption).
- **Queue / Contributions:** status marks stay up front (lane, `Checked`, witness badge, claim issue); spec digests, typed CLI steps and record digests fold behind `Show CLI steps & digests`. The Queue opens with a summary strip that spotlights Pilot Mission 1 (`$0` offline) and Pilot Mission 3 (Gaia DR4 audit).

Fold rules:
1. **A fold never hides a problem.** A failure or warning state (counts that do not close, a dirty tree, an unserved seed, an active merge-policy guard) is repeated in the fold's summary or pill.
2. **Folded content stays in the document** (native `<details>`): it is searchable, keyboard-operable and present in static markup. Only very long tables (the full 692-target table) render on first open.
3. **Folding changes nothing but visibility.** No fold, tab or popover re-runs the engine, rounds a number or changes a tier colour.
4. **Motion is opt-out-safe.** Tab and fold transitions and the `V4` / `V5` geometry transitions run only under `prefers-reduced-motion: no-preference`.

---

## 2. Control & Toggle Legibility Standard

Every interactive control added to `Macro Desk`, `Radio`, `Infrared`, `Action Queue`, or `Contributions & Provenance` MUST ship with:

1. **Plain-English Label:** Avoid raw snake_case enum strings as the sole visible label (keep the exact API/CLI enum visible in subtle monospace beneath or inside the tooltip for reproducibility).
2. **1-Line Dynamic Caption:** A concise sentence directly under the control group that updates immediately when the active option changes, stating *what physically changes* and *whether it affects the verified headline*.
3. **Inline `?` Popover:** A compact trigger explaining the physical trade-off, key citation/invariant, and CLI flag equivalent (`--geometry`, `--radio-mode`, `--pointing-merge-policy`, etc.).

Section tabs count as controls and carry all three. A pure disclosure (a `<details>` fold or the `Provenance ▾` popover) changes only visibility, so it needs a plain-English summary instead of a `?`; the content it reveals carries its own explanation and CLI.

### Global "How to Read This Desk" Reference Drawer (Shipped — `v0.2.3b`)
A single slide-over drawer accessible from the persistent header covering four recurring concepts in plain English:
- **Bayes Factors (`log10 BF`) & Jeffreys' Scale:** Why `|log10 BF| < 0.5` means verified data cannot separate the two regimes (and why null verdicts are first-class results).
- **Data Tiers:** Exact meaning of emerald (`published_catalog`), cyan (`reproduced_archive`), and amber (`illustrative_calibration`) badges.
- **Earth-Unreached Conditioning:** Why conditioning on Earth still being untouched changes how many settled neighbors you expect nearby.
- **Tier-3 Monoculture Quarantine:** Why unfalsifiable sociological hypotheses (*Zoo*, *Dark Forest*) carry zero empirical score and require a compliance-fragility audit.

---

## 3. Visualization Registry & Build Roadmap

Visualizations replace dense numeric tables with immediate physical intuition using data the backend already returns.

| ID | View | Visual | Status | Target Sprint |
|---|---|---|---|---|
| `V1` | Radio Drill-Down | 692-Target Distance vs. `EIRP_min` Log-Log Scatter (with HIP 1692 highlight) | **Shipped** (`v0.1.0`) | Done |
| `V2` | Infrared Drill-Down | Angular Separation × Background Flux Blend-Recovery Heatmap Matrix | **Shipped** (`v0.1.0` / `v0.1.2`) | Done |
| `V3` | Macro Desk | Inline `?` Popovers + 1-Line Dynamic Captions for all controls (`geometry`, `radio_mode`, `disk_profile`, `T` marginalization, `pointing_merge_policy`, `earth_unreached`) | **Shipped (`v0.2.3b`)** | Done; maintain every sprint |
| `V4` | Macro Desk | Diverging `log10 BF` Channel Bar on Jeffreys Scale (`±0.5`, `±1`, `±2`), visually separating verified vs. illustrative channels | **Shipped (`v0.2.3b`)** | Done |
| `V5` | Macro Desk | Reactive Galactic Disk & Bubble Schematic (top-down + edge-on SVG showing Earth at `8 kpc`, Frequent/Slow vs. Rare/Fast fronts, and the `T_valid = 52.2 kyr` cliff) | **Shipped (`v0.2.3b`)** | Done |
| `V6` | Macro Desk / Queue | Lookback-Time (`T`) Sweep Curve with `T_valid = 52.2 kyr` vertical cutoff | **Shipped (`v0.2.3b`)** | Done |
| `V7` | Radio Drill-Down | GBT `8.4'` Off-Axis Beam Roll-Off $B(\theta)$ + $d^2$ Attenuation Visual (explaining why the realized `119,947` Gaia DR3 background stars add only `0.00235` bits in the physical mode vs. `0.651` bits flat, beside the `0.0145` / `0.827` synthetic-proxy predictions; EIG bars amber, `illustrative_calibration` inputs in both modes) | **Shipped (`v0.2.3b`)** | Done |
| `V8` | Infrared Drill-Down | 1D PSF Cross-Section (`1"` galaxy inside `13.69"` Atlas PSF vs. `unWISE`) + 15-Point Contamination Flip Strip (Suazo vs. Zackrisson crossing `LR = 1.0`) | **Shipped (`v0.2.3b`)** | Done |
| `V9` | Action Queue | BOED Priority Scatter (`Expected EIG Bits` vs. `Effort Hours` with diagonal `bits/hr` contours) | **Shipped (`v0.2.3b`)** | Done |
| `V10` | Contributions & Provenance | Chronological ledger from `GET /api/board`: board provenance header (`as_of_commit`, `generated_at_utc`, active records, missions closed by the ledger), one card per record with four separate status chips, launch empty state (5-pillar attribution contract + jump to Pilot Mission 1), `503` state naming `fermi-desk queue rebuild`, and the Adversary Hall of Findings | **Shipped (`v0.3.0d`)** | Done |
| `V11` | Action Queue | Typed job-contract strip on every Tier-1 / Tier-0 job: lane badge, copyable `spec_sha256`, evidence chip, Witnessed Assignment badge (`assignment_sha256` + `drand` round), copyable commands built from typed `cli_steps`, claim-issue link, Pilot Mission 1 `$0 Offline Onboarding` pill + "Contribute with Your Agent" call-out, and `as_of_commit` in the provenance strip | **Shipped (`v0.3.0d`)** | Done |
| `V12` | Radio Drill-Down / Action Queue / Contributions | Gaia DR4 Astrometric Audit section from `GET /api/radio/gaia-dr4`: outcome-neutral verdict banner (`qualified_null`), dual-mirror parity chip (`aip_gaia_tap` + `esa_gaia_tap`, 0 diffs), five key counts, the legacy-baseline major EIRP shifts table (amber only for the mandatory high-RUWE binary caveat) and a sentinel & catalog diagnostics table; every Gaia id rendered from its string; the same evidence on the completed queue job and as a "completed by a pinned artifact" card beside (never inside) the ledger | **Shipped (`v0.3.0e`)** | Done |

### Interactive Chart Readouts (Shipped — `v0.3.1` pre-launch pass)
`V4`–`V9` expose exact values on hover *and* keyboard focus (`Tab`): every inspectable mark carries `tabindex="0"`, an `aria-label` with its value, and an invisible hit area so a zero-length bar can still be inspected. A readout line under the figure (`data-readout`, `aria-live="polite"`) shows the active mark. `V7` (beam `B(θ)`) and `V8` (PSF cross-section) add a crosshair steered with `←` `→` (`Shift` for larger steps) that recomputes the value from the same formula that draws the curve. Readout text is built from the same receipt values the SVG draws; existing SVG text and `<title>` elements are kept. A compact `V4` gauge (`data-viz="V4-gauge"`) shows only the reported headline on the Overview, emerald when verified and amber when illustrative channels are included.

### Contributions & Provenance and the Typed Queue Contract (Shipped — `v0.3.0d`)
Rules for `web/src/views/ContributionsView.tsx`, `web/src/components/contract.tsx`, and the contract strip in `QueueView.tsx`:
- **Chronological only.** Ledger records are listed oldest first, exactly in board order. No rank, ordinal, points, score, per-person total, or leaderboard, and no control that sorts by anything but time. The one filter (`ledger_filter`) hides rows and never reorders them; its `?` popover explains the four orthogonal `v0.3.0-P1` status fields.
- **Four fields, four chips.** `execution_status`, `scientific_outcome`, `evidence_status`, and `supersession` (the derived, effective state) are always shown as four separate chips (`Run`, `Outcome`, `Checked`, `Standing`), never merged into one verdict. Chip tone is outcome-neutral: a qualified null and a qualified failed screen look the same.
- **Tier colors stay tier colors.** Lane badges, the witness badge, CRediT badges, the `$0` pill, and status chips are neutral slate. Emerald, cyan, and dashed amber appear in these views only on a real `data_tier` badge; solid amber or red marks an attention or problem state only.
- **Human author first.** The operator's GitHub login is labeled as the accountable author. Harness / model telemetry is labeled opt-in and self-reported. CRediT roles are labeled as derived from the record's role and tier. An ORCID is linked only when the board supplies a well-formed iD (check character verified).
- **Commands come from typed fields.** Every copyable `fermi-desk` command is built by `formatCliInvocation` (`web/src/lib/cliInvocation.ts`) from `executable` + `verb` + `args` + `inputs`; an invocation that does not validate is shown as "not rendered", never as text to paste. The desk never executes a rendered command.
- **No number from memory.** Hall of Findings figures are computed from `GET /api/adversary` and `GET /api/infrared/drilldown`; a missing payload shows a dash.
- **Links out are opt-in.** GitHub issue and ORCID links are plain anchors (`rel="noopener noreferrer"`), restricted to `github.com/fermidesk/fermi-desk` and `orcid.org`; the page makes no outbound request unless one is clicked.

---

## 4. Easter Egg Policy & Registry

Playful details are welcome so curious visitors and BYOA contributors enjoy exploring the desk, subject to four strict guardrails:

1. **Zero Scientific Interference:** Easter eggs must never alter model outputs, API payloads, SHA-256 receipts, or `data_tier` badges.
2. **Opt-In / Discovered Only:** Never block first-load reading or cover tables/controls unprompted.
3. **Accessible & Motion-Safe:** Honor `@media (prefers-reduced-motion: reduce)` and allow instant dismissal via click or `Escape`.
4. **Offline Native Assets Only:** Tiny inline SVG + CSS + console text only; zero third-party images or network calls.

### Easter Egg Registry
- **`E1` — "I'm Not Here" Zoo Alien — Shipped (`v0.2.3b`):** Triple-clicking the Tier-3 `QUARANTINED — ZERO EMPIRICAL SCORE` badge (or typing `zoo` outside text inputs) peeks a tiny monochrome SVG alien over the Zoo Hypothesis card saying *"I'm not here. (Compliance: 100.0%. Please do not notify the Adversary.)"*; clicking it retreats with `log10 BF = 0.000000 (still quarantined)`.
- **`E2` — DevTools 1.42 GHz Console Dish — Shipped (`v0.2.3b`):** One-time boot greeting in the browser console with an ASCII radio dish pointing developers and agent builders to `AGENTS.md` and `GET /api/queue`.
- **`E3` — Los Alamos 1950 Pulse — Shipped (`v0.2.3b`):** Double-clicking the header observatory glyph runs a single subtle radar sweep and displays *"Where is everybody? — Los Alamos, 1950 (still 0 detections)."*
- **`E4` — HIP 1692 Neighborhood Wink — Shipped (`v0.2.3b`):** Clicking the `1,176×` badge reveals a subtle footnote: *"23 pc and 789 pc are slightly different neighborhoods."*

---

## 5. UI Change Verification Checklist

Every PR touching `web/` must verify:
- [ ] `npm run typecheck`, `npm test`, and `npm run build` succeed cleanly.
- [ ] Zero console errors, zero failed requests, and zero outbound external requests in headless verification.
- [ ] Every new toggle has a plain-English label, dynamic 1-line caption, and `?` explanation.
- [ ] All `data_tier` colors match Section 1 and illustrative data never visually merges into verified bounds.
- [ ] Any Easter egg passes `prefers-reduced-motion`, leaves receipts/numbers untouched, and is dismissible.
- [ ] Every fold, tab and popover follows the Section 1.1 fold rules: no hidden warning, content kept in the document, visibility only, motion-safe.
- [ ] Charts with readouts stay keyboard-operable and their readout text matches the drawn values.