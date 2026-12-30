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
import re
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
CLOSING_EXECUTION_STATUS = "completed"
CLOSING_OUTCOME = "qualified_null"
ACTIVE_SUPERSESSION = "active"
QUALIFIED_OUTCOMES = ("qualified_null", "qualified_failed_screen")
# Ruling v0.3.0-P7: every outcome that reports a finding needs passing controls. A
# positive candidate from an uncontrolled or failed run is not a candidate.
CONTROLLED_OUTCOMES = (*QUALIFIED_OUTCOMES, "positive_candidate")
CONTRIBUTOR_ROLE = "contributor"
VERIFIER_ROLE = "verifier"
# Ruling v0.3.0-P1: a run that did not complete has no scientific finding to report.
UNFINISHED_EXECUTION_STATUSES = ("technical_failure", "expired", "withdrawn")
FINDING_OUTCOMES = ("qualified_null", "qualified_failed_screen", "positive_candidate")
FIXED_EVIDENCE_STATUSES = (
    "offline_replayed",
    "independently_retrieved",
    "independent_confirmation",
    "archive_drift",
)
IRSA_TAP_SERVICE_ID = "irsa_tap"

ProtocolVersion = Literal["fermi-desk/v0.3/p0"]
Lane = Literal["data", "methods"]
Tier = Literal["0_compute", "1_archival"]
# docs/V0_3_SPEC.md Section 5.3: four orthogonal status fields, never one collapsed enum.
ExecutionStatus = Literal["completed", "technical_failure", "audit_pending", "expired", "withdrawn"]
ScientificOutcome = Literal[
    "qualified_null",
    "qualified_failed_screen",
    "positive_candidate",
    "inconclusive",
    "underpowered",
    "not_applicable",
]
FloorDataTier = Literal[
    "published_catalog", "reproduced_archive", "illustrative_calibration", "synthetic_proxy"
]
MEASURED_TIERS = ("published_catalog", "reproduced_archive")
FileRole = Literal["mission_spec", "witnessed_assignment", "archival_submission", "compute_receipt"]
AuthorRole = Literal["contributor", "verifier"]
SupersedesAs = Literal["superseded_by", "corrected_by"]
DiskProfile = Literal["uniform", "exponential"]
EngineChannel = Literal["radio", "infrared", "solar_system"]
GRID_RECORDED_FIELDS = (
    "earth_unreached",
    "radio",
    "headline_log10_bf",
    "results_sha256",
    "local_approx_status",
)
GridRecordedField = Literal[
    "earth_unreached", "radio", "headline_log10_bf", "results_sha256", "local_approx_status"
]
W3_SIGMA_LEVELS = (3, 4, 5)

# All patterns use explicit ASCII classes: "\d" would also match non-ASCII decimal digits.
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
JobId = Slug
ConeId = Slug
# Ruling v0.3.0-P3: ``attempt_id`` names one operator's execution run (manifest, ledger,
# path). ``assignment_id`` names one sky draw and is the third field of the seed. They are
# separate identifiers: a reassigned operator gets a new attempt_id for the same assignment.
AttemptId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
AssignmentId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
RecordId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,95}$")]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitSha = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=256)]
OperatorLogin = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")]
ServiceId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
TableName = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}(?:\.[a-z][a-z0-9_]{0,63})?$")
]
ReleaseTag = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
ColumnName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
# One archive cell exactly as the service serialised it (VOTable TABLEDATA text): printable
# ASCII without spaces. ``null`` is an empty cell. Never a JSON number.
ScienceValue = Annotated[str, StringConstraints(pattern=r"^[\x21-\x7e]{1,64}$")]
MultiplicityKey = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,4}$")]
Epoch = Annotated[str, StringConstraints(pattern=r"^J[0-9]{4}\.[0-9]{1,3}$")]
DecimalString = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,4}(?:\.[0-9]{1,12})?$")]
CoaddId = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}[pm][0-9]{3}_ac51$")]
HttpsUrl = Annotated[
    str, StringConstraints(pattern=r"^https://[A-Za-z0-9.-]+(?:/[!-~]*)?$", max_length=512)
]


def _canonical_u64_decimal(value: str) -> str:
    if (len(value) > 1 and value[0] == "0") or int(value) >= 2**64:
        raise ValueError("source id must be a canonical decimal string below 2**64")
    return value


GaiaSourceId = Annotated[
    str, StringConstraints(pattern=r"^[0-9]{1,20}$"), AfterValidator(_canonical_u64_decimal)
]


_ARCHIVE_AUDITED_RE = re.compile(r"archive_audited\((0|[1-9][0-9]{0,5})/([1-9][0-9]{0,5})\)")
_SUPERSESSION_RE = re.compile(r"(?:superseded_by|corrected_by):[a-z0-9][a-z0-9_-]{0,95}")


def _evidence_status(value: str) -> str:
    """A fixed label, or ``archive_audited(k/K)`` with ``0 <= k <= K`` and ``K >= 1``."""
    if value in FIXED_EVIDENCE_STATUSES:
        return value
    match = _ARCHIVE_AUDITED_RE.fullmatch(value)
    if match is None:
        raise ValueError(
            f"evidence_status must be one of {', '.join(FIXED_EVIDENCE_STATUSES)} "
            "or archive_audited(k/K) in canonical decimal"
        )
    if int(match.group(1)) > int(match.group(2)):
        raise ValueError("archive_audited(k/K) requires 0 <= k <= K")
    return value


def _supersession(value: str) -> str:
    if value != ACTIVE_SUPERSESSION and _SUPERSESSION_RE.fullmatch(value) is None:
        raise ValueError(
            "supersession must be 'active', 'superseded_by:<record_id>' or "
            "'corrected_by:<record_id>'"
        )
    return value


EvidenceStatus = Annotated[str, AfterValidator(_evidence_status)]
Supersession = Annotated[str, AfterValidator(_supersession)]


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


class PinnedTableRef(_Strict):
    """One release-qualified archive table (ruling v0.3.0-P5; V0_3_SPEC Section 5.2).

    ``release_tag`` names the data release and must carry a version digit (``gaiadr3``,
    ``allwise_p3as``), so a moving alias is never pinned. ``table_name`` is spelled exactly
    as the ADQL uses it and must contain the release:

    - ``<release_tag>.<table>`` on a multi-schema TAP service (``gaiadr3.gaia_source``);
    - on ``irsa_tap`` only, a flat catalog name ``<release_tag>_<rest>``
      (``allwise_p3as_psd``).

    A bare unversioned name such as ``gaia_source`` matches neither form.
    """

    service_id: ServiceId
    table_name: TableName
    release_tag: ReleaseTag

    @model_validator(mode="after")
    def _checks(self) -> PinnedTableRef:
        name, tag = self.table_name, self.release_tag
        if not any(ch.isdigit() for ch in tag):
            raise IntakeSchemaError(
                f"pinned table {name}: release_tag '{tag}' carries no version digit, so it "
                "does not pin a release"
            )
        if "." in name:
            if name.split(".", 1)[0] != tag:
                raise IntakeSchemaError(
                    f"pinned table {name}: the schema must be the release_tag '{tag}'"
                )
        elif self.service_id != IRSA_TAP_SERVICE_ID:
            raise IntakeSchemaError(
                f"pinned table {name}: a table without a release schema is only accepted on "
                f"service '{IRSA_TAP_SERVICE_ID}'"
            )
        elif not name.startswith(f"{tag}_") or len(name) == len(tag) + 1:
            raise IntakeSchemaError(
                f"pinned table {name}: a flat catalog name must be '{tag}_<rest>'"
            )
        return self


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


def _finite(value: float, what: str) -> None:
    if not math.isfinite(value):
        raise IntakeSchemaError(f"{what} must be finite")


