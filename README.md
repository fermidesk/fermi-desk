# Fermi Paradox Empirical Constraint Desk

[![Live Desk](https://img.shields.io/badge/Live%20Desk-fermidesk.org-0ea5e9.svg)](https://fermidesk.org)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25074921.svg)](https://doi.org/10.5281/zenodo.25074921)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Live Observatory:** [fermidesk.org](https://fermidesk.org) · **Permanent Archive:** [doi:10.5281/zenodo.25074921](https://doi.org/10.5281/zenodo.25074921)

An offline-reproducible **empirical constraint engine and Bayesian Optimal Experimental Design (BOED) desk** for the Fermi paradox (`v0.5.0`).

Instead of cataloging verbal hypotheses or static Drake Equation sliders, this repository encodes Galactic-scale Fermi resolutions as parameterized probability models over a shared physical registry, evaluates them against SHA-256-locked astronomical catalogs and archive calibrations, audits catalog and geometric assumptions adversarially, and ranks the highest-leverage next archival queries and diagnostic compute sweeps by **Expected Information Gain (bits per hour)** and **diagnostic priority**.

---

## Try It With Your Agent (60 Seconds)

You do not need an API key, an account, or any live archive access to audit this repository or contribute a reproducible Tier-0 mission. Paste either prompt below into **Claude Code, Codex, Cursor, or ChatGPT** (with terminal access):

### Prompt A — 60-Second Skeptic Check (Zero PR)

```text
Clone https://github.com/fermidesk/fermi-desk, run `uv sync`, then run `uv run fermi-desk validate` and `uv run fermi-desk adversary run --seed 42` completely offline. Do NOT modify files or open a PR. Summarize: (1) whether every schema, unit, and SHA-256 check passed, (2) the real catalog errata and archival anomalies you reproduced locally (HIP 1692 1,176x EIRP shift, Isaacson 2017 14-star -10 deg declination sign flip, BL-692 GBT pointing-header audit including the HIP 76219 anomaly, and the VLA COSMIC Table 3 ingest gate), and (3) what the verified null bounds say about Frequent & Slow vs. Rare & Fast expanders.
```

### Prompt B — 15-Minute First-PR Mission (Tier-0 Offline)

```text
Clone https://github.com/fermidesk/fermi-desk and read AGENTS.md and skills/contribute/SKILL.md before running anything. Follow the Data-Lane procedure strictly to execute $0 offline Pilot Mission 1 (`finite_disk_prior_sensitivity_grid`) with `--seed 42` (claim -> run -> replay -> submit), confirm that `uv run fermi-desk queue replay finite_disk_prior_sensitivity_grid` matches `output_sha256` byte-for-byte, verify `uv run fermi-desk validate --artifact-only` passes on the assembled envelope, and draft a Data-Lane pull request using the generated 5-part PR_HANDOFF.md without modifying any locked artifacts or methods code.
```

---

## The Flagship Question

> **Can Breakthrough Listen's 692-star L-band radio survey distinguish civilizations that arise frequently and expand slowly from those that arise rarely and expand quickly—once we condition on Earth remaining unreached?**

From the interactive desk (starting on the live **Overview** landing view), you can toggle **radio** (including opt-in multi-survey radio combining BL-692 with Barrett et al. 2025 Parkes UWL under one-latent-beacon star deduplication), **mid-infrared**, **Solar System**, **Earth-unreached** conditioning, Galactic geometry (`thin_disk_2d`, `thick_disk_3d`, `finite_disk_3d`), and lookback-window marginalization independently, then drill one click down into instrument reality:

- **Radio Drill-Down (`published_catalog` / `reproduced_archive`):** Toggle flat detection probabilities, verified hypothesis-owned fixed-power beacon marks (`10^13 / 10^15 / 10^17 W` backed by blinded cadence injection-recovery), and illustrative distance-scaled EIRP limits across all 692 Breakthrough Listen primary targets—inspecting **HIP 1692** (revised from `23.0 pc` legacy to `752.61 pc` Bailer-Jones DR2 / `788.71 pc` Gaia DR3 canonical, shifting minimum detectable EIRP by **`1,176x`**), **16 GBT beam-sharing pairs** within the `8.4'` L-band FWHM beam, the opt-in **Parkes UWL (Barrett et al. 2025)** per-beam sensitivity ledger pathfinder (`22` analyzed physical host stars across `24` sessions), and the **COSMIC Phase-0 unlock contract** (`hold_physical_eirp_ingest`).
- **Mid-IR Drill-Down (`reproduced_archive` + `illustrative_calibration`):** Inspect two live archive experiments on 154 isolated Gaia M dwarfs (77 calibration / 77 withheld), the 252-star `unWISE` fresh-split gate and the 1,248-star large-N false-alarm campaign alongside synthetic Gaussian-PSF brackets, anchored on **Project Hephaistos Candidates D and E** and the Suazo (2024) vs. Zackrisson (2026) contamination-convention flip.
- **Adversary Feed & Tier-3 Quarantine Shelf:** Automated checks for catalog revisions, GBT pointing-header audits, commensal ingest gates, duplicate pointings, 2D-vs-3D symmetries, and infinite-disk cutoffs, with unfalsifiable resolutions (*Zoo Hypothesis*, *Dark Forest*) quarantined from empirical scoring and audited for **monoculture fragility**.
- **Split BOED Action Queue:** Separates **Tier-1 archival queries** ranked by EIG bits/hr (`wise_independent_control_fields`: `1.058 bits` registered, completed in `v0.2.3`; `wlodarczyk_sroka_288k_background_extension`: `0.0145 bits` physical vs. `0.827 bits` flat) from **Tier-0 diagnostic compute sweeps** (`EIG = 0.0 bits`) with deterministic `output_sha256` replay.

Since `v0.3.1` the desk discloses detail progressively: a slim header with a `Provenance` popover, an `Overview` verdict spotlight on a Jeffreys-scale gauge, two-tier `Macro Desk` controls beside a visual stage, `Radio` / `Infrared` sub-tabs, and views loaded as lazy chunks.

---

## Verified Empirical Results (`v0.5.0`)

Null verdicts and out-of-sample screen failures are first-class outputs here, never tuned away:

| Experiment / Benchmark | Data Tier | Key Verified Result (`seed=42`, `verified_channels_only`) |
|---|---|---|
| **Macro Radio — `thin_disk_2d` (`T = 1 Myr`)** | `published_catalog` | **`HEADLINE log10 BF = -8.05e-5`** (verified null; `rare_fast_expanders` flags `LOCAL APPROX VIOLATED`, `T_valid = 52.2 kyr`) |
| **Macro Radio — `finite_disk_3d` (`R_gal = 15 kpc`, `T = 1 Myr`)** | `published_catalog` | **`-0.00406`** (uniform) / **`-0.00364`** (exponential) — clears infinite-disk violation (`valid_finite_galaxy`); remains null |
| **Macro Radio — `finite_disk_3d`, `--marginalize-lookback` (`50 kyr–10 Myr`)** | `published_catalog` | **`-0.08566`** (uniform) / **`-0.09370`** (exponential) — null on Jeffreys scale (`\|log10 BF\| < 0.5`; BL 692 radio term `~1e-4 dex`) |
| **Gate #1 — AllWISE Astrometric Floor (`154` stars / `12` patches)** | `reproduced_archive` | **`sigma_sys = 0.4356"`** (vs. `0.500"` legacy); **`0/77`** withheld 3-sigma false alarms (`95% UL <= 0.047`; vs. `11/77` with no floor) |
| **Gate #2 — Real AllWISE W3 Atlas FITS Withheld Two-Arm Test (`154/154` cutouts)** | `reproduced_archive` | Empirical Atlas PSF FWHM **`13.69"`** (vs. `6.5"` nominal). Frozen centroid screen holds (**`0.671`** blend survival `<= 3.25"`, **`0.3%`** Arm B centered-excess rejection). Frozen image-level `delta_chi2` screen **fails out of sample** (`5/77 = 6.5%` null FA, `0.934` survival vs. `0.760` synthetic) — preserved as an honest negative result |

- **`v0.2.1` — Gaia DR3 background field in the 692 beams (`reproduced_archive`; EIG values additionally `illustrative_calibration`, never a verified bound):** **`119,947`** off-axis background stars in `46,888` shell cells (SHA-256 `eb43b118ab4d0258d9fe20474b73d187cb62a98018b20790b4112f875b0018a9`), merged star-by-star with the primaries via `union_targets_by_pointing` and attenuated by the GBT beam and distance. The realized information gain is a **null-strength result**: **`0.00235 bits`** in the physical mode (`distance_scaled_eirp`; `0.0145` predicted) vs. `0.651 bits` in the unphysical flat mode. The same audit exposed a **catalog erratum**: Isaacson et al. (2017) Table 1 prints **`14/692`** targets at `+10°` instead of `-10°`. The locked target list is left exactly as published; the affected background cones are corrected non-destructively through the SHA-256-pinned `data/adversary_claims/isaacson_2017_dec_sign_flip.yaml`. (`692stars.csv` separately prints 3 targets at `+00°` instead of `-00°`; the locked catalog does not inherit those.)
- **`v0.2.2` — Unsmoothed `unWISE` W3 blend screens on a fresh split (`reproduced_archive`, SHA-256 `b49e997054726bcfebd5b7ba5ca255a4071c3627af9ce7f871eee2799302f238`):** Gate #2's two-arm test repeated on **`252`** isolated M dwarfs in `16` new `|b| > 30°` patches (`126` calibration + `126` withheld, none shared with Gate #1), with every threshold frozen before the first withheld cutout was fetched. Without the Atlas smoothing the empirical W3 PSF narrows from `13.69"` to **`7.50"`** (Gaussian fit; `6.44"` half-max area), and null false-alarm control is restored: **`1/126 = 0.8%`** on all four image screens (scalar or GLS noise model × χ² or conformal cutoff), with `1.3%–1.4%` Arm B centered-excess rejection. The close-blend limit persists: **`71.8%–79.3%`** of blends within `3.25"` still survive every image screen, more than the `67.3%` that survive the centroid screen at the locked `0.4356"` floor. A partial improvement, promoted as measured.
- **`v0.2.3` — Large-N WISE W3 centroid false-alarm campaign (`reproduced_archive`, SHA-256 `dd4f1b35d89435e23f34354e67b37b8d6674d0dd91162f9d87b14443d31ca7a0`):** Gate #1 saw `0/77` withheld false alarms, which only bounded the rate below `4.7%`. The same frozen `0.4356"` floor was then tested on **`1,248`** fresh isolated M dwarfs in `60` new `|b| > 30°` patches, all withheld and none shared with Gate #1 or the `unWISE` gate. The screen flags **`41/1,248 = 3.29%`** at 3 sigma (95% Clopper–Pearson `2.37%–4.43%`), twelve times the nominal `0.27%`, and **`15/1,248 = 1.20%`** exceed 5 sigma: a non-Rayleigh tail that no floor of this size removes (`14` still exceed 5 sigma at the legacy `0.500"` floor). Five of those stars have the W3 centroid `17"–21"` from the star and ten more lie `3"–7"` away, while their AllWISE catalog positions agree with Gaia to within `0.2"`. What the off-centre W3 flux is has not been established. The campaign measured the false-alarm rate instead of bounding it below `0.4%`, and it re-tiers nothing: the locked floor is unchanged and the infrared channel stays `illustrative_calibration`.
- **`v0.3.0` — Pilot Mission 3 (`gaia_dr4_bl692_astrometric_audit`, `reproduced_archive`, dual-mirror verified; SHA-256 `51ff0873e48292e29c87c29f48897a80b7df891302828a2c5c295549fb035fa1`):** Do the distances behind the 692 Breakthrough Listen EIRP limits survive Gaia DR4? The frozen audit (`gaia-dr4-bl692-audit-v1`) established `618` DR4 identities (`57` ambiguous, `17` unmatched) and `584` DR4 inverse-parallax distances, and passed its position control (`478/479`). Its mechanical decision is **`qualified_null`**: among the `475` targets whose locked distance was already a Gaia DR3 parallax there is **no** major EIRP shift, and `HIP 1692` holds steady (`788.71 → 791.76 pc`, `1.008×`). The large moves are first Gaia parallaxes for stars that only had legacy distances: **`HIP 30756`** `18.00 → 337.04 pc` (**`350.60×`** EIRP, a clean single-star fit), **`HIP 77349`** `15.50 → 24.50 pc` (`2.50×`, a two-parameter DR3 primary with an `SB1` orbit), and **`HIP 39896`** `20.70 → 31.32 pc` (`2.29×`), which carries a mandatory high-RUWE binary caveat (`RUWE = 73.67`, no NSS solution). The run used `aip_gaia_tap` as primary, and an `esa_gaia_tap` re-query matched it exactly (`0` differences over `692` targets). The overlay is non-destructive: `bl_692_targets.csv` and every likelihood are unchanged. Report: `uv run fermi-desk gaia-dr4-audit`.
- **`v0.4.0` — Blinded BL-692 fixed-power cadence injection-recovery (`bl692_fixed_power_recovery_audit`, `reproduced_archive`; SHA-256 `60dc302d0afa0a25af24dbf2288e1f2cc5168f3397952aeef4db2e6dd891a0cd`):** Blinded end-to-end narrowband CW injection-recovery at `1420.405752 MHz` (SSB, shifted to GBT topocentric frame) drawn from `drand` quicknet round `35316158` after pre-registration freeze (`frozen_at_utc < earliest_injection_utc`). Classified **`649/692`** primary targets across archived Breakthrough Listen L-band cadences (`604` `quiet_off_plane`, `44` `moderate_hi`, `1` `bright_hi_plane`; `43` `unobserved` fail-closed at `p_detect = 0`), recovering **`309/900`** injections across 15 HI-noise × EIRP-ratio strata (`5` zero-drift vetoes) with **`2/90`** (`2.22%`, 95% CP `0.27%–7.80%`) zero-injection decoys. Primaries-only `fixed_power_eirp` enters `verified_channels_only` across all three hypothesis-owned beacon marks (`seed=42`, `thin_disk_2d`, `T = 1 Myr`: **`-6.32e-5`** at `10^13 W` [`648` primaries], **`-7.21e-5`** at `10^15 W` [`649`], **`-7.55e-5`** at `10^17 W` [`649`]; `finite_disk_3d` uniform: **`-0.004053`**, **`-0.004060`**, **`-0.004060`** — null across all three marks). Merged 119,947-star background remains `illustrative_calibration` (`off_axis_recovery_verified: false`).
- **`v0.4.1` — Adversary Integrity Bundle (`bl692_pointing_headers` + `cosmic_table3_integrity`):** Offline audit of the 17 GBT filterbank pointing headers recorded in `bl692_fixed_power_recovery.json` (`reproduced_archive`, `60dc302d…`) confirms **`13/14`** `isaacson_minus_10` stars pointed south (`src_dej ~ -10°`), explicitly flags **`HIP 76219`** (`src_dej = +16.100°` vs. true `-10.065°`, `100,609.3″` separation) as an archival header anomaly, and reports all **`3/3`** `enriquez_minus_00` stars (`HIP 12530` `+0.696°`, `HIP 82588` `+0.033°`, `HIP 99711` `+0.866°`) with positive GBT `src_dej` headers. Adds `data/adversary_claims/cosmic_table3.yaml` (`published_catalog`, `hold_physical_eirp_ingest`) gating future VLA COSMIC commensal ingests on flux-vs-EIRP self-consistency (`2.600` implied vs. `0.683` printed for Gaia DR3 `3073619025268414208`), RA `hourangle > 24` validation, extragalactic outlier screening (`QSO J0854+2006` at `90,090.09 pc`), and multi-beam deduplication + per-beam sensitivity-ledger provenance.
- **`v0.5.0` — Multi-Survey Radio Core, Per-Beam Sensitivity Ledger & Parkes UWL Pathfinder (`parkes_uwl_barrett_2025`, `published_catalog`; ledger SHA-256 `aa498c0d8a6a75fcf45e6923811222ae72fa6dd00f851a82ff020b28e01ede58`):** Adds the shared per-beam sensitivity ledger (`v0.5.0-R1`), cross-survey star union under the one-latent-beacon rule (`v0.5.0-R2`), extragalactic distance quarantine (`v0.5.0-R3`), COSMIC Phase-0 unlock contract + weakest-link multi-survey tiering (`v0.5.0-R4`), and Receipt Schema `v7`, keeping `bl_enriquez_2017_692` as the zero-drift default. Promotes the opt-in Barrett et al. (2025, `arXiv:2506.13459`, CC BY 4.0) Parkes UWL eclipse catalog (`27` Table 1 planets / `25` sessions → **`22` analyzed physical host stars across `24` beams** after excluding corrupt `TIC 251852984` per §4.1.2; `4` shared-session multi-planet collapses including `TOI 836.01/.02` and `HD 108236 b/c/d/e`; `TIC 370133522` single/dual-pol $\sqrt{2}$ check `1.4165` vs. `1.4142`; `0` overlap with BL-692 → `714` unique physical stars combined). Multi-survey `BL-692 + Parkes UWL` remains **null** (`thin_disk_2d` flat: **`-9.55e-5`**; `finite_disk_3d` uniform flat: **`-0.004076`**; `fixed_power_eirp` held out of `verified_channels_only` as `illustrative_calibration` until a blinded Parkes cadence injection-recovery artifact is promoted).

---

## Why Infrared and Distance-Scaled Radio Remain Quarantined

Two channels stay out of the verified headline in `v0.5.0`: `infrared`, and radio under `distance_scaled_eirp` (alongside merged-background `fixed_power_eirp` because `off_axis_recovery_verified` is `false`, and multi-survey `fixed_power_eirp` combining BL-692 with `parkes_uwl_barrett_2025` under weakest-link provenance `v0.5.0-R4` because Parkes UWL has no blinded `reproduced_archive` recovery artifact yet; primaries-only BL-692 `fixed_power_eirp` remains promoted to `verified_channels_only`). The release statement:

> The infrared channel remains in illustrative calibration. JWST identified background galaxies at two candidate positions. Our W3 experiments measure how often close blends survive screening, while the number expected to enter the selected stellar sample remains uncertain enough to reverse the model ranking. For radio, we can report the sensitivity of the archived Breakthrough Listen observations to explicitly defined beacon powers. A conditional comparison becomes eligible once recovery for that signal class is validated. The archive does not determine the distribution of transmitter powers in the Galaxy.

The full ruling (`v0.2.3-R7`) and the experiments that would lift each quarantine are in [`docs/PLANNING_LEDGER.md`](docs/PLANNING_LEDGER.md) §5–§6.

---

## Architecture & Scientific Invariants

Every model, survey, and pull request is governed by six CI-enforced invariants (see [`SPEC.md`](SPEC.md)):

1. **Bipartite Factor Graph:** All hypotheses and surveys bind to a single canonical `data/parameters.yaml` registry with `astropy.units` enforcement.
2. **Three-Tier Stratification:** Predictive physical models (Tier 1), rate-constrained models (Tier 2), and unfalsifiable/monoculture claims (Tier 3) are never scored in the same pool.
3. **Zero-Emission Invariance:** Setting a channel's detectable emission probability to `0.0` must return a likelihood ratio of exactly `1.0` across all expansion models.
4. **Strict Non-Double-Counting:** Surveys declare a `pointing_group_id`; joint inference rejects duplicate conditioning on overlapping observations.
5. **Explicit Spatial Geometry:** Expansion kernels explicitly parameterize `thin_disk_2d`, `thick_disk_3d`, and `finite_disk_3d` (`R_gal = 15 kpc`, uniform or exponential density) so 2D scaling symmetries and infinite-disk boundaries are tested rather than assumed.
6. **Strict Provenance Tagging:** Every dataset declares its `data_tier` (`published_catalog`, `reproduced_archive`, `illustrative_calibration`, or `synthetic_proxy`). Default headlines enforce `verified_channels_only`; illustrative channels enter only via explicit `--include-illustrative`.

---

## Quickstart (100% Offline Out of the Box)

Requires Python 3.11–3.13 (<3.14), [`uv`](https://docs.astral.sh/uv/), and Node.js 20+ (only if building the web UI). All verified catalogs and calibration artifacts are already committed and SHA-256 locked under `data/`—no network access is needed to validate, test, or run the desk.

```bash
# 1. Install Python dependencies
uv sync

# 2. Validate all YAML schemas, Astropy units, locked SHA-256 hashes, offline recomputations, mission registry and ledger (62/62)
uv run fermi-desk validate

# 3. Run the offline Scientific CI test suite (non-loopback sockets hard-blocked).
#    The full suite takes about 25 minutes. Data-Lane contributors do not need it: step 2
#    (`fermi-desk validate`) plus the 10-15 minute Pilot Mission 1 path under "Contributing"
#    below is the whole onboarding.
uv run pytest -v

# 4. Run flagship macro comparisons (2D baseline, verified fixed-power marks, multi-survey BL-692 + Parkes UWL, 3D EIRP, and finite disk + T marginalization)
uv run fermi-desk compare --geometry thin_disk_2d --radio-mode flat_probability --seed 42
uv run fermi-desk compare --geometry thin_disk_2d --radio-mode fixed_power_eirp --radio-mark beacon_1e15_w --seed 42
uv run fermi-desk compare --geometry thin_disk_2d --radio-mode flat_probability --radio-surveys bl_enriquez_2017_692,parkes_uwl_barrett_2025 --seed 42
uv run fermi-desk compare --geometry thick_disk_3d --radio-mode distance_scaled_eirp --seed 42
uv run fermi-desk compare --geometry finite_disk_3d --radio-mode flat_probability --seed 42
uv run fermi-desk compare --geometry finite_disk_3d --disk-profile exponential --radio-mode flat_probability --seed 42
uv run fermi-desk compare --geometry finite_disk_3d --radio-mode flat_probability --marginalize-lookback --seed 42

# 5. v0.2.1: merge the 119,947 Gaia DR3 background stars into the 692 beams (off-axis attenuation)
uv run fermi-desk compare --geometry thin_disk_2d --radio-mode distance_scaled_eirp --pointing-merge-policy union_targets_by_pointing --seed 42
```

`--marginalize-lookback` integrates the lookback window `T` over the registry's log-uniform prior (`50 kyr–10 Myr`) in likelihood space via 16-node Gauss–Legendre quadrature in `ln T`; expect roughly 40 s (`thin_disk_2d`), 95 s (`finite_disk_3d`), or 2.5 min (`thick_disk_3d`). Every `compare` run writes a deterministic JSON `RunReceipt` (git SHA, RNG seed, active surveys, data tiers, `results_sha256`) to `runs/`.

### Drill-Downs, Adversary & Deterministic BOED Queue (Offline)

```bash
uv run fermi-desk ir-drilldown --seed 42               # Gate #2, unWISE gate, large-N campaign vs. synthetic grid + D/E anchors
uv run fermi-desk adversary run --seed 42              # HIP 1692, Dec sign flip, GBT pointing headers, COSMIC Table 3 gate, 16 beam pairs, D/E, symmetry, validity
uv run fermi-desk background-field                     # v0.2.1 background field: counts, pointing audit, realized vs. predicted EIG
uv run fermi-desk gaia-dr4-audit                       # v0.3.0 Pilot Mission 3: Gaia DR4 astrometric audit of the 692 BL primaries
uv run fermi-desk queue seed                           # Seed/refresh SQLite BOED queue (non-destructive on existing runs)
uv run fermi-desk queue rebuild                        # Regenerate runs/board.json + runs/queue.sqlite from the tree (missions, ledger, jobs)
uv run fermi-desk queue list
uv run fermi-desk queue claim lookback_window_t_sweep --by you
uv run fermi-desk queue run lookback_window_t_sweep --seed 42
uv run fermi-desk queue replay lookback_window_t_sweep # Reproduces output_sha256 byte-for-byte
```

### Interactive Research Desk (FastAPI + React/TypeScript/Vite, 100% Offline)

```bash
cd web && npm ci && npm test && npm run build && cd .. # Vitest suite + production bundle -> web/dist
uv run fermi-desk serve                                # [http://127.0.0.1:8000](http://127.0.0.1:8000) (UI at /, API at /api/*, docs at /docs)
# UI hot-reload dev: run `uv run fermi-desk serve` and, in web/, `npm run dev` (proxies /api)
uv run fermi-desk serve --host 0.0.0.0 --read-only     # LAN/public bind: queue Run/Replay return 403 (CLI only)
```

`serve` fails closed (exit code `2`) on any non-loopback `--host` unless `--read-only` is passed, preventing unauthenticated synchronous compute jobs from being exposed over the network.

### Production Read-Only Serving (Docker, `v0.5.0`)

```bash
# The image runs `fermi-desk validate` and `fermi-desk queue rebuild` at build time, then serves as a non-root user
docker compose build --build-arg GIT_SHA="$(git rev-parse HEAD)" && docker compose up -d
curl -s http://127.0.0.1:8000/api/health

# Or build and run the image directly (as in the Dockerfile header)
docker build --build-arg GIT_SHA="$(git rev-parse HEAD)" -t fermi-desk:0.5.0 .
docker run --rm -p 8000:8000 --read-only --tmpfs /tmp fermi-desk:0.5.0

# The container's command; the same line works without Docker after `fermi-desk queue rebuild` and a web build
uv run fermi-desk serve --host 0.0.0.0 --port 8000 --read-only --prewarm --allowed-seeds 42 --static-dir web/dist
```

In `--read-only` mode the API answers only the seeds in `--allowed-seeds` (default `42`; any other seed is HTTP `400` with the equivalent local CLI command), refuses the ~17-minute marginalized + merged comparison, and opens `runs/queue.sqlite` strictly read-only with zero writes (HTTP `503` if the queue was not pre-seeded). `fermi-desk queue rebuild` regenerates `runs/queue.sqlite` and `runs/board.json` atomically from one snapshot of the tree (mission registry, append-only `ledger/`, built-in jobs); `GET /api/board` serves that board and answers HTTP `503` on a read-only host where it was not prebuilt. `--prewarm` fills the seed-42 caches before the port opens. The app has no authentication or rate limiting: put a TLS-terminating reverse proxy in front of it and throttle `POST /api/compare` there (see [`compose.yaml`](compose.yaml) and `SPEC.md` §4.5).

### Opt-In Live Archive Scripts (Never Run by `pytest` or `serve`)

```bash
uv run python scripts/fetch_bl_692.py                          # Re-fetch BL 692 primary catalog + Gaia DR3 parallaxes
uv run python scripts/run_wise_control_experiment.py           # Gate #1: multi-patch AllWISE sigma_sys controls (|b| > 30 deg default)
uv run python scripts/run_wise_fits_gate2.py --seed 42         # Gate #2: IRSA W3 Atlas FITS pre-fetch-frozen withheld experiment
uv run python scripts/run_bl692_recovery_audit.py --dry-run    # v0.4.0 BL-692 cadence injection-recovery runner (offline dry-run)
uv run python scripts/fetch_parkes_uwl_barrett_2025.py --dry-run  # v0.5.0 Parkes UWL Table 1 + sensitivity-ledger fetcher (offline dry-run)
```

---

## Repository Structure

```text
├── SPEC.md                       # Master architecture, data contracts, and core invariants
├── AGENTS.md                     # Universal scientific & engineering laws, two-lane boundary, CLI verbs + §5 handoff protocol
├── CITATION.cff                  # Citation metadata (CFF 1.2.0; Zenodo Concept DOI 10.5281/zenodo.25074921)
├── DESIGN.md                     # UI legibility, data-tier colors, and offline visualization rules for web/
├── skills/contribute/SKILL.md    # Agent Skill: the claim → run → validate → replay → submit procedure (v0.3)
├── docs/
│   ├── PLANNING_LEDGER.md        # Locked SHA-256 hashes, canonical baselines, and chronological rulings
│   ├── V0_2_ROADMAP.md           # v0.2 sprint roadmap (finite disk, 288k union merge, unWISE, large-N)
│   ├── V0_3_SPEC.md              # Locked v0.3 Bring-Your-Own-Agent (BYOA) swarm protocol specification
│   ├── V0_4_FIXED_POWER_BLUEPRINT.md  # v0.4 fixed-power radio channel blueprint
│   ├── V0_5_MULTI_SURVEY_RADIO_BLUEPRINT.md  # v0.5 multi-survey radio & per-beam sensitivity ledger blueprint
│   ├── V0_1_2_GATE_2.md          # Predeclared Gate #2 real-FITS methodology and withheld results
│   └── MILESTONE_*.md            # Historical v0.1 milestone briefs (M1–M3)
├── data/
│   ├── parameters.yaml           # Canonical Astropy-validated physical Parameter Registry
│   ├── hypotheses/               # Tier 1–3 hypothesis definitions + beacon_1e13/1e15/1e17_w.yaml marks (v0.4.0)
│   ├── surveys/                  # Calibrated survey metadata and pinned artifact hashes (incl. opt-in parkes_uwl_barrett_2025.yaml)
│   ├── catalogs/                 # Locked published_catalog targets (bl_692_targets.csv, parkes_uwl_barrett_2025_targets.csv)
│   │   ├── bl_gbt_lband_background_summary.json   # Locked reproduced_archive Gaia DR3 background field (v0.2.1)
│   │   ├── bl_692_gaia_dr4_overlay.json           # Locked reproduced_archive dual-mirror-verified Gaia DR4 audit overlay (v0.3.0, Mission 3)
│   │   └── parkes_uwl_barrett_2025_ledger.json    # Locked published_catalog Parkes UWL per-beam sensitivity ledger (v0.5.0)
│   ├── calibrations/             # Locked reproduced_archive WISE Gate #1 & Gate #2 artifacts
│   │   ├── unwise_w3_gate_withheld.json           # Locked reproduced_archive unWISE W3 fresh-split gate (v0.2.2)
│   │   ├── wise_large_n_false_alarm.json          # Locked reproduced_archive large-N W3 false-alarm campaign (v0.2.3)
│   │   └── bl692_fixed_power_recovery.json        # Locked reproduced_archive blinded BL-692 cadence recovery (v0.4.0)
│   ├── adversary_claims/         # Structured catalog/methodology anchor claims (HIP 1692, Hephaistos, MWA Vela)
│   │   ├── isaacson_2017_dec_sign_flip.yaml       # Isaacson (2017) -10° erratum + pinned pointing overlay (v0.2.1)
│   │   └── cosmic_table3.yaml                     # VLA COSMIC Table 3 integrity claim & v0.5.0 commensal ingest gate (v0.4.1)
│   ├── intake/trust_root.pub     # Pinned maintainer Ed25519 verifying key (v0.3.0c-witness)
│   └── missions/                 # v0.3+ mission registry: <job_id>/spec.json (frozen Phase-0) + assignment.json (witnessed Tier-1)
│       ├── finite_disk_prior_sensitivity_grid/    # Pilot Mission 1 (Tier-0, Data Lane; open)
│       ├── wise_low_latitude_crowding_boundary/   # Pilot Mission 2 (Tier-1, Data Lane; witnessed drand round 34385204; open)
│       ├── gaia_dr4_bl692_astrometric_audit/      # Pilot Mission 3 (Tier-1, Methods Lane; completed by pinned overlay)
│       └── bl692_fixed_power_recovery_audit/      # BL-692 fixed-power cadence recovery (Tier-1, Methods Lane; completed by v0.4.0 artifact)
├── ledger/                       # v0.3 append-only ledger: one immutable <record_id>.json per attempt (empty until the first admission)
├── scripts/                      # Opt-in live archive fetchers with SHA-256 provenance receipts
│   ├── run_unwise_gate.py                         # unWISE W3 two-stage gate: dry-run / fetch / promote (v0.2.2)
│   ├── run_wise_large_n_controls.py               # Large-N W3 false-alarm campaign: dry-run / fetch / promote (v0.2.3)
│   ├── run_wise_low_latitude.py                   # Pilot Mission 2 runner: dry-run / fetch / verify-requery (v0.3.0)
│   ├── run_gaia_dr4_bl692_audit.py                # Pilot Mission 3 runner: dry-run / fetch / verify-mirror / promote (v0.3.0)
│   ├── run_bl692_recovery_audit.py                # BL-692 HTTP-Range cadence injection-recovery runner (v0.4.0)
│   └── fetch_parkes_uwl_barrett_2025.py           # Parkes UWL Barrett et al. (2025) fetcher & ledger promoter (v0.5.0)
├── src/fermi_desk/               # Schemas, physics kernels, Bayesian engine, Adversary, Queue, CLI, API
├── web/                          # React + TypeScript + Vite interactive desk (7 views, native-SVG charts, zero chart bloat)
├── Dockerfile, compose.yaml      # Read-only production image and example deployment (v0.2.3+)
├── docker/intake-validator.Dockerfile             # Stage-6 no-egress Data-Lane validator image (v0.3)
└── tests/                        # Offline Scientific CI invariants, API, intake and regression tests
```

---

## Contributing (Humans & AI Agents)

### $0 Offline Onboarding Mission (`finite_disk_prior_sensitivity_grid`)

The first contribution needs no account, no API key and no network: a Tier-0 Data-Lane mission that maps how far structural priors (`R_gal`, disk profile, `T` prior) move the verified headline, in 10 frozen cells. Measured on a desktop CPU: about 6 minutes for the run and 6 for the replay (30–47 s per cell), so 10–15 minutes end to end.

```bash
uv sync
uv run fermi-desk queue seed
uv run fermi-desk queue list                                                   # both tiers; the mission is in the Tier-0 table
uv run fermi-desk queue show finite_disk_prior_sensitivity_grid                # spec digest, lane, tier, qualified-null criteria, typed steps
uv run fermi-desk queue claim finite_disk_prior_sensitivity_grid --by <github-login>
uv run fermi-desk queue run finite_disk_prior_sensitivity_grid --seed 42       # ~6 min, 100% offline
uv run fermi-desk queue replay finite_disk_prior_sensitivity_grid              # ~6 min; the replay is the mission's recovery control
uv run fermi-desk submit finite_disk_prior_sensitivity_grid --by <github-login>
```

Run it from a clean checkout of `main` (the record carries the exact commit; `runs/` is git-ignored, so the commands above leave the tree clean). `submit` writes `runs/submissions/<job_id>/<attempt_id>/envelope/` (the new files a pull request adds under `artifacts/` and `ledger/`, and nothing else), validates it with `fermi-desk validate --artifact-only`, and writes the 5-part pull-request body `PR_HANDOFF.md`. The outcome is whatever the frozen decision rule gives: a null and a failed screen are both results. Rules for agents are in [`AGENTS.md`](AGENTS.md); the step-by-step procedure, including the witnessed Tier-1 mission, is in [`skills/contribute/SKILL.md`](skills/contribute/SKILL.md).

### Ground Rules

Null results, exposed assumptions, and failed screening rules are first-class contributions here. There is no quota for "surprising findings."

1. Read [`SPEC.md`](SPEC.md), [`AGENTS.md`](AGENTS.md), [`docs/PLANNING_LEDGER.md`](docs/PLANNING_LEDGER.md), [`docs/V0_3_SPEC.md`](docs/V0_3_SPEC.md), and [`docs/V0_2_ROADMAP.md`](docs/V0_2_ROADMAP.md) before modifying models or data.
2. Never overwrite locked artifacts under `data/catalogs/` or `data/calibrations/`, and never tag synthetic or illustrative numbers as `published_catalog` or `reproduced_archive`.
3. Ensure `uv run pytest -v`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run fermi-desk validate`, and (if touching UI) `web/` `npm run typecheck && npm test && npm run build` pass cleanly offline before opening a pull request.
4. Include the deterministic `RunReceipt` (`results_sha256` and `rng_seed`) for any quantitative claim.

---

## Data Acknowledgments

Upstream astronomical data retrieved by scripts in this repository remains subject to the respective archive citation and usage policies:
- **Breakthrough Listen** (Enriquez et al. 2017, *ApJ* 849, 104; Isaacson et al. 2017, *PASP* 129, 054501; Wlodarczyk-Sroka et al. 2020, *MNRAS* 498, 5720).
- **CDS VizieR** (`J/PASP/129/E4501`, DOI: `10.26093/cds/vizier`).
- **ESA Gaia DR3 and Gaia DR4** (Gaia Collaboration; DR4 retrieved through the ESA Gaia archive and Gaia@AIP TAP services).
- **NASA/IPAC IRSA** (AllWISE / NEOWISE) and **Project Hephaistos** (Suazo et al. 2022, 2024; Ren et al. 2026; Zackrisson et al. 2026).

---

## License

This project is licensed under the **MIT License** — see the [`LICENSE`](LICENSE) file for details.