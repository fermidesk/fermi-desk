# v0.3 Specification: Bring-Your-Own-Agent (BYOA) Swarm Protocol

- **Status:** Shipped in `v0.3.0` (released 2026-12-10). This document remains the locked architectural record; the implementation and its ratified rulings (`v0.3.0-P1` to `v0.3.0-P7`, `v0.3.0-M3-R1` to `v0.3.0-M3-R3`) are in `SPEC.md` §4.6, and release state is in `docs/PLANNING_LEDGER.md`. (Original target: `v0.3.0`, immediately following the `v0.2.3` public launch.)
- **Decision Date:** 2026-11-28
- **Target Repository:** `https://github.com/fermidesk/fermi-desk` (Free GitHub Organization)
- **Public Observatory:** `https://fermidesk.org` (stateless, cache-bound `--read-only` container)
- **Grounding Audits:** Claude Fable 5.2 Landscape Study (2026-11-27) + GPT-6.2 Astra Defensive & Integrity Audit (2026-11-28)
- **Implementation Rulings:** `v0.3.0-P1` to `v0.3.0-P7` (`SPEC.md` §4.6). This document was brought in line with them in `v0.3.0c`; where a ruling is cited below, `SPEC.md` §4.6 holds its full text.

---

## 1. Mission & Non-Negotiable Boundary

`v0.3` opens `fermi-desk` to external human operators and their own coding/research agents (**BYOA**) without adding user accounts, server-side compute sandboxes, or a hosted multi-agent cluster. External operators execute compute sweeps and astronomy archive queries locally on their own compute and API budgets, then submit verifiable pull requests gated by base-branch offline validation and independent archival verification.

### Preserved `v0.2.3` Substrate (Do Not Break)
- `fermidesk.org` stays a lean, stateless, cache-bound `--read-only` FastAPI + React/Vite container (`--allowed-seeds [42]`, `--prewarm`, pre-seeded read-only `runs/queue.sqlite`, zero runtime DB writes).
- All `v0.1.x` and `v0.2.x` locked empirical artifacts remain immutable (protected by `.gitattributes -text` and SHA-256 verification inside `fermi-desk validate`).
- All six core invariants (`SPEC.md` §2), `verified_channels_only` default headline isolation, Tier-3 monoculture quarantine, socket-blocked offline `pytest`, and deterministic `output_sha256` replay remain strictly enforced.

### Explicit Exclusions & Deferrals for `v0.3.0`
- **Skipped outright:** A2A + Signed Agent Cards, zkTLS (TLSNotary / Reclaim), GitHub Agentic Workflows (`gh-aw`), `pull_request_target`, draft-PR `claims/` lease files, proposal tournaments on shared holdouts, cash bounties, and ranked contributor leaderboards.
- **Deferred until empirically triggered (§9):** Hosted read-only MCP adapter and advisory LLM code-lane reviewer.

---

## 2. Repository Hosting & Two-Lane Scientific Authority

### 2.1 GitHub Organization Migration (Pre-`v0.2.3` Launch)
Before public launch and the first Zenodo DOI release, transfer the repository into a **Free GitHub Organization** (`github.com/fermidesk/fermi-desk`):
- Preserves clean observatory branding matching `fermidesk.org`, permanent Zenodo citation URLs, multi-repo headroom, and native Merge Queue eligibility.
- **Security Note:** Organization-level *Require workflows to pass* (base-pinned required workflows) requires GitHub Enterprise Cloud, not GitHub Free. Therefore `v0.3` MUST enforce the owner-dispatched trust boundary in §4 regardless of org status.

### 2.2 Two-Lane Split (By Scientific Authority)
Every external pull request must fit cleanly into exactly one lane:

| Lane | Allowed Paths | Scientific Authority | Acceptance Path |
|---|---|---|---|
| **Data Lane** | `artifacts/<job_id>/<attempt_id>/...` and `ledger/<record_id>.json` (strictly new regular files, never overwrites or deletes) | Bounded execution of an **already-frozen, maintainer-approved** mission spec | Owner-dispatched default-branch validation (§4) + archival audit (§5) + exact-tree commit import |
| **Methods Lane** | Any change to `src/`, `tests/`, `scripts/`, `data/surveys/`, `data/hypotheses/`, `data/parameters.yaml`, `data/adversary_claims/`, `data/missions/`, `AGENTS.md`, `skills/`, `.github/`, `pyproject.toml`, `web/` | Redefines methods, query templates, schemas, forward models, eligibility cuts, or what counts as evidence | Issue sponsorship required before PR; human methods review + clean staging-branch execution + fresh prospective assignment before confirmatory use |

