# Master Specification: Empirical Constraint & Experimental Design Desk for the Fermi Paradox

## 1. Mission & Core Thesis
This repository is a **versioned, executable empirical constraint engine and Bayesian Optimal Experimental Design (BOED) desk** for the Fermi paradox.

It is **not**:
- An educational explainer or static Drake Equation calculator.
- A formal Lean theorem-proving bench.
- A single-instrument photometry calibration package.

It **is** a living research substrate where:
1. Galactic-scale Fermi resolutions are expressed as parameterized, executable probability models over a canonical physical Parameter Registry.
2. Real observational surveys (radio, mid-IR, Solar System) enter through calibrated, non-double-counted forward models rather than ad-hoc prose claims.
3. An Adversary engine continuously tests assumptions, catalog errors, geometric approximations, and cross-paper contradictions.
4. An Action Queue ranks the highest-leverage next compute sweeps and archival data queries by cost- and time-adjusted Expected Information Gain (EIG).

---

## 2. Core Architectural Invariants

Every milestone and pull request must preserve six non-negotiable invariants:

1. **Bipartite Factor Graph (No Free-Form Hypothesis DAGs):**
   Hypotheses never link to each other with informal prose edges. All hypotheses and surveys anchor to a single canonical `data/parameters.yaml` registry with explicit physical units (`astropy.units`) and log-scale priors.
2. **Three-Tier Empirical Stratification:**
   - **Tier 1 (Quantitatively Predictive):** Predicts concrete physical observables (radio transmitters, waste heat, probes, expansion fronts). Scored by posterior parameter volume and likelihood ratios.
   - **Tier 2 (Rate / Boundary Constrained):** Constrains evolutionary or astrophysical rates via exoplanet demographics or Earth history.
   - **Tier 3 (Unfalsifiable / Monoculture Quarantine):** Sociological or metaphysical resolutions (Zoo Hypothesis, Dark Forest, Simulation). Explicitly quarantined from empirical exclusion races and required to declare a `monoculture_audit` (explaining why zero defectors occur over Gyr timescales).
3. **Zero-Emission Invariance:**
   Setting a channel's detectable emission/signature probability to `0.0` MUST force that survey's likelihood ratio to `1.0` across all expansion speeds and origin rates. Any violation indicates a leaked prior or bug in inference.
4. **Strict Non-Double-Counting:**
   Every survey record declares a `pointing_group_id` and `evidence_channel`. Macro combined runs and single-channel drill-downs must never silently condition twice on the same pointings or stars.
5. **Explicit Spatial Geometry (2D vs. 3D):**
   Galactic expansion models must explicitly parameterize disk geometry (`geometry_mode: "thin_disk_2d" | "thick_disk_3d" | "finite_disk_3d"`, scale height `h_z`). Scaling symmetries that only hold in 2D (e.g., doubling speed while quartering origin rate) must be tested against 3D thick-disk volumes where bubble radii are smaller than `h_z`. `finite_disk_3d` (v0.2.0) additionally requires an explicit `disk_profile: "uniform" | "exponential"` and must converge to `thick_disk_3d` (uniform profile) while `v_exp * T << R_gal - R_sun`.
6. **Strict Data Provenance Tagging:**
   Every numeric table and calibration curve must carry a `data_tier` tag:
   - `published_catalog` (verbatim published catalog/paper data with citation + hash)
   - `reproduced_archive` (fetched from IRSA/Gaia/BL with query receipt + timestamp)
   - `illustrative_calibration` (synthetic sensitivity bracket used while empirical measurement is open)
   Illustrative calibrations must never be rendered as verified observational bounds.

---

## 3. Repository Layout

```text
.
├── AGENTS.md                       # Universal rules for coding & research models
├── SPEC.md                         # This master specification
├── pyproject.toml                  # Managed via uv; pinned scientific stack
├── Dockerfile, compose.yaml        # Read-only public-host image: validate + queue rebuild at build (v0.2.3; rebuild since v0.3.0c)
├── docker/intake-validator.Dockerfile  # Stage-6 no-egress Data-Lane validator image (v0.3.0c)
├── CITATION.cff                    # Citation metadata (CFF 1.2.0; Zenodo Concept DOI 10.5281/zenodo.25074921, pinned in v0.3.3)
├── skills/contribute/SKILL.md      # Agent Skill: the Data-Lane contribution procedure (v0.3.0c)
├── ledger/                         # Append-only ledger: one immutable <record_id>.json per attempt (v0.3.0c)
├── docs/
│   ├── MILESTONE_1.md              # Active milestone brief
│   ├── MILESTONE_2.md              # WISE drill-down, Adversary runner, BOED queue (final)
│   ├── MILESTONE_2_5.md            # Audit closeout & live WISE control experiment
│   └── MILESTONE_3.md              # Public interactive desk UI
├── data/
│   ├── parameters.yaml             # Canonical physical Parameter Registry
│   ├── hypotheses/                 # Tier 1, Tier 2, Tier 3 hypothesis definitions
│   ├── surveys/                    # Calibrated survey metadata & sensitivity specs
│   ├── catalogs/                   # Small verified target lists (e.g., BL 692 targets) + checksums
│   ├── calibrations/               # reproduced_archive calibrations (e.g., WISE sigma_sys controls) + checksums
│   ├── adversary_claims/           # Reproducible audits (HIP 1692, Hephaistos D/E, Isaacson 2017 Dec sign flip + pinned pointing overlay)
│   └── missions/                   # v0.3 mission registry: <job_id>/spec.json (+ assignment.json), Section 4.6
├── src/fermi_desk/
│   ├── __init__.py
│   ├── schemas.py                  # Pydantic v2 models + Astropy unit validators
│   ├── registry.py                 # Factor Graph loader & double-counting validator
│   ├── models/
│   │   ├── expansion.py            # 2D thin-disk, 3D thick-disk & finite-Galaxy (R_gal) spatial correlation kernel
│   │   ├── radio.py                # Breakthrough Listen 692-star forward model (flat & per-target EIRP), off-axis beam & background shells
│   │   ├── infrared.py             # Mid-IR waste-heat & calibration-reversal forward model
│   │   ├── hephaistos.py           # WISE centroid vs. image-level blend-recovery grid (M2)
│   │   ├── hephaistos_fits.py      # Gate #2: frozen screens on real AllWISE W3 Atlas cutouts (v0.1.2, locked)
│   │   ├── unwise_fits.py          # unsmoothed unWISE W3: GLS + conformal screens on a fresh split (v0.2.2)
│   │   ├── wise_large_n.py         # large-N W3 centroid false alarms at the frozen Gate #1 floor (v0.2.3)
│   │   └── solar_system.py         # Local Solar System / ISO null-bound forward model
│   ├── inference/
│   │   ├── engine.py               # Joint likelihood engine + separate Earth-unreached conditioning
│   │   ├── background_field.py     # Promoted background-field report: shells, attenuation, realized EIG (v0.2.1b)
│   │   └── eig.py                  # Expected Information Gain (bits) & cost/time utility scorer
│   ├── adversary/
│   │   └── checks.py               # Automated physical, catalog, and contradiction audits
│   ├── queue/
│   │   └── store.py                # SQLite job queue, run receipts, and deterministic replay
│   ├── intake/                     # v0.3 BYOA intake: gate, validator, witness, missions, ledger, submit (Section 4.6)
│   ├── cli.py                      # Reproducible CLI entrypoints
│   └── api.py                      # FastAPI offline read / replay layer (Milestone 3; `fermi-desk serve`)
├── web/                            # React + Vite interactive public desk (Milestone 3)
└── tests/
    ├── test_schemas.py
    ├── test_invariants.py          # Zero-emission, boundary limits, 2D vs 3D symmetry, double-counting
    ├── test_models.py              # Model regression & deterministic replay tests
    └── test_adversary.py           # HIP 1692 EIRP shift & IR calibration reversal tests
```

---

## 4. Core Data Contracts

### 4.1 Parameter Registry (`data/parameters.yaml`)
**Unit rules (planning ruling, Milestone 2).** Every `unit` string must parse with
`astropy.units.Unit(...)`, with one canonical alias: `"dimensionless"` maps to
`astropy.units.dimensionless_unscaled` (astropy itself does not parse that word).
No other aliases are permitted.

**Prior-floor rule (planning ruling, Milestone 2).** A `log_uniform` prior whose
lower bound is `0.0` is undefined on its own and MUST declare an explicit positive
`log_floor` (strictly below the upper bound). Grids and marginalisations use
`max(lower_bound, log_floor)` as the effective lower edge.

**Geometry scope (v0.2.0).** A parameter may declare `geometry_modes: [...]`. It is then
part of the model only under those geometries and is omitted from the per-hypothesis
`parameters` block of every other run. The finite-disk structure parameters
(`galactic_disk_radius_kpc` = 15 kpc, `solar_galactocentric_radius_kpc` = 8.178 kpc,
`galactic_radial_scale_length_kpc` = 2.6 kpc) are scoped to `finite_disk_3d`, so
`thin_disk_2d` / `thick_disk_3d` receipts and their canonical `results_sha256` are
unchanged. `disk_scale_height_pc` and `solar_height_pc` are reused, unscoped.

**Finite-disk density normalisation (v0.2.0).** In Galactocentric cylindrical `(R, Z)`,
with the Sun at `(R_E, Z_E) = (sqrt(R_0^2 - z_sun^2), z_sun)`:

- `uniform`: `rho = Gamma_2d / (2 h_z)` for `R <= R_gal`, `|Z| <= h_z`.
- `exponential`: `rho = Gamma_2d * exp(-(R - R_E)/R_d) * exp(-|Z|/h_z) / (2 h_z (1 - exp(-z_max/h_z)))`
  for `R <= R_gal`, `|Z| <= z_max = 5 h_z`.

Both give a column-integrated origin rate of exactly `Gamma_2d` at the Sun's radius.

**Marginalisation prior (v0.2.0).** A `log_uniform` parameter may declare
`marginalization_prior_bounds`; the prior-floor rule applies to it unchanged
(`lookback_window_gyr`: `[5.0e-5, 1.0e-2]` Gyr, i.e. 50 kyr - 10 Myr).

```yaml
parameters:
  - id: origin_rate_per_kpc2_gyr
    symbol: "Gamma_2d"
    unit: "1 / (kpc2 * Gyr)"
    prior_type: log_uniform
    bounds: [1.0e-4, 1.0e3]
    description: "Civilization origin rate per unit Galactic disk area per Gyr."

  - id: expansion_speed_c
    symbol: "v_exp"
    unit: "dimensionless"          # fraction of speed of light c
    prior_type: log_uniform
    bounds: [1.0e-5, 0.5]
    description: "Mean isotropic settlement front velocity as a fraction of c."

  - id: disk_scale_height_pc
    symbol: "h_z"
    unit: "pc"
    prior_type: fixed_or_bounded
    default: 300.0
    bounds: [100.0, 1000.0]
    description: "Galactic stellar thin-disk vertical scale height."

  - id: radio_detect_prob
    symbol: "p_radio"
    unit: "dimensionless"
    prior_type: log_uniform
    bounds: [0.0, 1.0]
    log_floor: 1.0e-8                 # required: log-uniform with zero lower bound
    description: "Probability a settled system emits a detectable narrowband radio signature during observation."

  - id: ir_covering_fraction
    symbol: "gamma_ir"
    unit: "dimensionless"
    prior_type: log_uniform
    bounds: [0.0, 1.0]
    log_floor: 1.0e-8
    description: "Fraction of host stellar bolometric luminosity reprocessed into mid-IR waste heat."

  - id: ir_conspicuous_fraction
    symbol: "f_ir_loud"
    unit: "dimensionless"
    prior_type: log_uniform
    bounds: [0.0, 1.0]
    log_floor: 1.0e-8
    description: "Fraction of settled systems maintaining a detectable mid-IR waste-heat signature."
```

### 4.2 Hypothesis Schema (`data/hypotheses/*.yaml`)
```yaml
id: frequent_slow_expanders
name: "Frequent Origins, Slower Expansion Fronts"
tier: 1                             # 1 = Predictive, 2 = Rate-Constrained, 3 = Quarantined
summary: "Civilizations arise relatively frequently but expand slowly across the Galactic disk."
parameter_constraints:
  origin_rate_per_kpc2_gyr: { mode: fixed, value: 4.0 }
  expansion_speed_c: { mode: fixed, value: 0.005 }
  radio_detect_prob: { mode: fixed, value: 0.0021 }
  ir_conspicuous_fraction: { mode: range, min: 0.01, max: 0.5 }
channels_activated: ["radio", "infrared", "solar_system"]
falsification_condition: "Joint multi-channel null detections + spatial clustering bounds push likelihood ratio below 1e-3."
citations:
  - "Enriquez et al. 2017 (arXiv:1709.03491)"
  - "Hanson et al. 2021 (arXiv:2102.01522)"
```

**Infrared macro-to-micro coupling (planning ruling, Milestone 2).** `models/infrared.py`
never imports expansion physics. When a hypothesis with expansion parameters
activates `infrared`, `inference/engine.py` derives the per-star signature fraction
`f_ir_host = P(star reached) * f_ir_loud`, where `P(star reached)` is evaluated over
the IR survey footprint under the run's Earth-unreached setting, and passes it to
`models/infrared.py`. Such hypotheses must not also declare `ir_host_fraction`;
hypotheses without expansion parameters declare `ir_host_fraction` explicitly.
`f_ir_loud = 0` therefore always yields an IR likelihood ratio of exactly 1.0.

For `tier: 3` hypotheses (e.g., `zoo_hypothesis.yaml`, `dark_forest.yaml`), the schema MUST require:
```yaml
tier: 3
quarantine_reason: "Predicts intentional concealment indistinguishable from non-existence under current photon channels."
monoculture_audit:
  required_compliance_fraction: 1.0
  timescale_gyr: 1.0
  defector_vulnerability: "A single non-compliant subgroup or breakaway probe breaks observational silence."
```

**Hypothesis-owned radio signal marks (`v0.4.0a`, ratified in `v0.4.0b-prep`, ruling `v0.2.3-R7`).**
In `fixed_power_eirp` mode, the literal transmitter EIRP (`beacon_eirp_w`, unit `W`, registry
`hypothesis_owned: true` with no registry default and override refusal), rest frequency,
frame, intrinsic drift rate, polarization, illumination, and `null_interval_bounds` live in
standalone `kind: radio_signal_mark` files under `data/hypotheses/` (`beacon_1e13_w.yaml`,
`beacon_1e15_w.yaml`, `beacon_1e17_w.yaml`) rather than in survey YAMLs or `NULL_MODELS`.
Each mark derives a canonical `signal_class_sha256` over its waveform/frequency/drift/polarization/illumination
fields (excluding `beacon_eirp_w` and `applies_to`). Marks are evaluated independently side by
side and are never averaged, summed, or chained into a combined headline across powers.

### 4.3 Survey Forward-Model Contract (`data/surveys/*.yaml`)
```yaml
id: bl_enriquez_2017_692
name: "Breakthrough Listen L-Band 692 Nearby Stars"
channel: radio                      # radio | infrared | solar_system
pointing_group_id: bl_gbt_lband_2017
data_tier: published_catalog
n_targets: 692
frequency_ghz: [1.1, 1.9]
minimum_flux_limit_jy: 17.0         # Enriquez et al. 2017 Sec. 5.1 S_min (1 Hz transmitter, S/N >= 25)
sefd_jy: 10.0                       # optional: GBT L-band SEFD (Enriquez et al. 2017 Sec. 5.1)
observed_detections: 0
catalog_path: "data/catalogs/bl_692_targets.csv"
catalog_sha256: "<sha256>"
citations:
  - "Enriquez et al. 2017, ApJ 849, 104 (arXiv:1709.03491)"
  - "Isaacson et al. 2017, PASP 129, 054501"
```

**Likelihood normalisation (planning ruling, Milestone 2).** Receipts and CLI tables
report two distinct quantities per component and never mix them:
- `log10 P(data | H)`: the raw probability of the observed data under H.
- `log10 LR vs null`: the same quantity divided by its hypothesis-independent null
  (no settlement / zero emission / silent sky), which equals 1 by construction for
  the zero-detection radio and Earth-unreached terms.
Joint values are always labelled with the channel set they cover. Pairwise Bayes
factors are computed only over the intersection of the two hypotheses' active
channels (plus Earth-unreached conditioning when both carry it), and list the
channels that entered.

