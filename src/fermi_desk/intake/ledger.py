"""The append-only ``ledger/`` and the materialised board (docs/V0_3_SPEC.md Sections 2.2,
5.3 and 6; SPEC.md Section 4.6; rulings v0.3.0-P1, P6 and P7).

``ledger/<record_id>.json`` holds one immutable record per attempt. Nothing here edits a
ledger file. Status that changes over time is *derived*: a record is superseded or
corrected when a later verifier record names it (``supersedes_record_id``), and a job is
completed when an active record closes it under the authority rules below.

``rebuild`` regenerates two files from one snapshot of the working tree:

- ``runs/board.json``     every mission, queue job and ledger record with its derived state;
- ``runs/queue.sqlite``   the queue database the read-only server opens.

Both are written to a temporary file in the destination directory and moved into place
with ``os.replace``; both carry the same ``as_of_commit`` (strictly git-backed, ruling
v0.2.3-R6) and ``generated_at_utc``, so a reader can tell a matching pair from a torn one.
Neither file is an input to anything: a rebuild starts from an empty database.

Who closes a job (``closes_job`` is honoured only when all of this holds):

- the record is ``completed``, ``qualified_null``, with passing controls (schema rule,
  ruling v0.3.0-P1) and its derived supersession is ``active``;
- it carries the digests of the spec (and assignment) registered now;
- Tier-0: a contributor's ``offline_replayed`` record (ruling v0.3.0-P6);
- Tier-1: a verifier's ``archive_audited(K/K)`` record, ``K`` the number of drawn cones
  (ruling v0.3.0-P7).

A record that claims to close a job without meeting them stays on the board with the
reason; it closes nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import ValidationError

from fermi_desk.errors import FermiDeskError, LedgerIntegrityError, MissionRegistryError
from fermi_desk.intake.json_guard import validate_guarded_model
from fermi_desk.intake.missions import Mission, load_missions
from fermi_desk.intake.paths import LEDGER_ROOT, MAX_FILE_BYTES_EXCLUSIVE
from fermi_desk.intake.schemas import (
    ACTIVE_SUPERSESSION,
    CONTRIBUTOR_ROLE,
    VERIFIER_ROLE,
    ArtifactManifest,
    ComputeReceipt,
    LedgerRecord,
)

BOARD_SCHEMA = "fermi-desk/v0.3/p1/board/1"
REPOSITORY_URL = "https://github.com/fermidesk/fermi-desk"
BOARD_NAME = "board.json"
QUEUE_NAME = "queue.sqlite"
LEDGER_KEEP_NAME = ".gitkeep"
EXECUTABLE = "fermi-desk"
META_TABLE = "board_meta"

_RECORD_FILE_RE = re.compile(r"([a-z0-9][a-z0-9_-]{0,95})\.json")
_AUDITED_FULL_RE = re.compile(r"archive_audited\(([1-9][0-9]{0,5})/([1-9][0-9]{0,5})\)")


# ====================================================================== ledger
@dataclass(frozen=True)
class LedgerEntry:
    """One committed ledger record with its derived (materialised) supersession."""

    record: LedgerRecord
    path: str
    sha256: str
    effective_supersession: str  # active | superseded_by:<id> | corrected_by:<id>
    # Digest of the attempt's result payload, read from its manifest (``None`` when the
    # attempt carries no result payload, e.g. a verifier's audit note, or was not read).
    output_sha256: str | None = None

    @property
    def active(self) -> bool:
        return self.effective_supersession == ACTIVE_SUPERSESSION


def _fail(message: str) -> LedgerIntegrityError:
    return LedgerIntegrityError(message)


def _check_inventory(record: LedgerRecord, root: Path) -> None:
    """Every artifact a record lists is in the tree, byte for byte."""
    for row in record.artifact_inventory:
        path = Path(root).joinpath(*row.path.split("/"))
        if not path.is_file() or path.is_symlink():
            raise _fail(
                f"ledger/{record.record_id}.json lists {row.path}, which is not in the tree"
            )
        data = path.read_bytes()
        if len(data) != row.bytes or hashlib.sha256(data).hexdigest() != row.sha256:
            raise _fail(
                f"ledger/{record.record_id}.json: {row.path} is not the {row.bytes} bytes / "
                f"SHA-256 {row.sha256[:16]}... the record lists"
            )


def payload_output_sha256(root: Path, record: LedgerRecord) -> str | None:
    """Digest of one attempt's result payload, by the roles its own manifest declares.

    Tier-0: the compute receipt's ``output_sha256``. Tier-1: the file SHA-256 of the
    archival submission. ``None`` for an attempt with neither (a verifier's audit note) or
    whose manifest cannot be read: this is a display digest, never a gate.
    """
    base = Path(root)
    manifest_path = base / "artifacts" / record.job_id / record.attempt_id / "manifest.json"
    try:
        manifest = validate_guarded_model(ArtifactManifest, manifest_path.read_bytes())
        for row in manifest.files:
            if row.role == "compute_receipt":
                receipt = validate_guarded_model(
                    ComputeReceipt, base.joinpath(*row.path.split("/")).read_bytes()
                )
                return receipt.output_sha256
            if row.role == "archival_submission":
                return row.sha256
    except (OSError, FermiDeskError, ValidationError):
        return None
    return None


# CRediT roles a ledger record earns (docs/V0_3_SPEC.md Section 8, pillar 1). Derived from
# what the record is, never self-declared: a Data-Lane execution is an Investigation; an
# archival one also curates the pre-cut archive rows it publishes; a verifier's record is
# Validation. Methodology and Software belong to Methods-Lane pull requests, which have
# no ledger record.
CREDIT_ROLES = {
    (CONTRIBUTOR_ROLE, "0_compute"): ("Investigation",),
    (CONTRIBUTOR_ROLE, "1_archival"): ("Investigation", "Data Curation"),
    (VERIFIER_ROLE, "0_compute"): ("Validation",),
    (VERIFIER_ROLE, "1_archival"): ("Validation",),
}


def credit_roles(author_role: str, tier: str | None) -> list[str]:
    """The derived CRediT roles of one ledger record (empty when the tier is unknown)."""
    return list(CREDIT_ROLES.get((author_role, tier or ""), ()))


def load_ledger(root: Path, *, check_artifacts: bool = True) -> list[LedgerEntry]:
    """Every committed ledger record, oldest first, with supersession resolved.

    Each file passes the bounded JSON guard and the strict ``LedgerRecord`` model, is named
    after its ``record_id``, and (``check_artifacts``) lists artifacts that exist in the
    tree with the recorded size and SHA-256. Reference integrity: a ``subject_record_id``,
    ``supersedes_record_id`` or ``supersession`` target is a record of the ledger and of the
    same job; only a verifier record supersedes or names a subject; a record is superseded
    by at most one other; nothing supersedes itself, directly or in a cycle.
    Raises ``LedgerIntegrityError`` on the first violation.
    """
    directory = Path(root) / LEDGER_ROOT
    if not directory.exists():
        return []
    if not directory.is_dir() or directory.is_symlink():
        raise _fail(f"{LEDGER_ROOT} must be a directory")
    records: dict[str, tuple[LedgerRecord, str]] = {}
    for child in sorted(directory.iterdir(), key=lambda p: p.name):
        if child.name == LEDGER_KEEP_NAME:
            continue
        match = _RECORD_FILE_RE.fullmatch(child.name)
        info = os.lstat(child)
        if match is None or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise _fail(
                f"{LEDGER_ROOT}/{child.name}: the ledger holds only regular <record_id>.json files"
            )
        if info.st_size >= MAX_FILE_BYTES_EXCLUSIVE:
            raise _fail(f"{LEDGER_ROOT}/{child.name}: {info.st_size} bytes is too large")
        raw = child.read_bytes()
        try:
            record = validate_guarded_model(LedgerRecord, raw)
        except (FermiDeskError, ValidationError) as exc:
            raise _fail(
                f"{LEDGER_ROOT}/{child.name}: {type(exc).__name__}: {str(exc)[:300]}"
            ) from exc
        if record.record_id != match.group(1):
            raise _fail(
                f"{LEDGER_ROOT}/{child.name}: record_id '{record.record_id}' is not its name"
            )
        if check_artifacts:
            _check_inventory(record, root)
        records[record.record_id] = (record, hashlib.sha256(raw).hexdigest())

    superseded_by: dict[str, LedgerRecord] = {}
    for record, _ in records.values():
        where = f"{LEDGER_ROOT}/{record.record_id}.json"
        references = (
            ("subject_record_id", record.subject_record_id),
            ("supersedes_record_id", record.supersedes_record_id),
            ("supersession", record.supersession.partition(":")[2] or None),
        )
        for label, target in references:
            if target is None:
                continue
            other = records.get(target)
            if other is None:
                raise _fail(f"{where}: {label} names '{target}', which is not in the ledger")
            if other[0].job_id != record.job_id:
                raise _fail(f"{where}: {label} names '{target}', a record of another job")
        if record.author_role != VERIFIER_ROLE and (
            record.subject_record_id is not None or record.supersedes_record_id is not None
        ):
            raise _fail(f"{where}: only a verifier record supersedes or names a subject")
        if record.supersedes_record_id is not None:
            earlier = superseded_by.get(record.supersedes_record_id)
            if earlier is not None:
                raise _fail(
                    f"{where}: '{record.supersedes_record_id}' is already superseded by "
                    f"'{earlier.record_id}'"
                )
            superseded_by[record.supersedes_record_id] = record
    for start in superseded_by:  # no cycle: following "superseded by" must terminate
        seen, current = {start}, superseded_by[start].record_id
        while current in superseded_by:
            if current in seen:
                raise _fail(f"{LEDGER_ROOT}: supersession cycle through '{current}'")
            seen.add(current)
            current = superseded_by[current].record_id

    entries = []
    for record, digest in records.values():
        newer = superseded_by.get(record.record_id)
        effective = (
            f"{newer.supersedes_as}:{newer.record_id}" if newer is not None else record.supersession
        )
        entries.append(
            LedgerEntry(
                record,
                f"{LEDGER_ROOT}/{record.record_id}.json",
                digest,
                effective,
                payload_output_sha256(root, record) if check_artifacts else None,
            )
        )
    entries.sort(key=lambda entry: (entry.record.created_at_utc, entry.record.record_id))
    return entries


def closing_refusal(entry: LedgerEntry, mission: Mission | None) -> str | None:
    """Why a record that declares ``closes_job=true`` does not close its job (``None``: it does)."""
    record = entry.record
    if mission is None:
        return "no mission is registered for this job"
    if not entry.active:
        return f"the record is {entry.effective_supersession}"
    if (record.spec_sha256, record.assignment_sha256) != (
        mission.spec_sha256,
        mission.assignment_sha256,
    ):
        return "the record was made against another spec or assignment than the one registered"
    if mission.tier == "0_compute":
        if record.author_role != CONTRIBUTOR_ROLE or record.evidence_status != "offline_replayed":
            return "a Tier-0 job is closed by a contributor's offline_replayed record (v0.3.0-P6)"
        return None
    match = _AUDITED_FULL_RE.fullmatch(record.evidence_status)
    if record.author_role != VERIFIER_ROLE or match is None:
        return "a Tier-1 job is closed by a verifier's archive_audited(K/K) record (v0.3.0-P7)"
    k, big_k = int(match.group(1)), int(match.group(2))
    if k != big_k or big_k != len(mission.assigned_cones):
        return (
            f"archive_audited({k}/{big_k}) is not a 100% audit of the "
            f"{len(mission.assigned_cones)} drawn cone(s)"
        )
    return None


@dataclass(frozen=True)
class JobState:
    """The derived ledger state of one mission."""

    job_id: str
    records: tuple[LedgerEntry, ...]
    closing: LedgerEntry | None
    refusals: Mapping[str, str]  # record_id -> why its closes_job claim is not honoured

    @property
    def evidence_status(self) -> str | None:
        """How far the job's result has been checked, as the newest relevant active record says.

        For a closed job: the closing record, or a later active verifier record about it (a
        confirmation of the attempt that closed the job). For an open job: the newest active
        record. ``records`` is ordered oldest first.
        """
        active = [entry for entry in self.records if entry.active]
        if self.closing is None:
            return active[-1].record.evidence_status if active else None
        closing_id = self.closing.record.record_id
        about = [
            entry
            for entry in active
            if entry.record.record_id == closing_id or entry.record.subject_record_id == closing_id
        ]
        return about[-1].record.evidence_status


@dataclass(frozen=True)
class Snapshot:
    """Missions, ledger and derived job states read from one working tree."""

    missions: Mapping[str, Mission]
    entries: tuple[LedgerEntry, ...]
    states: Mapping[str, JobState]


def load_snapshot(root: Path, *, check_artifacts: bool = True) -> Snapshot:
    """Read and cross-check the mission registry and the ledger of ``root``."""
    missions = load_missions(root)
    entries = load_ledger(root, check_artifacts=check_artifacts)
    for entry in entries:
        if entry.record.job_id not in missions:
            raise _fail(
                f"{entry.path}: job '{entry.record.job_id}' has no mission under data/missions/"
            )
    states = {}
    for job_id, mission in missions.items():
        mine = tuple(entry for entry in entries if entry.record.job_id == job_id)
        closing, refusals = None, {}
        for entry in mine:
            if not entry.record.closes_job:
                continue
            reason = closing_refusal(entry, mission)
            if reason is not None:
                refusals[entry.record.record_id] = reason
            elif closing is None:
                closing = entry
        states[job_id] = JobState(job_id, mine, closing, refusals)
    return Snapshot(missions, tuple(entries), states)


def closing_output(root: Path, entry: LedgerEntry) -> dict[str, Any]:
    """What the queue row of a closed job records: the closing attempt's result payload.

    ``output_sha256`` is the compute receipt's own ``output_sha256`` (Tier-0) or the file
    SHA-256 of the audited submission (Tier-1, where the closing record is the verifier's
    and the payload is its subject's).
    """
    record = entry.record
    attempt = record.attempt_id
    if record.subject_record_id is not None:
        subject = validate_guarded_model(
            LedgerRecord,
            (Path(root) / LEDGER_ROOT / f"{record.subject_record_id}.json").read_bytes(),
        )
        attempt = subject.attempt_id
    manifest_path = Path(root) / "artifacts" / record.job_id / attempt / "manifest.json"
    out: dict[str, Any] = {
        "code_git_sha": record.code_git_sha,
        "rng_seed": None,
        "output_sha256": None,
        "output_path": None,
        "completed_at": record.created_at_utc,
    }
    try:
        manifest = validate_guarded_model(ArtifactManifest, manifest_path.read_bytes())
        for row in manifest.files:
            if row.role == "compute_receipt":
                receipt = validate_guarded_model(
                    ComputeReceipt, Path(root).joinpath(*row.path.split("/")).read_bytes()
                )
                out.update(
                    rng_seed=receipt.rng_seed,
                    output_sha256=receipt.output_sha256,
                    output_path=row.path,
                )
            elif row.role == "archival_submission":
                out.update(output_sha256=row.sha256, output_path=row.path)
    except (OSError, FermiDeskError, ValidationError) as exc:
        raise _fail(
            f"{entry.path}: the closing attempt's payload cannot be read ({type(exc).__name__})"
        ) from exc
    return out


# ============================================================ typed job contract
def cli_step(
    step: str, verb: Sequence[str], args: Mapping[str, Any], inputs: Sequence[str] = ()
) -> dict[str, Any]:
    """One typed CLI invocation: an executable, a verb, known arguments and required inputs.

    Never a shell string. ``args`` are argument values already known; ``inputs`` names the
    arguments the caller must supply.
    """
    return {
        "step": step,
        "executable": EXECUTABLE,
        "verb": list(verb),
        "args": dict(args),
        "inputs": list(inputs),
    }


def cli_steps(job_id: str, tier: str, mission: Mission | None, seed: int = 42) -> list[dict]:
    """The ordered contributor loop of a job (docs/V0_3_SPEC.md Section 3.5)."""
    steps = [cli_step("show", ("queue", "show"), {"job_id": job_id})]
    if mission is not None and mission.is_fixed_catalog:
        # A Methods-Lane audit of a fixed catalog: nothing is drawn, so nothing is claimed;
        # it is run by a maintainer with the job's opt-in script.
        return steps
    steps.append(cli_step("claim", ("queue", "claim"), {"job_id": job_id}, ("by",)))
    if tier == "0_compute":
        if mission is not None and mission.spec.compute_grid is not None:
            seed = mission.spec.compute_grid.engine.seed
        steps += [
            cli_step("run", ("queue", "run"), {"job_id": job_id, "seed": seed}),
            cli_step("replay", ("queue", "replay"), {"job_id": job_id}),
        ]
    if mission is not None and mission.lane == "data":
        inputs = ("by",) if tier == "0_compute" else ("by", "archival_submission")
        steps += [
            cli_step("submit", ("submit",), {"job_id": job_id}, inputs),
            cli_step("validate", ("validate",), {}, ("artifact_only",)),
        ]
    return steps


def issue_fields(job_id: str, mission: Mission | None) -> dict[str, Any]:
    """Where a job is coordinated. No issue number is invented.

    ``issue_url`` is ``null`` until a canonical issue is recorded for the job; the title a
    maintainer opens it under and a search for it are given instead.
    """
    if mission is None:
        return {"issue_url": None, "issue_title": None, "issue_search_url": None}
    title = f"mission: {job_id}"
    query = quote(f'is:issue in:title "{title}"', safe="")
    return {
        "issue_url": None,
        "issue_title": title,
        "issue_search_url": f"{REPOSITORY_URL}/issues?q={query}",
    }


def job_contract(
    job_id: str,
    tier: str,
    mission: Mission | None,
    state: JobState | None,
    as_of_commit: str,
) -> dict[str, Any]:
    """The typed v0.3 fields of one queue job (``GET /api/queue``, ``runs/board.json``)."""
    steps = cli_steps(job_id, tier, mission)
    assignment = mission.assignment if mission is not None else None
    return {
        "lane": mission.lane if mission is not None else None,
        "mission_registered": mission is not None,
        "spec_sha256": mission.spec_sha256 if mission is not None else None,
        "assignment_sha256": mission.assignment_sha256 if mission is not None else None,
        "assignment_status": mission.assignment_status if mission is not None else None,
        # The witnessed draw (v0.3.0d). A registered assignment was re-verified end to end
        # when the registry was loaded: witness round, BLS signature, seed and cone draw.
        "assignment_id": assignment.assignment_id if assignment is not None else None,
        "drand_round": assignment.drand_round if assignment is not None else None,
        "n_assigned_cones": len(mission.assigned_cones) if assignment is not None else None,
        "evidence_status": state.evidence_status if state is not None else None,
        "closed_by_record_id": (
            state.closing.record.record_id if state is not None and state.closing else None
        ),
        **issue_fields(job_id, mission),
        "as_of_commit": as_of_commit,
        "cli_invocation": steps[0],
        "cli_steps": steps,
    }


def claim_request(mission: Mission, operator: str) -> dict[str, Any]:
    """A non-exclusive Tier-1 claim request for the job's canonical issue.

    It names what is being claimed; it grants nothing. A maintainer answers the first
    eligible request on the issue with a grant (docs/V0_3_SPEC.md Section 6).
    """
    if mission.assignment is None:
        raise MissionRegistryError(
            f"{mission.job_id} has no witnessed assignment: there are no drawn cones to claim"
        )
    fields = issue_fields(mission.job_id, mission)
    body = "\n".join(
        [
            f"**Claim request** for `{mission.job_id}`",
            "",
            f"- operator: `{operator}`",
            f"- job_id: `{mission.job_id}`",
            f"- spec_sha256: `{mission.spec_sha256}`",
            f"- assignment_sha256: `{mission.assignment_sha256}`",
            f"- assignment_id: `{mission.assignment.assignment_id}`",
            f"- assigned cones: {', '.join(f'`{c}`' for c in mission.assigned_cones)}",
            "",
            "This comment is a request, not a lease. I will start only after a maintainer "
            "grant naming me, this job and an attempt id (72-hour window).",
        ]
    )
    return {
        "exclusive": False,
        "job_id": mission.job_id,
        "operator": operator,
        "spec_sha256": mission.spec_sha256,
        "assignment_sha256": mission.assignment_sha256,
        "assignment_id": mission.assignment.assignment_id,
        "assigned_cones": list(mission.assigned_cones),
        **fields,
        "comment_body": body,
    }


# ======================================================================= board
def _now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def mission_completion(
    mission: Mission, state: JobState, job_row: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """How a mission was completed, or ``None`` while it is open.

    A Data-Lane mission is completed only by an active ledger record that closes it. A
    fixed-catalog Methods-Lane audit has no ledger record by construction (nothing is drawn
    or claimed): it is completed when its queue row is, i.e. when its promoted,
    SHA-256-pinned artifact passed the full offline verification (``queue seed`` /
    ``rebuild``). The artifact's file digest and commit are the row's.
    """
    if state.closing is not None:
        return {"completed_by": "ledger_record", "record_id": state.closing.record.record_id}
    if (
        mission.is_fixed_catalog
        and job_row is not None
        and job_row.get("status") == "completed"
        and job_row.get("output_sha256")
    ):
        return {
            "completed_by": "pinned_artifact",
            "output_path": job_row.get("output_path"),
            "output_sha256": job_row["output_sha256"],
            "code_git_sha": job_row.get("code_git_sha"),
            "completed_at": job_row.get("completed_at"),
        }
    return None


def _mission_card(
    mission: Mission,
    state: JobState,
    as_of_commit: str,
    job_row: Mapping[str, Any] | None = None,
    artifact_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    spec = mission.spec
    completion = mission_completion(mission, state, job_row)
    by_artifact = completion is not None and completion["completed_by"] == "pinned_artifact"
    return {
        "job_id": mission.job_id,
        "title": spec.title,
        "question": spec.question,
        "tier": spec.tier,
        "hypothesis_id": spec.hypothesis_id,
        "competing_hypothesis_id": spec.competing_hypothesis_id,
        "spec_path": mission.spec_path,
        "assignment_path": mission.assignment_path if mission.assignment is not None else None,
        "assignment_id": mission.assignment.assignment_id if mission.assignment else None,
        "assigned_cones": list(mission.assigned_cones),
        "drand_round": mission.assignment.drand_round if mission.assignment else None,
        "n_candidate_cones": len(spec.sky_mask.candidate_cones) if spec.sky_mask else 0,
        "max_cones": spec.max_cones,
        "qualified_null_criteria": spec.qualified_null_criteria.model_dump(mode="json"),
        "recovery_control_rules": spec.recovery_control_rules.model_dump(mode="json"),
        "status": "completed" if completion is not None else "open",
        # v0.3.0e: "ledger_record" (an active closing record), "pinned_artifact" (a
        # fixed-catalog audit completed by its verified overlay) or null while open.
        "completed_by": None if completion is None else completion["completed_by"],
        "artifact_completion": completion if by_artifact else None,
        "artifact_evidence": dict(artifact_evidence) if by_artifact and artifact_evidence else None,
        "n_records": len(state.records),
        "n_active_records": sum(entry.active for entry in state.records),
        **job_contract(mission.job_id, spec.tier, mission, state, as_of_commit),
    }


def _referenced_by(entries: Sequence[LedgerEntry]) -> dict[str, list[dict[str, str]]]:
    """``record_id -> [{record_id, relation}]``: the later records that name each record.

    ``subject_of``: a verifier record about it (audit, confirmation, drift);
    ``superseded_by`` / ``corrected_by``: the verifier record that replaces it. Oldest
    first, as ``entries`` is ordered.
    """
    out: dict[str, list[dict[str, str]]] = {}
    for entry in entries:
        record = entry.record
        if record.subject_record_id is not None:
            out.setdefault(record.subject_record_id, []).append(
                {"record_id": record.record_id, "relation": "subject_of"}
            )
        if record.supersedes_record_id is not None:
            out.setdefault(record.supersedes_record_id, []).append(
                {"record_id": record.record_id, "relation": str(record.supersedes_as)}
            )
    return out


def _record_row(
    entry: LedgerEntry,
    state: JobState,
    tier: str | None = None,
    referenced_by: Sequence[Mapping[str, str]] = (),
) -> dict[str, Any]:
    record = entry.record
    closes = state.closing is not None and state.closing.record.record_id == record.record_id
    return {
        "record_id": record.record_id,
        "path": entry.path,
        "sha256": entry.sha256,
        "job_id": record.job_id,
        "tier": tier,
        "credit_roles": credit_roles(record.author_role, tier),
        "output_sha256": entry.output_sha256,
        "referenced_by": [dict(ref) for ref in referenced_by],
        "attempt_id": record.attempt_id,
        "operator": record.operator,
        "author_role": record.author_role,
        "created_at_utc": record.created_at_utc,
        "code_git_sha": record.code_git_sha,
        "execution_status": record.execution_status,
        "scientific_outcome": record.scientific_outcome,
        "evidence_status": record.evidence_status,
        "supersession": record.supersession,
        "effective_supersession": entry.effective_supersession,
        "subject_record_id": record.subject_record_id,
        "supersedes_record_id": record.supersedes_record_id,
        "supersedes_as": record.supersedes_as,
        "qualified_null_controls_passed": record.qualified_null_controls_passed,
        "closes_job": record.closes_job,
        "closes_job_effective": closes,
        "closing_refusal": state.refusals.get(record.record_id),
        "harness_telemetry": (
            record.harness_telemetry.model_dump(mode="json") if record.harness_telemetry else None
        ),
        "artifact_paths": [row.path for row in record.artifact_inventory],
    }


def build_board(
    snapshot: Snapshot,
    jobs: Sequence[Mapping[str, Any]],
    *,
    as_of_commit: str,
    as_of_head: str,
    generated_at_utc: str,
    artifact_evidence: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The board document. ``jobs`` are the rows of the queue database built beside it.

    ``artifact_evidence`` (v0.3.0e) maps a fixed-catalog mission to the realized evidence of
    its pinned artifact (``queue.runners.ARTIFACT_MISSION_EVIDENCE``); it is shown on the
    mission card only when the queue row is completed by that artifact.
    """
    rows_by_id = {row["job_id"]: row for row in jobs}
    evidence = artifact_evidence or {}
    job_rows = []
    for row in jobs:
        mission = snapshot.missions.get(row["job_id"])
        state = snapshot.states.get(row["job_id"])
        job_rows.append(
            {
                "job_id": row["job_id"],
                "tier": row["tier"],
                "title": row["title"],
                "status": row["status"],
                "expected_eig_bits": row["expected_eig_bits"],
                "eig_bits_per_hr": row["utility_bits_per_hour"],
                "diagnostic_priority": row["diagnostic_priority"],
                "est_cpu_seconds": row["est_cpu_seconds"],
                "est_reviewer_minutes": row["est_reviewer_minutes"],
                "source": row["source"],
                "code_git_sha": row["code_git_sha"],
                "output_sha256": row["output_sha256"],
                "completed_at": row["completed_at"],
                **job_contract(row["job_id"], row["tier"], mission, state, as_of_commit),
            }
        )
    references = _referenced_by(snapshot.entries)
    records = [
        _record_row(
            entry,
            snapshot.states[entry.record.job_id],
            snapshot.missions[entry.record.job_id].tier,
            references.get(entry.record.record_id, ()),
        )
        for entry in snapshot.entries
    ]
    missions = [
        _mission_card(
            mission,
            snapshot.states[job_id],
            as_of_commit,
            rows_by_id.get(job_id),
            evidence.get(job_id),
        )
        for job_id, mission in sorted(snapshot.missions.items())
    ]
    return {
        "schema": BOARD_SCHEMA,
        "as_of_commit": as_of_commit,
        "as_of_head": as_of_head,
        "generated_at_utc": generated_at_utc,
        "repository": REPOSITORY_URL,
        "missions": missions,
        "jobs": job_rows,
        "ledger": records,
        "counts": {
            "missions": len(snapshot.missions),
            # v0.3.0e: every completed mission, then the two ways a mission is completed.
            "missions_completed": sum(m["status"] == "completed" for m in missions),
            "missions_closed_by_ledger": sum(
                s.closing is not None for s in snapshot.states.values()
            ),
            "missions_completed_by_artifact": sum(
                m["completed_by"] == "pinned_artifact" for m in missions
            ),
            "jobs": len(job_rows),
            "jobs_completed": sum(row["status"] == "completed" for row in job_rows),
            "ledger_records": len(records),
            "ledger_records_active": sum(entry.active for entry in snapshot.entries),
        },
    }


def board_bytes(board: Mapping[str, Any]) -> bytes:
    return (json.dumps(board, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def read_board(path: Path) -> dict[str, Any] | None:
    """A prebuilt board, or ``None`` when the file is absent or is not a board."""
    try:
        doc = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != BOARD_SCHEMA:
        return None
    return doc


def queue_meta(path: Path) -> dict[str, str] | None:
    """``board_meta`` of a queue database written by ``rebuild`` (``None`` otherwise)."""
    if not Path(path).is_file():
        return None
    try:
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            return dict(conn.execute(f"SELECT key, value FROM {META_TABLE}").fetchall())
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return None


def artifact_mission_evidence(graph, rows: Sequence[Mapping[str, Any]]) -> dict[str, dict]:
    """Realized evidence of every queue job completed by a pinned mission artifact.

    Read-only; each resolver re-verifies its artifact on load (v0.3.0e: the Gaia DR4 audit).
    """
    from fermi_desk.queue import runners  # the engine is imported only where it is needed

    out: dict[str, dict] = {}
    for row in rows:
        resolver = runners.ARTIFACT_MISSION_EVIDENCE.get(row["job_id"])
        if resolver is None or row["status"] != "completed":
            continue
        evidence = resolver(graph)
        if evidence is not None:
            out[row["job_id"]] = evidence
    return out


# ===================================================================== rebuild
@dataclass(frozen=True)
class RebuildResult:
    board_path: Path
    queue_path: Path
    as_of_commit: str
    generated_at_utc: str
    board_sha256: str
    n_missions: int
    n_jobs: int
    n_records: int
    completed_by_ledger: tuple[str, ...]
    board: dict[str, Any]


def _replace(temporary: Path, destination: Path) -> None:
    if destination.exists():
        # A previous build may have left the file read-only (0444).
        with contextlib.suppress(OSError):
            os.chmod(destination, stat.S_IWRITE | stat.S_IREAD)
    os.replace(temporary, destination)


def rebuild(
    graph,
    *,
    queue_path: Path | None = None,
    board_path: Path | None = None,
    jobs: Sequence | None = None,
    generated_at_utc: str | None = None,
) -> RebuildResult:
    """Regenerate ``runs/board.json`` and ``runs/queue.sqlite`` from one snapshot.

    ``graph`` is the loaded factor graph of the tree to snapshot. Everything is read and
    verified first (missions, ledger, references, artifact digests); only then are the two
    files built as temporaries beside their destinations and moved into place. A failure
    before the first move changes nothing. The queue database is built from an empty file:
    the built-in jobs, the Tier-1 completions by promoted artifact, then the completions
    the ledger gives. Local claims and runs are not part of ``main`` and are not carried
    over.
    """
    # Imported here: the queue store pulls in the engine, which nothing else in the intake
    # package needs.
    from fermi_desk.inference.engine import git_state
    from fermi_desk.queue.store import JOB_DEFINITIONS, JobStore

    root = Path(graph.root)
    queue_path = Path(queue_path) if queue_path is not None else root / "runs" / QUEUE_NAME
    board_path = Path(board_path) if board_path is not None else root / "runs" / BOARD_NAME
    snapshot = load_snapshot(root)
    closings = {
        job_id: closing_output(root, state.closing)
        for job_id, state in snapshot.states.items()
        if state.closing is not None
    }
    as_of_commit, as_of_head = git_state(root)  # strictly git-backed (ruling v0.2.3-R6)
    stamp = generated_at_utc or _now_utc()

    queue_path.parent.mkdir(parents=True, exist_ok=True)
    board_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_queue = queue_path.with_name(f".{queue_path.name}.{os.getpid()}.tmp")
    tmp_board = board_path.with_name(f".{board_path.name}.{os.getpid()}.tmp")
    for leftover in (tmp_queue, tmp_board):
        leftover.unlink(missing_ok=True)
    try:
        store = JobStore(tmp_queue)
        try:
            store.seed(graph, JOB_DEFINITIONS if jobs is None else jobs)
            done = []
            for job_id, out in sorted(closings.items()):
                row = store.get(job_id)
                if row is None:
                    continue  # a mission with no queue job is on the board only
                store.conn.execute(
                    """UPDATE jobs SET status='completed', code_git_sha=?, rng_seed=?,
                    output_sha256=?, output_path=?, completed_at=? WHERE job_id=?""",
                    (
                        out["code_git_sha"],
                        out["rng_seed"],
                        out["output_sha256"],
                        out["output_path"],
                        out["completed_at"],
                        job_id,
                    ),
                )
                done.append(job_id)
            rows = store.list()
            board = build_board(
                snapshot,
                rows,
                as_of_commit=as_of_commit,
                as_of_head=as_of_head,
                generated_at_utc=stamp,
                artifact_evidence=artifact_mission_evidence(graph, rows),
            )
            raw = board_bytes(board)
            digest = hashlib.sha256(raw).hexdigest()
            store.conn.execute(
                f"CREATE TABLE IF NOT EXISTS {META_TABLE} (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            store.conn.executemany(
                f"INSERT OR REPLACE INTO {META_TABLE} (key, value) VALUES (?, ?)",
                [
                    ("schema", BOARD_SCHEMA),
                    ("as_of_commit", as_of_commit),
                    ("as_of_head", as_of_head),
                    ("generated_at_utc", stamp),
                    ("board_sha256", digest),
                ],
            )
            store.conn.commit()
        finally:
            store.close()
        tmp_board.write_bytes(raw)
        _replace(tmp_queue, queue_path)
        _replace(tmp_board, board_path)
    finally:
        for leftover in (tmp_queue, tmp_board):
            leftover.unlink(missing_ok=True)
    return RebuildResult(
        board_path=board_path,
        queue_path=queue_path,
        as_of_commit=as_of_commit,
        generated_at_utc=stamp,
        board_sha256=digest,
        n_missions=len(snapshot.missions),
        n_jobs=len(rows),
        n_records=len(snapshot.entries),
        completed_by_ledger=tuple(done),
        board=board,
    )
