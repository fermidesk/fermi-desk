# v0.4.0 Blueprint: Fixed-Power Radio Channel (`bl692_fixed_power_recovery_audit`) and the Post-Launch Survey Roadmap

- **Status:** Design record, archived in `v0.3.3`. **Nothing in this document is implemented.** `v0.3.3` ships no `fixed_power_eirp` mode, no receipt schema v6 and no `data/hypotheses/radio_marks/`.
- **Origin:** Read-only architecture analysis of the `v0.3.2` tree (2026-12-16), against `SPEC.md`, `docs/PLANNING_LEDGER.md` (ruling `v0.2.3-R7` and the Post-Launch Methods-Lane Roadmap), `docs/V0_3_SPEC.md`, `models/radio.py`, `inference/engine.py`, `registry.py`, `schemas.py` and `data/hypotheses/`.
- **How to use it:** This is the input to the `v0.4.0` milestone brief. AGENTS.md §1 requires an active brief with exact scope and acceptance criteria before any code is written; this document is not that brief. File and line references are to the `v0.3.2` tree and will drift.
- **Provenance of the numbers:** Catalog counts in §2 were computed read-only from the locked `data/catalogs/bl_692_targets.csv` and `data/catalogs/bl_gbt_lband_background_summary.json` with the survey's own radiometer. Literature figures in §5 are quoted from the ledger's audits and were not re-checked. The Galactic HI caveat in §4.6 is general radio-astronomy knowledge, not a measurement made in this repository.

---

## 1. Locked Architectural Decisions

These four rulings are approved. They take precedence over any conflicting wording later in this document.

1. **Versioning.** The work ships as `v0.4.0a` (offline core and receipt schema `v6`) and `v0.4.0b` (live BL-692 recovery experiment and UI). `v0.3.3` is reserved for the pre-announcement hardening patch that archives this document.
2. **Infrared `0/0` invariant.** When both models assign zero probability to the observed data (`k > 0` candidates, zero false-positive rate, zero signature), the likelihood ratio is the undefined form `0/0`. The engine must surface that as an explicit model failure. It must not emit `NaN` silently from `-inf - (-inf)` in `_component` (`engine.py:498`).
3. **Gaia DR4 overlay as an interval input.** Ruling `v0.3.0-M3-R1` ("read by no likelihood") is amended in one respect only. The promoted DR4 overlay may widen a target's lower bound to `l_j = 0` when its distance revision pushes the star past a mark's horizon. It never replaces a locked catalog distance.
4. **Merged background in `v0.4.0a`.** The pinned 119,947-star background field is included in `v0.4.0a`. Every fixed-power term stays illustrative until the blinded recovery artifact lands in `v0.4.0b`.

---

## 2. Findings That Shape the Design

### 2.1 Catalog detectability by mark

The survey radiometer (`bl_enriquez_2017_692.yaml`: SEFD 10 Jy, S/N 25, 3 Hz, 300 s, 2 polarisations) gives `F_min = 1.768e-25 W m^-2`, so `EIRP_min = 5.29e12 W` at 50 pc. With an ideal radiometer (detectable iff `P >= EIRP_min`):

| Mark | Horizon | Primaries detectable (of 692) | Background stars detectable (of 119,947) |
|---|---|---|---|
| `1e13 W` | 68.8 pc | 691 | 199 (0.17%) |
| `1e15 W` | 687.6 pc | 691 | 7,782 (6.49%) |
| `1e17 W` | 6,875.9 pc | 692 | 115,000 (95.88%) |

Three consequences:

- **On the primaries the marks are almost indistinguishable, from each other and from `flat_probability`.** The primaries' median distance is 22.3 pc and the 99th percentile is 50.9 pc. Exactly one primary lies outside the `1e13 W` and `1e15 W` horizons: the star at 788.7 pc, whose `EIRP_min` is about `1.3e15 W`. It must emerge from the catalog; it is never named in `models/` (AGENTS.md law 2).
- **The background field is where the marks separate** (0.17% / 6.5% / 95.9%). This is why decision 4 puts the merge in `v0.4.0a`.
- **The step function is exact on the pinned shells.** The shell grid is 0.05 dex from `1e8 W`, so `1e13`, `1e15` and `1e17 W` each fall on a bin edge and no shell cell straddles a mark. A mark that does not sit on a bin edge of every merged summary must be handled as an interval (`l = 0` for the straddling cell).

