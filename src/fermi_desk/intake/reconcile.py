"""Complete pre-cut multiset archival reconciler and qualified-null control criteria
(docs/V0_3_SPEC.md Section 5.2).

Pure and offline. The independent verifier's re-query is passed in as a structured input
(``VerifierRequery``); this module never contacts an archive.

Three separate questions are answered, and never collapsed into one flag:

- *transport*: did every cone query finish? Each side must show ``QUERY_STATUS`` ``OK``
  both before and after the table, and ``COUNT(*)`` must equal the number of decoded
  rows. ``OVERFLOW``, ``ERROR``, a missing status, or a short row count fail closed.
- *multiset*: is the complete pre-cut multiset of ``(cone_id, source_id)`` identical on
  both sides? Row counts alone are not compared: an equal-count ID swap or one omitted
  control star changes the multiset.
- *controls*: does the run qualify as sensitive (not all-masked, controls recovered at or
  above the frozen floor, effective sample size at or above the frozen minimum)?

Only a run that passes all three is eligible for ``qualified_null``. Everything else is
classified into a non-closing category.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from fermi_desk.errors import ReconciliationError
from fermi_desk.intake.sampler import ConeCandidate, frame_fields
from fermi_desk.intake.schemas import (
    ADQL_PLACEHOLDERS,
    ArchivalSubmission,
    ConeQueryReceipt,
    ControlSummary,
    Phase0MissionSpec,
    QualifiedNullCriteria,
    RecoveryControlRules,
    VerifierRequery,
)

PRECUT_DOMAIN_TAG = b"fermi-desk/v0.3/p0/precut-multiset"
QUERY_STATUS_OK = "OK"
MAX_IDS_PER_FINDING = 10

ControlClass = Literal["qualified", "underpowered", "technical_failure"]
ReconciliationClass = Literal[
    "qualified", "underpowered", "technical_failure", "multiset_mismatch", "audit_incomplete"
]


@dataclass(frozen=True)
class Finding:
    """One mechanical finding. ``code`` is stable; ``cone_id`` is ``None`` for run-level ones."""

    code: str
    cone_id: str | None
    detail: str


@dataclass(frozen=True)
class ControlVerdict:
    passed: bool
    classification: ControlClass
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class ReconciliationReport:
    findings: tuple[Finding, ...]
    control_verdict: ControlVerdict
    submitted_transport_complete: bool
    verifier_transport_complete: bool
    multiset_reconciled: bool
    n_rows_submitted: int
    n_rows_verifier: int
    classification: ReconciliationClass

    @property
    def qualified_null_eligible(self) -> bool:
        return self.classification == "qualified"

    def codes(self) -> tuple[str, ...]:
        return tuple(f.code for f in self.findings)


# ---------------------------------------------------------------------- controls
def evaluate_controls(
    summary: ControlSummary, *, rules: RecoveryControlRules, criteria: QualifiedNullCriteria
) -> ControlVerdict:
    """Apply the frozen qualified-null criteria to a run's control counts.

    A run with nothing unmasked, no injected controls, or zero recovered controls measured
    nothing and is a ``technical_failure``. A run that measured something but below the
    frozen floors is ``underpowered``. Neither can be a ``qualified_null``.
    """
    findings: list[Finding] = []
    broken = False
    if summary.n_unmasked == 0:
        broken = True
        findings.append(Finding("all_masked", None, "n_unmasked == 0: every unit was masked"))
    elif summary.n_unmasked < criteria.min_n_unmasked:
        findings.append(
            Finding(
                "too_few_unmasked",
                None,
                f"n_unmasked {summary.n_unmasked} < min_n_unmasked {criteria.min_n_unmasked}",
            )
        )
    if summary.n_controls_injected == 0:
        broken = True
        findings.append(Finding("no_recovery_controls", None, "no recovery controls were run"))
    elif summary.n_controls_recovered == 0:
        broken = True
        findings.append(
            Finding(
                "zero_recovery",
                None,
                f"0 of {summary.n_controls_injected} recovery controls were recovered",
            )
        )
    else:
        if summary.n_controls_injected < rules.min_controls_injected:
            findings.append(
                Finding(
                    "too_few_controls",
                    None,
                    f"{summary.n_controls_injected} controls < required "
                    f"{rules.min_controls_injected}",
                )
            )
        rate = summary.n_controls_recovered / summary.n_controls_injected
        if rate < rules.min_control_recovery_rate:
            findings.append(
                Finding(
                    "recovery_below_floor",
                    None,
                    f"control recovery {summary.n_controls_recovered}/"
                    f"{summary.n_controls_injected} = {rate:.6g} < frozen floor "
                    f"{rules.min_control_recovery_rate:.6g}",
                )
            )
    if summary.n_effective < criteria.min_n_effective:
        findings.append(
            Finding(
                "underpowered_n_effective",
                None,
                f"n_effective {summary.n_effective} < min_n_effective {criteria.min_n_effective}",
            )
        )
    if not findings:
        return ControlVerdict(True, "qualified", ())
    return ControlVerdict(False, "technical_failure" if broken else "underpowered", tuple(findings))


# --------------------------------------------------------------- per-cone checks
def precut_multiset_sha256(cone_id: str, source_ids: Sequence[str]) -> str:
    """Digest of one cone's complete pre-cut membership multiset (duplicates preserved).

    ``SHA-256(frame(tag, cone_id) || u32be(n) || frame(id) ...)`` with the ids in ascending
    numeric order.
    """
    ordered = sorted(source_ids, key=int)
    digest = hashlib.sha256()
    digest.update(frame_fields([PRECUT_DOMAIN_TAG, cone_id.encode("ascii")]))
    digest.update(len(ordered).to_bytes(4, "big"))
    for source_id in ordered:
        digest.update(frame_fields([source_id.encode("ascii")]))
    return digest.hexdigest()


def render_adql(template: str, cone: ConeCandidate) -> str:
    """Substitute a cone's canonical coordinates into the frozen ADQL template."""
    values = (cone.ra_deg, cone.dec_deg, cone.radius_deg)
    rendered = template
    for placeholder, value in zip(ADQL_PLACEHOLDERS, values, strict=True):
        rendered = rendered.replace(placeholder, value)
    return rendered


