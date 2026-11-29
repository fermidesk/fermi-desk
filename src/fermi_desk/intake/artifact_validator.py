"""Strict Data-Lane envelope validator: ``fermi-desk validate --artifact-only <dir>``
(docs/V0_3_SPEC.md Section 4.2, stages 5 and 6).

``<dir>`` is an envelope root mirroring the repository's Data-Lane paths::

    <dir>/artifacts/<job_id>/<attempt_id>/manifest.json       role of every other file
    <dir>/artifacts/<job_id>/<attempt_id>/<name>.json         typed documents (see roles)
    <dir>/ledger/<record_id>.json                             the append-only ledger record

The validator is offline and read-only. Stages run in order and stop at the first failed
stage (later stages are reported ``skipped``); the verdict is ``pass`` only if every stage
passed and every file was consumed by a typed validator:

1. ``structure``   path, file-type and size rules, before a single byte is parsed
2. ``json_guard``  bounded streaming pre-parser over the raw bytes of every file
3. ``ledger``      the ledger record parses and matches its path
4. ``inventory``   the ledger inventory covers exactly the artifact files, byte for byte
5. ``manifest``    the manifest covers exactly the other artifact files, byte for byte
6. ``documents``   every file parses against the strict model for its declared role
7. ``bindings``    ids, lane, tier and the spec / assignment digests agree
8. ``witness``     (Tier-1) drand pulse, witness round, seed and cone draw are reproduced
9. ``archival``    (Tier-1) receipts cover the drawn cones and are internally consistent
10. ``controls``   the ledger's claims stay within a contributor's authority (ruling
                   v0.3.0-P6) and the qualified-null flag equals the mechanical verdict
11. ``consumption`` no file is left unconsumed

Contributor authority (ruling v0.3.0-P6). Everything this validator sees is a *contributor*
submission, so the ledger record in it may claim only what a contributor can know:

- ``evidence_status`` is exactly ``offline_replayed`` (Tier-0) or exactly
  ``archive_audited(0/K)`` with ``K`` the number of drawn cones (Tier-1). Audit and
  confirmation credit is granted later by a verifier's record, never self-declared;
- a Tier-1 record has ``closes_job=false``: an unaudited archival run closes nothing;
- ``supersession`` is ``active``: an append-only record cannot arrive already superseded.

``LedgerRecord`` itself still admits every Section 5.3 value, for verifier records and
materialized boards, which do not pass through this validator.

The core (``validate_envelope``) works on an abstract inventory plus a blob reader.
``validate_artifact_dir`` is the directory adapter; ``intake.git_gate`` (v0.3.0b) feeds the
same core from OID-verified Git blobs, and ``intake.importer`` re-runs it before an import.

The envelope carries its own copies of the mission spec and (Tier-1) witnessed assignment.
This validator proves they are internally consistent; only the Git gate proves they are the
blobs committed on ``main`` (ruling v0.3.0-P2).
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from fermi_desk import __version__
from fermi_desk.errors import ArtifactStructureError, FermiDeskError, JsonGuardError
from fermi_desk.intake.json_guard import (
    DEFAULT_CHUNK_BYTES,
    P0_JSON_GUARD_POLICY,
    stream_validate_json_bytes,
)
from fermi_desk.intake.paths import (
    ARTIFACTS_ROOT,
    LEDGER_ROOT,
    MANIFEST_NAME,
    MAX_AGGREGATE_BYTES,
    MAX_DIR_LEVELS,
    MAX_DIRECTORIES,
    MAX_FILE_BYTES_EXCLUSIVE,
    MAX_FILES,
    check_relative_path,
    directory_levels,
)
from fermi_desk.intake.reconcile import check_submission, evaluate_controls
from fermi_desk.intake.schemas import (
    ACTIVE_SUPERSESSION,
    PROTOCOL_VERSION,
    QUALIFIED_OUTCOMES,
    ArchivalSubmission,
    ArtifactManifest,
    ComputeReceipt,
    LedgerRecord,
    Phase0MissionSpec,
    WitnessedAssignment,
)
from fermi_desk.intake.witness import verify_witnessed_assignment

VERDICT_SCHEMA = "fermi-desk/v0.3/p0/artifact-verdict"
STAGES = (
    "structure",
    "json_guard",
    "ledger",
    "inventory",
    "manifest",
    "documents",
    "bindings",
    "witness",
    "archival",
    "controls",
    "consumption",
)
ROLE_MODELS = {
    "mission_spec": Phase0MissionSpec,
    "witnessed_assignment": WitnessedAssignment,
    "archival_submission": ArchivalSubmission,
    "compute_receipt": ComputeReceipt,
}
REQUIRED_ROLES = {
    "1_archival": ("mission_spec", "witnessed_assignment", "archival_submission"),
    "0_compute": ("mission_spec", "compute_receipt"),
}
# check_submission codes that describe an incomplete archive transfer. They are honest
# failures: admissible in a record that does not claim a qualified outcome. Every other
# code is an internal inconsistency and always fails the envelope.
TRANSPORT_CODES = frozenset(
    {
        "submitted_missing_cone",
        "submitted_missing_query_status",
        "submitted_overflow",
        "submitted_query_error",
        "submitted_votable_incomplete",
        "submitted_row_count_mismatch",
        "submitted_maxrec_too_small",
    }
)
_SCAN_ENTRY_CAP = MAX_FILES + MAX_DIRECTORIES + 16
_REPARSE_LINK_TAGS = (0xA000000C, 0xA0000003)  # Windows symlink, mount point (junction)


@dataclass(frozen=True)
class EnvelopeEntry:
    """One inventory entry: a POSIX-style relative path, its kind and (for files) its size."""

    path: str
    kind: str  # "file" | "dir" | "symlink" | "other"
    size: int = 0


@dataclass(frozen=True)
class VerdictError:
    stage: str
    code: str
    path: str | None
    detail: str


@dataclass(frozen=True)
class StageResult:
    stage: str
    status: str  # "pass" | "fail" | "skipped"
    detail: str


@dataclass(frozen=True)
class FileVerdict:
    path: str
    bytes: int
    sha256: str | None
    role: str | None
    consumed_by: str | None


@dataclass(frozen=True)
class ArtifactVerdict:
    ok: bool
    root: str
    stages: tuple[StageResult, ...]
    files: tuple[FileVerdict, ...]
    errors: tuple[VerdictError, ...]
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        consumed = sum(f.consumed_by is not None for f in self.files)
        return {
            "schema": VERDICT_SCHEMA,
            "verdict": "pass" if self.ok else "fail",
            "validator_version": __version__,
            "protocol_version": PROTOCOL_VERSION,
            "json_guard_policy_sha256": P0_JSON_GUARD_POLICY.policy_sha256,
            "root": self.root,
            "n_files": len(self.files),
            "n_consumed": consumed,
            "total_bytes": sum(f.bytes for f in self.files),
            **self.summary,
            "stages": [
                {"stage": s.stage, "status": s.status, "detail": s.detail} for s in self.stages
            ],
            "sha256_inventory": [
                {
                    "path": f.path,
                    "bytes": f.bytes,
                    "sha256": f.sha256,
                    "role": f.role,
                    "consumed_by": f.consumed_by,
                }
                for f in self.files
            ],
            "errors": [
                {"stage": e.stage, "code": e.code, "path": e.path, "detail": e.detail}
                for e in self.errors
            ],
        }


# ------------------------------------------------------------- structural gate (pure)
def check_envelope_structure(entries: Sequence[EnvelopeEntry]) -> list[VerdictError]:
    """Path, type and size rules over an inventory. Reads no file content."""
    errors: list[VerdictError] = []

    def bad(code: str, path: str | None, detail: str) -> None:
        errors.append(VerdictError("structure", code, path, detail))

    folded: dict[str, str] = {}
    files: list[EnvelopeEntry] = []
    n_dirs = 0
    for entry in sorted(entries, key=lambda e: str(e.path)):
        try:
            components = check_relative_path(entry.path)
        except ArtifactStructureError as exc:
            bad(exc.code, ascii(entry.path), exc.detail)
            continue
        for depth in range(1, len(components) + 1):
            prefix = "/".join(components[:depth])
            other = folded.setdefault(prefix.lower(), prefix)
            if other != prefix:
                bad("case_fold_collision", entry.path, f"{prefix!r} collides with {other!r}")
        if entry.kind == "symlink":
            bad("symlink", entry.path, "symbolic links and junctions are not allowed")
        elif entry.kind == "dir":
            n_dirs += 1
            if len(components) > MAX_DIR_LEVELS:
                bad("too_deep", entry.path, f"more than {MAX_DIR_LEVELS} directory levels")
        elif entry.kind == "file":
            files.append(entry)
            if directory_levels(components) > MAX_DIR_LEVELS:
                bad("too_deep", entry.path, f"more than {MAX_DIR_LEVELS} directory levels")
            if not entry.path.endswith(".json"):
                bad("non_json_extension", entry.path, "only .json files are allowed")
            if type(entry.size) is not int or entry.size < 0:
                bad("invalid_size", entry.path, "file size must be a non-negative int")
            elif entry.size >= MAX_FILE_BYTES_EXCLUSIVE:
                bad(
                    "file_too_large",
                    entry.path,
                    f"{entry.size} bytes; every file must be < {MAX_FILE_BYTES_EXCLUSIVE}",
                )
        else:
            bad("non_regular_file", entry.path, "only regular files and directories are allowed")
    if n_dirs > MAX_DIRECTORIES:
        bad("too_many_directories", None, f"{n_dirs} directories; at most {MAX_DIRECTORIES}")
    if len(files) > MAX_FILES:
        bad("too_many_files", None, f"{len(files)} files; at most {MAX_FILES}")
    total = sum(f.size for f in files if type(f.size) is int and f.size >= 0)
    if total > MAX_AGGREGATE_BYTES:
        bad("aggregate_too_large", None, f"{total} bytes; at most {MAX_AGGREGATE_BYTES}")
    if not files:
        bad("empty_envelope", None, "the envelope contains no files")
    if errors:
        return errors

    ledger_files = []
    attempts = set()
    for entry in files:
        parts = entry.path.split("/")
        if parts[0] == LEDGER_ROOT and len(parts) == 2:
            ledger_files.append(entry.path)
        elif parts[0] == ARTIFACTS_ROOT and len(parts) >= 4:
            attempts.add((parts[1], parts[2]))
        else:
            bad(
                "path_outside_template",
                entry.path,
                "expected artifacts/<job_id>/<attempt_id>/... or ledger/<record_id>.json",
            )
    if len(ledger_files) != 1:
        bad("ledger_record_count", None, f"{len(ledger_files)} ledger records; exactly 1 required")
    if len(attempts) != 1:
        bad(
            "attempt_count",
            None,
            f"{len(attempts)} artifacts/<job_id>/<attempt_id> trees; exactly 1 required",
        )
    return errors


# ------------------------------------------------------------------ directory adapter
def _link_kind(st: os.stat_result) -> str | None:
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    attributes = getattr(st, "st_file_attributes", 0)
    if attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        return "symlink" if getattr(st, "st_reparse_tag", 0) in _REPARSE_LINK_TAGS else "other"
    return None


def scan_directory(root: Path) -> list[EnvelopeEntry]:
    """List an envelope directory without following links and without reading content."""
    try:
        root_stat = os.lstat(root)
    except OSError as exc:
        raise ArtifactStructureError("root_not_found", str(exc)) from exc
    if _link_kind(root_stat) is not None:
        raise ArtifactStructureError("symlink", "the envelope root is a link")
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ArtifactStructureError("root_not_directory", "the envelope root is not a directory")
    entries: list[EnvelopeEntry] = []
    pending: list[tuple[Path, str, int]] = [(Path(root), "", 0)]
    while pending:
        directory, prefix, level = pending.pop()
        try:
            with os.scandir(directory) as scan:
                children = sorted(scan, key=lambda e: e.name)
        except OSError as exc:
            raise ArtifactStructureError("unreadable_directory", str(exc)) from exc
        for child in children:
            rel = f"{prefix}/{child.name}" if prefix else child.name
            try:
                st = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise ArtifactStructureError("unreadable_entry", f"{rel!a}: {exc}") from exc
            link = _link_kind(st)
            if link is not None:
                entries.append(EnvelopeEntry(rel, link))
            elif stat.S_ISDIR(st.st_mode):
                entries.append(EnvelopeEntry(rel, "dir"))
                if level + 1 <= MAX_DIR_LEVELS:  # deeper trees are rejected, not walked
                    pending.append((directory / child.name, rel, level + 1))
            elif stat.S_ISREG(st.st_mode):
                entries.append(EnvelopeEntry(rel, "file", st.st_size))
            else:
                entries.append(EnvelopeEntry(rel, "other"))
            if len(entries) > _SCAN_ENTRY_CAP:
                raise ArtifactStructureError(
                    "too_many_entries", f"more than {_SCAN_ENTRY_CAP} directory entries"
                )
    return entries


def _read_regular_file(root: Path, rel: str) -> bytes:
    """Read one admitted file read-only, in fixed chunks, refusing links and oversize files."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(root.joinpath(*rel.split("/")), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ArtifactStructureError("non_regular_file", rel)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, DEFAULT_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total >= MAX_FILE_BYTES_EXCLUSIVE:
                raise ArtifactStructureError("file_too_large", rel)
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