def _check_adql_template(template: str, what: str) -> None:
    """Exactly the three cone placeholders, and no other brace."""
    rest = template
    for placeholder in ADQL_PLACEHOLDERS:
        if placeholder not in rest:
            raise IntakeSchemaError(f"{what} must contain {placeholder}")
        rest = rest.replace(placeholder, "")
    if "{" in rest or "}" in rest:
        raise IntakeSchemaError(f"{what} contains an unknown placeholder or brace")


# ------------------------------------------------ Tier-0 compute grid (v0.3.0c, P1-A)
class GridEngineSpec(_Strict):
    """The frozen engine configuration every cell of a compute grid is run with.

    ``headline_policy`` is ``verified_channels_only``: the recorded headline is the
    marginal Bayes factor of the verified terms alone (``earth_unreached`` and ``radio``).
    ``n_quad`` is the number of Gauss-Legendre nodes in ``ln T``.
    """

    geometry: Literal["finite_disk_3d"]
    radio_mode: Literal["flat_probability"]
    headline_policy: Literal["verified_channels_only"]
    marginalize_lookback: Literal[True]
    seed: int = Field(ge=0, le=JS_SAFE_INTEGER_MAX)
    n_quad: int = Field(ge=2, le=64)
    n_mc: int = Field(ge=2, le=10_000_000)
    n_importance: int = Field(ge=16, le=10_000_000)
    channels: list[EngineChannel] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def _checks(self) -> GridEngineSpec:
        _unique(self.channels, "engine channel")
        if "radio" not in self.channels:
            raise IntakeSchemaError("the verified headline needs the radio channel")
        return self


class GridCell(_Strict):
    """One cell of a prior-sensitivity grid: the structural priors that differ from canon."""

    cell_id: Slug
    axis: Slug
    galactic_disk_radius_kpc: float = Field(gt=0.0)
    disk_profile: DiskProfile
    lookback_prior_bounds_gyr: list[float] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def _checks(self) -> GridCell:
        _finite(self.galactic_disk_radius_kpc, f"cell {self.cell_id}: galactic_disk_radius_kpc")
        lo, hi = self.lookback_prior_bounds_gyr
        if not (math.isfinite(lo) and math.isfinite(hi) and 0.0 < lo < hi):
            raise IntakeSchemaError(
                f"cell {self.cell_id}: lookback_prior_bounds_gyr must satisfy 0 < lower < upper"
            )
        return self

    def key(self) -> tuple[float, str, float, float]:
        lo, hi = self.lookback_prior_bounds_gyr
        return (self.galactic_disk_radius_kpc, self.disk_profile, lo, hi)


class GridDecisionRule(_Strict):
    """The frozen decision rule of a compute grid, applied to the recorded cells only.

    ``qualified_null`` iff the statistic is strictly below ``threshold`` and the controls
    pass; ``qualified_failed_screen`` iff it is at or above it and the controls pass.
    """

    statistic: Literal["max_abs_headline_log10_bf"]
    threshold: float = Field(gt=0.0)
    null_when: Literal["statistic_strictly_below_threshold"]
    description: Text

    @model_validator(mode="after")
    def _checks(self) -> GridDecisionRule:
        _finite(self.threshold, "decision_rule.threshold")
        return self


class ComputeGridSpec(_Strict):
    """A frozen Tier-0 compute grid: engine, cells, decision rule and recorded fields."""

    runner: Slug
    engine: GridEngineSpec
    cells: list[GridCell] = Field(min_length=1, max_length=64)
    decision_rule: GridDecisionRule
    recorded_per_cell: list[GridRecordedField] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def _checks(self) -> ComputeGridSpec:
        _unique([cell.cell_id for cell in self.cells], "grid cell_id")
        keys = [cell.key() for cell in self.cells]
        if len(set(keys)) != len(keys):
            raise IntakeSchemaError("two grid cells have identical parameters")
        if tuple(self.recorded_per_cell) != GRID_RECORDED_FIELDS:
            raise IntakeSchemaError(
                f"recorded_per_cell must be exactly {list(GRID_RECORDED_FIELDS)}, in order"
            )
        return self


# -------------------------------------------- Tier-1 image-centroid mission (v0.3.0c)
class ServiceEndpoint(_Strict):
    """The pinned URL of one archive service named by the spec (V0_3_SPEC Section 5.2)."""

    service_id: ServiceId
    url: HttpsUrl


class AuxiliaryQuery(_Strict):
    """A second pinned ADQL template of a Tier-1 mission (another service, or per star).

    The primary ``adql_template`` yields the audited pre-cut multiset. An auxiliary query
    supplies columns that live on another archive service (``per_cone``) or is issued once
    per surviving candidate (``per_candidate``, for example an isolation cone).
    """

    query_id: Slug
    service_id: ServiceId
    scope: Literal["per_cone", "per_candidate"]
    adql_template: Text
    purpose: Text

    @model_validator(mode="after")
    def _checks(self) -> AuxiliaryQuery:
        _check_adql_template(self.adql_template, f"auxiliary query {self.query_id}")
        return self


class LockedBaseline(_Strict):
    """A previously promoted, SHA-256-pinned rate the mission's result is compared with."""

    description: Text
    sigma_level: Literal[3]
    n_flagged: int = Field(ge=0)
    n_stars: int = Field(ge=1)
    data_tier: FloorDataTier
    source_artifact_path: EnvelopePath
    source_artifact_sha256: Sha256Hex

    @model_validator(mode="after")
    def _checks(self) -> LockedBaseline:
        if self.n_flagged > self.n_stars:
            raise IntakeSchemaError("baseline: n_flagged cannot exceed n_stars")
        if self.data_tier not in MEASURED_TIERS:
            raise ProvenanceError("baseline: a locked baseline must be a measured data tier")
        return self


class InjectionControl(_Strict):
    """The synthetic injection-recovery control run once per measured star.

    ``synthetic_proxy`` by construction: an in-memory Atlas-scale cutout (Gaussian PSF of
    FWHM ``psf_fwhm_arcsec``, pinned to the artifact that measured it) at the star's own
    catalog W3 SNR, with ``displaced_flux_fraction`` of the source's flux displaced by
    ``shift_arcsec`` and the rest left on the catalogue position. A control is recovered
    when the frozen centroid screen flags it at ``recovery_sigma_level``.
    """

    data_tier: Literal["synthetic_proxy"]
    shift_arcsec: float = Field(gt=0.0)
    psf_fwhm_arcsec: float = Field(gt=0.0)
    psf_data_tier: FloorDataTier
    psf_source_artifact_path: EnvelopePath
    psf_source_artifact_sha256: Sha256Hex
    displaced_flux_fraction: float = Field(gt=0.0, le=1.0)
    recovery_sigma_level: Literal[3]
    description: Text

    @model_validator(mode="after")
    def _checks(self) -> InjectionControl:
        if self.psf_data_tier not in MEASURED_TIERS:
            raise ProvenanceError("injection_control: the PSF width must be a measured data tier")
        return self