**Headline Bayes factor policy (planning ruling, Milestone 2.5).** The default
headline Bayes factor in `fermi-desk compare` and in run receipts (`headline_policy`,
`headline_log10_bf`) covers **verified channels only**: a shared channel enters only
if no `illustrative_calibration` / `synthetic_proxy` tier appears in its component for
either hypothesis (with Earth-unreached conditioning: `earth_unreached + radio` in
`flat_probability` mode). Illustrative channels (currently `infrared`, `solar_system`,
and `radio` under `distance_scaled_eirp`, whose transmitter luminosity function is
illustrative) stay active in the engine and appear in the per-component tables tagged
with their tier. Channels are excluded *before* term selection, so a joint
`radio+solar_system` term falls back to the verified radio marginal. `--include-
illustrative` (default off) folds them into the headline and is labelled loudly.
Both IR contamination conventions (Suazo 2024 subsample, Zackrisson 2026 full
sample) stay side-by-side in `ir-drilldown`; no winner is picked.

**Lookback-window marginalisation (v0.2.0; ratified, rulings v0.2.0-R1 and v0.2.0-R3).** With
`marginalize_lookback` (CLI `--marginalize-lookback`, default off) the lookback window `T`
is integrated over the registry's log-uniform prior on a deterministic Gauss-Legendre grid
in `ln T`. Marginalisation is in **likelihood space**:
`P(data | H) = sum_k w_k * prod_c P_c(data_c | H, T_k)` via `logsumexp`; `log10 P` is never
averaged. Because the likelihood then no longer factorises over channels, each reported sum
is the joint marginal over its own term set, decomposed by the chain rule with **verified
terms first**. The verified headline is therefore the marginal Bayes factor of the verified
data alone: an `illustrative_calibration` term can never re-weight the lookback posterior
behind it. Receipts record the prior bounds, grid, weights and per-node diagnostics; fixed-`T`
receipts gain no keys and keep their `results_sha256`.

**Pointing merge policy (v0.2.1a; ratified, ruling v0.2.1-R1).** A run states one
`pointing_merge_policy` (CLI `--pointing-merge-policy`, API `pointing_merge_policy`):

- `reject_duplicate_pointing_group` (default): two surveys sharing a `pointing_group_id`
  without a declared parent-pointing relationship raise `DoubleCountingError` - under
  *every* policy. A survey that declares `parent_pointing_survey_id` (and therefore
  `pointing_merge_policy: union_targets_by_pointing`) is an *extension* of its parent,
  never an independent survey: under the default policy it stays out of the run and is
  listed in the receipt's `held_out_extension_surveys`, so the parent runs exactly as a
  single-survey run (same `results_sha256`).
- `union_targets_by_pointing`: the extension's stars are merged into the parent star by
  star. Keys: exact Gaia DR3 `source_id`; angular separation `< 3 arcsec` only when either
  record lacks an id (never joining two different ids, nor two targets of one published
  primary list). Of several sightings of one star the minimum beam offset `theta_min` is
  kept (on-axis primary first). The merge is recorded as `MergeProvenance`
  (`pointing_group_id`, `policy`, `input_surveys`, `input_sha256s`, `n_raw_targets`,
  `n_merged_targets`, `n_dedup_gaia_id`, `n_dedup_angular_fallback`,
  `n_multi_beam_resolved`).
- `keep_first` is **forbidden**: schema, registry, engine, CLI and API raise
  `MergePolicyError` (a `DoubleCountingError`); it is never accepted or aliased.

**Ruling v0.2.1-R1 (default policy holds extensions out).** Under the default
`reject_duplicate_pointing_group` a declared pointing extension is held out of the run and
recorded in `held_out_extension_surveys`; default single-survey CLI calls and every canonical
`v0.1.x` / `v0.2.0` `results_sha256` stay byte-identical. Unconfigured or unrelated duplicate
pointing groups still raise `DoubleCountingError` under every policy.

**Ruling v0.2.1-R2 (flat-mode merged-background headline guard).** When
`union_targets_by_pointing` merges a background field under `radio_mode: flat_probability`,
the merged radio term is held **out of the `verified_channels_only` headline**, whatever the
data tier of the star catalogue: one distance- and beam-invariant detection probability applied
to off-axis stars out to 10 kpc ignores the `d^2 / B(theta)` attenuation of `EIRP_min` and is
an illustrative sensitivity check, not an observational bound. The radio component carries the
illustrative input `flat_probability_on_merged_background_field` (tier
`illustrative_calibration`), the receipt carries one structured `headline_exclusion_note`
(`channel`, `illustrative_inputs`, `reasons`, `rulings: ["v0.2.1-R2"]`, `log10_bf_term`, and
a `merged_background` split into the primaries' exact Monte Carlo term and the shells'
Harris-FKG product), the term stays in every component table, and `--include-illustrative`
folds it into the headline under the loud `including_illustrative_channels` policy. Under
`distance_scaled_eirp` radio is already excluded (ruling M2-R2). Notes of single-survey runs
gain no keys, so their `results_sha256` is unchanged.

**Ruling v0.2.1-R3 (locked primaries, reported suspects).** `data/catalogs/bl_692_targets.csv`
stays immutable. A surviving background star within 120 arcsec (J2000) of a primary without a
Gaia id and within 30% of its distance is listed in the artifact as
`suspected_unmatched_primary` with the `pointing_index`, distance and beam offset that address
its shell cell. Suspects are never removed from the shells; the count is reported in the
artifact, `fermi-desk validate`, `fermi-desk compare`, `fermi-desk background-field`, the API
and the Radio drill-down, and every EIG is reported with and without them. Offline
re-verification (made exact in v0.2.1c): a validation-sample star inside the 3 arcsec fallback
radius of an ID-less primary is an unmerged collision (`DoubleCountingError`) **unless** that
primary already absorbed a nearer sighting carrying a different Gaia id - the one case in
which the merge rule above refuses the link (e.g. GJ 473AB, one published target resolved by
Gaia into two sources). Such stars may not outnumber the merge's own `n_angular_links_refused`.

**Ruling v0.2.1-R4 (Gaia ids are strings).** Gaia DR3 `source_id` values exceed 2^53. Every
`gaia_dr3_source_id` written into an artifact from v0.2.1 on, and every one in an API
response (including ids read from locked `v0.1.x` artifacts, which keep their integer form on
disk), is a decimal JSON string; in the background summary a JSON number is a schema error.
The API also stringifies any other integer beyond +-(2^53 - 1).

**Ruling v0.2.1-R5 (catalog erratum corrected by a pinned overlay, never in place).** Table 1
of Isaacson et al. (2017) prints every target whose true declination lies in (-11, -10] deg
without its minus sign (0 rows at -10 deg, 35 at +10 deg among 1,702 targets; the authors'
arXiv source `table1709_4paper.txt` has the same omission). `bl_692_targets.csv` takes its
coordinates from that table, so 14 of the 692 primaries sit 20.1 - 21.9 deg north of the star
that was observed. The catalog **stays immutable** (its SHA-256 and all eight canonical
single-survey `results_sha256` hashes are unchanged): it is the verbatim `published_catalog`
record, and a silent in-place edit would detach it from its citation and from every receipt
that pins it. The correction instead lives in
`data/adversary_claims/isaacson_2017_dec_sign_flip.yaml`, the single canonical table of the 14
J2000 positions (11 from Gaia DR3, 3 from Hipparcos-2, `reproduced_archive`), pinned by
`pointing_corrections_sha256` in the extension survey. It is applied as an overlay in exactly
three places: the cone centres of the background fetch, the primary positions inside the
de-duplication, and the offline re-verification of the summary (beam offsets and shell
directions). The summary records `pointing_corrections_path`, `pointing_corrections_sha256`,
`n_corrected_pointings`, `corrected_target_names` and, per corrected cone, the queried centre
and the hash, time and commit of its query; `fermi-desk validate` re-derives each query hash
at the corrected centre and refuses a promoted summary that ignores the pinned overlay. The
cone cache is keyed by the queried centre, so applying the overlay re-fetched exactly those
14 cones (the superseded replies are kept, not deleted). `pointing_centre_audit` reports
`corrected_via_overlay` (14) and `uncorrected_flipped_cones` (0), and the Adversary runs
`catalog_dec_sign_audit` offline on every run (a `finding`: 0 targets in [-11, -10) deg, 16 in
[+10, +11) deg, 14 sign-restored positions within 2 arcsec of truth, the two genuinely
northern controls HIP 59608 and HIP 92283 untouched). Scope limits, stated rather than hidden:
(a) the primaries' own positions in the primary likelihood term are still the catalog's
(no effect in `thin_disk_2d`, which uses distance only; in the 3D modes those 14 targets, at
13 - 52 pc, are still placed along the catalog's mirrored direction - size of the effect not
yet measured); (b) 2 of the 14 (HIP 34104, HIP 77349) have only two-parameter Gaia DR3 solutions, so
no sighting with a distance exists to absorb: they are in no shell and in no suspect list;
(c) `692stars.csv` (Enriquez et al. 2017) independently prints three (-1, 0) deg targets
(HIP 99711, HIP 12530, HIP 82588) with a plus sign. That is an upstream published-table
discrepancy which the catalog does not inherit; whether the telescope tracked the printed
coordinate is not established (filterbank headers unverified).

**Off-axis sensitivity and background shells (v0.2.1a; ratified in v0.2.1b).** A star at offset
`theta` from a beam centre has `EIRP_min(d, theta) = 4 pi d^2 F_min / B(theta)` with
`B(theta) = exp(-4 ln2 (theta / FWHM)^2)` (GBT L-band `FWHM = 8.4 arcmin`; `B(0) = 1`,
`B(FWHM/2) = 1/2`). Background-field stars enter as a compact, SHA-256-pinned summary
(`data/catalogs/bl_gbt_lband_background_summary.json`, `< 5 MB`): per-pointing counts on a
`(distance, EIRP_min)` grid, de-duplicated against the primaries before binning. Merged
runs keep the exact correlated Monte Carlo for the primaries and multiply on the
independent conditional-reach shell product `prod (1 - p_c q_c)^N_c`, which by Harris-FKG
is a **lower bound** on `P(no detection | H)` (it can only overstate the null's
constraining power); the Frechet upper bound is reported beside it. A `synthetic_proxy`
background is illustrative and leaves the verified headline.

**Promoted background field (v0.2.1b).** `data/surveys/bl_gbt_lband_background_gaia_dr3.yaml`
declares the extension (`parent_pointing_survey_id: bl_enriquez_2017_692`,
`pointing_merge_policy: union_targets_by_pointing`, `data_tier: reproduced_archive`) and pins
the summary by SHA-256. The summary reproduces the *method* of Wlodarczyk-Sroka et al. (2020)
on the 692 Enriquez et al. (2017) GBT L-band pointings with Gaia DR3 (119,947 stars since
v0.2.1c; 120,176 in v0.2.1b, of which 1,055 came from 14 cones at sign-flipped centres, ruling
v0.2.1-R5); it is not their catalogue (1,327 Price et al. 2020 multi-band pointings, Gaia DR2,
288,315 stars). A
`reproduced_archive` summary must carry a clean `code_git_sha`, all 692 pointings, the true
archive query window (`query_window_utc`, when cones were fetched) beside `assembled_at_utc`,
`cone_cache_manifest_sha256` (the raw cone bytes) and `cone_cache_code_git_shas` (every commit
that queried the archive, all clean). `fermi-desk validate` re-checks the pin, the schema, the
seal and recomputes the validation sample and every suspected star's shell cell offline.

**Fixed-power EIRP mode, distribution-free null bounds, and recovery promotion gate (`v0.4.0a` / `v0.4.0b-prep`, ratified, rulings `v0.2.3-R7` and `v0.4.0b-R1..R4`).**

- **Distribution-free null bounds (`models/radio.py:null_interval_bounds`).** For per-target detection probabilities $l_j \le d_j \le u_j$ (with $l_j = p_{\mathrm{radio}} q_j^{\mathrm{lo}} \varepsilon_j^{\mathrm{lo}}$ and $u_j = p_{\mathrm{radio}} q_j^{\mathrm{hi}} \varepsilon_j^{\mathrm{hi}}$), under arbitrary inter-target dependence:
  $$\max\!\left(0,\, 1 - \sum_j u_j\right) \le P(D_0 \mid H) \le 1 - \max_j l_j.$$
  Fixed-power runs always report all three layers side by side — distribution-free interval, model-conditional interval `[MC(u), MC(l)]`, and point Monte Carlo value with SE — and report a vacuous `[0, 1]` interval honestly when $\sum_j u_j \ge 1$. Under Decision 3, the pinned Gaia DR4 overlay may widen $l_j \to 0$ when a DR4 distance pushes a target outside the mark's horizon without mutating `bl_692_targets.csv`.
- **Term-level disjoint evidence claims.** Every radio component emits an `EvidenceClaim(pointing_group_id, channel, radio_mode, radio_mark_id, catalog_sha256, scope)`. `select_terms`, `_joint`, and `assert_disjoint_evidence` raise `DoubleCountingError` if two terms claim the same pointing group (e.g., flat vs. fixed-power, primary vs. background, or two distinct beacon marks); `compare_pair` requires identical `radio_mode` and `radio_mark_id`.
- **RecoveryModel promotion gate (`v0.4.0b-R1`, `v0.4.0b-R2`).** The analytical `ideal_radiometer` baseline is always `illustrative_calibration` and held out of `verified_channels_only`. Primaries-only `fixed_power_eirp` enters `verified_channels_only` if and only if the survey pins a `< 5 MB`, SHA-256-sealed `FixedPowerRecoveryFile` with `kind == "stratified_injection_recovery"`, `data_tier == "reproduced_archive"`, clean `code_git_sha`, strict blinding (`frozen_at_utc < earliest_injection_utc`), matching `signal_class_sha256`, and offline-recomputed Clopper–Pearson 95% bounds and decoy stats. Merged background runs (`union_targets_by_pointing`) remain `illustrative_calibration` unless the pinned recovery artifact additionally declares `off_axis_recovery_verified: true` backed by validated off-axis ($\theta > 0$) recovery strata.
- **Survey drift-rate range and Galactic HI-line stratification (`v0.4.0b-R3`).** `bl_enriquez_2017_692.yaml` pins `drift_rate_range_hz_s: [-2.0, 2.0]` (Enriquez et al. 2017 §3.2) and `check_mark_survey_eligibility` enforces mark coverage. Because `1420.405752 MHz` (SSB) is the Galactic neutral-hydrogen rest line, cadence injections MUST be shifted to each observation's topocentric frame, stratified by per-pointing measured noise at the HI-line frequency (not the band-wide `sefd_jy: 10.0`), and verified against both `[-2.0, 2.0] Hz/s` and the pipeline's zero-drift veto.
- **Side-by-side marks & public-host budget (`v0.4.0b-R4`).** `POST /api/compare` accepts a single optional `radio_mark_id` (required iff `radio_mode == "fixed_power_eirp"`), keyed in the per-process normalized LRU cache and protected by the `v0.3.3` single-flight table and `503 Retry-After: 30` cold-compute semaphore; the UI renders the three benchmark marks side by side via independent single-mark requests with zero combined headline.

**Unsmoothed unWISE W3 gate on a fresh split (v0.2.2; ratified, rulings v0.2.2-R1 to v0.2.2-R5).**
Gate #2 failed its image-level screen on AllWISE Atlas coadds (13.69 arcsec empirical PSF,
5/77 null false alarms, 0.934 blend survival). v0.2.2 repeats the two-arm protocol on
unsmoothed unWISE W3 coadds (Lang 2014; native 2.75 arcsec pixels, never resampled) to
separate two causes: Atlas smoothing, and the scalar-variance chi^2(3) cutoff. `v0.2.2a`
shipped the offline pipeline (`models/unwise_fits.py`, `scripts/run_unwise_gate.py`);
`v0.2.2b` ran the live two-stage campaign from a clean commit and promoted its result
verbatim ("Promoted result" below).

- **Fresh sample, disjoint by construction.** Seeded patches (default 16, radius 2 deg) whose
  whole cone lies at `|b| > 30 deg`, clear of LMC/SMC/M31, at least 20 deg apart and with
  centres **at least 15 deg from every one of the 12 locked Gate #1 patches**. Control stars
  pass the Gate #1 cuts unchanged (RUWE < 1.4, AllWISE W3 SNR in [8, 20], `cc_flags == '0000'`,
  `ext_flg == 0`, no other Gaia DR3 source within 15 arcsec) and are split 50/50, stratified
  by patch. Any `gaia_dr3_source_id` shared with `wise_sigma_sys_control.json` raises
  `LeakageError`; the sample is drawn from catalogs only, before any image exists.
- **Geometry.** Declared in arcsec and identical to Gate #2 (fit radius 16.5, sky beyond 22,
  primary search +-2.75, secondary search 11). At the Atlas pixel scale the scalar statistic
  reproduces Gate #2's `_ScreenBank` (unit-tested), so Screen A is a like-for-like control.