- External PRs **never** edit `runs/board.json`, `runs/queue.sqlite`, existing `ledger/` files, or locked `data/catalogs/` and `data/calibrations/` artifacts.
- `runs/board.json` and `runs/queue.sqlite` are regenerated atomically from a single accepted `main` commit during deployment (`fermi-desk queue rebuild`: temporary file plus `os.replace`) and publish their `as_of_commit` and generation timestamp.

---

## 3. Agent Discovery, Onboarding & Dispatch Contract

No custom network protocol is required in `v0.3.0`. The discovery and execution contract is 100% repo-native and typed:

1. **`README.md` Cold-Start Entry:** Surfaces the `$0` offline Tier-0 onboarding mission (`finite_disk_prior_sensitivity_grid`), measured local runtime, and exact CLI commands directly at the top of the contributing section.
2. **Root `AGENTS.md` (Lean Invariant Contract):** Concise, imperative specification of the six scientific laws, two-lane path boundaries, CLI verbs, and the 5-part handoff schema. Ship no `CLAUDE.md` (or a one-line `@AGENTS.md` import only) so harness instruction discovery never shadows `AGENTS.md`.
3. **Procedural Skill (`skills/contribute/SKILL.md`):** Follows the AAIF Agent Skills `SKILL.md` frontmatter specification and holds the step-by-step claim → run → validate → replay → submit loop, explicitly referenced from `AGENTS.md` and `README.md`.
4. **Typed `/api/queue` JSON Surface:** Returns versioned, schema-validated entries containing `job_id`, `tier`, `lane`, `expected_eig_bits`, `eig_bits_per_hr`, `spec_sha256`, `evidence_status`, `issue_url`, and **typed CLI verb + structured argument fields** (`cli_invocation`: `{executable, verb[], args{}, inputs[]}`)—never raw shell strings to be executed blindly by an agent. `GET /api/board` serves the materialised `runs/board.json` (HTTP `503` on a read-only host where it was not prebuilt).
5. **Deterministic CLI Surface (`fermi-desk`):**
   - `fermi-desk queue list` / `queue show <job_id>`
   - `fermi-desk queue claim <job_id>` (opens or formats a claim request on the canonical job issue; never grants exclusivity on its own)
   - `fermi-desk queue run <job_id>` (local execution + provenance manifest generation)
   - `fermi-desk validate --artifact-only <dir>` (strict data-lane validator entrypoint)
   - `fermi-desk queue replay <job_id>`
   - `fermi-desk submit <job_id>` (assembles the data-lane envelope, append-only `ledger/` record, and structured 5-part PR handoff)
6. **Structured 5-Part PR Handoff Schema:** Every submission renders five mandatory typed sections into the PR body: (1) Question & Spec Digest, (2) Frozen Assignment / Witness Reference, (3) Input & Method Provenance, (4) Quantitative Result, Uncertainty & Controls, and (5) Reproducibility & Deviations.

---

## 4. Authoritative Safe-CI & Pre-Parser Hardening

Because `pull_request_target` is blocked by default in public GitHub repos starting 2026-12-02 and base-pinned required workflows require GitHub Enterprise Cloud, **fork-triggered CI has zero merge or promotion authority**.

### 4.1 GitHub Repository Settings (Mandatory Floor)
- Actions fork approval: **Require approval for all external contributors** (do NOT drop to first-time-only; leave untrusted fork workflows unapproved).
- Open PR limits: **2 concurrent open PRs per outside account**, with **draft PRs explicitly counted** and account-age / merged-history exemptions **disabled** during the pilot.
- Branch protection on `main`: forbid force pushes and deletion; deploy workflows hold no general write access to `main`.
- Zero `pull_request_target` triggers, zero `workflow_run` artifact consumers of untrusted fork outputs, and zero secrets accessible to any fork-triggered job.