On the primaries, the marks differ mainly through recovery near threshold: at `1e13 W` the farthest detectable primaries (about 54–55 pc) are only 0.2 dex above `EIRP_min`.

### 2.2 Canonical-hash constraints

Three things are written into every `results` block. Changing any of them changes every pinned `results_sha256`, including the two canonical digests and the ten Mission 1 cell digests.

| What | Where | Design consequence |
|---|---|---|
| `NULL_MODELS` is emitted whole in `likelihood_conventions.null_models` | `engine.py:132`, `engine.py:1461` | No new component key. The fixed-power term reuses the `radio` component. |
| Every registry parameter with a default is reported per hypothesis | `engine.py:526` | New parameters carry no default. |
| A default run scores every `data/hypotheses/*.yaml` file | `engine.py:1435`, `registry.py:160` | Marks live in a subdirectory, which the non-recursive loader ignores. |

Keys added to `results` must appear only in fixed-power runs, following the existing pattern ("keys added only when marginalising: single-T results unchanged").

---

## 3. Deliverable 1: `bl692_fixed_power_recovery_audit`

**Shape.** A third radio mode, `fixed_power_eirp`. One run takes one mark. "Side by side" means three receipts rendered together, so no code path can combine marks in one likelihood.

### 3.1 Three hypothesis-owned marks

Ruling `v0.2.3-R7` requires the literal EIRP, waveform, frequency, drift and illumination to live in `data/hypotheses/`, with the survey reduced to physical response plus validated recovery.

- **Files:** `data/hypotheses/radio_marks/beacon_1e13_w.yaml`, `beacon_1e15_w.yaml`, `beacon_1e17_w.yaml`. The seven hypothesis files stay byte-identical.
- **Schema (`RadioSignalMark`, `schemas.py`):**

  ```yaml
  id: beacon_1e15_w
  kind: radio_signal_mark
  eirp_w: 1.0e15                    # line-integrated EIRP
  rest_frequency_mhz: 1420.405752
  frequency_frame: ssb              # solar-system barycentre
  intrinsic_drift_hz_s: 0.0
  polarization: unpolarized
  illumination: continuous          # Earth illuminated for the whole observation
  applies_to: [frequent_slow_expanders, rare_fast_expanders, hard_steps_rare_intelligence, quiet_expanders]
  ```

  A derived `signal_class_sha256` covers every field except `eirp_w` and `applies_to`. `quiet_expanders` is listed so the zero-emission reference exists under every mark.
- **Registry (`data/parameters.yaml`):** one parameter, `beacon_eirp_w` (unit `W`, bounds `[1e8, 1e20]`, **no default**). The existing "unspecified and has no default" error in `ResolvedParameters.value` then enforces ownership, and flat-mode receipts gain no keys.
- **Engine:** `RunConfig.radio_mark_id`. The mark is composed into an effective hypothesis by adding a fixed constraint on `beacon_eirp_w`. A base hypothesis that constrains `beacon_eirp_w` itself is refused, as `ir_host_fraction` is refused for expansion hypotheses today.
- **Eligibility:** the mark's frequency must lie inside the survey band and its drift inside the survey's searched range; otherwise `SchemaValidationError`.
- **Detection probability:** `p_j = p_radio * eps_j(P)`, with `eps_j` from the recovery model of §3.4. `p_radio` means "fraction of settled systems hosting a beacon of this class".
- **No prior over marks.** The archive does not determine the distribution of transmitter powers. The three results are never averaged, summed or chained.

### 3.2 Distribution-free null bound