class ImageCentroidProtocol(_Strict):
    """The frozen W3 image-centroid measurement of a Tier-1 mission (ruling v0.2.3-R1).

    Option A of the v0.3 pilot: the statistic is the Gate #1 Gaussian-windowed centroid on
    an AllWISE Atlas W3 cutout against the Gaia DR3 position propagated to
    ``measurement_epoch``, evaluated at the locked floor ``floor_id`` and never refitted.
    The AllWISE catalog offset is an audit column only. Images are never committed:
    ``fits_in_git`` is false and each cutout is bound by its SHA-256.
    """

    ruling: Literal["v0.2.3-R1"]
    measurement: Literal["gate1_gaussian_windowed_w3_image_centroid"]
    image_product: Literal["allwise_atlas_w3_intensity_coadd"]
    image_service_id: ServiceId
    cutout_url_template: Text
    cutout_size_arcsec: float = Field(gt=0.0)
    pixel_scale_arcsec: float = Field(gt=0.0)
    w3_fwhm_arcsec: float = Field(gt=0.0)
    centroid_iterations: int = Field(ge=1, le=1000)
    core_radius_fwhm: float = Field(gt=0.0)
    reference_catalog_epoch: Epoch
    measurement_epoch: Epoch
    epoch_propagation: Text
    floor_id: Slug
    sigma_levels: list[int] = Field(min_length=3, max_length=3)
    three_sigma_false_alarm: float = Field(gt=0.0, lt=1.0)
    w3snr_min: float = Field(gt=0.0)
    w3snr_max: float = Field(gt=0.0)
    isolation_radius_arcsec: float = Field(gt=0.0)
    max_stars_per_cone: int = Field(ge=1, le=1024)
    max_stars_total: int = Field(ge=1, le=8192)
    candidate_order: Text
    audit_columns: list[ColumnName] = Field(min_length=1, max_length=16)
    interval: Literal["clopper_pearson_95"]
    baseline: LockedBaseline
    decision_rule: Literal["clopper_pearson_95_lower_bound_above_baseline_upper_bound"]
    decision_rule_description: Text
    injection_control: InjectionControl
    fits_in_git: Literal[False]

    @model_validator(mode="after")
    def _checks(self) -> ImageCentroidProtocol:
        if tuple(self.sigma_levels) != W3_SIGMA_LEVELS:
            raise IntakeSchemaError(f"sigma_levels must be exactly {list(W3_SIGMA_LEVELS)}")
        if not self.w3snr_min < self.w3snr_max:
            raise IntakeSchemaError("w3snr_min must be below w3snr_max")
        _unique(self.audit_columns, "audit column")
        shift = self.injection_control.shift_arcsec
        if not shift < min(
            self.cutout_size_arcsec / 2.0, self.core_radius_fwhm * self.w3_fwhm_arcsec
        ):
            raise IntakeSchemaError(
                "injection_control: the displacement must lie inside the cutout half-size and "
                "the core radius the centroid kernel requires to be finite"
            )
        return self


# ------------------------- Tier-1 fixed-catalog Methods-Lane audit (v0.3.0e-prep)
FIXED_QUERY_KINDS = ("by_id", "by_cone", "full_table")
FIXED_QUERY_PLACEHOLDER = {"by_id": "{id_list}", "by_cone": "{cone_predicate}", "full_table": None}
FixedQueryKind = Literal["by_id", "by_cone", "full_table"]
_TOP_RE = re.compile(r"\bTOP\b", re.IGNORECASE)
_FROM_TABLE_RE = re.compile(r"\b(?:FROM|JOIN)\s+([a-z][a-z0-9_]{0,63}\.[a-z][a-z0-9_]{0,63})\b")


class PinnedInput(_Strict):
    """One locked repository file a fixed-catalog audit reads: path, SHA-256, tier, role."""

    input_id: Slug
    path: EnvelopePath
    sha256: Sha256Hex
    data_tier: FloorDataTier
    role: ShortText


class FixedCatalogQuery(_Strict):
    """One frozen ADQL template of a fixed-catalog audit.

    ``by_id`` templates contain ``{id_list}`` (a comma-separated list of decimal ids, one
    batch), ``by_cone`` templates contain ``{cone_predicate}`` (``cone_term_template``, one
    per target of the batch, joined with ``OR``), ``full_table`` templates have no
    placeholder. ``columns`` are the reply's columns, in order. A template never says
    ``TOP``: the row bound is the ``MAXREC`` sent with the query, sized from its
    ``COUNT(*)`` twin.
    """

    query_id: Slug
    kind: FixedQueryKind
    table_names: list[TableName] = Field(min_length=1, max_length=4)
    columns: list[ColumnName] = Field(min_length=1, max_length=64)
    adql_template: Text
    cone_term_template: Text | None = None

    @model_validator(mode="after")
    def _checks(self) -> FixedCatalogQuery:
        what = f"fixed_catalog query {self.query_id}"
        _unique(self.table_names, f"{what} table")
        _unique(self.columns, f"{what} column")
        template = self.adql_template
        head, sep, body = template.partition(" FROM ")
        if not head.startswith("SELECT ") or not sep:
            raise IntakeSchemaError(f"{what}: the template must be SELECT ... FROM ...")
        if _TOP_RE.search(template):
            raise IntakeSchemaError(
                f"{what}: a template never uses TOP; the row bound is MAXREC = COUNT(*) + 1"
            )
        placeholder = FIXED_QUERY_PLACEHOLDER[self.kind]
        rest = template if placeholder is None else template.replace(placeholder, "")
        if placeholder is not None and placeholder not in body:
            raise IntakeSchemaError(f"{what}: a {self.kind} template must contain {placeholder}")
        if "{" in rest or "}" in rest:
            raise IntakeSchemaError(f"{what}: unknown placeholder or brace")
        if (self.kind == "by_cone") != (self.cone_term_template is not None):
            raise IntakeSchemaError(
                f"{what}: cone_term_template is given for a by_cone query and for no other"
            )
        if self.cone_term_template is not None:
            _check_adql_template(self.cone_term_template, f"{what} cone_term_template")
        used = set(_FROM_TABLE_RE.findall(sep + body))
        if used != set(self.table_names):
            raise IntakeSchemaError(
                f"{what}: table_names {sorted(self.table_names)} are not the tables the "
                f"template reads {sorted(used)}"
            )
        select_list = [item.strip() for item in head[len("SELECT ") :].split(",")]
        produced = [re.split(r"\s+AS\s+|\.", item)[-1] for item in select_list]
        if produced != self.columns:
            raise IntakeSchemaError(f"{what}: columns are not the template's select list, in order")
        return self


class AstrometricAuditRules(_Strict):
    """Every numeric rule of a fixed-catalog astrometric audit, frozen before any query."""

    rule_version: ShortText
    target_epoch: Epoch
    match_radius_arcsec: float = Field(gt=0.0)
    cone_radius_arcsec: float = Field(gt=0.0)
    escalated_cone_radius_arcsec: float = Field(gt=0.0)
    candidate_record_radius_arcsec: float = Field(gt=0.0)
    magnitude_tolerance_mag: float = Field(gt=0.0)
    bright_vmag: float
    min_parallax_snr: float = Field(gt=0.0)
    major_eirp_ratio: float = Field(gt=1.0)
    hip1692_class_eirp_ratio: float = Field(gt=1.0)
    min_position_controls: int = Field(ge=1)
    min_position_control_recovery: float = Field(gt=0.0, le=1.0)
    min_established_identities: int = Field(ge=1)
    min_evaluable_dr3_baseline: int = Field(ge=1)

    @model_validator(mode="after")
    def _checks(self) -> AstrometricAuditRules:
        for name in type(self).model_fields:
            value = getattr(self, name)
            if isinstance(value, float):
                _finite(value, f"fixed_catalog rules {name}")
        if not (
            self.match_radius_arcsec
            <= self.candidate_record_radius_arcsec
            <= self.cone_radius_arcsec
            < self.escalated_cone_radius_arcsec
        ):
            raise IntakeSchemaError(
                "fixed_catalog rules: match radius <= candidate record radius <= cone radius "
                "< escalated cone radius"
            )
        if self.hip1692_class_eirp_ratio < self.major_eirp_ratio:
            raise IntakeSchemaError(
                "fixed_catalog rules: the HIP 1692-class ratio is not below the major ratio"
            )
        return self


# A positive signed 64-bit Gaia id as the audit kernel reads it (``require_id``). Its own
# name: ``GaiaSourceId`` above is the Data-Lane receipt type and is not changed.
SentinelDr3Id = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]