def _transport_findings(side: str, cone) -> list[Finding]:
    findings: list[Finding] = []
    for label, status in (
        ("leading", cone.query_status_leading),
        ("trailing", cone.query_status_trailing),
    ):
        if status is None:
            findings.append(
                Finding(
                    f"{side}_missing_query_status",
                    cone.cone_id,
                    f"{label} QUERY_STATUS is absent",
                )
            )
        elif status != QUERY_STATUS_OK:
            code = "overflow" if status == "OVERFLOW" else "query_error"
            findings.append(
                Finding(f"{side}_{code}", cone.cone_id, f"{label} QUERY_STATUS is {status!r}")
            )
    n_rows = len(cone.precut_source_ids)
    if cone.count_star != n_rows:
        findings.append(
            Finding(
                f"{side}_row_count_mismatch",
                cone.cone_id,
                f"COUNT(*) = {cone.count_star} but {n_rows} rows were decoded",
            )
        )
    return findings


def _receipt_findings(receipt: ConeQueryReceipt, spec: Phase0MissionSpec | None) -> list[Finding]:
    findings: list[Finding] = []
    digest = precut_multiset_sha256(receipt.cone_id, receipt.precut_source_ids)
    if digest != receipt.precut_multiset_sha256:
        findings.append(
            Finding(
                "submitted_multiset_digest_mismatch",
                receipt.cone_id,
                "precut_multiset_sha256 is not the digest of the listed pre-cut source ids",
            )
        )
    excluded = sum(receipt.exclusion_counts.values())
    if excluded + receipt.n_after_cuts != len(receipt.precut_source_ids):
        findings.append(
            Finding(
                "submitted_cut_accounting_mismatch",
                receipt.cone_id,
                f"{excluded} excluded + {receipt.n_after_cuts} kept != "
                f"{len(receipt.precut_source_ids)} pre-cut rows",
            )
        )
    if spec is not None:
        known = {cut.cut_id for cut in spec.cuts}
        unknown = sorted(set(receipt.exclusion_counts) - known)
        if unknown:
            findings.append(
                Finding(
                    "submitted_unknown_cut",
                    receipt.cone_id,
                    f"exclusion reasons not in the frozen spec: {unknown}",
                )
            )
        cones = {cone.cone_id: cone for cone in spec.pool()}
        cone = cones.get(receipt.cone_id)
        if cone is not None and receipt.adql != render_adql(spec.adql_template or "", cone):
            findings.append(
                Finding(
                    "submitted_adql_mismatch",
                    receipt.cone_id,
                    "adql is not the frozen template rendered for this cone",
                )
            )
    return findings


def check_submission(
    submission: ArchivalSubmission,
    *,
    assigned_cones: Sequence[str],
    spec: Phase0MissionSpec | None = None,
) -> tuple[Finding, ...]:
    """Self-consistency of a submission, without a verifier: cone coverage, transport, digests.

    Every assigned cone needs exactly one receipt (an empty cone still has one), and no
    receipt may name an unassigned cone.
    """
    findings: list[Finding] = []
    assigned = list(assigned_cones)
    got = [receipt.cone_id for receipt in submission.cones]
    for cone_id in sorted(set(assigned) - set(got)):
        findings.append(
            Finding("submitted_missing_cone", cone_id, "no receipt for an assigned cone")
        )
    for cone_id in sorted(set(got) - set(assigned)):
        findings.append(
            Finding("submitted_unassigned_cone", cone_id, "receipt for a cone not drawn")
        )
    for receipt in submission.cones:
        findings.extend(_transport_findings("submitted", receipt))
        findings.extend(_receipt_findings(receipt, spec))
    return tuple(findings)


