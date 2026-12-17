"""``fermi-desk submit``: assemble a Data-Lane envelope and its 5-part pull-request handoff
(docs/V0_3_SPEC.md Sections 3.5 and 3.6; SPEC.md Section 4.6).

A submission is an envelope root holding exactly what a Data-Lane pull request may add::

    <envelope>/artifacts/<job_id>/<attempt_id>/mission_spec.json        the frozen spec, verbatim
    <envelope>/artifacts/<job_id>/<attempt_id>/witnessed_assignment.json   (Tier-1) verbatim
    <envelope>/artifacts/<job_id>/<attempt_id>/compute_receipt.json     (Tier-0) the result
    <envelope>/artifacts/<job_id>/<attempt_id>/archival_submission.json (Tier-1) the result
    <envelope>/artifacts/<job_id>/<attempt_id>/manifest.json            role of every other file
    <envelope>/ledger/<record_id>.json                                  the contributor's record

Nothing here decides a scientific outcome by hand. The record's status fields are derived
from the run: the frozen control rules give the controls verdict, the mission's frozen
decision rule gives the outcome, and the evidence label and ``closes_job`` are the
contributor ceilings of ruling v0.3.0-P6. An honest failed or underpowered run produces a
valid, non-closing record.

Pure functions over bytes and dictionaries: no network, and no file is written except by
``write_envelope``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from fermi_desk.errors import FermiDeskError, SubmissionError
from fermi_desk.intake import mission_math
from fermi_desk.intake.artifact_validator import TRANSPORT_CODES, ArtifactVerdict
from fermi_desk.intake.json_guard import validate_guarded_model
from fermi_desk.intake.missions import Mission
from fermi_desk.intake.paths import ARTIFACTS_ROOT, LEDGER_ROOT, MANIFEST_NAME
from fermi_desk.intake.reconcile import check_submission, evaluate_controls
from fermi_desk.intake.schemas import (
    PROTOCOL_VERSION,
    ArchivalSubmission,
    ComputeReceipt,
    LedgerRecord,
)

SPEC_FILE = "mission_spec.json"
ASSIGNMENT_FILE = "witnessed_assignment.json"
COMPUTE_FILE = "compute_receipt.json"
ARCHIVAL_FILE = "archival_submission.json"
HANDOFF_NAME = "PR_HANDOFF.md"
ENVELOPE_DIR = "envelope"
HANDOFF_SECTIONS = (
    "1. Question & Spec Digest",
    "2. Frozen Assignment / Witness Reference",
    "3. Input & Method Provenance",
    "4. Quantitative Result, Uncertainty & Controls",
    "5. Reproducibility & Deviations",
)
_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_ATTEMPT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_RECORD_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,95}")
_OPERATOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


@dataclass(frozen=True)
class Submission:
    """An assembled envelope: ``{relative path: bytes}`` plus what was derived for it."""

    job_id: str
    attempt_id: str
    record_id: str
    tier: str
    files: dict[str, bytes]
    ledger: dict[str, Any]
    payload: dict[str, Any]
    controls_classification: str
    control_findings: tuple[str, ...]
    mechanical_decision: str | None

    @property
    def attempt_root(self) -> str:
        return f"{ARTIFACTS_ROOT}/{self.job_id}/{self.attempt_id}"


def dumps(doc: Mapping[str, Any]) -> bytes:
    """Envelope JSON: sorted keys, two-space indent, one trailing newline, strict floats."""
    return (json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def default_attempt_id(operator: str, output_sha256: str) -> str:
    """``<operator>-<first 8 hex of the output digest>``, lower-case, at most 32 characters."""
    return f"{operator.lower()[:23]}-{output_sha256[:8]}"


def _check_ids(mission: Mission, operator: str, attempt_id: str, record_id: str) -> None:
    if mission.lane != "data":
        raise SubmissionError(f"{mission.job_id} is a {mission.lane}-lane mission, not Data Lane")
    if _OPERATOR_RE.fullmatch(operator) is None:
        raise SubmissionError("--by must be a GitHub login (letters, digits, hyphens; 1-39 chars)")
    if _ATTEMPT_RE.fullmatch(attempt_id) is None:
        raise SubmissionError(
            "attempt_id must be 1-32 characters of lower-case letters, digits, '_' or '-'"
        )
    if _RECORD_RE.fullmatch(record_id) is None:
        raise SubmissionError(
            "record_id must be 1-96 characters of lower-case letters, digits, '_' or '-'"
        )


def _require_clean_sha(value: object, what: str) -> str:
    if type(value) is not str or _GIT_SHA_RE.fullmatch(value) is None:
        raise SubmissionError(
            f"{what} is {value!r}, not a commit id: a submission records the exact code that "
            "produced it. Commit or stash local changes, reset the local job with "
            "`uv run fermi-desk queue rebuild` (it becomes `open` again), then claim, run and "
            "replay it from the clean checkout"
        )
    return value


def _finish(
    mission: Mission,
    *,
    attempt_id: str,
    record_id: str,
    operator: str,
    code_git_sha: str,
    payload_name: str,
    payload_role: str,
    payload: dict[str, Any],
    status: Mapping[str, Any],
    created_at_utc: str,
    harness: Mapping[str, Any] | None,
    classification: str,
    findings: tuple[str, ...],
    decision: str | None,
) -> Submission:
    root = f"{ARTIFACTS_ROOT}/{mission.job_id}/{attempt_id}"
    files = {f"{root}/{SPEC_FILE}": mission.spec_bytes}
    roles = {f"{root}/{SPEC_FILE}": "mission_spec"}
    if mission.tier == "1_archival":
        files[f"{root}/{ASSIGNMENT_FILE}"] = mission.assignment_bytes
        roles[f"{root}/{ASSIGNMENT_FILE}"] = "witnessed_assignment"
    files[f"{root}/{payload_name}"] = dumps(payload)
    roles[f"{root}/{payload_name}"] = payload_role
    manifest = {
        "protocol_version": PROTOCOL_VERSION,
        "job_id": mission.job_id,
        "attempt_id": attempt_id,
        "record_id": record_id,
        "lane": "data",
        "tier": mission.tier,
        "frozen_at_utc": None,
        "files": [
            {"path": p, "role": roles[p], "sha256": _sha256(files[p]), "bytes": len(files[p])}
            for p in sorted(files)
        ],
    }
    files[f"{root}/{MANIFEST_NAME}"] = dumps(manifest)
    ledger = {
        "record_id": record_id,
        "job_id": mission.job_id,
        "attempt_id": attempt_id,
        "lane": "data",
        "operator": operator,
        "code_git_sha": code_git_sha,
        "spec_sha256": mission.spec_sha256,
        "assignment_sha256": mission.assignment_sha256,
        **status,
        "supersession": "active",
        "artifact_inventory": [
            {"path": p, "sha256": _sha256(files[p]), "bytes": len(files[p])} for p in sorted(files)
        ],
        "harness_telemetry": dict(harness) if harness else None,
        "created_at_utc": created_at_utc,
        "author_role": "contributor",
    }
    try:
        LedgerRecord.model_validate_json(dumps(ledger))
    except (FermiDeskError, ValidationError) as exc:
        raise SubmissionError(f"the assembled ledger record is invalid: {str(exc)[:400]}") from exc
    files[f"{LEDGER_ROOT}/{record_id}.json"] = dumps(ledger)
    return Submission(
        job_id=mission.job_id,
        attempt_id=attempt_id,
        record_id=record_id,
        tier=mission.tier,
        files=files,
        ledger=ledger,
        payload=payload,
        controls_classification=classification,
        control_findings=findings,
        mechanical_decision=decision,
    )


# ====================================================================== Tier-0
def assemble_compute_submission(
    mission: Mission,
    run: Mapping[str, Any],
    replay: Mapping[str, Any] | None,
    *,
    operator: str,
    attempt_id: str | None = None,
    record_id: str | None = None,
    created_at_utc: str,
    harness: Mapping[str, Any] | None = None,
) -> Submission:
    """Envelope of a Tier-0 compute-grid mission from a queue run and its replay.

    ``run`` / ``replay`` are the JSON documents ``fermi-desk queue run`` and ``queue
    replay`` wrote (``job_id``, ``parameters``, ``rng_seed``, ``results``,
    ``output_sha256``, ``code_git_sha``). Without a replay no recovery control was run:
    the envelope is still assembled, as an honest non-closing ``inconclusive`` record.
    """
    grid = mission.spec.compute_grid
    if mission.tier != "0_compute" or grid is None:
        raise SubmissionError(f"{mission.job_id} is not a Tier-0 compute-grid mission")
    if run.get("job_id") != mission.job_id or run.get("kind") not in (None, "run"):
        raise SubmissionError(f"the run output is not a `queue run` of {mission.job_id}")
    parameters = mission.queue_parameters()
    if run.get("parameters") != parameters:
        raise SubmissionError(
            "the run did not use the parameters the mission spec freezes (a shortened or "
            "edited grid cannot be submitted): seed the queue from this tree and re-run"
        )
    seed = run.get("rng_seed")
    if seed != grid.engine.seed:
        raise SubmissionError(
            f"the run used --seed {seed}; the mission spec freezes seed {grid.engine.seed}"
        )
    code_git_sha = _require_clean_sha(run.get("code_git_sha"), "the run's code_git_sha")
    results = mission_math.strip_replay(run["results"])
    expected = mission_math.grid_output_sha256(mission.job_id, parameters, seed, results)
    if run.get("output_sha256") != expected:
        raise SubmissionError("the run output's output_sha256 does not match its own contents")
    cells = [dict(cell) for cell in results["cells"]]
    if replay is not None:
        if (
            replay.get("job_id") != mission.job_id
            or replay.get("parameters") != parameters
            or replay.get("rng_seed") != seed
        ):
            raise SubmissionError("the replay output is not a replay of this run")
        if replay.get("code_git_sha") != code_git_sha:
            raise SubmissionError(
                "the replay was made at another commit than the run: replay at the same code"
            )
        replayed = {cell["cell_id"]: cell["results_sha256"] for cell in replay["results"]["cells"]}
        for cell in cells:
            cell["replay_results_sha256"] = replayed.get(cell["cell_id"])
    else:
        for cell in cells:
            cell["replay_results_sha256"] = None
    statistic = mission_math.grid_statistic(cells)
    decision = mission_math.grid_decision(statistic, grid.decision_rule.threshold)
    controls = mission_math.grid_control_summary(cells)
    payload = {
        "protocol_version": PROTOCOL_VERSION,
        "job_id": mission.job_id,
        "attempt_id": "",  # set below, once the default attempt id is known
        "rng_seed": seed,
        "code_git_sha": code_git_sha,
        "output_sha256": expected,
        "control_summary": controls,
        "grid": {
            "runner": results["runner"],
            "engine": results["engine"],
            "cells": cells,
            "max_abs_headline_log10_bf": statistic,
            "decision": decision,
        },
    }
    attempt_id = attempt_id or default_attempt_id(operator, expected)
    record_id = record_id or f"{mission.job_id}-{attempt_id}"[:96]
    _check_ids(mission, operator, attempt_id, record_id)
    payload["attempt_id"] = attempt_id
    try:
        receipt = ComputeReceipt.model_validate_json(dumps(payload))
    except (FermiDeskError, ValidationError) as exc:
        raise SubmissionError(
            f"the assembled compute receipt is invalid: {str(exc)[:400]}"
        ) from exc
    verdict = evaluate_controls(
        receipt.control_summary,
        rules=mission.spec.recovery_control_rules,
        criteria=mission.spec.qualified_null_criteria,
    )
    passed = verdict.passed and decision != mission_math.NOT_EVALUABLE
    if passed:
        outcome = decision
    else:
        outcome = "underpowered" if verdict.classification == "underpowered" else "inconclusive"
    status = {
        "execution_status": "completed",
        "scientific_outcome": outcome,
        "evidence_status": "offline_replayed",
        "qualified_null_controls_passed": passed,
        # Ruling v0.3.0-P6: a Tier-0 replayed qualified null with passing controls may close.
        "closes_job": passed and outcome == "qualified_null",
    }
    return _finish(
        mission,
        attempt_id=attempt_id,
        record_id=record_id,
        operator=operator,
        code_git_sha=code_git_sha,
        payload_name=COMPUTE_FILE,
        payload_role="compute_receipt",
        payload=payload,
        status=status,
        created_at_utc=created_at_utc,
        harness=harness,
        classification=verdict.classification,
        findings=tuple(f.code for f in verdict.findings),
        decision=decision if decision != mission_math.NOT_EVALUABLE else None,
    )


# ====================================================================== Tier-1
def assemble_archival_submission(
    mission: Mission,
    submission_bytes: bytes,
    *,
    operator: str,
    code_git_sha: str,
    attempt_id: str | None = None,
    record_id: str | None = None,
    outcome: str | None = None,
    created_at_utc: str,
    harness: Mapping[str, Any] | None = None,
) -> Submission:
    """Envelope of a witnessed Tier-1 mission from an ``ArchivalSubmission`` document.

    The contributor ceilings of ruling v0.3.0-P6 are applied, not offered:
    ``evidence_status`` is ``archive_audited(0/K)`` and ``closes_job`` is false. A run with
    an incomplete archive transfer becomes a ``technical_failure`` record; one with failing
    controls an ``underpowered`` or ``inconclusive`` one. With passing controls the outcome
    is the mission's frozen decision rule when it has one, otherwise the declared
    ``outcome``.
    """
    if mission.tier != "1_archival":
        raise SubmissionError(f"{mission.job_id} is not a Tier-1 archival mission")
    if mission.assignment is None or mission.assignment_bytes is None:
        raise SubmissionError(
            f"{mission.job_id} has no witnessed assignment on main yet: its cones are not drawn"
        )
    code_git_sha = _require_clean_sha(code_git_sha, "code_git_sha")
    try:
        submission = validate_guarded_model(ArchivalSubmission, submission_bytes)
    except (FermiDeskError, ValidationError) as exc:
        raise SubmissionError(f"the archival submission does not parse: {str(exc)[:400]}") from exc
    if submission.job_id != mission.job_id:
        raise SubmissionError("the archival submission is for another job")
    attempt_id = attempt_id or submission.attempt_id
    if submission.attempt_id != attempt_id:
        raise SubmissionError(
            f"the archival submission is attempt '{submission.attempt_id}', not '{attempt_id}'"
        )
    record_id = record_id or f"{mission.job_id}-{attempt_id}"[:96]
    _check_ids(mission, operator, attempt_id, record_id)
    findings = check_submission(
        submission, assigned_cones=mission.assigned_cones, spec=mission.spec
    )
    broken = [f for f in findings if f.code not in TRANSPORT_CODES]
    if broken:
        raise SubmissionError(
            "the archival submission is internally inconsistent: "
            + "; ".join(f"{f.code}[{f.cone_id or 'run'}]" for f in broken[:6])
        )
    verdict = evaluate_controls(
        submission.control_summary,
        rules=mission.spec.recovery_control_rules,
        criteria=mission.spec.qualified_null_criteria,
    )
    decision = None
    protocol = mission.spec.image_centroid_protocol
    if protocol is not None and submission.w3_centroid is not None:
        floor = next(
            f for f in mission.spec.frozen_calibration_floors if f.floor_id == protocol.floor_id
        )
        summary = mission_math.w3_summary(
            [star.model_dump(mode="json") for star in submission.w3_centroid.stars],
            floor_arcsec=floor.value,
            w3_fwhm_arcsec=protocol.w3_fwhm_arcsec,
            three_sigma_false_alarm=protocol.three_sigma_false_alarm,
            baseline_flagged=protocol.baseline.n_flagged,
            baseline_stars=protocol.baseline.n_stars,
        )
        if summary["decision"] != mission_math.NOT_EVALUABLE:
            decision = summary["decision"]
    passed = verdict.passed and not findings
    if findings:
        execution, result = "technical_failure", "not_applicable"
    elif not verdict.passed:
        execution = "completed"
        result = "underpowered" if verdict.classification == "underpowered" else "inconclusive"
    else:
        execution = "completed"
        result = decision or outcome
        if result is None:
            raise SubmissionError(
                "the controls pass and the mission freezes no decision rule: state the outcome "
                "with --outcome"
            )
    status = {
        "execution_status": execution,
        "scientific_outcome": result,
        "evidence_status": f"archive_audited(0/{len(mission.assigned_cones)})",
        "qualified_null_controls_passed": passed,
        "closes_job": False,  # ruling v0.3.0-P6: only a verifier's audit closes a Tier-1 job
    }
    return _finish(
        mission,
        attempt_id=attempt_id,
        record_id=record_id,
        operator=operator,
        code_git_sha=code_git_sha,
        payload_name=ARCHIVAL_FILE,
        payload_role="archival_submission",
        payload=json.loads(submission_bytes),
        status=status,
        created_at_utc=created_at_utc,
        harness=harness,
        classification="technical_failure" if findings else verdict.classification,
        findings=tuple(f.code for f in (*findings, *verdict.findings)),
        decision=decision,
    )


# ============================================================== writing and handoff
def write_envelope(submission: Submission, out_dir: Path) -> Path:
    """Write the envelope under ``<out_dir>/envelope/``; returns that envelope root.

    ``out_dir`` must be missing or empty: an earlier submission is never overwritten.
    """
    out_dir = Path(out_dir)
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise SubmissionError(
            f"{out_dir.as_posix()} already holds a submission; choose another --out-dir"
        )
    envelope = out_dir / ENVELOPE_DIR
    for rel, raw in submission.files.items():
        target = envelope.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return envelope


def _fmt(value: object) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:+.6g}"
    return str(value)


def _grid_table(grid: Mapping[str, Any]) -> list[str]:
    lines = [
        "| cell | R_gal [kpc] | profile | T prior [Gyr] | earth_unreached | radio | "
        "headline log10 BF | local approx | replay |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for cell in grid["cells"]:
        lo, hi = cell["lookback_prior_bounds_gyr"]
        replay = cell.get("replay_results_sha256")
        state = (
            "not replayed"
            if replay is None
            else ("match" if replay == cell["results_sha256"] else "MISMATCH")
        )
        lines.append(
            f"| `{cell['cell_id']}` | {cell['galactic_disk_radius_kpc']:g} | "
            f"{cell['disk_profile']} | {lo:g} - {hi:g} | {_fmt(cell['earth_unreached'])} | "
            f"{_fmt(cell['radio'])} | {_fmt(cell['headline_log10_bf'])} | "
            f"{cell['local_approx_status']} | {state} |"
        )
    return lines


def render_handoff(
    mission: Mission, submission: Submission, verdict: ArtifactVerdict | None = None
) -> str:
    """The structured 5-part pull-request body (docs/V0_3_SPEC.md Section 3.6).

    Every figure is taken from the assembled envelope; nothing is typed in by hand.
    """
    spec, ledger, payload = mission.spec, submission.ledger, submission.payload
    controls = payload["control_summary"]
    rules, criteria = spec.recovery_control_rules, spec.qualified_null_criteria
    out = [f"# Data-Lane submission: `{mission.job_id}` / attempt `{submission.attempt_id}`", ""]

    out += [f"## {HANDOFF_SECTIONS[0]}", ""]
    if spec.title:
        out.append(f"**{spec.title}**")
        out.append("")
    if spec.question:
        out += [spec.question, ""]
    out += [
        f"- job_id: `{mission.job_id}` (tier `{spec.tier}`, lane `{spec.lane}`)",
        f"- hypothesis: `{spec.hypothesis_id}` vs `{spec.competing_hypothesis_id}`",
        f"- spec: `{mission.spec_path}`",
        f"- spec_sha256: `{mission.spec_sha256}`",
        f"- record: `{LEDGER_ROOT}/{submission.record_id}.json`",
        "",
    ]

    out += [f"## {HANDOFF_SECTIONS[1]}", ""]
    if mission.assignment is None:
        out += [
            "Not applicable: a `0_compute` mission queries no archive and has no sky "
            "assignment. The freeze is the spec digest above.",
            "",
        ]
    else:
        a = mission.assignment
        out += [
            f"- assignment: `{mission.assignment_path}`",
            f"- assignment_sha256: `{mission.assignment_sha256}`",
            f"- assignment_id: `{a.assignment_id}` (this attempt: `{submission.attempt_id}`)",
            f"- witness: upstream push run `{a.workflow_run_id}` at `{a.head_sha}`, server time "
            f"`{a.server_created_at_utc}`",
            f"- drand quicknet round `{a.drand_round}`, derived seed `{a.derived_seed_sha256}`",
            f"- drawn cones ({len(mission.assigned_cones)}): "
            + ", ".join(f"`{cone}`" for cone in mission.assigned_cones),
            "",
        ]

    out += [f"## {HANDOFF_SECTIONS[2]}", ""]
    out += [
        f"- operator: `{ledger['operator']}`",
        f"- code_git_sha: `{ledger['code_git_sha']}`",
    ]
    telemetry = ledger.get("harness_telemetry")
    if telemetry:
        out.append(
            "- harness (self-reported, never proof of independence): "
            + ", ".join(f"{k} `{v}`" for k, v in telemetry.items() if v)
        )
    if submission.tier == "0_compute":
        engine = payload["grid"]["engine"]
        out += [
            f"- engine: `{engine['geometry']}`, radio_mode `{engine['radio_mode']}`, headline "
            f"`{engine['headline_policy']}`, lookback marginalised over {engine['n_quad']} "
            f"Gauss-Legendre nodes in ln T, n_mc {engine['n_mc']}, n_importance "
            f"{engine['n_importance']}, seed {engine['seed']}",
            "- inputs: the SHA-256-pinned catalogs and calibrations of the repository at "
            "`code_git_sha` (verified by `fermi-desk validate`); no archive, no network",
            f"- output_sha256: `{payload['output_sha256']}`",
        ]
    else:
        out += [
            "- archive tables: "
            + ", ".join(f"`{t.service_id}:{t.table_name}`" for t in spec.pinned_tables),
            f"- cone receipts: {len(payload['cones'])}, pre-cut rows "
            f"{sum(len(c['precut_rows']) for c in payload['cones'])}",
        ]
        for floor in spec.frozen_calibration_floors:
            out.append(
                f"- frozen floor `{floor.floor_id}` = {floor.value} {floor.unit} "
                f"({floor.data_tier}, `{floor.source_artifact_sha256}`)"
            )
    out += ["- files:"]
    for row in ledger["artifact_inventory"]:
        out.append(f"  - `{row['path']}` ({row['bytes']} bytes, sha256 `{row['sha256']}`)")
    out.append("")

    out += [f"## {HANDOFF_SECTIONS[3]}", ""]
    out += [
        f"- execution_status: `{ledger['execution_status']}`",
        f"- scientific_outcome: `{ledger['scientific_outcome']}`",
        f"- evidence_status: `{ledger['evidence_status']}`",
        f"- closes_job: `{str(ledger['closes_job']).lower()}`",
        f"- controls: {controls['n_controls_recovered']}/{controls['n_controls_injected']} "
        f"recovered (frozen rule: at least {rules.min_controls_injected} injected, recovery "
        f">= {rules.min_control_recovery_rate:g}); unmasked {controls['n_unmasked']}/"
        f"{controls['n_total']} (>= {criteria.min_n_unmasked}), effective "
        f"{controls['n_effective']} (>= {criteria.min_n_effective})",
        f"- mechanical controls verdict: `{submission.controls_classification}`"
        + (
            f" ({', '.join(sorted(set(submission.control_findings)))})"
            if submission.control_findings
            else ""
        ),
    ]
    if submission.tier == "0_compute":
        grid = payload["grid"]
        rule = spec.compute_grid.decision_rule
        out += [
            f"- statistic: max |headline log10 BF| = {_fmt(grid['max_abs_headline_log10_bf'])} "
            f"against the frozen threshold {rule.threshold:g} -> `{grid['decision']}`",
            "- uncertainty: the engine is deterministic at the frozen seed; the recorded "
            "values carry Monte Carlo and quadrature error that this mission does not "
            "estimate. The decision is a statement about these recorded cells only.",
            "",
            *_grid_table(grid),
        ]
    elif payload.get("w3_centroid") is not None:
        summary = payload["w3_centroid"]["summary"]
        for level, row in summary["screens"].items():
            lo, hi = row["clopper_pearson_95"]
            out.append(
                f"- {level}-sigma: {row['n_flagged']}/{row['n_stars']} flagged "
                f"(exact 95% interval {lo:.4f} - {hi:.4f})"
            )
        base = summary["baseline_three_sigma"]
        out.append(
            f"- locked baseline at 3 sigma: {base['n_flagged']}/{base['n_stars']} "
            f"(exact 95% interval {base['clopper_pearson_95'][0]:.4f} - "
            f"{base['clopper_pearson_95'][1]:.4f}) -> `{summary['decision']}`"
        )
    out.append("")

    out += [f"## {HANDOFF_SECTIONS[4]}", ""]
    if submission.tier == "0_compute":
        seed = payload["rng_seed"]
        out += [
            "Reproduce offline, from a clean checkout of `code_git_sha`:",
            "",
            f"1. `fermi-desk queue claim {mission.job_id} --by <handle>`",
            f"2. `fermi-desk queue run {mission.job_id} --seed {seed}`",
            f"3. `fermi-desk queue replay {mission.job_id}`",
            f"4. `fermi-desk submit {mission.job_id} --by <handle>`",
            "",
            f"The run must reproduce output_sha256 `{payload['output_sha256']}`.",
        ]
    else:
        out += [
            "Re-query every drawn cone with the frozen ADQL templates and reconcile the "
            "complete pre-cut multisets (`fermi_desk.intake.reconcile`). The contributor "
            "record claims no audit credit: `archive_audited(0/K)`.",
        ]
    out += [
        "",
        f"- validator: `fermi-desk validate --artifact-only <envelope>` -> "
        f"**{'PASS' if verdict is not None and verdict.ok else 'not run' if verdict is None else 'FAIL'}**"
        + (
            f" ({sum(f.consumed_by is not None for f in verdict.files)}/{len(verdict.files)} "
            "files consumed)"
            if verdict is not None
            else ""
        ),
        "- deviations from the frozen spec: none (the validator refuses an envelope whose "
        "engine, cells, seed or digests differ from the spec)"
        if verdict is not None and verdict.ok
        else "- deviations from the frozen spec: see the validator errors below",
    ]
    if verdict is not None and not verdict.ok:
        out += [""] + [f"- `{e.stage}/{e.code}`: {e.detail}" for e in verdict.errors[:20]]
    out.append("")
    return "\n".join(out)