class FixedCatalogSentinel(_Strict):
    """One target a fixed-catalog audit reports by name, frozen before any query.

    Pre-registered data, never a rule: the audit applies the same rules to every target and
    only reports these by name. ``dr3_source_id`` is a decimal string (a 64-bit id does not
    survive a JSON number): the Gaia DR3 id the reference target must still carry in the
    locked catalog, or the id supplied for a two-parameter primary whose catalog row has
    none. It is null for a legacy-fallback row, whose own catalog id is used.
    """

    target_name: ShortText
    role: Literal["dr3_distance_reference", "two_parameter_dr3", "dr3_id_legacy_fallback"]
    dr3_source_id: SentinelDr3Id | None

    @model_validator(mode="after")
    def _checks(self) -> FixedCatalogSentinel:
        if (self.dr3_source_id is None) != (self.role == "dr3_id_legacy_fallback"):
            raise IntakeSchemaError(
                f"fixed_catalog sentinel {self.target_name}: dr3_source_id is required for "
                "the reference and the two-parameter roles and null for a legacy fallback"
            )
        return self


class FixedCatalogTransport(_Strict):
    """Transport discipline of a fixed-catalog audit (V0_3_SPEC Section 5.2), frozen."""

    protocol: Literal["tap_async_uws"]
    id_batch_size: int = Field(ge=1, le=1000)
    pos_batch_size: int = Field(ge=1, le=100)
    max_rows_per_query: int = Field(ge=1, le=1_000_000)
    min_request_interval_s: float = Field(ge=1.0, le=3600.0)
    max_retries: int = Field(ge=0, le=2)
    breaker_threshold: int = Field(ge=1, le=10)
    max_in_flight_per_endpoint: Literal[1]


class FixedCatalogProtocol(_Strict):
    """A Tier-1 audit of a fixed, locked target catalog (Methods Lane; no sky draw).

    Where a Data-Lane Tier-1 mission freezes a candidate cone pool and draws from it, a
    fixed-catalog audit queries every target of one pinned catalog. There is nothing to
    draw, so there is no witnessed assignment. It freezes instead: the locked inputs by
    SHA-256, the archive tables and every ADQL template, the primary archive service and
    its verification mirrors, the numeric rules, the transport discipline, and the one
    artifact it may produce.
    """

    catalog_input_id: Slug
    n_targets: int = Field(ge=1, le=100_000)
    pinned_inputs: list[PinnedInput] = Field(min_length=1, max_length=8)
    primary_service_id: ServiceId
    mirror_service_ids: list[ServiceId] = Field(max_length=4)
    absent_tables: list[TableName] = Field(max_length=8)
    # One TAP_SCHEMA query sent before any science query: the release's tables and columns
    # as the service publishes them. A pinned table or column that is not there stops the
    # run before a single science row is asked for.
    schema_probe_adql: Text
    queries: list[FixedCatalogQuery] = Field(min_length=1, max_length=16)
    rules: AstrometricAuditRules
    # The targets the audit reports by name. Data, so no target name lives in the kernel.
    sentinels: list[FixedCatalogSentinel] = Field(max_length=32)
    transport: FixedCatalogTransport
    output_path: EnvelopePath
    output_data_tier: Literal["reproduced_archive"]
    output_max_bytes: int = Field(ge=1, lt=MAX_FILE_BYTES_EXCLUSIVE)

    @model_validator(mode="after")
    def _checks(self) -> FixedCatalogProtocol:
        _unique([i.input_id for i in self.pinned_inputs], "fixed_catalog input_id")
        _unique([i.path for i in self.pinned_inputs], "fixed_catalog input path")
        _unique([q.query_id for q in self.queries], "fixed_catalog query_id")
        _unique([self.primary_service_id, *self.mirror_service_ids], "fixed_catalog service")
        _unique(self.absent_tables, "fixed_catalog absent table")
        _unique([s.target_name for s in self.sentinels], "fixed_catalog sentinel")
        _unique(
            [s.dr3_source_id for s in self.sentinels if s.dr3_source_id is not None],
            "fixed_catalog sentinel dr3_source_id",
        )
        if self.catalog_input_id not in {i.input_id for i in self.pinned_inputs}:
            raise IntakeSchemaError(
                f"fixed_catalog.catalog_input_id '{self.catalog_input_id}' is not a pinned input"
            )
        queried = {table for query in self.queries for table in query.table_names}
        overlap = sorted(queried & set(self.absent_tables))
        if overlap:
            raise IntakeSchemaError(f"fixed_catalog queries read absent tables {overlap}")
        if self.output_path in {i.path for i in self.pinned_inputs}:
            raise IntakeSchemaError("fixed_catalog.output_path is one of the pinned inputs")
        probe = self.schema_probe_adql
        if (
            not probe.startswith("SELECT ")
            or " FROM tap_schema." not in probe
            or "{" in probe
            or "}" in probe
            or _TOP_RE.search(probe)
        ):
            raise IntakeSchemaError(
                "fixed_catalog.schema_probe_adql must be a plain SELECT ... FROM tap_schema... "
                "query (no placeholder, no TOP)"
            )
        return self