# ----------------------------------------------------------------------- validation
@dataclass
class _File:
    path: str
    size: int
    raw: bytes | None = None
    sha256: str | None = None
    role: str | None = None
    consumed_by: str | None = None
    hash_declared: bool = False


@dataclass
class _Run:
    root: str
    files: dict[str, _File] = field(default_factory=dict)
    errors: list[VerdictError] = field(default_factory=list)
    stages: dict[str, tuple[str, str]] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
    stage: str = STAGES[0]

    def bad(self, code: str, path: str | None, detail: str) -> None:
        self.errors.append(VerdictError(self.stage, code, path, detail))

    def bad_exception(self, path: str | None, exc: Exception) -> None:
        if isinstance(exc, ValidationError):
            for item in exc.errors(include_url=False, include_context=False, include_input=False):
                location = ".".join(str(part) for part in item["loc"]) or "<document>"
                self.bad(f"schema_{item['type']}", path, f"{location}: {item['msg']}")
        elif isinstance(exc, JsonGuardError | ArtifactStructureError):
            self.bad(exc.code, path, str(exc))
        else:
            self.bad(type(exc).__name__, path, str(exc))

    def verdict(self) -> ArtifactVerdict:
        stages = []
        failed = False
        for name in STAGES:
            status, detail = self.stages.get(name, ("skipped", "not run: an earlier stage failed"))
            failed = failed or status != "pass"
            stages.append(StageResult(name, status, detail))
        files = tuple(
            FileVerdict(f.path, f.size, f.sha256, f.role, f.consumed_by)
            for f in sorted(self.files.values(), key=lambda f: f.path)
        )
        ok = not failed and not self.errors and all(f.consumed_by is not None for f in files)
        return ArtifactVerdict(
            ok=ok,
            root=self.root,
            stages=tuple(stages),
            files=files,
            errors=tuple(self.errors),
            summary=dict(self.summary),
        )


