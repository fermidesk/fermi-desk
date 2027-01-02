# v0.5.0 Blueprint: Multi-Survey Radio Core, Per-Beam Sensitivity Ledger, Parkes UWL Pathfinder & COSMIC Phase-0 Unlock Contract

- **Status:** **Implemented and ratified in `v0.5.0`** (2027-01-01). Rulings `v0.5.0-R1` through `v0.5.0-R4` below are ratified in `SPEC.md` §4.7.
- **Baseline:** Built over clean `v0.4.2` (`2d26584`) via `v0.5.0a` (`ade7119`, Receipt Schema `v6` → `v7`, offline core) and `v0.5.0b` (live Barrett et al. 2025 Parkes UWL ingest from clean commit `e0bf58ea6879a4073da6f647e81986a2635cf74f`, API/UI wiring, and `0.4.2` → `0.5.0` release sync).
- **Source Lineage:** Grounded in `docs/PLANNING_LEDGER.md` §6 (the 4 locked `v0.5.0` scoping decisions), `docs/V0_4_FIXED_POWER_BLUEPRINT.md` §5.2 (shared per-beam sensitivity ledger abstraction), and `data/adversary_claims/cosmic_table3.yaml` (the 3 commensal multi-beam invariants gating VLA COSMIC physical EIRP ingestion).

---

## 1. Locked `v0.5.0` Scoping Decisions

1. **Option B Scope:** Ship the shared per-beam sensitivity ledger, cross-survey star union, extragalactic distance quarantine, and COSMIC Phase-0 unlock contract (`v0.5.0a` offline core), followed by the live Barrett et al. (2025, `arXiv:2506.13459`) Parkes UWL eclipse catalog ingest (`27` Table 1 planets / `25` sessions → `22` analyzed physical host stars across `24` beams after excluding corrupt `TIC 251852984` per §4.1.2) and API/UI wiring (`v0.5.0b`). `data/adversary_claims/cosmic_table3.yaml` (`hold_physical_eirp_ingest`) remains active until upstream Table 3 anomalies are reconciled.
2. **Default Survey Preserved & Zero Canonical Drift:** `bl_enriquez_2017_692` remains the default primary radio survey. All existing default `fermi-desk compare` and `fermi-desk ir-drilldown` runs stay on the single-survey code path and reproduce all canonical `results_sha256` digests byte-for-byte against `v0.4.2` (`2d26584` / `ade7119`). Multi-survey radio keys enter `results` only when multi-survey or non-default radio survey selection is explicitly requested.
3. **Receipt Schema `v7`:** Advance `RECEIPT_SCHEMA_VERSION` from `6` to `7` to carry multi-survey selection and per-beam sensitivity-ledger metadata beside `results` without disturbing `v1`–`v6` receipts or canonical `results_sha256` digests (`results_sha256` hashes `receipt["results"]` only).
4. **Parkes UWL Tier & Mode Policy:** Under `fixed_power_eirp`, any survey lacking a blinded, signal-class-matched `reproduced_archive` injection-recovery artifact (including Parkes UWL) runs strictly as `illustrative_calibration` and is held out of `verified_channels_only` headlines per `v0.2.3-R7` / `v0.4.0b-R1`.

---

## 2. Ratified Rulings (`v0.5.0-R1` through `v0.5.0-R4`)

### `v0.5.0-R1` — Per-Beam Sensitivity Ledger
Replace the single-scalar radiometer assumption for multi-beam, multi-epoch, and multi-polarization radio surveys with a strict, SHA-256-pinned JSON artifact (`SensitivityLedgerFile`, strictly `< 5 MB`, sealed with `content_sha256`, `extra="forbid"`):

- **`BeamSensitivityRow`:** One immutable row per `(beam_id, pointing_id)` (with optional `session_id`), declaring:
  - Sky coordinates `ra_deg` in `[0, 360)` and `dec_deg` in `[-90, 90]`;
  - Beam response model `beam_model: "gaussian_fwhm" | "tabulated"` (`beam_fwhm_arcmin > 0` required when `beam_model == "gaussian_fwhm"`);
  - Frequency band `freq_min_mhz < freq_max_mhz`, `channel_bandwidth_hz > 0`, `integration_time_s > 0`, `snr_threshold > 0`, and `n_pol` in `{1, 2}`;
  - Sensitivity declared via `sefd_jy` and/or `minimum_flux_limit_jy` (at least one required; when both are present, radiometer self-consistency $S_{\min} = (\mathrm{S/N})_{\min}\,\mathrm{SEFD}\sqrt{\Delta\nu / (n_{\mathrm{pol}} \tau_{\mathrm{obs}})} / (1\,\mathrm{Hz})$ is verified with `astropy.units` within 5% relative tolerance, matching `_check_flux_limit`);
  - Explicit `epoch_utc` (ISO-8601 UTC), optional `recovery_artifact_id`, optional `drift_rate_range_hz_s`, and `domain_quarantine: "galactic_stellar" | "extragalactic_quarantined"`.