class CadenceRecoveryProtocol(_Strict):
    """Tier-1 Methods-Lane cadence injection-recovery protocol (v0.4.0b-prep).

    Freezes the locked target catalog, pointing overlay, beacon signal class, Galactic HI
    1420.405752 MHz topocentric shift and per-pointing noise stratification, searched
    drift-rate range, zero-drift veto check, zero-injection decoy fraction, post-freeze
    drand injection-manifest rule, off-axis merged-background promotion gate, and the one
    output artifact it may produce.
    """

    survey_id: Slug
    n_targets: int = Field(ge=1, le=100_000)
    pinned_inputs: list[PinnedInput] = Field(min_length=1, max_length=16)
    mark_ids: list[Slug] = Field(min_length=1, max_length=16)
    signal_class_sha256: Sha256Hex
    rest_frequency_mhz: float = Field(gt=0.0)
    frequency_frame: Literal["ssb"]
    topocentric_hi_shift_required: Literal[True]
    hi_noise_stratification_required: Literal[True]
    hi_noise_tiers: list[Slug] = Field(min_length=1, max_length=8)
    hi_noise_tier_thresholds: dict[str, float] = Field(
        default_factory=lambda: {"quiet_off_plane_max": 1.25, "moderate_hi_max": 2.25}
    )
    unobserved_stratum_label: Slug = "unobserved"
    eirp_ratio_bins: list[list[float]] = Field(min_length=1, max_length=32)
    channelization_hz: float = Field(gt=0.0)
    drift_rate_range_hz_s: list[float] = Field(min_length=2, max_length=2)
    snr_threshold: float = Field(gt=0.0)
    off_snr_threshold: float = Field(default=20.0, gt=0.0)
    off_veto_window_hz: float = Field(default=600.0, gt=0.0)
    cadence_patterns: list[ShortText] = Field(
        default_factory=lambda: ["ABACAD", "ABABAB"], min_length=1, max_length=8
    )
    rfi_mask_spec: ShortText
    on_off_veto: ShortText
    zero_drift_veto_checked: Literal[True]
    zero_drift_veto_hz_s: float = Field(ge=0.0)
    zero_injection_decoy_fraction: float = Field(gt=0.0, lt=1.0)
    post_freeze_drand_manifest_rule: Text
    off_axis_recovery_verified_required_for_merged: Literal[True]
    output_path: EnvelopePath
    output_data_tier: Literal["reproduced_archive"]
    output_max_bytes: int = Field(ge=1, lt=MAX_FILE_BYTES_EXCLUSIVE)

    @model_validator(mode="after")
    def _checks(self) -> CadenceRecoveryProtocol:
        _unique([i.input_id for i in self.pinned_inputs], "cadence_recovery input_id")
        _unique([i.path for i in self.pinned_inputs], "cadence_recovery input path")
        _unique(self.mark_ids, "cadence_recovery mark_id")
        _unique(self.hi_noise_tiers, "cadence_recovery hi_noise_tier")
        _unique(self.cadence_patterns, "cadence_recovery cadence_pattern")
        if self.unobserved_stratum_label in self.hi_noise_tiers:
            raise IntakeSchemaError(
                "cadence_recovery_protocol.unobserved_stratum_label cannot appear in hi_noise_tiers"
            )
        for name in (
            "rest_frequency_mhz",
            "channelization_hz",
            "snr_threshold",
            "off_snr_threshold",
            "off_veto_window_hz",
            "zero_drift_veto_hz_s",
            "zero_injection_decoy_fraction",
        ):
            _finite(getattr(self, name), f"cadence_recovery_protocol.{name}")
        req_hi_keys = ("quiet_off_plane_max", "moderate_hi_max")
        if not all(k in self.hi_noise_tier_thresholds for k in req_hi_keys):
            raise IntakeSchemaError(
                f"cadence_recovery_protocol.hi_noise_tier_thresholds must declare {req_hi_keys}"
            )
        for k, val in self.hi_noise_tier_thresholds.items():
            _finite(val, f"cadence_recovery_protocol.hi_noise_tier_thresholds.{k}")
            if val <= 0.0:
                raise IntakeSchemaError(
                    f"cadence_recovery_protocol.hi_noise_tier_thresholds.{k} must be > 0"
                )
        if not (
            self.hi_noise_tier_thresholds["quiet_off_plane_max"]
            < self.hi_noise_tier_thresholds["moderate_hi_max"]
        ):
            raise IntakeSchemaError(
                "cadence_recovery_protocol.hi_noise_tier_thresholds requires "
                "quiet_off_plane_max < moderate_hi_max"
            )
        d_lo, d_hi = self.drift_rate_range_hz_s
        if not (math.isfinite(d_lo) and math.isfinite(d_hi) and d_lo < d_hi):
            raise IntakeSchemaError(
                "cadence_recovery_protocol.drift_rate_range_hz_s must be finite and ordered"
            )
        prev_hi = -1.0
        for edge in self.eirp_ratio_bins:
            if len(edge) != 2:
                raise IntakeSchemaError(
                    "cadence_recovery_protocol.eirp_ratio_bins entries must be [lo, hi] pairs"
                )
            lo, hi = edge
            if not (math.isfinite(lo) and math.isfinite(hi) and 0.0 <= lo < hi):
                raise IntakeSchemaError(
                    f"cadence_recovery_protocol.eirp_ratio_bins invalid bin {edge}"
                )
            if lo < prev_hi - 1e-12:
                raise IntakeSchemaError(
                    "cadence_recovery_protocol.eirp_ratio_bins must be sorted and non-overlapping"
                )
            prev_hi = hi
        if self.output_path in {i.path for i in self.pinned_inputs}:
            raise IntakeSchemaError("cadence_recovery_protocol.output_path is one of pinned_inputs")
        return self