_CAUGHT = (FermiDeskError, ValidationError, OSError)


def _parse(run: _Run, model: type, entry: _File):
    """Parse an already-guarded blob against a strict model, or record why it failed."""
    try:
        document = model.model_validate_json(entry.raw)
    except _CAUGHT as exc:
        run.bad_exception(entry.path, exc)
        return None
    entry.consumed_by = model.__name__
    return document


def _stage_json_guard(run: _Run, read_blob: Callable[[str], bytes]) -> None:
    for entry in run.files.values():
        try:
            try:
                raw = read_blob(entry.path)
            except _CAUGHT:
                raise
            except Exception as exc:  # any reader failure is a refused blob, never a crash
                raise ArtifactStructureError("unreadable_blob", repr(exc)) from exc
            if type(raw) is not bytes:
                raise ArtifactStructureError("unreadable_blob", "blob reader returned non-bytes")
            if len(raw) != entry.size:
                raise ArtifactStructureError(
                    "size_changed", f"inventory says {entry.size} bytes, read {len(raw)}"
                )
            report = stream_validate_json_bytes(raw, P0_JSON_GUARD_POLICY)
        except _CAUGHT as exc:
            run.bad_exception(entry.path, exc)
            continue
        entry.raw = raw
        entry.sha256 = hashlib.sha256(raw).hexdigest()
        if entry.sha256 != report.sha256:  # the guard hashed exactly the bytes kept here
            run.bad("guard_hash_mismatch", entry.path, "guard digest differs from blob digest")