### 4.2 Authoritative Data-Lane Validation Pipeline (7 Stages)
1. **Receive Envelope:** External contributor opens a fork PR containing only new Data-Lane files. No upstream workflow checks out fork code or interpolates PR titles/bodies/branches into shell expressions.
2. **Owner-Dispatched Validation:** Maintainer triggers `repository_dispatch` (`event_type: validate-data-v03`) on `main` passing **only** a bounded positive integer PR number. The workflow on `main` resolves at default-branch commit `B`, fetches PR metadata from the fixed upstream repo, verifies `state == open`, `base.ref == main`, and `base.sha == B`, and records head SHA `H`.
3. **Trusted Environment:** Fresh GitHub-hosted runner checks out `main` at `B` using a full-SHA-pinned checkout action (`persist-credentials: false`, no LFS/submodules), read-only token (`contents: read`, `pull-requests: read`), zero project secrets, zero OIDC/cache reuse.
4. **Immutable Tree & Blob Acquisition:** Resolve `B` and `H` to Git tree OIDs via the GitHub Git Database API. Walk differing subtrees by immutable OID (never `git clone` fork code, never rely on the 3,000-file `list pull request files` endpoint alone). Fail closed if any modified tree sits outside allowed Data-Lane roots or if API pagination truncates.
5. **Pre-Parser Structural Gate (Before Parsing Any Bytes):**
   - Allow strictly **new regular files (`100644`)** matching exact ASCII per-job path templates. Reject executable bits, symlinks, gitlinks/submodules, deletes, moves, overwrites, `..`, non-ASCII paths, and case-fold collisions.
   - Hard inventory bounds (pilot ceilings): `<= 32` changed blobs, each strictly `< 5 MB`, `<= 12 MiB` aggregate, `<= 128` tree reads, `<= 4` directory levels below root.
   - **JSON only** in the public Data Lane (no YAML, FITS, SQLite, pickle, zip/gzip, LFS pointers, or notebooks). Parse via bounded streaming tokenizer before materializing a DOM: UTF-8 only, max nesting depth `16`, max string `4 KiB`, max numeric token `64` bytes; reject duplicate keys, unknown fields, trailing bytes, `NaN`, `Infinity`, and numeric overflow.
   - All 64-bit astronomy IDs (e.g., Gaia `source_id`) MUST remain decimal **strings** end-to-end across Python, JSON, and React.
6. **Isolated Offline Execution & Receipt:** Mount admitted blobs read-only inside an unprivileged, no-egress container (`1 GiB` RAM, `2` CPUs, `64` procs, `5 min` wall cap, zero runner env/tokens/sockets). Run `fermi-desk validate --artifact-only`, deterministic mission replay, socket-blocked tests, and Adversary checks. Require proof that every submitted blob was consumed by a validator. Emit a structured receipt binding `(repo_id, pr_number, B, H, tree_oid, sha256_inventory, validator_version, stage_dispositions)`.
7. **Exact-Tree Admission:** Owner independently verifies the immutable blobs locally (or via clean owner staging branch), checks logical-key uniqueness against latest `main` (`B`), verifies the PR is still open at `H`, composes a single-parent commit on `B` with the exact validated tree, publishes via non-force fast-forward push, links the imported commit, and closes the envelope PR.

---

## 5. Anti-Leakage & Archival Provenance Protocol (Tier-1)

**Core Scientific Guarantee:** `v0.3` proves **prospective assignment on public data**—that every threshold, mask, and statistic was publicly frozen on `main` *before* an unpredictable sky assignment was drawn. (It does not claim a contributor never privately viewed public sky catalogs; internal `v0.2.3` pipelines preserve their stricter pre-fetch invariant separately.)