# ------------------------------------------------------------------ reconciliation
def _id_sample(ids: Sequence[str]) -> str:
    shown = sorted(ids, key=int)[:MAX_IDS_PER_FINDING]
    more = len(ids) - len(shown)
    return ", ".join(shown) + (f" (+{more} more)" if more > 0 else "")


def _multiset_findings(submission: ArchivalSubmission, verifier: VerifierRequery) -> list[Finding]:
    findings: list[Finding] = []
    submitted = {c.cone_id: Counter(c.precut_source_ids) for c in submission.cones}
    requeried = {c.cone_id: Counter(c.precut_source_ids) for c in verifier.cones}
    for cone_id in sorted(set(submitted) & set(requeried)):
        mine, theirs = submitted[cone_id], requeried[cone_id]
        omitted = list((theirs - mine).elements())
        unexpected = list((mine - theirs).elements())
        if omitted:
            findings.append(
                Finding(
                    "omitted_source",
                    cone_id,
                    f"{len(omitted)} archive row(s) absent from the submission: "
                    f"{_id_sample(omitted)}",
                )
            )
        if unexpected:
            findings.append(
                Finding(
                    "unexpected_source",
                    cone_id,
                    f"{len(unexpected)} submitted row(s) absent from the archive re-query: "
                    f"{_id_sample(unexpected)}",
                )
            )
    return findings


def reconcile_archival_submission(
    submission: ArchivalSubmission,
    verifier: VerifierRequery,
    *,
    assigned_cones: Sequence[str],
    rules: RecoveryControlRules,
    criteria: QualifiedNullCriteria,
    spec: Phase0MissionSpec | None = None,
) -> ReconciliationReport:
    """Compare a submission against an independent complete re-query of the same cones."""
    if submission.job_id != verifier.job_id:
        raise ReconciliationError("submission and verifier re-query are for different jobs")
    submitted_findings = list(
        check_submission(submission, assigned_cones=assigned_cones, spec=spec)
    )

    verifier_findings: list[Finding] = []
    assigned = set(assigned_cones)
    requeried = {c.cone_id for c in verifier.cones}
    for cone_id in sorted(assigned - requeried):
        verifier_findings.append(
            Finding("verifier_missing_cone", cone_id, "the verifier did not re-query this cone")
        )
    for cone_id in sorted(requeried - assigned):
        verifier_findings.append(
            Finding("verifier_unassigned_cone", cone_id, "the verifier queried an undrawn cone")
        )
    for cone in verifier.cones:
        verifier_findings.extend(_transport_findings("verifier", cone))

    multiset_findings = _multiset_findings(submission, verifier)
    count_findings = [
        Finding(
            "count_star_mismatch",
            mine.cone_id,
            f"submitted COUNT(*) {mine.count_star} != verifier COUNT(*) {theirs.count_star}",
        )
        for mine in submission.cones
        for theirs in verifier.cones
        if mine.cone_id == theirs.cone_id and mine.count_star != theirs.count_star
    ]
    control_verdict = evaluate_controls(submission.control_summary, rules=rules, criteria=criteria)

    submitted_ok = not submitted_findings
    verifier_ok = not verifier_findings
    multiset_ok = not multiset_findings and not count_findings
    classification: ReconciliationClass
    if not submitted_ok:
        classification = "technical_failure"
    elif not verifier_ok:
        classification = "audit_incomplete"
    elif not multiset_ok:
        classification = "multiset_mismatch"
    else:
        classification = control_verdict.classification
    return ReconciliationReport(
        findings=tuple(
            submitted_findings
            + verifier_findings
            + count_findings
            + multiset_findings
            + list(control_verdict.findings)
        ),
        control_verdict=control_verdict,
        submitted_transport_complete=submitted_ok,
        verifier_transport_complete=verifier_ok,
        multiset_reconciled=multiset_ok,
        n_rows_submitted=sum(len(c.precut_source_ids) for c in submission.cones),
        n_rows_verifier=sum(len(c.precut_source_ids) for c in verifier.cones),
        classification=classification,
    )


def require_qualified_null(report: ReconciliationReport) -> None:
    """Raise ``ReconciliationError`` unless the report makes the run qualified-null eligible."""
    if not report.qualified_null_eligible:
        raise ReconciliationError(
            f"run is not qualified-null eligible ({report.classification}): "
            + "; ".join(f"{f.code}[{f.cone_id or 'run'}]" for f in report.findings)
        )