Text for `SPEC.md` §4.3. Let `d_j = P(detection at target j | H)` with `l_j <= d_j <= u_j`. Under any dependence between targets:

```
max(0, 1 - sum_j u_j)  <=  P(D_0 | H)  <=  1 - max_j l_j
```

with `l_j = p_radio * q_j^lo * eps_j^lo` and `u_j = p_radio * q_j^hi * eps_j^hi`. The interval on `q_j` is the reach-probability Monte Carlo error; the interval on `eps_j` is the recovery confidence interval; decision 3 sets `l_j = 0` for a target whose DR4 distance leaves the horizon.

- **Code:** `null_interval_bounds(l, u) -> NullInterval` in `models/radio.py`. The point-valued version already exists as `markov` / `frechet_upper` in `zero_detection_bounds` (`radio.py:180`). Those keys stay; a `null_interval` block is added in fixed-power runs only.
- **Three layers, reported together and never substituted for one another:**
  1. the distribution-free interval above;
  2. the model-conditional interval `[MC(u), MC(l)]` from the correlated Monte Carlo (`P_0` is decreasing in every `p_j`; common random numbers);
  3. the point Monte Carlo value with its standard error.
- **Pairwise:** `log10 BF in [log10(L_A / U_B), log10(U_A / L_B)]` with a `sign_determined` flag.
- **Lookback marginalisation:** bounds on `P_0` average linearly under the same node weights as `p_zero_exact_mc`. The joint marginal is increasing in every node's probability, so evaluating the chain at all-lower and all-upper values bounds the joint. Per-term conditional ratios are not monotone; only the joint interval is reported.
- **Expected outcome: often vacuous.** The lower bound is 0 whenever `sum u_j >= 1`. In a merged `1e17 W` run `sum u = 0.0021 * 115,000 * q_mean = 241.5 * q_mean`, which reaches 1 at a mean reach probability of 0.41%. A vacuous interval is a first-class result (AGENTS.md law 5): it states how much of the headline rests on the dependence model. Register that expectation before the run.

### 3.3 Term-level non-double-counting guard

The current guard is survey-level (`resolve_pointing_groups`, `registry.py:224`). Flat and fixed-power terms on the same pointings need a term-level guard.

- Every radio component carries a claim `(pointing_group_id, channel, radio_mode, radio_mark_id, catalog_sha256)`.
- `select_terms` / `_joint` raise `DoubleCountingError` when one pointing group is claimed twice in a term set.
- `compare_pair` refuses two results whose radio mode or mark differ, as it refuses a marginalised result against a fixed-T one (`engine.py:1166`).
- Receipts expose their claims. A pure `assert_disjoint_evidence(claims_a, claims_b)` is called by anything that combines receipts: EIG posterior chains, queue evidence, API summaries.
- A merge uses one mode for primaries and shells.

### 3.4 Recovery artifact interface

Macro and micro stay decoupled (AGENTS.md law 6). The engine consumes one pure object:

```python
@dataclass(frozen=True)
class RecoveryModel:  # models/radio.py
    kind: Literal["ideal_radiometer", "stratified_injection_recovery"]
    data_tier: str
    source_sha256: str | None
    signal_class_sha256: str

    def efficiency(self, eirp, eirp_min, stratum) -> tuple[lo, point, hi]: ...
```

- `ideal_radiometer`: a step at `P >= EIRP_min`. Tagged with the illustrative input `unvalidated_fixed_power_recovery` and held out of the verified headline.
- `stratified_injection_recovery`: read from a pinned artifact.

**Artifact:** `data/calibrations/bl692_fixed_power_recovery.json`, pinned by SHA-256 from the survey YAML, under 5 MB, sealed with `content_sha256`, re-derived offline by `fermi-desk validate` (the `UnwiseGateWithheldFile` pattern). Contents:

- locked catalog SHA-256 and `signal_class_sha256` per mark;
- frozen pipeline rules: channelization, drift-search range, S/N threshold, RFI masks, ON/OFF cadence veto, adjudication rule, tool versions, `code_git_sha`;
- `frozen_state_sha256` and `frozen_at_utc`, dated before any injection;
- an injection manifest derived from a `drand` round later than the freeze (reusing `intake/drand.py` and `intake/sampler.py`), including zero-injection decoy cadences so the post-adjudication false-positive rate is measured;
- strata (band region, per-pointing noise at the mark frequency, injected S/N margin, cadence completeness) with counts at each stage (injected, hit, passed veto, passed adjudication) and Clopper–Pearson 95% bounds;
- `target_stratum`, one entry per primary in catalog order, verified against the locked catalog (the CSV cannot gain a column).

**Promotion rule.** The fixed-power term is eligible for `verified_channels_only` only when the artifact's tier is `reproduced_archive`, its freeze precedes its injections, and its signal class equals the mark's.

### 3.5 Existing assumptions that fight this design

| Where | Assumption | Consequence |
|---|---|---|
| `engine.py:245` | An unconstrained parameter with no default can be set through `parameter_overrides` | Any caller could inject a power. Add a `hypothesis_owned` flag on `Parameter` that refuses overrides. |
| `engine.py:498` | `_component` subtracts two log-probabilities | `-inf - (-inf)` is `NaN` (decision 2). |
| `engine.py:989` | `_marginalize_nodes` whitelists the radio keys it carries | New blocks vanish silently in lookback-marginalised runs. |
| `engine.py:1146` | `compare_pair` is point-valued and assumes one radio mode | Needs the interval and the mode-equality refusal. |
| `engine.py:1393` | Tier logic hardcodes `distance_scaled_eirp` as the illustrative mode | The tier must derive from the recovery model. |
| `engine.py:673` | A merged background is illustrative under flat mode (ruling `v0.2.1-R2`) | Fixed power carries the `d^2 / B(theta)` attenuation, so it needs its own ruling. |
| `engine.py:392` | One survey per channel | Blocks every second radio survey (§5). |
| `radio.py:70` | One scalar `F_min` per survey | Per-pointing response has to come from the recovery artifact. |
| `radio.py:38`, `api.py:216`, `intake/schemas.py:376` | Radio mode is a closed set, repeated as `Literal`s | API, read-only host, CLI and Tier-0 missions cannot reach the new mode until each is extended. |
| `data/parameters.yaml` | `transmitter_eirp_median_w` has a registry default (`1e13 W`) | That is registry-owned, not hypothesis-owned. Do not reuse it. |
| `PLANNING_LEDGER.md` §5 | `v0.2.3-R7` is recorded in the ledger only | Ratify it into `SPEC.md` §4.3 with the bound of §3.2. |

### 3.6 Galactic HI sky-noise caveat

The mark frequency, `1420.405752 MHz`, is the rest frequency of the Galactic neutral-hydrogen line. Line emission from the Galaxy adds to the system noise in the channels around it, strongly toward low Galactic latitude and weakly toward the poles. The band-wide `sefd_jy: 10.0` in the survey YAML is therefore not the response at the mark frequency for every pointing.

Consequences for the recovery experiment:

- Inject at the mark frequency (shifted to the topocentric frame of each observation), not across the band.
- Stratify by per-pointing noise measured at that frequency.
- A beacon with zero intrinsic drift in the barycentric frame has a non-zero topocentric drift from Earth's rotation and orbit. It must lie inside the survey's searched drift range, and the pipeline's zero-drift veto must be checked against it.

Verify each of these against the survey paper and the data before the spec is frozen.

### 3.7 Acceptance tests

In `tests/test_invariants.py` and a new `tests/test_fixed_power.py`:

1. **Zero emission.** `p_radio = 0` gives a likelihood ratio of exactly 1 and the interval `[1, 1]`, for every mark, geometry and merge policy.
2. **Zero detectable emission.** A mark below every `EIRP_min` gives a likelihood ratio of exactly 1.
3. **Infrared `0/0`** (decision 2). `k > 0` with zero false-positive rate and zero signature raises an explicit, typed model failure; no `NaN` reaches a receipt. `k = 0, n = 0` still gives exactly 1.
4. **Bound ordering.** For random `l <= u`: `union_lower <= prod(1 - u) <= MC(u) <= MC(point) <= MC(l) <= frechet_upper`, within Monte Carlo error.
5. **Backward identity.** `l = u` reproduces today's `p_zero_markov_lower` and `p_zero_frechet_upper` bit for bit.
6. **Data-driven sentinel.** At `1e15 W` exactly one primary is outside the horizon, found from the catalog alone.
7. **Guard.** Flat and fixed-power claims on one pointing group raise `DoubleCountingError`; so do two marks in one joint. `compare_pair` across modes or marks raises `SchemaValidationError`.
8. **Ownership.** An override of `beacon_eirp_w` is refused.
9. **Tier gating.** `ideal_radiometer` and a `synthetic_proxy` artifact leave the term illustrative. Only a blinded, class-matched `reproduced_archive` artifact verifies it.
10. **DR4 interval** (decision 3). A target whose overlay distance leaves the horizon gets `l_j = 0`; its locked distance and `u_j` are unchanged.
11. **Hash stability.** The canonical `compare` and `ir-drilldown` digests and the ten Mission 1 cell digests are unchanged.
12. **Replay.** A fixed-power receipt replays byte-identically.

---

## 4. Release Split

**`v0.4.0a` — offline core.** No network.

- The milestone brief and the `SPEC.md` rulings (§4.2 marks; §4.3 mode, bound, guard; `v0.2.3-R7` ratified; the two amendments of decisions 2 and 3).
- `data/parameters.yaml`, the three mark files, `schemas.py` (`RadioSignalMark`, recovery file schema, `Parameter.hypothesis_owned`), `registry.py` (mark loader, recovery loader with offline re-derivation, eligibility checks).
- `models/radio.py` (`fixed_power_eirp`, `RecoveryModel`, `NullInterval`), `inference/engine.py` (mark composition, `null_interval`, term claims, interval comparison, marginalisation, tier logic).
- The merged background under fixed power (decision 4), kept illustrative.
- CLI `--radio-mode fixed_power_eirp --radio-mark <id|all>`; receipt schema `v6`.
- A `synthetic_proxy` recovery fixture under `tests/` that exercises the stratified path.
- The verified headline of every existing run is unchanged.

**`v0.4.0b` — live data and UI.**

- `scripts/run_bl692_recovery_audit.py` (`--dry-run`, `--fetch`, `--promote-from`).
- `data/missions/bl692_fixed_power_recovery_audit/spec.json`, which needs a third protocol block in `Phase0MissionSpec`: a cadence-recovery experiment fits neither the image-centroid nor the fixed-catalog block.
- The pinned artifact, the survey-YAML pin, and the tier flip.
- API (`radio_mode`, `radio_mark`), prewarm and heavy-request guard on the read-only host (three Monte Carlo evaluations per run).
- The three-mark Radio panel, under `DESIGN.md`.

---

## 5. Deliverable 2: Post-`v0.4.0` Survey Roadmap

Availability and literature figures are taken from the ledger's 2026-11-28 audits and carry no `data_tier` until an ingest re-derives them.

### 5.1 Ranking by scientific leverage per unit of engineering