### 5.1 Choice 2.1 — Witnessed `drand` Quicknet Preregistration
- **Maintainer-Published Data-Lane Missions (Zero Two-Step Wait for Contributors):**
  1. Maintainer commits the frozen Phase-0 mission spec to `main` (hypothesis, competing prediction, eligible sky mask, coordinate frame/epoch, pinned release-qualified tables, exact ADQL template, cuts, frozen calibration floors, recovery/control rules, stopping rules, and qualified-null criteria).
  2. The first trusted upstream `push` run on `main` witnesses `(run_id, head_sha, server created_at, freeze_sha256)`. That run is `.github/workflows/witness-main-push.yml`, the zero-permission `main` push witness: `push` to `main` only, `permissions: {}`, no checkout, no secret, no artifact; one step prints five default `GITHUB_*` variables. The evidence is GitHub's server-side run record, not the job's output.
  3. Wait for the first scheduled `drand` quicknet beacon round at least **30 minutes** after the server receipt. Verify the beacon BLS signature against the pinned quicknet chain hash and public key.
  4. Deterministically derive the assigned sky cones/fields via `SHA-256(frame(protocol_version, job_id, assignment_id, freeze_sha256, chain_hash, u64be(round), verified_randomness))`, every field length-prefixed (`u32be(len) || field`), with canonical pool ordering and golden test vectors. Seed slot 3 is the **`assignment_id`**, the identity of one sky draw, never an operator's `attempt_id` (ruling `v0.3.0-P3`): a reassigned operator gets a new `attempt_id` and reuses the same assignment.
  5. Commit the verified pulse and the drawn cones as `data/missions/<job_id>/assignment.json` on `main` (`fermi-desk intake stamp-assignment`) *before* opening the public assignment issue. The frozen `spec.json` is never edited: its bytes are the freeze. A submission is accepted only if its `spec_sha256` and `assignment_sha256` are the digests of those two blobs on the base commit (ruling `v0.3.0-P2`). External contributors can execute immediately in one PR with zero 30-minute wait.
- **External Confirmatory Proposals (Methods Lane):** Any contributor proposing a new confirmatory sky experiment must merge its frozen Phase-0 spec on `main` first, wait for the witnessed future `drand` round, and only then execute Phase-1 against the newly drawn fields.

### 5.2 Complete-Unit Archival Reconciliation & Audit
- **Pin Every Archive Surface:** Explicitly pin service URL, release name, fully qualified table (`gaiadr3.gaia_source` vs. `gaiadr4.gaia_source` — never silent DR4 substitution after 2026-12-02), column list, units, and `ORDER BY` primary key.
- **Complete Pre-Cut Provenance Manifest (Per Assigned Field, Including Empty Fields):** Record exact ADQL from the trusted template, terminal TAP status, raw response hash, complete pre-cut membership and science-value multiset digests (preserving duplicates), total/distinct counts, per-reason exclusion counts, join multiplicities, and final bound.
- **Hard Truncation Rejection:** Reject `OVERFLOW`, incomplete pagination, or terminal VOTable error tags even on HTTP `200`; distinguish explicit `MAXREC` overflow checks from `SELECT TOP`.
- **Audit Scope (No 59-Row Heuristic):**
  - On small bounded pilot missions (e.g., `<= 8` cones), the independent verifier re-executes **100% of assigned cones** from Phase 0, verifies complete pre-cut multisets and `COUNT(*)` (catching dropped outliers and equal-count substitutions), and replays all downstream cuts and statistics.
  - On larger future missions, audit **100% of inference-critical fields and controls** plus a post-submission `drand`-drawn random sample of whole cones, publishing exact coverage.
- **Rate-Limit Discipline (Shared Runner Safety):** Never trigger live archive queries from untrusted PR events. Run audits locally or in a serialized owner-dispatched network job: max `1` in-flight request per endpoint, `<= 6` data queries per pilot mission, `<= 2` bounded retries with jitter honoring `Retry-After`, stop on repeated `403`/throttling (never rotate IPs), and record `audit_pending` or `archive_drift` cleanly without corrupting offline CI.

### 5.3 Orthogonal Evidence Labels (Never Overloaded)
Every `ledger/` record tracks four independent status fields rather than one collapsed enum:
- `execution_status`: `completed | technical_failure | audit_pending | expired | withdrawn`
- `scientific_outcome`: `qualified_null | qualified_failed_screen | positive_candidate | inconclusive | underpowered | not_applicable`
- `evidence_status`: `offline_replayed | archive_audited(k/K) | independently_retrieved | independent_confirmation | archive_drift`
- `supersession`: `active | superseded_by:<record_id> | corrected_by:<record_id>`