class Phase0MissionSpec(_Strict):
    """Frozen Phase-0 registration. Its exact bytes are hashed into ``freeze_sha256``.

    There is deliberately no ``frozen_at_utc`` here: a self-declared freeze time is not
    evidence. The freeze is witnessed by the upstream push (``WitnessedAssignment``).

    v0.3.0c adds optional blocks, all absent (``null`` / empty) from a spec that does not
    need them: ``title`` / ``question`` (prose for the handoff), ``compute_grid`` (Tier-0
    only), ``adql_service_id`` / ``auxiliary_queries`` / ``image_centroid_protocol``
    (Tier-1 only).

    v0.3.0e-prep adds ``fixed_catalog`` (Tier-1, Methods Lane only): an audit of a fixed
    locked catalog. Such a spec has no ``sky_mask``, ``max_cones`` 0 and no single
    ``adql_template``; it can never carry a witnessed assignment or a Data-Lane record. A
    Data-Lane spec (``lane == "data"``) is checked exactly as before and may not carry it.

    v0.4.0b-prep adds ``cadence_recovery_protocol`` (Tier-1, Methods Lane only): a blinded,
    stratified cadence injection-recovery audit of a fixed radio target catalog.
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
    pinned_tables: list[PinnedTableRef] = Field(max_length=16)
    adql_template: Text | None
    cuts: list[Cut] = Field(max_length=64)
    frozen_calibration_floors: list[FrozenCalibrationFloor] = Field(max_length=32)
    recovery_control_rules: RecoveryControlRules
    stopping_rules: list[StoppingRule] = Field(min_length=1, max_length=32)
    qualified_null_criteria: QualifiedNullCriteria
    max_cones: int = Field(ge=0, le=PILOT_MAX_CONES)
    title: ShortText | None = None
    question: Text | None = None
    compute_grid: ComputeGridSpec | None = None
    adql_service_id: ServiceId | None = None
    service_endpoints: list[ServiceEndpoint] = Field(default_factory=list, max_length=8)
    science_columns: list[ColumnName] | None = Field(default=None, max_length=32)
    auxiliary_queries: list[AuxiliaryQuery] = Field(default_factory=list, max_length=8)
    image_centroid_protocol: ImageCentroidProtocol | None = None
    fixed_catalog: FixedCatalogProtocol | None = None
    cadence_recovery_protocol: CadenceRecoveryProtocol | None = None

    @model_validator(mode="after")
    def _checks(self) -> Phase0MissionSpec:
        if self.hypothesis_id == self.competing_hypothesis_id:
            raise IntakeSchemaError("hypothesis_id and competing_hypothesis_id must differ")
        _unique([f"{t.service_id}:{t.table_name}" for t in self.pinned_tables], "pinned table")
        _unique([c.cut_id for c in self.cuts], "cut_id")
        _unique([f.floor_id for f in self.frozen_calibration_floors], "floor_id")
        _unique([r.rule_id for r in self.stopping_rules], "stopping rule_id")
        _unique([q.query_id for q in self.auxiliary_queries], "auxiliary query_id")
        _unique([e.service_id for e in self.service_endpoints], "service endpoint")
        if self.science_columns is not None:
            _unique(self.science_columns, "science column")
        if self.cadence_recovery_protocol is not None:
            self._check_cadence_recovery()
        elif self.fixed_catalog is not None:
            self._check_fixed_catalog()
        elif self.tier == "1_archival":
            self._check_archival()
        else:
            self._check_compute()
        return self

    def _check_cadence_recovery(self) -> None:
        """A cadence injection-recovery audit: Tier-1, Methods Lane, fixed catalog, no cones."""
        protocol = self.cadence_recovery_protocol
        assert protocol is not None
        if self.tier != "1_archival" or self.lane != "methods":
            raise IntakeSchemaError(
                "a cadence_recovery_protocol spec is a 1_archival Methods-Lane mission"
            )
        if self.sky_mask is not None or self.max_cones != 0 or self.adql_template is not None:
            raise IntakeSchemaError(
                "a cadence_recovery_protocol spec draws no sky cones: sky_mask and "
                "adql_template must be null and max_cones 0"
            )
        if (
            self.compute_grid is not None
            or self.fixed_catalog is not None
            or self.adql_service_id is not None
            or self.science_columns is not None
            or self.auxiliary_queries
            or self.image_centroid_protocol is not None
        ):
            raise IntakeSchemaError(
                "a cadence_recovery_protocol spec cannot also carry compute_grid, fixed_catalog, "
                "adql_service_id, science_columns, auxiliary_queries or image_centroid_protocol"
            )
        criteria = self.qualified_null_criteria
        if (
            criteria.min_n_unmasked > protocol.n_targets
            or criteria.min_n_effective > protocol.n_targets
        ):
            raise IntakeSchemaError(
                "a cadence_recovery_protocol spec cannot require more targets than the catalog holds"
            )

    def _check_fixed_catalog(self) -> None:
        """A fixed-catalog audit: Tier-1, Methods Lane, no sky draw, every table pinned."""
        protocol = self.fixed_catalog
        assert protocol is not None
        if self.tier != "1_archival" or self.lane != "methods":
            raise IntakeSchemaError(
                "a fixed_catalog spec is a 1_archival Methods-Lane mission: a Data-Lane or "
                "0_compute spec may not carry fixed_catalog"
            )
        if self.sky_mask is not None or self.max_cones != 0 or self.adql_template is not None:
            raise IntakeSchemaError(
                "a fixed_catalog spec draws no cones: sky_mask and adql_template must be "
                "null and max_cones 0 (its templates are fixed_catalog.queries)"
            )
        if self.coordinate_frame is None or self.epoch is None or not self.pinned_tables:
            raise IntakeSchemaError(
                "a fixed_catalog spec must freeze coordinate_frame, epoch and its "
                "release-qualified pinned_tables"
            )
        if (
            self.compute_grid is not None
            or self.adql_service_id is not None
            or self.science_columns is not None
            or self.auxiliary_queries
            or self.image_centroid_protocol is not None
            or self.cadence_recovery_protocol is not None
        ):
            raise IntakeSchemaError(
                "a fixed_catalog spec has no compute_grid, adql_service_id, science_columns, "
                "auxiliary_queries, image_centroid_protocol or cadence_recovery_protocol"
            )
        services = {table.service_id for table in self.pinned_tables}
        if services != {protocol.primary_service_id}:
            raise IntakeSchemaError(
                "every pinned table of a fixed_catalog spec is pinned on its primary service "
                f"'{protocol.primary_service_id}'"
            )
        pinned = {table.table_name for table in self.pinned_tables}
        queried = {table for query in protocol.queries for table in query.table_names}
        if pinned != queried:
            raise IntakeSchemaError(
                "pinned_tables must be exactly the tables the fixed_catalog queries read: "
                f"unpinned {sorted(queried - pinned)}, unused {sorted(pinned - queried)}"
            )
        named = {protocol.primary_service_id, *protocol.mirror_service_ids}
        endpoints = {endpoint.service_id for endpoint in self.service_endpoints}
        if named != endpoints:
            raise IntakeSchemaError(
                "service_endpoints must pin exactly the primary service and its mirrors: "
                f"missing {sorted(named - endpoints)}, unused {sorted(endpoints - named)}"
            )
        if protocol.rules.target_epoch == self.epoch:
            raise IntakeSchemaError(
                "fixed_catalog rules: target_epoch is the catalog's epoch and epoch the "
                "archive's reference epoch; an audit that propagates between them needs both"
            )
        criteria = self.qualified_null_criteria
        if (
            self.recovery_control_rules.min_controls_injected > protocol.n_targets
            or criteria.min_n_unmasked > protocol.n_targets
            or criteria.min_n_effective > protocol.n_targets
        ):
            raise IntakeSchemaError(
                "a fixed_catalog spec cannot require more controls or targets than the "
                "catalog holds"
            )

    def _check_archival(self) -> None:
        if self.sky_mask is None or self.coordinate_frame is None or self.epoch is None:
            raise IntakeSchemaError(
                "a 1_archival spec must freeze sky_mask, coordinate_frame and epoch"
            )
        if not self.pinned_tables or self.adql_template is None:
            raise IntakeSchemaError(
                "a 1_archival spec must pin its release-qualified tables and ADQL template"
            )
        if self.compute_grid is not None:
            raise IntakeSchemaError("a 1_archival spec has no compute_grid")
        if not 1 <= self.max_cones <= len(self.sky_mask.candidate_cones):
            raise IntakeSchemaError(
                "max_cones must be between 1 and the size of the candidate pool "
                f"({len(self.sky_mask.candidate_cones)})"
            )
        _check_adql_template(self.adql_template, "adql_template")
        if self.auxiliary_queries and self.adql_service_id is None:
            raise IntakeSchemaError(
                "a spec with auxiliary_queries must name the adql_service_id of adql_template"
            )
        for table in self.pinned_tables:
            # Every pinned table is used by a frozen template; when the spec binds its
            # templates to services, by a template of the table's own service.
            templates = [
                (self.adql_service_id, self.adql_template),
                *((q.service_id, q.adql_template) for q in self.auxiliary_queries),
            ]
            used = any(
                table.table_name in template
                and (self.adql_service_id is None or service == table.service_id)
                for service, template in templates
            )
            if not used:
                raise IntakeSchemaError(
                    f"pinned table {table.table_name} is not used by adql_template"
                    + (
                        f" or an auxiliary query on service '{table.service_id}'"
                        if self.adql_service_id is not None
                        else ""
                    )
                )
        protocol = self.image_centroid_protocol
        if self.service_endpoints:
            # Once a spec pins service URLs, it pins one for every service it names.
            named = {table.service_id for table in self.pinned_tables}
            named |= {query.service_id for query in self.auxiliary_queries}
            if self.adql_service_id is not None:
                named.add(self.adql_service_id)
            if protocol is not None:
                named.add(protocol.image_service_id)
            pinned = {endpoint.service_id for endpoint in self.service_endpoints}
            if named != pinned:
                raise IntakeSchemaError(
                    "service_endpoints must pin exactly the services the spec names: missing "
                    f"{sorted(named - pinned)}, unused {sorted(pinned - named)}"
                )
        if protocol is not None:
            floors = {floor.floor_id: floor for floor in self.frozen_calibration_floors}
            floor = floors.get(protocol.floor_id)
            if floor is None or floor.data_tier not in MEASURED_TIERS:
                raise IntakeSchemaError(
                    f"image_centroid_protocol.floor_id '{protocol.floor_id}' must name a "
                    "frozen calibration floor of a measured data tier"
                )
            if protocol.max_stars_total > protocol.max_stars_per_cone * self.max_cones:
                raise IntakeSchemaError(
                    "image_centroid_protocol: max_stars_total exceeds max_stars_per_cone * "
                    "max_cones"
                )

    def _check_compute(self) -> None:
        if (
            self.sky_mask is not None
            or self.coordinate_frame is not None
            or self.epoch is not None
            or self.pinned_tables
            or self.adql_template is not None
            or self.max_cones != 0
            or self.adql_service_id is not None
            or self.service_endpoints
            or self.science_columns is not None
            or self.auxiliary_queries
            or self.image_centroid_protocol is not None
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

    ``assignment_id`` identifies this draw and is the third field of the seed (ruling
    v0.3.0-P3). It is not an operator's ``attempt_id``: every attempt at the job reuses the
    one assignment committed on ``main``. ``server_created_at_utc`` is the GitHub server
    timestamp of the trusted upstream push run and is the only time input to round
    selection.
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    assignment_id: AssignmentId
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
    """One append-only ``ledger/<record_id>.json`` record: one attempt, never edited.

    Status is four orthogonal fields (ruling v0.3.0-P1; V0_3_SPEC Section 5.3):
    ``execution_status`` (did the run finish), ``scientific_outcome`` (what it found),
    ``evidence_status`` (how far it has been independently checked) and ``supersession``.

    Ruling v0.3.0-P7. ``author_role`` says who wrote the record: a ``contributor`` (the
    default; the only role a Data-Lane pull request may carry) or a ``verifier`` (admitted
    locally by a maintainer, never through the contributor gate). Because a ledger file is
    never edited, an earlier record is superseded or corrected by a *new* record that names
    it: ``supersedes_record_id`` with ``supersedes_as``. ``subject_record_id`` names the
    record a verifier's audit or confirmation is about. A finding
    (``qualified_null`` / ``qualified_failed_screen`` / ``positive_candidate``) requires
    passing controls, and a ``positive_candidate`` never closes a job.
    """

    record_id: RecordId
    job_id: JobId
    attempt_id: AttemptId
    lane: Lane
    operator: OperatorLogin
    code_git_sha: GitSha
    spec_sha256: Sha256Hex
    assignment_sha256: Sha256Hex | None = None
    execution_status: ExecutionStatus
    scientific_outcome: ScientificOutcome
    evidence_status: EvidenceStatus
    supersession: Supersession
    qualified_null_controls_passed: bool
    closes_job: bool
    artifact_inventory: list[InventoryEntry] = Field(min_length=1, max_length=32)
    harness_telemetry: HarnessTelemetry | None = None
    created_at_utc: UtcTimestamp
    author_role: AuthorRole = "contributor"
    subject_record_id: RecordId | None = None
    supersedes_record_id: RecordId | None = None
    supersedes_as: SupersedesAs | None = None

    @model_validator(mode="after")
    def _checks(self) -> LedgerRecord:
        if self.scientific_outcome == "positive_candidate" and self.closes_job:
            raise ClosingRuleError(
                "closes_job=true is never allowed on scientific_outcome 'positive_candidate': "
                "promoting a candidate needs Methods-Lane review and an independent "
                "confirmation"
            )
        if self.closes_job and not (
            self.execution_status == CLOSING_EXECUTION_STATUS
            and self.scientific_outcome == CLOSING_OUTCOME
            and self.qualified_null_controls_passed
            and self.supersession == ACTIVE_SUPERSESSION
        ):
            raise ClosingRuleError(
                f"closes_job=true requires execution_status '{CLOSING_EXECUTION_STATUS}', "
                f"scientific_outcome '{CLOSING_OUTCOME}', qualified_null_controls_passed=true "
                f"and supersession '{ACTIVE_SUPERSESSION}' (got execution_status "
                f"'{self.execution_status}', scientific_outcome '{self.scientific_outcome}', "
                f"controls_passed={self.qualified_null_controls_passed}, supersession "
                f"'{self.supersession}')"
            )
        if (
            self.execution_status in UNFINISHED_EXECUTION_STATUSES
            and self.scientific_outcome in FINDING_OUTCOMES
        ):
            raise ClosingRuleError(
                f"execution_status '{self.execution_status}' cannot carry scientific_outcome "
                f"'{self.scientific_outcome}': a run that did not complete reports "
                "'not_applicable', 'inconclusive' or 'underpowered'"
            )
        if (
            self.scientific_outcome in CONTROLLED_OUTCOMES
            and not self.qualified_null_controls_passed
        ):
            kind = (
                "a qualified outcome"
                if self.scientific_outcome in QUALIFIED_OUTCOMES
                else "a finding"
            )
            raise ClosingRuleError(
                f"scientific_outcome '{self.scientific_outcome}' is {kind} and "
                "requires qualified_null_controls_passed=true"
            )
        if self.supersession.partition(":")[2] == self.record_id:
            raise IntakeSchemaError("supersession cannot name the record itself")
        if (self.supersedes_record_id is None) != (self.supersedes_as is None):
            raise IntakeSchemaError(
                "supersedes_record_id and supersedes_as are given together or not at all"
            )
        if self.record_id in (self.supersedes_record_id, self.subject_record_id):
            raise IntakeSchemaError(
                "supersedes_record_id and subject_record_id cannot name the record itself"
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


class GridCellResult(_Strict):
    """One executed grid cell: its frozen parameters and the five recorded quantities.

    ``earth_unreached`` and ``radio`` are the two verified terms of the headline
    ``log10`` Bayes factor (hypothesis over competing hypothesis); ``headline_log10_bf`` is
    their sum. A quantity the engine could not produce as a finite number is ``null`` and
    masks the cell. ``replay_results_sha256`` is the digest of the operator's independent
    re-execution of the cell (``null`` when no replay was made): the recovery control.
    """

    cell_id: Slug
    axis: Slug
    galactic_disk_radius_kpc: float = Field(gt=0.0)
    disk_profile: DiskProfile
    lookback_prior_bounds_gyr: list[float] = Field(min_length=2, max_length=2)
    earth_unreached: float | None
    radio: float | None
    headline_log10_bf: float | None
    results_sha256: Sha256Hex
    local_approx_status: ShortText
    replay_results_sha256: Sha256Hex | None = None

    def key(self) -> tuple[float, str, float, float]:
        lo, hi = self.lookback_prior_bounds_gyr
        return (self.galactic_disk_radius_kpc, self.disk_profile, lo, hi)


class SensitivityGridResult(_Strict):
    """The executed compute grid of a Tier-0 mission (``ComputeReceipt.grid``).

    ``max_abs_headline_log10_bf`` and ``decision`` are recomputed by the validator from the
    cells and the frozen decision rule; they are recorded, never trusted.
    """

    runner: Slug
    engine: GridEngineSpec
    cells: list[GridCellResult] = Field(min_length=1, max_length=64)
    max_abs_headline_log10_bf: float | None
    decision: Literal["qualified_null", "qualified_failed_screen", "not_evaluable"]


class ComputeReceipt(_Strict):
    """Tier-0 offline compute result: seed, code and output digest plus its controls.

    ``grid`` is present exactly when the mission spec freezes a ``compute_grid``.
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    rng_seed: int = Field(ge=0, le=JS_SAFE_INTEGER_MAX)
    code_git_sha: GitSha
    output_sha256: Sha256Hex
    control_summary: ControlSummary
    grid: SensitivityGridResult | None = None


