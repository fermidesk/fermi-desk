"""Strict typed contracts for v0.3 Phase-0 registration, witnessed assignments, ledger
records and Data-Lane envelope documents (docs/V0_3_SPEC.md Sections 2.2, 5 and 6).

Every model forbids unknown fields and validates in strict mode: a JSON number is never
coerced into a string, a string never into a number, and ``true`` never into ``1``.

64-bit astronomy ID law: every ``source_id`` is a canonical decimal ASCII *string*
(``GaiaSourceId``). JSON integers and floats are rejected, so an id never passes through
an IEEE-754 double.

Format failures raise pydantic's ``ValidationError``; broken scientific invariants raise
the typed ``IntakeSchemaError`` / ``ClosingRuleError`` directly.
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from fermi_desk.errors import (
    ClosingRuleError,
    IntakeSchemaError,
    ProvenanceError,
    WitnessVerificationError,
)
from fermi_desk.intake.drand import (
    G1_COMPRESSED_BYTES,
    MAX_ROUND_EXCLUSIVE,
    RANDOMNESS_BYTES,
    parse_utc_timestamp_ns,
)
from fermi_desk.intake.paths import MAX_FILE_BYTES_EXCLUSIVE, check_relative_path
from fermi_desk.intake.sampler import MAX_POOL_CONES, ConeCandidate, canonical_pool
from fermi_desk.schemas import parse_unit

PROTOCOL_VERSION = "fermi-desk/v0.3/p0"
PILOT_MAX_CONES = 8  # V0_3_SPEC 5.2: bounded so the verifier re-executes 100% of cones
ADQL_PLACEHOLDERS = ("{ra_deg}", "{dec_deg}", "{radius_deg}")
JS_SAFE_INTEGER_MAX = 2**53 - 1
CLOSING_OUTCOME = "qualified_null"
QUALIFIED_OUTCOMES = ("qualified_null", "qualified_failed_screen")

ProtocolVersion = Literal["fermi-desk/v0.3/p0"]
Lane = Literal["data", "methods"]
Tier = Literal["0_compute", "1_archival"]
Outcome = Literal[
    "qualified_null",
    "qualified_failed_screen",
    "underpowered",
    "inconclusive",
    "technical_failure",
    "audit_pending",
]
FloorDataTier = Literal[
    "published_catalog", "reproduced_archive", "illustrative_calibration", "synthetic_proxy"
]
MEASURED_TIERS = ("published_catalog", "reproduced_archive")
FileRole = Literal["mission_spec", "witnessed_assignment", "archival_submission", "compute_receipt"]

# All patterns use explicit ASCII classes: "\d" would also match non-ASCII decimal digits.
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
JobId = Slug
ConeId = Slug
AttemptId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
RecordId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,95}$")]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitSha = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=256)]
OperatorLogin = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")]
QualifiedTable = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")]
Epoch = Annotated[str, StringConstraints(pattern=r"^J[0-9]{4}\.[0-9]{1,3}$")]
DecimalString = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,4}(?:\.[0-9]{1,12})?$")]


def _canonical_u64_decimal(value: str) -> str:
    if (len(value) > 1 and value[0] == "0") or int(value) >= 2**64:
        raise ValueError("source id must be a canonical decimal string below 2**64")
    return value


GaiaSourceId = Annotated[
    str, StringConstraints(pattern=r"^[0-9]{1,20}$"), AfterValidator(_canonical_u64_decimal)
]


def _utc_timestamp(value: str) -> str:
    try:
        parse_utc_timestamp_ns(value)
    except WitnessVerificationError as exc:
        raise ValueError(str(exc)) from exc
    return value


UtcTimestamp = Annotated[str, AfterValidator(_utc_timestamp)]


def _envelope_path(value: str) -> str:
    check_relative_path(value)  # ArtifactStructureError propagates with its code
    return value


EnvelopePath = Annotated[str, AfterValidator(_envelope_path)]


def _lower_hex(n_bytes: int):
    return Annotated[str, StringConstraints(pattern=rf"^[0-9a-f]{{{2 * n_bytes}}}$")]


DrandSignatureHex = _lower_hex(G1_COMPRESSED_BYTES)
DrandRandomnessHex = _lower_hex(RANDOMNESS_BYTES)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _unique(values: list[str], what: str) -> None:
    if len(set(values)) != len(values):
        duplicate = sorted({v for v in values if values.count(v) > 1})[0]
        raise IntakeSchemaError(f"duplicate {what} {duplicate!r}")


# ---------------------------------------------------------------- Phase-0 mission spec
class ConeSpec(_Strict):
    """One candidate sky cone. Angles are canonical decimal strings in degrees."""

    cone_id: ConeId
    ra_deg: DecimalString
    dec_deg: DecimalString
    radius_deg: DecimalString

    def candidate(self) -> ConeCandidate:
        return ConeCandidate(self.cone_id, self.ra_deg, self.dec_deg, self.radius_deg)


class SkyMask(_Strict):
    """The eligible sky: a prose statement of the mask plus the exact candidate pool."""

    description: Text
    candidate_cones: list[ConeSpec] = Field(min_length=1, max_length=MAX_POOL_CONES)

    @model_validator(mode="after")
    def _pool_is_canonical(self) -> SkyMask:
        try:
            canonical_pool([cone.candidate() for cone in self.candidate_cones])
        except WitnessVerificationError as exc:
            raise IntakeSchemaError(f"sky_mask.candidate_cones: {exc}") from exc
        return self

    def pool(self) -> tuple[ConeCandidate, ...]:
        return canonical_pool([cone.candidate() for cone in self.candidate_cones])


class Cut(_Strict):
    cut_id: Slug
    expression: Text


class FrozenCalibrationFloor(_Strict):
    """A calibration floor frozen before assignment: value, unit, data tier and source.

    AGENTS.md law 1: the floor declares its ``data_tier``. A floor claiming a measured
    tier (``published_catalog`` / ``reproduced_archive``) must name the artifact it comes
    from and that artifact's SHA-256.
    """

    floor_id: Slug
    value: float
    unit: ShortText
    data_tier: FloorDataTier
    source_artifact_path: EnvelopePath | None
    source_artifact_sha256: Sha256Hex | None

    @model_validator(mode="after")
    def _checks(self) -> FrozenCalibrationFloor:
        if not math.isfinite(self.value):
            raise IntakeSchemaError(f"floor {self.floor_id}: value must be finite")
        parse_unit(self.unit)  # UnitValidationError propagates
        if (self.source_artifact_path is None) != (self.source_artifact_sha256 is None):
            raise IntakeSchemaError(
                f"floor {self.floor_id}: source path and source SHA-256 are given together"
            )
        if self.data_tier in MEASURED_TIERS and self.source_artifact_sha256 is None:
            raise ProvenanceError(
                f"floor {self.floor_id}: data_tier '{self.data_tier}' requires the source "
                "artifact path and its SHA-256"
            )
        return self


class RecoveryControlRules(_Strict):
    """How injected / known controls qualify a run as sensitive."""

    description: Text
    min_controls_injected: int = Field(ge=1)
    min_control_recovery_rate: float = Field(gt=0.0, le=1.0)


class StoppingRule(_Strict):
    rule_id: Slug
    description: Text


class QualifiedNullCriteria(_Strict):
    """Minimum evidence for a null to count as *qualified* (and so able to close a job)."""

    description: Text
    min_n_unmasked: int = Field(ge=1)
    min_n_effective: int = Field(ge=1)


class Phase0MissionSpec(_Strict):
    """Frozen Phase-0 registration. Its exact bytes are hashed into ``freeze_sha256``.

    There is deliberately no ``frozen_at_utc`` here: a self-declared freeze time is not
    evidence. The freeze is witnessed by the upstream push (``WitnessedAssignment``).
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    lane: Lane
    tier: Tier
    hypothesis_id: Slug
    competing_hypothesis_id: Slug
    sky_mask: SkyMask | None
    coordinate_frame: Literal["icrs"] | None
    epoch: Epoch | None
    pinned_tables: list[QualifiedTable] = Field(max_length=16)
    adql_template: Text | None
    cuts: list[Cut] = Field(max_length=64)
    frozen_calibration_floors: list[FrozenCalibrationFloor] = Field(max_length=32)
    recovery_control_rules: RecoveryControlRules
    stopping_rules: list[StoppingRule] = Field(min_length=1, max_length=32)
    qualified_null_criteria: QualifiedNullCriteria
    max_cones: int = Field(ge=0, le=PILOT_MAX_CONES)

    @model_validator(mode="after")
    def _checks(self) -> Phase0MissionSpec:
        if self.hypothesis_id == self.competing_hypothesis_id:
            raise IntakeSchemaError("hypothesis_id and competing_hypothesis_id must differ")
        _unique(self.pinned_tables, "pinned table")
        _unique([c.cut_id for c in self.cuts], "cut_id")
        _unique([f.floor_id for f in self.frozen_calibration_floors], "floor_id")
        _unique([r.rule_id for r in self.stopping_rules], "stopping rule_id")
        if self.tier == "1_archival":
            self._check_archival()
        else:
            self._check_compute()
        return self

    def _check_archival(self) -> None:
        if self.sky_mask is None or self.coordinate_frame is None or self.epoch is None:
            raise IntakeSchemaError(
                "a 1_archival spec must freeze sky_mask, coordinate_frame and epoch"
            )
        if not self.pinned_tables or self.adql_template is None:
            raise IntakeSchemaError(
                "a 1_archival spec must pin its release-qualified tables and ADQL template"
            )
        if not 1 <= self.max_cones <= len(self.sky_mask.candidate_cones):
            raise IntakeSchemaError(
                "max_cones must be between 1 and the size of the candidate pool "
                f"({len(self.sky_mask.candidate_cones)})"
            )
        template = self.adql_template
        for placeholder in ADQL_PLACEHOLDERS:
            if placeholder not in template:
                raise IntakeSchemaError(f"adql_template must contain {placeholder}")
            template = template.replace(placeholder, "")
        if "{" in template or "}" in template:
            raise IntakeSchemaError("adql_template contains an unknown placeholder or brace")
        for table in self.pinned_tables:
            if table not in self.adql_template:
                raise IntakeSchemaError(f"pinned table {table} is not used by adql_template")

    def _check_compute(self) -> None:
        if (
            self.sky_mask is not None
            or self.coordinate_frame is not None
            or self.epoch is not None
            or self.pinned_tables
            or self.adql_template is not None
            or self.max_cones != 0
        ):
            raise IntakeSchemaError(
                "a 0_compute spec touches no archive: sky_mask, coordinate_frame, epoch and "
                "adql_template must be null, pinned_tables empty and max_cones 0"
            )

    def pool(self) -> tuple[ConeCandidate, ...]:
        if self.sky_mask is None:
            raise IntakeSchemaError("this spec has no candidate cone pool")
        return self.sky_mask.pool()