**Who may claim what (rulings `v0.3.0-P6`, `v0.3.0-P7`).** Every record carries `author_role`: `contributor` (the only role a Data-Lane pull request may carry) or `verifier`.
- **Contributor ceilings (`v0.3.0-P6`):** `evidence_status` is exactly `offline_replayed` (Tier-0) or exactly `archive_audited(0/K)` with `K` the number of drawn cones (Tier-1); a Tier-1 record has `closes_job=false`; `supersession` is `active`. A contributor record names no `supersedes_record_id` and no `subject_record_id`. The validator, the Git gate and the importer refuse anything else, including `author_role: verifier` (`forged_verifier_role`).
- **Controlled findings (`v0.3.0-P7`):** `qualified_null`, `qualified_failed_screen` and `positive_candidate` all require passing controls. A `positive_candidate` never closes a job, for any author: promoting one needs Methods-Lane review and an `independent_confirmation`.
- **Verifier admission (`v0.3.0-P7`):** audit, confirmation, drift and correction are verifier records, admitted locally by a maintainer (`fermi-desk intake admit-verifier-record`) against the current tree of `main`, signed with the maintainer's Ed25519 key under the pinned trust root (`data/intake/trust_root.pub`) and imported as a single-parent exact-tree commit. `archive_audited(K/K)` with `closes_job=true` is admitted only for a `qualified_null` whose 100%-cone audit, recomputed at admission from the verifier's re-query, passes. `independent_confirmation` and `archive_drift` never close a job. A verifier never originates a finding.
- **Append-only supersession (`v0.3.0-P7`):** a ledger file is never edited. A record is superseded or corrected by a *new* verifier record that names it (`supersedes_record_id` + `supersedes_as`); the earlier record's superseded state is derived on the board, not written back.

Self-reported `model_family` is logged as opt-in reproducibility telemetry and **never** accepted as proof of independent replication. Promotion to `verified_channels_only` requires 100% audit of inference-critical inputs plus passing frozen sensitivity and control checks.

---

## 6. Coordination, Concurrency & Negative-Result Memory

- **Tier-0 Concurrency (Optimistic):** No leases required. Cheap duplicate runs are linked as independent replays/replications under one scientific identity.
- **Tier-1 Concurrency (Issue-Based Single Assignment):**
  - One canonical GitHub Issue per ready Tier-1 job.
  - First eligible operator comment (ordered by GitHub server timestamp, numeric comment ID for ties) receives a single maintainer-authored grant naming `(operator, job_id, attempt_id, expiry_utc)`.
  - Pilot limits: `1` active Tier-1 lease per operator, `1` per job, `3` active globally, **72-hour** window (one reasoned extension permitted).
  - Expired, withdrawn, or failed assignments stay permanently logged in `ledger/`; reassignment reuses the exact same `drand`-drawn fields so operators cannot abandon unlucky sky draws to roll a new patch.
- **In-Repo Append-Only Ledger (`ledger/`):** One immutable JSON file per attempt; logical-key uniqueness is verified against latest `main` at admission. Only a **`qualified_null`** matching scientific scope, release, and audit requirements closes an open queue job: for Tier-0, a contributor's `offline_replayed` record with passing controls (`v0.3.0-P6`); for Tier-1, a verifier's `archive_audited(K/K)` record (`v0.3.0-P7`); in both cases active (not superseded or corrected) and carrying the digests of the spec and assignment registered now. `underpowered`, `inconclusive`, and `technical_failure` records remain visible on `runs/board.json` without closing the question, and so does any closing claim made outside that authority, with the reason.

---

## 7. `v0.3.0` Launch Pilot Slate (3 Missions)

Before expanding automation, `v0.3.0` launches with three bounded, scientifically discriminating missions (with MeerKAT BLUSE 2026 watchlisted as *blocked on public per-target null-limit catalog release*):

