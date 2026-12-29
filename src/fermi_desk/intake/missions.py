"""Mission registry: the frozen Phase-0 specs and witnessed assignments committed on
``main`` under ``data/missions/`` (ruling v0.3.0-P2; SPEC.md Section 4.6).

Layout, exactly::

    data/missions/<job_id>/spec.json         frozen Phase-0 spec (every mission)
    data/missions/<job_id>/assignment.json   witnessed assignment (Tier-1, once drawn)

A fixed-catalog Methods-Lane audit (``spec.fixed_catalog``) draws no cones: it has a
``spec.json`` only, its assignment status is ``not_applicable``, and an ``assignment.json``
beside it is refused.

Nothing else may sit in a mission directory. The spec's raw bytes are the freeze: its
SHA-256 is the ``spec_sha256`` every Data-Lane record must carry, and for a Tier-1
mission it is the ``freeze_sha256`` bound into the drand seed. A file is therefore never
re-serialised here; it is read, guarded and parsed exactly as committed.

Every file passes the same bounded streaming pre-parser (``json_guard``) and the same
strict models (``Phase0MissionSpec`` / ``WitnessedAssignment``) that the Git gate applies
to the copies inside a submission. A committed assignment is re-verified end to end: the
witness round, the BLS signature of the drand pulse, the seed and the cone draw.

Read-only and offline.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from fermi_desk.errors import FermiDeskError, MissionRegistryError, ProvenanceError
from fermi_desk.intake.json_guard import validate_guarded_model
from fermi_desk.intake.mission_math import grid_job_parameters
from fermi_desk.intake.paths import MAX_FILE_BYTES_EXCLUSIVE
from fermi_desk.intake.schemas import Phase0MissionSpec, WitnessedAssignment
from fermi_desk.intake.witness import verify_witnessed_assignment

MISSIONS_ROOT = "data/missions"
SPEC_NAME = "spec.json"
ASSIGNMENT_NAME = "assignment.json"
ALLOWED_NAMES = (SPEC_NAME, ASSIGNMENT_NAME)
ASSIGNMENT_NOT_APPLICABLE = "not_applicable"
ASSIGNMENT_PENDING = "pending_witness"
ASSIGNMENT_WITNESSED = "witnessed"

_JOB_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]{0,63}")


@dataclass(frozen=True)
class Mission:
    """One registered mission: its frozen spec and, when drawn, its witnessed assignment."""

    job_id: str
    spec: Phase0MissionSpec
    spec_bytes: bytes
    spec_sha256: str
    assignment: WitnessedAssignment | None = None
    assignment_bytes: bytes | None = None
    assignment_sha256: str | None = None
    assigned_cones: tuple[str, ...] = ()

    @property
    def tier(self) -> str:
        return self.spec.tier

    @property
    def lane(self) -> str:
        return self.spec.lane

    @property
    def is_fixed_catalog(self) -> bool:
        """A Tier-1 Methods-Lane audit of a fixed locked catalog (no sky draw)."""
        return (
            self.spec.fixed_catalog is not None or self.spec.cadence_recovery_protocol is not None
        )

    @property
    def assignment_status(self) -> str:
        """``not_applicable`` (Tier-0 and fixed-catalog audits), else ``pending_witness``
        or ``witnessed`` (a Tier-1 mission that draws cones)."""
        if self.spec.tier != "1_archival" or self.is_fixed_catalog:
            return ASSIGNMENT_NOT_APPLICABLE
        return ASSIGNMENT_WITNESSED if self.assignment is not None else ASSIGNMENT_PENDING

    @property
    def spec_path(self) -> str:
        return f"{MISSIONS_ROOT}/{self.job_id}/{SPEC_NAME}"

    @property
    def assignment_path(self) -> str:
        return f"{MISSIONS_ROOT}/{self.job_id}/{ASSIGNMENT_NAME}"

    def queue_parameters(self) -> dict | None:
        """Queue parameters of a compute-grid mission (``None`` for any other mission)."""
        grid = self.spec.compute_grid
        if grid is None:
            return None
        return grid_job_parameters(
            grid.model_dump(mode="json"),
            (self.spec.hypothesis_id, self.spec.competing_hypothesis_id),
        )


def _read_regular(path: Path, what: str) -> bytes:
    """Read one committed registry file, refusing links, non-files and oversize files."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise MissionRegistryError(f"{what}: cannot be read ({exc})") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise MissionRegistryError(f"{what}: must be a regular file")
    if info.st_size >= MAX_FILE_BYTES_EXCLUSIVE:
        raise MissionRegistryError(
            f"{what}: {info.st_size} bytes; a registry file must be < {MAX_FILE_BYTES_EXCLUSIVE}"
        )
    return path.read_bytes()