# ------------------------------------------------------------- witnessed assignment
class WitnessedAssignment(_Strict):
    """Binds a frozen spec to an upstream push witness, a drand pulse and the drawn cones.

    ``attempt_id`` is the draw attempt bound into the seed. ``server_created_at_utc`` is
    the GitHub server timestamp of the trusted upstream push run and is the only time
    input to round selection.
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    freeze_sha256: Sha256Hex
    upstream_repo_id: int = Field(ge=1, le=JS_SAFE_INTEGER_MAX)
    workflow_run_id: int = Field(ge=1, le=JS_SAFE_INTEGER_MAX)
    head_sha: GitSha
    server_created_at_utc: UtcTimestamp
    drand_chain_hash: Sha256Hex
    drand_scheme_id: ShortText
    drand_round: int = Field(ge=1, lt=MAX_ROUND_EXCLUSIVE)
    drand_signature: DrandSignatureHex
    drand_randomness: DrandRandomnessHex
    derived_seed_sha256: Sha256Hex
    pool_sha256: Sha256Hex
    assigned_cones: list[ConeId] = Field(min_length=1, max_length=PILOT_MAX_CONES)

    @model_validator(mode="after")
    def _checks(self) -> WitnessedAssignment:
        _unique(self.assigned_cones, "assigned cone")
        return self


# ---------------------------------------------------------------------- ledger record
class InventoryEntry(_Strict):
    path: EnvelopePath
    sha256: Sha256Hex
    bytes: int = Field(ge=0, lt=MAX_FILE_BYTES_EXCLUSIVE)


class HarnessTelemetry(_Strict):
    """Opt-in, self-reported reproducibility telemetry. Never proof of independence."""

    harness: ShortText
    model: ShortText | None = None
    model_family: ShortText | None = None


def _check_sorted_paths(paths: list[str], what: str) -> None:
    encoded = [p.encode("ascii") for p in paths]
    if any(a >= b for a, b in pairwise(encoded)):
        raise IntakeSchemaError(f"{what} must be strictly sorted by path with no duplicates")


class LedgerRecord(_Strict):
    """One append-only ``ledger/<record_id>.json`` record: one attempt, never edited."""

    record_id: RecordId
    job_id: JobId
    attempt_id: AttemptId
    lane: Lane
    operator: OperatorLogin
    code_git_sha: GitSha
    spec_sha256: Sha256Hex
    assignment_sha256: Sha256Hex | None = None
    outcome: Outcome
    qualified_null_controls_passed: bool
    closes_job: bool
    artifact_inventory: list[InventoryEntry] = Field(min_length=1, max_length=32)
    harness_telemetry: HarnessTelemetry | None = None
    created_at_utc: UtcTimestamp

    @model_validator(mode="after")
    def _checks(self) -> LedgerRecord:
        if self.closes_job and (
            self.outcome != CLOSING_OUTCOME or not self.qualified_null_controls_passed
        ):
            raise ClosingRuleError(
                f"closes_job=true requires outcome '{CLOSING_OUTCOME}' with "
                f"qualified_null_controls_passed=true (got outcome '{self.outcome}', "
                f"controls_passed={self.qualified_null_controls_passed})"
            )
        if self.outcome in QUALIFIED_OUTCOMES and not self.qualified_null_controls_passed:
            raise ClosingRuleError(
                f"outcome '{self.outcome}' is a qualified outcome and requires "
                "qualified_null_controls_passed=true"
            )
        _check_sorted_paths([e.path for e in self.artifact_inventory], "artifact_inventory")
        return self


# ----------------------------------------------------------------- envelope manifest
class ManifestFile(_Strict):
    path: EnvelopePath
    role: FileRole
    sha256: Sha256Hex
    bytes: int = Field(ge=0, lt=MAX_FILE_BYTES_EXCLUSIVE)


class ArtifactManifest(_Strict):
    """``artifacts/<job_id>/<attempt_id>/manifest.json``: the role of every other file.

    ``frozen_at_utc`` is a contributor declaration kept for the record only. It is never
    an input to witness-round selection, the seed, or the cone draw.
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    record_id: RecordId
    lane: Literal["data"]
    tier: Tier
    frozen_at_utc: UtcTimestamp | None = None
    files: list[ManifestFile] = Field(min_length=1, max_length=31)

    @model_validator(mode="after")
    def _checks(self) -> ArtifactManifest:
        _check_sorted_paths([f.path for f in self.files], "manifest files")
        return self