def _check_declared(run: _Run, declared, on_disk: dict[str, _File], what: str) -> None:
    """Declared ``{path, sha256, bytes}`` rows must match ``on_disk`` exactly, both ways."""
    listed = {row.path: row for row in declared}
    for path in sorted(set(on_disk) - set(listed)):
        run.bad("undeclared_file", path, f"present in the envelope but absent from {what}")
    for path in sorted(set(listed) - set(on_disk)):
        run.bad("missing_file", path, f"listed in {what} but absent from the envelope")
    for path in sorted(set(listed) & set(on_disk)):
        row, entry = listed[path], on_disk[path]
        if row.bytes != entry.size:
            run.bad("size_mismatch", path, f"{what} says {row.bytes} bytes, file has {entry.size}")
        if row.sha256 != entry.sha256:
            run.bad("sha256_mismatch", path, f"{what} SHA-256 does not match the raw bytes")
        elif row.bytes == entry.size:
            entry.hash_declared = True


def contributor_evidence_ceiling(tier: str, n_assigned_cones: int | None) -> str:
    """The one ``evidence_status`` a contributor submission may declare (ruling v0.3.0-P6)."""
    if tier == "1_archival":
        return f"archive_audited(0/{n_assigned_cones})"
    return "offline_replayed"


def _check_contributor_authority(
    run: _Run, ledger: LedgerRecord, tier: str, n_assigned_cones: int | None, ledger_path: str
) -> None:
    """Ruling v0.3.0-P6: what a contributor's own ledger record may claim, and no more."""
    ceiling = contributor_evidence_ceiling(tier, n_assigned_cones)
    if ledger.evidence_status != ceiling:
        run.bad(
            "forged_evidence_status",
            ledger_path,
            f"a contributor {tier} submission must declare evidence_status '{ceiling}', not "
            f"'{ledger.evidence_status}': audit and confirmation credit is recorded by a "
            "verifier, never self-declared",
        )
    if tier == "1_archival" and ledger.closes_job:
        run.bad(
            "tier1_premature_close",
            ledger_path,
            "closes_job=true on an unaudited 1_archival submission: only a verifier-audited "
            "record may close a Tier-1 job",
        )
    if ledger.supersession != ACTIVE_SUPERSESSION:
        run.bad(
            "non_active_supersession",
            ledger_path,
            f"a newly submitted record must have supersession '{ACTIVE_SUPERSESSION}', not "
            f"'{ledger.supersession}': an append-only record cannot arrive already superseded "
            "or corrected",
        )