def parse_mission(job_id: str, spec_bytes: bytes, assignment_bytes: bytes | None = None) -> Mission:
    """Guard, parse and cross-check one mission from its committed bytes.

    Raises ``MissionRegistryError`` on any malformed, mismatched or unverifiable content.
    """
    if type(job_id) is not str or _JOB_ID_RE.fullmatch(job_id) is None:
        raise MissionRegistryError(f"{job_id!r} is not a valid job_id directory name")
    where = f"{MISSIONS_ROOT}/{job_id}"
    try:
        spec = validate_guarded_model(Phase0MissionSpec, spec_bytes)
    except (FermiDeskError, ValidationError) as exc:
        raise MissionRegistryError(
            f"{where}/{SPEC_NAME}: {type(exc).__name__}: {str(exc)[:400]}"
        ) from exc
    if spec.job_id != job_id:
        raise MissionRegistryError(
            f"{where}/{SPEC_NAME}: job_id '{spec.job_id}' does not match its directory"
        )
    spec_sha256 = hashlib.sha256(spec_bytes).hexdigest()
    if assignment_bytes is None:
        return Mission(job_id, spec, spec_bytes, spec_sha256)
    if spec.tier != "1_archival":
        raise MissionRegistryError(
            f"{where}/{ASSIGNMENT_NAME}: a 0_compute mission has no witnessed assignment"
        )
    if spec.fixed_catalog is not None or spec.cadence_recovery_protocol is not None:
        raise MissionRegistryError(
            f"{where}/{ASSIGNMENT_NAME}: a fixed-catalog mission draws no cones and has no "
            "witnessed assignment"
        )
    try:
        assignment = validate_guarded_model(WitnessedAssignment, assignment_bytes)
        draw = verify_witnessed_assignment(assignment, spec, spec_sha256=spec_sha256)
    except (FermiDeskError, ValidationError) as exc:
        raise MissionRegistryError(
            f"{where}/{ASSIGNMENT_NAME}: {type(exc).__name__}: {str(exc)[:400]}"
        ) from exc
    return Mission(
        job_id,
        spec,
        spec_bytes,
        spec_sha256,
        assignment,
        assignment_bytes,
        hashlib.sha256(assignment_bytes).hexdigest(),
        tuple(draw.cone_ids),
    )


def list_mission_ids(root: Path) -> list[str]:
    """Job ids with a mission directory, sorted. Anything else under the root is refused."""
    base = Path(root) / MISSIONS_ROOT
    if not base.exists():
        return []
    if not base.is_dir() or base.is_symlink():
        raise MissionRegistryError(f"{MISSIONS_ROOT} must be a directory")
    ids = []
    for child in sorted(base.iterdir(), key=lambda p: p.name):
        if child.is_symlink() or not child.is_dir():
            raise MissionRegistryError(
                f"{MISSIONS_ROOT}/{child.name}: only <job_id>/ directories are allowed"
            )
        if _JOB_ID_RE.fullmatch(child.name) is None:
            raise MissionRegistryError(
                f"{MISSIONS_ROOT}/{child.name}: not a valid job_id directory name"
            )
        ids.append(child.name)
    return ids


def load_mission(root: Path, job_id: str) -> Mission | None:
    """The mission registered for ``job_id`` under ``root``, or ``None`` if there is none."""
    if type(job_id) is not str or _JOB_ID_RE.fullmatch(job_id) is None:
        return None
    directory = Path(root) / MISSIONS_ROOT / job_id
    if not directory.is_dir():
        return None
    names = sorted(child.name for child in directory.iterdir())
    stray = [name for name in names if name not in ALLOWED_NAMES]
    if stray:
        raise MissionRegistryError(
            f"{MISSIONS_ROOT}/{job_id}: unexpected entr{'y' if len(stray) == 1 else 'ies'} "
            f"{stray}; only {list(ALLOWED_NAMES)} are allowed"
        )
    if SPEC_NAME not in names:
        raise MissionRegistryError(f"{MISSIONS_ROOT}/{job_id}: no {SPEC_NAME}")
    spec_bytes = _read_regular(directory / SPEC_NAME, f"{MISSIONS_ROOT}/{job_id}/{SPEC_NAME}")
    assignment_bytes = (
        _read_regular(directory / ASSIGNMENT_NAME, f"{MISSIONS_ROOT}/{job_id}/{ASSIGNMENT_NAME}")
        if ASSIGNMENT_NAME in names
        else None
    )
    return parse_mission(job_id, spec_bytes, assignment_bytes)


def load_missions(root: Path) -> dict[str, Mission]:
    """Every registered mission, keyed by job id. Raises on the first invalid one."""
    missions: dict[str, Mission] = {}
    for job_id in list_mission_ids(root):
        mission = load_mission(root, job_id)
        assert mission is not None
        missions[job_id] = mission
    return missions


def check_pinned_artifacts(mission: Mission, root: Path) -> int:
    """Every artifact the spec pins by SHA-256 exists under ``root`` with exactly that digest.

    Covers the frozen calibration floors, for an image-centroid protocol the locked
    baseline and the artifact that measured the injection control's PSF width, and for a
    fixed-catalog or cadence-recovery audit every pinned input. Returns the number of pins
    verified; raises ``ProvenanceError`` on a missing or drifted artifact.
    """
    pins = [
        (f"floor {floor.floor_id}", floor.source_artifact_path, floor.source_artifact_sha256)
        for floor in mission.spec.frozen_calibration_floors
        if floor.source_artifact_path is not None
    ]
    protocol = mission.spec.image_centroid_protocol
    if protocol is not None:
        base = protocol.baseline
        pins.append(("baseline", base.source_artifact_path, base.source_artifact_sha256))
        control = protocol.injection_control
        pins.append(
            (
                "injection control PSF",
                control.psf_source_artifact_path,
                control.psf_source_artifact_sha256,
            )
        )
    fixed = mission.spec.fixed_catalog
    if fixed is not None:
        pins += [(f"input {item.input_id}", item.path, item.sha256) for item in fixed.pinned_inputs]
    cadence = mission.spec.cadence_recovery_protocol
    if cadence is not None:
        pins += [
            (f"input {item.input_id}", item.path, item.sha256) for item in cadence.pinned_inputs
        ]
    for label, rel, want in pins:
        path = Path(root).joinpath(*rel.split("/"))
        if not path.is_file():
            raise ProvenanceError(f"{mission.job_id}: {label} pins {rel}, which does not exist")
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if got != want:
            raise ProvenanceError(
                f"{mission.job_id}: {label} pins {rel} at {want[:16]}..., the file is {got[:16]}..."
            )
    return len(pins)