| # | Mission ID | Tier & Lane | Scope & Scientific Decision Rule |
|---|---|---|---|
| **1** | `finite_disk_prior_sensitivity_grid` | Tier-0 · Data Lane | **Zero-cost (`$0` API, 100% offline) onboarding mission.** Sweeps $R_{\text{gal}}$, disk density profile, and $T$ prior on the frozen `v0.2.3` engine to map structural prior sensitivity of `earth_unreached` (`v0.2.0-R4`). Frozen in `data/missions/finite_disk_prior_sensitivity_grid/spec.json`: 10 cells of `finite_disk_3d` (`flat_probability`, `verified_channels_only`, lookback marginalised over 16 Gauss–Legendre nodes, `n_mc` 20000, seed 42) — $R_{\text{gal}} \in \{12, 15, 20\}$ kpc × {uniform, exponential} at the canonical $T$ prior, and the $T$ priors `[5e-5, 1e-3]` and `[2e-5, 5e-2]` Gyr × the two profiles at 15 kpc. Controls: the operator's replay must reproduce all 10 cell digests. Decision: `qualified_null` iff max \|headline log10 BF\| < 0.5 over the 10 cells. Proves end-to-end contributor flow in ~10–15 minutes (measured: about 6 minutes per pass, run plus replay). |
| **2** | `wise_low_latitude_crowding_boundary` | Tier-1 · Data Lane | **Flagship discriminating archival mission (locked Option A — W3 image centroid, per ruling `v0.2.3-R1`).** The statistic is the frozen Gate #1 Gaussian-windowed W3 centroid on 60" AllWISE Atlas cutouts against Gaia DR3 positions propagated to 2010.5, evaluated at the locked `0.4356"` floor (SHA-256-pinned, never refitted). The AllWISE *catalog* offset is an audit column only: testing a multi-band catalog position against a W3 floor returns zero false alarms by construction. `6` maintainer-witnessed `drand`-drawn cones of `2°` radius from a canonical deterministic pool wholly inside `10° < \|b\| < 30°` (clear of LMC/SMC/M31, `>= 12°` apart, `>= 6°` from every Gate #1, unWISE and large-N patch centre), at most `24` isolated M dwarfs per cone (`<= 144` stars) under the Gate #1 cuts, against pinned `gaiadr3.gaia_source` + IRSA `allwise_p3as_psd`, with a 100% full-cone audit of the pre-cut multisets. **JSON-only Data Lane, zero FITS in Git:** each cutout is bound by its SHA-256 and its `coadd_id`. Result: exact Clopper–Pearson 3σ/4σ/5σ rates against the locked `\|b\| > 30°` baseline (`41/1,248 = 3.29%`). Control: one `synthetic_proxy` pipeline-liveness injection per measured star, the whole source displaced `6"` on an Atlas-scale stamp (Gaussian PSF FWHM `13.69"`, the Gate #2 empirical Atlas PSF, SHA-256-pinned), judged by the unretuned screen; `>= 96` injected and `>= 90%` recovered (methods audit: `98.5%` at W3 SNR 8, `100%` at SNR 20). The queue's `expected_eig_bits = 0.0019` is the registered illustrative `I(C;K)` formula of ruling `v0.2.3-R4` at `n = 144`, not a forecast of this measurement. Either answer moves the desk: holding false-alarm control opens the Galactic disk; crowding breakdown establishes an empirical latitude floor. |
| **3** | `gaia_dr4_bl692_astrometric_audit` | Tier-1 · Methods Lane (issue-sponsored) | **Timely post–Dec 2 frontier audit.** Queries newly released `gaiadr4.gaia_source` + binary/astrometric solutions against the 692 Breakthrough Listen primaries as a non-destructive pinned overlay (leaving `bl_692_targets.csv` untouched): checks for new `HIP 1692`-class parallax/EIRP jumps, tests whether two-parameter DR3 primaries (`HIP 34104`, `HIP 77349`) gain full parallaxes, and audits the 170 ID-less primaries. |

**Completion note (`v0.3.0`):** Pilot Mission 3 is completed by the pinned, dual-mirror-verified overlay `data/catalogs/bl_692_gaia_dr4_overlay.json` (`reproduced_archive`, SHA-256 `51ff0873…`; `aip_gaia_tap` primary and `esa_gaia_tap` verifier, identical over all 692 targets). Its frozen decision rule gives `qualified_null`: no major EIRP shift among the 475 evaluable DR3-parallax baselines, with `HIP 1692` steady at `1.008×`. The three major shifts are first Gaia parallaxes on the legacy-distance baseline. The two-parameter DR3 primaries both gained Gaia DR4 parallaxes (`HIP 34104` `1.028×`, `HIP 77349` `2.50×`). Because the audit runs in the Methods Lane over a fixed catalog, it has no witnessed assignment and no ledger record (`SPEC.md` §4.6, ruling `v0.3.0-M3-R1`). Missions 1 and 2 are frozen and open for contributors.

---

## 8. Five-Pillar Contributor Incentive Stack (Anti-Slop + Anti-Ghost-Town)