def validate_envelope(
    entries: Sequence[EnvelopeEntry], read_blob: Callable[[str], bytes], *, root: str = "<memory>"
) -> ArtifactVerdict:
    """Validate an envelope given its inventory and a reader for admitted file paths.

    Never raises on bad content: every failure is recorded in the returned verdict.
    """
    run = _Run(root=root)
    for entry in entries:
        if entry.kind == "file" and type(entry.path) is str:
            run.files[entry.path] = _File(entry.path, entry.size if type(entry.size) is int else 0)

    def finish(detail: str) -> bool:
        """Close the current stage; return True when it passed."""
        n_errors = sum(e.stage == run.stage for e in run.errors)
        run.stages[run.stage] = ("fail", f"{n_errors} error(s)") if n_errors else ("pass", detail)
        return n_errors == 0

    # 1. structure ---------------------------------------------------------------
    run.stage = "structure"
    run.errors.extend(check_envelope_structure(entries))
    if not finish(f"{len(run.files)} file(s) within the Data-Lane path and size rules"):
        return run.verdict()

    # 2. json_guard --------------------------------------------------------------
    run.stage = "json_guard"
    _stage_json_guard(run, read_blob)
    if not finish(f"{len(run.files)} file(s) passed the streaming pre-parser"):
        return run.verdict()

    # 3. ledger ------------------------------------------------------------------
    run.stage = "ledger"
    ledger_path = next(p for p in run.files if p.startswith(f"{LEDGER_ROOT}/"))
    artifact_files = {p: f for p, f in run.files.items() if p.startswith(f"{ARTIFACTS_ROOT}/")}
    _, job_id, attempt_id = next(iter(artifact_files)).split("/")[:3]
    attempt_root = f"{ARTIFACTS_ROOT}/{job_id}/{attempt_id}"
    ledger: LedgerRecord | None = _parse(run, LedgerRecord, run.files[ledger_path])
    if ledger is not None:
        if f"{LEDGER_ROOT}/{ledger.record_id}.json" != ledger_path:
            run.bad("record_id_mismatch", ledger_path, "record_id does not match the file name")
        if (ledger.job_id, ledger.attempt_id) != (job_id, attempt_id):
            run.bad(
                "attempt_path_mismatch",
                ledger_path,
                f"record is for {ledger.job_id}/{ledger.attempt_id}, files are under {attempt_root}",
            )
        run.summary.update(
            record_id=ledger.record_id,
            job_id=ledger.job_id,
            attempt_id=ledger.attempt_id,
            execution_status=ledger.execution_status,
            scientific_outcome=ledger.scientific_outcome,
            evidence_status=ledger.evidence_status,
            supersession=ledger.supersession,
            closes_job=ledger.closes_job,
        )
    if not finish(f"{ledger_path} is a valid ledger record") or ledger is None:
        return run.verdict()

    # 4. inventory ---------------------------------------------------------------
    run.stage = "inventory"
    _check_declared(run, ledger.artifact_inventory, artifact_files, "the ledger inventory")
    if not finish(f"ledger inventory matches {len(artifact_files)} artifact file(s) byte for byte"):
        return run.verdict()

    # 5. manifest ----------------------------------------------------------------
    run.stage = "manifest"
    manifest_path = f"{attempt_root}/{MANIFEST_NAME}"
    manifest: ArtifactManifest | None = None
    if manifest_path not in artifact_files:
        run.bad("missing_manifest", manifest_path, "the envelope has no manifest.json")
    else:
        manifest = _parse(run, ArtifactManifest, artifact_files[manifest_path])
    if manifest is not None:
        others = {p: f for p, f in artifact_files.items() if p != manifest_path}
        _check_declared(run, manifest.files, others, "the manifest")
        for row in manifest.files:
            if row.path in others:
                others[row.path].role = row.role
        if (manifest.job_id, manifest.attempt_id) != (job_id, attempt_id):
            run.bad("attempt_path_mismatch", manifest_path, "manifest job_id / attempt_id")
        if manifest.record_id != ledger.record_id:
            run.bad("record_id_mismatch", manifest_path, "manifest names another ledger record")
        roles = [row.role for row in manifest.files]
        required = REQUIRED_ROLES[manifest.tier]
        for role in ROLE_MODELS:
            want = 1 if role in required else 0
            if roles.count(role) != want:
                run.bad(
                    "role_count",
                    manifest_path,
                    f"tier {manifest.tier} needs exactly {want} '{role}' file(s), "
                    f"found {roles.count(role)}",
                )
        run.summary["tier"] = manifest.tier
    if not finish("manifest covers every other artifact file byte for byte") or manifest is None:
        return run.verdict()

    # 6. documents ---------------------------------------------------------------
    run.stage = "documents"
    documents: dict[str, Any] = {}
    paths: dict[str, str] = {}
    for row in manifest.files:
        document = _parse(run, ROLE_MODELS[row.role], artifact_files[row.path])
        if document is not None:
            documents[row.role] = document
            paths[row.role] = row.path
    if not finish(f"{len(manifest.files)} role document(s) parsed against strict models"):
        return run.verdict()
    spec: Phase0MissionSpec = documents["mission_spec"]
    spec_sha256 = artifact_files[paths["mission_spec"]].sha256

    # 7. bindings ----------------------------------------------------------------
    run.stage = "bindings"
    if spec.job_id != job_id:
        run.bad("job_id_mismatch", paths["mission_spec"], "the spec is for another job")
    if spec.lane != "data" or ledger.lane != "data":
        run.bad("lane_mismatch", ledger_path, "--artifact-only accepts Data-Lane envelopes only")
    if spec.tier != manifest.tier:
        run.bad("tier_mismatch", manifest_path, "manifest tier differs from the spec tier")
    if ledger.spec_sha256 != spec_sha256:
        run.bad("spec_sha256_mismatch", ledger_path, "spec_sha256 is not the spec file's digest")
    payload_role = "archival_submission" if manifest.tier == "1_archival" else "compute_receipt"
    payload = documents[payload_role]
    if (payload.job_id, payload.attempt_id) != (job_id, attempt_id):
        run.bad("attempt_path_mismatch", paths[payload_role], "payload job_id / attempt_id")
    # The digests of the bytes actually read, for the Git gate's base-branch binding. The
    # assignment_id is the draw's identity and is deliberately not compared with attempt_id.
    run.summary.update(spec_sha256=spec_sha256, assignment_sha256=None, assignment_id=None)
    if manifest.tier == "1_archival":
        assignment_sha256 = artifact_files[paths["witnessed_assignment"]].sha256
        run.summary.update(
            assignment_sha256=assignment_sha256,
            assignment_id=documents["witnessed_assignment"].assignment_id,
        )
        if ledger.assignment_sha256 != assignment_sha256:
            run.bad(
                "assignment_sha256_mismatch",
                ledger_path,
                "assignment_sha256 is not the witnessed assignment file's digest",
            )
    else:
        if ledger.assignment_sha256 is not None:
            run.bad("assignment_sha256_mismatch", ledger_path, "a 0_compute record has none")
        if payload.code_git_sha != ledger.code_git_sha:
            run.bad("code_git_sha_mismatch", paths[payload_role], "receipt and ledger disagree")
    if not finish("ids, lane, tier and document digests agree"):
        return run.verdict()

    # 8-9. witness, archival (Tier-1 only) ---------------------------------------
    archival_findings: tuple = ()
    n_assigned_cones: int | None = None
    if manifest.tier == "1_archival":
        run.stage = "witness"
        assignment: WitnessedAssignment = documents["witnessed_assignment"]
        try:
            draw = verify_witnessed_assignment(assignment, spec, spec_sha256=spec_sha256)
        except _CAUGHT as exc:
            run.bad_exception(paths["witnessed_assignment"], exc)
            finish("")
            return run.verdict()
        n_assigned_cones = len(draw.cone_ids)  # K of archive_audited(0/K): the verified draw
        finish(
            f"quicknet round {assignment.drand_round} verified; "
            f"{len(draw.cone_ids)} cone(s) reproduced from pool {draw.pool_sha256[:12]}"
        )

        run.stage = "archival"
        archival_findings = check_submission(payload, assigned_cones=draw.cone_ids, spec=spec)
        for finding in archival_findings:
            if finding.code not in TRANSPORT_CODES:
                run.bad(finding.code, paths[payload_role], f"{finding.cone_id}: {finding.detail}")
        transport = [f for f in archival_findings if f.code in TRANSPORT_CODES]
        if not finish(
            "receipts are internally consistent"
            + (f"; {len(transport)} incomplete-transfer finding(s) recorded" if transport else "")
        ):
            return run.verdict()
    else:
        run.stages["witness"] = ("pass", "not applicable: 0_compute has no sky assignment")
        run.stages["archival"] = ("pass", "not applicable: 0_compute queries no archive")

    # 10. controls ---------------------------------------------------------------
    run.stage = "controls"
    _check_contributor_authority(run, ledger, manifest.tier, n_assigned_cones, ledger_path)
    controls = evaluate_controls(
        payload.control_summary,
        rules=spec.recovery_control_rules,
        criteria=spec.qualified_null_criteria,
    )
    mechanical_pass = controls.passed and not archival_findings
    reasons = [f.code for f in controls.findings] + [f.code for f in archival_findings]
    if ledger.qualified_null_controls_passed != mechanical_pass:
        run.bad(
            "controls_flag_mismatch",
            ledger_path,
            f"qualified_null_controls_passed={ledger.qualified_null_controls_passed} but the "
            f"mechanical verdict is {mechanical_pass}"
            + (f" ({', '.join(sorted(set(reasons)))})" if reasons else ""),
        )
    if ledger.scientific_outcome in QUALIFIED_OUTCOMES and not mechanical_pass:
        run.bad(
            "unqualified_outcome",
            ledger_path,
            f"scientific_outcome '{ledger.scientific_outcome}' needs passing controls and a "
            "complete archive transfer",
        )
    run.summary.update(
        control_classification=controls.classification
        if not archival_findings
        else "technical_failure",
        qualified_null_controls_passed=mechanical_pass,
    )
    if not finish(
        f"mechanical control verdict {'passed' if mechanical_pass else 'did not pass'}; "
        f"execution_status '{ledger.execution_status}', scientific_outcome "
        f"'{ledger.scientific_outcome}', closes_job={ledger.closes_job}"
    ):
        return run.verdict()

    # 11. consumption ------------------------------------------------------------
    run.stage = "consumption"
    for entry in run.files.values():
        if entry.consumed_by is None:
            run.bad("unconsumed_blob", entry.path, "no typed validator consumed this file")
        elif entry.path != ledger_path and not entry.hash_declared:
            run.bad("unbound_blob", entry.path, "no verified SHA-256 declaration covers this file")
    finish(f"{len(run.files)}/{len(run.files)} file(s) consumed by a typed validator")
    return run.verdict()


def validate_artifact_dir(path: Path | str) -> ArtifactVerdict:
    """Validate an envelope directory. Offline, read-only, and never raises on bad content."""
    root = Path(path)
    try:
        entries = scan_directory(root)
    except ArtifactStructureError as exc:
        run = _Run(root=str(path))
        run.stage = "structure"
        run.bad(exc.code, None, exc.detail)
        run.stages["structure"] = ("fail", "1 error(s)")
        return run.verdict()
    return validate_envelope(entries, lambda rel: _read_regular_file(root, rel), root=str(path))
