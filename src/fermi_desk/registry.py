"""Factor-graph loader, provenance verification, and double-counting guard.

All file I/O for data contracts lives here (never inside ``models/``).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

import astropy.units as u
import numpy as np
import pandas as pd
import yaml
from astropy.coordinates import SkyCoord

from fermi_desk.errors import (
    DoubleCountingError,
    FermiDeskError,
    LeakageError,
    MergePolicyError,
    ProvenanceError,
    SchemaValidationError,
    UnitValidationError,
)
from fermi_desk.models import (
    gaia_dr4_audit,
    hephaistos,
    hephaistos_fits,
    radio,
    unwise_fits,
    wise_large_n,
)
from fermi_desk.models.expansion import DISK_PROFILES, FINITE_DISK, ExpansionModel
from fermi_desk.schemas import (
    BACKGROUND_SUMMARY_MAX_BYTES,
    BACKGROUND_SUMMARY_PATH,
    COSMIC_TABLE3_CLAIM_PATH,
    DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
    FIXED_POWER_RECOVERY_MAX_BYTES,
    FIXED_POWER_RECOVERY_MIN_OBSERVED,
    FIXED_POWER_RECOVERY_PATH,
    FIXED_POWER_UNOBSERVED_STRATUM,
    GAIA_DR4_MIRRORS,
    GAIA_DR4_OVERLAY_MAX_BYTES,
    GAIA_DR4_OVERLAY_PATH,
    POINTING_MERGE_POLICIES,
    REJECT_DUPLICATE_POINTING_GROUP,
    SENSITIVITY_LEDGER_MAX_BYTES,
    UNION_TARGETS_BY_POINTING,
    UNWISE_GATE_MAX_BYTES,
    UNWISE_GATE_MIN_ABS_B_DEG,
    UNWISE_GATE_MIN_LOCKED_SEPARATION_DEG,
    UNWISE_GATE_PATH,
    WISE_LARGE_N_MAX_BYTES,
    WISE_LARGE_N_MIN_ABS_B_DEG,
    WISE_LARGE_N_MIN_PATCH_SEPARATION_DEG,
    WISE_LARGE_N_MIN_PRIOR_SEPARATION_DEG,
    WISE_LARGE_N_MIN_WITHHELD,
    WISE_LARGE_N_PATH,
    BackgroundSummaryFile,
    CosmicTable3ClaimFile,
    FixedPowerRecoveryFile,
    GaiaDr4Bl692OverlayFile,
    GaiaDr4Bl692RehearsalFile,
    Hypothesis,
    MergeProvenance,
    ParameterRegistry,
    PointingCorrectionsFile,
    RadioSignalMark,
    SensitivityLedgerFile,
    SigmaSysCalibrationFile,
    Survey,
    UnwiseGateWithheldFile,
    WiseFitsGate2File,
    WiseLargeNFalseAlarmFile,
    is_extragalactic_source_class,
    validate_pointing_merge_policy,
)

ANGULAR_FALLBACK = 3.0 * u.arcsec  # de-duplication fallback when a Gaia DR3 id is missing
MISSING_GAIA_ID = -1  # sentinel in SightingTable.gaia_dr3_source_id (real ids are positive)
COLLISION_RULE = (
    "one record per physical star: the sighting with the minimum radial offset from its "
    "beam centre (maximum beam gain, lowest EIRP_min) is kept; ties go to the primary "
    "(on-axis) observation, then to input order"
)
CATALOG_REQUIRED_COLUMNS = (
    "target_name",
    "ra_deg",
    "dec_deg",
    "dist_pc",
    "dist_source",
    "pointing_group_id",
    "data_tier",
)


# ------------------------------------------------------------------------ discovery
def find_project_root(start: Path | None = None) -> Path:
    """Locate the directory holding ``data/parameters.yaml``.

    Order: ``$FERMI_DESK_ROOT``, then walking up from ``start`` (default: cwd),
    then the source checkout containing this package.
    """
    env = os.environ.get("FERMI_DESK_ROOT")
    if env:
        return Path(env).resolve()
    here = (start or Path.cwd()).resolve()
    for cand in (here, *here.parents):
        if (cand / "data" / "parameters.yaml").is_file():
            return cand
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / "data" / "parameters.yaml").is_file():
        return pkg_root
    raise FileNotFoundError("Could not locate data/parameters.yaml; set FERMI_DESK_ROOT")


def _read_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    if not isinstance(doc, dict):
        raise SchemaValidationError(f"{path}: expected a YAML mapping")
    return doc


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------- factor graph
@dataclass(frozen=True)
class FactorGraph:
    root: Path
    registry: ParameterRegistry
    hypotheses: dict[str, Hypothesis]
    surveys: dict[str, Survey]
    radio_marks: dict[str, RadioSignalMark] = field(default_factory=dict)

    def surveys_for_channels(self, channels: Iterable[str]) -> list[Survey]:
        chans = set(channels)
        return [s for s in self.surveys.values() if s.channel in chans]


def _check_constraints(registry: ParameterRegistry, hyp: Hypothesis) -> None:
    for pid, c in hyp.parameter_constraints.items():
        if pid not in registry.ids:
            raise SchemaValidationError(f"{hyp.id}: unknown parameter {pid!r}")
        param = registry.get(pid)
        if param.hypothesis_owned and pid == "beacon_eirp_w":
            raise SchemaValidationError(
                f"{hyp.id}: base hypotheses must not constrain {pid!r} directly; "
                "compose with a RadioSignalMark in radio_mode=fixed_power_eirp"
            )
        lo, hi = param.bounds
        vals = [c.value] if c.mode == "fixed" else [c.min, c.max]
        for v in vals:
            if not lo <= v <= hi:
                raise SchemaValidationError(
                    f"{hyp.id}: {pid}={v} outside registry bounds [{lo}, {hi}]"
                )


def _check_radio_mark(
    registry: ParameterRegistry,
    mark: RadioSignalMark,
    hypotheses: Mapping[str, Hypothesis],
) -> None:
    if "beacon_eirp_w" not in registry.ids:
        raise SchemaValidationError(f"{mark.id}: parameter registry missing 'beacon_eirp_w'")
    lo, hi = registry.get("beacon_eirp_w").bounds
    if not lo <= mark.beacon_eirp_w <= hi:
        raise SchemaValidationError(
            f"{mark.id}: beacon_eirp_w={mark.beacon_eirp_w} outside registry bounds [{lo}, {hi}]"
        )
    for hid in mark.applies_to:
        if hid not in hypotheses:
            raise SchemaValidationError(f"{mark.id}: applies_to unknown hypothesis {hid!r}")
        if hypotheses[hid].is_quarantined:
            raise SchemaValidationError(
                f"{mark.id}: applies_to cannot include quarantined Tier-3 hypothesis {hid!r}"
            )


def check_mark_survey_eligibility(
    mark: RadioSignalMark,
    survey: Survey,
    ledger: SensitivityLedgerFile | LoadedSensitivityLedger | None = None,
) -> None:
    """Verify a ``RadioSignalMark`` lies inside a radio survey's frequency band and drift range."""
    if survey.channel != "radio":
        raise SchemaValidationError(
            f"{mark.id}: radio signal mark can only be evaluated against a radio survey "
            f"(got {survey.id!r} on channel {survey.channel!r})"
        )
    if survey.frequency_ghz is not None:
        f_lo_mhz = survey.frequency_ghz[0] * 1000.0
        f_hi_mhz = survey.frequency_ghz[1] * 1000.0
        if not (f_lo_mhz <= mark.rest_frequency_mhz <= f_hi_mhz):
            raise SchemaValidationError(
                f"{mark.id}: rest_frequency_mhz={mark.rest_frequency_mhz} outside "
                f"{survey.id} band [{f_lo_mhz}, {f_hi_mhz}] MHz"
            )
    if (
        survey.radio_sensitivity is not None
        and survey.radio_sensitivity.drift_rate_range_hz_s is not None
    ):
        d_lo, d_hi = survey.radio_sensitivity.drift_rate_range_hz_s
        if not (d_lo <= mark.intrinsic_drift_hz_s <= d_hi):
            raise SchemaValidationError(
                f"{mark.id}: intrinsic_drift_hz_s={mark.intrinsic_drift_hz_s} outside "
                f"{survey.id} searched drift range [{d_lo}, {d_hi}] Hz/s"
            )
    if ledger is not None:
        rec = ledger.record if isinstance(ledger, LoadedSensitivityLedger) else ledger
        galactic_beams = [r for r in rec.rows if r.domain_quarantine == "galactic_stellar"]
        if galactic_beams and not any(
            r.freq_min_mhz <= mark.rest_frequency_mhz <= r.freq_max_mhz for r in galactic_beams
        ):
            raise SchemaValidationError(
                f"{mark.id}: rest_frequency_mhz={mark.rest_frequency_mhz} outside every "
                f"galactic beam band in {survey.id} sensitivity ledger"
            )
        for r in galactic_beams:
            if r.drift_rate_range_hz_s is not None:
                d_lo, d_hi = r.drift_rate_range_hz_s
                if not (d_lo <= mark.intrinsic_drift_hz_s <= d_hi):
                    raise SchemaValidationError(
                        f"{mark.id}: intrinsic_drift_hz_s={mark.intrinsic_drift_hz_s} outside "
                        f"{survey.id} beam {r.beam_id!r} drift range [{d_lo}, {d_hi}] Hz/s"
                    )


def load_factor_graph(root: Path | None = None) -> FactorGraph:
    root = (root or find_project_root()).resolve()
    data = root / "data"
    registry = ParameterRegistry.model_validate(_read_yaml(data / "parameters.yaml"))

    hypotheses: dict[str, Hypothesis] = {}
    radio_marks: dict[str, RadioSignalMark] = {}
    hyp_dir = data / "hypotheses"
    for path in sorted(hyp_dir.glob("*.yaml")):
        doc = _read_yaml(path)
        if doc.get("kind") == "radio_signal_mark":
            mark = RadioSignalMark.model_validate(doc)
            if mark.id != path.stem:
                raise SchemaValidationError(f"{path}: id {mark.id!r} must match file stem")
            if mark.id in radio_marks:
                raise SchemaValidationError(f"Duplicate radio signal mark id {mark.id!r}")
            radio_marks[mark.id] = mark
            continue
        hyp = Hypothesis.model_validate(doc)
        if hyp.id != path.stem:
            raise SchemaValidationError(f"{path}: id {hyp.id!r} must match file stem")
        if hyp.id in hypotheses:
            raise SchemaValidationError(f"Duplicate hypothesis id {hyp.id!r}")
        _check_constraints(registry, hyp)
        hypotheses[hyp.id] = hyp

    marks_subdir = hyp_dir / "radio_marks"
    if marks_subdir.is_dir():
        for path in sorted(marks_subdir.glob("*.yaml")):
            mark = RadioSignalMark.model_validate(_read_yaml(path))
            if mark.id != path.stem:
                raise SchemaValidationError(f"{path}: id {mark.id!r} must match file stem")
            if mark.id in radio_marks:
                raise SchemaValidationError(f"Duplicate radio signal mark id {mark.id!r}")
            radio_marks[mark.id] = mark

    for mark in radio_marks.values():
        _check_radio_mark(registry, mark, hypotheses)

    surveys: dict[str, Survey] = {}
    for path in sorted((data / "surveys").glob("*.yaml")):
        sv = Survey.model_validate(_read_yaml(path))
        if sv.id != path.stem:
            raise SchemaValidationError(f"{path}: id {sv.id!r} must match file stem")
        surveys[sv.id] = sv
    for sv in surveys.values():
        _check_parent_pointing(sv, surveys)
    return FactorGraph(
        root=root,
        registry=registry,
        hypotheses=hypotheses,
        surveys=surveys,
        radio_marks=radio_marks,
    )


def _check_parent_pointing(sv: Survey, surveys: Mapping[str, Survey]) -> None:
    """A declared parent pointing must exist and be compatible (same group and channel)."""
    if sv.parent_pointing_survey_id is None:
        return
    parent = surveys.get(sv.parent_pointing_survey_id)
    if parent is None:
        raise SchemaValidationError(
            f"{sv.id}: parent_pointing_survey_id {sv.parent_pointing_survey_id!r} is not a survey"
        )
    if parent.is_pointing_extension:
        raise SchemaValidationError(f"{sv.id}: its parent {parent.id!r} is itself an extension")
    if (parent.pointing_group_id, parent.channel) != (sv.pointing_group_id, sv.channel):
        raise SchemaValidationError(
            f"{sv.id}: parent {parent.id!r} has a different pointing_group_id or channel; a "
            "union_targets_by_pointing extension must share both with its parent"
        )


# ------------------------------------------------------------------ double counting
@dataclass(frozen=True)
class PointingMerge:
    """One ``union_targets_by_pointing`` merge: a parent survey and its extensions."""

    pointing_group_id: str
    parent: Survey
    extensions: tuple[Survey, ...]


@dataclass(frozen=True)
class PointingResolution:
    """Which surveys a run conditions on, and how shared pointing groups were resolved.

    ``active``: surveys evaluated as their own likelihood terms (parents and stand-alone
    surveys). ``merges``: extensions folded into their parent, star by star.
    ``held_out``: declared extensions left out because the run kept the default
    ``reject_duplicate_pointing_group`` policy; they are reported, never dropped silently.
    """

    policy: str
    active: tuple[Survey, ...]
    merges: tuple[PointingMerge, ...]
    held_out: tuple[dict, ...]


def resolve_pointing_groups(
    surveys: Sequence[Survey],
    policy: str | Mapping[str, str] = REJECT_DUPLICATE_POINTING_GROUP,
) -> PointingResolution:
    """Resolve surveys sharing a ``pointing_group_id`` without ever double-counting.

    * ``keep_first`` (or any unknown policy) raises ``MergePolicyError``.
    * Surveys sharing a group WITHOUT a declared compatible parent-pointing relationship
      raise ``DoubleCountingError`` under every policy: nothing is dropped or merged on
      the strength of load order.
    * A survey that declares ``parent_pointing_survey_id`` (and therefore
      ``pointing_merge_policy: union_targets_by_pointing``) is an extension of its parent:
      under ``union_targets_by_pointing`` it is merged into the parent star by star; under
      the default ``reject_duplicate_pointing_group`` it stays out of the run and is listed
      in ``held_out`` (the parent then runs exactly as a single-survey run).

    ``policy`` is one policy name, or a mapping ``pointing_group_id -> policy`` (groups
    not listed use the default).
    """
    if isinstance(policy, Mapping):
        per_group = {g: validate_pointing_merge_policy(p) for g, p in policy.items()}
        default = REJECT_DUPLICATE_POINTING_GROUP
        label = (
            UNION_TARGETS_BY_POINTING
            if UNION_TARGETS_BY_POINTING in per_group.values()
            else default
        )
    else:
        per_group, default = {}, validate_pointing_merge_policy(policy)
        label = default
    groups: dict[str, list[Survey]] = {}
    for sv in surveys:
        groups.setdefault(sv.pointing_group_id, []).append(sv)
    active: list[Survey] = []
    merges: list[PointingMerge] = []
    held_out: list[dict] = []
    for gid, members in groups.items():
        parents = [s for s in members if not s.is_pointing_extension]
        extensions = [s for s in members if s.is_pointing_extension]
        related = len(parents) == 1 and all(
            e.parent_pointing_survey_id == parents[0].id and e.channel == parents[0].channel
            for e in extensions
        )
        if (len(members) > 1 and not related) or not parents:
            a, b = (members + members)[:2]
            raise DoubleCountingError(
                f"Surveys {a.id!r} and {b.id!r} share pointing_group_id {gid!r} without a "
                "declared compatible parent-pointing relationship "
                f"({REJECT_DUPLICATE_POINTING_GROUP}); a survey observed inside another "
                "survey's pointings must declare parent_pointing_survey_id and "
                f"pointing_merge_policy: {UNION_TARGETS_BY_POINTING} (keep_first is forbidden)"
                if len(members) > 1
                else f"Extension survey {a.id!r} was selected without its parent pointing "
                f"{a.parent_pointing_survey_id!r}"
            )
        parent = parents[0]
        active.append(parent)
        if not extensions:
            continue
        if per_group.get(gid, default) == UNION_TARGETS_BY_POINTING:
            merges.append(PointingMerge(gid, parent, tuple(extensions)))
        else:
            held_out += [
                {
                    "survey_id": e.id,
                    "pointing_group_id": gid,
                    "parent_pointing_survey_id": parent.id,
                    "reason": (
                        f"run policy {REJECT_DUPLICATE_POINTING_GROUP}: a declared extension "
                        "of a parent pointing only enters through "
                        f"{UNION_TARGETS_BY_POINTING}; its stars are NOT in this run"
                    ),
                }
                for e in extensions
            ]
    return PointingResolution(label, tuple(active), tuple(merges), tuple(held_out))


def check_pointing_groups(
    surveys: Sequence[Survey],
    policy: str | Mapping[str, str] = REJECT_DUPLICATE_POINTING_GROUP,
) -> list[Survey]:
    """Surveys to condition on directly (see :func:`resolve_pointing_groups`)."""
    return list(resolve_pointing_groups(surveys, policy).active)


# ------------------------------------------------ union_targets_by_pointing kernel
@dataclass(frozen=True)
class SightingTable:
    """Star sightings of one survey inside a shared pointing group.

    One row per (star, beam) sighting. ``role`` is ``primary`` for a published on-axis
    target list (rows are distinct targets, ``theta`` is exactly 0) or ``background`` for
    stars found inside the beams. ``ra_deg`` / ``dec_deg`` must be given at one common
    epoch across all tables of a merge (they drive the angular fallback only).
    ``gaia_dr3_source_id`` is int64 with ``MISSING_GAIA_ID`` where unknown.
    """

    survey_id: str
    role: Literal["primary", "background"]
    sha256: str
    names: np.ndarray
    gaia_dr3_source_id: np.ndarray
    ra_deg: np.ndarray
    dec_deg: np.ndarray
    distance: u.Quantity
    pointing_index: np.ndarray
    theta: u.Quantity

    def __post_init__(self) -> None:
        if not isinstance(self.distance, u.Quantity) or not self.distance.unit.is_equivalent(u.pc):
            raise UnitValidationError("SightingTable.distance must be a length Quantity")
        if not isinstance(self.theta, u.Quantity) or not self.theta.unit.is_equivalent(u.arcmin):
            raise UnitValidationError("SightingTable.theta must be an angle Quantity")
        if self.role not in ("primary", "background"):
            raise SchemaValidationError(f"{self.survey_id}: unknown sighting role {self.role!r}")
        n = len(self.names)
        ids = np.asarray(self.gaia_dr3_source_id)
        if ids.dtype.kind not in "iu":
            raise SchemaValidationError(
                f"{self.survey_id}: gaia_dr3_source_id must be integer (float64 corrupts 64-bit ids)"
            )
        cols = (ids, self.ra_deg, self.dec_deg, self.distance, self.pointing_index, self.theta)
        if any(np.size(c) != n for c in cols):
            raise SchemaValidationError(f"{self.survey_id}: sighting columns differ in length")
        d, th = self.distance.to_value(u.pc), self.theta.to_value(u.arcmin)
        if n and not (np.all(np.isfinite(d) & (d > 0)) and np.all(np.isfinite(th) & (th >= 0))):
            raise SchemaValidationError(f"{self.survey_id}: need distance > 0 and theta >= 0")
        if n and not np.all(np.isfinite(self.ra_deg) & np.isfinite(self.dec_deg)):
            raise SchemaValidationError(f"{self.survey_id}: non-finite coordinates")
        if self.role == "primary" and n and np.any(th != 0.0):
            raise SchemaValidationError(
                f"{self.survey_id}: primary targets are on-axis (theta = 0)"
            )

    def __len__(self) -> int:
        return len(self.names)


def sightings_sha256(
    names: Sequence[str], gaia_ids: np.ndarray, pointing_index: np.ndarray, theta_arcmin: np.ndarray
) -> str:
    """Canonical content hash of an in-memory sighting list (no file behind it)."""
    return _canonical_sha256(
        {
            "names": [str(x) for x in names],
            "gaia_dr3_source_id": [int(x) for x in np.asarray(gaia_ids)],
            "pointing_index": [int(x) for x in np.asarray(pointing_index)],
            "theta_arcmin": [float(x) for x in np.asarray(theta_arcmin)],
        }
    )


@dataclass(frozen=True)
class MergedTargets:
    """Result of :func:`union_targets_by_pointing` over the concatenated input rows.

    Raw arrays have one entry per input row (tables concatenated in the given order).
    ``cluster[r]`` is the merged-star index of raw row ``r``; ``winner[k]`` is the raw row
    kept for merged star ``k`` (minimum offset). Merged stars are ordered by their winner
    row, so primaries keep catalog order and precede background stars.
    """

    surveys: tuple[str, ...]
    roles: tuple[str, ...]
    survey_index: np.ndarray
    names: np.ndarray
    gaia_dr3_source_id: np.ndarray
    ra_deg: np.ndarray
    dec_deg: np.ndarray
    distance: u.Quantity
    pointing_index: np.ndarray
    theta: u.Quantity
    cluster: np.ndarray
    winner: np.ndarray
    provenance: MergeProvenance

    def __len__(self) -> int:
        return len(self.winner)

    @property
    def row_role(self) -> np.ndarray:
        return np.asarray(self.roles, dtype=object)[self.survey_index]

    @property
    def winner_role(self) -> np.ndarray:
        return self.row_role[self.winner]

    @property
    def n_sightings(self) -> np.ndarray:
        return np.bincount(self.cluster, minlength=len(self.winner))

    def source_surveys(self, k: int) -> tuple[str, ...]:
        """Merged source provenance of star ``k``: every survey that sighted it."""
        idx = np.unique(self.survey_index[self.cluster == k])
        return tuple(self.surveys[i] for i in idx)

    def absorbed_rows(self) -> np.ndarray:
        """Raw rows that are not the kept sighting of their star."""
        keep = np.zeros(len(self.cluster), bool)
        keep[self.winner] = True
        return np.flatnonzero(~keep)

    def duplicate_gaia_ids(self) -> np.ndarray:
        """Independent recount: Gaia ids carried by more than one merged star (must be empty)."""
        ids = self.gaia_dr3_source_id[self.winner]
        ids = ids[ids != MISSING_GAIA_ID]
        uniq, counts = np.unique(ids, return_counts=True)
        return uniq[counts > 1]