| Rank | Candidate | Leverage | Complexity | Verdict |
|---|---|---|---|---|
| 1 | Gaia DR4 follow-ups | High. Fixed power makes distance matter: one legacy-distance primary moves from 18.0 to 337.0 pc and leaves the `1e13 W` horizon. | Low. The overlay exists. | Decision 3 first; later re-fetch the background shells on DR4 and resolve the 57 ambiguous and 17 unmatched identities. |
| 2 | Adversary integrity bundle (ledger #4, includes COSMIC Table 3) | Medium. Gates the COSMIC ingest. | Low. A claim file and a regression test each. | Do early. |
| 3 | Parkes UWL ingest (ledger #2) | Medium. 27 targets. | Medium. The first second radio survey. | The pathfinder that forces the shared abstraction of §5.2. |
| 4 | MeerKAT BLUSE / VLA COSMIC | High. Very large N, commensal beams. | High, and blocked on a public per-beam sensitivity ledger. | After Parkes. |
| 5 | VLASS wideband continuum | Medium. | High. Needs a wideband `W/Hz` mark class and forward model; the deposit manifest is unverified. | Watchlist. The mark design extends to it naturally. |
| 6 | Mid-IR Hot DOG contamination priors | Low for promotion. | Medium. | `v0.2.3-R7` already rules external counts non-identifiable without the joint selection kernel. Useful only inside the selection-matched full-scene experiment. |
| 7 | Optical laser SETI | Unknown. | Highest. A new channel changes `CHANNELS` and `NULL_MODELS`, hence every hash. | Defer. |

Ledger items #3 (`decam_l5_markwardt_2020_selection_function`) and #5 (`price_ma_scan_lineage_reconciliation`) are unaffected by this ranking.

### 5.2 Shared abstraction: the per-beam sensitivity ledger

Three pieces unlock Parkes, BLUSE and COSMIC together.

1. **A sensitivity ledger.** One row per beam: centre, beam model (Gaussian FWHM at the band, or tabulated), band, `F_min` (or SEFD, integration, channel width, S/N, polarisations), epoch, and a recovery-artifact reference. Each survey supplies rows in place of one scalar `Radiometer`.
2. **Star identity across pointing groups.** Extend the Gaia-id union (`union_targets_by_pointing`) beyond one pointing group.
3. **One latent beacon per star under a mark:**

   ```
   p_i = p_radio * [1 - prod_s (1 - eps_{i,s})]
   ```

   Two surveys that observed the same star share the same latent emitter. Multiplying their per-survey terms gives `(1 - p eps_1)(1 - p eps_2)`, which is never larger than the true `1 - p (eps_1 + eps_2 - eps_1 eps_2)`, so it overstates the force of the null. `pointing_group_id` alone is too coarse a guard for multi-survey radio.

The correlated Monte Carlo (`zero_detection_probability`) already takes per-target probabilities, so the engine change is mostly lifting the one-survey-per-channel rule (`engine.py:392`).

### 5.3 Recommended first-PR missions

The Tier-0 compute-grid schema is fitted to Mission 1 (`intake/schemas.py:367`: `finite_disk_3d`, `flat_probability`, three cell axes, one statistic). Every new mission needs a maintainer Methods-Lane change to register it; the question is how large.

1. **`finite_disk_prior_interaction_corners` — Tier-0, $0, offline.** Mission 1 varies the lookback prior at 15 kpc only. This runs the corners: `R_gal` of 12 and 20 kpc, both profiles, both alternate priors, under the same decision rule. It fits `ComputeGridSpec` with no schema change.
2. **`fixed_power_mark_replay` — Tier-0, $0, after `v0.4.0a`.** Independent replay of the three marks across geometries and merge policies. The near-degeneracy on the primaries (§2.1) is the registered expectation. Needs a second compute-grid shape.
3. **`wise_high_latitude_baseline_replication` — Tier-1.** Fresh witnessed cones at `|b| > 30 deg` under Mission 2's protocol block, replicating the `41/1,248` baseline Mission 2 is judged against. Waits on the open ARI transport follow-up.

**First Methods PR:** the MWA negative-distance fixture of the adversary bundle. One claim file and one regression test against the existing positive-distance check in `load_targets` (`registry.py:707`).

---

## 6. Open Items for the `v0.4.0` Brief

- A ruling on whether a fixed-power merged background is verified-eligible once recovery covers off-axis attenuation, or needs its own off-axis strata.
- The survey's searched drift range and its treatment of the HI-line channels, pinned from the paper (§3.6).
- Whether `--radio-mark all` returns three receipts or one envelope of three; either way no combined headline.
- The read-only host's budget for three Monte Carlo evaluations per fixed-power request.