class PrecutRow(_Strict):
    """One decoded archive row before any cut: the source id and its science cells.

    ``science_values`` follows the document's ``science_columns`` order. A join can return
    the same ``source_id`` in several rows; every row is kept.
    """

    source_id: GaiaSourceId
    science_values: list[ScienceValue | None] = Field(max_length=32)


class _ConeQuery(_Strict):
    """What one TAP cone query returned, before any cut (ruling v0.3.0-P4).

    - ``query_status_leading`` / ``query_status_trailing``: the VOTable ``QUERY_STATUS``
      values before and after the table, exactly as received (``null`` when absent);
    - ``votable_complete``: the VOTable stream was read through its closing tag;
    - ``declared_row_count``: the row count the response itself declares;
    - ``count_star``: the separate ``COUNT(*)`` of the same cone;
    - ``maxrec``: the row cap sent with the query (``null`` when no cap was sent).
    """

    cone_id: ConeId
    count_star: int = Field(ge=0)
    declared_row_count: int = Field(ge=0)
    maxrec: int | None = Field(ge=1)
    votable_complete: bool
    query_status_leading: ShortText | None
    query_status_trailing: ShortText | None
    precut_rows: list[PrecutRow] = Field(max_length=16_384)

    def source_ids(self) -> list[str]:
        return [row.source_id for row in self.precut_rows]


class VerifierConeQuery(_ConeQuery):
    """One cone of an independent verifier's re-query."""


class ConeQueryReceipt(_ConeQuery):
    """One cone of a contributor's submission, with its provenance digests and cut counts.

    ``join_multiplicity`` maps a multiplicity ``m`` (decimal string) to the number of
    distinct source ids that appear in exactly ``m`` pre-cut rows.
    """

    adql: Text
    raw_response_sha256: Sha256Hex
    precut_multiset_sha256: Sha256Hex
    science_multiset_sha256: Sha256Hex
    n_distinct_sources: int = Field(ge=0)
    join_multiplicity: dict[MultiplicityKey, Annotated[int, Field(ge=1)]]
    exclusion_counts: dict[Slug, Annotated[int, Field(ge=0)]]
    n_after_cuts: int = Field(ge=0)