def union_targets_by_pointing(
    pointing_group_id: str,
    tables: Sequence[SightingTable],
    *,
    angular_fallback: u.Quantity = ANGULAR_FALLBACK,
) -> MergedTargets:
    """Merge the star lists of surveys sharing one pointing group (pure, deterministic).

    Each physical star enters the result exactly once:

    1. **Gaia DR3 ``source_id``** (exact integer match) is the primary key: all sightings
       with the same id are one star, within and across surveys.
    2. **Angular fallback** (separation ``< angular_fallback``, default 3 arcsec) applies
       only to pairs in which at least one record has no Gaia id. Links are taken in
       order of increasing separation; a link is refused if it would join two different
       Gaia ids or two rows of the same primary target list (published distinct targets
       such as GJ 702A / GJ 702B are never merged with each other). Links are transitive
       among id-less records (A-B and B-C within the radius make one star).
    3. **Collision rule**: of all sightings of one star (several overlapping beams, or a
       primary plus background sightings) the one with the minimum radial offset theta is
       kept; ties go to the primary observation, then to input order.

    The result does not depend on anything but the input rows and their order. Raises
    ``DoubleCountingError`` if a primary list repeats a Gaia id or if any Gaia id survives
    twice (it cannot, by construction; the recount is an independent guard).
    """
    if not isinstance(angular_fallback, u.Quantity) or not angular_fallback.unit.is_equivalent(
        u.arcsec
    ):
        raise UnitValidationError("angular_fallback must be an angle Quantity")
    tol_arcsec = float(angular_fallback.to_value(u.arcsec))
    if not tol_arcsec > 0:
        raise ValueError("angular_fallback must be positive")
    if len(tables) < 2:
        raise SchemaValidationError("union_targets_by_pointing merges at least two surveys")
    surveys = tuple(t.survey_id for t in tables)
    if len(set(surveys)) != len(surveys):
        raise DoubleCountingError(f"the same survey was passed twice into a merge: {surveys}")
    for t in tables:
        ids = np.asarray(t.gaia_dr3_source_id)
        ids = ids[ids != MISSING_GAIA_ID]
        if t.role == "primary" and len(np.unique(ids)) != len(ids):
            raise DoubleCountingError(
                f"{t.survey_id}: a primary target list repeats a gaia_dr3_source_id"
            )

    def cat(get, dtype=None) -> np.ndarray:
        return np.concatenate([np.asarray(get(t), dtype=dtype) for t in tables])

    survey_index = cat(lambda t: np.full(len(t), surveys.index(t.survey_id)), np.int64)
    gaia = cat(lambda t: t.gaia_dr3_source_id, np.int64)
    ra, dec = cat(lambda t: t.ra_deg, float), cat(lambda t: t.dec_deg, float)
    dist = cat(lambda t: t.distance.to_value(u.pc), float)
    theta = cat(lambda t: t.theta.to_value(u.arcmin), float)
    pointing = cat(lambda t: t.pointing_index, np.int64)
    names = cat(lambda t: t.names, object)
    is_primary = np.asarray([t.role == "primary" for t in tables])[survey_index]
    n = len(gaia)
    rows = np.arange(n)

    # Stage 1: exact Gaia id. label[r] = first row carrying the same id.
    label = rows.copy()
    has_id = gaia != MISSING_GAIA_ID
    if has_id.any():
        _, first, inverse = np.unique(gaia[has_id], return_index=True, return_inverse=True)
        label[has_id] = rows[has_id][first][inverse.reshape(-1)]
    n_dedup_gaia = int(n - len(np.unique(label)))

    # Stage 2: angular fallback, only for pairs with a record that lacks a Gaia id.
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        root = x
        while parent.get(root, root) != root:
            root = parent[root]
        while parent.get(x, x) != root:
            parent[x], x = root, parent[x]
        return root

    n_dedup_angular = n_refused = 0
    no_id = np.flatnonzero(~has_id)
    if no_id.size and n > 1:
        sky = SkyCoord(ra * u.deg, dec * u.deg)
        i1, i2, sep, _ = sky.search_around_sky(sky[no_id], angular_fallback)
        a, b = no_id[i1], np.asarray(i2)
        sep_as = sep.to_value(u.arcsec)
        ok = (a != b) & (sep_as < tol_arcsec)
        lo, hi = np.minimum(a, b)[ok], np.maximum(a, b)[ok]
        pairs = sorted(set(zip(sep_as[ok].tolist(), lo.tolist(), hi.tolist(), strict=True)))
        # Per-cluster state: the single Gaia id (or missing) and the primary tables present.
        gid: dict[int, int] = {}
        prim: dict[int, frozenset[int]] = {}

        def state(root: int) -> tuple[int, frozenset[int]]:
            if root not in gid:
                members = np.flatnonzero(label == root)
                ids = gaia[members]
                ids = ids[ids != MISSING_GAIA_ID]
                gid[root] = int(ids[0]) if ids.size else MISSING_GAIA_ID
                prim[root] = frozenset(int(s) for s in survey_index[members][is_primary[members]])
            return gid[root], prim[root]

        seen: set[tuple[int, int]] = set()
        for _sep, x, y in pairs:
            rx, ry = find(int(label[x])), find(int(label[y]))
            if rx == ry or (rx, ry) in seen:
                continue
            (gx, px), (gy, py) = state(rx), state(ry)
            if (gx != MISSING_GAIA_ID and gy != MISSING_GAIA_ID and gx != gy) or (px & py):
                seen.add((rx, ry))
                n_refused += 1
                continue
            keep, drop = min(rx, ry), max(rx, ry)
            parent[drop] = keep
            gid[keep] = gx if gx != MISSING_GAIA_ID else gy
            prim[keep] = px | py
            n_dedup_angular += 1
    root_of = np.asarray([find(int(x)) for x in np.unique(label)])
    lookup = dict(zip(np.unique(label).tolist(), root_of.tolist(), strict=True))
    roots = np.asarray([lookup[int(x)] for x in label]) if parent else label

    # Collision rule: minimum theta, then primary, then input order.
    order = np.lexsort((rows, ~is_primary, theta))
    _, first = np.unique(roots[order], return_index=True)
    winner = np.sort(order[first])
    cluster_of_root = {int(roots[w]): k for k, w in enumerate(winner)}
    cluster = np.asarray([cluster_of_root[int(r)] for r in roots], np.int64)
    n_merged = len(winner)

    spans = np.zeros(n_merged, np.int64)
    if n:
        pairs_cp = np.unique(np.column_stack([cluster, pointing]), axis=0)
        spans = np.bincount(pairs_cp[:, 0], minlength=n_merged)
    has_primary = np.zeros(n_merged, bool)
    has_primary[cluster[is_primary]] = True
    n_absorbed = int(np.sum(~is_primary & has_primary[cluster]))
    win_ids = gaia[winner]
    win_ids = win_ids[win_ids != MISSING_GAIA_ID]
    n_dup = int(len(win_ids) - len(np.unique(win_ids)))
    if n_dup:
        raise DoubleCountingError(
            f"{n_dup} gaia_dr3_source_id value(s) survive more than once after "
            f"{UNION_TARGETS_BY_POINTING} of {surveys}"
        )
    win_primary = is_primary[winner]
    provenance = MergeProvenance(
        pointing_group_id=pointing_group_id,
        policy=UNION_TARGETS_BY_POINTING,
        input_surveys=list(surveys),
        input_sha256s=[t.sha256 for t in tables],
        n_raw_targets=n,
        n_merged_targets=n_merged,
        n_dedup_gaia_id=n_dedup_gaia,
        n_dedup_angular_fallback=n_dedup_angular,
        n_multi_beam_resolved=int(np.sum(spans > 1)),
        angular_fallback_arcsec=tol_arcsec,
        n_raw_by_survey={t.survey_id: len(t) for t in tables},
        n_merged_by_role={
            "primary": int(win_primary.sum()),
            "background": int((~win_primary).sum()),
        },
        n_background_absorbed_by_primary=n_absorbed,
        n_angular_links_refused=n_refused,
        n_duplicate_gaia_ids_post_merge=0,
        collision_rule=COLLISION_RULE,
    )
    return MergedTargets(
        surveys=surveys,
        roles=tuple(t.role for t in tables),
        survey_index=survey_index,
        names=names,
        gaia_dr3_source_id=gaia,
        ra_deg=ra,
        dec_deg=dec,
        distance=dist * u.pc,
        pointing_index=pointing,
        theta=theta * u.arcmin,
        cluster=cluster,
        winner=winner,
        provenance=provenance,
    )


# --------------------------------------------------------------------- catalogs
@dataclass(frozen=True)
class TargetTable:
    """Survey targets with Galactic Cartesian positions relative to Earth."""

    names: np.ndarray
    distance: u.Quantity  # (N,) pc
    xyz: u.Quantity  # (N, 3) pc; x toward Galactic centre, z toward NGP
    dist_source: np.ndarray
    pointing_group_id: str
    data_tier: str
    catalog_sha256: str
    ra_deg: np.ndarray | None = None
    dec_deg: np.ndarray | None = None
    gaia_dr3_source_id: np.ndarray | None = None
    gaia_dr4_source_id: np.ndarray | None = None
    n_quarantined_extragalactic: int = 0

    def __len__(self) -> int:
        return len(self.names)

    @classmethod
    def from_arrays(
        cls,
        names: Sequence[str],
        xyz: u.Quantity,
        pointing_group_id: str = "synthetic",
        data_tier: str = "synthetic_proxy",
    ) -> TargetTable:
        """Build a table directly from Cartesian positions (tests / synthetic studies)."""
        xyz = u.Quantity(xyz).to(u.pc).reshape(-1, 3)
        return cls(
            names=np.asarray(list(names), dtype=object),
            distance=np.linalg.norm(xyz.value, axis=1) * u.pc,
            xyz=xyz,
            dist_source=np.full(len(xyz), "synthetic", dtype=object),
            pointing_group_id=pointing_group_id,
            data_tier=data_tier,
            catalog_sha256="",
        )

    def with_distance(self, index: int, distance: u.Quantity, source: str) -> TargetTable:
        """Copy with one target moved along its line of sight to ``distance`` (adversary toggles)."""
        d_old = float(self.distance[index].to_value(u.pc))
        d_new = float(u.Quantity(distance).to_value(u.pc))
        if d_old <= 0 or d_new <= 0:
            raise ValueError("distances must be positive")
        xyz = self.xyz.to_value(u.pc).copy()
        xyz[index] *= d_new / d_old
        dist = self.distance.to_value(u.pc).copy()
        dist[index] = d_new
        src = self.dist_source.copy()
        src[index] = source
        return replace(self, xyz=xyz * u.pc, distance=dist * u.pc, dist_source=src)

    @classmethod
    def empty(cls) -> TargetTable:
        return cls.from_arrays([], np.zeros((0, 3)) * u.pc)


def verify_catalog_checksum(survey: Survey, root: Path) -> Path:
    if survey.catalog_path is None:
        raise ProvenanceError(f"Survey {survey.id!r} has no catalog")
    path = root / survey.catalog_path
    if not path.is_file():
        raise ProvenanceError(f"Catalog {path} missing (run scripts/fetch_bl_692.py)")
    actual = sha256_file(path)
    if actual != survey.catalog_sha256:
        raise ProvenanceError(
            f"Catalog checksum mismatch for {survey.id!r}: pinned {survey.catalog_sha256}, "
            f"file {actual}"
        )
    return path


_GAIA_STR_RE = re.compile(r"^[1-9][0-9]{0,18}$")


def _parse_optional_gaia_column(df: pd.DataFrame, col: str, path: Path) -> np.ndarray | None:
    if col not in df.columns:
        return None
    out: list[str | None] = []
    for raw in df[col]:
        if raw is None or (isinstance(raw, float) and math.isnan(raw)):
            out.append(None)
            continue
        s = str(raw).strip()
        if not s or s.lower() == "nan":
            out.append(None)
            continue
        if not _GAIA_STR_RE.match(s):
            raise SchemaValidationError(
                f"{path}: invalid {col} value {s!r} (expected decimal Gaia id)"
            )
        out.append(s)
    return np.asarray(out, dtype=object)


def load_targets(survey: Survey, root: Path) -> TargetTable:
    path = verify_catalog_checksum(survey, root)
    df = pd.read_csv(path, dtype={"gaia_dr3_source_id": str, "gaia_dr4_source_id": str})
    missing = [c for c in CATALOG_REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaValidationError(f"{path}: missing columns {missing}")
    if len(df) != survey.n_targets:
        raise ProvenanceError(f"{path}: {len(df)} rows but survey declares {survey.n_targets}")
    if df["target_name"].duplicated().any():
        raise SchemaValidationError(f"{path}: duplicate target_name rows")
    groups = set(df["pointing_group_id"].astype(str))
    if groups != {survey.pointing_group_id}:
        raise ProvenanceError(f"{path}: pointing_group_id {groups} != {survey.pointing_group_id}")
    tiers = set(df["data_tier"].astype(str))
    if tiers != {survey.data_tier}:
        raise ProvenanceError(f"{path}: row data_tier {tiers} != survey tier {survey.data_tier}")
    dist = pd.to_numeric(df["dist_pc"], errors="coerce").to_numpy(dtype=float)
    if not np.all(np.isfinite(dist) & (dist > 0)):
        raise SchemaValidationError(f"{path}: dist_pc must be finite and positive for all rows")

    # v0.5.0-R3: Extragalactic distance & source-class quarantine before expansion kernels.
    ceiling = float(survey.domain_quarantine_max_pc)
    status_col = (
        "domain_status"
        if "domain_status" in df.columns
        else ("domain_quarantine" if "domain_quarantine" in df.columns else None)
    )
    has_class = "source_class" in df.columns
    keep_mask = np.ones(len(df), dtype=bool)
    n_quarantined = 0
    for idx in range(len(df)):
        row_status = (
            str(df.iloc[idx][status_col]).strip()
            if status_col is not None and pd.notna(df.iloc[idx][status_col])
            else "galactic_stellar"
        )
        if row_status not in ("galactic_stellar", "extragalactic_quarantined"):
            raise SchemaValidationError(
                f"{path}: row {df.iloc[idx]['target_name']!r} has invalid domain_status "
                f"{row_status!r}"
            )
        src_cls = (
            str(df.iloc[idx]["source_class"]).strip()
            if has_class and pd.notna(df.iloc[idx]["source_class"])
            else "star"
        )
        is_extra = dist[idx] > ceiling or is_extragalactic_source_class(src_cls)
        if row_status == "extragalactic_quarantined":
            keep_mask[idx] = False
            n_quarantined += 1
        elif is_extra:
            raise SchemaValidationError(
                f"{path}: target {df.iloc[idx]['target_name']!r} (dist_pc={dist[idx]:.2f} pc, "
                f"source_class={src_cls!r}) violates Galactic domain ceiling {ceiling:.1f} pc; "
                "extragalactic targets must be quarantined before entering inference (v0.5.0-R3)"
            )
    if n_quarantined > 0:
        df = df.loc[keep_mask].reset_index(drop=True)
        dist = dist[keep_mask]

    gaia_dr3 = _parse_optional_gaia_column(df, "gaia_dr3_source_id", path)
    gaia_dr4 = _parse_optional_gaia_column(df, "gaia_dr4_source_id", path)
    if len(df) == 0:
        return TargetTable(
            names=np.zeros(0, dtype=object),
            distance=np.zeros(0, dtype=float) * u.pc,
            xyz=np.zeros((0, 3), dtype=float) * u.pc,
            dist_source=np.zeros(0, dtype=object),
            pointing_group_id=survey.pointing_group_id,
            data_tier=survey.data_tier,
            catalog_sha256=survey.catalog_sha256 or "",
            ra_deg=np.zeros(0, dtype=float),
            dec_deg=np.zeros(0, dtype=float),
            gaia_dr3_source_id=gaia_dr3,
            gaia_dr4_source_id=gaia_dr4,
            n_quarantined_extragalactic=n_quarantined,
        )

    coord = SkyCoord(
        ra=df["ra_deg"].to_numpy(dtype=float) * u.deg,
        dec=df["dec_deg"].to_numpy(dtype=float) * u.deg,
        distance=dist * u.pc,
        frame="icrs",
    ).galactic
    cart = coord.cartesian
    xyz = np.column_stack([cart.x.to_value(u.pc), cart.y.to_value(u.pc), cart.z.to_value(u.pc)])
    return TargetTable(
        names=df["target_name"].to_numpy(dtype=object),
        distance=dist * u.pc,
        xyz=xyz * u.pc,
        dist_source=df["dist_source"].to_numpy(dtype=object),
        pointing_group_id=survey.pointing_group_id,
        data_tier=survey.data_tier,
        catalog_sha256=survey.catalog_sha256 or "",
        ra_deg=df["ra_deg"].to_numpy(dtype=float),
        dec_deg=df["dec_deg"].to_numpy(dtype=float),
        gaia_dr3_source_id=gaia_dr3,
        gaia_dr4_source_id=gaia_dr4,
        n_quarantined_extragalactic=n_quarantined,
    )


def _canonical_sha256(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=True).encode()).hexdigest()


