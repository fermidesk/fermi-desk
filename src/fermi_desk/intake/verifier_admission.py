"""Verifier ledger admission (ruling v0.3.0-P7; docs/V0_3_SPEC.md Sections 5.2, 5.3 and 6).

A *verifier* record is how audit, confirmation, drift and correction reach the append-only
ledger. It is written by a maintainer, never by a contributor: the contributor gate
(``artifact_validator.validate_envelope``) refuses ``author_role == "verifier"`` outright,
so this module is the only way such a record is admitted. It runs locally, against the
current tree of ``main`` (the base commit ``B``).

An admission is a small directory shaped like a Data-Lane envelope::

    <dir>/ledger/<record_id>.json                              the verifier's record
    <dir>/artifacts/<job_id>/<attempt_id>/audit_note.json      what the verifier did
    <dir>/artifacts/<job_id>/<attempt_id>/verifier_requery.json  (archive audit only)

``attempt_id`` is the verifier's own; the record names the contributor record it is about
in ``subject_record_id``. Stages, in order (the first failure stops the admission):

1. ``structure``         path, file-type and size rules (the Data-Lane rules)
2. ``json_guard``        bounded streaming pre-parser over every file
3. ``ledger``            the record parses, matches its path, and is a verifier's
4. ``inventory``         the record's inventory covers the artifact files byte for byte
5. ``documents``         the audit note (and re-query) parse and name this record
6. ``append_only``       neither the record nor its attempt directory exists on ``B``; a
                         record it supersedes exists on ``B`` and is not already superseded
7. ``mission_binding``   the mission is registered on ``B`` and the record carries the
                         digests of that spec and assignment
8. ``subject``           the subject record exists on ``B``, for the same mission
9. ``audit``             an archive audit is *recomputed* here from the re-query and the
                         contributor's submission on ``B``; nothing declared is trusted
10. ``authority``        what this record may claim, given all of the above
11. ``consumption``      no file is left unconsumed

Authority (ruling v0.3.0-P7):

- ``archive_audited(k/K)`` is Tier-1 only. ``K`` is the number of drawn cones; ``k`` is the
  number of them the re-query covered with a complete transfer. ``closes_job=true`` needs
  ``k == K``, a reconciliation that is qualified-null eligible, and a ``qualified_null``.
- ``independent_confirmation``, ``independently_retrieved``, ``archive_drift`` and a
  verifier's ``offline_replayed`` never close a job. No other verifier record closes one
  either: a Tier-0 job is closed by its contributor's replayed null and reopened by a
  correction.
- A verifier never originates a finding: a ``qualified_*`` or ``positive_candidate``
  outcome must be the subject's own outcome.
- ``positive_candidate`` never closes a job (schema rule), and neither does a record whose
  own ``supersession`` is not ``active``.

Pure and offline: the base tree is read through the ``BaseTree`` it is given.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import ValidationError

from fermi_desk.errors import (
    ArtifactStructureError,
    FermiDeskError,
    JsonGuardError,
    MissionRegistryError,
)
from fermi_desk.intake.artifact_validator import EnvelopeEntry, check_envelope_structure
from fermi_desk.intake.json_guard import P0_JSON_GUARD_POLICY, stream_validate_json_bytes
from fermi_desk.intake.missions import ASSIGNMENT_NAME, MISSIONS_ROOT, SPEC_NAME, parse_mission
from fermi_desk.intake.paths import ARTIFACTS_ROOT, LEDGER_ROOT, MANIFEST_NAME
from fermi_desk.intake.reconcile import reconcile_archival_submission
from fermi_desk.intake.schemas import (
    ACTIVE_SUPERSESSION,
    CONTRIBUTOR_ROLE,
    CONTROLLED_OUTCOMES,
    VERIFIER_NOTE_KIND_FOR_EVIDENCE,
    VERIFIER_NOTE_NAME,
    VERIFIER_REQUERY_NAME,
    VERIFIER_ROLE,
    ArchivalSubmission,
    ArtifactManifest,
    LedgerRecord,
    VerifierAuditNote,
    VerifierRequery,
)

ADMISSION_STAGES = (
    "structure",
    "json_guard",
    "ledger",
    "inventory",
    "documents",
    "append_only",
    "mission_binding",
    "subject",
    "audit",
    "authority",
    "consumption",
)
TIER0_EVIDENCE = ("offline_replayed", "independently_retrieved", "independent_confirmation")
TIER1_FIXED_EVIDENCE = ("independently_retrieved", "independent_confirmation", "archive_drift")
_AUDITED_RE = re.compile(r"archive_audited\((0|[1-9][0-9]{0,5})/([1-9][0-9]{0,5})\)")
_VERIFIER_TRANSPORT_PREFIX = "verifier_"
_CAUGHT = (FermiDeskError, ValidationError, OSError)


class BaseTree(Protocol):
    """Read access to the tree of the base commit ``B`` of ``main``."""

    def read(self, path: str) -> bytes | None:
        """The bytes of the regular file at ``path``, or ``None`` if there is none."""

    def exists(self, path: str) -> bool:
        """Whether any entry (file or directory) exists at ``path``."""

    def list_dir(self, path: str) -> list[str]:
        """Names of the entries directly under the directory ``path`` (empty if absent)."""


@dataclass(frozen=True)
class DictBaseTree:
    """A ``BaseTree`` over ``{path: bytes}`` (tests, and trees already read into memory)."""

    files: dict[str, bytes]

    def read(self, path: str) -> bytes | None:
        return self.files.get(path)

    def exists(self, path: str) -> bool:
        return path in self.files or any(p.startswith(path + "/") for p in self.files)

    def list_dir(self, path: str) -> list[str]:
        prefix = path.rstrip("/") + "/"
        return sorted(
            {p[len(prefix) :].split("/", 1)[0] for p in self.files if p.startswith(prefix)}
        )


@dataclass(frozen=True)
class AdmissionError:
    stage: str
    code: str
    path: str | None
    detail: str


@dataclass(frozen=True)
class AdmissionStage:
    stage: str
    status: str  # "pass" | "fail" | "skipped"
    detail: str


@dataclass(frozen=True)
class AdmissionVerdict:
    """The verdict of one verifier admission. ``ok`` is true only if every stage passed."""

    ok: bool
    stages: tuple[AdmissionStage, ...]
    errors: tuple[AdmissionError, ...]
    summary: dict[str, Any]
    files: dict[str, str]  # path -> SHA-256 of the admitted bytes
    record: LedgerRecord | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "fermi-desk/v0.3/p1/verifier-admission-verdict",
            "verdict": "pass" if self.ok else "fail",
            "json_guard_policy_sha256": P0_JSON_GUARD_POLICY.policy_sha256,
            **self.summary,
            "stages": [
                {"stage": s.stage, "status": s.status, "detail": s.detail} for s in self.stages
            ],
            "sha256_inventory": [
                {"path": path, "sha256": digest} for path, digest in sorted(self.files.items())
            ],
            "errors": [
                {"stage": e.stage, "code": e.code, "path": e.path, "detail": e.detail}
                for e in self.errors
            ],
        }


class _Run:
    def __init__(self) -> None:
        self.stage = ADMISSION_STAGES[0]
        self.stages: dict[str, tuple[str, str]] = {}
        self.errors: list[AdmissionError] = []
        self.summary: dict[str, Any] = {}
        self.files: dict[str, str] = {}
        self.record: LedgerRecord | None = None

    def bad(self, code: str, path: str | None, detail: str) -> None:
        self.errors.append(AdmissionError(self.stage, code, path, detail))

    def bad_exception(self, path: str | None, exc: Exception) -> None:
        if isinstance(exc, ValidationError):
            for item in exc.errors(include_url=False, include_context=False, include_input=False):
                location = ".".join(str(part) for part in item["loc"]) or "<document>"
                self.bad(f"schema_{item['type']}", path, f"{location}: {item['msg']}")
        elif isinstance(exc, JsonGuardError | ArtifactStructureError):
            self.bad(exc.code, path, str(exc))
        else:
            self.bad(type(exc).__name__, path, str(exc)[:400])

    def finish(self, detail: str) -> bool:
        n_errors = sum(e.stage == self.stage for e in self.errors)
        self.stages[self.stage] = ("fail", f"{n_errors} error(s)") if n_errors else ("pass", detail)
        return n_errors == 0

    def verdict(self) -> AdmissionVerdict:
        stages = tuple(
            AdmissionStage(
                name, *self.stages.get(name, ("skipped", "not run: an earlier stage failed"))
            )
            for name in ADMISSION_STAGES
        )
        ok = not self.errors and all(stage.status == "pass" for stage in stages)
        return AdmissionVerdict(
            ok, stages, tuple(self.errors), dict(self.summary), dict(self.files), self.record
        )


def _guarded(model: type, raw: bytes):
    stream_validate_json_bytes(raw, P0_JSON_GUARD_POLICY)
    return model.model_validate_json(raw)


def _base_record(base: BaseTree, record_id: str) -> LedgerRecord | None:
    """A ledger record on ``B``, guarded and parsed; ``None`` when there is no such file."""
    raw = base.read(f"{LEDGER_ROOT}/{record_id}.json")
    return None if raw is None else _guarded(LedgerRecord, raw)


def _superseders(base: BaseTree, target: str) -> list[str]:
    """Ids of the records on ``B`` that already supersede or correct ``target``."""
    found = []
    for name in base.list_dir(LEDGER_ROOT):
        if not name.endswith(".json"):
            continue
        raw = base.read(f"{LEDGER_ROOT}/{name}")
        if raw is None:
            continue
        try:
            record = _guarded(LedgerRecord, raw)
        except _CAUGHT:
            continue  # a malformed record on main is the ledger loader's finding, not ours
        if record.supersedes_record_id == target:
            found.append(record.record_id)
    return found


def validate_verifier_admission(
    entries: Sequence[EnvelopeEntry],
    read_blob: Callable[[str], bytes],
    base: BaseTree,
) -> AdmissionVerdict:
    """Validate a verifier admission against the base tree ``B``.

    Never raises on bad content: every failure is recorded in the returned verdict.
    """
    run = _Run()
    sizes = {
        entry.path: entry.size
        for entry in entries
        if entry.kind == "file" and type(entry.path) is str
    }

    # 1. structure ---------------------------------------------------------------
    run.stage = "structure"
    for error in check_envelope_structure(entries):
        run.bad(error.code, error.path, error.detail)
    if not run.finish(f"{len(sizes)} file(s) within the Data-Lane path and size rules"):
        return run.verdict()

    # 2. json_guard --------------------------------------------------------------
    run.stage = "json_guard"
    raw: dict[str, bytes] = {}
    for path, size in sizes.items():
        try:
            data = read_blob(path)
            if type(data) is not bytes:
                raise ArtifactStructureError("unreadable_blob", "blob reader returned non-bytes")
            if len(data) != size:
                raise ArtifactStructureError(
                    "size_changed", f"inventory says {size} bytes, read {len(data)}"
                )
            stream_validate_json_bytes(data, P0_JSON_GUARD_POLICY)
        except _CAUGHT as exc:
            run.bad_exception(path, exc)
            continue
        raw[path] = data
        run.files[path] = hashlib.sha256(data).hexdigest()
    if not run.finish(f"{len(sizes)} file(s) passed the streaming pre-parser"):
        return run.verdict()

    # 3. ledger ------------------------------------------------------------------
    run.stage = "ledger"
    ledger_path = next(p for p in raw if p.startswith(f"{LEDGER_ROOT}/"))
    artifacts = {p: data for p, data in raw.items() if p.startswith(f"{ARTIFACTS_ROOT}/")}
    _, job_id, attempt_id = next(iter(artifacts)).split("/")[:3]
    attempt_root = f"{ARTIFACTS_ROOT}/{job_id}/{attempt_id}"
    consumed = set()
    record: LedgerRecord | None = None
    try:
        record = LedgerRecord.model_validate_json(raw[ledger_path])
        consumed.add(ledger_path)
    except _CAUGHT as exc:
        run.bad_exception(ledger_path, exc)
    if record is not None:
        run.record = record
        if f"{LEDGER_ROOT}/{record.record_id}.json" != ledger_path:
            run.bad("record_id_mismatch", ledger_path, "record_id does not match the file name")
        if (record.job_id, record.attempt_id) != (job_id, attempt_id):
            run.bad(
                "attempt_path_mismatch",
                ledger_path,
                f"record is for {record.job_id}/{record.attempt_id}, files are under {attempt_root}",
            )
        if record.author_role != VERIFIER_ROLE:
            run.bad(
                "not_a_verifier_record",
                ledger_path,
                f"author_role is '{record.author_role}': a contributor record is admitted "
                "through a Data-Lane pull request, never here",
            )
        if record.subject_record_id is None:
            run.bad(
                "missing_subject",
                ledger_path,
                "a verifier record names the record it is about in subject_record_id",
            )
        run.summary.update(
            record_id=record.record_id,
            job_id=record.job_id,
            attempt_id=record.attempt_id,
            operator=record.operator,
            subject_record_id=record.subject_record_id,
            supersedes_record_id=record.supersedes_record_id,
            supersedes_as=record.supersedes_as,
            execution_status=record.execution_status,
            scientific_outcome=record.scientific_outcome,
            evidence_status=record.evidence_status,
            supersession=record.supersession,
            closes_job=record.closes_job,
        )
    if not run.finish(f"{ledger_path} is a verifier's ledger record") or record is None:
        return run.verdict()

    # 4. inventory ---------------------------------------------------------------
    run.stage = "inventory"
    listed = {row.path: row for row in record.artifact_inventory}
    for path in sorted(set(artifacts) - set(listed)):
        run.bad("undeclared_file", path, "present in the admission but absent from the inventory")
    for path in sorted(set(listed) - set(artifacts)):
        run.bad("missing_file", path, "listed in the inventory but absent from the admission")
    for path in sorted(set(listed) & set(artifacts)):
        row = listed[path]
        if row.bytes != len(artifacts[path]) or row.sha256 != run.files[path]:
            run.bad("sha256_mismatch", path, "the inventory does not match the file's raw bytes")
    if not run.finish(f"the inventory matches {len(artifacts)} artifact file(s) byte for byte"):
        return run.verdict()

    # 5. documents ---------------------------------------------------------------
    run.stage = "documents"
    note_path = f"{attempt_root}/{VERIFIER_NOTE_NAME}"
    requery_path = f"{attempt_root}/{VERIFIER_REQUERY_NAME}"
    for path in sorted(set(artifacts) - {note_path, requery_path}):
        run.bad(
            "unexpected_file",
            path,
            f"a verifier admission holds only {VERIFIER_NOTE_NAME} and {VERIFIER_REQUERY_NAME} "
            f"(and never a {MANIFEST_NAME})",
        )
    note: VerifierAuditNote | None = None
    requery: VerifierRequery | None = None
    if note_path not in artifacts:
        run.bad("missing_audit_note", note_path, f"the admission has no {VERIFIER_NOTE_NAME}")
    else:
        try:
            note = VerifierAuditNote.model_validate_json(artifacts[note_path])
            consumed.add(note_path)
        except _CAUGHT as exc:
            run.bad_exception(note_path, exc)
    if requery_path in artifacts:
        try:
            requery = VerifierRequery.model_validate_json(artifacts[requery_path])
            consumed.add(requery_path)
        except _CAUGHT as exc:
            run.bad_exception(requery_path, exc)
    if note is not None and (
        (note.job_id, note.attempt_id, note.record_id, note.subject_record_id)
        != (job_id, attempt_id, record.record_id, record.subject_record_id)
    ):
        run.bad(
            "note_binding_mismatch",
            note_path,
            "the audit note names another job, attempt, record or subject than the record",
        )
    if requery is not None and requery.job_id != job_id:
        run.bad("note_binding_mismatch", requery_path, "the re-query is for another job")
    if not run.finish("the audit documents parse and name this record") or note is None:
        return run.verdict()

    # 6. append_only -------------------------------------------------------------
    run.stage = "append_only"
    superseded: LedgerRecord | None = None
    try:
        if base.exists(ledger_path):
            run.bad(
                "record_exists",
                ledger_path,
                "a ledger file is never overwritten: this record_id already exists on main",
            )
        if base.exists(attempt_root):
            run.bad(
                "attempt_exists",
                attempt_root,
                "this attempt directory already exists on main",
            )
        for label, target in (
            ("supersedes_record_id", record.supersedes_record_id),
            ("supersession", record.supersession.partition(":")[2] or None),
        ):
            if target is None:
                continue
            other = _base_record(base, target)
            if other is None:
                run.bad(
                    "reference_not_on_main",
                    ledger_path,
                    f"{label} names '{target}', which is not a ledger record on main",
                )
            elif other.job_id != job_id:
                run.bad(
                    "reference_other_job",
                    ledger_path,
                    f"{label} names '{target}', a record of job '{other.job_id}'",
                )
            elif label == "supersedes_record_id":
                superseded = other
                already = _superseders(base, target)
                if already:
                    run.bad(
                        "already_superseded",
                        ledger_path,
                        f"'{target}' is already superseded or corrected on main by {already}",
                    )
    except _CAUGHT as exc:
        run.bad_exception(ledger_path, exc)
    if not run.finish("the record and its attempt are new; every referenced record is on main"):
        return run.verdict()

    # 7. mission_binding ---------------------------------------------------------
    run.stage = "mission_binding"
    mission = None
    spec_bytes = base.read(f"{MISSIONS_ROOT}/{job_id}/{SPEC_NAME}")
    if spec_bytes is None:
        run.bad(
            "mission_not_registered",
            None,
            f"no frozen Phase-0 spec for job '{job_id}' is committed on main",
        )
    else:
        try:
            mission = parse_mission(
                job_id, spec_bytes, base.read(f"{MISSIONS_ROOT}/{job_id}/{ASSIGNMENT_NAME}")
            )
        except MissionRegistryError as exc:
            run.bad("registry_invalid", None, str(exc)[:400])
    if mission is not None:
        if mission.lane != "data" or record.lane != "data":
            run.bad(
                "lane_mismatch", ledger_path, "verifier admission covers Data-Lane missions only"
            )
        if record.spec_sha256 != mission.spec_sha256:
            run.bad(
                "spec_sha256_mismatch",
                ledger_path,
                "spec_sha256 is not the SHA-256 of the mission spec committed on main",
            )
        if mission.tier == "1_archival" and mission.assignment is None:
            run.bad(
                "assignment_not_registered",
                None,
                f"no witnessed assignment for job '{job_id}' is committed on main",
            )
        if record.assignment_sha256 != mission.assignment_sha256:
            run.bad(
                "assignment_sha256_mismatch",
                ledger_path,
                "assignment_sha256 is not the SHA-256 of the witnessed assignment committed on main"
                if mission.tier == "1_archival"
                else "a 0_compute record carries no assignment_sha256",
            )
        run.summary.update(
            tier=mission.tier,
            spec_sha256=mission.spec_sha256,
            assignment_sha256=mission.assignment_sha256,
        )
    if (
        not run.finish("spec_sha256 and assignment_sha256 match the blobs on main")
        or mission is None
    ):
        return run.verdict()

    # 8. subject -----------------------------------------------------------------
    run.stage = "subject"
    subject: LedgerRecord | None = None
    try:
        subject = _base_record(base, record.subject_record_id)
    except _CAUGHT as exc:
        run.bad_exception(f"{LEDGER_ROOT}/{record.subject_record_id}.json", exc)
    else:
        if subject is None:
            run.bad(
                "subject_not_on_main",
                ledger_path,
                f"subject_record_id '{record.subject_record_id}' is not a ledger record on main",
            )
    if subject is not None:
        if subject.job_id != job_id:
            run.bad(
                "subject_other_job", ledger_path, f"the subject is a record of '{subject.job_id}'"
            )
        if subject.author_role != CONTRIBUTOR_ROLE:
            run.bad(
                "subject_not_contributor",
                ledger_path,
                "the subject of a verifier record is a contributor's record",
            )
        if (subject.spec_sha256, subject.assignment_sha256) != (
            mission.spec_sha256,
            mission.assignment_sha256,
        ):
            run.bad(
                "subject_stale_binding",
                ledger_path,
                "the subject was made against another spec or assignment than the one on main",
            )
        if note.subject_attempt_id != subject.attempt_id:
            run.bad(
                "note_binding_mismatch",
                note_path,
                f"the note names attempt '{note.subject_attempt_id}'; the subject is attempt "
                f"'{subject.attempt_id}'",
            )
        if record.attempt_id == subject.attempt_id:
            run.bad(
                "attempt_path_mismatch",
                ledger_path,
                "a verifier record has its own attempt_id, not the subject's",
            )
    if not run.finish(f"subject {record.subject_record_id} is on main for this mission"):
        return run.verdict()
    assert subject is not None

    # 9. audit -------------------------------------------------------------------
    run.stage = "audit"
    match = _AUDITED_RE.fullmatch(record.evidence_status)
    audit_passed: bool | None = None
    if match is None:
        if requery is not None:
            run.bad(
                "unexpected_file",
                requery_path,
                f"a {VERIFIER_REQUERY_NAME} belongs to an archive_audited record only",
            )
        run.finish("not applicable: the record claims no archive audit")
    else:
        audit_passed = _stage_audit(
            run, base, mission, subject, record, note, requery, artifacts.get(requery_path), match
        )
        run.finish(
            f"archive audit recomputed: {run.summary.get('n_cones_audited')}/"
            f"{run.summary.get('n_cones_assigned')} cone(s), classification "
            f"'{run.summary.get('audit_classification')}'"
        )
    if run.stages["audit"][0] != "pass":
        return run.verdict()

    # 10. authority --------------------------------------------------------------
    run.stage = "authority"
    _stage_authority(
        run, mission.tier, record, subject, note, superseded, audit_passed, ledger_path
    )
    if not run.finish(
        f"evidence_status '{record.evidence_status}', scientific_outcome "
        f"'{record.scientific_outcome}', closes_job={record.closes_job}"
    ):
        return run.verdict()

    # 11. consumption ------------------------------------------------------------
    run.stage = "consumption"
    for path in sorted(set(raw) - consumed):
        run.bad("unconsumed_blob", path, "no typed validator consumed this file")
    run.finish(f"{len(raw)}/{len(raw)} file(s) consumed by a typed validator")
    return run.verdict()


def _stage_audit(
    run: _Run,
    base: BaseTree,
    mission,
    subject: LedgerRecord,
    record: LedgerRecord,
    note: VerifierAuditNote,
    requery: VerifierRequery | None,
    requery_bytes: bytes | None,
    match: re.Match,
) -> bool | None:
    """Recompute the archive audit; return whether it is qualified-null eligible."""
    ledger_path = f"{LEDGER_ROOT}/{record.record_id}.json"
    if mission.tier != "1_archival":
        run.bad("evidence_not_applicable", ledger_path, "a 0_compute mission has no archive audit")
        return None
    if requery is None or requery_bytes is None:
        run.bad(
            "missing_requery",
            None,
            f"archive_audited needs the verifier's {VERIFIER_REQUERY_NAME}: the audit is "
            "recomputed from it, never declared",
        )
        return None
    assigned = list(mission.assigned_cones)
    try:
        manifest_raw = base.read(
            f"{ARTIFACTS_ROOT}/{subject.job_id}/{subject.attempt_id}/{MANIFEST_NAME}"
        )
        if manifest_raw is None:
            raise ArtifactStructureError("missing_manifest", "the subject attempt has no manifest")
        manifest = _guarded(ArtifactManifest, manifest_raw)
        rows = [row for row in manifest.files if row.role == "archival_submission"]
        if len(rows) != 1:
            raise ArtifactStructureError("role_count", "the subject has no single submission")
        submission_raw = base.read(rows[0].path)
        if submission_raw is None or hashlib.sha256(submission_raw).hexdigest() != rows[0].sha256:
            raise ArtifactStructureError(
                "sha256_mismatch",
                "the subject's submission on main is not the one its manifest names",
            )
        submission = _guarded(ArchivalSubmission, submission_raw)
        report = reconcile_archival_submission(
            submission,
            requery,
            assigned_cones=assigned,
            rules=mission.spec.recovery_control_rules,
            criteria=mission.spec.qualified_null_criteria,
            spec=mission.spec,
        )
    except _CAUGHT as exc:
        run.bad_exception(None, exc)
        return None
    # A cone is audited when the verifier re-queried it and that transfer was complete.
    broken = {
        finding.cone_id
        for finding in report.findings
        if finding.code.startswith(_VERIFIER_TRANSPORT_PREFIX)
    }
    requeried = {cone.cone_id for cone in requery.cones}
    n_audited = sum(cone in requeried and cone not in broken for cone in assigned)
    k, big_k = int(match.group(1)), int(match.group(2))
    run.summary.update(
        n_cones_audited=n_audited,
        n_cones_assigned=len(assigned),
        audit_classification=report.classification,
        audit_findings=[f"{f.code}[{f.cone_id or 'run'}]" for f in report.findings][:32],
    )
    if big_k != len(assigned):
        run.bad(
            "audit_wrong_k",
            ledger_path,
            f"archive_audited(k/{big_k}): the verified draw has {len(assigned)} cone(s)",
        )
    if k != n_audited:
        run.bad(
            "audit_k_mismatch",
            ledger_path,
            f"archive_audited({k}/{big_k}): the re-query covers {n_audited} assigned cone(s) "
            "with a complete transfer",
        )
    if (note.n_cones_audited, note.n_cones_assigned) != (n_audited, len(assigned)) or (
        note.requery_sha256 != hashlib.sha256(requery_bytes).hexdigest()
    ):
        run.bad(
            "audit_note_mismatch",
            None,
            "the audit note's cone counts or requery_sha256 are not what the re-query gives",
        )
    return report.qualified_null_eligible and n_audited == len(assigned)


def _stage_authority(
    run: _Run,
    tier: str,
    record: LedgerRecord,
    subject: LedgerRecord,
    note: VerifierAuditNote,
    superseded: LedgerRecord | None,
    audit_passed: bool | None,
    ledger_path: str,
) -> None:
    evidence = record.evidence_status
    audited = audit_passed is not None
    allowed = TIER0_EVIDENCE if tier == "0_compute" else TIER1_FIXED_EVIDENCE
    if not audited and evidence not in allowed:
        run.bad(
            "evidence_not_applicable",
            ledger_path,
            f"evidence_status '{evidence}' is not a verifier label of a {tier} mission",
        )
    kinds = ("archive_audit",) if audited else VERIFIER_NOTE_KIND_FOR_EVIDENCE.get(evidence, ())
    if note.kind not in kinds:
        run.bad(
            "note_kind_mismatch",
            ledger_path,
            f"evidence_status '{evidence}' is backed by an audit note of kind {list(kinds)}, "
            f"not '{note.kind}'",
        )
    if note.kind == "correction" and record.supersedes_record_id is None:
        run.bad(
            "note_kind_mismatch",
            ledger_path,
            "a correction note belongs to a record that supersedes or corrects another",
        )
    if record.closes_job and not (audited and audit_passed):
        run.bad(
            "verifier_premature_close",
            ledger_path,
            "closes_job=true is admitted only for a Tier-1 archive_audited(K/K) record whose "
            "recomputed 100%-cone audit is qualified-null eligible",
        )
    if record.supersession != ACTIVE_SUPERSESSION and record.closes_job:
        run.bad("verifier_premature_close", ledger_path, "a non-active record closes nothing")
    if audited:
        if record.qualified_null_controls_passed != bool(audit_passed):
            run.bad(
                "controls_flag_mismatch",
                ledger_path,
                f"qualified_null_controls_passed={record.qualified_null_controls_passed} but the "
                f"recomputed audit is {'passing' if audit_passed else 'not passing'}",
            )
    elif (
        evidence == "independent_confirmation"
        and record.qualified_null_controls_passed != subject.qualified_null_controls_passed
    ):
        run.bad(
            "controls_flag_mismatch",
            ledger_path,
            "an independent confirmation carries the subject's controls verdict",
        )
    if (
        record.scientific_outcome in CONTROLLED_OUTCOMES
        and record.scientific_outcome != subject.scientific_outcome
    ):
        run.bad(
            "verifier_originated_finding",
            ledger_path,
            f"scientific_outcome '{record.scientific_outcome}' is not the subject's outcome "
            f"'{subject.scientific_outcome}': a verifier confirms, audits or downgrades a "
            "finding and never originates one",
        )
    if (
        evidence == "independent_confirmation"
        and record.scientific_outcome != subject.scientific_outcome
    ):
        run.bad(
            "confirmation_outcome_mismatch",
            ledger_path,
            "an independent confirmation carries the subject's scientific_outcome",
        )
    if superseded is not None and superseded.record_id == record.record_id:
        run.bad("reference_not_on_main", ledger_path, "a record cannot supersede itself")