def _check_science_rows(columns: list[str], cones: list, what: str) -> None:
    _unique(columns, f"{what} science column")
    for cone in cones:
        for row in cone.precut_rows:
            if len(row.science_values) != len(columns):
                raise IntakeSchemaError(
                    f"{what} cone {cone.cone_id}: a row for source {row.source_id} has "
                    f"{len(row.science_values)} science value(s) for {len(columns)} column(s)"
                )


class W3CentroidStar(_Strict):
    """One selected control star of an image-centroid mission (JSON only, no image).

    The cutout is bound by ``cutout_sha256``; the Atlas tile is ``coadd_id``. Positions
    are degrees (ICRS): ``gaia_*_epoch_deg`` is the Gaia DR3 position propagated to the
    measurement epoch, ``w3_centroid_*_deg`` the measured windowed centroid (``null``
    unless ``status`` is ``measured``). ``allwise_catalog_offset_arcsec`` is the audit
    column and is never the statistic. ``injection_recovered`` is the star's synthetic
    injection-recovery control (``null`` when the star was not measured).
    """

    cone_id: ConeId
    source_id: GaiaSourceId
    allwise_designation: ScienceValue
    coadd_id: CoaddId
    cutout_sha256: Sha256Hex
    cutout_bytes: int = Field(ge=1, le=JS_SAFE_INTEGER_MAX)
    status: Literal["measured", "centroid_diverged", "unusable_cutout"]
    w3snr: float = Field(gt=0.0)
    gaia_ra_epoch_deg: float
    gaia_dec_epoch_deg: float
    w3_centroid_ra_deg: float | None
    w3_centroid_dec_deg: float | None
    offset_arcsec: float | None
    allwise_catalog_offset_arcsec: float | None
    injection_recovered: bool | None

    @model_validator(mode="after")
    def _checks(self) -> W3CentroidStar:
        measured = self.status == "measured"
        fields = (self.w3_centroid_ra_deg, self.w3_centroid_dec_deg, self.offset_arcsec)
        if measured != all(v is not None for v in fields) or (
            not measured and any(v is not None for v in fields)
        ):
            raise IntakeSchemaError(
                f"star {self.source_id}: the centroid and its offset are given exactly when "
                "status is 'measured'"
            )
        if measured != (self.injection_recovered is not None):
            raise IntakeSchemaError(
                f"star {self.source_id}: injection_recovered is given exactly when status is "
                "'measured'"
            )
        numbers = (self.w3snr, self.gaia_ra_epoch_deg, self.gaia_dec_epoch_deg, *fields)
        if not all(math.isfinite(v) for v in numbers if v is not None):
            raise IntakeSchemaError(f"star {self.source_id}: non-finite number")
        if not (0.0 <= self.gaia_ra_epoch_deg < 360.0 and -90.0 <= self.gaia_dec_epoch_deg <= 90.0):
            raise IntakeSchemaError(f"star {self.source_id}: Gaia position out of range")
        return self


class RateInterval(_Strict):
    """``n_flagged`` of ``n_stars`` with its exact two-sided 95% Clopper-Pearson interval."""

    n_flagged: int = Field(ge=0)
    n_stars: int = Field(ge=0)
    clopper_pearson_95: list[float] = Field(min_length=2, max_length=2)


class W3CentroidSummary(_Strict):
    """False-alarm counts at the locked floor. Every number is recomputed by the validator."""

    n_selected: int = Field(ge=0)
    n_measured: int = Field(ge=0)
    n_centroid_diverged: int = Field(ge=0)
    n_unusable_cutout: int = Field(ge=0)
    screens: dict[Literal["3", "4", "5"], RateInterval]
    conservative_three_sigma: RateInterval
    baseline_three_sigma: RateInterval
    decision: Literal["qualified_null", "qualified_failed_screen", "not_evaluable"]


class W3CentroidBlock(_Strict):
    """Per-star image-centroid records and their summary (``ArchivalSubmission.w3_centroid``)."""

    floor_arcsec: float = Field(gt=0.0)
    stars: list[W3CentroidStar] = Field(max_length=8192)
    summary: W3CentroidSummary

    @model_validator(mode="after")
    def _checks(self) -> W3CentroidBlock:
        _unique([star.source_id for star in self.stars], "selected star")
        return self


class ArchivalSubmission(_Strict):
    """Tier-1 result payload: one receipt per assigned cone (empty cones included).

    ``w3_centroid`` is present exactly when the mission spec freezes an
    ``image_centroid_protocol``.
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    science_columns: list[ColumnName] = Field(max_length=32)
    cones: list[ConeQueryReceipt] = Field(min_length=1, max_length=PILOT_MAX_CONES)
    control_summary: ControlSummary
    w3_centroid: W3CentroidBlock | None = None

    @model_validator(mode="after")
    def _checks(self) -> ArchivalSubmission:
        _unique([c.cone_id for c in self.cones], "cone receipt")
        _check_science_rows(self.science_columns, self.cones, "submission")
        return self


class VerifierRequery(_Strict):
    """An independent verifier's complete re-query of every assigned cone."""

    protocol_version: ProtocolVersion
    job_id: JobId
    science_columns: list[ColumnName] = Field(max_length=32)
    cones: list[VerifierConeQuery] = Field(min_length=1, max_length=PILOT_MAX_CONES)

    @model_validator(mode="after")
    def _checks(self) -> VerifierRequery:
        _unique([c.cone_id for c in self.cones], "verifier cone")
        _check_science_rows(self.science_columns, self.cones, "verifier")
        return self


# ----------------------------------------------- verifier admission (ruling v0.3.0-P7)
VerifierNoteKind = Literal[
    "archive_audit",
    "independent_confirmation",
    "independently_retrieved",
    "archive_drift",
    "offline_replay",
    "correction",
]
VERIFIER_NOTE_NAME = "audit_note.json"
VERIFIER_REQUERY_NAME = "verifier_requery.json"
# Which note a verifier's evidence label must be backed by.
VERIFIER_NOTE_KIND_FOR_EVIDENCE = {
    "offline_replayed": ("offline_replay", "correction"),
    "independently_retrieved": ("independently_retrieved", "correction"),
    "independent_confirmation": ("independent_confirmation",),
    "archive_drift": ("archive_drift",),
}


class VerifierAuditNote(_Strict):
    """``artifacts/<job_id>/<attempt_id>/audit_note.json`` of a verifier admission.

    States what the verifier did about one subject record. ``n_cones_audited`` /
    ``n_cones_assigned`` and ``requery_sha256`` are given for an ``archive_audit`` only,
    where they are recomputed from the re-query at admission and never trusted.
    """

    protocol_version: ProtocolVersion
    job_id: JobId
    attempt_id: AttemptId
    record_id: RecordId
    subject_record_id: RecordId
    subject_attempt_id: AttemptId
    kind: VerifierNoteKind
    statement: Text
    n_cones_audited: int | None = Field(default=None, ge=0, le=PILOT_MAX_CONES)
    n_cones_assigned: int | None = Field(default=None, ge=1, le=PILOT_MAX_CONES)
    requery_sha256: Sha256Hex | None = None
    replayed_output_sha256: Sha256Hex | None = None

    @model_validator(mode="after")
    def _checks(self) -> VerifierAuditNote:
        audit = self.kind == "archive_audit"
        fields = (self.n_cones_audited, self.n_cones_assigned, self.requery_sha256)
        if audit != all(v is not None for v in fields) or (
            not audit and any(v is not None for v in fields)
        ):
            raise IntakeSchemaError(
                "n_cones_audited, n_cones_assigned and requery_sha256 are given exactly for "
                "an archive_audit note"
            )
        if audit and self.n_cones_audited > self.n_cones_assigned:
            raise IntakeSchemaError("n_cones_audited cannot exceed n_cones_assigned")
        return self