# ------------------------------------------- background-field summary (v0.2.1)
def primary_sightings(survey: Survey, root: Path) -> SightingTable:
    """The checksum-verified primary target list as on-axis sightings (one beam per target).

    Gaia DR3 ids are read as text and converted to exact integers: parsing the column as
    float64 would corrupt 64-bit ids above 2^53.
    """
    path = verify_catalog_checksum(survey, root)
    df = pd.read_csv(path, dtype={"gaia_dr3_source_id": str})
    missing = [c for c in CATALOG_REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaValidationError(f"{path}: missing columns {missing}")
    raw = df["gaia_dr3_source_id"] if "gaia_dr3_source_id" in df.columns else [None] * len(df)
    ids = np.array(
        [int(x) if isinstance(x, str) and x.strip() else MISSING_GAIA_ID for x in raw], np.int64
    )
    return SightingTable(
        survey_id=survey.id,
        role="primary",
        sha256=survey.catalog_sha256 or "",
        names=df["target_name"].to_numpy(dtype=object),
        gaia_dr3_source_id=ids,
        ra_deg=df["ra_deg"].to_numpy(dtype=float),
        dec_deg=df["dec_deg"].to_numpy(dtype=float),
        distance=pd.to_numeric(df["dist_pc"], errors="coerce").to_numpy(dtype=float) * u.pc,
        pointing_index=np.arange(len(df), dtype=np.int64),
        theta=np.zeros(len(df)) * u.arcmin,
    )


# ------------------------------------ pointing-correction overlay (ruling v0.2.1-R5)
CATALOG_COORD_TOLERANCE_DEG = 1e-9  # overlay catalog_* values are verbatim catalog values


@dataclass(frozen=True)
class PointingOverlay:
    """SHA-256-verified pointing corrections for one locked primary catalog.

    Non-destructive: :meth:`apply` returns a copy of the primary sightings in which the
    corrected targets carry their J2000 truth position. The catalog file is never written,
    and the returned table keeps the catalog's SHA-256 (the overlay has its own).
    """

    path: str
    sha256: str
    record: PointingCorrectionsFile

    @property
    def target_names(self) -> list[str]:
        return [c.target_name for c in self.record.pointing_corrections]

    def _rows(self, primary: SightingTable) -> list[tuple[int, object]]:
        """(pointing index, correction) pairs, after checking the overlay fits ``primary``."""
        rec = self.record
        if primary.role != "primary":
            raise SchemaValidationError("pointing corrections apply to a primary target list")
        if primary.sha256 != rec.locked_catalog.sha256:
            raise ProvenanceError(
                f"{self.path} corrects catalog {rec.locked_catalog.sha256[:12]}..., not the "
                f"primary list {primary.sha256[:12]}... it was applied to"
            )
        index = {str(n): i for i, n in enumerate(primary.names)}
        rows = []
        for c in rec.pointing_corrections:
            i = index.get(c.target_name)
            if i is None:
                raise ProvenanceError(f"{self.path}: {c.target_name!r} is not a catalog target")
            if (
                abs(float(primary.ra_deg[i]) - c.catalog_ra_deg) > CATALOG_COORD_TOLERANCE_DEG
                or abs(float(primary.dec_deg[i]) - c.catalog_dec_deg) > CATALOG_COORD_TOLERANCE_DEG
            ):
                raise ProvenanceError(
                    f"{self.path}: {c.target_name} catalog coordinates "
                    f"({primary.ra_deg[i]}, {primary.dec_deg[i]}) differ from the recorded "
                    f"({c.catalog_ra_deg}, {c.catalog_dec_deg}); was the overlay already applied?"
                )
            want = MISSING_GAIA_ID if c.gaia_dr3_source_id is None else int(c.gaia_dr3_source_id)
            if int(primary.gaia_dr3_source_id[i]) != want:
                raise ProvenanceError(
                    f"{self.path}: {c.target_name} gaia_dr3_source_id disagrees with the catalog"
                )
            rows.append((i, c))
        return rows

    def apply(self, primary: SightingTable) -> SightingTable:
        """Primary sightings with the corrected J2000 positions (every other row unchanged)."""
        ra, dec = np.array(primary.ra_deg, float), np.array(primary.dec_deg, float)
        for i, c in self._rows(primary):
            ra[i], dec[i] = c.true_ra_deg, c.true_dec_deg
        return replace(primary, ra_deg=ra, dec_deg=dec)

    def corrected_pointings(
        self, primary: SightingTable, cone_receipts: Mapping[int, Mapping] | None = None
    ) -> list[dict]:
        """``CorrectedPointing`` rows of the artifact, in catalog (pointing-index) order.

        ``primary`` is the UNCORRECTED catalog table. ``cone_receipts`` maps a pointing index
        to its cone cache manifest entry (live runs); rehearsals have none.
        """
        out = []
        for i, c in sorted(self._rows(primary), key=lambda r: r[0]):
            row = {
                "target_name": c.target_name,
                "pointing_index": int(i),
                "catalog_ra_deg": c.catalog_ra_deg,
                "catalog_dec_deg": c.catalog_dec_deg,
                "cone_ra_deg": c.true_ra_deg,
                "cone_dec_deg": c.true_dec_deg,
                "truth_source": c.truth_source,
            }
            entry = (cone_receipts or {}).get(int(i))
            if entry is not None:
                row.update({k: entry.get(k) for k in ("adql_sha256", "fetched_at_utc")})
                row["code_git_sha"] = entry.get("code_git_sha")
            out.append(row)
        return out

    def summary_meta(
        self, primary: SightingTable, cone_receipts: Mapping[int, Mapping] | None = None
    ) -> dict:
        """The ``BackgroundSummaryFile`` keys that record this overlay."""
        rows = self.corrected_pointings(primary, cone_receipts)
        return {
            "pointing_corrections_path": self.path,
            "pointing_corrections_sha256": self.sha256,
            "n_corrected_pointings": len(rows),
            "corrected_target_names": [r["target_name"] for r in rows],
            "corrected_pointings": rows,
        }


def load_pointing_overlay(
    root: Path, rel_path: str, expected_sha256: str | None = None
) -> PointingOverlay:
    """Load a pointing-correction overlay; a pinned SHA-256 that does not match is an error."""
    path = root / rel_path
    if not path.is_file():
        raise ProvenanceError(f"pointing corrections {rel_path} missing")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and sha != expected_sha256:
        raise ProvenanceError(f"{rel_path}: sha256 {sha} != pinned {expected_sha256}")
    doc = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise SchemaValidationError(f"{rel_path}: expected a YAML mapping")
    return PointingOverlay(rel_path, sha, PointingCorrectionsFile.model_validate(doc))


def survey_pointing_overlay(survey: Survey, root: Path) -> PointingOverlay | None:
    """The overlay an extension survey pins (verified against the pin), or None."""
    if survey.pointing_corrections_path is None:
        return None
    return load_pointing_overlay(
        root, survey.pointing_corrections_path, survey.pointing_corrections_sha256
    )


@dataclass(frozen=True)
class LoadedCosmicTable3Claim:
    """Verified VLA COSMIC Table 3 catalog-integrity adversary claim (v0.4.1)."""

    rel_path: str
    sha256: str
    record: CosmicTable3ClaimFile


def load_cosmic_table3_claim(
    root: Path, rel_path: str = COSMIC_TABLE3_CLAIM_PATH
) -> LoadedCosmicTable3Claim:
    """Load and schema-validate the VLA COSMIC Table 3 adversary claim offline."""
    path = root / rel_path
    if not path.is_file():
        raise ProvenanceError(f"adversary claim {rel_path} missing")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    doc = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise SchemaValidationError(f"{rel_path}: expected a YAML mapping")
    return LoadedCosmicTable3Claim(rel_path, sha, CosmicTable3ClaimFile.model_validate(doc))


def pointing_unit_vectors(ra_deg: np.ndarray, dec_deg: np.ndarray) -> np.ndarray:
    """Galactic Cartesian unit vectors of ICRS directions (same frame as ``TargetTable.xyz``)."""
    cart = SkyCoord(
        ra=np.asarray(ra_deg, float) * u.deg, dec=np.asarray(dec_deg, float) * u.deg, frame="icrs"
    ).galactic.cartesian
    return np.column_stack([cart.x.value, cart.y.value, cart.z.value]).astype(float)


def survey_f_min(survey: Survey) -> u.Quantity:
    """Narrowband minimum detectable flux of a radio survey's declared radiometer."""
    rs = survey.radio_sensitivity
    if rs is None:
        raise SchemaValidationError(f"{survey.id} has no radio_sensitivity")
    return radio.min_detectable_flux(
        radio.Radiometer(
            rs.sefd, rs.snr_threshold, rs.channel_bandwidth, rs.integration_time, rs.n_pol
        )
    )


def build_background_summary(
    merged: MergedTargets,
    *,
    primary: SightingTable,
    sky_ra_deg: np.ndarray,
    sky_dec_deg: np.ndarray,
    distance_method: np.ndarray,
    f_min: u.Quantity,
    beam_fwhm: u.Quantity,
    cuts: Mapping[str, float],
    meta: Mapping[str, object],
    rng_seed: int,
    n_validation: int = 1000,
    binning: radio.ShellBinning = radio.DEFAULT_SHELL_BINNING,
    suspected_unmatched_primary: Sequence[dict] = (),
) -> dict:
    """Assemble the compact background-field artifact from a star-level merge (pure).

    ``merged`` must be ``union_targets_by_pointing([primary, background])``. Per-raw-row
    inputs (same order as the merge's concatenated rows): ``sky_ra_deg`` / ``sky_dec_deg``
    are the source-catalog-epoch coordinates that define each sighting's ``theta``;
    ``distance_method`` names how its distance was obtained. Primary-matched background
    sightings are removed by the merge BEFORE shell binning, so no primary star is counted
    in a shell. The validation sample is drawn with ``SeedSequence([rng_seed, 0x42474B])``.
    The returned dict is sealed (``content_sha256``) but not schema-validated: callers
    validate with ``BackgroundSummaryFile`` once provenance is final (a live run's receipt
    may legitimately be dirty or incomplete, and is then simply not promotable).
    """
    if len(merged.surveys) != 2 or merged.roles != ("primary", "background"):
        raise SchemaValidationError("background summary needs a [primary, background] merge")
    if merged.surveys[0] != primary.survey_id:
        raise ProvenanceError("merge was not computed against the given primary catalog")
    n_raw = len(merged.cluster)
    if any(np.size(c) != n_raw for c in (sky_ra_deg, sky_dec_deg, distance_method)):
        raise SchemaValidationError("per-row inputs must match the merge's raw rows")
    win = merged.winner
    bg_rows = win[merged.winner_role == "background"]
    theta = merged.theta.to_value(u.arcmin)
    dist = merged.distance.to_value(u.pc)
    gaia = merged.gaia_dr3_source_id
    if np.any(gaia[bg_rows] == MISSING_GAIA_ID):
        raise ProvenanceError("background stars must carry a canonical gaia_dr3_source_id")
    binned = radio.bin_background_stars(
        merged.pointing_index[bg_rows],
        dist[bg_rows] * u.pc,
        theta[bg_rows] * u.arcmin,
        f_min,
        binning,
        beam_fwhm,
    )
    cells = {
        k: binned.cells[:, i].tolist()
        for i, k in enumerate(("pointing_index", "distance_bin", "eirp_min_bin", "count"))
    }
    eirp = binned.eirp_min.to_value(u.W)
    method = np.asarray(distance_method, dtype=object)

    n_req = int(n_validation)
    rng = np.random.default_rng(np.random.SeedSequence([int(rng_seed), 0x42474B]))
    pick = np.sort(rng.choice(len(bg_rows), size=min(n_req, len(bg_rows)), replace=False))
    sample = [
        {
            "gaia_dr3_source_id": str(int(gaia[r])),  # v0.2.1-R4: string, never a number
            "ra_deg": float(sky_ra_deg[r]),
            "dec_deg": float(sky_dec_deg[r]),
            "ra_match_deg": float(merged.ra_deg[r]),
            "dec_match_deg": float(merged.dec_deg[r]),
            "pointing_index": int(merged.pointing_index[r]),
            "theta_arcmin": float(theta[r]),
            "distance_pc": float(dist[r]),
            "distance_method": str(method[r]),
            "eirp_min_w": float(eirp[i]),
            "distance_bin": int(binned.distance_bin[i]),
            "eirp_min_bin": int(binned.eirp_min_bin[i]),
        }
        for i, r in ((int(i), int(bg_rows[i])) for i in pick)
    ]

    role = merged.row_role
    absorbed = [
        int(r)
        for r in merged.absorbed_rows()
        if role[r] == "background" and role[win[merged.cluster[r]]] == "primary"
    ]
    matched = []
    if absorbed:
        a = np.asarray(absorbed)
        w = win[merged.cluster[a]]
        sep = (
            SkyCoord(merged.ra_deg[a] * u.deg, merged.dec_deg[a] * u.deg)
            .separation(SkyCoord(merged.ra_deg[w] * u.deg, merged.dec_deg[w] * u.deg))
            .to_value(u.arcsec)
        )
        for r, wr, s in zip(a.tolist(), w.tolist(), sep.tolist(), strict=True):
            by_id = gaia[r] != MISSING_GAIA_ID and gaia[r] == gaia[wr]
            matched.append(
                {
                    "gaia_dr3_source_id": str(int(gaia[r])),
                    "primary_target_name": str(merged.names[wr]),
                    "match": "gaia_dr3_source_id" if by_id else "angular_fallback",
                    "pointing_index": int(merged.pointing_index[r]),
                    "theta_arcmin": float(theta[r]),
                    "separation_arcsec": float(s),
                }
            )
    prov = merged.provenance
    by_method = {
        m: int(np.sum(method[bg_rows] == m))
        for m in ("gaia_dr3_inverse_parallax", "bailer_jones_2021_geo")
    }
    doc: dict = {
        "schema_version": 1,
        **dict(meta),
        "n_pointings": len(primary),
        "beam_fwhm_arcmin": float(beam_fwhm.to_value(u.arcmin)),
        "cone_radius_arcmin": float(beam_fwhm.to_value(u.arcmin)) / 2.0,
        "f_min_w_m2": float(f_min.to_value(u.W / u.m**2)),
        "primary_catalog_sha256": primary.sha256,
        "parent_survey_id": primary.survey_id,
        "pointing_group_id": prov.pointing_group_id,
        "distance_cuts": {
            **dict(cuts),
            "n_background_stars": len(bg_rows),
            "n_background_inverse_parallax": by_method["gaia_dr3_inverse_parallax"],
            "n_background_bailer_jones_geo": by_method["bailer_jones_2021_geo"],
        },
        "merge_provenance": prov.model_dump(),
        "dedup_audit": {
            "n_primary_targets": len(primary),
            "n_primary_with_gaia_id": int(np.sum(primary.gaia_dr3_source_id != MISSING_GAIA_ID)),
            "n_background_sightings_matched_to_primary_gaia_id": sum(
                m["match"] == "gaia_dr3_source_id" for m in matched
            ),
            "n_background_sightings_matched_to_primary_angular": sum(
                m["match"] == "angular_fallback" for m in matched
            ),
            "n_duplicate_gaia_ids_vs_primary": len(
                np.intersect1d(
                    gaia[bg_rows],
                    primary.gaia_dr3_source_id[primary.gaia_dr3_source_id != MISSING_GAIA_ID],
                )
            ),
            "n_duplicate_gaia_ids_within_background": len(bg_rows) - len(np.unique(gaia[bg_rows])),
            "angular_fallback_arcsec": prov.angular_fallback_arcsec,
            "angular_match_epoch": str(meta.get("angular_match_epoch", "J2000.0")),
            "n_suspected_unmatched_primary": len(suspected_unmatched_primary),
            "suspected_unmatched_primary": list(suspected_unmatched_primary),
        },
        "shells": {
            "binning": binning.as_dict(),
            "pointing_names": [str(x) for x in primary.names],
            **cells,
            "n_cells": len(cells["count"]),
            "n_stars": len(bg_rows),
            "cells_sha256": _canonical_sha256(cells),
        },
        "validation_sample": {
            "rng_seed": int(rng_seed),
            "n_background_requested": n_req,
            "selection": (
                "numpy Generator(SeedSequence([rng_seed, 0x42474B])).choice without "
                "replacement over the de-duplicated background stars in merge order, plus "
                "every background sighting absorbed by a primary target"
            ),
            "background": sample,
            "primary_matched": matched,
        },
        "spatial_correlation_assumption": radio.SHELL_CORRELATION_ASSUMPTION,
    }
    doc.pop("angular_match_epoch", None)
    return seal_background_summary(doc)


def seal_background_summary(doc: Mapping) -> dict:
    """Return ``doc`` with ``content_sha256`` (re)computed over everything else."""
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return {**body, "content_sha256": _canonical_sha256(body)}


def background_summary_bytes(doc: Mapping) -> bytes:
    """Canonical on-disk serialisation (compact separators; the 5 MB budget is for these bytes)."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def write_background_summary(doc: Mapping, path: Path) -> tuple[str, int]:
    """Write a summary artifact; refuses a file at or above the 5 MB compactness budget."""
    raw = background_summary_bytes(doc)
    if len(raw) >= BACKGROUND_SUMMARY_MAX_BYTES:
        raise ProvenanceError(
            f"background summary is {len(raw)} bytes (>= {BACKGROUND_SUMMARY_MAX_BYTES}); "
            "coarsen the shell bins or shrink the validation sample"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), len(raw)


@dataclass(frozen=True)
class BackgroundField:
    """Verified background-field summary of one extension survey, ready for the engine."""

    survey_id: str
    parent_survey_id: str
    path: str
    file_sha256: str
    record: BackgroundSummaryFile
    shells: radio.BackgroundShells
    detail: str
    # Ruling v0.2.1-R5: the overlay the survey pins (None when it pins none). Whether the
    # ARTIFACT was built with it is `record.pointing_corrections_sha256`.
    pointing_overlay: PointingOverlay | None = None

    @property
    def merge_provenance(self) -> MergeProvenance:
        return self.record.merge_provenance

    def pointing_corrections(self) -> dict:
        """Overlay state: what the survey pins against what this artifact was built with.

        ``uncorrected`` pointings are overlay entries whose cone in this artifact is still
        centred on the locked catalog's (wrong) coordinates.
        """
        r, ov = self.record, self.pointing_overlay
        pinned = ov.target_names if ov else []
        applied = set(r.corrected_target_names)
        uncorrected = [n for n in pinned if n not in applied]
        return {
            "pointing_corrections_path": ov.path if ov else None,
            "pointing_corrections_sha256": ov.sha256 if ov else None,
            "claim_id": ov.record.id if ov else None,
            "ruling": ov.record.ruling if ov else None,
            "locked_catalog_path": r.primary_catalog_path,
            "locked_catalog_sha256": r.primary_catalog_sha256,
            "locked_catalog_modified": False,
            "n_pinned_corrections": len(pinned),
            "artifact_built_with_overlay": r.pointing_corrections_sha256 is not None,
            "n_corrected_pointings": r.n_corrected_pointings,
            "corrected_target_names": list(r.corrected_target_names),
            "corrected_pointings": [c.model_dump() for c in r.corrected_pointings],
            "n_uncorrected_pointings": len(uncorrected),
            "uncorrected_target_names": uncorrected,
        }

    def summary(self) -> dict:
        r = self.record
        return {
            "id": r.id,
            "survey_id": self.survey_id,
            "parent_survey_id": self.parent_survey_id,
            "path": self.path,
            "file_sha256": self.file_sha256,
            "content_sha256": r.content_sha256,
            "data_tier": r.data_tier,
            "code_git_sha": r.code_git_sha,
            "fetched_at_utc": r.fetched_at_utc,
            "query_window_utc": list(r.query_window_utc),
            "assembled_at_utc": r.assembled_at_utc,
            "cone_cache_manifest_sha256": r.cone_cache_manifest_sha256,
            "cone_cache_code_git_shas": list(r.cone_cache_code_git_shas),
            "source_service": r.source_service,
            "n_pointings": r.n_pointings,
            "n_background_stars": r.shells.n_stars,
            "n_cells": r.shells.n_cells,
            "beam_fwhm_arcmin": r.beam_fwhm_arcmin,
            "cone_radius_arcmin": r.cone_radius_arcmin,
            "distance_cuts": r.distance_cuts.model_dump(),
            "merge_provenance": r.merge_provenance.model_dump(),
            "dedup_audit": self.dedup_counts(),
            "pointing_corrections": self.pointing_corrections(),
            "scope": self.scope(),
            "methodology_note": r.methodology_note,
        }

    def dedup_counts(self) -> dict:
        """De-duplication counters of the artifact (ruling v0.2.1-R3: reported, never hidden).

        ``n_suspected_unmatched_primary`` counts review ROWS; one star beside two primaries
        (e.g. a visual binary published as two targets) is listed twice, so the number of
        distinct stars still sitting in the shells is reported separately.
        """
        da = self.record.dedup_audit
        rows = da.suspected_unmatched_primary
        return {
            **{k: v for k, v in da.model_dump().items() if k != "suspected_unmatched_primary"},
            "n_primary_without_gaia_id": da.n_primary_targets - da.n_primary_with_gaia_id,
            "n_suspected_unmatched_primary_stars": len({r.gaia_dr3_source_id for r in rows}),
            "n_primaries_with_a_suspected_counterpart": len({r.primary_target_name for r in rows}),
            # A primary that already absorbed a Gaia sighting and still has a suspected star
            # beside it has a SECOND nearby Gaia source (typically a resolved companion);
            # one that absorbed nothing is the likelier case of a primary counted twice.
            "n_suspected_primaries_that_absorbed_a_sighting": len(
                {r.primary_target_name for r in rows} & self.absorbing_primaries()
            ),
            "n_suspected_primaries_that_absorbed_nothing": len(
                {r.primary_target_name for r in rows} - self.absorbing_primaries()
            ),
            "suspected_unmatched_primary_policy": SUSPECTED_PRIMARY_POLICY,
        }

    def absorbing_primaries(self) -> set[str]:
        """Primaries that absorbed at least one background sighting (Gaia id or 3 arcsec)."""
        return {m.primary_target_name for m in self.record.validation_sample.primary_matched}

    def scope(self) -> dict:
        """What was retrieved here, beside the published catalogue whose method it follows."""
        r = self.record
        return {
            "retrieved": {
                "survey_id": self.survey_id,
                "data_tier": r.data_tier,
                "pointings": (
                    f"{r.n_pointings} Enriquez et al. (2017) GBT L-band pointings "
                    f"({r.primary_catalog_path})"
                ),
                "n_pointings": r.n_pointings,
                "n_background_stars": r.shells.n_stars,
                "gaia_release": "Gaia DR3",
                "distances": (
                    f"inverse parallax for parallax_over_error >= "
                    f"{r.distance_cuts.inverse_parallax_min_snr:g} "
                    f"({r.distance_cuts.n_background_inverse_parallax} stars); Bailer-Jones et al. "
                    f"(2021) geometric distances above "
                    f"{r.distance_cuts.bailer_jones_min_snr_exclusive:g} "
                    f"({r.distance_cuts.n_background_bailer_jones_geo} stars); d <= "
                    f"{r.distance_cuts.d_max_pc:g} pc"
                ),
                "selection": (
                    f"inside the {r.beam_fwhm_arcmin:g} arcmin FWHM beam (cone radius "
                    f"{r.cone_radius_arcmin:g} arcmin = FWHM / 2)"
                ),
                "source_service": r.source_service,
            },
            "published": dict(PUBLISHED_BACKGROUND_SCOPE),
            "comparable": False,
            "statement": (
                f"N_bg = {r.shells.n_stars:,} background stars retrieved over {r.n_pointings} "
                "Enriquez et al. (2017) GBT L-band pointings with Gaia DR3. Wlodarczyk-Sroka et al. "
                f"(2020) report {PUBLISHED_BACKGROUND_SCOPE['n_stars_total']:,} stars over "
                f"{PUBLISHED_BACKGROUND_SCOPE['n_pointings']:,} Price et al. (2020) multi-band "
                "pointings with Gaia DR2: a different pointing set, receiver set and Gaia release, "
                "so the two counts are not expected to agree. This artifact reproduces the method, "
                "not the catalogue."
            ),
        }

    def suspected_star_cells(self) -> dict[str, tuple[int, int, int]]:
        """Shell cell ``(pointing, distance_bin, eirp_min_bin)`` of each suspected star."""
        r = self.record
        f_q = r.f_min_w_m2 * u.W / u.m**2
        fwhm = r.beam_fwhm_arcmin * u.arcmin
        b = self.shells.binning
        cells = {}
        for sp in r.dedup_audit.suspected_unmatched_primary:
            eirp = radio.min_detectable_eirp_off_axis(
                sp.distance_pc * u.pc, sp.theta_arcmin * u.arcmin, f_q, fwhm
            )
            cells[sp.gaia_dr3_source_id] = (
                sp.pointing_index,
                int(b.distance_bin(sp.distance_pc * u.pc)[0]),
                int(b.eirp_bin(eirp)[0]),
            )
        return cells

    def shells_excluding_suspected(self) -> radio.BackgroundShells:
        """DIAGNOSTIC view: the shells without the suspected unmatched primaries.

        Never used for a likelihood that enters a headline: ruling v0.2.1-R3 keeps every
        suspected star in the promoted shells. This view exists only so a result can be
        reported with and without them, bounding the effect of a primary being counted
        twice (once on-axis, once here).
        """
        sh = self.shells
        drop: dict[tuple[int, int, int], int] = {}
        for cell in self.suspected_star_cells().values():
            drop[cell] = drop.get(cell, 0) + 1
        count = sh.count.copy()
        keys = zip(
            sh.pointing_index.tolist(),
            sh.distance_bin.tolist(),
            sh.eirp_min_bin.tolist(),
            strict=True,
        )
        for i, key in enumerate(keys):
            if key in drop:
                count[i] -= drop.pop(key)
        if drop or np.any(count < 0):
            raise ProvenanceError("suspected unmatched primaries do not address stored shell cells")
        keep = count > 0
        return replace(
            sh,
            pointing_index=sh.pointing_index[keep],
            distance_bin=sh.distance_bin[keep],
            eirp_min_bin=sh.eirp_min_bin[keep],
            count=count[keep],
        )


# Ruling v0.2.1-R3, stated once and surfaced wherever the count is shown.
SUSPECTED_PRIMARY_POLICY = (
    "listed for review and kept in the shells, never removed (ruling v0.2.1-R3): the only "
    "de-duplication keys are the Gaia DR3 source_id and, when an id is missing, a 3 arcsec "
    "match at J2000. A suspected star that really is its primary is counted twice in a merged "
    "run (once on-axis as the primary, once off-axis in a shell)"
)
# Scope of the published catalogue whose METHOD the background field reproduces. Every
# entry was checked against the paper text (arXiv:2006.09756v2) on 2026-11-27 except the
# one flagged `verified_against_paper: False`.
PUBLISHED_BACKGROUND_SCOPE: dict = {
    "citation": "Wlodarczyk-Sroka, Garrett & Siemion 2020, MNRAS 498, 5720 (arXiv:2006.09756)",
    "data_tier": "published_catalog",
    "pointings": (
        "1,327 Price et al. (2020) primary targets: 882 with GBT L-band, 1,005 with GBT S-band, "
        "189 with Parkes 10 cm"
    ),
    "n_pointings": 1327,
    "n_stars_total": 288315,
    "n_stars_gbt_l_plus_s_band": {
        "value": 249990,
        "verified_against_paper": True,
        "source": "Table 2, WG&S GBT cumulative N at EIRP_min <= 1e18 W",
    },
    "n_stars_gbt_l_band": {
        "value": 251983,
        "verified_against_paper": False,
        "source": (
            "v0.2.1b planning brief; not stated in the paper text, whose Table 2 gives 249,990 "
            "stars for GBT L- and S-band together"
        ),
    },
    "gaia_release": "Gaia DR2",
    "distances": "Bailer-Jones et al. (2018) geometric distances, d < 10 kpc",
    "selection": (
        "inside the primary-beam FWHM of each receiver (GBT L-band 8.4 arcmin, GBT S-band "
        "5.5 arcmin, Parkes 10 cm 6.4 arcmin)"
    ),
}


def _overlay_primaries(
    rec: BackgroundSummaryFile, prim: SightingTable, overlay: PointingOverlay | None
) -> SightingTable:
    """Beam centres the summary was built with: the catalog, plus the overlay it records.

    A summary that records corrected pointings must record exactly the overlay the survey
    pins, applied to exactly its entries, with the cone centres the overlay states and (for
    cones that came from the archive) the ADQL of a query at those centres.
    """
    if overlay is not None:
        overlay.corrected_pointings(prim)  # the pinned overlay must fit the locked catalog
    if rec.pointing_corrections_sha256 is None:
        if overlay is not None and rec.data_tier == "reproduced_archive":
            # A promoted summary that ignores the pinned overlay still has cones centred on
            # catalog declinations known to be sign-flipped (ruling v0.2.1-R5).
            raise ProvenanceError(
                f"promoted background summary predates the pinned overlay {overlay.path}: "
                f"{len(overlay.target_names)} uncorrected flipped cone(s) "
                f"({', '.join(sorted(overlay.target_names))}); re-run "
                "scripts/fetch_wlodarczyk_sroka_288k.py --fetch, then --promote-from"
            )
        return prim
    if overlay is None:
        raise ProvenanceError(
            "background summary records pointing corrections but its survey pins no overlay"
        )
    if (rec.pointing_corrections_path, rec.pointing_corrections_sha256) != (
        overlay.path,
        overlay.sha256,
    ):
        raise ProvenanceError(
            f"background summary was built with pointing corrections "
            f"{rec.pointing_corrections_sha256[:12]}..., the survey pins {overlay.sha256[:12]}..."
        )
    want = overlay.corrected_pointings(prim)
    got = rec.corrected_pointings
    if [c.target_name for c in got] != [w["target_name"] for w in want]:
        raise ProvenanceError(
            "background summary did not correct exactly the pointings of the pinned overlay"
        )
    radius = f"{rec.cone_radius_arcmin / 60.0:.8f}"
    for c, w in zip(got, want, strict=True):
        same = c.pointing_index == w["pointing_index"] and all(
            math.isclose(getattr(c, k), w[k], rel_tol=0.0, abs_tol=CATALOG_COORD_TOLERANCE_DEG)
            for k in ("catalog_ra_deg", "catalog_dec_deg", "cone_ra_deg", "cone_dec_deg")
        )
        if not same or c.truth_source != w["truth_source"]:
            raise ProvenanceError(
                f"{c.target_name}: cone centre ({c.cone_ra_deg}, {c.cone_dec_deg}) is not the "
                f"overlay's corrected position ({w['cone_ra_deg']}, {w['cone_dec_deg']})"
            )
        if c.adql_sha256 is not None:
            adql = (
                rec.adql_template.replace("{ra_deg}", f"{c.cone_ra_deg:.6f}")
                .replace("{dec_deg}", f"{c.cone_dec_deg:.6f}")
                .replace("{radius_deg}", radius)
            )
            if hashlib.sha256(adql.encode()).hexdigest() != c.adql_sha256:
                raise ProvenanceError(
                    f"{c.target_name}: the cached cone was not queried at the corrected "
                    f"coordinates ({c.cone_ra_deg:.6f}, {c.cone_dec_deg:.6f})"
                )
    return overlay.apply(prim)


def _recompute_background_summary(
    rec: BackgroundSummaryFile,
    survey: Survey,
    parent: Survey,
    root: Path,
    file_sha: str,
    overlay: PointingOverlay | None = None,
) -> tuple[str, radio.BackgroundShells]:
    """Offline re-derivation of everything the summary asserts about itself.

    Locked-primary checksum, merge provenance against that catalog, radiometer and beam
    constants, shell checksum, and per-star recomputation on the validation sample:
    theta from the beam centre, off-axis EIRP_min, both bin indices, zero Gaia ids shared
    with the primaries and zero unmatched ID-less primaries inside the fallback radius.
    Beam centres are the locked catalog's coordinates with the summary's recorded pointing
    corrections applied (ruling v0.2.1-R5); the catalog itself is only ever read.
    """
    if survey.parent_pointing_survey_id != parent.id:
        raise ProvenanceError(f"{survey.id} does not declare {parent.id!r} as its parent pointing")
    if rec.parent_survey_id != parent.id or rec.pointing_group_id != parent.pointing_group_id:
        raise ProvenanceError("background summary was built for a different parent pointing")
    if rec.data_tier != survey.data_tier:
        raise ProvenanceError(
            f"summary data_tier {rec.data_tier!r} != survey data_tier {survey.data_tier!r}"
        )
    prim = primary_sightings(parent, root)  # verifies the parent catalog checksum first
    if rec.primary_catalog_sha256 != prim.sha256 or rec.primary_catalog_path != parent.catalog_path:
        raise ProvenanceError("background summary was de-duplicated against a different catalog")
    centres = _overlay_primaries(rec, prim, overlay)  # beam centres / dedup positions
    mp, da, sh = rec.merge_provenance, rec.dedup_audit, rec.shells
    if mp.input_surveys != [parent.id, survey.id]:
        raise ProvenanceError(
            f"merge provenance covers {mp.input_surveys}, expected {[parent.id, survey.id]}"
        )
    for sv in (survey, parent):
        f_w = float(survey_f_min(sv).to_value(u.W / u.m**2))
        if not math.isclose(rec.f_min_w_m2, f_w, rel_tol=1e-12, abs_tol=0.0):
            raise ProvenanceError(
                f"summary F_min {rec.f_min_w_m2} != radiometer F_min {f_w} of {sv.id}"
            )
        fwhm = sv.radio_sensitivity.beam_fwhm_arcmin if sv.radio_sensitivity else None
        if fwhm is not None and fwhm != rec.beam_fwhm_arcmin:
            raise ProvenanceError(f"summary beam FWHM != {sv.id} beam_fwhm_arcmin {fwhm}")
    if sh.pointing_names != [str(x) for x in prim.names]:
        raise ProvenanceError("summary pointings are not the locked primary targets, in order")
    has_id = prim.gaia_dr3_source_id != MISSING_GAIA_ID
    if (da.n_primary_targets, da.n_primary_with_gaia_id) != (len(prim), int(has_id.sum())):
        raise ProvenanceError("dedup audit primary counts disagree with the locked catalog")
    if not math.isclose(da.angular_fallback_arcsec, mp.angular_fallback_arcsec, abs_tol=1e-12):
        raise ProvenanceError("dedup audit and merge provenance disagree on the fallback radius")
    cols = ("pointing_index", "distance_bin", "eirp_min_bin", "count")
    if _canonical_sha256({k: getattr(sh, k) for k in cols}) != sh.cells_sha256:
        raise ProvenanceError("shell table cells_sha256 mismatch")
    binning = radio.ShellBinning.from_dict(sh.binning.model_dump())
    fwhm_q = rec.beam_fwhm_arcmin * u.arcmin
    f_q = rec.f_min_w_m2 * u.W / u.m**2
    cone, tol = rec.cone_radius_arcmin, mp.angular_fallback_arcsec
    cell_count = dict(
        zip(
            zip(sh.pointing_index, sh.distance_bin, sh.eirp_min_bin, strict=True),
            sh.count,
            strict=True,
        )
    )

    bg = rec.validation_sample.background
    refused_links: list[tuple[str, str]] = []  # (ID-less primary, second Gaia source beside it)
    if bg:
        pidx = np.array([s.pointing_index for s in bg])
        if pidx.max() >= len(prim):
            raise ProvenanceError("validation star points at an unknown pointing")
        theta = np.array([s.theta_arcmin for s in bg])
        d = np.array([s.distance_pc for s in bg])
        centre = SkyCoord(centres.ra_deg[pidx] * u.deg, centres.dec_deg[pidx] * u.deg)
        star = SkyCoord([s.ra_deg for s in bg] * u.deg, [s.dec_deg for s in bg] * u.deg)
        theta_re = centre.separation(star).to_value(u.arcmin)
        if np.max(np.abs(theta_re - theta)) > 1e-6:
            raise ProvenanceError("recomputed beam offset theta disagrees with the stored value")
        if theta.max() > cone + 1e-9:
            raise ProvenanceError("validation star lies outside the cone radius")
        if d.max() > rec.distance_cuts.d_max_pc:
            raise ProvenanceError("validation star lies beyond d_max")
        eirp = radio.min_detectable_eirp_off_axis(d * u.pc, theta * u.arcmin, f_q, fwhm_q)
        stored = np.array([s.eirp_min_w for s in bg])
        if not np.allclose(eirp.to_value(u.W), stored, rtol=1e-12, atol=0.0):
            raise ProvenanceError("recomputed off-axis EIRP_min disagrees with the stored value")
        if np.any(eirp < radio.min_detectable_eirp(d * u.pc, f_q)):
            raise ProvenanceError("off-axis EIRP_min below the on-axis value")
        d_bin, e_bin = binning.distance_bin(d * u.pc), binning.eirp_bin(eirp)
        if not (
            np.array_equal(d_bin, [s.distance_bin for s in bg])
            and np.array_equal(e_bin, [s.eirp_min_bin for s in bg])
        ):
            raise ProvenanceError("recomputed shell bins disagree with the stored bins")
        keys, n_in = np.unique(np.column_stack([pidx, d_bin, e_bin]), axis=0, return_counts=True)
        for key, k in zip(keys.tolist(), n_in.tolist(), strict=True):
            if cell_count.get(tuple(key), 0) < k:
                raise ProvenanceError(f"validation stars in cell {key} exceed the stored count")
        ids = np.array([int(s.gaia_dr3_source_id) for s in bg], np.int64)  # exact
        if np.intersect1d(ids, prim.gaia_dr3_source_id[has_id]).size:
            raise DoubleCountingError("a validation background star duplicates a primary Gaia id")
        if (~has_id).any():
            match = SkyCoord(
                [s.ra_match_deg for s in bg] * u.deg, [s.dec_match_deg for s in bg] * u.deg
            )
            no_id = SkyCoord(centres.ra_deg[~has_id] * u.deg, centres.dec_deg[~has_id] * u.deg)
            no_id_names = [str(x) for x in prim.names[~has_id]]
            i_p, i_s, sep, _ = match.search_around_sky(no_id, tol * u.arcsec)
            for a, b, s in zip(i_p.tolist(), i_s.tolist(), sep.to_value(u.arcsec), strict=True):
                if s >= tol:
                    continue
                # A star this close to an ID-less primary must have been merged into it -
                # unless the merge REFUSED the link because the primary had already absorbed
                # a nearer sighting carrying a different Gaia id (rule: links are taken by
                # increasing separation and never join two Gaia ids; e.g. a binary published
                # as one target and resolved by Gaia into two sources). Only that exact case
                # is accepted; the star then stays in the shells and is reported under
                # ruling v0.2.1-R3 when its distance is compatible.
                nearer_other_id = any(
                    m.primary_target_name == no_id_names[a]
                    and m.match == "angular_fallback"
                    and m.gaia_dr3_source_id != bg[b].gaia_dr3_source_id
                    and m.separation_arcsec <= s
                    for m in rec.validation_sample.primary_matched
                )
                if not nearer_other_id:
                    raise DoubleCountingError(
                        "a validation background star lies inside the angular fallback radius of a "
                        "primary without a Gaia id (unmerged collision)"
                    )
                refused_links.append((no_id_names[a], bg[b].gaia_dr3_source_id))
            if len(refused_links) > mp.n_angular_links_refused:
                raise DoubleCountingError(
                    f"{len(refused_links)} validation stars sit inside the fallback radius of a "
                    f"primary but the merge recorded only {mp.n_angular_links_refused} refused link(s)"
                )
    index = {str(x): i for i, x in enumerate(prim.names)}
    # Suspected unmatched primaries (ruling v0.2.1-R3: listed, never removed): every one
    # must be a star that really is in the shells, next to an ID-less primary.
    suspects: dict[str, tuple[int, int, int]] = {}
    primary_ids = set(prim.gaia_dr3_source_id[has_id].tolist())
    for sp in da.suspected_unmatched_primary:
        j = index.get(sp.primary_target_name)
        if j is None or has_id[j]:
            raise ProvenanceError(
                f"suspected unmatched primary names {sp.primary_target_name!r}, which is not "
                "a primary without a Gaia id"
            )
        if int(sp.gaia_dr3_source_id) in primary_ids:
            raise DoubleCountingError("a suspected star carries a primary Gaia id")
        if sp.pointing_index >= len(prim) or sp.theta_arcmin > cone + 1e-9:
            raise ProvenanceError("suspected star lies outside every recorded beam")
        e_sp = radio.min_detectable_eirp_off_axis(
            sp.distance_pc * u.pc, sp.theta_arcmin * u.arcmin, f_q, fwhm_q
        )
        cell = (
            sp.pointing_index,
            int(binning.distance_bin(sp.distance_pc * u.pc)[0]),
            int(binning.eirp_bin(e_sp)[0]),
        )
        suspects[sp.gaia_dr3_source_id] = cell  # one star may neighbour two primaries
    per_cell: dict[tuple[int, int, int], int] = {}
    for cell in suspects.values():
        per_cell[cell] = per_cell.get(cell, 0) + 1
    for cell, k in per_cell.items():
        if cell_count.get(cell, 0) < k:
            raise ProvenanceError(
                f"suspected unmatched primaries in cell {cell} exceed the stored shell count"
            )
    for m in rec.validation_sample.primary_matched:
        j = index.get(m.primary_target_name)
        if j is None:
            raise ProvenanceError(
                f"primary-matched sighting names unknown target {m.primary_target_name!r}"
            )
        pid = int(prim.gaia_dr3_source_id[j])
        if m.match == "gaia_dr3_source_id" and pid != int(m.gaia_dr3_source_id):
            raise ProvenanceError(f"{m.primary_target_name}: Gaia-id match with a different id")
        if m.match == "angular_fallback" and (pid != MISSING_GAIA_ID or m.separation_arcsec >= tol):
            raise ProvenanceError(
                f"{m.primary_target_name}: angular fallback used although both records carry "
                "a Gaia id, or beyond the fallback radius"
            )
        if m.theta_arcmin > cone + 1e-9:
            raise ProvenanceError("primary-matched sighting lies outside the cone radius")
    shells = radio.BackgroundShells(
        pointing_unit_xyz=pointing_unit_vectors(centres.ra_deg, centres.dec_deg),
        pointing_index=np.asarray(sh.pointing_index, np.int64),
        distance_bin=np.asarray(sh.distance_bin, np.int64),
        eirp_min_bin=np.asarray(sh.eirp_min_bin, np.int64),
        count=np.asarray(sh.count, np.int64),
        binning=binning,
        data_tier=rec.data_tier,
        survey_id=survey.id,
        source_sha256=file_sha,
    )
    detail = (
        f"{sh.n_stars} background stars in {sh.n_cells} cells over {rec.n_pointings_completed}/"
        f"{rec.n_pointings} pointings; de-duplicated against {parent.catalog_path} "
        f"({prim.sha256[:8]}...): {mp.n_dedup_gaia_id} Gaia-id + {mp.n_dedup_angular_fallback} "
        f"angular removals, {mp.n_multi_beam_resolved} multi-beam stars, 0 duplicated Gaia ids; "
        f"{len(bg)} validation stars: theta, off-axis EIRP_min [W] and bins recomputed; "
        f"{len(rec.validation_sample.primary_matched)} primary-matched sightings verified; "
        f"{da.n_suspected_unmatched_primary} suspected_unmatched_primary row(s) "
        f"({len(suspects)} distinct stars) kept in the shells and reported (v0.2.1-R3)"
    )
    if refused_links:
        detail += (
            f"; {len(refused_links)} validation star(s) within the fallback radius of a primary "
            "that had already absorbed a nearer, different Gaia id (link refused by rule, not "
            f"an unmerged collision): {', '.join(f'{p} / Gaia DR3 {g}' for p, g in refused_links)}"
        )
    if rec.pointing_corrections_sha256 is not None:
        n_adql = sum(c.adql_sha256 is not None for c in rec.corrected_pointings)
        detail += (
            f"; {rec.n_corrected_pointings} cone centre(s) corrected by the pinned overlay "
            f"{rec.pointing_corrections_path} ({rec.pointing_corrections_sha256[:8]}...), "
            f"{n_adql} cone query hash(es) recomputed at the corrected coordinates (v0.2.1-R5)"
        )
    return detail, shells


def load_background_summary(survey: Survey, parent: Survey, root: Path) -> BackgroundField:
    """Load and fully verify an extension survey's pinned background summary.

    Checks: file size < 5 MB; file SHA-256 == survey pin; schema; content_sha256; then
    everything in :func:`_recompute_background_summary`.
    """
    if survey.background_summary_path is None:
        raise ProvenanceError(f"{survey.id} pins no background summary")
    path = root / survey.background_summary_path
    if not path.is_file():
        raise ProvenanceError(
            f"background summary {path} missing (scripts/fetch_wlodarczyk_sroka_288k.py)"
        )
    raw = path.read_bytes()
    if len(raw) >= BACKGROUND_SUMMARY_MAX_BYTES:
        raise ProvenanceError(f"{survey.background_summary_path}: {len(raw)} bytes is not < 5 MB")
    sha = hashlib.sha256(raw).hexdigest()
    if sha != survey.background_summary_sha256:
        raise ProvenanceError(
            f"{survey.background_summary_path}: sha256 {sha} != pinned "
            f"{survey.background_summary_sha256}"
        )
    doc = json.loads(raw)
    rec = BackgroundSummaryFile.model_validate(doc)
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError(f"{survey.background_summary_path}: content_sha256 mismatch")
    overlay = survey_pointing_overlay(survey, root)  # ProvenanceError on a pin mismatch
    detail, shells = _recompute_background_summary(rec, survey, parent, root, sha, overlay)
    return BackgroundField(
        survey.id, parent.id, survey.background_summary_path, sha, rec, shells, detail, overlay
    )


# ------------------------------------------- reproduced_archive sigma_sys calibration


@dataclass(frozen=True)
class SigmaSysCalibration:
    """Verified, measured W3 centroid registration floor (``reproduced_archive``)."""

    survey_id: str
    path: str
    file_sha256: str
    record: SigmaSysCalibrationFile

    @property
    def stats(self) -> dict:
        return self.record.statistics

    @property
    def sigma_sys(self) -> u.Quantity:
        return float(self.stats["calibration"]["sigma_sys_arcsec"]) * u.arcsec

    @property
    def interval_68(self) -> tuple[float, float]:
        lo, hi = self.stats["calibration"]["bootstrap"]["p16_p84_arcsec"]
        return float(lo), float(hi)

    @property
    def legacy_baseline(self) -> u.Quantity:
        return self.record.legacy_baseline_sigma_sys_arcsec * u.arcsec

    def summary(self) -> dict:
        cal, wh = self.stats["calibration"], self.stats["withheld"]
        return {
            "id": self.record.id,
            "path": self.path,
            "file_sha256": self.file_sha256,
            "content_sha256": self.record.content_sha256,
            "data_tier": self.record.data_tier,
            "code_git_sha": self.record.code_git_sha,
            "rng_seed": self.record.rng_seed,
            "query_window_utc": list(self.record.query_window_utc),
            "n_controls": self.record.n_controls,
            "n_patches_with_controls": self.record.n_patches_with_controls,
            "primary_estimator": self.stats["primary_estimator"],
            "sigma_sys_arcsec": float(self.sigma_sys.to_value(u.arcsec)),
            "sigma_sys_68_arcsec": list(self.interval_68),
            "sigma_sys_by_estimator_arcsec": cal["sigma_sys_by_estimator_arcsec"],
            "n_calibration": cal["n_stars"],
            "n_withheld": wh["n_stars"],
            "withheld_false_alarm": {
                k: {
                    "n_flagged": wh[k]["n_flagged"],
                    "n_stars": wh[k]["n_stars"],
                    "rate": wh[k]["empirical_false_alarm"],
                    "clopper_pearson_95": wh[k]["clopper_pearson_95"],
                    "sigma_sys_arcsec": wh[k]["sigma_sys_arcsec"],
                    "ks_rayleigh_p_value": wh[k]["ks_rayleigh_p_value"],
                    "binomial_p_at_least_k_given_nominal": wh[k][
                        "binomial_p_at_least_k_given_nominal"
                    ],
                    "nominal_false_alarm": wh[k]["nominal_false_alarm"],
                }
                for k in (
                    "out_of_sample_false_alarm_at_calibrated_floor",
                    "false_alarm_at_legacy_baseline_floor",
                    "false_alarm_with_no_floor",
                )
            },
            "calibration_in_sample_false_alarm": {
                k: cal["in_sample_false_alarm_at_calibrated_floor"][k]
                for k in (
                    "n_flagged",
                    "n_stars",
                    "empirical_false_alarm",
                    "clopper_pearson_95",
                    "binomial_p_at_least_k_given_nominal",
                    "ks_rayleigh_p_value",
                    "nominal_false_alarm",
                    "sigma_sys_arcsec",
                )
            },
            "patches": [
                {
                    "patch_id": p.patch_id,
                    "l_deg": p.l_deg,
                    "b_deg": p.b_deg,
                    "ra_deg": p.ra_deg,
                    "dec_deg": p.dec_deg,
                    "radius_deg": p.radius_deg,
                    "measured_controls": p.cut_counts.get("measured_controls"),
                    "rejected_gaia_neighbour_within_15arcsec": p.cut_counts.get(
                        "rejected_gaia_neighbour_within_15arcsec"
                    ),
                    "n_calibration": sum(
                        c.patch_id == p.patch_id and c.split == "calibration"
                        for c in self.record.controls
                    ),
                    "n_withheld": sum(
                        c.patch_id == p.patch_id and c.split == "withheld"
                        for c in self.record.controls
                    ),
                }
                for p in self.record.patches
            ],
            "cut_counts_total": self.record.model_extra.get("cut_counts_total", {}),
            "min_abs_b_deg": float(
                self.record.model_extra.get("config", {}).get("min_abs_b", 20.0)
            ),
        }


def _recompute_sigma_sys(rec: SigmaSysCalibrationFile) -> str:
    """Offline re-derivation of the stored statistics from the stored controls."""
    st = rec.statistics
    est = hephaistos.SIGMA_SYS_ESTIMATORS[st["primary_estimator"]]

    def arrays(split: str) -> tuple[u.Quantity, u.Quantity]:
        rows = [c for c in rec.controls if c.split == split]
        return (
            np.array([c.offset_arcsec for c in rows]) * u.arcsec,
            np.array([c.sigma_stat_arcsec for c in rows]) * u.arcsec,
        )

    r_c, s_c = arrays("calibration")
    r_w, s_w = arrays("withheld")
    sigma = float(est(r_c, s_c).to_value(u.arcsec))
    stored = float(st["calibration"]["sigma_sys_arcsec"])
    if not math.isclose(sigma, stored, rel_tol=0, abs_tol=1e-9):
        raise ProvenanceError(f"recomputed sigma_sys {sigma} != stored {stored}")
    wh = st["withheld"]
    for key, floor in (
        ("out_of_sample_false_alarm_at_calibrated_floor", sigma),
        ("false_alarm_at_legacy_baseline_floor", rec.legacy_baseline_sigma_sys_arcsec),
        ("false_alarm_with_no_floor", 0.0),
    ):
        fa = hephaistos.centroid_screen_false_alarms(
            r_w, s_w, floor * u.arcsec, float(wh[key]["nominal_false_alarm"])
        )
        if fa["n_flagged"] != wh[key]["n_flagged"] or fa["n_stars"] != wh[key]["n_stars"]:
            raise ProvenanceError(f"recomputed withheld {key} disagrees with stored value")
    k = wh["out_of_sample_false_alarm_at_calibrated_floor"]
    return (
        f"sigma_sys[{st['primary_estimator']}] = {sigma:.4f} arcsec recomputed from "
        f"{len(r_c)} calibration stars; withheld false alarms {k['n_flagged']}/{k['n_stars']} "
        "recomputed"
    )


def load_sigma_sys_calibration(survey: Survey, root: Path) -> SigmaSysCalibration | None:
    """Load and fully verify a survey's pinned sigma_sys calibration (None if absent).

    Checks: file-bytes SHA-256 == pin in the survey YAML; schema; content_sha256 over
    the canonical JSON; offline recomputation of sigma_sys and the withheld false-alarm
    counts from the stored control table.
    """
    ir = survey.infrared
    if ir is None or ir.sigma_sys_calibration_path is None:
        return None
    path = root / ir.sigma_sys_calibration_path
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != ir.sigma_sys_calibration_sha256:
        raise ProvenanceError(
            f"{ir.sigma_sys_calibration_path}: sha256 {sha} != pinned "
            f"{ir.sigma_sys_calibration_sha256}"
        )
    doc = json.loads(raw)
    rec = SigmaSysCalibrationFile.model_validate(doc)
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError(f"{ir.sigma_sys_calibration_path}: content_sha256 mismatch")
    _recompute_sigma_sys(rec)
    return SigmaSysCalibration(survey.id, ir.sigma_sys_calibration_path, sha, rec)


# ------------------------------------- reproduced_archive Gate #2 (real AllWISE FITS)
def _close(a: object, b: object, path: str = "", tol: float = 1e-9) -> None:
    """Recursive equality with an absolute float tolerance (raises ProvenanceError)."""
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        if set(a) != set(b):
            raise ProvenanceError(f"{path}: keys differ ({sorted(set(a) ^ set(b))})")
        for k in a:
            _close(a[k], b[k], f"{path}.{k}", tol)
    elif isinstance(a, list | tuple) and isinstance(b, list | tuple):
        if len(a) != len(b):
            raise ProvenanceError(f"{path}: lengths differ")
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _close(x, y, f"{path}[{i}]", tol)
    elif isinstance(a, bool | str) or isinstance(b, bool | str) or a is None or b is None:
        if a != b:
            raise ProvenanceError(f"{path}: {a!r} != {b!r}")
    elif not math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=tol):
        raise ProvenanceError(f"{path}: recomputed {a!r} != stored {b!r}")


@dataclass(frozen=True)
class FitsGate2Result:
    """Verified real-FITS withheld blend-recovery result (``reproduced_archive``)."""

    survey_id: str
    path: str
    file_sha256: str
    record: WiseFitsGate2File

    def summary(self) -> dict:
        r = self.record
        fz, wh, psf = r.frozen_screens, r.withheld, r.empirical_psf
        return {
            "id": r.id,
            "path": self.path,
            "file_sha256": self.file_sha256,
            "content_sha256": r.content_sha256,
            "data_tier": r.data_tier,
            "code_git_sha": r.code_git_sha,
            "rng_seed": r.rng_seed,
            "query_window_utc": list(r.query_window_utc),
            "frozen_at_utc": r.frozen_at_utc,
            "n_requested": r.fetch.n_requested,
            "n_fetched_ok": r.fetch.n_ok,
            "n_calibration": len(fz.calibration["star_ids"]),
            "n_withheld": wh.n_stars,
            "locked_sigma_sys_arcsec": r.locked_inputs.sigma_sys_arcsec,
            "empirical_psf": {
                "fwhm_gaussian_arcsec": psf.fwhm_gaussian_arcsec,
                "fwhm_halfmax_arcsec": psf.fwhm_halfmax_arcsec,
                "nominal_fwhm_arcsec": psf.nominal_fwhm_arcsec,
                "n_stars": psf.n_stars,
                "pixel_scale_arcsec": psf.pixel_scale_arcsec,
            },
            "frozen_screens": {
                "rule_version": fz.rule_version,
                "target_false_alarm": fz.target_false_alarm,
                "centroid_multiplier": fz.centroid["multiplier"],
                "centroid_threshold_arcsec_at_calibration_median_snr": fz.centroid[
                    "threshold_arcsec_at_calibration_median_snr"
                ],
                "delta_chi2_scale": fz.image["delta_chi2_scale"],
                "delta_chi2_threshold": fz.image["delta_chi2_threshold"],
                "calibration_false_alarm_in_sample": fz.calibration_false_alarm_in_sample,
                "snr_eff_rule": fz.model_extra.get("snr_eff_rule"),
            },
            "separations_arcsec": wh.separations_arcsec,
            "flux_fractions": wh.flux_fractions,
            "screens": wh.summary["screens"],
            "survival_weighting": wh.summary["survival_weighting"],
            "caveats": r.model_extra.get("caveats", []),
        }


def _recompute_fits_gate2(rec: WiseFitsGate2File, locked: SigmaSysCalibration) -> str:
    """Offline re-derivation of the Gate #2 summaries + split-integrity audit."""
    li = rec.locked_inputs
    if li.sigma_sys_calibration_path != locked.path or (
        li.sigma_sys_calibration_sha256 != locked.file_sha256
    ):
        raise ProvenanceError("Gate #2 was frozen against a different sigma_sys calibration")
    sys_locked = float(locked.sigma_sys.to_value(u.arcsec))
    for v in (li.sigma_sys_arcsec, rec.frozen_screens.centroid["sigma_sys_arcsec_locked"]):
        if not math.isclose(float(v), sys_locked, rel_tol=0, abs_tol=1e-12):
            raise ProvenanceError(f"Gate #2 sigma_sys {v} != locked {sys_locked}")
    split = {
        s: {c.gaia_dr3_source_id for c in locked.record.controls if c.split == s}
        for s in ("calibration", "withheld")
    }
    if set(rec.frozen_screens.calibration["star_ids"]) != split["calibration"]:
        raise ProvenanceError("Gate #2 calibration stars != locked calibration split")
    if set(rec.withheld.star_ids) != split["withheld"]:
        raise ProvenanceError("Gate #2 withheld stars != locked withheld split (incomplete?)")
    payload = {
        "empirical_psf": rec.empirical_psf.model_dump(),
        "frozen_screens": rec.frozen_screens.model_dump(),
        "withheld": rec.withheld.model_dump(),
    }
    got = hephaistos_fits.recompute_gate2(payload)
    psf, fz = rec.empirical_psf, rec.frozen_screens
    _close(got["stamp_sum"], 1.0, "empirical_psf.stamp_sum")
    _close(got["fwhm_gaussian_arcsec"], psf.fwhm_gaussian_arcsec, "fwhm_gaussian", 1e-6)
    _close(got["fwhm_halfmax_arcsec"], psf.fwhm_halfmax_arcsec, "fwhm_halfmax", 1e-9)
    _close(got["delta_chi2_scale"], fz.image["delta_chi2_scale"], "delta_chi2_scale")
    _close(got["delta_chi2_threshold"], fz.image["delta_chi2_threshold"], "delta_chi2_threshold")
    _close(got["centroid_multiplier"], fz.centroid["multiplier"], "centroid_multiplier")
    _close(
        got["calibration_false_alarm_in_sample"],
        fz.calibration_false_alarm_in_sample,
        "calibration_false_alarm_in_sample",
    )
    _close(got["summary"], rec.withheld.summary, "withheld.summary")
    img = rec.withheld.summary["screens"]["image"]
    cen = rec.withheld.summary["screens"]["centroid"]
    return (
        f"PSF FWHM {psf.fwhm_gaussian_arcsec:.3f} arcsec (nominal {psf.nominal_fwhm_arcsec}); "
        f"thresholds re-derived from {len(split['calibration'])} calibration stars; "
        f"{rec.withheld.n_stars} withheld summaries recomputed (survival <= 3.25 arcsec: "
        f"centroid {cen['blend_survival_within_3p25_arcsec']:.3f}, image "
        f"{img['blend_survival_within_3p25_arcsec']:.3f})"
    )


def load_fits_gate2(survey: Survey, root: Path) -> FitsGate2Result | None:
    """Load and fully verify a survey's pinned Gate #2 result (None if absent).

    Checks: file SHA-256 == survey pin; schema; content_sha256; locked sigma_sys input
    (file hash and value); calibration / withheld star sets == the locked split; and
    offline recomputation of thresholds, PSF width and every withheld summary.
    """
    ir = survey.infrared
    if ir is None or ir.fits_gate2_path is None:
        return None
    locked = load_sigma_sys_calibration(survey, root)
    if locked is None:
        raise ProvenanceError("Gate #2 result pinned without the locked sigma_sys calibration")
    raw = (root / ir.fits_gate2_path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != ir.fits_gate2_sha256:
        raise ProvenanceError(
            f"{ir.fits_gate2_path}: sha256 {sha} != pinned {ir.fits_gate2_sha256}"
        )
    doc = json.loads(raw)
    rec = WiseFitsGate2File.model_validate(doc)
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError(f"{ir.fits_gate2_path}: content_sha256 mismatch")
    _recompute_fits_gate2(rec, locked)
    return FitsGate2Result(survey.id, ir.fits_gate2_path, sha, rec)


# ------------------------- unsmoothed unWISE W3 gate on a fresh split (v0.2.2)
def seal_unwise_gate(doc: Mapping) -> dict:
    """Return ``doc`` with ``content_sha256`` (re)computed over everything else."""
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return {**body, "content_sha256": _canonical_sha256(body)}


def unwise_gate_bytes(doc: Mapping) -> bytes:
    """Canonical on-disk serialisation (compact separators; the 5 MB budget is for these bytes)."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def locked_gate1_centres(locked: SigmaSysCalibration) -> tuple[list[str], SkyCoord]:
    """Ids and Galactic centres of the locked Gate #1 patches (read-only)."""
    patches = locked.record.patches
    centres = SkyCoord(
        l=[p.l_deg for p in patches] * u.deg, b=[p.b_deg for p in patches] * u.deg, frame="galactic"
    )
    return [p.patch_id for p in patches], centres


@dataclass(frozen=True)
class UnwiseGateResult:
    """Verified unWISE W3 fresh-split result (``reproduced_archive``)."""

    survey_id: str
    path: str
    file_sha256: str
    record: UnwiseGateWithheldFile
    detail: str

    def summary(self) -> dict:
        r = self.record
        psf, nm, fz, wh = r.empirical_psf, r.noise_model, r.frozen_screens, r.withheld
        when = datetime.fromisoformat
        counts: dict[str, list[int]] = {p.patch_id: [0, 0] for p in r.sample.patches}
        for c in r.sample.controls:
            counts[c.patch_id][c.split == "withheld"] += 1
        return {
            "id": r.id,
            "path": self.path,
            "file_sha256": self.file_sha256,
            "content_sha256": r.content_sha256,
            "data_tier": r.data_tier,
            "rule_version": r.rule_version,
            "code_git_sha": r.code_git_sha,
            "rng_seed": r.rng_seed,
            "query_window_utc": list(r.query_window_utc),
            "frozen_at_utc": r.frozen_at_utc,
            "frozen_state_sha256": r.frozen_state_sha256,
            "frozen_before_withheld_fetch": r.frozen_before_withheld_fetch,
            "disjoint_from_gate1_sha256": r.disjoint_from_gate1_sha256,
            "latest_calibration_fetch_utc": max(fz.calibration.fetched_at_utc, key=when),
            "earliest_withheld_fetch_utc": min(wh.fetched_at_utc, key=when),
            "n_patches": len(r.sample.patches),
            "n_controls": len(r.sample.controls),
            "n_calibration": r.n_calibration,
            "n_withheld": r.n_withheld,
            "min_abs_b_deg": min(abs(c.b_deg) for c in r.sample.controls),
            "patches": [
                {
                    "patch_id": p.patch_id,
                    "l_deg": p.l_deg,
                    "b_deg": p.b_deg,
                    "radius_deg": p.radius_deg,
                    "n_calibration_controls": counts[p.patch_id][0],
                    "n_withheld_controls": counts[p.patch_id][1],
                    "nearest_locked_patch_id": p.nearest_locked_patch_id,
                    "nearest_locked_patch_separation_deg": p.nearest_locked_patch_separation_deg,
                }
                for p in r.sample.patches
            ],
            "n_requested": r.fetch.n_requested,
            "n_fetched_ok": r.fetch.n_ok,
            "n_failed": r.fetch.n_failed,
            "unusable_cutouts": [dict(f) for f in r.fetch.failures],
            "target_false_alarm": fz.target_false_alarm,
            "conformal_alpha_requested": fz.conformal_alpha_requested,
            "conformal_alpha_nominal": fz.conformal_alpha_nominal,
            "conformal_alpha_fallback": fz.conformal_alpha_fallback,
            "empirical_psf": {
                "fwhm_gaussian_arcsec": psf.fwhm_gaussian_arcsec,
                "fwhm_halfmax_arcsec": psf.fwhm_halfmax_arcsec,
                "nominal_fwhm_arcsec": psf.nominal_fwhm_arcsec,
                "n_stars": psf.n_stars,
                "pixel_scale_arcsec": psf.pixel_scale_arcsec,
            },
            "noise_model": {
                "variance_inflation": nm.variance_inflation,
                "correlation_lag1": list(nm.correlation_lag1),
                "shrinkage": nm.shrinkage,
                "minimum_eigenvalue_bound": nm.minimum_eigenvalue_bound,
            },
            "locked_sigma_sys_arcsec": fz.locked_sigma_sys_arcsec,
            "fresh_sigma_sys": fz.fresh_sigma_sys,
            "frozen_screens": fz.screens.model_dump(),
            "calibration_false_alarm_in_sample": fz.calibration_false_alarm_in_sample,
            "separations_arcsec": wh.separations_arcsec,
            "flux_fractions": wh.flux_fractions,
            "screens": {k: v.model_dump() for k, v in wh.summary.screens.items()},
            "survival_weighting": wh.summary.survival_weighting,
            "caveats": r.caveats,
        }


def verify_unwise_gate(
    doc: Mapping, rec: UnwiseGateWithheldFile, locked: SigmaSysCalibration
) -> str:
    """Offline re-derivation of an unWISE gate file against the locked Gate #1 sample.

    ``doc`` is the raw JSON the record was validated from (hashes are taken over it). Checks:
    the locked input (file hash and sigma_sys value); zero Gaia DR3 id overlap with the
    locked controls and every fresh patch >= 15 deg from every locked patch (``LeakageError``);
    the freeze ordering of every stored timestamp; and that the PSF widths, the regularised
    covariance and its positive-definiteness bound, every frozen threshold (including the
    conformal order statistics and their finite-sample level), the calibration in-sample
    false alarms and every withheld summary follow from the stored per-star arrays.
    """
    li = rec.locked_inputs
    if li.sigma_sys_calibration_path != locked.path or (
        li.sigma_sys_calibration_sha256 != locked.file_sha256
    ):
        raise ProvenanceError("unWISE gate was checked against a different sigma_sys calibration")
    sys_locked = float(locked.sigma_sys.to_value(u.arcsec))
    if not math.isclose(li.sigma_sys_arcsec, sys_locked, rel_tol=0, abs_tol=1e-12):
        raise ProvenanceError(f"unWISE gate sigma_sys {li.sigma_sys_arcsec} != locked {sys_locked}")
    locked_ids = [c.gaia_dr3_source_id for c in locked.record.controls]
    patch_ids, centres = locked_gate1_centres(locked)
    if li.n_locked_stars != len(locked_ids) or li.n_locked_patches != len(patch_ids):
        raise ProvenanceError("unWISE gate records a different locked sample size")
    n_fresh = unwise_fits.assert_disjoint_from_locked(
        [c.gaia_dr3_source_id for c in rec.sample.controls], locked_ids
    )
    audit = unwise_fits.patch_separation_audit(
        [p.model_dump() for p in rec.sample.patches],
        centres,
        min_abs_b=UNWISE_GATE_MIN_ABS_B_DEG * u.deg,
        min_locked_separation=UNWISE_GATE_MIN_LOCKED_SEPARATION_DEG * u.deg,
    )
    for p in rec.sample.patches:
        c = SkyCoord(l=p.l_deg * u.deg, b=p.b_deg * u.deg, frame="galactic")
        sep = c.separation(centres).deg
        _close(float(sep.min()), p.nearest_locked_patch_separation_deg, p.patch_id, 1e-6)
        if patch_ids[int(np.argmin(sep))] != p.nearest_locked_patch_id:
            raise ProvenanceError(f"patch {p.patch_id}: nearest locked patch is misrecorded")
    got = unwise_fits.recompute_unwise_gate(doc)
    psf, nm, fz = rec.empirical_psf, rec.noise_model, rec.frozen_screens
    if got["frozen_state_sha256"] != rec.frozen_state_sha256:
        raise ProvenanceError("frozen_state_sha256 does not match the stored frozen blocks")
    _close(got["geometry"], rec.geometry, "geometry")
    _close(got["stamp_sum"], 1.0, "empirical_psf.stamp_sum")
    _close(got["fwhm_gaussian_arcsec"], psf.fwhm_gaussian_arcsec, "fwhm_gaussian", 1e-6)
    _close(got["fwhm_halfmax_arcsec"], psf.fwhm_halfmax_arcsec, "fwhm_halfmax")
    if got["torus_covariance_max_abs_diff"] > 1e-9 * nm.variance_inflation:
        raise ProvenanceError("torus_covariance is not the regularised raw_lag_covariance")
    _close(got["minimum_eigenvalue_bound"], nm.minimum_eigenvalue_bound, "min_eigenvalue")
    if got["minimum_eigenvalue_bound"] < got["minimum_eigenvalue_required"] * (1.0 - 1e-9):
        raise ProvenanceError("pixel covariance is not strictly positive definite")
    geom = unwise_fits.Geometry.for_pixel_scale(psf.pixel_scale_arcsec * u.arcsec)
    span = np.arange(-geom.max_lag_pix, geom.max_lag_pix + 1)
    yy, xx = np.meshgrid(span, span, indexing="ij")
    disk = xx**2 + yy**2 <= geom.fit_radius_pix**2
    model = unwise_fits.NoiseModel(
        np.asarray(nm.torus_covariance, float),
        np.asarray(nm.raw_lag_covariance, float),
        np.asarray(nm.n_pairs, float),
        tuple(nm.star_ids),
        nm.shrinkage,
        nm.power_floor,
    )
    unwise_fits.gls_projector(model.matrix(yy[disk], xx[disk]))  # Cholesky: LinAlgError if not PD
    _close(got["fresh_sigma_sys"], fz.fresh_sigma_sys, "fresh_sigma_sys")
    _close(got["screens"], fz.screens.model_dump(), "frozen_screens.screens")
    _close(
        got["calibration_false_alarm_in_sample"],
        fz.calibration_false_alarm_in_sample,
        "calibration_false_alarm_in_sample",
    )
    _close(got["summary"], doc["withheld"]["summary"], "withheld.summary")
    con = fz.screens.image_scalar_conformal
    s = rec.withheld.summary.screens
    return (
        f"PSF FWHM {psf.fwhm_gaussian_arcsec:.3f} arcsec (nominal {psf.nominal_fwhm_arcsec}); "
        f"covariance V(0) = {nm.variance_inflation:.3f}, lag-1 correlation "
        f"{nm.correlation_lag1[0]:.3f}, positive definite (min eigenvalue "
        f"{nm.minimum_eigenvalue_bound:.4f}); thresholds re-derived from {rec.n_calibration} "
        f"calibration stars (conformal level (k+1)/(n_cal+1) = {con.k_exceedances + 1}/"
        f"{con.n_calibration + 1} = {con.alpha_guaranteed:.4f}); {rec.n_withheld} withheld "
        f"summaries recomputed (survival <= 3.25 arcsec: scalar chi2 "
        f"{s['image_scalar_chi2'].blend_survival_within_3p25_arcsec:.3f}, GLS chi2 "
        f"{s['image_gls_chi2'].blend_survival_within_3p25_arcsec:.3f}, conformal "
        f"{s['image_scalar_conformal'].blend_survival_within_3p25_arcsec:.3f}); frozen "
        f"{rec.frozen_at_utc} before every withheld fetch; 0 of {n_fresh} fresh stars among the "
        f"{len(locked_ids)} locked controls; nearest locked patch "
        f"{audit['min_locked_separation_deg']:.2f} deg away"
    )


def load_unwise_gate(survey: Survey, root: Path) -> UnwiseGateResult | None:
    """Load and fully verify a survey's pinned unWISE gate result (None if not pinned).

    Checks: file size < 5 MB; file SHA-256 == survey pin; schema (including the zero-leakage
    timestamp ordering); ``reproduced_archive`` tier; content_sha256; then everything in
    :func:`verify_unwise_gate`.
    """
    ir = survey.infrared
    if ir is None or ir.unwise_gate_path is None:
        return None
    locked = load_sigma_sys_calibration(survey, root)
    if locked is None:
        raise ProvenanceError("unWISE gate pinned without the locked sigma_sys calibration")
    path = root / ir.unwise_gate_path
    if not path.is_file():
        raise ProvenanceError(f"unWISE gate {path} missing (scripts/run_unwise_gate.py)")
    raw = path.read_bytes()
    if len(raw) >= UNWISE_GATE_MAX_BYTES:
        raise ProvenanceError(f"{ir.unwise_gate_path}: {len(raw)} bytes is not < 5 MB")
    sha = hashlib.sha256(raw).hexdigest()
    if sha != ir.unwise_gate_sha256:
        raise ProvenanceError(
            f"{ir.unwise_gate_path}: sha256 {sha} != pinned {ir.unwise_gate_sha256}"
        )
    doc = json.loads(raw)
    rec = UnwiseGateWithheldFile.model_validate(doc)
    if rec.data_tier != "reproduced_archive":
        raise ProvenanceError(
            f"{ir.unwise_gate_path}: data_tier {rec.data_tier!r} can never be pinned "
            "(only a promoted reproduced_archive run)"
        )
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError(f"{ir.unwise_gate_path}: content_sha256 mismatch")
    detail = verify_unwise_gate(doc, rec, locked)
    return UnwiseGateResult(survey.id, ir.unwise_gate_path, sha, rec, detail)


# ---------------- large-N W3 centroid false-alarm campaign at the frozen floor (v0.2.3)
def seal_large_n(doc: Mapping) -> dict:
    """Return ``doc`` with ``content_sha256`` (re)computed over everything else."""
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return {**body, "content_sha256": _canonical_sha256(body)}


def large_n_bytes(doc: Mapping) -> bytes:
    """Canonical on-disk serialisation (compact separators; the 5 MB budget is for these bytes)."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def gate1_prior_patches(locked: SigmaSysCalibration) -> wise_large_n.PriorPatches:
    """The 12 locked Gate #1 cones (read-only)."""
    ids, centres = locked_gate1_centres(locked)
    radius = max(p.radius_deg for p in locked.record.patches)
    return wise_large_n.PriorPatches("gate1", tuple(ids), centres, radius * u.deg)


def unwise_prior_patches(rec: UnwiseGateWithheldFile) -> wise_large_n.PriorPatches:
    """The 16 locked unWISE W3 cones (read-only)."""
    patches = rec.sample.patches
    centres = SkyCoord(
        l=[p.l_deg for p in patches] * u.deg, b=[p.b_deg for p in patches] * u.deg, frame="galactic"
    )
    radius = max(p.radius_deg for p in patches)
    return wise_large_n.PriorPatches(
        "unwise", tuple(p.patch_id for p in patches), centres, radius * u.deg
    )


def large_n_prior_patches(rec: WiseLargeNFalseAlarmFile) -> wise_large_n.PriorPatches:
    """The 60 locked large-N campaign cones (read-only)."""
    patches = rec.sample.patches
    centres = SkyCoord(
        l=[p.l_deg for p in patches] * u.deg, b=[p.b_deg for p in patches] * u.deg, frame="galactic"
    )
    radius = max(p.radius_deg for p in patches)
    return wise_large_n.PriorPatches(
        "large_n", tuple(p.patch_id for p in patches), centres, radius * u.deg
    )


@dataclass(frozen=True)
class LargeNResult:
    """Verified large-N false-alarm campaign (``reproduced_archive``)."""

    survey_id: str
    path: str
    file_sha256: str
    record: WiseLargeNFalseAlarmFile
    detail: str

    def summary(self) -> dict:
        r = self.record
        ev, fetch = r.evaluation, r.fetch
        counts: dict[str, int] = {p.patch_id: 0 for p in r.sample.patches}
        for c in r.sample.controls:
            counts[c.patch_id] += 1
        return {
            "id": r.id,
            "path": self.path,
            "file_sha256": self.file_sha256,
            "content_sha256": r.content_sha256,
            "data_tier": r.data_tier,
            "rule_version": r.rule_version,
            "code_git_sha": r.code_git_sha,
            "rng_seed": r.rng_seed,
            "query_window_utc": list(r.query_window_utc),
            "locked_sigma_sys_sha256": r.locked_sigma_sys_sha256,
            "disjoint_from_gate1_sha256": r.disjoint_from_gate1_sha256,
            "disjoint_from_unwise_sha256": r.disjoint_from_unwise_sha256,
            "locked_sigma_sys_arcsec": r.locked_inputs.sigma_sys_arcsec,
            "n_gate1_stars": r.locked_inputs.n_gate1_stars,
            "n_unwise_stars": r.locked_inputs.n_unwise_stars,
            "n_shared_with_gate1": 0,  # enforced by verify_large_n (LeakageError otherwise)
            "n_shared_with_unwise": 0,
            "n_patches": len(r.sample.patches),
            "n_patches_with_controls": sum(v > 0 for v in counts.values()),
            "n_withheld": r.n_withheld,
            "min_abs_b_deg": min(abs(c.b_deg) for c in r.sample.controls),
            "min_cone_abs_b_deg": min(abs(p.b_deg) - p.radius_deg for p in r.sample.patches),
            "patches": [
                {
                    "patch_id": p.patch_id,
                    "l_deg": p.l_deg,
                    "b_deg": p.b_deg,
                    "radius_deg": p.radius_deg,
                    "n_withheld_controls": counts[p.patch_id],
                    "nearest_gate1_patch_id": p.nearest_gate1_patch_id,
                    "nearest_gate1_patch_separation_deg": p.nearest_gate1_patch_separation_deg,
                    "nearest_unwise_patch_id": p.nearest_unwise_patch_id,
                    "nearest_unwise_patch_separation_deg": p.nearest_unwise_patch_separation_deg,
                }
                for p in r.sample.patches
            ],
            "cut_counts_total": dict(r.sample.cut_counts_total),
            "n_selected": fetch.n_selected,
            "n_measured": fetch.n_measured,
            "n_failed": fetch.n_failed,
            "n_centroid_diverged": fetch.n_centroid_diverged,
            "n_patch_failures": fetch.n_patch_failures,
            "measurement_failures": [dict(f) for f in fetch.failures],
            "measurement": dict(r.measurement),
            "sigma_levels": ev["sigma_levels"],
            "floors": ev["floors"],
            "fresh_sigma_sys": ev["fresh_sigma_sys"],
            "centroid_diverged": ev["centroid_diverged"],
            "outliers_above_3sigma_locked_floor": ev["outliers_above_3sigma_locked_floor"],
            "per_patch": ev["per_patch"],
            "information": dict(r.information),
            "caveats": list(r.caveats),
        }


def verify_large_n(
    doc: Mapping,
    rec: WiseLargeNFalseAlarmFile,
    locked: SigmaSysCalibration,
    unwise: UnwiseGateResult,
) -> str:
    """Offline re-derivation of a large-N file against both locked samples.

    ``doc`` is the raw JSON the record was validated from. Checks: the locked inputs (both
    file hashes and the frozen ``sigma_sys`` value, which must be the Gate #1 number
    exactly); zero Gaia DR3 id overlap with the 154 Gate #1 and the 252 unWISE controls
    (``LeakageError``); the patch layout (whole cones at ``|b| > 30 deg``, >= 12 deg apart,
    clear of LMC/SMC/M31 and of every Gate #1 / unWISE cone); the recorded nearest-patch
    distances; every control passing the declared Gate #1 cuts; each stored offset being the
    separation of its two stored positions; and every statistic of ``evaluation`` and
    ``information`` following from the stored per-star table.
    """
    li = rec.locked_inputs
    if li.sigma_sys_calibration_path != locked.path or (
        li.sigma_sys_calibration_sha256 != locked.file_sha256
    ):
        raise ProvenanceError("large-N file was evaluated against a different sigma_sys file")
    sys_locked = float(locked.sigma_sys.to_value(u.arcsec))
    if not math.isclose(li.sigma_sys_arcsec, sys_locked, rel_tol=0, abs_tol=1e-12):
        raise LeakageError(
            f"large-N floor {li.sigma_sys_arcsec} is not the locked Gate #1 sigma_sys "
            f"{sys_locked}: the frozen floor may never be refitted or replaced"
        )
    if li.unwise_gate_path != unwise.path or li.unwise_gate_sha256 != unwise.file_sha256:
        raise ProvenanceError("large-N file was checked against a different unWISE gate file")
    gate1_ids = [c.gaia_dr3_source_id for c in locked.record.controls]
    unwise_ids = [c.gaia_dr3_source_id for c in unwise.record.sample.controls]
    g1, un = gate1_prior_patches(locked), unwise_prior_patches(unwise.record)
    if (li.n_gate1_stars, li.n_gate1_patches) != (len(gate1_ids), len(g1.patch_ids)) or (
        li.n_unwise_stars,
        li.n_unwise_patches,
    ) != (len(unwise_ids), len(un.patch_ids)):
        raise ProvenanceError("large-N file records different locked sample sizes")
    disjoint = wise_large_n.assert_disjoint_from_prior_samples(
        [c.gaia_dr3_source_id for c in rec.sample.controls], gate1_ids, unwise_ids
    )
    patches = [p.model_dump() for p in rec.sample.patches]
    audit = wise_large_n.patch_layout_audit(
        patches,
        g1,
        un,
        min_abs_b=WISE_LARGE_N_MIN_ABS_B_DEG * u.deg,
        min_prior_separation=WISE_LARGE_N_MIN_PRIOR_SEPARATION_DEG * u.deg,
        min_patch_separation=WISE_LARGE_N_MIN_PATCH_SEPARATION_DEG * u.deg,
    )
    for p in rec.sample.patches:
        c = SkyCoord(l=p.l_deg * u.deg, b=p.b_deg * u.deg, frame="galactic")
        for prior, pid, stored in (
            (g1, p.nearest_gate1_patch_id, p.nearest_gate1_patch_separation_deg),
            (un, p.nearest_unwise_patch_id, p.nearest_unwise_patch_separation_deg),
        ):
            sep = c.separation(prior.centres).deg
            _close(float(sep.min()), stored, f"{p.patch_id}.nearest_{prior.name}", 1e-6)
            if prior.patch_ids[int(np.argmin(sep))] != pid:
                raise ProvenanceError(
                    f"patch {p.patch_id}: nearest {prior.name} patch is misrecorded"
                )
    cuts = unwise_fits.ControlCuts(min_abs_b=WISE_LARGE_N_MIN_ABS_B_DEG * u.deg)
    kept, _ = unwise_fits.apply_control_cuts(doc["sample"]["controls"], cuts)
    if len(kept) != rec.n_withheld:
        raise ProvenanceError("a stored control fails the declared Gate #1 cuts")
    got = wise_large_n.recompute_large_n(doc)
    if got["max_offset_separation_residual_arcsec"] > 1e-6:
        raise ProvenanceError(
            "a stored offset is not the separation of its Gaia and W3 centroid positions"
        )
    _close(got["evaluation"], doc["evaluation"], "evaluation", 1e-6)
    stored_info = {k: v for k, v in doc["information"].items() if k != "inputs"}
    _close(got["information"], stored_info, "information", 1e-6)
    fl = rec.evaluation["floors"]["locked_gate1"]
    s3, s4, s5 = (fl["screen"][k] for k in ("3", "4", "5"))
    return (
        f"{rec.n_withheld} withheld controls in {audit['n_patches']} patches (cones at |b| > "
        f"{audit['min_cone_abs_b_deg']:.2f} deg, >= {audit['min_patch_separation_deg']:.2f} deg "
        f"apart; nearest Gate #1 patch {audit['min_gate1_separation_deg']:.2f} deg, nearest "
        f"unWISE patch {audit['min_unwise_separation_deg']:.2f} deg); 0 of "
        f"{disjoint['n_fresh']} ids among the {disjoint['n_gate1_locked']} Gate #1 or the "
        f"{disjoint['n_unwise_locked']} unWISE controls; locked floor {sys_locked:.4f} arcsec "
        f"(never refitted): 3-sigma {s3['n_flagged']}/{s3['n_stars']} (95% CP upper "
        f"{s3['clopper_pearson_95'][1]:.4f}), 4-sigma {s4['n_flagged']}, 5-sigma "
        f"{s5['n_flagged']}, Rayleigh KS p = {fl['ks_rayleigh_p_value']:.3g}; all statistics "
        "recomputed from the stored per-star table"
    )


def load_large_n(survey: Survey, root: Path) -> LargeNResult | None:
    """Load and fully verify a survey's pinned large-N campaign (None if not pinned).

    Checks: file size < 5 MB; file SHA-256 == survey pin; schema; ``reproduced_archive``
    tier; content_sha256; then everything in :func:`verify_large_n`.
    """
    ir = survey.infrared
    if ir is None or ir.large_n_control_path is None:
        return None
    locked = load_sigma_sys_calibration(survey, root)
    unwise = load_unwise_gate(survey, root)
    if locked is None or unwise is None:
        raise ProvenanceError(
            "large-N campaign pinned without the locked sigma_sys calibration and unWISE gate"
        )
    path = root / ir.large_n_control_path
    if not path.is_file():
        raise ProvenanceError(
            f"large-N campaign {path} missing (scripts/run_wise_large_n_controls.py)"
        )
    raw = path.read_bytes()
    if len(raw) >= WISE_LARGE_N_MAX_BYTES:
        raise ProvenanceError(f"{ir.large_n_control_path}: {len(raw)} bytes is not < 5 MB")
    sha = hashlib.sha256(raw).hexdigest()
    if sha != ir.large_n_control_sha256:
        raise ProvenanceError(
            f"{ir.large_n_control_path}: sha256 {sha} != pinned {ir.large_n_control_sha256}"
        )
    doc = json.loads(raw)
    rec = WiseLargeNFalseAlarmFile.model_validate(doc)
    if rec.data_tier != "reproduced_archive":
        raise ProvenanceError(
            f"{ir.large_n_control_path}: data_tier {rec.data_tier!r} can never be pinned "
            "(only a promoted reproduced_archive run)"
        )
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError(f"{ir.large_n_control_path}: content_sha256 mismatch")
    detail = verify_large_n(doc, rec, locked, unwise)
    return LargeNResult(survey.id, ir.large_n_control_path, sha, rec, detail)


# ------------------------- Gaia DR4 astrometric audit overlay (v0.3 Pilot Mission 3)
@dataclass(frozen=True)
class GaiaDr4AuditInputs:
    """The locked inputs of the Gaia DR4 audit, read and verified (never written).

    ``targets`` are the 692 primaries of the locked catalog with the pinned pointing
    overlay applied in memory (ruling v0.2.1-R5): 14 corrected J2000 positions, every other
    cell verbatim.
    """

    survey_id: str
    catalog_path: str
    catalog_sha256: str
    overlay_path: str
    overlay_sha256: str
    n_corrections: int
    sentinels: tuple[gaia_dr4_audit.Sentinel, ...]
    targets: tuple[gaia_dr4_audit.AuditTarget, ...]


def gaia_dr4_sentinels(fixed_catalog) -> tuple[gaia_dr4_audit.Sentinel, ...]:
    """The sentinel targets a frozen ``fixed_catalog`` block pre-registers, for the kernel."""
    return tuple(
        gaia_dr4_audit.Sentinel(s.target_name, s.role, s.dr3_source_id)
        for s in fixed_catalog.sentinels
    )


def _gaia_dr4_mission(root: Path):
    from fermi_desk.intake.missions import load_mission

    mission = load_mission(Path(root), gaia_dr4_audit.JOB_ID)
    if mission is None or mission.spec.fixed_catalog is None:
        raise ProvenanceError(f"no fixed-catalog mission is registered for {gaia_dr4_audit.JOB_ID}")
    return mission


def load_gaia_dr4_audit_inputs(
    graph: FactorGraph, sentinels: Sequence[gaia_dr4_audit.Sentinel] | None = None
) -> GaiaDr4AuditInputs:
    """Read the audit's two locked inputs and prepare its targets. Offline, read-only.

    ``sentinels`` are the targets the frozen mission spec reports by name; when not given
    they are read from the mission registered under ``graph.root``.

    Checks, in order: exactly one survey pins the audited catalog, at the SHA-256 the
    kernel names; the catalog file hashes to that pin; the pointing overlay hashes to its
    own pin, corrects that catalog and fits it row by row (``PointingOverlay.apply``); then
    the kernel's own input checks (692 distinct targets, every sentinel in the state its
    role describes).
    """
    if sentinels is None:
        sentinels = gaia_dr4_sentinels(_gaia_dr4_mission(graph.root).spec.fixed_catalog)
    sentinels = tuple(sentinels)
    surveys = [
        s for s in graph.surveys.values() if s.catalog_path == gaia_dr4_audit.LOCKED_CATALOG_PATH
    ]
    if len(surveys) != 1:
        raise ProvenanceError(
            f"{len(surveys)} surveys pin {gaia_dr4_audit.LOCKED_CATALOG_PATH}; the Gaia DR4 "
            "audit needs exactly one"
        )
    survey = surveys[0]
    if survey.catalog_sha256 != gaia_dr4_audit.LOCKED_CATALOG_SHA256:
        raise ProvenanceError(
            f"{survey.id} pins {survey.catalog_path} at {survey.catalog_sha256}, not the "
            f"catalog the audit rules were written for "
            f"({gaia_dr4_audit.LOCKED_CATALOG_SHA256})"
        )
    primary = primary_sightings(survey, graph.root)  # verifies the catalog checksum
    overlay = load_pointing_overlay(
        graph.root,
        gaia_dr4_audit.POINTING_OVERLAY_PATH,
        gaia_dr4_audit.POINTING_OVERLAY_SHA256,
    )
    corrected = overlay.apply(primary)  # refuses an overlay that does not fit this catalog
    names = overlay.target_names
    if len(names) != gaia_dr4_audit.N_POINTING_CORRECTIONS:
        raise ProvenanceError(
            f"{overlay.path} holds {len(names)} corrections, not "
            f"{gaia_dr4_audit.N_POINTING_CORRECTIONS}"
        )
    index = {str(name): i for i, name in enumerate(primary.names)}
    positions = {
        name: (float(corrected.ra_deg[index[name]]), float(corrected.dec_deg[index[name]]))
        for name in names
    }
    path = graph.root / survey.catalog_path
    with path.open(newline="", encoding="utf-8") as handle:
        rows = [
            {key: (value if value != "" else None) for key, value in row.items()}
            for row in csv.DictReader(handle)
        ]
    return GaiaDr4AuditInputs(
        survey_id=survey.id,
        catalog_path=survey.catalog_path,
        catalog_sha256=survey.catalog_sha256,
        overlay_path=overlay.path,
        overlay_sha256=overlay.sha256,
        n_corrections=len(names),
        sentinels=sentinels,
        targets=gaia_dr4_audit.prepare_targets(rows, positions, sentinels),
    )


@dataclass(frozen=True)
class GaiaDr4OverlayResult:
    """A pinned, schema-valid and offline-recomputed Gaia DR4 overlay."""

    survey_id: str
    path: str
    file_sha256: str
    record: GaiaDr4Bl692OverlayFile
    detail: str
    n_bytes: int = 0


def gaia_dr4_mission_spec_sha256(root: Path) -> str:
    """SHA-256 of the frozen spec of the Gaia DR4 audit mission under ``root``."""
    return _gaia_dr4_mission(root).spec_sha256


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def verify_gaia_dr4_mirror_verification(
    doc: Mapping, rec: GaiaDr4Bl692OverlayFile | GaiaDr4Bl692RehearsalFile
) -> str | None:
    """Offline check of an embedded mirror verification (``None`` when none is recorded).

    Fails closed (``ProvenanceError``) unless every one of these holds:

    - ``verifier_mirror`` and ``mirror_verification`` are given together, and the verifier is
      a pinned mirror other than ``primary_mirror``;
    - ``identical`` is exactly ``True`` and the identity, astrometry and batch-count
      difference counts are all zero;
    - ``n_targets_compared`` equals the overlay's target count (692 for a promoted overlay);
    - ``report_sha256`` and ``subject_content_sha256`` are lower-case 64-hex digests;
    - ``subject_content_sha256`` is the content digest of this very document as it stood
      before the verification was embedded (``verifier_mirror`` and ``mirror_verification``
      null), so a verification cannot be transplanted from another candidate.

    The verifier's report file itself is not part of the tree; its digest is recorded.
    """
    mv, verifier = rec.mirror_verification, rec.verifier_mirror
    if mv is None and verifier is None:
        return None
    if mv is None or verifier is None:
        raise ProvenanceError("Gaia DR4 overlay: verifier_mirror and mirror_verification differ")
    if verifier == rec.primary_mirror or verifier not in GAIA_DR4_MIRRORS:
        raise ProvenanceError(
            f"Gaia DR4 overlay: verifier mirror {verifier!r} is not an independent pinned mirror "
            f"(primary {rec.primary_mirror!r})"
        )
    diffs = {
        "n_identity_differences": mv.n_identity_differences,
        "n_astrometry_differences": mv.n_astrometry_differences,
        "n_batch_count_differences": mv.n_batch_count_differences,
    }
    if mv.identical is not True or any(diffs.values()):
        raise ProvenanceError(
            f"Gaia DR4 overlay: the mirror verification is not a clean parity ({diffs}, "
            f"identical={mv.identical!r})"
        )
    if mv.n_targets_compared != rec.n_targets:
        raise ProvenanceError(
            f"Gaia DR4 overlay: the mirror verification compared {mv.n_targets_compared} "
            f"targets, the overlay holds {rec.n_targets}"
        )
    for name in ("report_sha256", "subject_content_sha256"):
        if not _HEX64.match(getattr(mv, name)):
            raise ProvenanceError(f"Gaia DR4 overlay: mirror_verification.{name} is not 64-hex")
    before = {
        key: value
        for key, value in doc.items()
        if key not in ("content_sha256", "verifier_mirror", "mirror_verification")
    }
    subject = gaia_dr4_audit.canonical_sha256(
        {**before, "verifier_mirror": None, "mirror_verification": None}
    )
    if subject != mv.subject_content_sha256:
        raise ProvenanceError(
            "Gaia DR4 overlay: mirror_verification.subject_content_sha256 is not the content "
            f"digest of this document before verification ({subject[:16]}...)"
        )
    return (
        f"dual-mirror verified: {rec.primary_mirror} primary, {verifier} re-query identical over "
        f"{mv.n_targets_compared} targets (0 identity / 0 astrometry / 0 batch-count "
        f"differences), report sha256 {mv.report_sha256[:16]}..., subject bound to this "
        f"document ({mv.subject_content_sha256[:16]}...), verified {mv.verified_at_utc}"
    )


def verify_gaia_dr4_overlay(
    doc: Mapping,
    rec: GaiaDr4Bl692OverlayFile | GaiaDr4Bl692RehearsalFile,
    inputs: GaiaDr4AuditInputs,
    *,
    mission_spec_sha256: str,
) -> str:
    """Full offline verification of a Gaia DR4 overlay document (promoted or rehearsal).

    - it is bound to the locked catalog, the pinned pointing overlay and the frozen mission
      spec by their SHA-256, and to the kernel's frozen rules and pinned tables;
    - its per-target inputs are the locked catalog's own rows, in catalog order, with the
      14 corrected positions and nothing else changed; its sentinel roles are the frozen
      spec's; a target bridges a Gaia DR3 id exactly when the catalog (or a two-parameter
      sentinel of the spec) gives it one;
    - every derived number is recomputed from the stored per-target inputs
      (``recompute_gaia_dr4_overlay``): identities, distances, EIRP ratios, classes, the
      summary, the control, the decision, the sentinel table and ``content_sha256``.

    Raises ``ProvenanceError`` on the first group of disagreements; returns a one-line
    summary otherwise.
    """
    for name, got, want in (
        ("bl_692_csv_sha256", rec.bl_692_csv_sha256, inputs.catalog_sha256),
        ("isaacson_overlay_sha256", rec.isaacson_overlay_sha256, inputs.overlay_sha256),
        ("mission_spec_sha256", rec.mission_spec_sha256, mission_spec_sha256),
        ("rule_version", rec.rule_version, gaia_dr4_audit.RULE_VERSION),
    ):
        if got != want:
            raise ProvenanceError(f"Gaia DR4 overlay {name} is {got}, expected {want}")
    if dict(rec.rules) != gaia_dr4_audit.frozen_rules():
        raise ProvenanceError("Gaia DR4 overlay rules are not the kernel's frozen rules")
    tables = sorted(t.table_name for t in rec.pinned_tables)
    if tables != sorted(gaia_dr4_audit.PINNED_TABLES):
        raise ProvenanceError("Gaia DR4 overlay pinned_tables are not the audit's pinned tables")
    stored = doc["targets"]
    if len(stored) != len(inputs.targets):
        raise ProvenanceError(
            f"Gaia DR4 overlay holds {len(stored)} targets, the locked catalog "
            f"{len(inputs.targets)}"
        )
    for target, record in zip(inputs.targets, stored, strict=True):
        block = target.target_block()
        if any(record.get(key) != value for key, value in block.items()):
            raise ProvenanceError(
                f"Gaia DR4 overlay target {target.target_index} ({target.target_name}): its "
                "name, position, magnitude or sentinel role is not the locked catalog's "
                "(with the pinned pointing overlay applied)"
            )
        if record.get("baseline") != target.baseline_block():
            raise ProvenanceError(
                f"Gaia DR4 overlay target {target.target_name}: baseline is not the locked "
                "catalog's row"
            )
        stage_a = record.get("stage_a")
        bridged = None if stage_a is None else stage_a.get("dr3_source_id")
        origin = None if stage_a is None else stage_a.get("bridge_id_origin")
        if (bridged, origin) != (target.bridge_dr3_source_id, target.bridge_id_origin):
            raise ProvenanceError(
                f"Gaia DR4 overlay target {target.target_name}: Stage A bridges "
                f"{bridged!r}, the locked inputs give {target.bridge_dr3_source_id!r}"
            )
    recomputed = gaia_dr4_audit.recompute_gaia_dr4_overlay(doc)
    mismatches = gaia_dr4_audit.overlay_mismatches(doc, recomputed)
    if mismatches:
        raise ProvenanceError(
            "Gaia DR4 overlay disagrees with its own offline recomputation: "
            + "; ".join(mismatches[:5])
        )
    # After the content digest is known to be right: the subject binding hashes the same body.
    mirror = verify_gaia_dr4_mirror_verification(doc, rec) or (
        f"single mirror ({rec.primary_mirror}): no verification re-query is recorded"
    )
    summary, decision = recomputed["summary"], recomputed["decision"]
    identity, outcome = summary["identity_status"], summary["outcome_class"]
    base = summary["dr3_parallax_baseline"]
    return (
        f"{summary['n_distinct_targets']} distinct targets ({summary['n_pointing_corrected']} "
        f"corrected pointings), {summary['n_bridge_dr3_ids']} DR3 ids bridged; identity "
        f"matched {identity['matched']} / ambiguous {identity['ambiguous_match']} / unmatched "
        f"{identity['unmatched']}; DR4 distance for {summary['dr4_dist_source']['gaia_dr4_inverse_parallax']}, "
        f"legacy fallback for {summary['dr4_dist_source']['legacy_fallback']}; DR3-parallax "
        f"baseline: {base['n_major_eirp_shift']} major EIRP shift(s), "
        f"{base['n_hip1692_class_jump']} HIP 1692-class; first Gaia parallax "
        f"{outcome['first_gaia_parallax']}; position control "
        f"{recomputed['controls']['n_controls_recovered']}/{recomputed['controls']['n_controls']}; "
        f"decision {decision['outcome']}; every derived value and content_sha256 recomputed "
        f"from the stored per-target inputs; {mirror}"
    )


def load_gaia_dr4_overlay(graph: FactorGraph) -> GaiaDr4OverlayResult | None:
    """Load and fully verify the pinned Gaia DR4 overlay (``None`` if no survey pins one).

    Checks: file size < 5 MB; file SHA-256 == survey pin; strict schema
    (``reproduced_archive``, clean commit, 692 targets, every batch ``ok``, string-only 64-bit
    ids, canonical ``"true"`` / ``"false"`` flags); then everything in
    :func:`verify_gaia_dr4_overlay`, including the embedded mirror verification
    (:func:`verify_gaia_dr4_mirror_verification`).
    """
    pinned = [s for s in graph.surveys.values() if s.gaia_dr4_overlay_path is not None]
    if not pinned:
        return None
    if len(pinned) != 1:
        raise ProvenanceError("more than one survey pins a Gaia DR4 overlay")
    survey = pinned[0]
    rel = survey.gaia_dr4_overlay_path
    if rel != GAIA_DR4_OVERLAY_PATH:
        raise ProvenanceError(f"{survey.id}: a Gaia DR4 overlay lives at {GAIA_DR4_OVERLAY_PATH}")
    path = graph.root / rel
    if not path.is_file():
        raise ProvenanceError(
            f"Gaia DR4 overlay {rel} missing (scripts/run_gaia_dr4_bl692_audit.py)"
        )
    raw = path.read_bytes()
    if len(raw) >= GAIA_DR4_OVERLAY_MAX_BYTES:
        raise ProvenanceError(f"{rel}: {len(raw)} bytes is not < 5 MB")
    sha = hashlib.sha256(raw).hexdigest()
    if sha != survey.gaia_dr4_overlay_sha256:
        raise ProvenanceError(f"{rel}: sha256 {sha} != pinned {survey.gaia_dr4_overlay_sha256}")
    doc = json.loads(raw)
    rec = GaiaDr4Bl692OverlayFile.model_validate(doc)
    inputs = load_gaia_dr4_audit_inputs(graph)
    if inputs.survey_id != survey.id:
        raise ProvenanceError(f"{rel} is pinned by {survey.id}, not the survey it audits")
    detail = verify_gaia_dr4_overlay(
        doc, rec, inputs, mission_spec_sha256=gaia_dr4_mission_spec_sha256(graph.root)
    )
    return GaiaDr4OverlayResult(survey.id, rel, sha, rec, detail, len(raw))


def load_gaia_dr4_distances(
    survey: Survey, targets: TargetTable, root: Path
) -> tuple[np.ndarray, str] | None:
    """Checksum-verified Gaia DR4 inverse-parallax distances aligned to ``targets.names``.

    Decision 3 (v0.4.0a): used ONLY as a non-destructive interval input to widen a
    target's lower bound to ``l_j = 0`` when the DR4 distance pushes it past a mark's
    horizon. Entries without a DR4 distance are ``np.nan``; locked catalog distances
    are never modified.
    """
    if survey.gaia_dr4_overlay_path is None:
        return None
    path = root / survey.gaia_dr4_overlay_path
    if not path.is_file():
        raise ProvenanceError(f"Gaia DR4 overlay {survey.gaia_dr4_overlay_path} missing")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != survey.gaia_dr4_overlay_sha256:
        raise ProvenanceError(
            f"{survey.gaia_dr4_overlay_path}: sha256 {sha} != pinned "
            f"{survey.gaia_dr4_overlay_sha256}"
        )
    doc = json.loads(raw)
    by_name: dict[str, float | None] = {
        str(t["target_name"]): t.get("result", {}).get("d_dr4_pc") for t in doc.get("targets", [])
    }
    dists = np.full(len(targets), np.nan, dtype=float)
    for i, name in enumerate(targets.names):
        val = by_name.get(str(name))
        if val is not None:
            fval = float(val)
            if not math.isfinite(fval) or fval <= 0.0:
                raise SchemaValidationError(
                    f"Gaia DR4 overlay target {name!r} has non-positive distance {val!r}"
                )
            dists[i] = fval
    return dists, sha


def _check_gaia_dr4_overlay_promotion(graph: FactorGraph) -> str:
    """The Gaia DR4 overlay must be absent, or pinned and fully re-verified.

    Unpinned (v0.3.0e-prep) it passes with a note. Once a survey pins it (v0.3.0e), the
    SHA-256, the < 5 MB cap, the strict schema, the 692-distinct-target check, the embedded
    mirror verification and the offline recomputation are all enforced here. A file at the
    overlay path that no survey pins is an error.
    """
    pinned = [s for s in graph.surveys.values() if s.gaia_dr4_overlay_path is not None]
    if (graph.root / GAIA_DR4_OVERLAY_PATH).is_file() and not pinned:
        raise ProvenanceError(
            f"{GAIA_DR4_OVERLAY_PATH} exists but no survey pins its SHA-256 "
            "(gaia_dr4_overlay_path / gaia_dr4_overlay_sha256 in data/surveys/)"
        )
    if not pinned:
        inputs = load_gaia_dr4_audit_inputs(graph)
        return (
            f"not promoted yet - belongs to v0.3.0e Part B: no survey pins a Gaia DR4 overlay "
            f"and {GAIA_DR4_OVERLAY_PATH} is absent (scripts/run_gaia_dr4_bl692_audit.py "
            f"--fetch, then --promote-from); locked inputs verified: {len(inputs.targets)} "
            f"targets, {inputs.n_corrections} pointing corrections applied in memory; once "
            "pinned, SHA-256, strict schema (string-only 64-bit ids), 692 distinct targets "
            "and offline recomputation are enforced automatically"
        )
    result = load_gaia_dr4_overlay(graph)
    assert result is not None
    rec = result.record
    status = "DUAL-MIRROR VERIFIED" if rec.mirror_verification is not None else "single mirror"
    return (
        f"pinned by {result.survey_id} -> {result.path}: sha256 {result.file_sha256[:16]}..., "
        f"{result.n_bytes:,} bytes (< 5 MB), {rec.data_tier}, git {rec.code_git_sha[:12]}, "
        f"content_sha256 {rec.content_sha256[:16]}..., primary mirror {rec.primary_mirror}"
        f"{', verified on ' + rec.verifier_mirror if rec.verifier_mirror else ''} [{status}]; "
        f"{result.detail}"
    )


# ------------------------------------ Fixed-power stratified recovery (v0.4.0b-prep)
def seal_fixed_power_recovery(doc: Mapping) -> dict:
    """Return ``doc`` with ``content_sha256`` recomputed over every other field."""
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return {**body, "content_sha256": _canonical_sha256(body)}


def fixed_power_recovery_bytes(doc: Mapping) -> bytes:
    """Canonical compact UTF-8 JSON bytes of a fixed-power recovery artifact."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


@dataclass(frozen=True)
class FixedPowerRecoveryResult:
    """Verified fixed-power stratified injection-recovery artifact and its pure model."""

    survey_id: str
    path: str
    file_sha256: str
    n_bytes: int
    record: FixedPowerRecoveryFile
    detail: str
    recovery_model: radio.RecoveryModel


def _parse_utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def build_recovery_model(
    rec: FixedPowerRecoveryFile, file_sha256: str | None
) -> radio.RecoveryModel:
    """Convert a validated ``FixedPowerRecoveryFile`` into a pure ``radio.RecoveryModel``."""
    frozen_before = _parse_utc(rec.frozen_at_utc) < _parse_utc(rec.earliest_injection_utc)
    bins = tuple(
        radio.StratifiedRecoveryBin(
            stratum_id=s.stratum_id,
            hi_noise_tier=s.hi_noise_tier,
            eirp_ratio_bin_lo=s.eirp_ratio_bin_lo,
            eirp_ratio_bin_hi=s.eirp_ratio_bin_hi,
            lo=s.clopper_pearson_95_lo,
            point=s.recovery_point,
            hi=s.clopper_pearson_95_hi,
            off_axis_theta_arcmin_range=s.off_axis_theta_arcmin_range,
        )
        for s in rec.strata
    )
    return radio.stratified_injection_recovery(
        data_tier=rec.data_tier,
        source_sha256=file_sha256,
        signal_class_sha256=rec.signal_class_sha256,
        frozen_before_injections=frozen_before,
        strata=bins,
        target_stratum=tuple(rec.target_stratum),
        off_axis_recovery_verified=rec.off_axis_recovery_verified,
    )


def verify_fixed_power_recovery(
    doc: Mapping,
    rec: FixedPowerRecoveryFile,
    survey: Survey,
    *,
    require_reproduced_archive: bool = True,
) -> str:
    """Re-verify a fixed-power recovery artifact completely offline.

    Checks survey/catalog binding, content_sha256, blinding order (for promoted runs),
    per-stratum recovery rates and exact 95% Clopper-Pearson intervals, decoy false-positive
    statistics, and ``len(target_stratum) == survey.n_targets``.
    """
    if rec.survey_id != survey.id:
        raise ProvenanceError(
            f"fixed-power recovery survey_id {rec.survey_id!r} != survey {survey.id!r}"
        )
    if survey.catalog_sha256 is not None and rec.catalog_sha256 != survey.catalog_sha256:
        raise ProvenanceError(
            f"fixed-power recovery catalog_sha256 {rec.catalog_sha256[:16]}... != "
            f"survey catalog_sha256 {survey.catalog_sha256[:16]}..."
        )
    if len(rec.target_stratum) != survey.n_targets:
        raise SchemaValidationError(
            f"fixed-power recovery target_stratum length {len(rec.target_stratum)} != "
            f"survey.n_targets {survey.n_targets}"
        )
    n_observed = sum(lbl != FIXED_POWER_UNOBSERVED_STRATUM for lbl in rec.target_stratum)
    if n_observed < FIXED_POWER_RECOVERY_MIN_OBSERVED:
        raise ProvenanceError(
            f"fixed-power recovery observed targets {n_observed} < minimum "
            f"{FIXED_POWER_RECOVERY_MIN_OBSERVED} "
            f"({len(rec.target_stratum) - n_observed} marked {FIXED_POWER_UNOBSERVED_STRATUM!r})"
        )
    if require_reproduced_archive and rec.data_tier != "reproduced_archive":
        raise ProvenanceError(
            f"fixed-power recovery data_tier {rec.data_tier!r} cannot be pinned "
            "(only a promoted reproduced_archive artifact)"
        )
    if _parse_utc(rec.frozen_at_utc) >= _parse_utc(rec.earliest_injection_utc) and (
        require_reproduced_archive or rec.data_tier == "reproduced_archive"
    ):
        raise LeakageError(
            f"unblinded fixed-power recovery: frozen_at_utc ({rec.frozen_at_utc}) >= "
            f"earliest_injection_utc ({rec.earliest_injection_utc})"
        )
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError("fixed-power recovery content_sha256 mismatch")

    total_inj = 0
    total_rec = 0
    for s in rec.strata:
        expected_pt = s.n_recovered / s.n_injected
        if abs(s.recovery_point - expected_pt) > 1e-9:
            raise ProvenanceError(
                f"stratum {s.stratum_id!r}: recovery_point {s.recovery_point} != "
                f"n_recovered/n_injected ({expected_pt})"
            )
        cp_lo, cp_hi = hephaistos.clopper_pearson(s.n_recovered, s.n_injected, cl=0.95)
        if (
            abs(s.clopper_pearson_95_lo - cp_lo) > 1e-9
            or abs(s.clopper_pearson_95_hi - cp_hi) > 1e-9
        ):
            raise ProvenanceError(
                f"stratum {s.stratum_id!r}: Clopper-Pearson 95% interval "
                f"({s.clopper_pearson_95_lo}, {s.clopper_pearson_95_hi}) != "
                f"recomputed ({cp_lo}, {cp_hi})"
            )
        total_inj += s.n_injected
        total_rec += s.n_recovered

    dec = rec.zero_injection_decoys
    if dec.n_decoys == 0:
        exp_fpr = 0.0
        exp_cp = (0.0, 1.0)
    else:
        exp_fpr = dec.n_false_positives / dec.n_decoys
        exp_cp = hephaistos.clopper_pearson(dec.n_false_positives, dec.n_decoys, cl=0.95)
    if abs(dec.false_positive_rate - exp_fpr) > 1e-9:
        raise ProvenanceError(
            f"zero_injection_decoys.false_positive_rate {dec.false_positive_rate} != {exp_fpr}"
        )
    if (
        abs(dec.clopper_pearson_95[0] - exp_cp[0]) > 1e-9
        or abs(dec.clopper_pearson_95[1] - exp_cp[1]) > 1e-9
    ):
        raise ProvenanceError(
            f"zero_injection_decoys.clopper_pearson_95 {dec.clopper_pearson_95} != "
            f"recomputed {exp_cp}"
        )
    off_axis = "off_axis_verified" if rec.off_axis_recovery_verified else "primaries_only"
    return (
        f"{len(rec.strata)} strata ({total_rec}/{total_inj} recovered, Clopper-Pearson 95% "
        f"recomputed), decoys {dec.n_false_positives}/{dec.n_decoys}, "
        f"targets {n_observed}/{len(rec.target_stratum)} observed, {off_axis}, "
        f"frozen {rec.frozen_at_utc} before {rec.earliest_injection_utc}"
    )


def load_fixed_power_recovery_file(
    path: Path,
    survey: Survey,
    *,
    expected_sha256: str | None = None,
    require_reproduced_archive: bool = False,
) -> FixedPowerRecoveryResult:
    """Load and offline-verify a fixed-power recovery JSON file from disk."""
    if not path.is_file():
        raise ProvenanceError(f"fixed-power recovery artifact {path} does not exist")
    raw = path.read_bytes()
    if len(raw) >= FIXED_POWER_RECOVERY_MAX_BYTES:
        raise ProvenanceError(
            f"{path}: {len(raw)} bytes is not strictly below {FIXED_POWER_RECOVERY_MAX_BYTES}"
        )
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and sha != expected_sha256:
        raise ProvenanceError(f"{path}: sha256 {sha} != pinned {expected_sha256}")
    doc = json.loads(raw)
    rec = FixedPowerRecoveryFile.model_validate(doc)
    detail = verify_fixed_power_recovery(
        doc, rec, survey, require_reproduced_archive=require_reproduced_archive
    )
    model = build_recovery_model(rec, sha)
    return FixedPowerRecoveryResult(
        survey_id=survey.id,
        path=path.as_posix(),
        file_sha256=sha,
        n_bytes=len(raw),
        record=rec,
        detail=detail,
        recovery_model=model,
    )


def load_fixed_power_recovery(survey: Survey, root: Path) -> FixedPowerRecoveryResult | None:
    """Load and fully verify a radio survey's pinned fixed-power recovery artifact (or None)."""
    if survey.fixed_power_recovery_path is None:
        return None
    path = root / survey.fixed_power_recovery_path
    res = load_fixed_power_recovery_file(
        path,
        survey,
        expected_sha256=survey.fixed_power_recovery_sha256,
        require_reproduced_archive=True,
    )
    return FixedPowerRecoveryResult(
        survey_id=res.survey_id,
        path=survey.fixed_power_recovery_path,
        file_sha256=res.file_sha256,
        n_bytes=res.n_bytes,
        record=res.record,
        detail=res.detail,
        recovery_model=res.recovery_model,
    )


def _check_fixed_power_recovery_promotion(graph: FactorGraph) -> str:
    """The BL-692 fixed-power recovery artifact must be absent, or pinned and re-verified."""
    pinned = [s for s in graph.surveys.values() if s.fixed_power_recovery_path is not None]
    present = (graph.root / FIXED_POWER_RECOVERY_PATH).is_file()
    if present and FIXED_POWER_RECOVERY_PATH not in {s.fixed_power_recovery_path for s in pinned}:
        raise ProvenanceError(
            f"{FIXED_POWER_RECOVERY_PATH} exists but no survey pins its SHA-256 "
            "(fixed_power_recovery_path / fixed_power_recovery_sha256 in data/surveys/)"
        )
    if not pinned:
        return (
            "unpinned; fixed_power_eirp uses ideal_radiometer [illustrative_calibration] "
            "(scripts/run_bl692_recovery_audit.py --dry-run to rehearse offline; once pinned, "
            "SHA-256, blinding order, Clopper-Pearson intervals and decoy stats are enforced)"
        )
    rows = []
    for s in pinned:
        res = load_fixed_power_recovery(s, graph.root)
        assert res is not None
        rows.append(
            f"{s.id} -> {res.path}: sha256 {res.file_sha256[:16]}..., {res.n_bytes:,} bytes, "
            f"{res.record.data_tier}, git {res.record.code_git_sha[:12]}; {res.detail}"
        )
    return "pinned by " + "; ".join(rows)


# --------------------------------------------------------------------- validation
@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


def _check_provenance_json(survey: Survey, root: Path) -> str:
    if survey.catalog_provenance_path is None:
        raise ProvenanceError(f"{survey.id}: no catalog_provenance_path")
    prov = json.loads((root / survey.catalog_provenance_path).read_text(encoding="utf-8"))
    if prov.get("output_sha256") != survey.catalog_sha256:
        raise ProvenanceError(f"{survey.id}: provenance output_sha256 != pinned catalog_sha256")
    if prov.get("data_tier") != survey.data_tier:
        raise ProvenanceError(f"{survey.id}: provenance data_tier != survey data_tier")
    if prov.get("row_count") != survey.n_targets:
        raise ProvenanceError(f"{survey.id}: provenance row_count != n_targets")
    return f"sources={sorted((prov.get('sources') or {}).values(), key=str)}"


def _check_flux_limit(survey: Survey) -> str:
    """minimum_flux_limit_jy must equal the radiometer-equation S_min for a 1 Hz transmitter."""
    rs = survey.radio_sensitivity
    s_min = (
        rs.snr_threshold
        * rs.sefd
        * np.sqrt(rs.channel_bandwidth / (rs.n_pol * rs.integration_time))
        / (1 * u.Hz)
    ).to(u.Jy)
    if not math.isclose(s_min.value, survey.minimum_flux_limit_jy, rel_tol=0.05):
        raise ProvenanceError(
            f"{survey.id}: minimum_flux_limit_jy={survey.minimum_flux_limit_jy} but radiometer "
            f"equation gives {s_min:.3f} (1 Hz transmitter)"
        )
    return (
        f"declared {survey.minimum_flux_limit_jy} Jy; radiometer equation {s_min:.3f} (within 5%)"
    )


def _check_anchor_claim(survey: Survey, root: Path, claim_path: str) -> str:
    claim = _read_yaml(root / claim_path)
    df = pd.read_csv(verify_catalog_checksum(survey, root))
    rows = df[df["target_name"] == claim["target_name"]]
    if len(rows) != 1:
        raise ProvenanceError(f"{claim_path}: target {claim['target_name']!r} not in catalog")
    row = rows.iloc[0]
    checked = []
    for d in claim.get("distances", []):
        if "data_tier" not in d:
            raise ProvenanceError(f"{claim_path}: distance {d.get('label')} lacks data_tier")
        col = d.get("catalog_column")
        if col:
            if not math.isclose(float(row[col]), float(d["value_pc"]), rel_tol=1e-6):
                raise ProvenanceError(
                    f"{claim_path}: {d['label']}={d['value_pc']} disagrees with catalog "
                    f"{col}={row[col]}"
                )
            checked.append(f"{d['label']}={d['value_pc']} pc")
    return f"{claim['target_name']}: " + ", ".join(checked)


def _check_finite_disk_geometry(reg: ParameterRegistry) -> str:
    """Registry Galactic-structure defaults must build a valid finite_disk_3d model (offline)."""

    def q(pid: str) -> u.Quantity:
        p = reg.get(pid)
        if p.default is None:
            raise SchemaValidationError(f"{pid}: finite_disk_3d needs a registry default")
        return p.quantity(p.default)

    geo = {}
    for profile in DISK_PROFILES:
        model = ExpansionModel(
            FINITE_DISK,
            origin_rate=1.0 / (u.kpc**2 * u.Gyr),
            expansion_speed=0.01 * u.dimensionless_unscaled,
            lookback=1.0e-3 * u.Gyr,
            scale_height=q("disk_scale_height_pc"),
            solar_height=q("solar_height_pc"),
            disk_profile=profile,
            disk_radius=q("galactic_disk_radius_kpc"),
            solar_galactocentric_radius=q("solar_galactocentric_radius_kpc"),
            radial_scale_length=q("galactic_radial_scale_length_kpc"),
        )
        geo[profile] = model.finite_disk_summary()
    g = geo["exponential"]
    return (
        f"R_gal = {g['galactic_disk_radius_kpc']:g} kpc, Sun at (R, Z) = "
        f"({g['solar_cylindrical_radius_kpc']:.5f}, {g['solar_height_kpc']:.4f}) kpc "
        f"(R_0 = {g['solar_galactocentric_distance_kpc']:g} kpc), h_z = "
        f"{g['scale_height_kpc']:g} kpc, R_d = {g['radial_scale_length_kpc']:g} kpc; profiles "
        f"{list(geo)} build offline (astropy Galactocentric frame, no network)"
    )


def _check_merge_policy_contract(graph: FactorGraph) -> str:
    """Self-test of the pointing merge policy contract (offline, no data needed)."""
    for call in (
        lambda: validate_pointing_merge_policy("keep_first"),
        lambda: resolve_pointing_groups(list(graph.surveys.values()), "keep_first"),
    ):
        try:
            call()
        except MergePolicyError:
            continue
        raise DoubleCountingError("keep_first was accepted as a pointing merge policy")
    res = resolve_pointing_groups(list(graph.surveys.values()))
    ext = [s.id for s in graph.surveys.values() if s.is_pointing_extension]
    return (
        f"default {res.policy}; allowed {list(POINTING_MERGE_POLICIES)}; keep_first refused "
        f"(MergePolicyError); declared pointing extensions: {ext or 'none'}"
    )


def _check_background_promotion(graph: FactorGraph) -> str:
    """The canonical background summary must be either absent or pinned by a survey."""
    pinned = [s for s in graph.surveys.values() if s.background_summary_path is not None]
    present = (graph.root / BACKGROUND_SUMMARY_PATH).is_file()
    if present and BACKGROUND_SUMMARY_PATH not in {s.background_summary_path for s in pinned}:
        raise ProvenanceError(
            f"{BACKGROUND_SUMMARY_PATH} exists but no survey pins its SHA-256 "
            "(background_summary_path / background_summary_sha256 in data/surveys/)"
        )
    if not pinned:
        return (
            f"not promoted yet: no survey pins a background summary and {BACKGROUND_SUMMARY_PATH} "
            "is absent (scripts/fetch_wlodarczyk_sroka_288k.py --fetch, then --promote-from); "
            "once pinned, SHA-256, "
            "schema and offline recomputation are enforced automatically"
        )
    return "pinned by " + ", ".join(f"{s.id} -> {s.background_summary_path}" for s in pinned)


def _check_unwise_gate_promotion(graph: FactorGraph) -> str:
    """The unWISE W3 gate artifact must be absent, or pinned and fully re-verified.

    Unpinned (v0.2.2a) it passes with a note. Once a survey pins it, the SHA-256, the schema
    with its zero-leakage timestamp ordering, disjointness from the locked
    ``wise_sigma_sys_control.json`` and the offline recomputation are all enforced here.
    """
    pinned = [
        s
        for s in graph.surveys.values()
        if s.infrared is not None and s.infrared.unwise_gate_path is not None
    ]
    present = (graph.root / UNWISE_GATE_PATH).is_file()
    if present and UNWISE_GATE_PATH not in {s.infrared.unwise_gate_path for s in pinned}:
        raise ProvenanceError(
            f"{UNWISE_GATE_PATH} exists but no survey pins its SHA-256 "
            "(infrared.unwise_gate_path / unwise_gate_sha256 in data/surveys/)"
        )
    if not pinned:
        return (
            f"not promoted yet - belongs to v0.2.2b: no survey pins an unWISE gate and "
            f"{UNWISE_GATE_PATH} is absent (scripts/run_unwise_gate.py --fetch, then "
            "--promote-from); once pinned, SHA-256, zero-leakage timestamp ordering, "
            "disjointness from wise_sigma_sys_control.json and offline recomputation are "
            "enforced automatically"
        )
    rows = []
    for s in pinned:
        g = load_unwise_gate(s, graph.root)
        assert g is not None
        rows.append(
            f"{s.id} -> {g.path}: sha256 {g.file_sha256[:16]}..., {g.record.data_tier}, git "
            f"{g.record.code_git_sha[:12]}; {g.detail}"
        )
    return "pinned by " + "; ".join(rows)


def _check_large_n_promotion(graph: FactorGraph) -> str:
    """The large-N false-alarm artifact must be absent, or pinned and fully re-verified.

    Unpinned (v0.2.3a Phase 0) it passes with a note. Once a survey pins it, the SHA-256, the
    schema, zero Gaia DR3 id overlap with Gate #1 and the unWISE gate, ``n_withheld >= 1000``
    and the offline recomputation are all enforced here.
    """
    pinned = [
        s
        for s in graph.surveys.values()
        if s.infrared is not None and s.infrared.large_n_control_path is not None
    ]
    present = (graph.root / WISE_LARGE_N_PATH).is_file()
    if present and WISE_LARGE_N_PATH not in {s.infrared.large_n_control_path for s in pinned}:
        raise ProvenanceError(
            f"{WISE_LARGE_N_PATH} exists but no survey pins its SHA-256 "
            "(infrared.large_n_control_path / large_n_control_sha256 in data/surveys/)"
        )
    if not pinned:
        return (
            f"not promoted yet - belongs to Phase 1: no survey pins a large-N campaign and "
            f"{WISE_LARGE_N_PATH} is absent (scripts/run_wise_large_n_controls.py --fetch, then "
            "--promote-from); once pinned, SHA-256, zero Gaia id overlap with Gate #1 and "
            f"unWISE, n_withheld >= {WISE_LARGE_N_MIN_WITHHELD} and offline recomputation are "
            "enforced automatically"
        )
    rows = []
    for s in pinned:
        g = load_large_n(s, graph.root)
        assert g is not None
        if g.record.n_withheld < WISE_LARGE_N_MIN_WITHHELD:
            raise ProvenanceError(f"{g.path}: n_withheld {g.record.n_withheld} < 1000")
        rows.append(
            f"{s.id} -> {g.path}: sha256 {g.file_sha256[:16]}..., {g.record.data_tier}, git "
            f"{g.record.code_git_sha[:12]}; {g.detail}"
        )
    return "pinned by " + "; ".join(rows)


def _check_pointing_corrections(graph: FactorGraph, survey: Survey) -> str:
    """The pinned pointing-correction overlay (ruling v0.2.1-R5), end to end and offline.

    SHA-256 pin, schema, fit to the locked catalog (which is only read), and the state of
    the promoted summary: every corrected cone must have been queried at the overlay's
    coordinates (re-derived in ``_overlay_primaries``).
    """
    parent = graph.surveys[survey.parent_pointing_survey_id or ""]
    overlay = survey_pointing_overlay(survey, graph.root)
    if overlay is None:
        raise ProvenanceError(f"{survey.id} pins no pointing corrections")
    prim = primary_sightings(parent, graph.root)
    rows = overlay.corrected_pointings(prim)
    pc = load_background_summary(survey, parent, graph.root).pointing_corrections()
    head = (
        f"sha256 {overlay.sha256[:16]}... pinned by {survey.id} ({overlay.record.ruling}); "
        f"{len(rows)} corrections fit the locked {parent.catalog_path} ({prim.sha256[:8]}..., "
        "read-only)"
    )
    if not pc["artifact_built_with_overlay"]:
        return (
            f"{head}; promoted summary PREDATES the overlay: 0/{len(rows)} cones corrected, "
            f"{pc['n_uncorrected_pointings']} uncorrected flipped cone(s) - re-run "
            "scripts/fetch_wlodarczyk_sroka_288k.py --fetch, then --promote-from"
        )
    decs = [c["cone_dec_deg"] for c in pc["corrected_pointings"]]
    return (
        f"{head}; promoted summary: {pc['n_corrected_pointings']}/{len(rows)} cones fetched at "
        f"the corrected coordinates (cone dec {min(decs):+.4f} .. {max(decs):+.4f} deg), "
        f"{pc['n_uncorrected_pointings']} uncorrected"
    )


def _check_lookback_prior(reg: ParameterRegistry) -> str:
    p = reg.get("lookback_window_gyr")
    lo, hi = p.marginalization_log_bounds  # raises SchemaValidationError if undeclared
    if p.default is not None and not lo <= p.default <= hi:
        raise SchemaValidationError(
            f"lookback default {p.default} lies outside its marginalisation prior [{lo}, {hi}]"
        )
    return (
        f"log-uniform T in [{lo * 1e6:g} kyr, {hi * 1e3:g} Myr] (effective bounds after the "
        f"log_floor rule; unit {p.unit}); fixed default {p.default:g} {p.unit} lies inside"
    )


def run_validation(root: Path | None = None, only: set[str] | None = None) -> list[CheckResult]:
    """Run every schema / unit / checksum check, collecting failures instead of stopping.

    ``only`` (default ``None``: every check) names the rows to run. A row not named is
    neither executed nor returned, so a caller that needs one row does not pay for the
    artifact re-verifications behind the others. The factor graph is always loaded, and a
    load failure is always reported.
    """
    results: list[CheckResult] = []

    def record(name: str, fn: Callable[[], str]) -> None:
        if only is not None and name not in only:
            return
        try:
            results.append(CheckResult(name, True, fn()))
        except (FermiDeskError, FileNotFoundError, KeyError, ValueError) as exc:
            results.append(CheckResult(name, False, f"{type(exc).__name__}: {exc}"))

    try:
        graph = load_factor_graph(root)
    except (FermiDeskError, FileNotFoundError, ValueError) as exc:
        return [CheckResult("load_factor_graph", False, f"{type(exc).__name__}: {exc}")]

    reg = graph.registry
    record("parameters.yaml", lambda: f"{len(reg.parameters)} parameters, all units parsed")
    for p in reg.parameters:
        record(
            f"unit:{p.id}",
            lambda p=p: f"{p.unit!r} -> {p.astropy_unit.to_string() or 'dimensionless_unscaled'}",
        )
    record("finite_disk_geometry", lambda: _check_finite_disk_geometry(reg))
    record("lookback_marginalization_prior", lambda: _check_lookback_prior(reg))
    for h in graph.hypotheses.values():
        label = "QUARANTINED (monoculture_audit present)" if h.is_quarantined else "scorable"
        record(f"hypothesis:{h.id}", lambda h=h, label=label: f"tier {h.tier}, {label}")
    primary_radio_surveys = [
        s for s in graph.surveys.values() if s.channel == "radio" and not s.is_pointing_extension
    ]
    for m in graph.radio_marks.values():

        def _check_mark(m: RadioSignalMark = m) -> str:
            for sv in primary_radio_surveys:
                check_mark_survey_eligibility(m, sv)
            return (
                f"beacon_eirp_w={m.beacon_eirp_w:.3e} W, "
                f"{m.rest_frequency_mhz} MHz ({m.frequency_frame}), "
                f"class {m.signal_class_sha256[:12]}..., applies_to={len(m.applies_to)}"
            )

        record(f"radio_mark:{m.id}", _check_mark)
    for s in graph.surveys.values():
        record(f"survey:{s.id}", lambda s=s: f"{s.channel}, {s.pointing_group_id}, {s.data_tier}")
    record(
        "pointing_group_ids unique",
        lambda: (
            check_pointing_groups(list(graph.surveys.values()))
            and f"{len({s.pointing_group_id for s in graph.surveys.values()})} distinct groups"
        ),
    )
    record("pointing_merge_policy", lambda: _check_merge_policy_contract(graph))
    record("background_field_promotion", lambda: _check_background_promotion(graph))
    record("unwise_gate_promotion", lambda: _check_unwise_gate_promotion(graph))
    record("large_n_wise_promotion", lambda: _check_large_n_promotion(graph))
    record("gaia_dr4_overlay_promotion", lambda: _check_gaia_dr4_overlay_promotion(graph))
    record(
        "fixed_power_recovery_promotion",
        lambda: _check_fixed_power_recovery_promotion(graph),
    )
    for s in graph.surveys.values():
        if s.background_summary_path is not None:

            def _background(s: Survey = s) -> str:
                parent = graph.surveys[s.parent_pointing_survey_id or ""]
                bf = load_background_summary(s, parent, graph.root)
                return (
                    f"sha256 {bf.file_sha256[:16]}..., {bf.record.data_tier}, git "
                    f"{bf.record.code_git_sha[:12]}; {bf.detail}"
                )

            record(f"background_summary:{s.background_summary_path}", _background)
        if s.pointing_corrections_path is not None:
            record(
                f"pointing_corrections:{s.pointing_corrections_path}",
                lambda s=s: _check_pointing_corrections(graph, s),
            )
        if s.catalog_path:
            record(
                f"checksum:{s.catalog_path}",
                lambda s=s: f"sha256 {verify_catalog_checksum(s, graph.root) and s.catalog_sha256}",
            )
            record(
                f"catalog_schema:{s.id}",
                lambda s=s: f"{len(load_targets(s, graph.root))} targets, tier {s.data_tier}",
            )
            record(f"provenance:{s.id}", lambda s=s: _check_provenance_json(s, graph.root))
            if s.radio_sensitivity is not None and s.minimum_flux_limit_jy is not None:
                record(f"flux_limit:{s.id}", lambda s=s: _check_flux_limit(s))
            for cp in s.anchor_claims:
                record(
                    f"anchor_claim:{cp}", lambda s=s, cp=cp: _check_anchor_claim(s, graph.root, cp)
                )
        if s.infrared is not None and s.infrared.sigma_sys_calibration_path is not None:

            def _calib(s: Survey = s) -> str:
                cal = load_sigma_sys_calibration(s, graph.root)
                assert cal is not None
                return (
                    f"sha256 {cal.file_sha256[:16]}..., {cal.record.data_tier}, "
                    f"git {cal.record.code_git_sha[:12]}, {cal.record.n_controls} controls / "
                    f"{cal.record.n_patches_with_controls} patches; "
                    + _recompute_sigma_sys(cal.record)
                )

            record(f"sigma_sys_calibration:{s.infrared.sigma_sys_calibration_path}", _calib)
        if s.infrared is not None and s.infrared.fits_gate2_path is not None:

            def _gate2(s: Survey = s) -> str:
                locked = load_sigma_sys_calibration(s, graph.root)
                g = load_fits_gate2(s, graph.root)
                assert g is not None and locked is not None
                return (
                    f"sha256 {g.file_sha256[:16]}..., {g.record.data_tier}, git "
                    f"{g.record.code_git_sha[:12]}, {g.record.fetch.n_ok}/"
                    f"{g.record.fetch.n_requested} cutouts; "
                    + _recompute_fits_gate2(g.record, locked)
                )

            record(f"fits_gate2:{s.infrared.fits_gate2_path}", _gate2)
        if s.sensitivity_ledger_path is not None:

            def _ledger(s: Survey = s) -> str:
                loaded = load_sensitivity_ledger(s, graph.root)
                assert loaded is not None
                return (
                    f"sha256 {loaded.file_sha256[:16]}..., {loaded.record.data_tier}, "
                    f"{len(loaded.record.rows)} beams, {len(loaded.record.target_beam_links)} links, "
                    f"{loaded.beam_ledger.n_quarantined_extragalactic} quarantined"
                )

            record(f"sensitivity_ledger:{s.sensitivity_ledger_path}", _ledger)
        if s.commensal_gate_claim_id is not None:

            def _commensal(s: Survey = s) -> str:
                claim = load_cosmic_table3_claim(graph.root)
                ledger = (
                    load_sensitivity_ledger(s, graph.root)
                    if s.sensitivity_ledger_path is not None
                    else None
                )
                rep = check_commensal_ingest_unlock(s, ledger, claim, fail_closed=True)
                return (
                    f"unlocked ({rep.n_galactic_links} galactic links, "
                    f"{rep.n_quarantined_extragalactic} quarantined)"
                )

            record(f"commensal_unlock:{s.id}", _commensal)
    # v0.4.1: VLA COSMIC Table 3 catalog-integrity and commensal ingest-gate claim.
    record(
        f"adversary_claim:{COSMIC_TABLE3_CLAIM_PATH}",
        lambda: _check_cosmic_table3_claim(graph),
    )
    # v0.3.0c: citation metadata, then the mission registry and the append-only ledger.
    record("citation:CITATION.cff", lambda: _check_citation(graph.root))
    # Imported here: the strict intake schemas are needed by these rows only, so importing
    # this module (and running compare / ir-drilldown) loads none of them.
    from fermi_desk.intake.mission_checks import validation_checks

    for name, check in validation_checks(graph):
        record(name, check)
    return results


# ---------------------------- Per-beam sensitivity ledger & COSMIC unlock (v0.5.0a)
def seal_sensitivity_ledger(doc: Mapping) -> dict:
    """Return ``doc`` with ``content_sha256`` recomputed over every other field."""
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return {**body, "content_sha256": _canonical_sha256(body)}


def sensitivity_ledger_bytes(doc: Mapping) -> bytes:
    """Canonical compact UTF-8 JSON bytes of a ``SensitivityLedgerFile`` artifact."""
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


@dataclass(frozen=True)
class LoadedSensitivityLedger:
    """SHA-256-verified ``SensitivityLedgerFile`` and its pure ``radio.BeamLedger``."""

    survey_id: str
    path: str
    file_sha256: str
    n_bytes: int
    record: SensitivityLedgerFile
    beam_ledger: radio.BeamLedger


def beam_ledger_from_file(
    rec: SensitivityLedgerFile,
    *,
    pointing_group_id: str,
    file_sha256: str | None = None,
    domain_quarantine_max_pc: float = DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
) -> radio.BeamLedger:
    """Convert a validated ``SensitivityLedgerFile`` into a pure ``radio.BeamLedger``.

    Extragalactic rows tagged ``extragalactic_quarantined`` are excluded from Galactic
    stellar observations and counted in ``n_quarantined_extragalactic``; untagged rows
    exceeding the domain ceiling or carrying an extragalactic ``source_class`` fail closed.
    """
    ceiling = min(float(rec.domain_quarantine_max_pc), float(domain_quarantine_max_pc))
    beam_specs: dict[str, radio.BeamSpec] = {}
    beams_list: list[radio.BeamSpec] = []
    for r in rec.rows:
        spec = radio.BeamSpec(
            beam_id=r.beam_id,
            pointing_id=r.pointing_id,
            session_id=r.session_id,
            ra_deg=r.ra_deg,
            dec_deg=r.dec_deg,
            beam_model=r.beam_model,
            beam_fwhm=r.beam_fwhm,
            freq_min=r.freq_min,
            freq_max=r.freq_max,
            channel_bandwidth=r.channel_bandwidth,
            integration_time=r.integration_time,
            snr_threshold=r.snr_threshold,
            n_pol=r.n_pol,
            sefd=r.sefd,
            minimum_flux_limit=r.minimum_flux_limit,
            epoch_utc=r.epoch_utc,
            recovery_artifact_id=r.recovery_artifact_id,
            domain_quarantine=r.domain_quarantine,
        )
        beam_specs[r.beam_id] = spec
        beams_list.append(spec)

    observations: list[radio.TargetObservation] = []
    n_quarantined = 0
    for link in rec.target_beam_links:
        beam = beam_specs[link.beam_id]
        is_extra = (
            link.distance_pc > ceiling
            or is_extragalactic_source_class(link.source_class)
            or beam.domain_quarantine == "extragalactic_quarantined"
        )
        if link.domain_status == "extragalactic_quarantined":
            n_quarantined += 1
            continue
        if is_extra:
            raise SchemaValidationError(
                f"{rec.survey_id}:{link.target_name} (distance_pc={link.distance_pc:.2f} pc, "
                f"source_class={link.source_class!r}) violates Galactic domain ceiling "
                f"{ceiling:.1f} pc and must be quarantined (v0.5.0-R3)"
            )
        ra = beam.ra_deg if link.ra_deg is None else link.ra_deg
        dec = beam.dec_deg if link.dec_deg is None else link.dec_deg
        coord = SkyCoord(
            ra=ra * u.deg,
            dec=dec * u.deg,
            distance=link.distance_pc * u.pc,
            frame="icrs",
        ).galactic
        cart = coord.cartesian
        xyz = (
            np.array(
                [cart.x.to_value(u.pc), cart.y.to_value(u.pc), cart.z.to_value(u.pc)], dtype=float
            )
            * u.pc
        )
        observations.append(
            radio.TargetObservation(
                survey_id=rec.survey_id,
                pointing_group_id=pointing_group_id,
                beam_id=beam.beam_id,
                target_name=link.target_name,
                gaia_dr3_source_id=link.gaia_dr3_source_id,
                gaia_dr4_source_id=link.gaia_dr4_source_id,
                ra_deg=ra,
                dec_deg=dec,
                distance=link.distance_pc * u.pc,
                xyz=xyz,
                dist_source=link.dist_source,
                f_min=beam.min_detectable_flux(),
                theta=link.theta_arcmin * u.arcmin,
                beam_fwhm=beam.beam_fwhm,
                session_id=link.session_id if link.session_id is not None else beam.session_id,
                epoch_utc=beam.epoch_utc,
                domain_status=link.domain_status,
                source_class=link.source_class,
                n_pol=beam.n_pol,
            )
        )
    return radio.BeamLedger(
        survey_id=rec.survey_id,
        pointing_group_id=pointing_group_id,
        data_tier=rec.data_tier,
        beams=tuple(beams_list),
        observations=tuple(observations),
        source_sha256=file_sha256,
        domain_quarantine_max_pc=ceiling,
        n_quarantined_extragalactic=n_quarantined,
    )


def load_sensitivity_ledger_file(
    path: Path,
    *,
    pointing_group_id: str,
    expected_sha256: str | None = None,
    survey_id: str | None = None,
    domain_quarantine_max_pc: float = DEFAULT_DOMAIN_QUARANTINE_MAX_PC,
    max_bytes: int = SENSITIVITY_LEDGER_MAX_BYTES,
) -> LoadedSensitivityLedger:
    """Load, verify SHA-256/size/seal/quarantine, and build a ``radio.BeamLedger`` from disk."""
    if not path.is_file():
        raise ProvenanceError(f"Sensitivity ledger {path} missing")
    raw = path.read_bytes()
    if len(raw) >= max_bytes:
        raise ProvenanceError(
            f"Sensitivity ledger {path} is {len(raw)} bytes (must be strictly < {max_bytes})"
        )
    file_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and file_sha != expected_sha256:
        raise ProvenanceError(
            f"Sensitivity ledger checksum mismatch for {path}: pinned {expected_sha256}, "
            f"file {file_sha}"
        )
    doc = json.loads(raw.decode("utf-8"))
    if not isinstance(doc, dict):
        raise SchemaValidationError(f"{path}: expected a JSON object")
    rec = SensitivityLedgerFile.model_validate(doc)
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    if _canonical_sha256(body) != rec.content_sha256:
        raise ProvenanceError(f"{path}: sensitivity ledger content_sha256 mismatch")
    if survey_id is not None and rec.survey_id != survey_id:
        raise ProvenanceError(
            f"{path}: sensitivity ledger survey_id {rec.survey_id!r} != expected {survey_id!r}"
        )
    beam_ledger = beam_ledger_from_file(
        rec,
        pointing_group_id=pointing_group_id,
        file_sha256=file_sha,
        domain_quarantine_max_pc=domain_quarantine_max_pc,
    )
    return LoadedSensitivityLedger(
        survey_id=rec.survey_id,
        path=path.as_posix(),
        file_sha256=file_sha,
        n_bytes=len(raw),
        record=rec,
        beam_ledger=beam_ledger,
    )


def load_sensitivity_ledger(
    survey: Survey,
    root: Path,
    *,
    max_bytes: int = SENSITIVITY_LEDGER_MAX_BYTES,
) -> LoadedSensitivityLedger | None:
    """Load the SHA-256-pinned ``SensitivityLedgerFile`` for ``survey``, or None if unpinned."""
    if survey.sensitivity_ledger_path is None:
        return None
    path = root / survey.sensitivity_ledger_path
    loaded = load_sensitivity_ledger_file(
        path,
        pointing_group_id=survey.pointing_group_id,
        expected_sha256=survey.sensitivity_ledger_sha256,
        survey_id=survey.id,
        domain_quarantine_max_pc=survey.domain_quarantine_max_pc,
        max_bytes=max_bytes,
    )
    return replace(loaded, path=survey.sensitivity_ledger_path)


@dataclass(frozen=True)
class CommensalUnlockReport:
    """Mechanical verification result for the COSMIC Phase-0 unlock contract (v0.5.0-R4)."""

    survey_id: str
    claim_id: str
    ingest_gate_status: str
    unlocked: bool
    checks: dict[str, bool]
    blocking_reasons: tuple[str, ...]
    n_galactic_links: int
    n_quarantined_extragalactic: int


def check_commensal_ingest_unlock(
    survey: Survey,
    ledger: SensitivityLedgerFile | LoadedSensitivityLedger | None,
    claim: CosmicTable3ClaimFile | LoadedCosmicTable3Claim,
    *,
    fail_closed: bool = True,
) -> CommensalUnlockReport:
    """Enforce the 3 COSMIC Phase-0 commensal multi-beam unlock invariants (v0.5.0-R4).

    Blocks fail-closed (raising ``ProvenanceError`` when ``fail_closed=True``) whenever:
    0. ``claim.ingest_gate_status == 'hold_physical_eirp_ingest'`` is still active;
    1. ``multi_beam_pointing_accounting`` fails (non-keep_first policy, string Gaia IDs on
       Galactic links, unique ``(star, beam)`` sightings);
    2. ``sensitivity_ledger_provenance`` fails (valid per-beam ledger matching ``survey.id``,
       reconciling every printed ``EIRP_min`` and multi-band flux-vs-EIRP ratio within
       ``ratio_mismatch_tolerance``);
    3. ``coordinate_and_distance_boundary_gates`` fails (degree-domain RA/Dec, strictly
       positive distances, extragalactic distance/class quarantine below ``<= 30,000 pc``).
    """
    claim_rec = claim.record if isinstance(claim, LoadedCosmicTable3Claim) else claim
    led_rec = ledger.record if isinstance(ledger, LoadedSensitivityLedger) else ledger
    reasons: list[str] = []

    gate_cleared = claim_rec.ingest_gate_status == "cleared_for_ingest"
    if not gate_cleared:
        reasons.append(
            f"ingest_gate_status is {claim_rec.ingest_gate_status!r} on claim "
            f"{claim_rec.id!r}; upstream Table 3 hold must be cleared before physical EIRP ingest"
        )

    # --- Check 1: multi_beam_pointing_accounting (beam/star deduplication + string Gaia IDs)
    inv1_ok = True
    try:
        validate_pointing_merge_policy(survey.pointing_merge_policy)
    except MergePolicyError as exc:
        inv1_ok = False
        reasons.append(f"multi_beam_pointing_accounting: {exc}")

    if led_rec is None:
        inv1_ok = False
        reasons.append("multi_beam_pointing_accounting: missing per-beam sensitivity ledger")
    elif not led_rec.target_beam_links:
        inv1_ok = False
        reasons.append(
            "multi_beam_pointing_accounting: sensitivity ledger carries no target_beam_links"
        )
    else:
        seen_star_beam: set[tuple[str, str]] = set()
        for link in led_rec.target_beam_links:
            if link.domain_status == "extragalactic_quarantined":
                continue
            gid = link.gaia_dr4_source_id or link.gaia_dr3_source_id
            if claim_rec.commensal_ingest_invariants.require_string_gaia_source_ids and gid is None:
                inv1_ok = False
                reasons.append(
                    f"multi_beam_pointing_accounting: target {link.target_name!r} lacks a "
                    "canonical decimal-string Gaia source_id"
                )
            star_key = gid if gid is not None else link.target_name
            sb = (star_key, link.beam_id)
            if sb in seen_star_beam:
                inv1_ok = False
                reasons.append(
                    f"multi_beam_pointing_accounting: duplicate (star={star_key!r}, "
                    f"beam_id={link.beam_id!r}) sighting"
                )
            seen_star_beam.add(sb)

    # --- Check 2: sensitivity_ledger_provenance (per-beam ledger + flux-vs-EIRP reconciliation)
    inv2_ok = True
    anchor = claim_rec.flux_eirp_consistency_anchor
    tol = float(anchor.ratio_mismatch_tolerance)
    if led_rec is None:
        inv2_ok = False
        reasons.append("sensitivity_ledger_provenance: missing per-beam sensitivity ledger")
    else:
        if led_rec.survey_id != survey.id:
            inv2_ok = False
            reasons.append(
                f"sensitivity_ledger_provenance: ledger survey_id {led_rec.survey_id!r} != "
                f"survey {survey.id!r}"
            )
        if (
            isinstance(ledger, LoadedSensitivityLedger)
            and survey.sensitivity_ledger_sha256 is not None
            and ledger.file_sha256 != survey.sensitivity_ledger_sha256
        ):
            inv2_ok = False
            reasons.append("sensitivity_ledger_provenance: ledger SHA-256 pin mismatch")

        beam_map = {r.beam_id: r for r in led_rec.rows}
        # Group galactic links by star to check per-link EIRP and multi-band flux-vs-EIRP ratios.
        by_star: dict[str, list[tuple[float, float, str]]] = {}
        for link in led_rec.target_beam_links:
            if link.domain_status == "extragalactic_quarantined":
                continue
            beam = beam_map[link.beam_id]
            f_min = beam.min_detectable_flux
            d_q = link.distance_pc * u.pc
            if link.theta_arcmin > 0.0 and beam.beam_fwhm is not None:
                computed_eirp_w = float(
                    radio.min_detectable_eirp_off_axis(
                        d_q, link.theta_arcmin * u.arcmin, f_min, beam.beam_fwhm
                    ).to_value(u.W)
                )
            else:
                computed_eirp_w = float(radio.min_detectable_eirp(d_q, f_min).to_value(u.W))
            if link.printed_eirp_min_w is not None:
                if not math.isclose(link.printed_eirp_min_w, computed_eirp_w, rel_tol=tol):
                    inv2_ok = False
                    reasons.append(
                        f"sensitivity_ledger_provenance: {link.target_name} ({link.beam_id}) "
                        f"printed_eirp_min_w={link.printed_eirp_min_w:.4g} W disagrees with "
                        f"4*pi*d^2*F_min={computed_eirp_w:.4g} W (rel_tol={tol})"
                    )
                star_key = link.gaia_dr3_source_id or link.gaia_dr4_source_id or link.target_name
                by_star.setdefault(star_key, []).append(
                    (computed_eirp_w, link.printed_eirp_min_w, link.beam_id)
                )
        for star_key, entries in by_star.items():
            if len(entries) < 2:
                continue
            base_comp, base_printed, base_bid = entries[0]
            for comp_i, printed_i, bid_i in entries[1:]:
                implied_ratio = comp_i / base_comp
                printed_ratio = printed_i / base_printed
                if not math.isclose(printed_ratio, implied_ratio, rel_tol=tol):
                    inv2_ok = False
                    reasons.append(
                        f"sensitivity_ledger_provenance: star {star_key!r} multi-band EIRP ratio "
                        f"({bid_i}/{base_bid}) printed={printed_ratio:.3f} vs "
                        f"flux-implied={implied_ratio:.3f} (rel_tol={tol})"
                    )

    # --- Check 3: coordinate_and_distance_boundary_gates (RA/Dec, d > 0, extragalactic quarantine)
    inv3_ok = True
    n_galactic = 0
    n_quarantined = 0
    ceiling = min(
        float(survey.domain_quarantine_max_pc),
        float(claim_rec.extragalactic_distance_anomaly.max_galactic_disk_distance_pc),
    )
    if led_rec is None:
        inv3_ok = False
        reasons.append(
            "coordinate_and_distance_boundary_gates: missing per-beam sensitivity ledger"
        )
    else:
        for r in led_rec.rows:
            if not (0.0 <= r.ra_deg < 360.0 and -90.0 <= r.dec_deg <= 90.0):
                inv3_ok = False
                reasons.append(
                    f"coordinate_and_distance_boundary_gates: beam {r.beam_id!r} invalid "
                    f"coordinates ({r.ra_deg}, {r.dec_deg})"
                )
        for link in led_rec.target_beam_links:
            if link.distance_pc <= 0.0 or not math.isfinite(link.distance_pc):
                inv3_ok = False
                reasons.append(
                    f"coordinate_and_distance_boundary_gates: {link.target_name!r} non-positive "
                    f"distance {link.distance_pc}"
                )
            if link.domain_status == "extragalactic_quarantined":
                n_quarantined += 1
                continue
            if link.distance_pc > ceiling or is_extragalactic_source_class(link.source_class):
                inv3_ok = False
                reasons.append(
                    f"coordinate_and_distance_boundary_gates: {link.target_name!r} "
                    f"(d={link.distance_pc:.2f} pc, class={link.source_class!r}) exceeds Galactic "
                    f"ceiling {ceiling:.1f} pc without extragalactic_quarantined status"
                )
            else:
                n_galactic += 1
        if n_galactic == 0:
            inv3_ok = False
            reasons.append(
                "coordinate_and_distance_boundary_gates: no valid galactic_stellar links remain "
                "after extragalactic quarantine"
            )

    checks = {
        "ingest_gate_cleared": gate_cleared,
        "multi_beam_pointing_accounting": inv1_ok,
        "sensitivity_ledger_provenance": inv2_ok,
        "coordinate_and_distance_boundary_gates": inv3_ok,
    }
    unlocked = all(checks.values())
    report = CommensalUnlockReport(
        survey_id=survey.id,
        claim_id=claim_rec.id,
        ingest_gate_status=claim_rec.ingest_gate_status,
        unlocked=unlocked,
        checks=checks,
        blocking_reasons=tuple(reasons),
        n_galactic_links=n_galactic,
        n_quarantined_extragalactic=n_quarantined,
    )
    if fail_closed and not unlocked:
        raise ProvenanceError(
            f"Commensal ingest unlock blocked for {survey.id!r} (claim {claim_rec.id!r}): "
            + "; ".join(reasons)
        )
    return report


def _check_cosmic_table3_claim(graph: FactorGraph, rel_path: str = COSMIC_TABLE3_CLAIM_PATH) -> str:
    """Validate the VLA COSMIC Table 3 adversary claim and commensal ingest gate (v0.4.1)."""
    loaded = load_cosmic_table3_claim(graph.root, rel_path)
    rec = loaded.record
    anchor = rec.flux_eirp_consistency_anchor
    flux_a = anchor.flux_limit_band_a_jy * u.Jy
    flux_b = anchor.flux_limit_band_b_jy * u.Jy
    computed_ratio = float((flux_b / flux_a).to_value(u.dimensionless_unscaled))
    if abs(computed_ratio - anchor.implied_eirp_ratio_b_over_a) > anchor.ratio_mismatch_tolerance:
        raise SchemaValidationError(
            f"{rel_path}: flux ratio {computed_ratio:.3f} disagrees with claimed implied ratio "
            f"{anchor.implied_eirp_ratio_b_over_a:.3f}"
        )
    if abs(computed_ratio - anchor.printed_eirp_ratio_b_over_a) <= anchor.ratio_mismatch_tolerance:
        raise SchemaValidationError(
            f"{rel_path}: printed EIRP ratio {anchor.printed_eirp_ratio_b_over_a:.3f} matches "
            f"flux-implied ratio {computed_ratio:.3f}; no inconsistency to gate"
        )
    extra = rec.extragalactic_distance_anomaly
    if not (extra.printed_distance_pc * u.pc > extra.max_galactic_disk_distance_pc * u.pc):
        raise SchemaValidationError(
            f"{rel_path}: {extra.target_name} distance {extra.printed_distance_pc} pc does not "
            f"exceed Galactic disk bound {extra.max_galactic_disk_distance_pc} pc"
        )
    inv = rec.commensal_ingest_invariants
    required_flags = (
        "require_pointing_group_deduplication",
        "forbid_keep_first_merge",
        "require_string_gaia_source_ids",
        "require_per_beam_sensitivity_ledger",
        "require_validated_recovery_for_verified_tier",
    )
    missing_flags = [f for f in required_flags if not getattr(inv, f)]
    if missing_flags:
        raise ProvenanceError(
            f"{rel_path}: commensal ingest gate missing mandatory invariants {missing_flags}"
        )
    if rec.ingest_gate_status == "hold_physical_eirp_ingest":
        active_cosmic = [
            s.id for s in graph.surveys.values() if s.pointing_group_id == rec.pointing_group_id
        ]
        if active_cosmic:
            raise ProvenanceError(
                f"{rel_path}: survey(s) {active_cosmic} use held pointing_group_id "
                f"{rec.pointing_group_id!r} while ingest_gate_status is hold_physical_eirp_ingest"
            )
    factor = computed_ratio / anchor.printed_eirp_ratio_b_over_a
    return (
        f"sha256 {loaded.sha256[:16]}..., {rec.data_tier}, gate {rec.ingest_gate_status} "
        f"({rec.target_milestone}); flux ratio {computed_ratio:.3f} vs printed "
        f"{anchor.printed_eirp_ratio_b_over_a:.3f} ({factor:.2f}x mismatch), "
        f"{extra.target_name} at {extra.printed_distance_pc:.2f} pc, "
        f"{len(inv.invariants)} commensal invariants active"
    )


CITATION_FILE = "CITATION.cff"
ZENODO_FILE = ".zenodo.json"
CITATION_CFF_VERSION = "1.2.0"
CITATION_REPOSITORY = "https://github.com/fermidesk/fermi-desk"
CITATION_REQUIRED = ("cff-version", "message", "title", "authors", "version", "license")
# v0.3.3: the Zenodo Concept DOI minted for the archived releases. It resolves to the
# latest archived version and is the same for every release, so it is pinned here.
CITATION_CONCEPT_DOI = "10.5281/zenodo.25074921"


def _check_citation(root: Path) -> str:
    """Root ``CITATION.cff``: the one citation source (docs/V0_3_SPEC.md Section 8).

    CFF 1.2.0 with the required keys, the package's own version, the canonical repository
    URL, and exactly the minted Zenodo Concept DOI (``CITATION_CONCEPT_DOI``) as ``doi``: a
    missing DOI, any other DOI, or a further DOI under ``identifiers`` is refused. A root
    ``.zenodo.json`` is refused, because Zenodo would then ignore the CFF metadata entirely.
    """
    from fermi_desk import __version__

    if (root / ZENODO_FILE).exists():
        raise ProvenanceError(
            f"{ZENODO_FILE} exists: Zenodo would ignore {CITATION_FILE}; keep one citation source"
        )
    path = root / CITATION_FILE
    if not path.is_file():
        raise FileNotFoundError(f"{CITATION_FILE} is missing from the repository root")
    doc = _read_yaml(path)
    missing = [key for key in CITATION_REQUIRED if not doc.get(key)]
    if missing:
        raise SchemaValidationError(f"{CITATION_FILE}: missing {missing}")
    if str(doc["cff-version"]) != CITATION_CFF_VERSION:
        raise SchemaValidationError(f"{CITATION_FILE}: cff-version must be {CITATION_CFF_VERSION}")
    if str(doc["version"]) != __version__:
        raise SchemaValidationError(
            f"{CITATION_FILE}: version {doc['version']!r} is not the package version {__version__}"
        )
    if doc.get("repository-code") != CITATION_REPOSITORY:
        raise SchemaValidationError(
            f"{CITATION_FILE}: repository-code must be {CITATION_REPOSITORY}"
        )
    authors = doc["authors"]
    if not isinstance(authors, list) or not all(
        isinstance(a, dict) and (a.get("name") or a.get("family-names")) for a in authors
    ):
        raise SchemaValidationError(f"{CITATION_FILE}: authors must be a list of named entries")
    if doc.get("doi") != CITATION_CONCEPT_DOI:
        raise ProvenanceError(
            f"{CITATION_FILE}: doi is {doc.get('doi')!r}, not the minted Zenodo Concept DOI "
            f"{CITATION_CONCEPT_DOI}"
        )
    identifiers = doc.get("identifiers") or []
    if any(isinstance(i, dict) and i.get("type") == "doi" for i in identifiers):
        raise ProvenanceError(
            f"{CITATION_FILE}: carries a further DOI under identifiers; the Concept DOI "
            f"{CITATION_CONCEPT_DOI} is the only DOI this file records"
        )
    return (
        f"CFF {doc['cff-version']}, version {doc['version']}, license {doc['license']}, "
        f"{len(authors)} author entr{'y' if len(authors) == 1 else 'ies'}, Zenodo Concept DOI "
        f"{CITATION_CONCEPT_DOI}, no {ZENODO_FILE}"
    )