# ------------------------------------------------------------ result payload documents
class ControlSummary(_Strict):
    """Counts behind the qualified-null criteria. Rates are computed, never declared."""

    n_total: int = Field(ge=0)
    n_masked: int = Field(ge=0)
    n_unmasked: int = Field(ge=0)
    n_effective: int = Field(ge=0)
    n_controls_injected: int = Field(ge=0)
    n_controls_recovered: int = Field(ge=0)

    @model_validator(mode="after")
    def _checks(self) -> ControlSummary:
        if self.n_masked + self.n_unmasked != self.n_total:
            raise IntakeSchemaError("control summary: n_masked + n_unmasked must equal n_total")
        if self.n_effective > self.n_unmasked:
            raise IntakeSchemaError("control summary: n_effective cannot exceed n_unmasked")
        if self.n_controls_recovered > self.n_controls_injected:
            raise IntakeSchemaError("control summary: recovered controls exceed injected controls")
        return self


class ComputeReceipt(_Strict):
    """Tier-0 offline compute result: seed, code and output digest plus its controls."""

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    rng_seed: int = Field(ge=0, le=JS_SAFE_INTEGER_MAX)
    code_git_sha: GitSha
    output_sha256: Sha256Hex
    control_summary: ControlSummary


class _ConeQuery(_Strict):
    """What one TAP cone query returned, before any cut.

    ``query_status_leading`` / ``query_status_trailing`` are the VOTable ``QUERY_STATUS``
    values before and after the table, exactly as received (``null`` when absent).
    """

    cone_id: ConeId
    count_star: int = Field(ge=0)
    query_status_leading: ShortText | None
    query_status_trailing: ShortText | None
    precut_source_ids: list[GaiaSourceId] = Field(max_length=16_384)


