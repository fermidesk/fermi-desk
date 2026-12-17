---
name: contribute
description: Contribute a verifiable result to fermi-desk through the v0.3 Data Lane. Use when asked to run, replay or submit a fermi-desk mission (the $0 offline Tier-0 onboarding mission finite_disk_prior_sensitivity_grid, or a witnessed Tier-1 archival mission), to assemble a Data-Lane pull request, or to check whether a change belongs in the Data Lane or the Methods Lane. Covers claim, run, validate, replay, submit, the 5-part PR handoff, and the things this skill must refuse to do.
license: MIT
metadata:
  repository: https://github.com/fermidesk/fermi-desk
  protocol: fermi-desk/v0.3/p0
  spec: docs/V0_3_SPEC.md
---

# Contribute a result to fermi-desk (Data Lane)

A Data-Lane contribution is the bounded execution of a mission whose spec is already frozen on `main` under `data/missions/<job_id>/`. You add new files and change nothing. The repository rules are in `AGENTS.md`; this file is the procedure.

Two facts shape everything below:

- **The outcome is not yours to choose.** The spec freezes the engine or query, the controls and the decision rule. `fermi-desk submit` derives the record's status from the run, and the validator re-derives it. A null, a failed screen and an underpowered run are all valid results.
- **You record what you did, not what was checked.** A contributor record never claims audit or confirmation credit. That is added later by a maintainer.

## 0. Before you start

```bash
uv sync
uv run fermi-desk validate          # every check must pass before you run anything
git status --short                  # must print nothing: the record carries the exact commit
```

Work on a branch of your fork made from the current `main`. If `git status --short` prints anything, commit or stash it first: a run from a modified tree records `code_git_sha: dirty` and cannot be submitted. `runs/` is git-ignored, so the commands below keep the tree clean.

Pick a mission and read its card. Do not skip this: it prints the frozen question, the controls and the qualified-null criteria you will be held to.

```bash
uv run fermi-desk queue seed
uv run fermi-desk queue list
uv run fermi-desk queue show <job_id>
```

## 1. Tier-0 mission: `finite_disk_prior_sensitivity_grid` ($0, offline, 10–15 minutes)

No account, API key or network is needed. The mission runs 10 frozen cells of the finite-Galaxy engine and asks whether any structural prior moves the verified headline past `|log10 BF| = 0.5`.

```bash
JOB=finite_disk_prior_sensitivity_grid          # PowerShell: $JOB = "finite_disk_prior_sensitivity_grid"
uv run fermi-desk queue claim $JOB --by <your-github-login>
uv run fermi-desk queue run $JOB --seed 42      # about 6 minutes; the seed is frozen at 42
uv run fermi-desk queue replay $JOB             # about 6 minutes; must print MATCH=True
uv run fermi-desk submit $JOB --by <your-github-login>
```

What each step is for:

1. **claim** marks the job in your local queue. Tier-0 needs no lease: duplicate runs are welcome replications.
2. **run** executes the 10 cells and records `output_sha256`. Use exactly `--seed 42`; any other seed is refused at submission.
3. **replay** re-executes every cell. It is the mission's recovery control: all 10 replay digests must equal the run's. Without it the record is assembled as a non-closing `inconclusive`.
4. **submit** writes `runs/submissions/<job_id>/<attempt_id>/`:
   - `envelope/artifacts/<job_id>/<attempt_id>/` — `mission_spec.json` (the frozen spec, verbatim), `compute_receipt.json`, `manifest.json`;
   - `envelope/ledger/<record_id>.json` — your record;
   - `PR_HANDOFF.md` — the pull-request body.
   It then runs `fermi-desk validate --artifact-only` over the envelope and exits non-zero if any stage fails.

`queue run` checks the tree first: on a mission job it stops at once, before any cell runs, if `git status --short` is not empty. To run a job again after it is `completed` (for example after a run from a dirty tree, or after pulling `main`), commit or stash your changes and reset the local queue with `uv run fermi-desk queue rebuild`. The job is `open` again, earlier receipts under `runs/queue/` are kept, and you repeat claim → run → replay → submit.

If `submit` reports a failure, read the stage and code it prints and fix the cause (usually a dirty tree, a missing replay, or a run made before pulling `main`). Never edit a file in the envelope by hand: every file is bound by SHA-256, and an edited value fails `grid_*`, `sha256_mismatch` or `outcome_decision_mismatch`.

## 2. Tier-1 mission: witnessed archival run (for example `wise_low_latitude_crowding_boundary`)

A Tier-1 mission queries public archives on your own network and budget. Its sky cones are drawn by a drand quicknet round at least 30 minutes after the frozen spec reached `main`, and are committed as `data/missions/<job_id>/assignment.json`.

1. **Check that it is witnessed.** `uv run fermi-desk queue show <job_id>` must show `assignment status: witnessed`. If it shows `pending_witness`, stop: the cones do not exist yet and there is nothing to run.
2. **Request the claim.** `uv run fermi-desk queue claim <job_id> --by <your-github-login>` prints a comment to post on the mission's canonical issue. It names `job_id`, `spec_sha256` and `assignment_sha256` and grants nothing. Start only after a maintainer replies with a grant naming you and an attempt id (72-hour window, one active Tier-1 lease per operator).
3. **Rehearse offline first.** For `wise_low_latitude_crowding_boundary` the mission's runner is `scripts/run_wise_low_latitude.py`:

   ```bash
   uv run python scripts/run_wise_low_latitude.py --dry-run
   ```

   It re-verifies the frozen spec, the witnessed assignment and the three pinned artifacts, prints the exact ADQL and endpoints, and rehearses the whole run on a synthetic in-memory archive. It makes no network request and writes nothing in the repository. It must end with `DRY RUN PASSED`.