- **`TargetBeamLink`:** Optional many-to-many table binding targets (canonical decimal-string `gaia_dr3_source_id` / `gaia_dr4_source_id` per `v0.2.1-R4`, finite strictly positive `distance_pc > 0`, `theta_arcmin >= 0`, `source_class`, and `domain_status`) to `beam_id` rows:
  - Supports multi-epoch / multi-polarization observations of one physical star (e.g., `TIC 370133522` observed in single-pol vs. dual-pol epochs with $\sqrt{2}$ sensitivity scaling);
  - Supports shared-session multi-planet labels (e.g., `TOI 836.01` and `TOI 836.02` sharing one observing session collapse to 1 physical host star rather than 2 independent targets).
- **Lossless Single-Beam Adapter:** `models/radio.py:beam_ledger_from_survey` wraps single-beam surveys such as `bl_enriquez_2017_692` into a pure `BeamLedger` with exact `F_min` and `EIRP_min` parity, while the default single-survey engine path executes zero extra operations.

### `v0.5.0-R2` — Cross-Survey Star Union & One-Latent-Beacon Rule
Multi-survey radio inference (`RunConfig.radio_survey_ids` / CLI `--radio-surveys`) lifts the single-radio-survey-per-run restriction while preserving strict non-double-counting across pointing groups and across physical stars:

- **Pointing-Group Integrity:** Every selected survey still passes `resolve_pointing_groups` and `assert_disjoint_evidence`; unauthorized duplicate `pointing_group_id`s raise `DoubleCountingError`, and `keep_first` remains permanently forbidden (`MergePolicyError`).
- **Star-Level Deduplication Across Pointing Groups:** Stars observed across distinct surveys / `pointing_group_id`s are unified by exact decimal-string `gaia_dr3_source_id` / `gaia_dr4_source_id` (falling back to `< 3"` angular separation only when a Gaia ID is absent and never collapsing two distinct Gaia IDs or two distinct single-epoch targets of the same catalog). Within a survey, duplicate target labels sharing the same `(survey_id, beam_id)` or `(survey_id, session_id)` collapse to a single observation of the host star; distinct epochs on the same star remain distinct observations of that star.
- **One Latent Beacon Per Star:** Because a physical star hosts at most one latent beacon of a given mark class across surveys/epochs, per-observation detection efficiencies $\varepsilon_{i,s} \in [0, 1]$ combine in log1p-safe arithmetic as
  $$p_i = p_{\text{radio}} \left[1 - \prod_{s} \left(1 - \varepsilon_{i,s}\right)\right]$$
  rather than multiplying independent $(1 - p_{\text{radio}}\varepsilon_{i,s})$ terms (which would strictly understate $P(D_0 \mid H)$ and overstate exclusion).
- **Monotonic Interval Composition:** Under `fixed_power_eirp`, since $1 - \prod_s (1 - \varepsilon_{i,s})$ is monotonically non-decreasing in each $\varepsilon_{i,s} \in [0, 1]$, per-star intervals compose monotonically as
  $$\varepsilon_i^{\mathrm{lo}} = 1 - \prod_s (1 - \varepsilon_{i,s}^{\mathrm{lo}}), \qquad \varepsilon_i^{\mathrm{pt}} = 1 - \prod_s (1 - \varepsilon_{i,s}^{\mathrm{pt}}), \qquad \varepsilon_i^{\mathrm{hi}} = 1 - \prod_s (1 - \varepsilon_{i,s}^{\mathrm{hi}}),$$
  feeding `null_interval_bounds` and the common-random-numbers correlated Monte Carlo `[MC(u), MC(l)]`. Zero-Emission Invariance (`p_radio == 0.0 => LR == 1.0`, `null_interval == [1.0, 1.0]`) holds identically across all modes.

### `v0.5.0-R3` — Extragalactic Distance Quarantine
Every radio target catalog row and sensitivity-ledger link is subject to Galactic-domain validation before reaching expansion or radio kernels:

- **Strictly Positive Distances:** Non-finite or non-positive distances (`d <= 0 pc`) fail closed at ingest, schema validation, and `min_detectable_eirp`.
- **Galactic-Disk Domain Ceiling & Source-Class Screening:** Each survey and sensitivity ledger declares `domain_quarantine_max_pc` (default `30,000.0 pc = 2 * R_gal` for `R_gal = 15 kpc`). Any target with `distance_pc > domain_quarantine_max_pc` or an extragalactic `source_class` (`QSO`, `quasar`, `extragalactic_quasar`, `AGN`, `galaxy`, `blazar`, `seyfert`, `radio_galaxy`, etc.) MUST carry `domain_status == "extragalactic_quarantined"`; any such source tagged `"galactic_stellar"` or untagged in a stellar catalog fails closed with `SchemaValidationError`.
- **Quarantine Isolation:** Quarantined extragalactic records are excluded from Galactic stellar expansion / likelihood evaluation and counted transparently in `n_quarantined_extragalactic`.

### `v0.5.0-R4` — COSMIC Phase-0 Unlock Contract & Multi-Survey Tiering
- **COSMIC Unlock Gate (`registry.check_commensal_ingest_unlock`):** The `hold_physical_eirp_ingest` status in `data/adversary_claims/cosmic_table3.yaml` fails closed whenever a candidate survey references that pointing group or claim while the hold is active. Lifting the hold requires all 3 mechanical checks to pass simultaneously:
  1. `multi_beam_pointing_accounting`: valid non-`keep_first` merge policy, strict string Gaia IDs on Galactic stellar links, and zero duplicate `(star, beam)` sightings.
  2. `sensitivity_ledger_provenance`: a valid, SHA-256-sealed `SensitivityLedgerFile` reconciling every printed `EIRP_min` and multi-band EIRP ratio against $4\pi d^2 F_{\min} / B(\theta)$ within `ratio_mismatch_tolerance` (resolving the published `3.81x` 50/25 GHz discrepancy on Gaia DR3 `"3073619025268414208"`).
  3. `coordinate_and_distance_boundary_gates`: valid degree-domain RA/Dec (`0 <= ra_deg < 360`, `-90 <= dec_deg <= 90`), strictly positive distances, and complete extragalactic quarantine (`QSO J0854+2006` at `90,090.09 pc` excluded from Galactic stellar shells).
- **Weakest-Link Multi-Survey Tiering:** Multi-survey radio provenance obeys weakest-link propagation:
  - In `flat_probability`, the combined radio term enters `verified_channels_only` iff every selected survey and ledger carries `published_catalog` or `reproduced_archive` (and no unphysical flat-mode background merge is active under `v0.2.1-R2`).
  - In `fixed_power_eirp`, the combined radio term enters `verified_channels_only` iff **every** selected radio survey pins a blinded, signal-class-matched `reproduced_archive` `FixedPowerRecoveryFile` (and `off_axis_recovery_verified: true` if merged with background shells per `v0.4.0b-R2`). If any selected survey lacks such an artifact (e.g., Parkes UWL paired with BL-692), the combined radio term drops to `illustrative_calibration` and is held out of `verified_channels_only` with a structured `headline_exclusion_note` naming the unverified survey(s) under `v0.2.3-R7`.

---

## 3. Release Split (`v0.5.0a` & `v0.5.0b` — Both Implemented)

| Phase | Scope | Network | Version |
|---|---|---|---|
| **`v0.5.0a` (`ade7119`, `v0.5.0a-core`)** | Blueprint + `SPEC.md` §4.7; `BeamSensitivityRow` / `SensitivityLedgerFile` / `Survey` extensions / `RECEIPT_SCHEMA_VERSION = 7`; `load_sensitivity_ledger` & `check_commensal_ingest_unlock`; `models/radio.py` `BeamLedger`, `combine_star_efficiencies`, `deduplicate_multi_survey_targets`; `engine.py` `radio_survey_ids` & CLI `--radio-surveys`; offline `scripts/fetch_parkes_uwl_barrett_2025.py`; full offline test suite & canonical zero-drift audit | **100% Offline** | `0.4.2` |
| **`v0.5.0b` (`v0.5.0-release`)** | Clean-SHA live fetch (`e0bf58e`) and promotion of Barrett et al. (2025, `arXiv:2506.13459`) Parkes UWL catalog (`00bebcd3…`), sensitivity ledger (`aa498c0d…`), and opt-in survey YAML (`parkes_uwl_barrett_2025.yaml`); `api.py` and `web/` wiring (`DESIGN.md`); `SPEC.md` §4.7 ratification; coordinated `0.4.2` → `0.5.0` release sync | Live arXiv & ESA Gaia DR3 TAP fetch | `0.5.0` |