class VerifierConeQuery(_ConeQuery):
    """One cone of an independent verifier's re-query."""


class ConeQueryReceipt(_ConeQuery):
    """One cone of a contributor's submission, with its provenance digests and cut counts."""

    adql: Text
    raw_response_sha256: Sha256Hex
    precut_multiset_sha256: Sha256Hex
    exclusion_counts: dict[Slug, Annotated[int, Field(ge=0)]]
    n_after_cuts: int = Field(ge=0)


class ArchivalSubmission(_Strict):
    """Tier-1 result payload: one receipt per assigned cone (empty cones included)."""

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    cones: list[ConeQueryReceipt] = Field(min_length=1, max_length=PILOT_MAX_CONES)
    control_summary: ControlSummary

    @model_validator(mode="after")
    def _checks(self) -> ArchivalSubmission:
        _unique([c.cone_id for c in self.cones], "cone receipt")
        return self


class VerifierRequery(_Strict):
    """An independent verifier's complete re-query of every assigned cone."""

    protocol_version: ProtocolVersion
    job_id: JobId
    cones: list[VerifierConeQuery] = Field(min_length=1, max_length=PILOT_MAX_CONES)

    @model_validator(mode="after")
    def _checks(self) -> VerifierRequery:
        _unique([c.cone_id for c in self.cones], "verifier cone")
        return self