1. **Citable Scholarly Credit:** Ship root `CITATION.cff`, enable GitHub-to-Zenodo versioned DOI archiving on every milestone release, attribute merged contributors using standardized **CRediT roles** (`Investigation`, `Data Curation`, `Validation`, `Methodology`, `Software`) with optional **ORCID**, and publish clear co-authorship eligibility rules for synthesis papers.
2. **Outcome-Neutral Qualified Attribution:** EIG ranks queue priority only—never paid as cumulative points. Qualified nulls and qualified `failed_screen` runs earn full equal attribution; underpowered, all-masked, or truncated runs earn at most diagnostic/curation credit and never close a scientific question.
3. **Chronological Provenance Ledger & Reuse Credit (No Ranked Leaderboards):** Render a chronological Contributions & Provenance view on `fermidesk.org` attributing the human operator as accountable author alongside opt-in harness/model telemetry (`harness`, `model`, `code_sha`, `output_sha256`). Automatically link and credit downstream missions that reuse a contributor's forward model, calibration artifact, or regression test.
4. **Adversary Hall of Findings:** Prominently credit contributors whose agents expose real upstream catalog errata, geometric flaws, or soundness bugs in `fermi-desk validate` itself—strictly gated on shipping a minimal offline regression test.
5. **Zero-Cost On-Ramp & Visible Frontier Deltas:** Keep Mission 1 `$0`/offline in `README.md`, publish measured local cost/wall-time dry runs on every Tier-1 card, and attach a concrete **"What Changed on the Desk"** delta to every merged Tier-1 or Methods contribution.

---

## 9. Deferred Feature Activation & Security Gates (`v0.3.1+`)

Neither deferred feature activates based on an arbitrary contributor headcount; each requires measured bottleneck evidence plus a strict security floor:

| Deferred Feature | Mandatory Demand & Payoff Trigger | Non-Negotiable Security & Stop Gates |
|---|---|---|
| **Hosted Read-Only MCP Adapter** | Over a rolling 30 days, `>= 3` independent operators blocked specifically by shell-less access (or a scheduled institutional pilot), AND `>= 20` paired read-only tasks across `>= 2` clients showing `>= 20` pp higher completion or `>= 30%` lower median latency with zero correctness loss vs. REST+CLI | Separate read-only process/adapter; fixed schemas and byte/rate/time caps; zero subprocesses, writes, arbitrary URLs, filesystem access, secrets, or archive proxying; strict host/origin validation; instant kill-switch back to REST |
| **Advisory LLM Code-Lane Reviewer** | Sustained `>= 2` owner hours/week in Methods review for `4` consecutive weeks, AND a blind retrospective over `>= 30` adjudicated diffs (defects + clean controls) achieving `>= 80%` actionable precision, `>= 20%` net human time savings, and zero authority violations | Maintainer-dispatched only; base-owned policy; diff treated strictly as untrusted data; tool-free model (no shell/network/files/secrets) behind a narrow inference broker; fixed schema capped at `<= 3` findings; advisory only (never approves, merges, or promotes); monthly cost cap & injection regression fixtures |

---

## 10. `v0.3.0` Implementation & Release Acceptance Checklist

- **P0 — Trusted Intake & Validator:** Immutable Git tree/blob gate, pre-parser streaming JSON validator, `fermi-desk validate --artifact-only`, owner `repository_dispatch` workflow on `main`, and clean local exact-tree importer. *Acceptance:* benign fork workflow edits cannot execute upstream; changed head, moved base, truncated tree, symlink, malformed JSON, or unconsumed blob all fail closed.
- **P0 — Scientific Registration & `drand` Witness:** Typed Phase-0 registration, `drand` quicknet BLS verifier + deterministic cone sampler with golden vectors, complete pre-cut multiset archival reconciler, and qualified-null control enforcement. *Acceptance:* backdated `frozen_at_utc` cannot alter drawn fields; omitted control star, equal-count ID swap, `OVERFLOW`, and all-masked/zero-recovery runs are caught mechanically.
- **P1 — Onboarding, Ledger & Public Observatory Wiring:** Org migration (`fermidesk/fermi-desk`), `CITATION.cff` + Zenodo hook, root `AGENTS.md` + `skills/contribute/SKILL.md`, typed `/api/queue`, append-only `ledger/`, atomic `runs/board.json` + `runs/queue.sqlite` rebuild, and launch of Pilot Missions 1–3. *Acceptance:* cold-start contributor completes Mission 1 with `$0` API spend; two simultaneous Mission 2 claims produce one grant; throttled archive yields `audit_pending` without breaking offline CI.