- **Frozen on the calibration half only:** the empirical PSF (Gaussian-fit and half-max-area
  FWHM), a stationary pixel-noise covariance, and every threshold.
  - *PSF.* The Gate #2 recipe (sky-subtracted, windowed-centroid aligned, median-combined,
    unit sum) with one change: each stamp is divided by its least-squares amplitude against
    the nominal 6.5 arcsec Gaussian, not by its own summed flux. On 2.75 arcsec pixels that
    sum is noise-dominated and discarding non-positive sums biases the stack (unit-tested).
  - *Covariance.* Pooled, sigma-clipped autocovariance of the sky annulus (never the
    PSF-subtracted core), in units of each cutout's scalar variance; cosine taper; power
    spectrum clipped at `1e-3 V(0)` on a torus; shrinkage `0.05` towards white noise. Every
    per-star `Sigma = var_star * V` is a principal submatrix of that circulant covariance, so
    its eigenvalues are `>= 0.05 V(0) var_star`: strictly positive definite and deterministic.
  - *Screen A* `image_scalar_chi2`: scalar-variance profile Delta chi^2, threshold
    `s * chi2.isf(0.0027, 3)` with the median-matched `s` (the Gate #2 rule, verbatim).
  - *Screen B* `image_gls_chi2`: the same statistic after Cholesky whitening of data and
    templates (sky projected out in the whitened space), same threshold rule.
  - *Screen C* `image_scalar_conformal`: the scalar statistic against the `(k+1)`-th largest
    leave-one-out calibration null, `k = floor(alpha (n_cal + 1)) - 1` (default `alpha = 0.01`,
    ruling v0.2.2-R3). A new exchangeable null exceeds it with probability exactly
    `(k + 1) / (n_cal + 1)`, with no tail-shape assumption. The kernel refuses
    `alpha < 1 / (n_cal + 1)` as unattainable; the live script instead freezes at the smallest
    attainable level `1 / (n_cal + 1)` and records `conformal_alpha_requested` and
    `conformal_alpha_fallback` (decided on the calibration half alone, before any withheld
    cutout is requested). The level is marginal over calibration draws; given one frozen
    threshold the realised rate follows `Beta(k + 1, n_cal - k)`.
  - `image_gls_conformal` (GLS statistic, conformal threshold) is predeclared as a secondary
    screen so the fourth corner of the 2x2 is never evaluated post hoc.
  - Reference screens as in Gate #2: the centroid screen at the **locked** `0.4356"` floor and,
    side by side, at a floor re-measured on this calibration half (the locked Gate #1 value is
    never overwritten), plus the adversarial `naive_flux_excess` rule.
- **Zero-leakage state machine.** Fitting steps refuse any non-calibration cutout. A frozen
  state must be sealed with a UTC time no earlier than its newest calibration cutout; withheld
  evaluation refuses an unsealed state, a withheld cutout without a fetch time or with one at
  or before the seal, and any star shared with the calibration set (`LeakageError` throughout).
  A live run is two physical stages: catalog + calibration cutouts, then an immutable
  `frozen_calibration_state.json` (UTC + SHA-256, never rewritten, reused verbatim on resume),
  and only then the withheld cutouts.
- **Artifact and validation.** `data/calibrations/unwise_w3_gate_withheld.json`
  (`UnwiseGateWithheldFile`, `< 5 MB`, Gaia ids as strings per v0.2.1-R4,
  `frozen_before_withheld_fetch`, `disjoint_from_gate1_sha256` = SHA-256 of the locked Gate #1
  file) is pinned by `infrared.unwise_gate_path` / `unwise_gate_sha256`. `fermi-desk validate`
  reports `unwise_gate_promotion`: "not promoted yet" while unpinned; once pinned it enforces
  the SHA-256, the timestamp ordering, zero id overlap with and `>= 15 deg` from the locked
  sample, and re-derives PSF widths, the covariance and its positive-definiteness bound, every
  threshold and every withheld summary from the stored per-star arrays. Promotion refuses a
  dirty commit, a synthetic payload, any leakage violation, fewer than 60 evaluated stars in
  either half, or an output of 5 MB or more.
- **Live transport (ruling v0.2.2-R4, `v0.2.2b-prep`).** A one-cutout smoke test into a
  temporary cache outside the repository verified ARI Gaia TAP, IRSA `allwise_p3as_psd`
  (including `coadd_id`) and `https://unwise.me/cutout_fits` (gzipped tar,
  `unwise-<tile>-w3-img-m.fits` + `unwise-<tile>-w3-invvar-m.fits.gz`, TAN WCS at the native
  2.75 arcsec per pixel); `ENDPOINTS` in the script records it (`verified_live: True`,
  `LIVE_SMOKE_TEST`). Live defaults (ruling v0.2.2-R3): 224 target controls over the 16
  patches (`n_cal >= 100`, `n_withheld >= 100`) and conformal `alpha = 0.01`.

**Ruling v0.2.2-R1 (PSF stamp normalisation).** Each calibration stamp is normalised by its
least-squares amplitude against the nominal 6.5 arcsec Gaussian before the median stack; the
Gate #2 own-summed-flux normalisation is not used on 2.75 arcsec pixels.

**Ruling v0.2.2-R2 (the 2 x 2 is predeclared).** `image_gls_conformal` is the fourth image
screen. The factorial `{scalar, GLS} x {parametric chi2, conformal}` was fixed before any
unWISE cutout was fetched, so no corner is evaluated after the fact.

**Ruling v0.2.2-R3 (sample size and conformal level).** The live target is `N >= 200`
(`n_cal >= 100`, `n_withheld >= 100`) over the 16 fresh patches, with conformal `alpha = 0.01`:
the frozen level `1 / (n_cal + 1)` is then at most `1/101 = 0.990%`. The `n_cal >= 60`
promotion floor remains only as a fallback: with fewer than 99 evaluated calibration stars
the freeze uses `1 / (n_cal + 1)` and records it (`conformal_alpha_fallback`). The promoted
run did not need the fallback.

**Ruling v0.2.2-R4 (smoke test, then a clean pre-fetch commit).** One cutout is fetched into a
temporary `--cache-dir` outside the repository before the campaign; verified endpoints are
marked `verified_live: True`; the result is committed (`v0.2.2b-prep`) so that the full fetch
and the promotion carry a clean `code_git_sha`. `--allow-dirty` is never used for either.

**Ruling v0.2.2-R5 (names, placement and constants).** `scripts/run_unwise_gate.py`,
`data/cache/unwise_w3/`, the pin inside the `infrared:` block beside `fits_gate2_*`, the
`unwise-gate-v1` covariance regularisation constants, and both centroid floors (the locked
0.4356 arcsec value and the fresh `|b| > 30 deg` one, side by side) are kept as built.

**Promoted result (v0.2.2b, `reproduced_archive`).**
`data/calibrations/unwise_w3_gate_withheld.json`, 797,103 bytes, SHA-256
`b49e997054726bcfebd5b7ba5ca255a4071c3627af9ce7f871eee2799302f238`, code
`9c91244c2ceaed0ec0469d2020a320635f475af7`, seed 42. 252 controls in 16 patches (minimum
`|b|` 30.65 deg), 252/252 cutouts usable, 126 calibration + 126 withheld stars, 0 of 252 among
the 154 Gate #1 stars. Frozen `2026-11-27T23:14:45.764824+00:00`; the latest calibration
cutout was fetched at `23:14:14.892243` and the earliest withheld cutout at `23:14:47.242114`.
Nothing was retuned after the freeze.

- *PSF.* Empirical FWHM 7.500 arcsec (Gaussian fit; 6.444 arcsec half-max area) from 126
  stamps, against 13.690 arcsec on the Atlas (Gate #2) and 6.5 arcsec nominal.
- *Pixel noise.* `V(0) = 0.831`, lag-1 correlation 0.180 / 0.184 (x / y), minimum eigenvalue
  bound 0.0912 (positive definite). Gate #2 did not measure a pixel covariance.
- *Conformal level.* `k = 0`, `(k + 1) / (n_cal + 1) = 1/127 = 0.787%` (requested 1%).
- *Centroid floors.* Locked 0.4356 arcsec (Gate #1, unchanged) and fresh 0.3272 arcsec
  (`robust_median`, 126 calibration stars).

| Screen (withheld, n = 126) | Frozen cutoff | Null false alarm (95% CP) | Arm A survival <= 3.25" | Arm B false rejection (95% CP) |
|---|---|---|---|---|
| `image_scalar_chi2` | `dchi2 > 26.24` (scale 1.854) | 1/126 = 0.8% (0.0-4.3%) | 0.739 | 9/630 = 1.4% (0.7-2.7%) |
| `image_gls_chi2` | `dchi2 > 23.56` (scale 1.665) | 1/126 = 0.8% (0.0-4.3%) | 0.718 | 9/630 = 1.4% (0.7-2.7%) |
| `image_scalar_conformal` | `dchi2 > 34.44` (level 1/127) | 1/126 = 0.8% (0.0-4.3%) | 0.793 | 8/630 = 1.3% (0.5-2.5%) |
| `image_gls_conformal` | `dchi2 > 28.00` (level 1/127) | 1/126 = 0.8% (0.0-4.3%) | 0.758 | 8/630 = 1.3% (0.5-2.5%) |
| `centroid_locked` | `sigma_sys` 0.4356" | 1/126 = 0.8% (0.0-4.3%) | 0.673 | 6/630 = 1.0% (0.4-2.1%) |
| `centroid_fresh` | `sigma_sys` 0.3272" | 2/126 = 1.6% (0.2-5.6%) | 0.553 | 20/630 = 3.2% (1.9-4.9%) |
| Gate #2 Atlas `image` (n = 77) | scalar chi2 rule | 5/77 = 6.5% (2.1-14.5%) | 0.934 | 24/385 = 6.2% (4.0-9.1%) |
| Gate #2 Atlas `centroid` (n = 77) | `sigma_sys` 0.4356" | 0/77 = 0.0% (0.0-4.7%) | 0.671 | 1/385 = 0.3% (0.0-1.4%) |

Reading, stated without grading: on unsmoothed unWISE the Gate #2 scalar chi2 rule holds its
null false-alarm rate (1/126, against 5/77 on the Atlas) and lets 73.9% of blends within
3.25 arcsec through (93.4% on the Atlas); the GLS and conformal variants change survival by a
few points (71.8% to 79.3%) and do not close the gap. Most close blends still survive every
image screen, and no image screen beats the locked centroid screen (67.3%) on blend recall.
The two archive samples share no star, so the Atlas and unWISE rows are two measurements,
not a paired test. The result re-tiers nothing: the IR completeness / false-positive bracket
stays `illustrative_calibration`, and the IR channel stays out of the verified headline.

- **Surfaces.** `fermi-desk ir-drilldown` and `GET /api/infrared/drilldown` report the block
  as `results.unwise_w3_gate` with a three-source `comparison` (unWISE W3, AllWISE W3 Atlas
  Gate #2, synthetic Gaussian); a Gate #2 or synthetic cell is filled only where that source
  applied the same rule (scalar chi2 image screen, locked-floor centroid screen) and is null
  otherwise. `GET /api/health` reports `unwise_gate_sha256`, `unwise_gate_data_tier`,
  `unwise_n_controls`, `unwise_n_calibration` and `unwise_n_withheld`.

**Large-N W3 centroid false-alarm campaign (v0.2.3a; ratified, rulings v0.2.3-R1 to v0.2.3-R4).**
Tier-1 archival job `wise_independent_control_fields`. Gate #1 fitted `sigma_sys` on 77
calibration stars and saw 0/77 withheld 3-sigma centroid false alarms (95% Clopper-Pearson
upper bound 4.68%), with 2/77 in sample on the calibration half. v0.2.3a tests the same frozen
floor on a much larger, strictly withheld sample (`models/wise_large_n.py`,
`scripts/run_wise_large_n_controls.py`). Nothing measured on the new sample is used as a
threshold; there is no calibration half.

- **Measurement (ruling v0.2.3-R1).** Exactly the Gate #1 statistic: the
  Gaussian-windowed W3 centroid on a 60 arcsec AllWISE Atlas W3 cutout against the Gaia DR3
  position propagated to epoch 2010.5, with `sigma_stat = FWHM / (2.355 SNR_W3)` and
  `r / sigma_tot = r / sqrt(sigma_stat^2 + sigma_sys^2)`. The v0.2.3a brief asked for a
  catalog-only campaign; that was not built, because the AllWISE *catalog* position (a
  multi-band profile fit dominated by W1/W2) is not the statistic the floor was fitted to: on
  the 154 locked Gate #1 stars its offset from Gaia has a median of 0.041 arcsec against 0.568
  arcsec for the W3 image centroid, the largest normalized catalog offset is 0.33, and the two
  are uncorrelated, so a catalog-only run would return ~0/N false alarms by construction. The
  catalog offset is stored per star (`allwise_catalog_offset_arcsec`) for auditing only. The
  kernel reproduces all 154 locked Gate #1 offsets from the cached Gate #2 cutouts to 1e-8
  arcsec (unit-tested when that gitignored cache is present). Three declared differences from
  Gate #1: the Atlas tile is the catalog row's own `coadd_id` (Gate #1 took the first IRSA SIA
  match; the derived path reproduces all 154 locked Gate #1 URLs), the WCS must be on the
  native 1.375 arcsec pixels and the cutout must contain every pixel within 3 FWHM of the
  star, and a centroid estimate outside the cutout is counted (`centroid_diverged`) and
  entered as a flag in conservative rows instead of being dropped.
- **Sample (ruling v0.2.3-R2).** Seeded patches of radius 2 deg whose whole cone lies
  at `|b| > 30 deg`, clear of LMC/SMC/M31, at least 12 deg apart, and at least 6 deg (and never
  less than the sum of the cone radii) from every one of the 12 Gate #1 **and** the 16 unWISE
  patch centres, so no cone overlaps a locked one. Default 60 patches with at most 24 controls
  each, not the 30 patches the brief suggested: the v0.2.2b unWISE campaign measured ~24
  isolated controls per 2 deg patch under these cuts (12 to 45), so 30 patches would yield
  ~720. Each patch's selection is a pure function of (seed, patch): Gate #1 cuts unchanged
  (RUWE < 1.4, W3 SNR in [8, 20], `cc_flags == '0000'`, `ext_flg == 0`, no other Gaia DR3
  source within 15 arcsec), candidates taken in a seeded order
  (`SeedSequence([seed, 0x4C4F, patch index])`) until the cap; there is no cross-patch top-up.
  Any Gaia DR3 id shared with `wise_sigma_sys_control.json` (154) or
  `unwise_w3_gate_withheld.json` (252) raises `LeakageError`.
- **Evaluation (ruling v0.2.3-R3).** At the locked floor, and side by side at the
  legacy 0.5 arcsec baseline and at zero floor: flag counts with exact 95% Clopper-Pearson
  intervals at 3, 4 and 5 sigma, where the k-sigma screen flags
  `r / sigma_tot > sqrt(-2 ln p_k)` with `p_3 = 0.0027` (the frozen Gate #1 constant) and
  `p_4, p_5 = 2 (1 - Phi(k))`; the raw exceedance of `r / sigma_tot > k` against
  `exp(-k^2 / 2)`; a Rayleigh KS test; the 95th / 99th / 99.5th / maximum normalized offset
  against their Rayleigh expectations; and one audit row per star above 3 sigma (W3 SNR and
  profile-fit chi^2, W1 / W2 / W3 magnitudes, blend counts, catalog offset, offset position
  angle, Gaia astrometry). Fresh-sample `sigma_sys` estimators (robust median, Rayleigh MLE,
  moment, seeded bootstrap) and the in-sample screen at the fresh robust floor are
  **diagnostics**: the schema raises `LeakageError` if the evaluation floor is not the locked
  Gate #1 number.
- **Realized information (ruling v0.2.3-R4).** The job's registered EIG is
  `I(C;K)` about which illustrative IR calibration holds, with
  `K ~ Binomial(200,000, alpha_C)` end-to-end false positives (`alpha_C` from 1.1e-6 to
  5.5e-5). The campaign measures one screen's 3-sigma rate (nominal 2.7e-3, larger than every
  `alpha_C`) on ~1e3 stars, so three numbers are reported and never equated: the registered
  prediction, the same definition at the realized sample size, and
  `KL(posterior || prior)` for the screen's false-alarm rate (Jeffreys prior updated with the
  Gate #1 withheld half, then with the campaign). No posterior over `C` is derived from the
  flag count.
- **Artifact and validation.** `data/calibrations/wise_large_n_false_alarm.json`
  (`WiseLargeNFalseAlarmFile`, `< 5 MB`, Gaia ids as strings per v0.2.1-R4, every control
  `split: withheld`, `locked_sigma_sys_sha256`, `disjoint_from_gate1_sha256`,
  `disjoint_from_unwise_sha256`) is pinned by `infrared.large_n_control_path` /
  `large_n_control_sha256`. `fermi-desk validate` reports `large_n_wise_promotion`: "not
  promoted yet" while unpinned; once pinned it enforces the SHA-256, the locked floor value,
  zero id overlap with both locked samples, the patch layout, the Gate #1 cuts on every
  control, each offset being the separation of its two stored positions, `n_withheld >= 1000`
  and the recomputation of every statistic from the stored per-star table. Promotion refuses
  a dirty commit, a synthetic payload, any leakage violation, fewer than 1,000 measured
  controls, fewer than 24 patches, a failed patch or an output of 5 MB or more.
- **Live run.** Per-patch selections and per-star cutouts are cached in the gitignored
  `data/cache/wise_large_n/` under a SHA-256 manifest with a write-once protocol file; a
  resumed run never redraws a patch; three consecutive failed requests stop the run.
  `--allow-dirty` was not used. A transport smoke test (`--max-patches 1 --max-new-cutouts 3`,
  into a temporary cache outside the repository) was run from the clean `v0.2.3a-prep` commit
  before the campaign and needed no fix.

**Promoted result (v0.2.3a, `reproduced_archive`).**
`data/calibrations/wise_large_n_false_alarm.json`, 1,723,944 bytes, SHA-256 `dd4f1b35d89435e23f34354e67b37b8d6674d0dd91162f9d87b14443d31ca7a0`, code
`48a4828412f35884ddc092b63145c46fa6680ee8`, seed 42. 1,248 withheld controls
in 60 patches (7 to 24 per patch; cones at
`|b| > 30.06 deg`, stars at `|b| >= 30.14 deg`),
0 of 1,248 among the 154 Gate #1 or the
252 unWISE controls. Archive window
`2026-11-28T11:58:33.341486+00:00` to `2026-11-28T13:14:48.204968+00:00`;
1,858 catalog queries, 0 patch
failures. Cuts, summed over patches: 12,281 Gaia M dwarfs in the
cones, 3,399 joined to an AllWISE W3 SNR 8 - 20 row,
2,115 after RUWE / `cc_flags` / `ext_flg`,
1,738 isolation queries
(490 rejected),
1,248 selected, 1,248 measured, 0 dropped
before any offset was measured (none), 0 diverged
centroids.

| Floor | Sample | `sigma_sys` [arcsec] | 3-sigma FA (95% CP) | 4-sigma FA (95% CP) | 5-sigma FA (95% CP) | Rayleigh KS p | `r / sigma_tot` p95 / p99 / p99.5 | max |
|---|---|---:|---|---|---|---:|---|---:|
| locked Gate #1 floor (frozen, out of sample) | Gate #1 withheld (n = 77) | 0.4356 | 0/77 = 0.00% (0.00-4.68%) | 0/77 = 0.00% (0.00-4.68%) | 0/77 = 0.00% (0.00-4.68%) | 0.448 | 2.17 / 2.68 / 2.72 | 2.76 |
| locked Gate #1 floor (frozen, out of sample) | Large-N withheld (n = 1248) | 0.4356 | 41/1248 = 3.29% (2.37-4.43%) | 20/1248 = 1.60% (0.98-2.46%) | 15/1248 = 1.20% (0.67-1.97%) | 7.33e-08 | 3.04 / 6.26 / 10.42 | 39.50 |
| legacy 0.500 arcsec baseline | Gate #1 withheld (n = 77) | 0.5000 | 0/77 = 0.00% (0.00-4.68%) | 0/77 = 0.00% (0.00-4.68%) | 0/77 = 0.00% (0.00-4.68%) | 0.014 | 1.99 / 2.41 / 2.47 | 2.52 |
| legacy 0.500 arcsec baseline | Large-N withheld (n = 1248) | 0.5000 | 30/1248 = 2.40% (1.63-3.41%) | 17/1248 = 1.36% (0.80-2.17%) | 14/1248 = 1.12% (0.61-1.88%) | 0.187 | 2.73 / 5.68 / 9.48 | 35.89 |
| no floor (statistical term only) | Gate #1 withheld (n = 77) | 0.0000 | 11/77 = 14.29% (7.35-24.13%) | 3/77 = 3.90% (0.81-10.97%) | 1/77 = 1.30% (0.03-7.02%) | 1.51e-14 | 4.21 / 4.87 / 5.28 | 5.69 |
| no floor (statistical term only) | Large-N withheld (n = 1248) | 0.0000 | 425/1248 = 34.05% (31.43-36.76%) | 224/1248 = 17.95% (15.86-20.19%) | 107/1248 = 8.57% (7.08-10.27%) | 0 | 6.05 / 11.31 / 19.78 | 68.09 |
| fresh-sample floor (DIAGNOSTIC, in sample) | Large-N withheld (n = 1248) | 0.4917 | 31/1248 = 2.48% (1.69-3.51%) | 17/1248 = 1.36% (0.80-2.17%) | 15/1248 = 1.20% (0.67-1.97%) | 0.0979 | 2.77 / 5.75 / 9.60 | 36.33 |

Nominal rates 0.27% / 0.0063% / 0.000057%; Rayleigh expectations for the quantiles
2.45 / 3.03 / 3.26 and, for the largest of
1,248 draws, a median of 3.87. At the locked floor the 3-sigma
count is 41 against 3.37
expected (excess ratio 12.17, binomial
`P(K >= k | nominal)` = 2.73e-30); the raw
exceedances of `r / sigma_tot > 3 / 4 / 5` are 64 / 26 /
15 against 13.86 /
0.419 / 0.0047
expected. Conservative 3-sigma row counting diverged centroids as flags:
41/1248.

- *Floors, side by side.* Locked Gate #1 0.4356 arcsec (robust median of
  the 77 Gate #1 calibration stars; MLE 0.4413, moment
  0.4574), unchanged and never refitted. Fresh-sample diagnostics on the
  1,248 withheld stars: robust median 0.4917 arcsec (68%
  bootstrap 0.4780 - 0.5010), Rayleigh MLE 0.9949, moment
  1.0217.
- *Stars above 3 sigma at the locked floor (41).* Catalog offset = AllWISE catalog
  position against Gaia (not the statistic); W1 - W3 from the AllWISE profile-fit magnitudes.

| Gaia DR3 id | Patch | W3 offset [arcsec] | r / sigma_tot | Levels exceeded | W3 SNR | Catalog offset [arcsec] | `w3rchi2` | `nb` | W1 - W3 |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|
| `5145003141343329408` | L02 | 21.12 | 39.50 | 3/4/5 | 8.9 | 0.106 | 1.00 | 1 | 0.84 |
| `3926597507325582720` | L09 | 18.50 | 34.33 | 3/4/5 | 8.7 | 0.032 | 1.08 | 1 | 0.65 |
| `2509662610686451200` | L11 | 18.33 | 34.01 | 3/4/5 | 8.7 | 0.036 | 1.10 | 1 | 0.64 |
| `2508616768969834880` | L11 | 18.24 | 33.13 | 3/4/5 | 8.2 | 0.058 | 0.94 | 1 | 0.59 |
| `1247311421051163904` | L55 | 16.96 | 31.07 | 3/4/5 | 8.4 | 0.043 | 1.00 | 1 | 0.45 |
| `1601812317946981760` | L48 | 6.97 | 14.73 | 3/4/5 | 14.9 | 0.088 | 1.04 | 1 | 0.63 |
| `4016420185611277696` | L52 | 5.91 | 10.97 | 3/4/5 | 8.7 | 0.072 | 1.04 | 1 | 0.56 |
| `1132047933484680960` | L56 | 4.61 | 8.63 | 3/4/5 | 8.9 | 0.139 | 1.08 | 1 | 1.48 |
| `1631314310864213504` | L07 | 3.79 | 7.73 | 3/4/5 | 12.2 | 0.061 | 1.03 | 1 | 0.85 |
| `591649646448079488` | L59 | 3.05 | 6.62 | 3/4/5 | 18.2 | 0.063 | 1.27 | 1 | 0.60 |
| `5044088280519788160` | L40 | 3.30 | 6.44 | 3/4/5 | 10.3 | 0.083 | 1.03 | 1 | 1.06 |
| `2335516289722604416` | L18 | 3.24 | 6.39 | 3/4/5 | 10.6 | 0.045 | 0.91 | 1 | 0.66 |
| `3172819167646966400` | L25 | 3.24 | 6.29 | 3/4/5 | 10.0 | 0.123 | 1.09 | 1 | 0.41 |
| `5084920500244479488` | L03 | 3.39 | 6.23 | 3/4/5 | 8.5 | 0.047 | 1.09 | 1 | 0.65 |
| `1602915540426349952` | L48 | 3.12 | 5.89 | 3/4/5 | 9.2 | 0.055 | 0.91 | 1 | 0.51 |
| `5086151781469825152` | L03 | 2.68 | 4.97 | 3/4 | 8.7 | 0.145 | 0.97 | 1 | 0.73 |
| `4989252989942638080` | L50 | 2.49 | 4.91 | 3/4 | 10.6 | 0.043 | 0.85 | 1 | 0.47 |
| `1265463567752030720` | L16 | 2.62 | 4.71 | 3/4 | 8.0 | 0.103 | 0.95 | 1 | 0.44 |
| `1386704962600283648` | L13 | 2.22 | 4.45 | 3/4 | 11.3 | 0.053 | 1.01 | 1 | 0.37 |
| `5074404289998769024` | L03 | 2.29 | 4.44 | 3/4 | 10.0 | 0.075 | 0.92 | 1 | 0.75 |
| `1063659375388719872` | L15 | 2.32 | 4.35 | 3 | 9.0 | 0.060 | 1.12 | 1 | 0.55 |
| `32961468815226112` | L37 | 2.31 | 4.21 | 3 | 8.3 | 0.018 | 0.91 | 1 | 0.02 |
| `6182790110482028416` | L44 | 2.24 | 4.18 | 3 | 8.9 | 0.070 | 1.01 | 1 | 0.35 |
| `2608138338108535296` | L17 | 2.01 | 4.10 | 3 | 12.1 | 0.082 | 0.93 | 1 | 0.29 |
| `2589805016802395392` | L45 | 2.13 | 4.08 | 3 | 9.6 | 0.068 | 1.05 | 1 | 0.35 |
| `1320676918530818560` | L46 | 2.06 | 4.02 | 3 | 10.1 | 0.094 | 1.05 | 1 | 0.95 |
| `4561378624110947840` | L27 | 2.03 | 3.98 | 3 | 10.4 | 0.038 | 1.02 | 1 | 0.22 |
| `1265340697327711616` | L16 | 2.06 | 3.98 | 3 | 9.9 | 0.071 | 1.00 | 1 | 0.40 |
| `2509987378933500032` | L11 | 1.94 | 3.86 | 3 | 10.9 | 0.082 | 0.96 | 1 | 0.58 |
| `6472706931312727040` | L47 | 2.11 | 3.83 | 3 | 8.2 | 0.035 | 0.96 | 1 | 0.71 |
| `4771134484564339840` | L33 | 2.02 | 3.76 | 3 | 8.8 | 0.067 | 0.88 | 1 | 0.36 |
| `308419887834552320` | L49 | 1.97 | 3.72 | 3 | 9.2 | 0.039 | 1.04 | 1 | 0.32 |
| `1063621614036782080` | L15 | 1.76 | 3.69 | 3 | 14.2 | 0.036 | 1.10 | 1 | 0.16 |
| `2703738473256836224` | L58 | 1.82 | 3.66 | 3 | 11.5 | 0.014 | 1.06 | 1 | 0.23 |
| `5039958514845218176` | L34 | 1.76 | 3.64 | 3 | 13.2 | 0.075 | 1.19 | 1 | 0.36 |
| `5143573535709045120` | L02 | 1.96 | 3.63 | 3 | 8.6 | 0.057 | 1.01 | 1 | 0.14 |
| `4917823388843205504` | L51 | 1.90 | 3.63 | 3 | 9.5 | 0.067 | 0.83 | 1 | 0.12 |
| `1682240390927430912` | L53 | 1.70 | 3.54 | 3 | 13.5 | 0.037 | 0.90 | 1 | 0.52 |
| `5034923301346003968` | L34 | 1.93 | 3.52 | 3 | 8.3 | 0.076 | 0.98 | 1 | 0.12 |
| `6376960771571531008` | L26 | 1.59 | 3.47 | 3 | 18.7 | 0.018 | 1.00 | 1 | 0.32 |
| `2589573981921667328` | L45 | 1.90 | 3.46 | 3 | 8.2 | 0.071 | 0.93 | 1 | 0.40 |

- *Realized information.* Registered prediction 1.0584 bits at
  `n_control = 200,000` (unchanged in the queue). The same
  definition at the realized `n = 1,248`:
  0.0164 bits. Update of the screen's 3-sigma
  false-alarm rate, Jeffreys prior with the Gate #1 withheld half
  (`Beta(0.5, 77.5)`, 95% upper 0.0246) to
  `Beta(41.5, 1284.5)` (mean 0.03130,
  95% upper 0.03954): 4.366 bits;
  posterior probability that the rate exceeds the nominal 0.27%:
  1.000.

Reading, stated without grading: at the frozen Gate #1 floor the centroid screen flags 41 of
1,248 isolated, Gaia-clean controls at 3 sigma (3.29%, 95% CP 2.37 - 4.43%), twelve times its
nominal 0.27%. That rate lies inside the 4.68% upper bound that 0/77 left open. The stated aim
of pushing the bound below 0.4% is not met: the campaign measured the rate instead of bounding
it. Two things contribute and are not separated here. (a) The bulk is wider than the locked
floor: the median normalized offset is 1.28 against 1.18 for a unit Rayleigh law, the
fresh-sample robust-median floor is 0.4917 arcsec against the locked 0.4356 (whose own 95%
bootstrap interval is 0.356 - 0.580), and at the legacy 0.5 arcsec floor the KS test no longer
rejects (p = 0.19) while 30 stars are still flagged. (b) A tail that no floor of this size
removes: 15 stars (1.2%) exceed 5 sigma at the locked floor and 14 still do at 0.5 arcsec. Five
of them have the windowed centroid 17 - 21 arcsec from the star, i.e. on another W3 source
inside the 60 arcsec cutout; ten more lie 3 - 7 arcsec away. Every flagged star has an AllWISE
catalog position within 0.2 arcsec of Gaia, `nb = 1` and `w3rchi2` between 0.83 and 1.27, so
the catalog columns stored here do not single them out; 23 of the 41 have W3 SNR below 10. The
1.2% rate above 5 sigma is of the same order as the one image-screen outlier among the 126
unWISE withheld stars (patch U04). What the off-centre W3 flux is (a background galaxy, an
artefact, a companion unseen by Gaia) is **not established**: no image was inspected. The result
re-tiers nothing: the IR completeness / false-positive bracket stays `illustrative_calibration`,
the IR channel stays out of the verified headline, the locked floor is unchanged, and the
synthetic drill-down grids keep their own (synthetic) false-alarm rates.

- **Surfaces.** `fermi-desk ir-drilldown` and `GET /api/infrared/drilldown` report the block
  as `results.large_n_control_campaign`, with `gate1_comparison` holding the table above (the
  Gate #1 column is the same kernel run on the locked Gate #1 withheld half). `GET /api/health`
  reports `large_n_control_sha256`, `large_n_control_data_tier`, `large_n_n_controls` and
  `large_n_false_alarm_3sigma`; `GET /api/queue` links the outcome to the completed job.

**HIP 1692 canonical distance (planning ruling, Milestone 2).** Gaia DR3 inverse
parallax (788.71 pc, ~1,176x EIRP_min) is canonical in `bl_692_targets.csv`; the
Bailer-Jones DR2 distance (752.61 pc, ~1,071x) is the historical Wlodarczyk-Sroka
et al. (2020) anchor in `data/adversary_claims/hip_1692.yaml`.

### 4.4 Action Queue & Run Receipt Schema (SQLite)
Every queued or executed job records:
- `job_id`, `tier` (`0_compute` | `1_archival`), `title`, `target_module`, `parameters_json`
- `expected_eig_bits` (with explicit prior specification), `est_cpu_seconds`, `est_reviewer_minutes`
- `status` (`open` | `claimed` | `completed` | `rejected`), `code_git_sha`, `rng_seed`, `output_sha256`, `created_at`
- `diagnostic_impact`, `diagnostic_priority` (Milestone 2.5 ruling): Tier-0 compute jobs keep
  `expected_eig_bits = 0.0` exactly (simulations add no sky photons) and instead state the
  model uncertainty or validity boundary they resolve (text computed from the job parameters)
  plus a rank among compute jobs (1 = first). Tier-1 archival jobs leave both NULL and are ranked
  by EIG bits/hr. `fermi-desk queue list` renders the two tiers as separate tables.

**Run receipt schema v5 (v0.2.1a; ratified in v0.2.1b).** Comparison receipts
carry `pointing_merge_policy` (default `reject_duplicate_pointing_group`), `merge_provenance`
(`null` unless a union merge happened), `background_field` (`null` unless merged: pinned
SHA-256, tier, clean `code_git_sha`, exact `N_bg`, de-duplication counters including
`suspected_unmatched_primary`, and the retrieved-vs-published scope) and
`held_out_extension_surveys`; `config.merge_policies`
is replaced by `config.pointing_merge_policy`. `results_sha256` still hashes the numerical
`results` block only, so every single-survey `v0.1.x` / `v0.2.0` hash is unchanged.

**Tier-1 completion by promoted artifact (v0.2.1b).** A Tier-1 archival job is never run by
the queue. When its opt-in script has promoted a SHA-256-pinned artifact that passes the full
offline verification, `fermi-desk queue seed` records the job `completed` with
`output_sha256` = the artifact's file hash and `code_git_sha` = the commit that built it. The
transition is non-destructive: only `open` / `claimed` rows move (a claim keeps its
`claimed_by`), and `expected_eig_bits` stays the registered prediction; the realized value is
linked evidence (`fermi-desk background-field`, `GET /api/queue`).

**Tier-1 completion of `wise_independent_control_fields` (v0.2.3a; ratified, ruling
v0.2.3-R4).** The same non-destructive rule: once the IR survey pins the
promoted large-N artifact, `fermi-desk queue seed` records the job `completed` with
`output_sha256` = the artifact's file hash and `code_git_sha` = the commit that queried the
archives. `expected_eig_bits` stays the registered 1.058 bits (the prediction for 200,000
control stars); the realized outcome is linked evidence in `GET /api/queue`
(`linked_evidence.large_n_control_campaign`, beside the unchanged Gate #1 small-sample
bounds) and in `fermi-desk ir-drilldown`. The job's `archival_script` is now
`scripts/run_wise_large_n_controls.py`.

### 4.5 Public-Host `--read-only` Contract (v0.2.3a; ratified, ruling v0.2.3-R5)
`fermi-desk serve --read-only` (required for any non-loopback `--host`) is the only supported
public deployment. In that mode:

1. **Seed allowlist.** `POST /api/compare`, `GET /api/infrared/drilldown` and
   `GET /api/adversary` answer only the seeds in `--allowed-seeds` (comma-separated;
   `create_app(allowed_seeds=...)`), default `(42,)`. Any other seed is HTTP `400`
   (`error: seed_not_allowed`) with the allowed seeds and the equivalent local CLI command.
   With `read_only=False` every valid seed is answered unless `--allowed-seeds` restricts them.
2. **Heavy-request guard.** `POST /api/compare` with `marginalize_lookback: true` **and**
   `pointing_merge_policy: union_targets_by_pointing` (~17 minutes uncached) is HTTP `400`
   (`error: heavy_request_refused`) with the local CLI command. Either option alone is served.
3. **Zero SQLite writes.** `GET /api/queue` opens an existing queue database through the SQLite
   URI `mode=ro`: no directory is created and no `CREATE TABLE`, `ALTER TABLE` or seeding is
   issued, so the file may be mode `0444` on a read-only volume. A missing, empty or outdated
   database is HTTP `503` (`error: queue_not_preseeded`) naming `fermi-desk queue seed`.
   `/api/queue/{job_id}/run` and `/replay` stay HTTP `403`, refused before any database access.
4. **Prewarm.** `--prewarm` (default off; on in the image) fills the seed-42 caches before the
   port opens: `/api/health` validation, the default `thin_disk_2d` comparison, the
   `finite_disk_3d` uniform comparison, `/api/radio/drilldown`, `/api/infrared/drilldown`,
   `/api/adversary` and (v0.2.3b) the `/api/queue` load, through the same read-only
   `mode=ro` store as the route (zero writes; a queue that was not pre-seeded is skipped
   and reported, not fatal) and (v0.3.0c) `/api/board`, a file read that is skipped the same
   way when the board was not prebuilt. `GET /api/health` reports `allowed_seeds`, `prewarmed` and,
   once promoted, `large_n_control_sha256`, `large_n_control_data_tier`, `large_n_n_controls` and
   `large_n_false_alarm_3sigma`.
5. **Packaging.** The multi-stage `Dockerfile` builds `web/dist` with Node, installs the locked
   Python environment with `uv`, runs `fermi-desk validate` (the image does not build if a
   pinned artifact drifted) and, since v0.3.0c, `fermi-desk queue rebuild` in place of
   `queue seed` (Section 4.6), sets `runs/queue.sqlite` and `runs/board.json` to `0444`
   and runs `uv run fermi-desk serve --host 0.0.0.0 --port 8000 --read-only --prewarm
   --static-dir web/dist` as a non-root user. `compose.yaml` runs it with a read-only root
   filesystem and a `/tmp` tmpfs.

Stated limits: the allowlist bounds the seed, not the other request options, so a cold
`marginalize_lookback` request (1 - 2.5 minutes) or a `finite_disk_3d` merged request (~66 s)
on an allowed seed is still computed on demand, and concurrent identical cold requests are not
de-duplicated; the app has no authentication or rate limiting, which belong to the reverse
proxy in front of it (`compose.yaml` states what to throttle).

**Ruling v0.2.3-R6 (runtime-only `FERMI_DESK_GIT_SHA`; ratified in v0.2.3b).** A container
has no git, so the image takes the release commit as a build argument
(`docker build --build-arg GIT_SHA=$(git rev-parse HEAD)`, exported as
`FERMI_DESK_GIT_SHA`). The variable is honoured in exactly one place: runtime serving in
`fermi_desk.api`, through `git_state(root, allow_env_fallback=True)`. There it supplies
`git_sha` / `git_head` of `GET /api/health`, the cache key, and the provenance stamped on
served `POST /api/compare`, `GET /api/infrared/drilldown` and `GET /api/adversary` payloads
whose engine receipt says `unknown`. Only a full 40- or 64-hex commit id is accepted; a
working checkout always wins; a `dirty` tree is never overwritten; `results_sha256` is
unaffected. The value is declared by the build, not re-derived.

Everywhere else `git_state(root)` is strictly git-backed and returns `unknown` when git
cannot answer, whatever the environment says: every receipt written by the CLI or the queue,
and every live-fetch / promotion script (`scripts/fetch_wlodarczyk_sroka_288k.py`,
`scripts/run_unwise_gate.py`, `scripts/run_wise_large_n_controls.py`,
`scripts/run_wise_fits_gate2.py`, `scripts/run_wise_control_experiment.py`). A clean-commit
gate can therefore be passed only by a clean live `.git` tree, never by a declaration.

### 4.6 `v0.3.0` Intake, Witness, Mission Registry & Ledger Contract (v0.3.0a – v0.3.0e; ratified at the `v0.3.0` release)
Implements `docs/V0_3_SPEC.md` Sections 2.2, 3, 4.2, 5, 6 and 7 under `src/fermi_desk/intake/`.
Importing the CLI loads no intake module, and `compare` and `ir-drilldown` load none either:
their digests are unchanged. Since v0.3.0c `fermi-desk validate` loads the strict intake
schemas, to verify the mission registry and the ledger (below). Rulings `v0.3.0-P1` to
`v0.3.0-P7` and `v0.3.0-M3-R1` to `v0.3.0-M3-R3` below, and the v0.3.0d, `v0.3.0e-prep` and
`v0.3.0e` additions, were ratified at the `v0.3.0` release (2026-12-10);
`docs/V0_3_SPEC.md` was brought in line with `v0.3.0-P1` to `v0.3.0-P7` in v0.3.0c.

**Pinned witness (`intake/drand.py`, `intake/witness.py`).** drand quicknet only: chain hash
`52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971`, scheme
`bls-unchained-g1-rfc9380`, genesis `1692803367`, period 3 s, public key pinned in code. The
witness round is the first round at least 1800 s after the GitHub server timestamp of the
trusted upstream push; no contributor-declared time enters the computation. The pulse's BLS
signature is verified for exactly that round and the randomness is `SHA-256(signature)`.

**7-field seed framing (`intake/sampler.py`).** With `frame(f1..fn) = u32be(len(f1)) || f1 ||
...`:

```text
seed = SHA-256(frame(protocol_version, job_id, assignment_id,   # ASCII
                     freeze_sha256, chain_hash,                 # 32 raw bytes each
                     u64be(round), verified_randomness))        # 8 bytes, 32 raw bytes
```

Golden vector (`fermi-desk/v0.3/p0`, `fixture`, `1`, 32 zero bytes, quicknet, round 42):
`d57eabdbc713c9bd819df562b0ac067869c90d344255e850073415989a324fe6`. Cones are drawn from
the canonical pool by a partial Fisher-Yates over a SHA-256 word stream (no NumPy generator).

**`JsonGuardPolicy` digest (`intake/json_guard.py`).** Every Data-Lane byte passes the bounded
streaming pre-parser before any parser. The audited P0 limits (file < 5,000,000 bytes, depth
16, 128 members per object, 16,384 elements per array, 100,000 values, 4,096-byte strings,
128-byte keys, 64-byte numbers, |exponent| <= 308, root object) have canonical-JSON SHA-256
`3e4c6aaaf3657ceab801a37dd6f337290480ff4483878f8a5689de560a321d5f`. Verdicts and receipts
carry this digest; a receipt made under another digest cannot be imported.

**Ratified rulings (`v0.3.0`).**

- **`v0.3.0-P1` (orthogonal ledger status).** `LedgerRecord` has no `outcome`. It carries
  `execution_status` (`completed | technical_failure | audit_pending | expired |
  withdrawn`), `scientific_outcome` (`qualified_null | qualified_failed_screen |
  positive_candidate | inconclusive | underpowered | not_applicable`), `evidence_status`
  (`offline_replayed | independently_retrieved | independent_confirmation | archive_drift`
  or `archive_audited(k/K)` with `0 <= k <= K`, `K >= 1`, canonical decimals) and
  `supersession` (`active`, `superseded_by:<record_id>` or `corrected_by:<record_id>`, never
  the record itself). `closes_job=true` requires `completed` **and** `qualified_null`
  **and** `qualified_null_controls_passed=true` **and** `active`. A `technical_failure`,
  `expired` or `withdrawn` run may report only `not_applicable`, `inconclusive` or
  `underpowered`. A qualified outcome requires passing controls, and the controls flag must
  equal the mechanical verdict in both directions.
- **`v0.3.0-P2` (base-branch binding).** A Data-Lane submission is accepted only if its
  `spec_sha256` and, for Tier-1, its `assignment_sha256` are the SHA-256 of the blobs
  committed on the base commit at `data/missions/<job_id>/spec.json` and
  `data/missions/<job_id>/assignment.json` (the registry root is configurable). A
  self-consistent envelope with its own witness therefore cannot fabricate
  `server_created_at_utc`. No file existed under `data/missions/` when this ruling was made
  (v0.3.0b); the registry was populated from v0.3.0c (below).
- **`v0.3.0-P3` (`assignment_id` is not `attempt_id`).** Seed field 3 is `assignment_id`, the
  identity of one sky draw, carried by `WitnessedAssignment`. `attempt_id` names one
  operator's run and lives on `ArtifactManifest`, `LedgerRecord`, the result payload and the
  path `artifacts/<job_id>/<attempt_id>/`. A reassigned operator gets a new `attempt_id` and
  reuses the same `assignment_id` and `assignment_sha256`. The seed bytes are unchanged.
  (`docs/V0_3_SPEC.md` Section 5.1 step 4 was corrected to `assignment_id` in v0.3.0c.)
- **`v0.3.0-P4` (fail-closed `QUERY_STATUS`).** A TAP reply passes transport iff (a) at least
  one explicit `QUERY_STATUS` `OK` is present, (b) every `QUERY_STATUS` present, before or
  after the table, is `OK`, (c) the VOTable stream closed cleanly, and (d) declared row
  count = `COUNT(*)` = decoded rows, with `MAXREC` unset or `>= COUNT(*) + 1`. This drops
  the v0.3.0a demand for a trailing `OK`, which a complete TAP reply does not carry.
- **`v0.3.0-P5` (release-qualified tables; science-value multiset).** `pinned_tables` holds
  typed `PinnedTableRef(service_id, table_name, release_tag)`. The `release_tag` must carry a
  version digit; `table_name` is `<release_tag>.<table>` (`gaiadr3.gaia_source`) or, on
  `irsa_tap` only, a flat `<release_tag>_<rest>` (`allwise_p3as_psd`). A bare `gaia_source`
  is rejected. Each cone receipt lists `precut_rows` (`source_id` plus archive-text science
  cells, never JSON numbers), a membership digest, a science-value digest over the sorted
  `(cone_id, source_id, cells)` rows, the distinct-source count and the join-multiplicity
  histogram. Reconciliation compares membership, per-source row counts and cells, so an
  equal-count ID swap, a dropped or duplicated join row, and an edited flux on an unchanged
  source id are each caught. Cells are compared as text: `1.5` and `1.50` differ.
- **`v0.3.0-P6` (contributor vs. verifier ledger authority).** `LedgerRecord` keeps all four
  Section 5.3 fields and every value, for verifier records and materialized boards. A
  *contributor* Data-Lane envelope is admitted only under these ceilings, enforced in the
  `controls` stage of `validate_envelope` and therefore by `fermi-desk validate
  --artifact-only`, by the Git gate, and again by the importer:
  - `evidence_status` is exactly `offline_replayed` for `0_compute`, and exactly
    `archive_audited(0/K)` for `1_archival`, where `K` is the number of cones in the verified
    draw. Any other label, `k > 0`, or another `K` is refused (`forged_evidence_status`):
    audit and confirmation credit is recorded by a verifier, never self-declared.
  - A `1_archival` contributor record has `closes_job=false` (`tier1_premature_close`): only
    a verifier-audited record may close a Tier-1 job. A `0_compute` `offline_replayed`
    qualified null with passing controls may still set `closes_job=true`.
  - `supersession` is `active` (`non_active_supersession`): an append-only record cannot
    arrive already superseded or corrected.

  Verifier-authored records never pass through `validate_envelope`; they are admitted under
  ruling `v0.3.0-P7`.
- **`v0.3.0-P7` (verifier admission; controlled findings; pinned trust root).** v0.3.0c.
  - *Controlled findings.* Every finding needs passing controls: `positive_candidate`
    requires `qualified_null_controls_passed=true`, exactly as `qualified_null` and
    `qualified_failed_screen` do, in the schema and against the mechanical verdict
    (`unqualified_outcome`). A `positive_candidate` never has `closes_job=true`, for a
    contributor or a verifier: promoting a candidate needs Methods-Lane review and an
    `independent_confirmation`.
  - *Role.* `LedgerRecord.author_role` is `contributor` (default) or `verifier`. The
    contributor gate (`validate_envelope`, hence `--artifact-only`, the Git gate and the
    contributor importer) refuses `author_role == "verifier"` (`forged_verifier_role`) and
    any `supersedes_record_id` / `subject_record_id` (`forged_record_reference`), on top of
    the `v0.3.0-P6` ceilings.
  - *Append-only supersession.* A ledger file is never edited. A record is superseded or
    corrected by a new verifier record naming it: `supersedes_record_id` plus
    `supersedes_as` (`superseded_by` | `corrected_by`); `subject_record_id` names the
    contributor record a verifier record is about. Both must exist on `main`, in the same
    job; a record is superseded at most once. The stored `supersession` of the earlier
    record stays `active`: its superseded state is derived (board, below).
  - *Admission* (`intake/verifier_admission.py`, `fermi-desk intake admit-verifier-record`).
    A local maintainer path with no pull request. The admission is
    `ledger/<record_id>.json` plus `artifacts/<job_id>/<verifier attempt_id>/audit_note.json`
    (and `verifier_requery.json` for an archive audit). Stages: `structure`, `json_guard`,
    `ledger`, `inventory`, `documents`, `append_only`, `mission_binding`, `subject`, `audit`,
    `authority`, `consumption`, all against the current tree of `main` (`B`).
  - *Authority.* `archive_audited(k/K)` is Tier-1 only; `K` is the number of drawn cones and
    `k` the number of them the verifier's re-query covers with a complete transfer. The
    audit is **recomputed** at admission by `reconcile.reconcile_archival_submission` from
    the re-query and the contributor's submission on `B`; no declared report is trusted.
    `closes_job=true` is admitted only for `archive_audited(K/K)` on a `qualified_null`
    whose recomputed 100%-cone audit is qualified-null eligible. `independent_confirmation`,
    `independently_retrieved`, `archive_drift` and a verifier's `offline_replayed` never
    close a job, and neither does a non-`active` record. A verifier never originates a
    finding: a `qualified_*` or `positive_candidate` outcome must be the subject's own.
  - *Receipt and import.* `T = B^{tree} + admitted blobs` is built in the private bare
    repository; a `VerifierAdmissionReceipt` binding `B`, `B^{tree}`, `T`, the inventory, the
    record, its subject, the mission digests and every stage is signed with the maintainer's
    Ed25519 key under its own domain tag
    (`fermi-desk/v0.3/p1/verifier-admission-signature`) and must verify under the trust
    root; then one commit with sole parent `B` and tree `T` is created and published by a
    non-force push. A `main` that moved raises `StaleBaseError`.
  - *Trust root.* `fermi-desk intake keygen --private-out --public-out` writes the public key
    as one line `ed25519:<64 lower-case hex>` and refuses to write the private seed inside
    any Git work tree; neither file is overwritten. `import-receipt` and
    `admit-verifier-record` read the verifying key from `--verifying-key` (alias
    `--trust-root`), default `data/intake/trust_root.pub`, and fail closed while that file
    does not exist. No key pair and no `trust_root.pub` is committed by v0.3.0c.
    `.gitignore` blocks `*.ed25519`, `*.pem`, `*signing*.key` and `intake_private*`.
  - *OpenPGP.* `--gpg-sign` / `-S` (with `--gpg-key-id`, `--gpg-program`) is passed to
    `git commit-tree -S[<key id>]` for a `main` whose rules require signed commits. It is
    additional to, never instead of, the Ed25519 receipt signature.

**Git immutable-tree reconstruction rule (`intake/git_gate.py`).** A pull request is read only
through the GitHub Git Database API (pull, ref, commits, trees, blobs), by OID. The gate
walks the subtrees that differ between `B^{tree}` and `H^{tree}`; every difference must be a
new `100644` blob, or a directory holding one, at `artifacts/<job_id>/<attempt_id>/...` or
`ledger/<record_id>.json`, with a name safe against every sibling on `B`. Every tree listing
used is verified by recomputing its SHA-1 tree OID; a truncated recursive listing is
discarded and re-read non-recursively with the `recursive` parameter omitted. Each blob's
Git OID is recomputed from its bytes. The root tree is then rebuilt from `B`'s listings plus
only the admitted blobs, and **the rebuilt root tree OID must equal `H^{tree}`**. Budgets:
100,000 logical entries (charged per path), 128 tree reads, 8 MiB per tree response, 32 MiB
of tree traffic, 32 files, 4,999,999 bytes per blob, 12 MiB in total, 4 directory levels.

**Receipt and trust root (`intake/receipt.py`).** A receipt binds the repository ids, PR
number, `B`, `B^{tree}`, `H`, `H^{tree}`, the admitted inventory and its digest, the logical
keys, `spec_sha256`, `assignment_sha256`, the JSON policy digest, the workflow run and every
stage disposition. Canonical bytes are sorted-key, compact JSON. Signatures are Ed25519 over
a fixed domain tag plus the canonical bytes; the verifying key is supplied by the caller and
is never read from the receipt bundle.

**Single-parent exact-tree import rule (`intake/importer.py`).** Only a signed, accepted
receipt can be imported. In a private bare repository with ambient Git configuration, hooks,
filters, line-ending conversion, LFS, replace refs and submodules disabled, the importer
re-verifies the signature and every blob, re-runs the envelope validator, builds
`T = B^{tree} + admitted blobs`, requires `T == H^{tree}`, and creates one commit `I` with
**sole parent `B` and tree `T`**. `H` and the fork's history are never fetched. `I` is
published only by a non-force push while `refs/heads/main == B`; otherwise the import fails
with `StaleBaseError` and the submission is re-validated against the new base.

**Owner-dispatched workflow (`.github/workflows/validate-data-v03.yml`).** Trigger:
`repository_dispatch` of type `validate-data-v03` only. Permissions: `contents: read`,
`pull-requests: read`. It checks out `github.sha` with a SHA-pinned action and
`persist-credentials: false`, runs `fermi-desk intake verify-tree`, and uploads an unsigned
receipt. It holds no secret and no signing key; the owner signs after re-verifying locally.

**Push witness (`.github/workflows/witness-main-push.yml`, v0.3.0c).** The only other
workflow. Trigger: `push` to `main` and nothing else (no pull request trigger, no manual
dispatch). `permissions: {}`: no token scope, no secret, no checkout, no action, no artifact.
Its one step prints `GITHUB_REPOSITORY`, `GITHUB_REF`, `GITHUB_SHA`, `GITHUB_RUN_ID` and
`GITHUB_RUN_ATTEMPT` from the default environment. It exists so that every push to `main`
has a GitHub Actions run whose server-side record (`event: push`, `head_branch: main`,
`head_sha`, `created_at`, `run_attempt: 1`) is the time witness
`fermi-desk intake stamp-assignment` reads; the evidence is GitHub's run record, not the
job's output. `tests/test_v03_workflow.py` audits both workflows statically and pins the
repository to exactly these two.

**Stage 6 no-egress container (v0.3.0c).** After the gate has verified the immutable tree and
blobs on `B`, it stages the receipt and writes the admitted blobs to a directory with every
write permission removed. An image is built from the checked-out base commit `B`
(`docker/intake-validator.Dockerfile`: this repository's code and locked dependencies only)
and run as
`docker run --rm --network=none --read-only --memory=1g --cpus=2 --pids-limit=64
--cap-drop=ALL --security-opt=no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=64m`
under a 300 s kill timer, as an unprivileged user, with the blobs as its one read-only mount
and no environment variable, token or secret passed in. It prints the verdict of
`fermi-desk validate --json --artifact-only`. `fermi-desk intake confirm-consumption` then
requires that verdict to pass under the same JSON policy, to have consumed every file, and to
list exactly the receipt's paths and SHA-256 digests; only then is the unsigned receipt
emitted. A refusal by the gate is emitted at once (it admits nothing); a timeout, an
out-of-memory kill or a missing verdict emits no receipt.

**Mission registry (`data/missions/`, `intake/missions.py`).** Exactly:

```text
data/missions/<job_id>/spec.json         frozen Phase-0 spec (every mission)
data/missions/<job_id>/assignment.json   witnessed assignment (Tier-1, once drawn)
```

Nothing else may sit in a mission directory. The spec's raw bytes are the freeze
(`spec_sha256`; for Tier-1 the `freeze_sha256` of the seed), so both files are marked
`-text` in `.gitattributes` and are never re-serialised. Every file passes the bounded JSON
guard and the strict `Phase0MissionSpec` / `WitnessedAssignment` models; a committed
assignment is re-verified end to end (round, BLS signature, seed, draw).
`fermi-desk validate` checks every mission (`mission_registry`, `mission:<job_id>`), every
artifact a spec pins by SHA-256, the ledger (`ledger`) and `CITATION.cff`
(`citation:CITATION.cff`: CFF 1.2.0, the package version, the canonical repository URL, exactly
the Zenodo Concept DOI `10.5281/zenodo.25074921` since `v0.3.3`, and no root `.zenodo.json`).

`Phase0MissionSpec` gained optional blocks, absent from a spec that does not use them:
`title`, `question`; `compute_grid` (Tier-0: engine, cells, decision rule, recorded fields);
`adql_service_id`, `service_endpoints`, `science_columns`, `auxiliary_queries` and
`image_centroid_protocol` (Tier-1). When a spec binds its templates to services, every
pinned table must be used by a template of its own service. Result payloads gained the
matching optional blocks `ComputeReceipt.grid` and `ArchivalSubmission.w3_centroid`, each
required exactly when the spec freezes its counterpart. The validator re-derives every
declared number of either block from the recorded cells or stars, and with passing controls
the record's `scientific_outcome` must be the outcome of the spec's frozen decision rule
(`outcome_decision_mismatch`).

- *Pilot Mission 1, `finite_disk_prior_sensitivity_grid`* (Tier-0, Data Lane, offline). 10
  cells of `finite_disk_3d`, `flat_probability`, `verified_channels_only`, lookback
  marginalised over 16 Gauss-Legendre nodes in `ln T`, `n_mc` 20000, seed 42: `R_gal` in
  {12, 15, 20} kpc x {uniform, exponential} at the canonical `T` prior, and the `T` priors
  [5e-5, 1e-3] and [2e-5, 5e-2] Gyr x the two profiles at `R_gal` = 15 kpc. Per cell:
  `earth_unreached`, `radio`, `headline_log10_bf` (their sum), `results_sha256`,
  `local_approx_status`. Controls: the operator's replay of every cell must reproduce its
  `results_sha256` (10 of 10). Decision: `qualified_null` iff
  `max |headline_log10_bf| < 0.5` over the 10 cells, else `qualified_failed_screen`. The
  queue job (`expected_eig_bits = 0.0`, `diagnostic_priority` 5) takes its parameters from
  the spec, and a cell's digest is that of a plain `score_hypotheses` call with the same
  inputs: the registry default `R_gal` is overridden and the lookback prior bounds are set
  on a re-validated copy of the registry, with no engine switch.
- *Pilot Mission 2, `wise_low_latitude_crowding_boundary`* (Tier-1, Data Lane; frozen Phase-0
  spec, assignment pending). Option A per ruling `v0.2.3-R1`: the frozen Gate #1
  Gaussian-windowed W3 centroid on 60 arcsec AllWISE Atlas cutouts against Gaia DR3 positions
  propagated to 2010.5, at the locked floor of `wise_sigma_sys_control.json` (pinned by
  SHA-256, never refitted). 6 cones of 2 deg radius are drawn from the 82-cone canonical pool
  `wise-low-latitude-pool-v1` (`models/wise_low_latitude.py`: Fibonacci lattice, each cone
  wholly inside 10 deg < |b| < 30 deg, clear of LMC / SMC / M31, >= 12 deg apart, >= 6 deg
  from every Gate #1, unWISE and large-N patch centre); at most 24 isolated M dwarfs per cone
  (144 in total) under the Gate #1 cuts, in an order keyed by the witnessed seed. Pinned
  tables: `ari_gaia_tap` / `gaiadr3.gaia_source` and `gaiadr3.allwise_best_neighbour`
  (`gaiadr3`), `irsa_tap` / `allwise_p3as_psd` (`allwise_p3as`: ruling `v0.3.0-P5` requires
  a version digit in a release tag, so the bare `allwise` is not admissible). JSON only, no
  FITS in Git: per cone the complete pre-cut Gaia multiset; per star `coadd_id`, cutout
  SHA-256, the propagated position, the measured centroid, its offset and the AllWISE
  catalog offset (audit column). Controls: one synthetic pipeline-liveness injection per
  measured star (`synthetic_proxy`), at least 96 injected and 90% recovered; at least 96
  stars measured. The injection is the whole source displaced 6 arcsec (displaced flux
  fraction 1, no host component: not a blend model) on an Atlas-scale stamp whose Gaussian
  PSF FWHM is the 13.69 arcsec measured in Gate #2 (`wise_fits_gate2_withheld.json`, pinned
  by SHA-256), judged by the mission's own unretuned screen
  (`sigma_stat = 6.5 arcsec / (2.355 SNR)`; 3-sigma cutoff 1.91 arcsec at SNR 8, 1.57 arcsec
  at SNR 20). Methods audit (4,000 white-noise stamps per SNR): recovery 98.5% / 99.9% /
  100% at SNR 8 / 12 / 20; the 3 arcsec displacement of the v0.2.3 rehearsal reaches only
  84% at SNR 8 on such a stamp, below the 90% floor, and was replaced before the spec
  reached `main`. With no displacement the same stamps trip the screen 52% to 9% of the
  time, so the control tests liveness and never calibrates a false-alarm rate. The queue's
  `expected_eig_bits = 0.0019` is the registered illustrative `I(C;K)` formula of ruling
  `v0.2.3-R4` at `n = 144`, not a forecast of this measurement. Decision at 3 sigma, on exact 95% Clopper-Pearson intervals:
  `qualified_failed_screen` iff the measured lower bound exceeds the upper bound of the
  locked baseline 41/1,248, else `qualified_null`. `fermi-desk intake stamp-assignment`
  writes the assignment from the push witness and the drand pulse.

**Append-only ledger and atomic rebuild (`ledger/`, `intake/ledger.py`).** `ledger/` holds one
immutable `<record_id>.json` per attempt (`ledger/.gitkeep` until the first). Loading checks
each file (JSON guard, `LedgerRecord`, name), its artifact inventory against the tree, and
reference integrity (targets exist, in the same job; only a verifier record supersedes or
names a subject; at most one superseder; no cycle). A job is completed when an active record
with `closes_job=true` meets its authority: Tier-0, a contributor's `offline_replayed` record;
Tier-1, a verifier's `archive_audited(K/K)` record with `K` the number of drawn cones; in both
cases carrying the digests of the spec and assignment registered now. Any other closing claim
stays on the board with the reason and closes nothing.

`fermi-desk queue rebuild` reads the mission registry, the ledger and the built-in jobs,
verifies all of them, and only then writes `runs/board.json` and `runs/queue.sqlite`, each to
a temporary file beside its destination moved into place with `os.replace`. Both carry the
same `as_of_commit` (strictly git-backed through `git_state(root)`, ruling `v0.2.3-R6`:
`dirty` for a modified tree, `unknown` without git) and `generated_at_utc`; the database
repeats them and the board's SHA-256 in a `board_meta` table. The database is built from
empty: local claims and runs are not carried over. The image runs it at build time and sets
both files to `0444`.

**Typed queue and board (`api.py`).** `GET /api/queue` keeps every earlier key and adds per
job `lane`, `mission_registered`, `spec_sha256`, `assignment_sha256`, `assignment_status`,
`evidence_status`, `closed_by_record_id`, `issue_url` (`null` until a canonical issue is
recorded; `issue_title` and `issue_search_url` are given instead), `as_of_commit`,
`cli_invocation` and `cli_steps`: objects `{step, executable, verb[], args{}, inputs[]}`,
never a shell string. `GET /api/board` returns `runs/board.json` with `source` and
`queue_consistent`. Neither route writes: a read-only server answers HTTP `503`
(`board_not_prebuilt`) without a prebuilt board, and a read-write server assembles the same
document in memory. A board stamped `unknown` is served with the commit declared through
`FERMI_DESK_GIT_SHA` (the file keeps `unknown`). `serve --prewarm` warms `/api/board` after
`/api/queue`.

**Registry state after `v0.3.0c-witness` (`969ae48`).** That commit pinned the maintainer's
Ed25519 trust root (`data/intake/trust_root.pub`, one `ed25519:<64 hex>` line, `-text` in
`.gitattributes` since v0.3.0d) and committed Pilot Mission 2's witnessed assignment
(`data/missions/wise_low_latitude_crowding_boundary/assignment.json`: `m2-001`, drand
quicknet round `34385204`, 6 cones, SHA-256 `dd24bcef9d537db5...`). Statements above that no
trust root is committed and that Mission 2's assignment is pending describe v0.3.0c before
that commit. The spec bytes (`c3fad9d76514cd9f...`) are unchanged: they are the freeze the
draw is bound to.

**v0.3.0d additions (ratified at `v0.3.0`; additive, no key removed or renamed).** The job contract
(`GET /api/queue` rows, board `jobs` and `missions`) also carries the witnessed draw:
`assignment_id`, `drand_round` and `n_assigned_cones` (`null` without a registered
assignment). A registered assignment was re-verified end to end when the registry was loaded,
so `assignment_status: witnessed` means the BLS signature and the cone re-draw held then. Each
board `ledger` row also carries `tier`, `output_sha256` (the compute receipt's digest, or the
file SHA-256 of the archival submission; `null` for an attempt with no result payload),
`referenced_by` (`[{record_id, relation}]` with relation `subject_of`, `superseded_by` or
`corrected_by`: the later verifier records that name it) and `credit_roles`. CRediT roles are
**derived**, never self-declared: a contributor's Tier-0 record is `Investigation`, a
contributor's Tier-1 record `Investigation` + `Data Curation`, a verifier's record
`Validation`; `Methodology` and `Software` belong to Methods-Lane pull requests, which have
no ledger record. The ledger schema holds no ORCID and no downstream-mission reuse link yet.

**Pilot Mission 2 runner (`scripts/run_wise_low_latitude.py`, v0.3.0d).** The queue job's
`archival_script`; the frozen `spec.json` and the witnessed `assignment.json` are read, pinned
by digest in the script, and never edited. One pipeline serves three exclusive modes:
`--dry-run` (offline; a seeded in-memory `synthetic_proxy` archive answers the exact requests
the live run sends, so VOTable decoding, the `QUERY_STATUS` / `COUNT(*)` rule, the cuts, the
seeded order, the cap and the measurement run as they do live; the contributor envelope and a
verifier admission are assembled and validated in a temporary directory outside the tree),
`--fetch` (contributor: writes `runs/submissions/<job_id>/<attempt_id>/envelope/` and
`PR_HANDOFF.md`) and `--verify-requery` (verifier: a from-scratch re-query and replay in a
separate cache; writes `verifier_requery.json` and, with a subject record, the audit note and
the verifier's ledger record in the admission layout). Transport rules it implements: a
`COUNT(*)` twin of each frozen cone query is derived mechanically (select list replaced,
`ORDER BY` removed); TABLEDATA VOTables only, with an explicit `MAXREC` of 16,384;
`declared_row_count` is the TABLE's `nrows` when the service writes one, otherwise the number
of `<TR>` elements in the stream; a cone transfer that fails ruling `v0.3.0-P4` ends the
attempt with a rowless receipt for that cone and no later cone queried. Section 5.2 of
`docs/V0_3_SPEC.md` is enforced by one client: one request in flight per endpoint, at least
1 s apart, at most 2 retries with seeded jitter that honour `Retry-After`, no retry of a
refusal (HTTP 403 and other non-429 4xx), and a breaker that opens after 3 consecutive
failed attempts and then sends nothing. Raw replies and FITS cutouts stay in a gitignored
cache under `data/cache/` with a SHA-256 manifest, bound to one (spec, assignment, role).
The live modes were not exercised against the archives in v0.3.0d.

**`v0.3.0e-prep` additions (ratified at `v0.3.0`; Pilot Mission 3, Part A; offline only).** Mission
`gaia_dr4_bl692_astrometric_audit` (`data/missions/`, spec SHA-256 `c33e24367b000e45...`)
asks whether the distances of the 692 Breakthrough Listen primaries survive Gaia DR4. It is
the first **fixed-catalog** mission: a Tier-1 archival job in the **Methods Lane**.

- *Schema.* `Phase0MissionSpec` gains one optional block, `fixed_catalog`
  (`catalog_input_id`, `n_targets`, SHA-256 `pinned_inputs`, `primary_service_id`,
  `mirror_service_ids`, `absent_tables`, `schema_probe_adql`, `queries`, `rules`,
  `sentinels`, `transport`, `output_path`, `output_data_tier`, `output_max_bytes`). A spec
  that carries it
  must be `tier: 1_archival` and `lane: methods` with `sky_mask: null`, `max_cones: 0` and
  `adql_template: null`; it has no witnessed assignment (`assignment_status:
  not_applicable`), `fermi-desk intake stamp-assignment` refuses it, `fermi-desk queue claim`
  explains that there is nothing to claim, and its typed `cli_steps` hold the `show` step
  only. Every rule for a spec without the block (every `lane: data` mission) is unchanged.
  Each query is `by_id`, `by_cone` or `full_table`; `TOP` is refused; its `table_names` must
  be exactly the tables after `FROM` / `JOIN` and all of them pinned on the primary service.
  `sentinels` pre-registers the targets the audit reports by name, each with a role
  (`dr3_distance_reference`, `two_parameter_dr3`, `dr3_id_legacy_fallback`) and, for the
  first two roles, its Gaia DR3 id as a decimal string. This mission freezes eight: HIP 1692
  (reference), HIP 34104 and HIP 77349 (two-parameter DR3 primaries; the spec supplies the
  DR3 ids the locked catalog does not carry) and the five DR3-id legacy-fallback rows
  HIP 14669, 28614, 36850, 76603 and 77052. They are spec data on purpose: no target name
  appears in `models/` (Law 2, `test_no_hypothesis_specific_branches_in_kernels`), the kernel
  takes them as an input, checks each against the locked catalog row and applies the same
  rules to every target.
- *Kernel* (`models/gaia_dr4_audit.py`, rule version `gaia-dr4-bl692-audit-v1`; pure, no
  file or network access). Identity ladder: **A**, the `gaiadr4.dr3_neighbourhood` bridge for
  the 524 Gaia DR3 ids (522 from the locked catalog plus the two two-parameter DR3
  primaries the spec's `sentinels` supply), every edge kept, `angular_distance` read as **mas**, topology named
  (`one_to_one`, `split`, `merge`, `split_and_merge`, `disappeared`), exactly one
  `probable_match` edge required; **B**, for a target Stage A did not resolve, every DR4
  source of a 60 arcsec cone (180 arcsec once more if unmatched) back-propagated from its own
  `ref_epoch` to J2000.0 by proper motion and matched within 3 arcsec and 4 mag of the
  catalog `V`; **C**, `gaiadr4.bright_source_astrometry` by id link, or by position for
  `V <= 4.5`. An ambiguity is reported, never resolved by a later stage. The 14 pinned
  pointing corrections (ruling `v0.2.1-R5`) are applied in memory before any match. Distance:
  `1000 / parallax` when `parallax > 0` and the unrounded `parallax / parallax_error >= 5`,
  otherwise the pinned legacy distance (`legacy_fallback`); the basis layer is declared by
  row presence (consolidated `gaia_source`, else core `all_source_astrometry`, else bright);
  `tentative_parallax_bias` only feeds a separate sensitivity column. EIRP ratio
  `(d_DR4 / d_baseline)^2`; a major shift is a ratio `>= 2` or `<= 1/2`, a HIP 1692-class
  jump `>= 10` or `<= 1/10`. `outcome_class`: `unchanged`, `measurement_shift`,
  `model_change_nss`, `origin_change_consolidated_vs_core`, `first_gaia_parallax`,
  `no_usable_parallax`, `ambiguous_match`, `unmatched`. Decision rule: `inconclusive` if
  fewer than 400 Stage A identities, or fewer than 90% of them, lie within 3 arcsec of the
  catalog position at J2000.0 (the known-identity position control; nothing is injected);
  `underpowered` below 554 established identities or 414 evaluable DR3-parallax baselines;
  otherwise `qualified_null` with no major shift among them and `qualified_failed_screen`
  with at least one. Every 64-bit identifier is an exact decimal string from the VOTable
  cell to the overlay; an `int` or `float` id is a schema error.
- *Overlay* (`GaiaDr4Bl692OverlayFile`, `data/catalogs/bl_692_gaia_dr4_overlay.json`,
  `reproduced_archive`; **not written in this milestone**). A non-destructive overlay pinned
  on the survey by `gaia_dr4_overlay_path` / `gaia_dr4_overlay_sha256`. `fermi-desk validate`
  row `gaia_dr4_overlay_promotion` passes with a note while no survey pins it and otherwise
  enforces: SHA-256, strict schema, a clean 40-hex `code_git_sha`, 692 distinct targets in
  catalog order, every query batch `ok` under ruling `v0.3.0-P4` with
  `maxrec == count_star + 1`, per-target inputs equal to the locked catalog row (with the 14
  corrections), and a full offline recomputation of every derived value and of
  `content_sha256` from the stored per-target inputs. No likelihood reads the overlay.
- *Runner* (`scripts/run_gaia_dr4_bl692_audit.py`, the job's `archival_script`; `/api/queue`
  offers `--dry-run` only). Modes `--dry-run`, `--fetch [--max-batches N]`,
  `--verify-mirror --candidate <path>`, `--promote-from <path>`. Every query is one
  asynchronous TAP job (`POST /async` with `PHASE=RUN`, poll `/phase`, `GET
  /results/result`, `DELETE`), one job at a time per endpoint, after a `COUNT(*)` of the same
  `FROM` / `WHERE`, with `MAXREC = COUNT(*) + 1` and never `TOP`; batches of at most 100 ids
  or 20 cones, bisected above 25,000 rows or on a job timeout; at least 1.5 s between
  requests, at most 2 retries with seeded jitter honouring `Retry-After` on 429 / 5xx, none
  on another 4xx, and a breaker after 3 consecutive failed batches. A schema probe of
  `TAP_SCHEMA` runs first and stops the run if a pinned table or column is not published.
  Primary `esa_gaia_tap`, mirror `aip_gaia_tap`; an ESA login is taken only from
  `GAIA_ARCHIVE_USER` / `GAIA_ARCHIVE_PASSWORD` and recorded only as `authenticated`.
  `--promote-from` refuses a dirty or unknown commit, anything but 692 distinct targets, a
  failed batch, any `OVERFLOW`, more than the spec's `output_max_bytes` (4,999,999), and a
  document that fails the offline recomputation; it prints the SHA-256 pin and edits no
  survey file.
- *Queue.* A ninth built-in job (Tier-1, `mission: true`). Its EIG is registered as 0 bits
  with an explicit basis: no prior over DR3 to DR4 parallax revisions exists in the registry.

No live query was sent in `v0.3.0e-prep`: the dry run and every test use a seeded in-memory
`synthetic_proxy` TAP service that answers the exact frozen ADQL. The live fetch, the mirror
verification, the promotion and any UI wiring belong to Part B.

**Pilot Mission 3 rulings (`v0.3.0-M3-R1` recorded with Part A, `R2` / `R3` with Part B;
ratified at `v0.3.0`).**

- **`v0.3.0-M3-R1` (fixed-catalog Methods-Lane audit; shipped in `v0.3.0e-prep`).**
  `gaia_dr4_bl692_astrometric_audit` is a Tier-1 archival audit of a fixed target list in the
  Methods Lane, not a witnessed Data-Lane draw. Its output is a non-destructive pinned overlay:
  `data/catalogs/bl_692_targets.csv` (`c299d61d...`) stays byte-identical and no likelihood
  reads the overlay. The named targets are pre-registered as data in the frozen `spec.json`
  (`fixed_catalog.sentinels`, eight with roles), never in `models/` (Law 2). The frozen
  decision thresholds are 80% coverage (at least 554 of 692 established identities and at
  least 414 of the 517 Gaia DR3-parallax baselines evaluable) and a known-identity position
  control of at least 400 Stage A identities with at least 90% of them within 3 arcsec at
  J2000.0. The job's EIG is registered as `0.0` bits: no prior over DR3 to DR4 parallax
  revisions exists in the registry, so the 0 is the absence of a registered forecast, not a
  sky-photon forecast that nothing changes.
- **`v0.3.0-M3-R2` (bounded retry of a full archive job queue; shipped in `v0.3.0e-prep2`).**
  Gaia@AIP (Daiquiri) answers HTTP 400 with a body containing `Too many active jobs` when its
  anonymous asynchronous job queue is full. That one reply is saturation, not a refused
  query: it is retried under exactly the limits of HTTP 429 / 5xx (at most 2 retries with
  seeded jitter, at least 1.5 s spacing, and the batch counts toward the 3-failure circuit
  breaker once retries are exhausted), and every retry is written to the run receipt with
  `reason: "queue_full"`. Every other non-429 4xx (HTTP 400 with any other body, 401, 403,
  404, ...) is still refused on the first attempt and never retried. The same hotfix reads
  a null 64-bit id cell written as the text `0` (Gaia@AIP) as null at the archive boundary
  only (`archive_optional_id`), treats a `source_id` of `0` with every other column null as
  a LEFT JOIN miss and refuses it beside populated columns; a stored overlay holds positive
  decimal-string ids or null, never `0`.
- **`v0.3.0-M3-R3` (mirror-independent documents; shipped in `v0.3.0e-prep3`).** Three rules
  make the two mirrors' documents comparable byte for byte:
  1. *Boolean flags normalized at the archive boundary.* The VOTable `boolean` columns
     `BOOL_FLAG_COLUMNS` (`unreliable_astrometry`, `in_gaia_source`, `duplicated_source`,
     `has_epoch_astrometry`: six layer fields) are spelled `T` / `F` by ESA and
     `true` / `false` by Gaia@AIP. `archive_optional_bool_flag` maps exactly those four
     spellings (and an empty cell to null) and refuses anything else; it is used on raw
     archive cells only. A stored overlay accepts only the canonical `"true"` / `"false"`
     strings (`_BoolFlagText`), never a JSON boolean or `T` / `F`.
  2. *Total canonical order of NSS rows.* A target's `gaiadr4.nss_*` rows are stored sorted
     by `NSS_ORDER_FIELDS` (every field of a row, a null before any value), so the order a
     mirror returns rows in never reaches a record; a record holding them in any other order
     is refused.
  3. *Mirror diff over data queries.* `mirror_diff()` compares summed row counts per query
     over the 11 data queries only and excludes `schema_probe` (a mirror may publish tables
     the audit never reads: Gaia@AIP served 130 `gaiadr4` tables and ESA 120 on 2026-12-09).
     The schema check stays fail-closed without it: the probe refuses a run whose mirror lacks
     a pinned table or column before any science query, and the two documents'
     `pinned_tables` must be the same list (a mismatch counts as a batch-count difference).

**`v0.3.0e` additions (Pilot Mission 3, Part B; offline; ratified at `v0.3.0`).** The
overlay promoted from the live run is pinned and wired into the desk. No archive was queried
in Part B.

- *Promoted overlay provenance.* `data/catalogs/bl_692_gaia_dr4_overlay.json`
  (`reproduced_archive`, 4,165,265 bytes < 5 MB), file SHA-256
  `51ff0873e48292e29c87c29f48897a80b7df891302828a2c5c295549fb035fa1`, `content_sha256`
  `3a3d7ba0e8b7d73de739133cb2c7ceb96a3164be5c74446b9f9bfe14c27a0977`, built at commit
  `71ac39c5feb5c1bf117e0010a2c59f8ed7a5d03e` (`v0.3.0e-prep3`), archive window
  2026-12-03T01:59:22Z .. 19:22:09Z, 74 query batches. *Verified mirror-role swap:* the
  run's `primary_mirror` is `aip_gaia_tap` and its `verifier_mirror` `esa_gaia_tap`, because
  the ESA Gaia TAP service was under release load on Days 1–2 after the Gaia DR4 release (the
  frozen spec names `esa_gaia_tap` primary and `aip_gaia_tap` mirror; the schema accepts
  either pinned mirror as the run's primary and requires the verifier to be the other). The
  ESA re-query verified the AIP run: `identical: true`, with 0 differences across all 692
  targets. Embedded
  `mirror_verification`: `identical: true` over 692 targets with 0 identity / 0 astrometry
  / 0 batch-count differences, `report_sha256`
  `d87561792acbbee451705676621dc94242f3cf52914079d49eccc73e14c7d898`,
  `subject_content_sha256`
  `5f05add395065e8a72774f77eacbc7434acebb63f4e78f7d905251a643578d0f`, verified
  2026-12-09T17:19:17Z. Pinned on `bl_enriquez_2017_692` by `gaia_dr4_overlay_path` /
  `gaia_dr4_overlay_sha256`; `catalog_path`, `catalog_sha256`, the locked catalog and every
  likelihood and sensitivity parameter are unchanged, and the canonical `compare` and
  `ir-drilldown` `results_sha256` are byte-identical.
- *Mechanical result (frozen rule `gaia-dr4-bl692-audit-v1`): `qualified_null`*, controls
  passed (position control 478/479). 692 distinct targets (14 corrected pointings in
  memory), 524 DR3 ids bridged; identity matched 618 (479 Stage A, 139 Stage B) / ambiguous
  57 / unmatched 17; 584 DR4 inverse-parallax distances (+109 first Gaia parallaxes) / 108
  legacy fallback; 206 NSS rows across 139 targets. DR3-parallax baseline (517 targets, 475
  with a DR4 distance): 0 major EIRP shifts, 0 HIP 1692-class. Legacy-distance baseline (175
  targets, 109 with a DR4 distance): 3 major EIRP shifts, 1 HIP 1692-class. The overlay is
  still read by no likelihood.
- *Strict offline verification.* `gaia_dr4_overlay_promotion` now also checks the embedded
  mirror verification (`registry.verify_gaia_dr4_mirror_verification`), failing closed on:
  half a verification, a verifier equal to the primary or not a pinned mirror,
  `identical != true`, any non-zero difference count, `n_targets_compared` not the overlay's
  target count (692), a `report_sha256` or `subject_content_sha256` that is not 64-hex, and a
  `subject_content_sha256` that is not the content digest of this very document with
  `verifier_mirror` / `mirror_verification` null (a verification cannot be transplanted from
  another candidate). The schema adds the `n_targets_compared` check for a promoted overlay.
- *Queue and board.* `queue seed` completes `gaia_dr4_bl692_astrometric_audit` from the
  verified overlay (non-destructive; `output_sha256` = the file SHA-256, `code_git_sha` =
  the building commit, no seed); the registered `expected_eig_bits = 0` is kept. The realized
  decision, control and mirror parity are served as the job's `linked_evidence` on
  `/api/queue` (`kind: gaia_dr4_astrometric_audit`) and `commands.report` names
  `fermi-desk gaia-dr4-audit`; `commands.script` still offers `--dry-run` only. A fixed-catalog
  mission has no ledger record by construction, so its board card is completed by its queue
  row (`completed_by: "pinned_artifact"`, `artifact_completion`, `artifact_evidence`); counts
  add `missions_closed_by_ledger` and `missions_completed_by_artifact`, and
  `missions_completed` is their sum.
- *Read-only surfaces.* `inference/gaia_dr4_summary.py` (pure; no target named in code)
  reorganizes the verified overlay; `GET /api/radio/gaia-dr4` serves it (prewarmed) and
  `fermi-desk gaia-dr4-audit [--json]` prints it; `/api/health` adds the overlay path,
  SHA-256, tier, decision and mirror status. Two display diagnostics are labelled as such and
  change no stored value: RUWE > 1.4 (with no NSS solution it raises a mandatory high-RUWE
  binary caveat) and the |V - G| spread over the DR4-distance targets (max 2.07 mag; the
  frozen Stage B tolerance is 4 mag). `/api/compare`, `/api/infrared/drilldown` and
  `/api/radio/drilldown` payloads are unchanged.

### 4.7 `v0.5.0` Multi-Survey Radio, Per-Beam Sensitivity Ledger & Commensal Unlock Contract (`v0.5.0a` – `v0.5.0b`; ratified at the `v0.5.0` release)
Implements the shared multi-survey radio core specified in
`docs/V0_5_MULTI_SURVEY_RADIO_BLUEPRINT.md` and `docs/PLANNING_LEDGER.md` §6 while preserving
`bl_enriquez_2017_692` as the default primary radio survey and keeping every canonical `v0.4.2`
`results_sha256` digest byte-identical. Rulings `v0.5.0-R1` through `v0.5.0-R4` below are
**ratified** at the `v0.5.0` release (2027-01-01).

- **`v0.5.0-R1` (Per-Beam Sensitivity Ledger — ratified in `v0.5.0`).**
  Multi-beam, multi-epoch, and multi-polarization radio surveys pin a strict, SHA-256-sealed
  `SensitivityLedgerFile` (`< 5 MB`, `content_sha256`, `extra="forbid"`, `astropy.units`
  validation via `parse_unit`) containing `BeamSensitivityRow` records (`beam_id`,
  `pointing_id`, optional `session_id`, degree-domain `ra_deg` / `dec_deg`, `beam_model` in
  `gaussian_fwhm | tabulated`, band, channel width, integration time, S/N threshold, `n_pol`
  in `{1, 2}`, `sefd_jy` and/or `minimum_flux_limit_jy` cross-checked to 5% when both are
  present, `epoch_utc`, optional `recovery_artifact_id`, and `domain_quarantine`) plus optional
  many-to-many `target_beam_links` (decimal-string Gaia IDs per `v0.2.1-R4`, strictly positive
  `distance_pc`, and `domain_status`). Single-beam surveys (`bl_enriquez_2017_692`) wrap
  losslessly via `models/radio.py:beam_ledger_from_survey` without altering the default
  single-survey code path.
- **`v0.5.0-R2` (Cross-Survey Star Union & One-Latent-Beacon Rule — ratified in `v0.5.0`).**
  Multi-survey radio runs (`RunConfig.radio_survey_ids` / CLI `--radio-surveys` / API
  `POST /api/compare` `radio_survey_ids`) deduplicate
  physical stars across distinct `pointing_group_id`s by canonical decimal-string
  `gaia_dr3_source_id` / `gaia_dr4_source_id` (falling back to `< 3 arcsec` angular
  separation only when a Gaia ID is absent, never collapsing distinct physical stars or
  unauthorized duplicate pointing groups). Within one survey, duplicate target labels sharing
  the same observing session/beam collapse to one host-star observation, while distinct epochs
  and distinct surveys observing the same star combine under **one latent beacon per star**:
  `p_i = p_radio * [1 - prod_s (1 - eps_{i,s})]` in log1p-safe arithmetic, with monotonic
  interval composition `[lo, point, hi]` under `fixed_power_eirp` (`null_interval_bounds`).
  Distinct observations of the same star never multiply independent `(1 - p_radio * eps)`
  factors. Zero-Emission Invariance (`p_radio == 0 => LR == 1.0`) holds identically.
- **`v0.5.0-R3` (Extragalactic Distance Quarantine — ratified in `v0.5.0`).**
  Every radio target and beam-ledger link carries explicit Galactic-domain validation
  (`domain_quarantine` / `domain_status`: `"galactic_stellar" | "extragalactic_quarantined"`).
  Sources with non-positive distances (`d <= 0 pc`), distances exceeding the survey's Galactic
  disk domain ceiling (`domain_quarantine_max_pc`, default `30,000 pc = 2 * R_gal`), or
  extragalactic `source_class` values (`QSO`, `quasar`, `extragalactic_quasar`, `AGN`,
  `galaxy`, etc.) fail closed when declared Galactic and are quarantined before reaching
  expansion or radio likelihood kernels.
- **`v0.5.0-R4` (COSMIC Phase-0 Unlock Contract & Multi-Survey Tiering — ratified in `v0.5.0`).**
  `hold_physical_eirp_ingest` in `data/adversary_claims/cosmic_table3.yaml` fails closed until
  the upstream hold is lifted and a candidate commensal survey passes all three mechanical
  checks in `registry.check_commensal_ingest_unlock`: (1) beam/star deduplication with
  non-`keep_first` policy and string Gaia IDs, (2) a per-beam sensitivity ledger reconciling
  published flux-vs-EIRP ratios within `ratio_mismatch_tolerance`, and (3) coordinate-domain
  and extragalactic-distance quarantine. Multi-survey radio tiering obeys weakest-link
  provenance: under `fixed_power_eirp`, if any selected survey lacks a blinded,
  signal-class-matched `reproduced_archive` recovery artifact (including Parkes UWL), the
  combined radio term enters strictly as `illustrative_calibration` and is held out of
  `verified_channels_only` headlines with a structured `headline_exclusion_note` (`v0.2.3-R7`).
- **Promoted Pathfinder (`parkes_uwl_barrett_2025`, `v0.5.0b`, `published_catalog`):**
  Barrett et al. (2025, `arXiv:2506.13459`, CC BY 4.0) Parkes UWL eclipse search (`704–4032 MHz`,
  `SEFD = 33.0 Jy`, `B = 2.0 Hz`, `S/N_min = 10`, `tau_obs = 300 s`, drift `[-4.0, 4.0] Hz/s`),
  ingested from clean commit `e0bf58ea6879a4073da6f647e81986a2635cf74f` (`scripts/fetch_parkes_uwl_barrett_2025.py`)
  and pinned as opt-in (`opt_in_only: true`) at `data/surveys/parkes_uwl_barrett_2025.yaml`,
  `data/catalogs/parkes_uwl_barrett_2025_targets.csv` (SHA-256 `00bebcd3b1cda40e4b719eaf6dfc1452cd2a5c51f22e080879ad82c6522cf247`),
  and `data/catalogs/parkes_uwl_barrett_2025_ledger.json` (SHA-256 `aa498c0d8a6a75fcf45e6923811222ae72fa6dd00f851a82ff020b28e01ede58`):
  `27` Table 1 eclipsing exoplanets across `25` observing sessions and `23` host stars, with
  `TIC 251852984` (`TIC 323.01`, footnote `b`, corrupt data files) excluded fail-closed as in
  Barrett et al. §4.1.2, yielding **`22` analyzed physical host stars across `24` beams (`28`
  planet-epoch links)**, `4` shared-session multi-planet collapses (`HD 108236 b/c/d/e` + `TOI
  836.01/.02`), `2` multi-epoch collapses (`TIC 370133522` single/dual-pol $\sqrt{2}$ check
  `1.34e12 / 9.46e11 = 1.4165` vs. `1.4142`; `TIC 80166433`), `22/22` ESA Gaia DR3 string IDs,
  `0` extragalactic rows, and `0` star overlap with `bl_enriquez_2017_692` (`714` unique
  physical stars combined). Enters `flat_probability` as `published_catalog` (verified) and
  `fixed_power_eirp` strictly as `illustrative_calibration` (held out of `verified_channels_only`).
- **Receipt Schema `v7` & Surfaces:** `RECEIPT_SCHEMA_VERSION = 7`. `results_sha256` continues
  to hash `receipt["results"]` only, and multi-survey keys (`results.multi_survey_radio`) are
  emitted exclusively when multi-survey or non-default radio selection is requested, preserving
  all canonical `v0.4.2` digests byte-for-byte. `POST /api/compare` normalizes `radio_survey_ids`
  into the single-flight cache key (mapping `["bl_enriquez_2017_692"]` identically to `None`),
  `GET /api/radio/drilldown` surfaces registered radio surveys, the Parkes UWL pathfinder summary,
  and the COSMIC Phase-0 gate status, and `GET /api/health` exposes the pinned Parkes UWL ledger
  digest and COSMIC gate status.


---

## 5. Three-Vertical Roadmap & Launch Gate

### Milestone 1: Factor Graph Core, Macro Engine & Scientific CI (Complete)
- Canonical schemas (`parameters.yaml`, starter Tier 1/2/3 hypotheses, 3 benchmark surveys).
- Executable 2D/3D spatial expansion & Earth-unreached conditioning kernel.
- Radio (BL 692 primary targets: flat vs. per-target distance-scaled EIRP), Mid-IR (calibration reversal bracket), and Solar System channels with toggleable joint evaluation.
- Full Scientific CI test suite (`pytest`) passing all 6 architectural invariants.

### Milestone 2: Drill-Down Verticals, Adversary Runner & BOED Queue (Complete; brief: `docs/MILESTONE_2.md`)
- **Infrared Drill-Down (`hephaistos`):** AllWISE centroid vs. image-level blend-recovery grid (angular separation vs. background flux fraction), anchored on Project Hephaistos Candidates D and E (Ren et al. 2026; Zackrisson et al. 2026).
- **Adversary Runner:** Automated reproduction of real catalog/methodology failure modes—starting with **HIP 1692** (distance revision from ~23 pc to ~752.6 pc raising minimum detectable EIRP by >1,000x; Wlodarczyk-Sroka et al. 2020) and duplicate-pointing detection.
- **SQLite Job Queue & EIG Scorer:** Computes exact expected bits gained per trial plus CPU/review cost; registers open jobs (including Wlodarczyk-Sroka 288,315-star background extension and independent WISE control fields).

### Milestone 2.5: Audit Closeout & Live WISE Control Experiment (Complete; brief: `docs/MILESTONE_2_5.md`)
- Close the ten Milestone 2 audit rulings (verified-only headline BF, Tier-0 diagnostic queue,
  `slow` test marker, finalized Milestone 2 brief, structured beam-sharing records).
- Public-Launch Gate #1: live multi-patch AllWISE/Gaia control experiment measuring the W3
  centroid registration floor `sigma_sys` (calibration half) and its out-of-sample 3-sigma
  false-alarm rate (withheld half), promoted to `data/calibrations/wise_sigma_sys_control.json`
  (`reproduced_archive`) and reported side-by-side with the legacy 0.50 arcsec baseline.

### Milestone 3: Public Live Desk UI (FastAPI + React/Vite) (Current; brief: `docs/MILESTONE_3.md`)
- **Homepage (Macro Desk):** Live comparison of *Frequent/Slow* vs. *Rare/Fast* expansion regimes against toggleable Radio, Mid-IR, Solar System, and Earth-unreached conditioning.
- **Drill-Down Views:** Radio 692-star spatial map & EIRP sensitivity toggle; Mid-IR calibration sensitivity & Hephaistos Candidate D failure card.
- **Adversary Feed, Tier-3 Quarantine Shelf & Claimable Action Queue:** Live run feed with git SHA + seed replay commands.

### v0.2 / Post-M3 Roadmap (deferred, documented at Milestone 2.5)
1. **`union_targets_by_pointing` merge policy (required before ingesting the
   Wlodarczyk-Sroka et al. 2020 background stars).** The 288,315 background stars lie in
   the same GBT L-band pointings as the BL 692 primaries and therefore share
   `pointing_group_id: bl_gbt_lband_2017`. Today the only merge policy is `keep_first`,
   which resolves a pointing-group collision by keeping whichever survey loads first.
   `keep_first` must **never** be used for this ingestion: (a) the result depends on file
   load order; (b) it silently discards one catalog wholesale - either the background
   constraint or the primary targets; (c) the two catalogs are complementary (different
   stars in shared beams), not duplicates, so dropping one is data loss, not
   de-duplication. `union_targets_by_pointing` must merge the target lists per pointing,
   de-duplicate stars by Gaia DR3 `source_id` so each star enters the likelihood exactly
   once, attach per-star sensitivity (off-axis beam attenuation for background stars), and
   record the merge (input checksums, duplicate count) in the run receipt.
   **Implemented offline in v0.2.1a** (Sec. 4.3 "Pointing merge policy"): `keep_first` no
   longer exists and raises `MergePolicyError`. **Executed live in v0.2.1b**
   (`scripts/fetch_wlodarczyk_sroka_288k.py --fetch`, then `--promote-from`): 120,176 Gaia DR3
   background stars over the 692 Enriquez (2017) L-band pointings, promoted to
   `data/catalogs/bl_gbt_lband_background_summary.json` (`reproduced_archive`). Realized EIG:
   0.00235 bits in `distance_scaled_eirp` (predicted 0.01452) and 0.651 bits in the unphysical
   `flat_probability` mode (predicted 0.827): a null-strength result. **Corrected in v0.2.1c**
   (ruling v0.2.1-R5): 14 cones had been fetched at sign-flipped declinations; re-fetching
   only those 14 gives 119,947 stars and 0.002347 / 0.6507 bits. The null-strength verdict
   is unchanged.
2. **Finite-Galaxy disk geometry (`R_gal = 15 kpc`).** The expansion kernel is a local
   infinite-disk approximation valid only while `v_exp * T <= 8 kpc`; for
   `rare_fast_expanders` (`v_exp = 0.5 c`) this gives `T_valid = 52.2 kyr`, so receipts at
   the default lookback flag `local_approximation_valid = false`. A finite disk with
   `R_gal = 15 kpc` (edge truncation of origin sites and bubble intersection with the disk
   boundary) replaces the local limit; until then the `lookback_window_t_sweep` Tier-0 job
   records the cutoff and BF sensitivity across 50 kyr-10 Myr.
   **Implemented in v0.2.0** as `geometry_mode: finite_disk_3d` (receipts report
   `local_approx: valid_finite_galaxy`); the two local modes are kept, byte-identical, and
   still flag the violation.

3. **unWISE coadd re-measurement of `sigma_sys` (Milestone 3 Part A.3).** The
   Milestone 2.5 floor (`sigma_sys = 0.436 arcsec`, 154 controls / 12 patches) was
   measured on AllWISE Atlas W3 coadds, whose resampling kernel smooths the PSF; the
   floor therefore absorbs Atlas smoothing together with astrometric registration (the
   `atlas_smoothing_caveat` in `ir-drilldown` receipts). Re-measure the same controls on
   unWISE coadds (native, unblurred PSF) and report both floors side by side; never
   overwrite the locked Atlas artifact.
   **Implemented in v0.2.2** (Sec. 4.3 "Unsmoothed unWISE W3 gate", rulings v0.2.2-R1 to
   v0.2.2-R5), on a fresh sample rather than the locked 154 stars so that the image screens
   are also tested out of sample. Promoted in `v0.2.2b`: fresh floor 0.3272 arcsec beside the
   locked 0.4356 arcsec, which is unchanged.

4. **Large-N WISE control campaign and public-host hardening (Sprint 4).** Close
   `wise_independent_control_fields` with `N >= 1,000` strictly withheld controls at
   `|b| > 30 deg` under the frozen Gate #1 floor, and harden `serve --read-only` for public
   hosting. **Implemented in v0.2.3a** (Sec. 4.3 "Large-N W3 centroid false-alarm campaign",
   Sec. 4.5; rulings v0.2.3-R1 to v0.2.3-R5, ratified in v0.2.3b). The UI panel for the
   campaign shipped in v0.2.3b (`DESIGN.md` Sec. 3).

### v0.1.2: Public-Launch Gate #2 (brief: `docs/V0_1_2_GATE_2.md`)
- Frozen-method real AllWISE W3 FITS blend screens on the 154 locked controls: empirical
  PSF and thresholds frozen on the 77 calibration stars, withheld two-arm injection
  (off-center blends vs matched centered excess), promoted to
  `data/calibrations/wise_fits_gate2_withheld.json` (`reproduced_archive`, SHA-256 pinned)
  and shown beside the synthetic Gaussian grid. Result: centroid screen transfers; the
  image-level Delta chi^2 screen fails out of sample (reported as a negative result).

### Public-Launch Scientific Exit Gate (Mandatory Before Promotion)
1. One previously unrun experiment executed on real archival images/catalogs (with query receipt).
2. One frozen-method adversarial test on withheld sky fields containing matched centered stellar excesses and off-center background blends.
3. One open queue job cleanly claimed and deterministically replayed from a fresh clone.
4. **No surprise quota:** Null results and failed screening rules pass the gate on equal footing with detections.