4. **Run exactly the frozen protocol** on exactly the drawn cones, from a clean checkout of `main`, with the attempt id the maintainer granted:

   ```bash
   uv run python scripts/run_wise_low_latitude.py --fetch --by <your-github-login> --attempt-id <granted-attempt-id>
   ```

   The runner issues the frozen ADQL once per drawn cone, records every cone (including an empty one), keeps raw replies and FITS cutouts in the gitignored `data/cache/wise_low_latitude/` (never in the envelope: a cutout is bound by its SHA-256), and applies the rate-limit discipline for you: one request in flight per archive, `Retry-After` honoured, at most 2 retries, a stop after 3 consecutive failures. If it prints `STOPPED`, wait and re-run the same command: it resumes from the cache. Never retry around a failure by hand, never substitute a cone, never top up a short sample, never change your address to get past a block. A cone query that reports `OVERFLOW`, an error, or disagreeing row counts ends the attempt as a `technical_failure` record, which is a valid submission.
5. **Check what it wrote.** `runs/submissions/<job_id>/<attempt_id>/envelope/` holds the `ArchivalSubmission` JSON (one receipt per drawn cone with its complete pre-cut rows, and the mission's result block), the manifest and your ledger record; `PR_HANDOFF.md` is the pull-request body. The runner has already applied the contributor ceilings (`evidence_status` is `archive_audited(0/K)`, `closes_job` is `false`) and run `fermi-desk validate --artifact-only` over the envelope. Only a maintainer's 100%-cone re-query can close a Tier-1 job.

For a Tier-1 mission without its own runner, write the `ArchivalSubmission` JSON (`fermi_desk.intake.schemas.ArchivalSubmission`) yourself under the same rules and assemble the envelope with:

```bash
uv run fermi-desk submit <job_id> --by <your-github-login> --archival-submission <file.json>
```

**Verifiers (maintainer-assigned only).** The independent audit of a submission that is already on `main` re-queries every drawn cone and re-fetches every cutout into a separate cache:

```bash
uv run python scripts/run_wise_low_latitude.py --verify-requery --attempt-id <verifier-attempt-id> --subject-record <record_id> --by <verifier-login>
```

It writes `verifier_requery.json`, the audit note and the verifier's ledger record in the layout `fermi-desk intake admit-verifier-record` reads. It records nothing itself: admission is the maintainer's signed step.

## 3. Open the pull request

1. In your fork, on a branch from the current `main`, copy `envelope/artifacts/` and `envelope/ledger/` into the repository root. They are new files only.
2. Confirm that nothing else changed: `git status --short` must list only paths under `artifacts/<job_id>/<attempt_id>/` and one `ledger/<record_id>.json`.
3. Open one pull request and paste `PR_HANDOFF.md` as its body, unedited.
4. If `main` moves before a maintainer validates the pull request, update your branch: validation is bound to the base commit.

Nothing in the pull request is executed upstream. A maintainer triggers validation from `main`, which reads your files as immutable Git blobs.

## 4. Handoff checklist (the 5-part PR body)

`PR_HANDOFF.md` must contain these five sections, in this order. Check each before you open the pull request.

- [ ] **1. Question & Spec Digest** — the mission question, `job_id`, and `spec_sha256` equal to the SHA-256 of `data/missions/<job_id>/spec.json` on `main`.
- [ ] **2. Frozen Assignment / Witness Reference** — Tier-1: `assignment_sha256`, `assignment_id`, the drand round and the drawn cones. Tier-0: stated as not applicable.
- [ ] **3. Input & Method Provenance** — operator, `code_git_sha` (a commit id, never `dirty` or `unknown`), engine or tables, and every file with its SHA-256.
- [ ] **4. Quantitative Result, Uncertainty & Controls** — the four status fields, the control counts against the frozen floors, the statistic and the decision it gives.
- [ ] **5. Reproducibility & Deviations** — the exact commands to reproduce, the validator verdict (`PASS`), and deviations (none: a deviation fails validation).

## 5. Refuse to do these

Stop and say so, rather than working around any of these.

- **Do not touch a locked artifact.** Never edit, move or delete anything under `data/catalogs/`, `data/calibrations/`, an existing `ledger/` file or an existing `artifacts/` directory. Never edit `data/missions/` in a Data-Lane pull request.
- **Do not self-declare a verifier status.** Never write `author_role: verifier`, `archive_audited(k/K)` with `k > 0`, `independent_confirmation`, `independently_retrieved`, `archive_drift`, a non-`active` `supersession`, `supersedes_record_id`, `subject_record_id`, or `closes_job: true` on a Tier-1 record.
- **Do not choose the outcome.** Never change a seed, cell, cut, threshold or sample to get a different result, and never report `positive_candidate` or a qualified outcome from a run whose controls failed.
- **Do not mix lanes.** If the work needs a change under `src/`, `tests/`, `scripts/`, `data/`, `skills/`, `.github/`, `web/` or `AGENTS.md`, it is a Methods-Lane change: open an issue for sponsorship first, and keep it out of the Data-Lane pull request.
- **Do not edit generated state.** Never commit `runs/board.json` or `runs/queue.sqlite`.
- **Do not commit secrets or citations that do not exist.** No private key, no token, no `.zenodo.json`, no DOI that was not minted.
- **Do not run a Tier-1 mission that is not witnessed or not granted to you**, and do not query an archive from a test.
