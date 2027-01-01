"""Joint likelihood engine with separate Earth-unreached conditioning.

Likelihood normalisation (SPEC.md Sec. 4.3 ruling): every component reports

* ``log10_p_data_given_h``  - raw log10 P(observed data | H);
* ``log10_null``            - the same quantity under the component's
  hypothesis-independent null model (no settlement / zero emission / silent sky);
* ``log10_lr_vs_null``      - their difference.

For the zero-detection radio, Solar System and Earth-unreached terms the null
probability is exactly 1, so raw and LR coincide; for the mid-IR candidate count
they do not. Joint values are always labelled with their channel set, and
pairwise Bayes factors are computed only over the intersection of the two
hypotheses' active channels.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import astropy.units as u
import numpy as np

from fermi_desk.errors import (
    DoubleCountingError,
    GeometryError,
    ModelLikelihoodError,
    SchemaValidationError,
    Tier3ScoringError,
)
from fermi_desk.models import infrared, radio, solar_system
from fermi_desk.models.expansion import (
    DISK_PROFILES,
    FINITE_DISK,
    GEOMETRY_MODES,
    LOCAL_APPROX_FINITE,
    LOCAL_APPROX_OK,
    LOCAL_APPROX_VIOLATED,
    ExpansionModel,
)
from fermi_desk.registry import (
    BackgroundField,
    FactorGraph,
    LoadedSensitivityLedger,
    TargetTable,
    check_commensal_ingest_unlock,
    check_mark_survey_eligibility,
    load_background_summary,
    load_cosmic_table3_claim,
    load_fixed_power_recovery,
    load_gaia_dr4_distances,
    load_sensitivity_ledger,
    load_targets,
    resolve_pointing_groups,
)
from fermi_desk.schemas import (
    RECEIPT_SCHEMA_VERSION,
    REJECT_DUPLICATE_POINTING_GROUP,
    UNION_TARGETS_BY_POINTING,
    EvidenceClaim,
    Hypothesis,
    MergeProvenance,
    ParameterConstraint,
    RadioSignalMark,
    Survey,
    validate_pointing_merge_policy,
)

LN10 = math.log(10.0)
# 95% normal quantile used to turn finite-disk importance-sampling reach SEs into [q_lo, q_hi].
REACH_CI_Z = 1.959963984540054
LOOKBACK = "lookback_window_gyr"
LOOKBACK_MARGINALIZATION = "lookback_marginalization"
MARGINAL_SPACE = (
    "likelihood space: P(data | H) = sum_k w_k * prod_c P_c(data_c | H, T_k), evaluated as "
    "logsumexp_k(ln w_k + sum_c ln P_c); log-probabilities are never averaged"
)
MARGINAL_TERM_SEMANTICS = (
    "sequential conditional marginals (chain rule) in the listed term order: each term is "
    "log10 P(term data | H, data of the terms before it), marginalised over the lookback "
    "prior; the terms add up exactly to the joint marginal over the listed set. Verified "
    "terms always precede illustrative ones, so no illustrative likelihood re-weights the "
    "lookback posterior behind a verified term"
)
CHANNELS = ("radio", "infrared", "solar_system")
# Data tiers that are NOT verified observational inputs (SPEC.md Sec. 2 invariant 6).
ILLUSTRATIVE_TIERS = frozenset(
    {"illustrative_calibration", "synthetic_proxy", "synthetic_proxy_692"}
)
# Reach nodes of the background shells are evaluated in blocks: the finite-disk importance
# sampler shares its sample budget across one target set, so each block keeps its own.
BACKGROUND_REACH_CHUNK = 512
# Ruling v0.2.1-R2: a flat detection probability on merged background stars is illustrative
# whatever the tier of the star catalogue behind it.
FLAT_BACKGROUND_INPUT = "flat_probability_on_merged_background_field"
UNVALIDATED_FIXED_POWER_INPUT = "unvalidated_fixed_power_recovery"
FIXED_POWER_MERGED_BG_INPUT = "fixed_power_merged_background_unvalidated"
FIXED_POWER_SIGNAL_CLASS_MISMATCH_INPUT = "fixed_power_signal_class_mismatch"
FIXED_POWER_UNBLINDED_INPUT = "fixed_power_recovery_unblinded"
FIXED_POWER_NON_ARCHIVE_INPUT = "fixed_power_recovery_non_archive"
MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT = "multi_survey_fixed_power_unvalidated_recovery"
# Planning rulings behind an illustrative input. A note gains a `rulings` key only when one
# of its inputs is listed here, so notes of earlier releases keep their exact shape (and
# every single-survey results_sha256 is unchanged).
ILLUSTRATIVE_INPUT_RULINGS = {
    FLAT_BACKGROUND_INPUT: "v0.2.1-R2",
    UNVALIDATED_FIXED_POWER_INPUT: "v0.2.3-R7",
    FIXED_POWER_MERGED_BG_INPUT: "v0.4.0b-R2",
    FIXED_POWER_SIGNAL_CLASS_MISMATCH_INPUT: "v0.2.3-R7",
    FIXED_POWER_UNBLINDED_INPUT: "v0.2.3-R7",
    FIXED_POWER_NON_ARCHIVE_INPUT: "v0.2.3-R7",
    MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT: "v0.2.3-R7",
}
# Why each illustrative input is illustrative (surfaced as headline_exclusion_notes).
ILLUSTRATIVE_INPUT_REASONS = {
    "synthetic_background_field": (
        "the merged background-field shells are a synthetic_proxy population (offline test "
        "or dry-run fixture), not archive stars, so the radio term is held out of the "
        "verified headline"
    ),
    FLAT_BACKGROUND_INPUT: (
        "flat_probability mode with union_targets_by_pointing: one distance- and "
        "beam-invariant detection probability p_radio is applied to every merged "
        "background-field star, off-axis and out to 10 kpc, which ignores the d^2 / B(theta) "
        "attenuation of EIRP_min. The merged radio term is therefore an illustrative "
        "sensitivity check, not an observational bound, and is held out of the verified "
        "headline (ruling v0.2.1-R2). distance_scaled_eirp carries the physical off-axis "
        "sensitivity; the default reject_duplicate_pointing_group policy keeps the verified "
        "692-primary radio term"
    ),
    UNVALIDATED_FIXED_POWER_INPUT: (
        "fixed_power_eirp mode with ideal_radiometer recovery: the step-function radiometer "
        "baseline is illustrative_calibration until a blinded, stratified reproduced_archive "
        "injection-recovery artifact lands (v0.4.0b), so the fixed-power radio term is held "
        "out of the verified headline (ruling v0.2.3-R7)"
    ),
    FIXED_POWER_MERGED_BG_INPUT: (
        "fixed_power_eirp mode with union_targets_by_pointing: merged background shells "
        "remain illustrative_calibration unless the pinned recovery artifact explicitly "
        "declares off_axis_recovery_verified=true with validated off-axis (theta > 0) strata"
    ),
    FIXED_POWER_SIGNAL_CLASS_MISMATCH_INPUT: (
        "fixed_power_eirp recovery artifact signal_class_sha256 does not match the active "
        "RadioSignalMark; downgraded to illustrative_calibration and held out of verified headline"
    ),
    FIXED_POWER_UNBLINDED_INPUT: (
        "fixed_power_eirp recovery artifact was not frozen strictly before earliest_injection_utc "
        "(unblinded); downgraded to illustrative_calibration and held out of verified headline"
    ),
    FIXED_POWER_NON_ARCHIVE_INPUT: (
        "fixed_power_eirp stratified recovery carries a non-archive data tier "
        "(synthetic_proxy or illustrative_calibration); held out of verified headline until a "
        "blinded reproduced_archive artifact is pinned"
    ),
    MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT: (
        "multi-survey fixed_power_eirp mode obeys weakest-link provenance (ruling v0.5.0-R4 / "
        "v0.2.3-R7): at least one selected radio survey lacks a blinded, signal-class-matched "
        "reproduced_archive injection-recovery artifact, so the combined radio term enters "
        "strictly as illustrative_calibration and is held out of verified_channels_only headlines"
    ),
    "transmitter_eirp_luminosity_function": (
        "distance_scaled_eirp mode: the log-normal transmitter EIRP luminosity function "
        "(median / sigma_dex) is illustrative_calibration, not a measured population, so the "
        "radio term is held out of the verified headline"
    ),
    "ir_calibration_bracket": (
        "the mid-IR completeness / false-positive calibration bracket is "
        "illustrative_calibration (a sensitivity bracket, not a measured calibration)"
    ),
    "solar_system_null": (
        "the Solar System artifact null is a qualitative literature summary paired with an "
        "illustrative_calibration detection probability"
    ),
}
HEADLINE_VERIFIED = "verified_channels_only"
HEADLINE_WITH_ILLUSTRATIVE = "including_illustrative_channels"
EXPANSION_PARAMS = ("origin_rate_per_kpc2_gyr", "expansion_speed_c")
EARTH = "earth_unreached"
RADIO_SS = "radio+solar_system"
NULL_MODELS = {
    EARTH: "no settlement (Gamma_2d = 0): P(Earth unreached) = 1",
    "radio": "zero radio emission (p_radio = 0): P(0 detections) = 1",
    "solar_system": "zero Solar System evidence (p_ss = 0): P(null) = 1",
    RADIO_SS: "zero radio emission and zero Solar System evidence: P = 1",
    "infrared": "silent sky (signature fraction q = 0): k flags are all false positives",
}


# ---------------------------------------------------------------------- config
@dataclass(frozen=True)
class RunConfig:
    geometry: str
    radio_mode: str
    seed: int
    channels: tuple[str, ...] = CHANNELS
    condition_on_earth_unreached: bool = True
    n_mc: int = 20000
    range_grid_points: int = 33
    light_travel_delay: bool = True
    headline_pair: tuple[str, str] | None = None
    ir_pair: tuple[str, str] | None = None
    # v0.2.1: how surveys sharing a pointing_group_id are combined. The default refuses
    # every undeclared collision and leaves declared extensions out of the run;
    # "union_targets_by_pointing" merges a declared extension into its parent star by star.
    # "keep_first" raises MergePolicyError.
    pointing_merge_policy: str = REJECT_DUPLICATE_POINTING_GROUP
    # Overrides of registry DEFAULTS only (e.g. lookback sweeps); never of a value
    # a hypothesis constrains itself.
    parameter_overrides: tuple[tuple[str, float], ...] = ()
    # Milestone 2.5 policy ruling: the headline Bayes factor covers verified channels
    # only unless the caller deliberately folds illustrative channels in.
    include_illustrative_in_headline: bool = False
    # v0.2.0 -------------------------------------------------------------------
    # Density profile of finite_disk_3d ("uniform" | "exponential"); ignored otherwise.
    disk_profile: str = "uniform"
    # Integrate the lookback window T over its registry log-uniform prior (likelihood
    # space, Gauss-Legendre in ln T) instead of fixing it. Default off: single-T runs
    # and their results_sha256 are unchanged.
    marginalize_lookback: bool = False
    lookback_grid_points: int = 16
    # Samples of the seeded per-target importance sampler (finite_disk_3d only).
    n_importance: int = 16384
    # v0.4.0a ------------------------------------------------------------------
    # Hypothesis-owned RadioSignalMark id; required iff radio_mode == "fixed_power_eirp"
    # and "radio" is in channels. Never combined across marks in one run.
    radio_mark_id: str | None = None
    # v0.4.0b-prep: optional pure RecoveryModel override (used by offline tests / callers
    # exercising stratified recovery without modifying locked survey YAMLs).
    recovery_model_override: radio.RecoveryModel | None = None
    # v0.5.0a ------------------------------------------------------------------
    # Explicit radio survey selection for multi-survey or opt-in runs (v0.5.0-R2).
    # None preserves the exact default single-survey code path and canonical hashes.
    radio_survey_ids: tuple[str, ...] | None = None
    # Optional per-survey RecoveryModel overrides for offline multi-survey testing.
    recovery_models_by_survey: tuple[tuple[str, radio.RecoveryModel], ...] = ()

    def __post_init__(self) -> None:
        if self.geometry not in GEOMETRY_MODES:
            raise GeometryError(f"geometry must be explicit, one of {GEOMETRY_MODES}")
        if self.radio_mode not in radio.RADIO_MODES:
            raise ValueError(f"radio_mode must be one of {radio.RADIO_MODES}")
        bad = set(self.channels) - set(CHANNELS)
        if bad:
            raise ValueError(f"Unknown channels {sorted(bad)}")
        if self.n_mc < 2:
            raise ValueError("n_mc must be >= 2")
        if self.disk_profile not in DISK_PROFILES:
            raise GeometryError(f"disk_profile must be one of {DISK_PROFILES}")
        if self.lookback_grid_points < 2:
            raise ValueError("lookback_grid_points must be >= 2")
        if self.n_importance < 16:
            raise ValueError("n_importance must be >= 16")
        validate_pointing_merge_policy(self.pointing_merge_policy)  # MergePolicyError
        if self.radio_survey_ids is not None:
            if not self.radio_survey_ids:
                raise SchemaValidationError("radio_survey_ids must be omitted or non-empty")
            if any(not isinstance(s, str) or not s.strip() for s in self.radio_survey_ids):
                raise SchemaValidationError("radio_survey_ids entries must be non-empty strings")
            if len(self.radio_survey_ids) != len(set(self.radio_survey_ids)):
                raise DoubleCountingError(
                    f"Duplicate survey id in radio_survey_ids: {self.radio_survey_ids}"
                )
        if self.radio_mode == "fixed_power_eirp":
            if "radio" in self.channels and not self.radio_mark_id:
                raise SchemaValidationError(
                    "radio_mode='fixed_power_eirp' requires an explicit radio_mark_id "
                    "(e.g. 'beacon_1e13_w', 'beacon_1e15_w', or 'beacon_1e17_w')"
                )
        elif self.radio_mark_id is not None:
            raise SchemaValidationError(
                f"radio_mark_id={self.radio_mark_id!r} is only valid with "
                "radio_mode='fixed_power_eirp'"
            )


# --------------------------------------------------------- parameter resolution
@dataclass(frozen=True)
class ResolvedParameters:
    hypothesis_id: str
    fixed: dict[str, float]
    ranges: dict[str, np.ndarray]
    graph: FactorGraph

    def value(self, pid: str) -> float:
        if pid in self.fixed:
            return self.fixed[pid]
        if pid in self.ranges:
            raise SchemaValidationError(
                f"{self.hypothesis_id}: {pid} is a range; this channel needs a fixed value"
            )
        raise SchemaValidationError(f"{self.hypothesis_id}: {pid} unspecified and has no default")

    def quantity(self, pid: str) -> u.Quantity:
        return self.graph.registry.get(pid).quantity(self.value(pid))

    def grid(self, pid: str) -> np.ndarray:
        if pid in self.ranges:
            return self.ranges[pid]
        return np.array([self.value(pid)])

    def has(self, pid: str) -> bool:
        return pid in self.fixed or pid in self.ranges


def compose_hypothesis_with_mark(hyp: Hypothesis, mark: RadioSignalMark) -> Hypothesis:
    """Compose a base hypothesis with one ``RadioSignalMark`` by fixing ``beacon_eirp_w``.

    Base hypotheses may not constrain ``beacon_eirp_w`` directly, and marks apply only
    to their declared ``applies_to`` hypothesis set.
    """
    if "beacon_eirp_w" in hyp.parameter_constraints:
        raise SchemaValidationError(
            f"{hyp.id}: base hypothesis must not constrain 'beacon_eirp_w' directly"
        )
    if hyp.id not in mark.applies_to:
        raise SchemaValidationError(
            f"{hyp.id}: radio mark {mark.id!r} applies only to {mark.applies_to}"
        )
    merged = {
        **hyp.parameter_constraints,
        "beacon_eirp_w": ParameterConstraint(mode="fixed", value=mark.beacon_eirp_w),
    }
    return hyp.model_copy(update={"parameter_constraints": merged})


def _claim_key(claim: EvidenceClaim | Mapping) -> tuple[str, str]:
    if isinstance(claim, EvidenceClaim):
        return (claim.pointing_group_id, claim.channel)
    return (str(claim["pointing_group_id"]), str(claim["channel"]))


def _claim_label(claim: EvidenceClaim | Mapping) -> str:
    d = claim.model_dump() if isinstance(claim, EvidenceClaim) else dict(claim)
    return (
        f"pointing_group_id={d['pointing_group_id']!r}, channel={d['channel']!r}, "
        f"scope={d.get('scope')!r}, radio_mode={d.get('radio_mode')!r}, "
        f"radio_mark_id={d.get('radio_mark_id')!r}"
    )


def assert_disjoint_evidence(
    claims_a: Sequence[EvidenceClaim | Mapping],
    claims_b: Sequence[EvidenceClaim | Mapping] = (),
) -> None:
    """Term-level non-double-counting guard (v0.4.0a).

    Raises ``DoubleCountingError`` if any ``(pointing_group_id, channel)`` is claimed
    more than once within ``claims_a``, within ``claims_b``, or across both. This
    forbids combining flat and fixed-power radio terms, combining two beacon marks,
    or conflating separate primary (692-star) and background (119,947-star) terms
    that share one pointing group.
    """
    seen: dict[tuple[str, str], str] = {}
    for claim in (*claims_a, *claims_b):
        key = _claim_key(claim)
        label = _claim_label(claim)
        if key in seen:
            raise DoubleCountingError(
                f"Duplicate evidence claim on pointing group {key[0]!r} (channel {key[1]!r}): "
                f"[{seen[key]}] conflicts with [{label}]. Primary targets, background shells, "
                "flat-mode terms, and distinct fixed-power marks on the same pointings cannot "
                "be combined into one joint likelihood."
            )
        seen[key] = label


def resolve_parameters(
    graph: FactorGraph,
    hyp: Hypothesis,
    n_grid: int,
    overrides: Sequence[tuple[str, float]] = (),
) -> ResolvedParameters:
    """Fixed constraints, then overrides of registry defaults, then registry defaults."""
    over = dict(overrides)
    for pid, val in over.items():
        param = graph.registry.get(pid)
        if param.hypothesis_owned:
            raise SchemaValidationError(
                f"{hyp.id}: parameter {pid!r} is hypothesis-owned and cannot be set via "
                "parameter_overrides"
            )
        if pid in hyp.parameter_constraints:
            raise SchemaValidationError(
                f"{hyp.id}: override of {pid} conflicts with the hypothesis's own constraint"
            )
        lo, hi = param.bounds
        if not lo <= val <= hi:
            raise SchemaValidationError(f"override {pid}={val} outside registry bounds")
    fixed: dict[str, float] = {}
    ranges: dict[str, np.ndarray] = {}
    for p in graph.registry.parameters:
        c = hyp.parameter_constraints.get(p.id)
        if c is None:
            if p.id in over:
                fixed[p.id] = float(over[p.id])
            elif p.default is not None:
                fixed[p.id] = float(p.default)
            continue
        if c.mode == "fixed":
            fixed[p.id] = float(c.value)
            continue
        lo, hi = float(c.min), float(c.max)
        mid = (np.arange(n_grid) + 0.5) / n_grid
        if p.prior_type == "log_uniform":
            lo = max(lo, p.log_floor or lo)
            ranges[p.id] = np.exp(np.log(lo) + mid * (np.log(hi) - np.log(lo)))
        else:
            ranges[p.id] = lo + mid * (hi - lo)
    return ResolvedParameters(hyp.id, fixed, ranges, graph)


def expansion_model(params: ResolvedParameters, cfg: RunConfig) -> ExpansionModel:
    finite: dict = {}
    if cfg.geometry == FINITE_DISK:
        finite = {
            "disk_profile": cfg.disk_profile,
            "disk_radius": params.quantity("galactic_disk_radius_kpc"),
            "solar_galactocentric_radius": params.quantity("solar_galactocentric_radius_kpc"),
            "radial_scale_length": params.quantity("galactic_radial_scale_length_kpc"),
            "importance_seed": cfg.seed,
            "n_importance": cfg.n_importance,
        }
    return ExpansionModel(
        geometry=cfg.geometry,
        origin_rate=params.quantity("origin_rate_per_kpc2_gyr"),
        expansion_speed=params.quantity("expansion_speed_c"),
        lookback=params.quantity("lookback_window_gyr"),
        scale_height=params.quantity("disk_scale_height_pc"),
        solar_height=params.quantity("solar_height_pc"),
        light_travel_delay=cfg.light_travel_delay,
        **finite,
    )


def radiometer(sv: Survey) -> radio.Radiometer:
    rs = sv.radio_sensitivity
    if rs is None:
        raise SchemaValidationError(f"{sv.id} has no radio_sensitivity")
    return radio.Radiometer(
        rs.sefd, rs.snr_threshold, rs.channel_bandwidth, rs.integration_time, rs.n_pol
    )


def ir_calibrations(sv: Survey) -> list[infrared.IRCalibration]:
    if sv.infrared is None:
        raise SchemaValidationError(f"{sv.id} has no infrared block")
    return [
        infrared.IRCalibration(c.id, c.completeness, c.false_positive_rate)
        for c in sv.infrared.calibrations
    ]


def footprint_lattice(radius: u.Quantity, n_radial: int = 8, n_dir: int = 32) -> u.Quantity:
    """Deterministic volume-uniform lattice filling a ball (radial quantiles x Fibonacci sphere)."""
    r = radius.to_value(u.pc) * ((np.arange(n_radial) + 0.5) / n_radial) ** (1.0 / 3.0)
    k = np.arange(n_dir) + 0.5
    cos_t = 1.0 - 2.0 * k / n_dir
    phi = np.pi * (1.0 + 5.0**0.5) * k
    sin_t = np.sqrt(1.0 - cos_t**2)
    dirs = np.column_stack([sin_t * np.cos(phi), sin_t * np.sin(phi), cos_t])
    return (r[:, None, None] * dirs[None, :, :]).reshape(-1, 3) * u.pc


def ir_signature_grid(
    params: ResolvedParameters, model: ExpansionModel | None, ctx: RunContext
) -> tuple[np.ndarray, dict]:
    """Per-star IR signature fraction q, plus provenance of the host fraction.

    Expansion hypotheses: q = P(star reached) * f_ir_loud (planning ruling); the
    reach probability is averaged over the IR footprint lattice. Others: q =
    f_ir_host * f_ir_loud with an explicitly declared host fraction.
    """
    loud = params.grid("ir_conspicuous_fraction")
    hyp = ctx.graph.hypotheses[params.hypothesis_id]
    if model is not None:
        if "ir_host_fraction" in hyp.parameter_constraints:
            raise SchemaValidationError(
                f"{hyp.id}: expansion hypotheses must not declare ir_host_fraction; "
                "it is derived as P(star reached) (SPEC.md Sec. 4.2 coupling ruling)"
            )
        assert ctx.ir_footprint is not None
        p_reach = float(
            np.mean(
                model.reach_probabilities(ctx.ir_footprint, ctx.config.condition_on_earth_unreached)
            )
        )
        info = {
            "host_fraction_source": "derived: mean P(star reached) over IR footprint lattice",
            "p_star_reached": p_reach,
            "footprint_points": len(ctx.ir_footprint),
        }
        if model.is_finite:  # importance-sampled reach: report its Monte Carlo error
            info["p_star_reached_se"] = model.expected_reached_se(
                ctx.ir_footprint, ctx.config.condition_on_earth_unreached
            ) / len(ctx.ir_footprint)
        return p_reach * loud, info
    host = params.grid("ir_host_fraction")
    return np.outer(host, loud).ravel(), {
        "host_fraction_source": "declared ir_host_fraction",
        "ir_host_fraction_min": float(host.min()),
        "ir_host_fraction_max": float(host.max()),
    }


# -------------------------------------------------------------- run context
@dataclass(frozen=True)
class RunContext:
    graph: FactorGraph
    config: RunConfig
    surveys: dict[str, Survey]  # channel -> primary/lead survey
    targets: TargetTable | None
    ir_footprint: u.Quantity | None
    catalog_column_tiers: tuple[str, ...]
    # v0.2.1 union_targets_by_pointing: background-field shells merged with the radio
    # primaries (None for single-survey runs), their verified source and merge audit.
    background: radio.BackgroundShells | None = None
    background_field: BackgroundField | None = None
    merge_provenance: MergeProvenance | None = None
    held_out_surveys: tuple[dict, ...] = ()
    # v0.4.0a fixed_power_eirp: active RadioSignalMark, RecoveryModel, optional Gaia DR4
    # interval distances (Decision 3), and term-level evidence claims.
    radio_mark: RadioSignalMark | None = None
    recovery_model: radio.RecoveryModel | None = None
    dr4_distances_pc: np.ndarray | None = None
    dr4_overlay_sha256: str | None = None
    evidence_claims: tuple[EvidenceClaim, ...] = ()
    # v0.5.0a multi-survey radio & per-beam sensitivity ledgers (v0.5.0-R1..R4).
    radio_surveys: tuple[Survey, ...] = ()
    is_multi_survey_radio: bool = False
    multi_survey_union: radio.DeduplicatedRadioUnion | None = None
    multi_survey_recovery_models: Mapping[str, radio.RecoveryModel] = field(default_factory=dict)
    multi_survey_ledgers: Mapping[str, LoadedSensitivityLedger] = field(default_factory=dict)
    multi_survey_dr4_sha256s: Mapping[str, str] = field(default_factory=dict)


def build_context(graph: FactorGraph, cfg: RunConfig) -> RunContext:
    non_radio_surveys = [
        s for s in graph.surveys_for_channels(cfg.channels) if s.channel != "radio"
    ]
    default_radio_ids = {
        s.id
        for s in graph.surveys.values()
        if s.channel == "radio" and not s.is_pointing_extension and not s.opt_in_only
    }
    if "radio" in cfg.channels:
        if cfg.radio_survey_ids is None:
            all_radio = [s for s in graph.surveys.values() if s.channel == "radio"]
            if default_radio_ids:
                selected_radio = [
                    s
                    for s in all_radio
                    if (not s.opt_in_only and not s.is_pointing_extension)
                    or (
                        s.is_pointing_extension and s.parent_pointing_survey_id in default_radio_ids
                    )
                ]
            else:
                selected_radio = all_radio
        else:
            selected_radio = []
            selected_ids = set(cfg.radio_survey_ids)
            for sid in cfg.radio_survey_ids:
                sv = graph.surveys.get(sid)
                if sv is None:
                    raise SchemaValidationError(
                        f"Unknown radio survey id {sid!r}; available: "
                        f"{sorted(k for k, v in graph.surveys.items() if v.channel == 'radio')}"
                    )
                if sv.channel != "radio":
                    raise SchemaValidationError(
                        f"Survey {sid!r} is on channel {sv.channel!r}, not 'radio'"
                    )
                selected_radio.append(sv)
            for s in graph.surveys.values():
                if (
                    s.channel == "radio"
                    and s.is_pointing_extension
                    and s.parent_pointing_survey_id in selected_ids
                    and s.id not in selected_ids
                ):
                    selected_radio.append(s)
        candidate_surveys = [*selected_radio, *non_radio_surveys]
    else:
        candidate_surveys = non_radio_surveys

    resolution = resolve_pointing_groups(candidate_surveys, cfg.pointing_merge_policy)
    background_field = None
    for merge in resolution.merges:
        ext = merge.extensions
        if (
            merge.parent.channel != "radio"
            or len(ext) != 1
            or ext[0].background_summary_path is None
        ):
            raise SchemaValidationError(
                f"{UNION_TARGETS_BY_POINTING} is implemented for exactly one radio "
                f"background-summary extension per pointing group (got {[e.id for e in ext]} "
                f"on {merge.parent.id})"
            )
        background_field = load_background_summary(ext[0], merge.parent, graph.root)

    by_channel: dict[str, Survey] = {}
    radio_active_list: list[Survey] = []
    for sv in resolution.active:
        if sv.channel == "radio":
            radio_active_list.append(sv)
            continue
        if sv.channel in by_channel:
            raise SchemaValidationError(
                f"Multiple {sv.channel} surveys selected ({by_channel[sv.channel].id}, {sv.id}); "
                "joint runs take one survey per channel"
            )
        by_channel[sv.channel] = sv

    if cfg.radio_survey_ids is not None and radio_active_list:
        order = {sid: idx for idx, sid in enumerate(cfg.radio_survey_ids)}
        radio_active_list.sort(key=lambda s: order.get(s.id, len(order)))
    radio_surveys = tuple(radio_active_list)
    if radio_surveys:
        by_channel["radio"] = radio_surveys[0]

    is_multi_survey = bool(
        radio_surveys
        and (
            len(radio_surveys) > 1
            or radio_surveys[0].sensitivity_ledger_path is not None
            or (
                cfg.radio_survey_ids is not None
                and (
                    len(cfg.radio_survey_ids) > 1
                    or (default_radio_ids and radio_surveys[0].id not in default_radio_ids)
                )
            )
        )
    )

    # Check COSMIC / commensal ingest unlock gates fail-closed before loading likelihoods.
    loaded_ledgers: dict[str, LoadedSensitivityLedger] = {}
    for sv in radio_surveys:
        if sv.sensitivity_ledger_path is not None:
            loaded = load_sensitivity_ledger(sv, graph.root)
            assert loaded is not None
            loaded_ledgers[sv.id] = loaded
        if sv.commensal_gate_claim_id is not None:
            claim = load_cosmic_table3_claim(graph.root)
            check_commensal_ingest_unlock(sv, loaded_ledgers.get(sv.id), claim, fail_closed=True)

    targets: TargetTable | None = None
    radio_mark: RadioSignalMark | None = None
    recovery_model: radio.RecoveryModel | None = None
    dr4_distances_pc: np.ndarray | None = None
    dr4_overlay_sha256: str | None = None
    multi_union: radio.DeduplicatedRadioUnion | None = None
    multi_recovery: dict[str, radio.RecoveryModel] = {}
    multi_dr4_shas: dict[str, str] = {}

    if not is_multi_survey:
        targets = load_targets(by_channel["radio"], graph.root) if "radio" in by_channel else None
        if cfg.radio_mode == "fixed_power_eirp" and "radio" in by_channel:
            assert cfg.radio_mark_id is not None and targets is not None
            radio_mark = graph.radio_marks.get(cfg.radio_mark_id)
            if radio_mark is None:
                raise SchemaValidationError(
                    f"Unknown radio_mark_id {cfg.radio_mark_id!r}; available: "
                    f"{sorted(graph.radio_marks)}"
                )
            check_mark_survey_eligibility(radio_mark, by_channel["radio"])
            if cfg.recovery_model_override is not None:
                recovery_model = cfg.recovery_model_override
            else:
                pinned_recovery = load_fixed_power_recovery(by_channel["radio"], graph.root)
                recovery_model = (
                    pinned_recovery.recovery_model
                    if pinned_recovery is not None
                    else radio.ideal_radiometer_recovery(radio_mark.signal_class_sha256)
                )
            dr4 = load_gaia_dr4_distances(by_channel["radio"], targets, graph.root)
            if dr4 is not None:
                dr4_distances_pc, dr4_overlay_sha256 = dr4
    else:
        overrides_by_sv = dict(cfg.recovery_models_by_survey)
        if cfg.radio_mode == "fixed_power_eirp":
            assert cfg.radio_mark_id is not None
            radio_mark = graph.radio_marks.get(cfg.radio_mark_id)
            if radio_mark is None:
                raise SchemaValidationError(
                    f"Unknown radio_mark_id {cfg.radio_mark_id!r}; available: "
                    f"{sorted(graph.radio_marks)}"
                )
        beam_ledgers: list[radio.BeamLedger] = []
        for sv in radio_surveys:
            led = loaded_ledgers.get(sv.id)
            if cfg.radio_mode == "fixed_power_eirp":
                assert radio_mark is not None
                check_mark_survey_eligibility(radio_mark, sv, led)
                if sv.id in overrides_by_sv:
                    rec_m = overrides_by_sv[sv.id]
                elif cfg.recovery_model_override is not None and len(radio_surveys) == 1:
                    rec_m = cfg.recovery_model_override
                else:
                    pinned_recovery = load_fixed_power_recovery(sv, graph.root)
                    rec_m = (
                        pinned_recovery.recovery_model
                        if pinned_recovery is not None
                        else radio.ideal_radiometer_recovery(radio_mark.signal_class_sha256)
                    )
                multi_recovery[sv.id] = rec_m

            if led is not None:
                beam_ledgers.append(led.beam_ledger)
            else:
                tbl = load_targets(sv, graph.root)
                sv_dr4_dist: np.ndarray | None = None
                if cfg.radio_mode == "fixed_power_eirp":
                    dr4 = load_gaia_dr4_distances(sv, tbl, graph.root)
                    if dr4 is not None:
                        sv_dr4_dist, sv_dr4_sha = dr4
                        multi_dr4_shas[sv.id] = sv_dr4_sha
                strata_arg = None
                if cfg.radio_mode == "fixed_power_eirp":
                    rm = multi_recovery[sv.id]
                    if rm.kind == "stratified_injection_recovery" and rm.target_stratum:
                        strata_arg = rm.target_stratum
                beam_ledgers.append(
                    radio.beam_ledger_from_survey(
                        sv, tbl, strata=strata_arg, dr4_distances_pc=sv_dr4_dist
                    )
                )
        multi_union = radio.deduplicate_multi_survey_targets(beam_ledgers)
        if len(radio_surveys) == 1 and radio_surveys[0].id in multi_recovery:
            recovery_model = multi_recovery[radio_surveys[0].id]

    claims: list[EvidenceClaim] = []
    for chan in sorted(by_channel):
        if chan == "radio":
            if not is_multi_survey:
                sv = by_channel["radio"]
                merged = background_field is not None
                claims.append(
                    EvidenceClaim(
                        pointing_group_id=sv.pointing_group_id,
                        channel="radio",
                        radio_mode=cfg.radio_mode,
                        radio_mark_id=cfg.radio_mark_id,
                        catalog_sha256=sv.catalog_sha256,
                        scope="merged" if merged else "primary",
                        n_primary_targets=len(targets) if targets is not None else 0,
                        n_background_stars=background_field.shells.n_stars if merged else 0,
                    )
                )
            else:
                for sv in radio_surveys:
                    merged_sv = (
                        background_field is not None
                        and background_field.shells.survey_id != sv.id
                        and sv.pointing_group_id == by_channel["radio"].pointing_group_id
                    )
                    claims.append(
                        EvidenceClaim(
                            pointing_group_id=sv.pointing_group_id,
                            channel="radio",
                            radio_mode=cfg.radio_mode,
                            radio_mark_id=cfg.radio_mark_id,
                            catalog_sha256=sv.catalog_sha256 or sv.sensitivity_ledger_sha256,
                            scope="merged" if merged_sv else "primary",
                            n_primary_targets=sv.n_targets,
                            n_background_stars=background_field.shells.n_stars if merged_sv else 0,
                        )
                    )
        else:
            sv = by_channel[chan]
            claims.append(
                EvidenceClaim(
                    pointing_group_id=sv.pointing_group_id,
                    channel=sv.channel,
                    catalog_sha256=sv.catalog_sha256,
                    scope="survey",
                )
            )
    assert_disjoint_evidence(claims)

    footprint = None
    if "infrared" in by_channel and by_channel["infrared"].infrared is not None:
        footprint = footprint_lattice(
            by_channel["infrared"].infrared.footprint_max_distance_pc * u.pc
        )
    col_tiers: set[str] = set()
    all_active_surveys = [*radio_surveys, *(s for c, s in by_channel.items() if c != "radio")]
    for sv in all_active_surveys:
        if sv.catalog_provenance_path:
            prov = json.loads((graph.root / sv.catalog_provenance_path).read_text("utf-8"))
            col_tiers |= {t for t in prov.get("column_data_tiers", {}) if t != "derived"}
    return RunContext(
        graph,
        cfg,
        by_channel,
        targets,
        footprint,
        tuple(sorted(col_tiers)),
        background=background_field.shells if background_field else None,
        background_field=background_field,
        merge_provenance=background_field.merge_provenance if background_field else None,
        held_out_surveys=resolution.held_out,
        radio_mark=radio_mark,
        recovery_model=recovery_model,
        dr4_distances_pc=dr4_distances_pc,
        dr4_overlay_sha256=dr4_overlay_sha256,
        evidence_claims=tuple(claims),
        radio_surveys=radio_surveys,
        is_multi_survey_radio=is_multi_survey,
        multi_survey_union=multi_union,
        multi_survey_recovery_models=multi_recovery,
        multi_survey_ledgers=loaded_ledgers,
        multi_survey_dr4_sha256s=multi_dr4_shas,
    )


def _reach_bounds(
    model: ExpansionModel, xyz: u.Quantity, condition_on_earth_unreached: bool
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(q_lo, q_point, q_hi)`` per-target reach probabilities."""
    q = model.reach_probabilities(xyz, condition_on_earth_unreached)
    if not model.is_finite or len(xyz) == 0:
        return q, q, q
    fd = model.finite_disk_reach(xyz)
    lam = fd.lam_conditional if condition_on_earth_unreached else fd.lam_unconditional
    lam_se = fd.lam_conditional_se if condition_on_earth_unreached else fd.lam_unconditional_se
    q_lo = -np.expm1(-np.maximum(lam - REACH_CI_Z * lam_se, 0.0))
    q_hi = -np.expm1(-(lam + REACH_CI_Z * lam_se))
    return np.minimum(q_lo, q), q, np.maximum(q_hi, q)


def background_radio_term(
    model: ExpansionModel,
    shells: radio.BackgroundShells,
    radio_mode: str,
    p_radio: float,
    luminosity_function: radio.LogNormalEIRP | None,
    condition_on_earth_unreached: bool,
    *,
    beacon_eirp: u.Quantity | None = None,
    recovery: radio.RecoveryModel | None = None,
) -> dict:
    """Zero-detection term of the background-field shells (merged primary + background runs).

    Spatial-correlation assumption (``radio.SHELL_CORRELATION_ASSUMPTION``): the primaries
    keep the exact correlated Monte Carlo; the distant background shells are evaluated as
    the independent product of marginal conditional-reach probabilities,

        ln P0_bg = sum_cells N_c * log(1 - p_c * q_c),

    with ``q_c`` the reach probability at the cell's beam-centre direction and distance-bin
    centre (given Earth unreached when the run conditions on it) and ``p_c`` the detection
    probability at the cell's off-axis EIRP_min. By Harris-FKG this is a LOWER bound on the
    exact P0; the Frechet upper bound is returned beside it. ``p_radio = 0`` gives
    ``ln P0_bg = 0`` exactly, so zero-emission invariance holds for merged runs in every
    geometry and radio mode.
    """
    bg, _ = _background_radio_term_impl(
        model,
        shells,
        radio_mode,
        p_radio,
        luminosity_function,
        condition_on_earth_unreached,
        beacon_eirp=beacon_eirp,
        recovery=recovery,
    )
    return bg


def _background_radio_term_impl(
    model: ExpansionModel,
    shells: radio.BackgroundShells,
    radio_mode: str,
    p_radio: float,
    luminosity_function: radio.LogNormalEIRP | None,
    condition_on_earth_unreached: bool,
    *,
    beacon_eirp: u.Quantity | None = None,
    recovery: radio.RecoveryModel | None = None,
) -> tuple[dict, dict | None]:
    xyz, node_of_cell = shells.reach_nodes()
    if len(xyz):
        if radio_mode == "fixed_power_eirp" and model.is_finite:
            lo_parts, pt_parts, hi_parts = [], [], []
            for i in range(0, len(xyz), BACKGROUND_REACH_CHUNK):
                ql, qp, qh = _reach_bounds(
                    model, xyz[i : i + BACKGROUND_REACH_CHUNK], condition_on_earth_unreached
                )
                lo_parts.append(ql)
                pt_parts.append(qp)
                hi_parts.append(qh)
            q_lo_nodes = np.concatenate(lo_parts)
            q_nodes = np.concatenate(pt_parts)
            q_hi_nodes = np.concatenate(hi_parts)
        else:
            q_nodes = np.concatenate(
                [
                    model.reach_probabilities(
                        xyz[i : i + BACKGROUND_REACH_CHUNK], condition_on_earth_unreached
                    )
                    for i in range(0, len(xyz), BACKGROUND_REACH_CHUNK)
                ]
            )
            q_lo_nodes = q_hi_nodes = q_nodes
    else:
        q_nodes = q_lo_nodes = q_hi_nodes = np.zeros(0)
    q = q_nodes[node_of_cell]
    fp_aux: dict | None = None
    if radio_mode == "fixed_power_eirp":
        assert beacon_eirp is not None and recovery is not None
        p_lo, p_det, p_hi, n_straddling = radio.shell_fixed_power_detection_bounds(
            p_radio, shells, beacon_eirp, recovery
        )
        q_lo, q_hi = q_lo_nodes[node_of_cell], q_hi_nodes[node_of_cell]
        l_bg, u_bg = p_lo * q_lo, p_hi * q_hi
        z_lo = radio.shell_zero_detection(p_hi, q_hi, shells.count)
        z_hi = radio.shell_zero_detection(p_lo, q_lo, shells.count)
        bg_interval = radio.null_interval_bounds(l_bg, u_bg, shells.count)
        eff_point, _ = recovery.shell_efficiency(beacon_eirp, shells)
        n_detectable_bg = int(np.sum(shells.count[eff_point.point > 0.0]))
        fp_aux = {
            "l_bg": l_bg,
            "u_bg": u_bg,
            "counts": shells.count.astype(float),
            "p0_fkg_lo": math.exp(z_lo.log_p_zero_independent),
            "p0_fkg_hi": math.exp(z_hi.log_p_zero_independent),
            "n_detectable_stars": n_detectable_bg,
            "n_straddling_cells": n_straddling,
            "null_interval": bg_interval,
        }
    else:
        p_det = radio.shell_detection_probabilities(
            radio_mode, p_radio, shells, luminosity_function
        )
    z = radio.shell_zero_detection(p_det, q, shells.count)
    n_stars = shells.n_stars
    bg = {
        "survey_id": shells.survey_id,
        "data_tier": shells.data_tier,
        "summary_sha256": shells.source_sha256,
        "n_stars": n_stars,
        "n_cells": shells.n_cells,
        "n_reach_nodes": len(xyz),
        "evaluation": "independent conditional-reach shell product (Harris-FKG lower bound)",
        "spatial_correlation_assumption": radio.SHELL_CORRELATION_ASSUMPTION,
        "mean_p_detect_given_reached": float(np.sum(shells.count * p_det) / n_stars)
        if n_stars
        else 0.0,
        "expected_reached": z.expected_reached,
        "expected_reached_conditioned_on_earth_unreached": condition_on_earth_unreached,
        "expected_detections": z.expected_detections,
        "log10_p_zero_independent_fkg_lower": z.log_p_zero_independent / LN10,
        "p_zero_independent_fkg_lower": math.exp(z.log_p_zero_independent),
        "p_zero_markov_lower": z.markov,
        "p_zero_frechet_upper": z.frechet_upper,
    }
    if fp_aux is not None:
        bg["n_detectable_stars"] = fp_aux["n_detectable_stars"]
        bg["n_straddling_cells"] = fp_aux["n_straddling_cells"]
        bi = fp_aux["null_interval"]
        bg["null_interval_background_only"] = {
            "union_lower": bi.union_lower,
            "frechet_upper": bi.frechet_upper,
            "sum_upper": bi.sum_upper,
            "max_lower": bi.max_lower,
            "is_vacuous": bi.is_vacuous,
        }
    return bg, fp_aux


def _component(
    raw_ln: float,
    null_ln: float,
    name: str,
    channels: list[str],
    tiers,
    illustrative_inputs: Sequence[str] = (),
    *,
    evidence_claim: dict | None = None,
    evidence_claims: Sequence[dict] | None = None,
) -> dict:
    if not math.isfinite(raw_ln) and not math.isfinite(null_ln) and raw_ln == null_ln:
        raise ModelLikelihoodError(
            f"{name}: undefined 0/0 likelihood ratio (raw_ln={raw_ln}, null_ln={null_ln})"
        )
    diff = raw_ln - null_ln
    if math.isnan(diff):
        raise ModelLikelihoodError(
            f"{name}: NaN likelihood ratio (raw_ln={raw_ln}, null_ln={null_ln})"
        )
    comp = {
        "channels": channels,
        "log10_p_data_given_h": raw_ln / LN10,
        "log10_null": null_ln / LN10,
        "log10_lr_vs_null": diff / LN10,
        "null_model": NULL_MODELS[name],
        "data_tiers": sorted(set(tiers)),
        "illustrative_inputs": sorted(set(illustrative_inputs)),
    }
    if evidence_claim is not None:
        comp["evidence_claim"] = evidence_claim
    if evidence_claims is not None:
        comp["evidence_claims"] = list(evidence_claims)
    return comp


def _evaluate_multi_survey_radio(
    ctx: RunContext,
    model: ExpansionModel,
    params: ResolvedParameters,
    *,
    cond: bool,
    ss_active: bool,
    p_ss: float,
    ss_tiers: Sequence[str],
) -> tuple[dict, dict, dict | None]:
    """Evaluate a multi-survey or per-beam-ledger radio term under one latent beacon per star.

    Implements rulings v0.5.0-R1 through v0.5.0-R4:
    * Stars are deduplicated across distinct pointing groups / epochs / shared sessions.
    * Per-observation efficiencies combine via ``p_i = p_radio * [1 - prod_s (1 - eps_{i,s})]``
      with monotonic interval composition ``[lo, point, hi]`` in ``fixed_power_eirp``.
    * Weakest-link data tiering holds the combined radio term out of ``verified_channels_only``
      in ``fixed_power_eirp`` whenever ANY selected survey lacks a blinded, signal-class-matched
      ``reproduced_archive`` recovery artifact.
    """
    cfg = ctx.config
    union = ctx.multi_survey_union
    assert union is not None and ctx.radio_surveys
    for sv in ctx.radio_surveys:
        if sv.observed_detections != 0:
            raise NotImplementedError("radio likelihood implements the zero-detection case only")

    lf = None
    if cfg.radio_mode == "distance_scaled_eirp":
        lf = radio.LogNormalEIRP(
            params.quantity("transmitter_eirp_median_w"),
            params.value("transmitter_eirp_sigma_dex"),
        )
    p_radio = params.value("radio_detect_prob")
    is_fixed_power = cfg.radio_mode == "fixed_power_eirp"
    beacon_eirp = params.quantity("beacon_eirp_w") if is_fixed_power else None

    n_stars = len(union)
    p_det = np.zeros(n_stars, dtype=float)
    p_lo_eff = np.zeros(n_stars, dtype=float)
    p_hi_eff = np.zeros(n_stars, dtype=float)
    p_lo_mc = np.zeros(n_stars, dtype=float)
    eirp_min_best = np.zeros(n_stars, dtype=float)
    f_min_values: list[float] = []
    n_detectable_prim = 0
    n_dr4_widened = 0

    for i, star in enumerate(union.stars):
        obs_eirps = [float(o.eirp_min().to_value(u.W)) for o in star.observations]
        for o in star.observations:
            f_min_values.append(float(o.f_min.to_value(u.W / u.m**2)))
        eirp_min_best[i] = min(obs_eirps)
        if cfg.radio_mode == "flat_probability":
            # Every observation has eps_{i,s} = 1.0 under one latent beacon: p_i = p_radio once.
            eps_comb = radio.combine_star_efficiencies([1.0] * len(star.observations))
            p_det[i] = float(p_radio) * eps_comb
        elif cfg.radio_mode == "distance_scaled_eirp":
            assert lf is not None
            eps_list = [float(lf.survival(e * u.W)) for e in obs_eirps]
            p_det[i] = float(p_radio) * radio.combine_star_efficiencies(eps_list)
        else:
            assert beacon_eirp is not None
            lo_list: list[float] = []
            pt_list: list[float] = []
            hi_list: list[float] = []
            lo_mc_list: list[float] = []
            star_widened = False
            for o, e_w in zip(star.observations, obs_eirps, strict=True):
                rec_s = ctx.multi_survey_recovery_models[o.survey_id]
                stratum_arg = [o.stratum] if o.stratum is not None else None
                eff = rec_s.efficiency(beacon_eirp, np.array([e_w]) * u.W, stratum=stratum_arg)
                lo_s = float(eff.lo[0])
                pt_s = float(eff.point[0])
                hi_s = float(eff.hi[0])
                lo_mc_s = lo_s
                if o.dr4_distance_pc is not None and math.isfinite(o.dr4_distance_pc):
                    e_dr4 = (
                        radio.min_detectable_eirp_off_axis(
                            o.dr4_distance_pc * u.pc, o.theta, o.f_min, o.beam_fwhm
                        )
                        if (float(o.theta.to_value(u.arcmin)) > 0.0 and o.beam_fwhm is not None)
                        else radio.min_detectable_eirp(o.dr4_distance_pc * u.pc, o.f_min)
                    )
                    eff_dr4 = rec_s.efficiency(beacon_eirp, e_dr4, stratum=stratum_arg)
                    dr4_lo = float(eff_dr4.lo[0])
                    if dr4_lo < lo_mc_s:
                        lo_mc_s = dr4_lo
                        star_widened = True
                lo_list.append(lo_s)
                pt_list.append(pt_s)
                hi_list.append(hi_s)
                lo_mc_list.append(lo_mc_s)
            eps_lo, eps_pt, eps_hi = radio.combine_star_efficiency_intervals(
                lo_list, pt_list, hi_list
            )
            eps_lo_mc = radio.combine_star_efficiencies(lo_mc_list)
            if star_widened:
                n_dr4_widened += 1
            if eps_pt > 0.0:
                n_detectable_prim += 1
            p_lo_eff[i] = float(p_radio) * eps_lo
            p_det[i] = float(p_radio) * eps_pt
            p_hi_eff[i] = float(p_radio) * eps_hi
            p_lo_mc[i] = float(p_radio) * eps_lo_mc

    xyz = union.xyz
    if is_fixed_power:
        q_lo, q, q_hi = _reach_bounds(model, xyz, cond)
    else:
        q = model.reach_probabilities(xyz, cond)
        q_lo = q_hi = q
    q_unc = q if not cond else model.reach_probabilities(xyz, False)
    joint_ss = ss_active and not cond
    mc = model.zero_detection_probability(
        xyz,
        p_det,
        rng=np.random.default_rng(np.random.SeedSequence(cfg.seed)),
        condition_on_earth_unreached=cond,
        n_mc=cfg.n_mc,
        p_earth=p_ss if joint_ss else 0.0,
    )
    bounds = radio.zero_detection_bounds(p_det, q)

    # Weakest-link data tiering across all selected radio surveys (v0.5.0-R4).
    radio_tiers: list[str] = list(ctx.catalog_column_tiers)
    for sv in ctx.radio_surveys:
        radio_tiers.append(sv.data_tier)
        if sv.radio_sensitivity is not None:
            radio_tiers.append(sv.radio_sensitivity.data_tier)
        if sv.id in ctx.multi_survey_ledgers:
            radio_tiers.append(ctx.multi_survey_ledgers[sv.id].record.data_tier)
    radio_illustrative: list[str] = []
    if lf is not None:
        radio_tiers.append("illustrative_calibration")
        radio_illustrative.append("transmitter_eirp_luminosity_function")

    unverified_recovery_surveys: list[str] = []
    if is_fixed_power:
        assert ctx.radio_mark is not None
        for sv in ctx.radio_surveys:
            rec_m = ctx.multi_survey_recovery_models[sv.id]
            radio_tiers.append(rec_m.data_tier)
            sv_ok = True
            if rec_m.kind == "ideal_radiometer":
                sv_ok = False
                radio_illustrative.append(
                    MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT
                    if len(ctx.radio_surveys) > 1
                    else UNVALIDATED_FIXED_POWER_INPUT
                )
            else:
                if not rec_m.matches_signal_class(ctx.radio_mark.signal_class_sha256):
                    sv_ok = False
                    radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_SIGNAL_CLASS_MISMATCH_INPUT)
                if rec_m.data_tier != "reproduced_archive":
                    sv_ok = False
                    if rec_m.data_tier not in ILLUSTRATIVE_TIERS:
                        radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_NON_ARCHIVE_INPUT)
                if not rec_m.frozen_before_injections:
                    sv_ok = False
                    radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_UNBLINDED_INPUT)
            if not sv_ok:
                unverified_recovery_surveys.append(sv.id)
                if len(ctx.radio_surveys) > 1:
                    radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT)

    i_max = int(np.argmax(eirp_min_best)) if n_stars else 0
    max_target_block = (
        {
            "target_name": str(union.names[i_max]),
            "dist_pc": float(union.distance[i_max].to_value(u.pc)),
            "dist_source": str(union.dist_source[i_max]),
            "eirp_min_w": float(eirp_min_best[i_max]),
            "p_detect_given_reached": float(p_det[i_max]),
        }
        if n_stars
        else None
    )
    radio_out: dict = {
        "survey_id": "+".join(sv.id for sv in ctx.radio_surveys),
        "survey_ids": [sv.id for sv in ctx.radio_surveys],
        "radio_mode": cfg.radio_mode,
        "n_targets": n_stars,
        "observed_detections": 0,
        "f_min_w_m2": float(min(f_min_values)) if f_min_values else 0.0,
        "mean_p_detect_given_reached": float(p_det.mean()) if p_det.size else 0.0,
        "expected_reached_unconditional": float(q_unc.sum()),
        "expected_reached": float(q.sum()),
        "expected_reached_conditioned_on_earth_unreached": cond,
        "mc_expected_reached": mc.mc_expected_reached,
        "mc_expected_reached_se": mc.mc_expected_reached_se,
        "expected_detections": bounds.expected_detections,
        "p_zero_exact_mc": mc.p_zero_targets_only,
        "p_zero_exact_mc_se": mc.p_zero_se,
        "p_zero_independent_fkg_lower": bounds.independent,
        "p_zero_markov_lower": bounds.markov,
        "p_zero_frechet_upper": bounds.frechet_upper,
        "mc_mu_rim": mc.mu_rim,
        "mc_mu_core": mc.mu_core,
        "mc_points_sampled": mc.n_points,
        "max_eirp_min_target": max_target_block,
        "multi_survey_provenance": union.provenance.as_dict(),
    }
    if model.is_finite:
        fd = model.finite_disk_reach(xyz)
        radio_out["finite_disk_reach"] = {
            "estimator": (
                "multiple-importance sampling (balance heuristic) of age-integrated "
                "reach kernels over slab-clipped balls about Earth and each target"
            ),
            "n_importance_samples": fd.n_samples,
            "importance_seed": fd.seed,
            "expected_reached_se": model.expected_reached_se(xyz, cond),
            "expected_reached_unconditional_se": model.expected_reached_se(xyz, False),
            "sum_lambda_conditional": fd.sum_conditional,
            "sum_lambda_conditional_se": fd.sum_conditional_se,
            "sum_lambda_unconditional": fd.sum_unconditional,
            "sum_lambda_unconditional_se": fd.sum_unconditional_se,
            "earth_lambda_importance_crosscheck": fd.earth_lambda_mc,
            "earth_lambda_importance_crosscheck_se": fd.earth_lambda_mc_se,
            "mc_proposal_points_accepted": mc.n_points_accepted,
            "mc_proposal_density_bound": mc.proposal_density_bound,
            "bounds_note": (
                "FKG / Markov / Frechet bounds use the importance-sampled reach "
                "probabilities, so they carry the Monte Carlo error reported here"
            ),
        }

    ln_radio = math.log(mc.p_zero_targets_only)
    ln_radio_ss = math.log(mc.p_zero) if joint_ss else 0.0
    fp_bg_aux: dict | None = None
    if ctx.background is not None:
        parent_rec = (
            ctx.multi_survey_recovery_models.get(ctx.radio_surveys[0].id)
            if is_fixed_power
            else None
        )
        bg, fp_bg_aux = _background_radio_term_impl(
            model,
            ctx.background,
            cfg.radio_mode,
            p_radio,
            lf,
            cond,
            beacon_eirp=beacon_eirp,
            recovery=parent_rec,
        )
        ln_bg = bg["log10_p_zero_independent_fkg_lower"] * LN10
        bg["log10_p_zero_primary_mc"] = ln_radio / LN10
        bg["log10_p_zero_merged"] = (ln_radio + ln_bg) / LN10
        ln_radio += ln_bg
        ln_radio_ss += ln_bg
        radio_out["background"] = bg
        radio_out["n_targets_merged"] = n_stars + bg["n_stars"]
        radio_tiers.append(ctx.background.data_tier)
        if ctx.background.data_tier in ILLUSTRATIVE_TIERS:
            radio_illustrative.append("synthetic_background_field")
        if cfg.radio_mode == "flat_probability":
            radio_tiers.append("illustrative_calibration")
            radio_illustrative.append(FLAT_BACKGROUND_INPUT)
        elif is_fixed_power:
            assert parent_rec is not None and ctx.radio_mark is not None
            if not (
                parent_rec.is_merged_verified_eligible
                and parent_rec.matches_signal_class(ctx.radio_mark.signal_class_sha256)
            ):
                radio_tiers.append("illustrative_calibration")
                radio_illustrative.append(FIXED_POWER_MERGED_BG_INPUT)

    if is_fixed_power:
        assert ctx.radio_mark is not None and beacon_eirp is not None
        l_prim = p_lo_mc * q_lo
        u_prim = p_hi_eff * q_hi
        if np.array_equal(p_hi_eff, p_det):
            mc_lo_prim = mc.p_zero_targets_only
        else:
            mc_lo_prim = model.zero_detection_probability(
                xyz,
                p_hi_eff,
                rng=np.random.default_rng(np.random.SeedSequence(cfg.seed)),
                condition_on_earth_unreached=cond,
                n_mc=cfg.n_mc,
                p_earth=0.0,
            ).p_zero_targets_only
        if np.array_equal(p_lo_mc, p_det):
            mc_hi_prim = mc.p_zero_targets_only
        else:
            mc_hi_prim = model.zero_detection_probability(
                xyz,
                p_lo_mc,
                rng=np.random.default_rng(np.random.SeedSequence(cfg.seed)),
                condition_on_earth_unreached=cond,
                n_mc=cfg.n_mc,
                p_earth=0.0,
            ).p_zero_targets_only

        prim_interval = radio.null_interval_bounds(l_prim, u_prim)
        if fp_bg_aux is not None:
            all_l = np.concatenate([l_prim, fp_bg_aux["l_bg"]])
            all_u = np.concatenate([u_prim, fp_bg_aux["u_bg"]])
            all_w = np.concatenate([np.ones(len(l_prim), dtype=float), fp_bg_aux["counts"]])
            combined_interval = radio.null_interval_bounds(all_l, all_u, all_w)
            mc_lo_val = mc_lo_prim * fp_bg_aux["p0_fkg_lo"]
            mc_hi_val = mc_hi_prim * fp_bg_aux["p0_fkg_hi"]
            point_p0 = math.exp(ln_radio)
        else:
            combined_interval = prim_interval
            mc_lo_val = mc_lo_prim
            mc_hi_val = mc_hi_prim
            point_p0 = mc.p_zero_targets_only

        radio_out["radio_mark"] = {
            "id": ctx.radio_mark.id,
            "beacon_eirp_w": ctx.radio_mark.beacon_eirp_w,
            "rest_frequency_mhz": ctx.radio_mark.rest_frequency_mhz,
            "frequency_frame": ctx.radio_mark.frequency_frame,
            "intrinsic_drift_hz_s": ctx.radio_mark.intrinsic_drift_hz_s,
            "polarization": ctx.radio_mark.polarization,
            "illumination": ctx.radio_mark.illumination,
            "signal_class_sha256": ctx.radio_mark.signal_class_sha256,
            "null_interval_bounds": ctx.radio_mark.null_interval_bounds.model_dump(),
        }
        radio_out["recovery_models_by_survey"] = {
            sid: rm.as_dict() for sid, rm in ctx.multi_survey_recovery_models.items()
        }
        radio_out["unverified_recovery_survey_ids"] = unverified_recovery_surveys
        radio_out["n_detectable_primaries"] = n_detectable_prim
        dr4_sha_summary = (
            next(iter(ctx.multi_survey_dr4_sha256s.values()))
            if len(ctx.multi_survey_dr4_sha256s) == 1
            else (dict(ctx.multi_survey_dr4_sha256s) or None)
        )
        radio_out["null_interval"] = {
            "scope": "merged" if fp_bg_aux is not None else "primary",
            "distribution_free": {
                "union_lower": combined_interval.union_lower,
                "frechet_upper": combined_interval.frechet_upper,
                "sum_upper": combined_interval.sum_upper,
                "max_lower": combined_interval.max_lower,
                "is_vacuous": combined_interval.is_vacuous,
            },
            "model_conditional": {
                "lower": float(min(mc_lo_val, point_p0)),
                "upper": float(max(mc_hi_val, point_p0)),
            },
            "point_mc": {
                "p_zero": float(point_p0),
                "p_zero_primary_se": float(mc.p_zero_se),
            },
            "primary_only_distribution_free": {
                "union_lower": prim_interval.union_lower,
                "frechet_upper": prim_interval.frechet_upper,
                "sum_upper": prim_interval.sum_upper,
                "max_lower": prim_interval.max_lower,
                "is_vacuous": prim_interval.is_vacuous,
            },
            "dr4_overlay_sha256": dr4_sha_summary,
            "n_dr4_interval_widened": n_dr4_widened,
        }

    radio_claims = [c.model_dump() for c in ctx.evidence_claims if c.channel == "radio"]
    comp_radio = _component(
        ln_radio,
        0.0,
        "radio",
        ["radio"],
        radio_tiers,
        radio_illustrative,
        evidence_claims=radio_claims,
    )
    comp_radio_ss = (
        _component(
            ln_radio_ss,
            0.0,
            RADIO_SS,
            ["radio", "solar_system"],
            [*radio_tiers, *ss_tiers],
            [*radio_illustrative, "solar_system_null"],
            evidence_claims=radio_claims,
        )
        if joint_ss
        else None
    )
    return radio_out, comp_radio, comp_radio_ss


# ------------------------------------------------------------- per hypothesis
def evaluate_hypothesis(hyp: Hypothesis, ctx: RunContext) -> dict:
    """Score one Tier-1/2 hypothesis. Tier-3 hypotheses raise ``Tier3ScoringError``."""
    if hyp.is_quarantined:
        raise Tier3ScoringError(
            f"{hyp.id!r} is Tier-3 (quarantined): it cannot receive empirical exclusion scores"
        )
    cfg = ctx.config
    active = [c for c in cfg.channels if c in hyp.channels_activated and c in ctx.surveys]
    effective_hyp = hyp
    if cfg.radio_mode == "fixed_power_eirp" and "radio" in active:
        assert ctx.radio_mark is not None
        effective_hyp = compose_hypothesis_with_mark(hyp, ctx.radio_mark)
    params = resolve_parameters(
        ctx.graph, effective_hyp, cfg.range_grid_points, cfg.parameter_overrides
    )
    has_expansion = all(params.has(p) for p in EXPANSION_PARAMS)
    if ("radio" in active or "solar_system" in active) and not has_expansion:
        raise SchemaValidationError(f"{hyp.id}: radio/solar_system channels need expansion params")
    cond = cfg.condition_on_earth_unreached

    out: dict = {
        "hypothesis_id": hyp.id,
        "tier": hyp.tier,
        "channels_evaluated": active,
        # Parameters scoped to another geometry (Parameter.geometry_modes) are not part
        # of this run's model and are not reported.
        "parameters": {
            k: {"value": v, "unit": ctx.graph.registry.get(k).unit}
            for k, v in sorted(params.fixed.items())
            if ctx.graph.registry.get(k).applies_to(cfg.geometry)
        },
        "parameter_ranges": {
            k: {"min": float(g.min()), "max": float(g.max()), "grid_points": int(g.size)}
            for k, g in sorted(params.ranges.items())
        },
    }
    comps: dict[str, dict] = {}

    model = expansion_model(params, cfg) if has_expansion else None
    if model is not None:
        out["expansion"] = {
            "geometry_mode": cfg.geometry,
            "earth_lambda": model.earth_lambda(),
            "p_earth_reached": model.earth_reach_probability(),
            "log10_p_earth_unreached": model.log_p_earth_unreached() / LN10,
            "max_bubble_radius_kpc": float(model.max_bubble_radius.to_value(u.kpc)),
            "local_approximation_valid": model.local_approximation_valid,
        }
        if model.is_finite:
            # Structured validity status + geometry (keys added for finite_disk_3d only,
            # so thin_disk_2d / thick_disk_3d results stay byte-identical).
            out["expansion"]["local_approx"] = model.local_approx_status
            out["expansion"]["finite_disk"] = model.finite_disk_summary()
        if cond:
            comps[EARTH] = _component(model.log_p_earth_unreached(), 0.0, EARTH, [], [])
    else:
        out["expansion"] = None

    ss_active = "solar_system" in active
    p_ss = params.value("solar_system_artifact_detect_prob") if ss_active else 0.0
    ss_tiers = [ctx.surveys["solar_system"].data_tier] if ss_active else []

    if "radio" in active and ctx.is_multi_survey_radio:
        assert model is not None
        out["radio"], comps["radio"], comp_rss = _evaluate_multi_survey_radio(
            ctx,
            model,
            params,
            cond=cond,
            ss_active=ss_active,
            p_ss=p_ss,
            ss_tiers=ss_tiers,
        )
        if comp_rss is not None:
            comps[RADIO_SS] = comp_rss
    elif "radio" in active:
        assert model is not None and ctx.targets is not None
        sv = ctx.surveys["radio"]
        if sv.observed_detections != 0:
            raise NotImplementedError("radio likelihood implements the zero-detection case only")
        lf = None
        if cfg.radio_mode == "distance_scaled_eirp":
            lf = radio.LogNormalEIRP(
                params.quantity("transmitter_eirp_median_w"),
                params.value("transmitter_eirp_sigma_dex"),
            )
        rad = radiometer(sv)
        f_min = radio.min_detectable_flux(rad)
        p_radio = params.value("radio_detect_prob")
        is_fixed_power = cfg.radio_mode == "fixed_power_eirp"
        p_lo_eff: np.ndarray | None = None
        p_hi_eff: np.ndarray | None = None
        if is_fixed_power:
            assert ctx.radio_mark is not None and ctx.recovery_model is not None
            beacon_eirp = params.quantity("beacon_eirp_w")
            p_lo_eff, p_det, p_hi_eff = radio.fixed_power_detection_bounds(
                p_radio, ctx.targets.distance, rad, beacon_eirp, ctx.recovery_model
            )
        else:
            beacon_eirp = None
            p_det = radio.detection_probabilities(
                cfg.radio_mode, p_radio, ctx.targets.distance, rad, lf
            )
        if is_fixed_power:
            q_lo, q, q_hi = _reach_bounds(model, ctx.targets.xyz, cond)
        else:
            q = model.reach_probabilities(ctx.targets.xyz, cond)
            q_lo = q_hi = q
        q_unc = q if not cond else model.reach_probabilities(ctx.targets.xyz, False)
        joint_ss = ss_active and not cond
        mc = model.zero_detection_probability(
            ctx.targets.xyz,
            p_det,
            rng=np.random.default_rng(np.random.SeedSequence(cfg.seed)),
            condition_on_earth_unreached=cond,
            n_mc=cfg.n_mc,
            p_earth=p_ss if joint_ss else 0.0,
        )
        bounds = radio.zero_detection_bounds(p_det, q)
        eirp_min = radio.min_detectable_eirp(ctx.targets.distance, f_min).to_value(u.W)
        i_max = int(np.argmax(eirp_min))
        radio_tiers = [sv.data_tier, *ctx.catalog_column_tiers]
        if sv.radio_sensitivity:
            radio_tiers.append(sv.radio_sensitivity.data_tier)
        radio_illustrative: list[str] = []
        if lf is not None:
            radio_tiers.append("illustrative_calibration")  # transmitter luminosity function
            radio_illustrative.append("transmitter_eirp_luminosity_function")
        if is_fixed_power:
            assert ctx.recovery_model is not None and ctx.radio_mark is not None
            rec_m = ctx.recovery_model
            radio_tiers.append(rec_m.data_tier)
            if rec_m.kind == "ideal_radiometer":
                radio_illustrative.append(UNVALIDATED_FIXED_POWER_INPUT)
            else:
                if not rec_m.matches_signal_class(ctx.radio_mark.signal_class_sha256):
                    radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_SIGNAL_CLASS_MISMATCH_INPUT)
                if rec_m.data_tier != "reproduced_archive":
                    if rec_m.data_tier not in ILLUSTRATIVE_TIERS:
                        radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_NON_ARCHIVE_INPUT)
                if not rec_m.frozen_before_injections:
                    radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_UNBLINDED_INPUT)
        out["radio"] = {
            "survey_id": sv.id,
            "radio_mode": cfg.radio_mode,
            "n_targets": len(ctx.targets),
            "observed_detections": sv.observed_detections,
            "f_min_w_m2": float(f_min.to_value(u.W / u.m**2)),
            "mean_p_detect_given_reached": float(p_det.mean()) if p_det.size else 0.0,
            "expected_reached_unconditional": float(q_unc.sum()),
            "expected_reached": float(q.sum()),
            "expected_reached_conditioned_on_earth_unreached": cond,
            "mc_expected_reached": mc.mc_expected_reached,
            "mc_expected_reached_se": mc.mc_expected_reached_se,
            "expected_detections": bounds.expected_detections,
            "p_zero_exact_mc": mc.p_zero_targets_only,
            "p_zero_exact_mc_se": mc.p_zero_se,
            "p_zero_independent_fkg_lower": bounds.independent,
            "p_zero_markov_lower": bounds.markov,
            "p_zero_frechet_upper": bounds.frechet_upper,
            "mc_mu_rim": mc.mu_rim,
            "mc_mu_core": mc.mu_core,
            "mc_points_sampled": mc.n_points,
            "max_eirp_min_target": {
                "target_name": str(ctx.targets.names[i_max]),
                "dist_pc": float(ctx.targets.distance[i_max].to_value(u.pc)),
                "dist_source": str(ctx.targets.dist_source[i_max]),
                "eirp_min_w": float(eirp_min[i_max]),
                "p_detect_given_reached": float(p_det[i_max]),
            },
        }
        if model.is_finite:
            fd = model.finite_disk_reach(ctx.targets.xyz)
            out["radio"]["finite_disk_reach"] = {
                "estimator": (
                    "multiple-importance sampling (balance heuristic) of age-integrated "
                    "reach kernels over slab-clipped balls about Earth and each target"
                ),
                "n_importance_samples": fd.n_samples,
                "importance_seed": fd.seed,
                "expected_reached_se": model.expected_reached_se(ctx.targets.xyz, cond),
                "expected_reached_unconditional_se": model.expected_reached_se(
                    ctx.targets.xyz, False
                ),
                "sum_lambda_conditional": fd.sum_conditional,
                "sum_lambda_conditional_se": fd.sum_conditional_se,
                "sum_lambda_unconditional": fd.sum_unconditional,
                "sum_lambda_unconditional_se": fd.sum_unconditional_se,
                "earth_lambda_importance_crosscheck": fd.earth_lambda_mc,
                "earth_lambda_importance_crosscheck_se": fd.earth_lambda_mc_se,
                "mc_proposal_points_accepted": mc.n_points_accepted,
                "mc_proposal_density_bound": mc.proposal_density_bound,
                "bounds_note": (
                    "FKG / Markov / Frechet bounds use the importance-sampled reach "
                    "probabilities, so they carry the Monte Carlo error reported here"
                ),
            }
        ln_radio = math.log(mc.p_zero_targets_only)
        ln_radio_ss = math.log(mc.p_zero) if joint_ss else 0.0
        fp_bg_aux: dict | None = None
        if ctx.background is not None:
            # union_targets_by_pointing: the shells multiply onto the primaries' exact MC term
            # (keys below exist only in merged runs; single-survey results are unchanged).
            bg, fp_bg_aux = _background_radio_term_impl(
                model,
                ctx.background,
                cfg.radio_mode,
                p_radio,
                lf,
                cond,
                beacon_eirp=beacon_eirp,
                recovery=ctx.recovery_model,
            )
            ln_bg = bg["log10_p_zero_independent_fkg_lower"] * LN10
            bg["log10_p_zero_primary_mc"] = ln_radio / LN10
            bg["log10_p_zero_merged"] = (ln_radio + ln_bg) / LN10
            ln_radio += ln_bg
            ln_radio_ss += ln_bg
            out["radio"]["background"] = bg
            out["radio"]["n_targets_merged"] = len(ctx.targets) + bg["n_stars"]
            radio_tiers.append(ctx.background.data_tier)
            if ctx.background.data_tier in ILLUSTRATIVE_TIERS:
                radio_illustrative.append("synthetic_background_field")
            if cfg.radio_mode == "flat_probability":
                # Ruling v0.2.1-R2: a sensitivity-blind p_radio on off-axis stars out to
                # 10 kpc is an illustrative model input, exactly like the transmitter
                # luminosity function above. The term stays in the component tables.
                radio_tiers.append("illustrative_calibration")
                radio_illustrative.append(FLAT_BACKGROUND_INPUT)
            elif is_fixed_power:
                # Ruling v0.4.0b-R2: merged background shells remain illustrative unless
                # the recovery artifact explicitly verifies off-axis (theta > 0) strata.
                assert ctx.recovery_model is not None and ctx.radio_mark is not None
                if not (
                    ctx.recovery_model.is_merged_verified_eligible
                    and ctx.recovery_model.matches_signal_class(ctx.radio_mark.signal_class_sha256)
                ):
                    radio_tiers.append("illustrative_calibration")
                    radio_illustrative.append(FIXED_POWER_MERGED_BG_INPUT)

        radio_claim_dict: dict | None = None
        if is_fixed_power:
            assert (
                ctx.radio_mark is not None
                and ctx.recovery_model is not None
                and p_lo_eff is not None
                and p_hi_eff is not None
                and beacon_eirp is not None
            )
            eff_prim = ctx.recovery_model.efficiency(beacon_eirp, eirp_min * u.W)
            n_detectable_prim = int(np.sum(eff_prim.point > 0.0))
            p_lo_mc = p_lo_eff.copy()
            l_prim = p_lo_eff * q_lo
            u_prim = p_hi_eff * q_hi
            n_dr4_widened = 0
            if ctx.dr4_distances_pc is not None:
                valid = np.isfinite(ctx.dr4_distances_pc)
                if np.any(valid):
                    eirp_dr4 = radio.min_detectable_eirp(ctx.dr4_distances_pc[valid] * u.pc, f_min)
                    dr4_stratum = (
                        [ctx.recovery_model.target_stratum[i] for i in np.flatnonzero(valid)]
                        if ctx.recovery_model.target_stratum
                        else None
                    )
                    eff_dr4 = ctx.recovery_model.efficiency(
                        beacon_eirp, eirp_dr4, stratum=dr4_stratum
                    )
                    p_dr4_lo = p_radio * eff_dr4.lo
                    dr4_l = p_dr4_lo * q_lo[valid]
                    widened = dr4_l < l_prim[valid]
                    n_dr4_widened = int(np.sum(widened))
                    l_prim = l_prim.copy()
                    l_prim[valid] = np.minimum(l_prim[valid], dr4_l)
                    p_lo_mc[valid] = np.minimum(p_lo_mc[valid], p_dr4_lo)

            # Layer 2: model-conditional interval [MC(u), MC(l)] using common random numbers.
            if np.array_equal(p_hi_eff, p_det):
                mc_lo_prim = mc.p_zero_targets_only
            else:
                mc_lo_prim = model.zero_detection_probability(
                    ctx.targets.xyz,
                    p_hi_eff,
                    rng=np.random.default_rng(np.random.SeedSequence(cfg.seed)),
                    condition_on_earth_unreached=cond,
                    n_mc=cfg.n_mc,
                    p_earth=0.0,
                ).p_zero_targets_only
            if np.array_equal(p_lo_mc, p_det):
                mc_hi_prim = mc.p_zero_targets_only
            else:
                mc_hi_prim = model.zero_detection_probability(
                    ctx.targets.xyz,
                    p_lo_mc,
                    rng=np.random.default_rng(np.random.SeedSequence(cfg.seed)),
                    condition_on_earth_unreached=cond,
                    n_mc=cfg.n_mc,
                    p_earth=0.0,
                ).p_zero_targets_only

            prim_interval = radio.null_interval_bounds(l_prim, u_prim)
            if fp_bg_aux is not None:
                all_l = np.concatenate([l_prim, fp_bg_aux["l_bg"]])
                all_u = np.concatenate([u_prim, fp_bg_aux["u_bg"]])
                all_w = np.concatenate([np.ones(len(l_prim), dtype=float), fp_bg_aux["counts"]])
                combined_interval = radio.null_interval_bounds(all_l, all_u, all_w)
                mc_lo_val = mc_lo_prim * fp_bg_aux["p0_fkg_lo"]
                mc_hi_val = mc_hi_prim * fp_bg_aux["p0_fkg_hi"]
                point_p0 = math.exp(ln_radio)
            else:
                combined_interval = prim_interval
                mc_lo_val = mc_lo_prim
                mc_hi_val = mc_hi_prim
                point_p0 = mc.p_zero_targets_only

            out["radio"]["radio_mark"] = {
                "id": ctx.radio_mark.id,
                "beacon_eirp_w": ctx.radio_mark.beacon_eirp_w,
                "rest_frequency_mhz": ctx.radio_mark.rest_frequency_mhz,
                "frequency_frame": ctx.radio_mark.frequency_frame,
                "intrinsic_drift_hz_s": ctx.radio_mark.intrinsic_drift_hz_s,
                "polarization": ctx.radio_mark.polarization,
                "illumination": ctx.radio_mark.illumination,
                "signal_class_sha256": ctx.radio_mark.signal_class_sha256,
                "null_interval_bounds": ctx.radio_mark.null_interval_bounds.model_dump(),
            }
            out["radio"]["recovery_model"] = ctx.recovery_model.as_dict()
            out["radio"]["n_detectable_primaries"] = n_detectable_prim
            out["radio"]["null_interval"] = {
                "scope": "merged" if fp_bg_aux is not None else "primary",
                "distribution_free": {
                    "union_lower": combined_interval.union_lower,
                    "frechet_upper": combined_interval.frechet_upper,
                    "sum_upper": combined_interval.sum_upper,
                    "max_lower": combined_interval.max_lower,
                    "is_vacuous": combined_interval.is_vacuous,
                },
                "model_conditional": {
                    "lower": float(min(mc_lo_val, point_p0)),
                    "upper": float(max(mc_hi_val, point_p0)),
                },
                "point_mc": {
                    "p_zero": float(point_p0),
                    "p_zero_primary_se": float(mc.p_zero_se),
                },
                "primary_only_distribution_free": {
                    "union_lower": prim_interval.union_lower,
                    "frechet_upper": prim_interval.frechet_upper,
                    "sum_upper": prim_interval.sum_upper,
                    "max_lower": prim_interval.max_lower,
                    "is_vacuous": prim_interval.is_vacuous,
                },
                "dr4_overlay_sha256": ctx.dr4_overlay_sha256,
                "n_dr4_interval_widened": n_dr4_widened,
            }
            radio_claim_dict = EvidenceClaim(
                pointing_group_id=sv.pointing_group_id,
                channel="radio",
                radio_mode=cfg.radio_mode,
                radio_mark_id=ctx.radio_mark.id,
                catalog_sha256=sv.catalog_sha256,
                scope="merged" if ctx.background is not None else "primary",
                n_primary_targets=len(ctx.targets),
                n_background_stars=ctx.background.n_stars if ctx.background is not None else 0,
            ).model_dump()

        comps["radio"] = _component(
            ln_radio,
            0.0,
            "radio",
            ["radio"],
            radio_tiers,
            radio_illustrative,
            evidence_claim=radio_claim_dict,
        )
        if joint_ss:
            comps[RADIO_SS] = _component(
                ln_radio_ss,
                0.0,
                RADIO_SS,
                ["radio", "solar_system"],
                radio_tiers + ss_tiers,
                [*radio_illustrative, "solar_system_null"],
                evidence_claim=radio_claim_dict,
            )

    if ss_active:
        assert model is not None
        factor = solar_system.null_likelihood(
            model.earth_reach_probability(), p_ss, conditioned_on_earth_unreached=cond
        )
        out["solar_system"] = {
            "survey_id": ctx.surveys["solar_system"].id,
            "p_artifact_detect": p_ss,
            "marginal_null_likelihood": factor,
            "subsumed_by_earth_unreached_conditioning": cond,
            "evaluated_jointly_with_radio": "radio" in active and not cond,
        }
        comps["solar_system"] = _component(
            math.log(factor) if factor > 0 else -math.inf,
            0.0,
            "solar_system",
            ["solar_system"],
            ss_tiers,
            ["solar_system_null"] if any(t in ILLUSTRATIVE_TIERS for t in ss_tiers) else [],
        )

    if "infrared" in active:
        sv = ctx.surveys["infrared"]
        grid, host_info = ir_signature_grid(params, model, ctx)
        cals = ir_calibrations(sv)
        k, n = sv.observed_detections, sv.n_targets
        raw = infrared.log_marginal_likelihood_calibration_mixture(k, n, grid, cals)
        null = infrared.log_marginal_likelihood_calibration_mixture(k, n, np.array([0.0]), cals)
        assert sv.infrared is not None
        out["infrared"] = {
            "survey_id": sv.id,
            "n_targets": n,
            "observed_candidates": k,
            "signature_fraction_min": float(grid.min()),
            "signature_fraction_max": float(grid.max()),
            **host_info,
            "calibration_marginalisation": "equal-weight mixture over all declared calibrations",
            "calibration_data_tier": sv.infrared.calibration_data_tier,
        }
        comps["infrared"] = _component(
            raw,
            null,
            "infrared",
            ["infrared"],
            [sv.data_tier, sv.infrared.counts_data_tier, sv.infrared.calibration_data_tier],
            ["ir_calibration_bracket"]
            if sv.infrared.calibration_data_tier in ILLUSTRATIVE_TIERS
            else [],
        )

    out["components"] = comps
    terms = select_terms(comps, set(active), include_earth=EARTH in comps)
    out["own_joint"] = _joint(comps, terms, active)
    return out


def _term_claims(comps: Mapping, terms: Sequence[str]) -> list[dict]:
    claims: list[dict] = []
    for t in terms:
        comp = comps[t]
        if comp.get("evidence_claim") is not None:
            claims.append(comp["evidence_claim"])
        if comp.get("evidence_claims"):
            claims.extend(comp["evidence_claims"])
    return claims


def select_terms(comps: dict, channels: set[str], include_earth: bool) -> list[str]:
    """Non-overlapping components covering ``channels`` exactly once each."""
    terms = [EARTH] if include_earth and EARTH in comps else []
    if {"radio", "solar_system"} <= channels and RADIO_SS in comps:
        terms.append(RADIO_SS)
    else:
        terms += [c for c in ("radio", "solar_system") if c in channels and c in comps]
    if "infrared" in channels and "infrared" in comps:
        terms.append("infrared")
    assert_disjoint_evidence(_term_claims(comps, terms))
    return terms


def _joint(comps: dict, terms: list[str], channels: Sequence[str]) -> dict:
    assert_disjoint_evidence(_term_claims(comps, terms))
    return {
        "channels": sorted(channels),
        "includes_earth_unreached": EARTH in terms,
        "terms": terms,
        "log10_p_data_given_h": float(sum(comps[t]["log10_p_data_given_h"] for t in terms)),
        "log10_lr_vs_null": float(sum(comps[t]["log10_lr_vs_null"] for t in terms)),
    }


# ------------------------------------------------ lookback-window marginalisation
@dataclass(frozen=True)
class LookbackGrid:
    """Deterministic Gauss-Legendre grid in ln T for the registry's log-uniform prior on T.

    Bounds come from ``lookback_window_gyr.marginalization_prior_bounds`` with the SPEC.md
    Sec. 4.1 prior-floor rule applied (effective lower edge = max(lower, log_floor)).
    ``weights`` sum to 1: they are the prior mass assigned to each node.
    """

    declared_bounds_gyr: tuple[float, float]
    effective_bounds_gyr: tuple[float, float]
    log_floor: float | None
    nodes_gyr: np.ndarray
    weights: np.ndarray

    def as_dict(self) -> dict:
        return {
            "parameter": LOOKBACK,
            "prior": {
                "type": "log_uniform",
                "declared_bounds_gyr": list(self.declared_bounds_gyr),
                "effective_bounds_gyr": list(self.effective_bounds_gyr),
                "log_floor": self.log_floor,
                "floor_rule": "effective lower edge = max(lower bound, log_floor)",
            },
            "quadrature": {
                "rule": "Gauss-Legendre in ln T",
                "n_points": int(self.nodes_gyr.size),
                "lookback_gyr": self.nodes_gyr.tolist(),
                "weights": self.weights.tolist(),
            },
        }


def lookback_grid(graph: FactorGraph, n_points: int) -> LookbackGrid:
    p = graph.registry.get(LOOKBACK)
    if p.marginalization_prior_bounds is None:
        raise SchemaValidationError(
            f"{LOOKBACK} declares no marginalization_prior_bounds; cannot marginalise the lookback"
        )
    lo, hi = p.marginalization_log_bounds
    x, w = np.polynomial.legendre.leggauss(int(n_points))
    nodes = np.exp(math.log(lo) + (math.log(hi) - math.log(lo)) * (x + 1.0) / 2.0)
    return LookbackGrid(
        tuple(p.marginalization_prior_bounds), (lo, hi), p.log_floor, nodes, w / w.sum()
    )


def _logsumexp(ln: np.ndarray) -> float:
    m = float(np.max(ln))
    if not math.isfinite(m):
        return m
    return m + math.log(float(np.sum(np.exp(ln - m))))


def chain_marginals(
    node_log10_p: Mapping[str, Sequence[float]], weights: Sequence[float], terms: Sequence[str]
) -> tuple[dict[str, float], float]:
    """Chain-rule decomposition of the joint marginal over ``terms`` (log10 units).

    ``J_m = log sum_k w_k prod_{c in terms[:m]} P_c(T_k)``; term ``m`` is ``J_m - J_{m-1}``,
    i.e. ``log P(term m | H, terms before it)`` with T integrated out. Returns the
    per-term values and the joint ``J_len(terms)``. Marginalisation is in likelihood
    space (logsumexp); a zero-probability prefix yields ``-inf`` then ``nan``.
    """
    acc = np.log(np.asarray(weights, float))
    prev = _logsumexp(acc)  # ln sum_k w_k = 0 up to rounding
    out: dict[str, float] = {}
    for t in terms:
        acc = acc + np.asarray(node_log10_p[t], float) * LN10
        cur = _logsumexp(acc)
        out[t] = (cur - prev) / LN10 if math.isfinite(prev) else math.nan
        prev = cur
    return out, prev / LN10


def _weighted(values: Sequence[float], weights: np.ndarray) -> float:
    return float(np.sum(weights * np.asarray(values, float)))


def evaluate_hypothesis_marginalized(hyp: Hypothesis, ctx: RunContext, grid: LookbackGrid) -> dict:
    """Score one hypothesis with the lookback window integrated over its prior.

    Every grid node is a full ``evaluate_hypothesis`` run at fixed ``T_k`` (same seed:
    common random numbers across nodes). A hypothesis whose likelihood cannot depend on
    T (no expansion parameters), or which constrains T itself, is evaluated once and
    carried as a constant across the grid.
    """
    if hyp.is_quarantined:
        raise Tier3ScoringError(
            f"{hyp.id!r} is Tier-3 (quarantined): it cannot receive empirical exclusion scores"
        )
    cfg = ctx.config
    if any(k == LOOKBACK for k, _ in cfg.parameter_overrides):
        raise SchemaValidationError(
            f"{LOOKBACK} cannot be both overridden and marginalised in one run"
        )
    params = resolve_parameters(ctx.graph, hyp, cfg.range_grid_points, cfg.parameter_overrides)
    reason = None
    if not all(params.has(p) for p in EXPANSION_PARAMS):
        reason = "no expansion parameters: likelihood does not depend on the lookback window"
    elif LOOKBACK in hyp.parameter_constraints:
        reason = "hypothesis constrains the lookback window itself; its own value is used"
    base = replace(cfg, marginalize_lookback=False)

    def at(t: float | None) -> RunContext:
        over = cfg.parameter_overrides if t is None else (*cfg.parameter_overrides, (LOOKBACK, t))
        return replace(ctx, config=replace(base, parameter_overrides=over))

    n = int(grid.nodes_gyr.size)
    if reason is not None:
        nodes = [evaluate_hypothesis(hyp, at(None))] * n
    else:
        nodes = [evaluate_hypothesis(hyp, at(float(t))) for t in grid.nodes_gyr]
    out = _marginalize_nodes(nodes, grid, reason)
    if reason is None:  # cheap deterministic convergence check of the grid itself
        fine = lookback_grid(ctx.graph, 2 * n)
        lam = [
            expansion_model(
                resolve_parameters(
                    ctx.graph, hyp, cfg.range_grid_points, at(float(t)).config.parameter_overrides
                ),
                base,
            ).earth_lambda()
            for t in fine.nodes_gyr
        ]
        coarse = _logsumexp(
            np.log(grid.weights) - np.array([nd["expansion"]["earth_lambda"] for nd in nodes])
        )
        dense = _logsumexp(np.log(fine.weights) - np.asarray(lam))
        out[LOOKBACK_MARGINALIZATION]["earth_term_quadrature_check"] = {
            "quantity": "log10 P(Earth unreached | H), lookback-marginalised (seed-free)",
            "n_points": n,
            "value": coarse / LN10,
            "n_points_fine": 2 * n,
            "value_fine": dense / LN10,
            "abs_difference_dex": abs(coarse - dense) / LN10,
        }
    return out


def _marginalize_nodes(nodes: Sequence[dict], grid: LookbackGrid, reason: str | None) -> dict:
    """Collapse per-node hypothesis results into one lookback-marginalised result."""
    first = nodes[0]
    w = grid.weights
    comps0 = first["components"]
    node_log10 = {c: [nd["components"][c]["log10_p_data_given_h"] for nd in nodes] for c in comps0}
    own_terms = list(first["own_joint"]["terms"])
    chain, joint = chain_marginals(node_log10, w, own_terms)
    comps: dict[str, dict] = {}
    for c, comp in comps0.items():
        if c in chain:
            raw = chain[c]
            before = own_terms[: own_terms.index(c)]
            how = f"conditional on {before}" if before else "first term: prior marginal"
        else:  # alternate decomposition (e.g. radio marginal beside radio+solar_system)
            raw = chain_marginals(node_log10, w, [c])[0][c]
            how = "standalone prior marginal (not part of the own-joint chain)"
        comps[c] = {
            **comp,
            "log10_p_data_given_h": raw,
            "log10_lr_vs_null": raw - comp["log10_null"],
            "lookback_marginal": how,
        }
    # Lookback posterior given Earth unreached (the conditioning the radio / IR terms carry).
    post = w
    if EARTH in comps0:
        ln_post = np.log(w) + np.asarray(node_log10[EARTH], float) * LN10
        post = np.exp(ln_post - _logsumexp(ln_post))

    out: dict = {
        "hypothesis_id": first["hypothesis_id"],
        "tier": first["tier"],
        "channels_evaluated": first["channels_evaluated"],
        "parameters": dict(first["parameters"]),
        "parameter_ranges": first["parameter_ranges"],
    }
    if reason is None:
        out["parameters"][LOOKBACK] = {
            "value": None,
            "unit": first["parameters"][LOOKBACK]["unit"],
            "marginalized_log_uniform_bounds": list(grid.effective_bounds_gyr),
        }

    ex = [nd["expansion"] for nd in nodes]
    if first["expansion"] is None:
        out["expansion"] = None
    else:
        ln_unreached = _logsumexp(np.log(w) - np.array([e["earth_lambda"] for e in ex]))
        violated = sum(not e["local_approximation_valid"] for e in ex)
        finite = "finite_disk" in first["expansion"]
        out["expansion"] = {
            "geometry_mode": first["expansion"]["geometry_mode"],
            "lookback_marginalized": reason is None,
            "earth_lambda": -ln_unreached,
            "p_earth_reached": float(-np.expm1(ln_unreached)),
            "log10_p_earth_unreached": ln_unreached / LN10,
            "max_bubble_radius_kpc": max(e["max_bubble_radius_kpc"] for e in ex),
            "local_approximation_valid": violated == 0,
            "local_approx": LOCAL_APPROX_FINITE
            if finite
            else (LOCAL_APPROX_VIOLATED if violated else LOCAL_APPROX_OK),
            "local_approx_nodes_violated": int(violated) if reason is None else int(violated > 0),
            "summary_semantics": (
                "prior-weighted over the lookback grid: p_earth_reached = 1 - sum_k w_k "
                "exp(-Lambda_E(T_k)); earth_lambda = -ln sum_k w_k exp(-Lambda_E(T_k))"
            ),
        }
        if finite:
            out["expansion"]["finite_disk"] = first["expansion"]["finite_disk"]

    if "radio" in first:
        rd = [nd["radio"] for nd in nodes]
        static = (
            "survey_id",
            "radio_mode",
            "n_targets",
            "observed_detections",
            "f_min_w_m2",
            "mean_p_detect_given_reached",
            "expected_reached_conditioned_on_earth_unreached",
            "max_eirp_min_target",
        )
        averaged = (
            "expected_reached",
            "mc_expected_reached",
            "expected_detections",
            "p_zero_exact_mc",
            "p_zero_independent_fkg_lower",
            "p_zero_markov_lower",
            "p_zero_frechet_upper",
        )
        out["radio"] = {k: rd[0][k] for k in static}
        out["radio"]["expected_reached_unconditional"] = _weighted(
            [r["expected_reached_unconditional"] for r in rd], w
        )
        for k in averaged:
            out["radio"][k] = _weighted([r[k] for r in rd], post)
        for k in ("mc_expected_reached_se", "p_zero_exact_mc_se"):
            out["radio"][k] = _weighted([r[k] for r in rd], post)
        out["radio"]["mc_points_sampled"] = int(sum(r["mc_points_sampled"] for r in rd))
        out["radio"]["lookback_averaging"] = (
            "expected_reached_unconditional is prior-weighted; every other number is "
            "weighted by the lookback posterior given Earth unreached (the prior when "
            "Earth conditioning is off); *_se are weighted linear sums of the per-node "
            "standard errors (an upper bound: nodes share one seed)"
        )
        if "background" in rd[0]:  # merged primary + background runs only
            bgs = [r["background"] for r in rd]
            avg = {
                k: _weighted([b[k] for b in bgs], post)
                for k in (
                    "expected_reached",
                    "expected_detections",
                    "p_zero_independent_fkg_lower",
                    "p_zero_markov_lower",
                    "p_zero_frechet_upper",
                )
            }
            p0 = avg["p_zero_independent_fkg_lower"]
            drop = ("log10_p_zero_primary_mc", "log10_p_zero_merged")
            out["radio"]["background"] = {
                **{k: v for k, v in bgs[0].items() if k not in drop},
                **avg,
                "log10_p_zero_independent_fkg_lower": math.log10(p0) if p0 > 0 else -math.inf,
            }
            out["radio"]["n_targets_merged"] = rd[0]["n_targets_merged"]
        for key in (
            "radio_mark",
            "recovery_model",
            "n_detectable_primaries",
            "survey_ids",
            "multi_survey_provenance",
            "recovery_models_by_survey",
            "unverified_recovery_survey_ids",
        ):
            if key in rd[0]:
                out["radio"][key] = rd[0][key]
        if "null_interval" in rd[0]:
            nis = [r["null_interval"] for r in rd]
            df_lo = _weighted([n["distribution_free"]["union_lower"] for n in nis], post)
            df_hi = _weighted([n["distribution_free"]["frechet_upper"] for n in nis], post)
            df_sum = _weighted([n["distribution_free"]["sum_upper"] for n in nis], post)
            df_max = _weighted([n["distribution_free"]["max_lower"] for n in nis], post)
            mc_lo = _weighted([n["model_conditional"]["lower"] for n in nis], post)
            mc_hi = _weighted([n["model_conditional"]["upper"] for n in nis], post)
            pt_p0 = _weighted([n["point_mc"]["p_zero"] for n in nis], post)
            pt_se = _weighted([n["point_mc"]["p_zero_primary_se"] for n in nis], post)
            pr_lo = _weighted(
                [n["primary_only_distribution_free"]["union_lower"] for n in nis], post
            )
            pr_hi = _weighted(
                [n["primary_only_distribution_free"]["frechet_upper"] for n in nis], post
            )
            out["radio"]["null_interval"] = {
                "scope": nis[0]["scope"],
                "distribution_free": {
                    "union_lower": df_lo,
                    "frechet_upper": df_hi,
                    "sum_upper": df_sum,
                    "max_lower": df_max,
                    "is_vacuous": bool(df_lo == 0.0),
                },
                "model_conditional": {"lower": mc_lo, "upper": mc_hi},
                "point_mc": {"p_zero": pt_p0, "p_zero_primary_se": pt_se},
                "primary_only_distribution_free": {
                    "union_lower": pr_lo,
                    "frechet_upper": pr_hi,
                    "is_vacuous": bool(pr_lo == 0.0),
                },
                "dr4_overlay_sha256": nis[0]["dr4_overlay_sha256"],
                "n_dr4_interval_widened": nis[0]["n_dr4_interval_widened"],
            }
    if "solar_system" in first:
        ss = [nd["solar_system"] for nd in nodes]
        out["solar_system"] = {
            **ss[0],
            "marginal_null_likelihood": _weighted(
                [s["marginal_null_likelihood"] for s in ss], post
            ),
        }
    if "infrared" in first:
        ir = [nd["infrared"] for nd in nodes]
        out["infrared"] = {
            **ir[0],
            "signature_fraction_min": min(i["signature_fraction_min"] for i in ir),
            "signature_fraction_max": max(i["signature_fraction_max"] for i in ir),
        }
        for k in ("p_star_reached", "p_star_reached_se"):
            if k in ir[0]:
                out["infrared"][k] = _weighted([i[k] for i in ir], post)

    out["components"] = comps
    out["own_joint"] = {
        "channels": first["own_joint"]["channels"],
        "includes_earth_unreached": first["own_joint"]["includes_earth_unreached"],
        "terms": own_terms,
        "log10_p_data_given_h": joint,
        "log10_lr_vs_null": joint - float(sum(comps0[t]["log10_null"] for t in own_terms)),
    }
    per_node = []
    for k, nd in enumerate(nodes):
        row = {
            "lookback_gyr": float(grid.nodes_gyr[k]),
            "prior_weight": float(w[k]),
            "posterior_weight": float(post[k]),
            "log10_p_by_component": {c: node_log10[c][k] for c in comps0},
        }
        if nd["expansion"] is not None:
            e = nd["expansion"]
            row["p_earth_reached"] = e["p_earth_reached"]
            row["local_approx"] = e.get(
                "local_approx",
                LOCAL_APPROX_OK if e["local_approximation_valid"] else LOCAL_APPROX_VIOLATED,
            )
        if "radio" in nd:
            for key in ("expected_reached", "p_zero_exact_mc", "p_zero_exact_mc_se"):
                row[key] = nd["radio"][key]
        if "p_star_reached" in nd.get("infrared", {}):
            row["ir_p_star_reached"] = nd["infrared"]["p_star_reached"]
        per_node.append(row)
    out[LOOKBACK_MARGINALIZATION] = {
        "marginalized": reason is None,
        "not_marginalized_reason": reason,
        "weights": w.tolist(),
        "posterior_weights": np.asarray(post).tolist(),
        "posterior_weight_semantics": "lookback posterior given Earth unreached"
        if EARTH in comps0
        else "lookback prior (no Earth-unreached conditioning)",
        "node_log10_p": node_log10,
        "per_node": per_node,
    }
    return out


def _is_marginalized(h: Mapping) -> bool:
    return LOOKBACK_MARGINALIZATION in h


# ----------------------------------------------------------------- comparisons
def _is_illustrative(tiers: Sequence[str]) -> bool:
    return any(t in ILLUSTRATIVE_TIERS for t in tiers)


def _log10_bound_ratio(num: float, den: float, *, lower_side: bool) -> float:
    """Safe log10(num / den) for interval endpoints in [0, 1]."""
    if num > 0.0 and den > 0.0:
        return math.log10(num / den)
    if num == 0.0 and den == 0.0:
        return -math.inf if lower_side else math.inf
    if num == 0.0:
        return -math.inf
    return math.inf


def _radio_null_bf_interval(a: dict, b: dict) -> dict | None:
    """Pairwise interval on log10 BF_radio when both results carry ``radio.null_interval``."""
    ni_a = (a.get("radio") or {}).get("null_interval")
    ni_b = (b.get("radio") or {}).get("null_interval")
    if ni_a is None or ni_b is None:
        return None
    df_a, df_b = ni_a["distribution_free"], ni_b["distribution_free"]
    df_lo = _log10_bound_ratio(df_a["union_lower"], df_b["frechet_upper"], lower_side=True)
    df_hi = _log10_bound_ratio(df_a["frechet_upper"], df_b["union_lower"], lower_side=False)
    mc_a, mc_b = ni_a["model_conditional"], ni_b["model_conditional"]
    mc_lo = _log10_bound_ratio(mc_a["lower"], mc_b["upper"], lower_side=True)
    mc_hi = _log10_bound_ratio(mc_a["upper"], mc_b["lower"], lower_side=False)
    return {
        "distribution_free": {
            "log10_bf_lower": df_lo,
            "log10_bf_upper": df_hi,
            "sign_determined": bool(df_lo > 0.0 or df_hi < 0.0),
        },
        "model_conditional": {
            "log10_bf_lower": mc_lo,
            "log10_bf_upper": mc_hi,
            "sign_determined": bool(mc_lo > 0.0 or mc_hi < 0.0),
        },
    }


def _merged_background_breakdown(a: dict, b: dict) -> dict | None:
    """Where a merged radio Bayes-factor term comes from: primaries vs background shells.

    Present only when both hypotheses carry a merged background. The split into the
    primaries' exact Monte Carlo term and the shells' independent-product term exists for
    fixed-T runs; a lookback-marginalised run reports the star counts and tier only.
    """
    bgs = [(h.get("radio") or {}).get("background") for h in (a, b)]
    if not all(bgs):
        return None
    out = {
        "survey_id": bgs[0]["survey_id"],
        "data_tier": bgs[0]["data_tier"],
        "summary_sha256": bgs[0]["summary_sha256"],
        "n_background_stars": bgs[0]["n_stars"],
        "n_primary_targets": a["radio"]["n_targets"],
    }
    keys = ("log10_p_zero_primary_mc", "log10_p_zero_independent_fkg_lower")
    if all(k in bg for bg in bgs for k in keys):
        out["log10_bf_primary_targets_exact_mc"] = bgs[0][keys[0]] - bgs[1][keys[0]]
        out["log10_bf_background_shells_fkg_product"] = bgs[0][keys[1]] - bgs[1][keys[1]]
    return out


def _pair_terms(a: dict, b: dict, channels: set[str], earth: bool) -> list[str]:
    ta = select_terms(a["components"], channels, earth)
    tb = select_terms(b["components"], channels, earth)
    if ta != tb:
        raise SchemaValidationError(f"Incompatible component decomposition: {ta} vs {tb}")
    return ta


def compare_pair(a: dict, b: dict) -> dict:
    """log10 Bayes factor of a over b, strictly over their shared active channels.

    Two sums are reported. ``log10_bf`` covers every shared channel. The
    ``verified`` block covers only the shared channels whose component carries no
    illustrative / synthetic data tier in either hypothesis (Milestone 2.5 ruling).
    Channel exclusion happens *before* term selection, so a joint term such as
    ``radio+solar_system`` is never dropped wholesale: the verified radio marginal
    is used in its place.

    Lookback-marginalised results (v0.2.0): the likelihood no longer factorises over
    terms, so each sum is the joint marginal over its own term set, decomposed by the
    chain rule with verified terms first (``chain_marginals``). The verified sum is
    therefore the exact marginal Bayes factor of the verified data alone: no
    illustrative likelihood ever re-weights the lookback posterior behind it.
    """
    shared = sorted(set(a["channels_evaluated"]) & set(b["channels_evaluated"]))
    if "radio" in shared:
        ra, rb = a.get("radio") or {}, b.get("radio") or {}
        if ra.get("radio_mode") != rb.get("radio_mode"):
            raise SchemaValidationError(
                "cannot compare results evaluated under different radio modes: "
                f"{ra.get('radio_mode')!r} vs {rb.get('radio_mode')!r}"
            )
        ma = (ra.get("radio_mark") or {}).get("id")
        mb = (rb.get("radio_mark") or {}).get("id")
        if ma != mb:
            raise SchemaValidationError(
                f"cannot compare results evaluated under different radio marks: {ma!r} vs {mb!r}"
            )
        if ra.get("survey_id") != rb.get("survey_id") or ra.get("survey_ids") != rb.get(
            "survey_ids"
        ):
            raise SchemaValidationError(
                "cannot compare results evaluated under different radio survey selections: "
                f"{ra.get('survey_id')!r} vs {rb.get('survey_id')!r}"
            )
    earth = EARTH in a["components"] and EARTH in b["components"]
    ta = _pair_terms(a, b, set(shared), earth)
    marginal = _is_marginalized(a)
    if marginal != _is_marginalized(b):
        raise SchemaValidationError(
            "cannot compare a lookback-marginalised result with a fixed-T one"
        )

    def tiers_of(t: str) -> list[str]:
        return sorted({x for h in (a, b) for x in h["components"][t]["data_tiers"]})

    def chain_bf(terms: Sequence[str]) -> dict[str, float]:
        la, lb = a[LOOKBACK_MARGINALIZATION], b[LOOKBACK_MARGINALIZATION]
        ca = chain_marginals(la["node_log10_p"], la["weights"], terms)[0]
        cb = chain_marginals(lb["node_log10_p"], lb["weights"], terms)[0]
        return {t: ca[t] - cb[t] for t in terms}

    if marginal:
        ta = [t for t in ta if not _is_illustrative(tiers_of(t))] + [
            t for t in ta if _is_illustrative(tiers_of(t))
        ]
        per = chain_bf(ta)

        def bf(t: str) -> float:
            return per[t] if t in per else chain_bf([t])[t]

    else:

        def bf(t: str) -> float:
            return (
                a["components"][t]["log10_p_data_given_h"]
                - b["components"][t]["log10_p_data_given_h"]
            )

        per = {t: bf(t) for t in ta}
    tiers = sorted({x for t in ta for x in tiers_of(t)})
    illustrative = [t for t in ta if _is_illustrative(tiers_of(t))]
    illustrative_channels = sorted(
        c
        for c in shared
        if _is_illustrative(
            [x for h in (a, b) for x in h["components"].get(c, {}).get("data_tiers", [])]
        )
    )
    verified_channels = sorted(set(shared) - set(illustrative_channels))
    notes = []
    for c in illustrative_channels:
        comp = [h["components"].get(c, {}) for h in (a, b)]
        inputs = sorted({x for k in comp for x in k.get("illustrative_inputs", [])})
        note = {
            "channel": c,
            "active_in_run": True,
            "held_out_of_verified_headline": True,
            "illustrative_inputs": inputs,
            "reasons": [ILLUSTRATIVE_INPUT_REASONS[x] for x in inputs]
            or ["component carries an illustrative / synthetic data tier"],
            "data_tiers": sorted({x for k in comp for x in k.get("data_tiers", [])}),
            "log10_bf_term": bf(c) if c in a["components"] and c in b["components"] else None,
        }
        # Keys below exist only in merged (union_targets_by_pointing) runs.
        rulings = sorted(
            {ILLUSTRATIVE_INPUT_RULINGS[x] for x in inputs if x in ILLUSTRATIVE_INPUT_RULINGS}
        )
        if rulings:
            note["rulings"] = rulings
        merged = _merged_background_breakdown(a, b) if c == "radio" else None
        if merged:
            note["merged_background"] = merged
        notes.append(note)
    tv = _pair_terms(a, b, set(verified_channels), earth)
    per_v = chain_bf(tv) if marginal else {t: bf(t) for t in tv}
    verified = {
        "policy": HEADLINE_VERIFIED,
        "channels": verified_channels,
        "terms": tv,
        "log10_bf_by_term": per_v,
        "log10_bf": float(sum(per_v.values())) if tv else None,
        "excluded_illustrative_channels": illustrative_channels,
        "data_tiers": sorted({x for t in tv for x in tiers_of(t)}),
    }
    extra: dict = {}
    if marginal:
        extra[LOOKBACK_MARGINALIZATION] = {
            "space": MARGINAL_SPACE,
            "term_semantics": MARGINAL_TERM_SEMANTICS,
            "chain_order": list(ta),
            "verified_chain_order": list(tv),
        }
    bf_interval = _radio_null_bf_interval(a, b) if "radio" in shared else None
    if bf_interval is not None:
        extra["radio_null_bf_interval"] = bf_interval
    return {
        **extra,
        "numerator": a["hypothesis_id"],
        "denominator": b["hypothesis_id"],
        "channels_in_bf": shared,
        "earth_unreached_in_bf": earth,
        "terms": ta,
        "log10_bf_by_term": per,
        "term_data_tiers": {t: tiers_of(t) for t in ta},
        "log10_bf": float(sum(per.values())) if ta else None,
        "illustrative_terms": illustrative,
        "illustrative_channels": illustrative_channels,
        "log10_bf_excluding_illustrative": verified["log10_bf"],
        "verified": verified,
        "headline_exclusion_notes": notes,
        "data_tiers_in_bf": tiers,
        "excluded_channels": {
            "numerator_only": sorted(set(a["channels_evaluated"]) - set(shared)),
            "denominator_only": sorted(set(b["channels_evaluated"]) - set(shared)),
        },
    }


def headline_summary(bf: dict, include_illustrative: bool) -> dict:
    """The single headline number of a run, with its policy stated explicitly."""
    if include_illustrative:
        return {
            "policy": HEADLINE_WITH_ILLUSTRATIVE,
            "log10_bf": bf["log10_bf"],
            "terms": bf["terms"],
            "channels": bf["channels_in_bf"],
            "includes_illustrative_channels": bf["illustrative_channels"],
            "data_tiers": bf["data_tiers_in_bf"],
            "headline_exclusion_notes": [
                {**n, "held_out_of_reported_headline": False}
                for n in bf["headline_exclusion_notes"]
            ],
            "warning": (
                "ILLUSTRATIVE CHANNELS INCLUDED: this headline folds illustrative_calibration "
                "terms into the joint Bayes factor; it is a sensitivity statement, NOT an "
                "observational bound"
            )
            if bf["illustrative_channels"]
            else None,
        }
    v = bf["verified"]
    return {
        "policy": HEADLINE_VERIFIED,
        "log10_bf": v["log10_bf"],
        "terms": v["terms"],
        "channels": v["channels"],
        "includes_illustrative_channels": [],
        "excluded_illustrative_channels": v["excluded_illustrative_channels"],
        "headline_exclusion_notes": [
            {**n, "held_out_of_reported_headline": True} for n in bf["headline_exclusion_notes"]
        ],
        "data_tiers": v["data_tiers"],
        "warning": None,
    }


def ir_reversal_sweep(ctx: RunContext, quiet_id: str, loud_id: str) -> dict:
    sv = ctx.surveys["infrared"]
    graph, cfg = ctx.graph, ctx.config
    grids = []
    for hid in (quiet_id, loud_id):
        params = resolve_parameters(
            graph, graph.hypotheses[hid], cfg.range_grid_points, cfg.parameter_overrides
        )
        has_exp = all(params.has(p) for p in EXPANSION_PARAMS)
        model = expansion_model(params, cfg) if has_exp else None
        grids.append(ir_signature_grid(params, model, ctx)[0])
    sw = infrared.sweep_calibrations(
        sv.observed_detections, sv.n_targets, grids[0], grids[1], ir_calibrations(sv)
    )
    return {
        "numerator": quiet_id,
        "denominator": loud_id,
        "survey_id": sv.id,
        "calibration_data_tier": sv.infrared.calibration_data_tier if sv.infrared else None,
        "n_calibrations": len(sw.per_calibration),
        "min_lr": sw.min_lr,
        "min_lr_calibration": sw.min_calibration,
        "max_lr": sw.max_lr,
        "max_lr_calibration": sw.max_calibration,
        "preference_reverses": sw.reverses,
        "per_calibration": sw.per_calibration,
    }


# --------------------------------------------------------------------- receipts
GIT_SHA_ENV = "FERMI_DESK_GIT_SHA"
_DECLARED_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def declared_git_sha() -> str | None:
    """Release commit declared through ``$FERMI_DESK_GIT_SHA``, or None.

    Only a full 40-hex (SHA-1) or 64-hex (SHA-256) commit id is accepted; anything else
    (unset, empty, the Dockerfile default ``unknown``, a branch name, a short hash) is
    ignored, so a malformed value can never be reported as a commit.
    """
    value = os.environ.get(GIT_SHA_ENV, "").strip().lower()
    return value if _DECLARED_GIT_SHA_RE.fullmatch(value) else None


def git_state(root: Path, *, allow_env_fallback: bool = False) -> tuple[str, str]:
    """``(git_sha, git_head)`` of the tree at ``root``; ``git_sha`` is ``dirty`` if modified.

    Strictly git-backed by default (ruling v0.2.3-R6): where git cannot answer, both values
    are ``unknown``, whatever the environment says. Every receipt written by the CLI or the
    queue, and every promotion / live-fetch script, calls it this way, so a clean-commit
    gate can only be passed by a clean live ``.git`` tree.

    ``allow_env_fallback=True`` is for runtime serving only (``fermi_desk.api``): the
    container image ships no ``.git`` (see ``.dockerignore``), so where git cannot answer,
    the commit declared at build time through ``$FERMI_DESK_GIT_SHA`` (Dockerfile
    ``ARG GIT_SHA``) is reported for both values. The build asserts it; this process cannot
    re-derive it or test for a dirty tree. A working checkout always wins over the
    declaration, and without a valid declaration both values are still ``unknown``.
    """
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        declared = declared_git_sha() if allow_env_fallback else None
        return (declared, declared) if declared is not None else ("unknown", "unknown")
    return ("dirty" if dirty else head), head


def _data_tiers(ctx: RunContext) -> list[str]:
    tiers = set(ctx.catalog_column_tiers)
    all_surveys = (
        [*ctx.radio_surveys, *(s for c, s in ctx.surveys.items() if c != "radio")]
        if ctx.is_multi_survey_radio
        else list(ctx.surveys.values())
    )
    for sv in all_surveys:
        tiers.add(sv.data_tier)
        if sv.radio_sensitivity:
            tiers.add(sv.radio_sensitivity.data_tier)
        if sv.infrared:
            tiers |= {sv.infrared.counts_data_tier, sv.infrared.calibration_data_tier}
    for led in ctx.multi_survey_ledgers.values():
        tiers.add(led.record.data_tier)
    if "radio" in ctx.surveys and ctx.config.radio_mode == "distance_scaled_eirp":
        tiers.add("illustrative_calibration")  # transmitter luminosity function
    if "radio" in ctx.surveys and ctx.config.radio_mode == "fixed_power_eirp":
        assert ctx.radio_mark is not None
        if ctx.is_multi_survey_radio:
            for rm in ctx.multi_survey_recovery_models.values():
                tiers.add(rm.data_tier)
                if (
                    not (
                        rm.is_verified_eligible
                        and rm.matches_signal_class(ctx.radio_mark.signal_class_sha256)
                    )
                    and rm.data_tier not in ILLUSTRATIVE_TIERS
                ):
                    tiers.add("illustrative_calibration")
        else:
            assert ctx.recovery_model is not None
            tiers.add(ctx.recovery_model.data_tier)
            if (
                not (
                    ctx.recovery_model.is_verified_eligible
                    and ctx.recovery_model.matches_signal_class(ctx.radio_mark.signal_class_sha256)
                )
                and ctx.recovery_model.data_tier not in ILLUSTRATIVE_TIERS
            ):
                tiers.add("illustrative_calibration")
    if ctx.background is not None:
        tiers.add(ctx.background.data_tier)
        if "radio" in ctx.surveys and ctx.config.radio_mode == "flat_probability":
            tiers.add("illustrative_calibration")
        elif "radio" in ctx.surveys and ctx.config.radio_mode == "fixed_power_eirp":
            assert ctx.radio_mark is not None
            parent_rec = (
                ctx.multi_survey_recovery_models.get(ctx.radio_surveys[0].id)
                if ctx.is_multi_survey_radio
                else ctx.recovery_model
            )
            assert parent_rec is not None
            if not (
                parent_rec.is_merged_verified_eligible
                and parent_rec.matches_signal_class(ctx.radio_mark.signal_class_sha256)
            ):
                tiers.add("illustrative_calibration")
    return sorted(tiers)


def _active_surveys(ctx: RunContext) -> list[dict]:
    if ctx.is_multi_survey_radio:
        rows = []
        for s in ctx.radio_surveys:
            row = {
                "id": s.id,
                "channel": s.channel,
                "pointing_group_id": s.pointing_group_id,
                "data_tier": s.data_tier,
                "catalog_sha256": s.catalog_sha256,
            }
            if s.id in ctx.multi_survey_ledgers:
                row["sensitivity_ledger_sha256"] = ctx.multi_survey_ledgers[s.id].file_sha256
            rows.append(row)
        for c, s in ctx.surveys.items():
            if c == "radio":
                continue
            rows.append(
                {
                    "id": s.id,
                    "channel": s.channel,
                    "pointing_group_id": s.pointing_group_id,
                    "data_tier": s.data_tier,
                    "catalog_sha256": s.catalog_sha256,
                }
            )
    else:
        rows = [
            {
                "id": s.id,
                "channel": s.channel,
                "pointing_group_id": s.pointing_group_id,
                "data_tier": s.data_tier,
                "catalog_sha256": s.catalog_sha256,
            }
            for s in ctx.surveys.values()
        ]
    if ctx.background is not None:  # merged extension: listed after the surveys it joins
        parent = ctx.surveys["radio"]
        rows.append(
            {
                "id": ctx.background.survey_id,
                "channel": "radio",
                "pointing_group_id": parent.pointing_group_id,
                "data_tier": ctx.background.data_tier,
                "catalog_sha256": None,
                "background_summary_sha256": ctx.background.source_sha256,
                "merged_into": parent.id,
                "pointing_merge_policy": UNION_TARGETS_BY_POINTING,
            }
        )
    return rows


def _multi_survey_results_summary(ctx: RunContext) -> dict:
    """Structured ``results.multi_survey_radio`` block (emitted ONLY when multi-survey is active)."""
    assert ctx.multi_survey_union is not None
    per_survey_tiers: dict[str, list[str]] = {}
    for sv in ctx.radio_surveys:
        st = {sv.data_tier}
        if sv.radio_sensitivity is not None:
            st.add(sv.radio_sensitivity.data_tier)
        if sv.id in ctx.multi_survey_ledgers:
            st.add(ctx.multi_survey_ledgers[sv.id].record.data_tier)
        if sv.id in ctx.multi_survey_recovery_models:
            st.add(ctx.multi_survey_recovery_models[sv.id].data_tier)
        per_survey_tiers[sv.id] = sorted(st)
    unverified: list[str] = []
    if ctx.config.radio_mode == "fixed_power_eirp" and ctx.radio_mark is not None:
        for sv in ctx.radio_surveys:
            rm = ctx.multi_survey_recovery_models[sv.id]
            if not (
                rm.is_verified_eligible
                and rm.matches_signal_class(ctx.radio_mark.signal_class_sha256)
            ):
                unverified.append(sv.id)
    has_illustrative = bool(
        unverified
        or ctx.config.radio_mode == "distance_scaled_eirp"
        or any(t in ILLUSTRATIVE_TIERS for ts in per_survey_tiers.values() for t in ts)
    )
    return {
        "survey_ids": [sv.id for sv in ctx.radio_surveys],
        "pointing_group_ids": [sv.pointing_group_id for sv in ctx.radio_surveys],
        "one_latent_beacon_rule": "p_i = p_radio * [1 - prod_s (1 - eps_{i,s})]",
        "merge_provenance": ctx.multi_survey_union.provenance.as_dict(),
        "per_survey_tiers": per_survey_tiers,
        "effective_radio_tier": "illustrative_calibration" if has_illustrative else "verified",
        "unverified_recovery_survey_ids": unverified,
        "sensitivity_ledger_sha256s": {
            sid: led.file_sha256 for sid, led in ctx.multi_survey_ledgers.items()
        },
        "recovery_models_by_survey": {
            sid: rm.as_dict() for sid, rm in ctx.multi_survey_recovery_models.items()
        },
    }


def score_hypotheses(
    graph: FactorGraph, cfg: RunConfig, hypothesis_ids: Sequence[str] | None = None
) -> tuple[RunContext, dict]:
    """Score requested hypotheses; returns the context and the ``results`` block."""
    ctx = build_context(graph, cfg)
    ids = list(hypothesis_ids) if hypothesis_ids is not None else sorted(graph.hypotheses)
    grid = lookback_grid(graph, cfg.lookback_grid_points) if cfg.marginalize_lookback else None
    scored: dict[str, dict] = {}
    quarantine: list[dict] = []
    for hid in ids:
        hyp = graph.hypotheses[hid]
        if hyp.is_quarantined:
            assert hyp.monoculture_audit is not None
            quarantine.append(
                {
                    "hypothesis_id": hid,
                    "quarantine_reason": hyp.quarantine_reason,
                    "monoculture_audit": hyp.monoculture_audit.model_dump(),
                    "empirical_score": None,
                }
            )
            continue
        scored[hid] = (
            evaluate_hypothesis(hyp, ctx)
            if grid is None
            else evaluate_hypothesis_marginalized(hyp, ctx, grid)
        )
    results: dict = {
        "likelihood_conventions": {
            "log10_p_data_given_h": "raw log10 probability of the observed data under H",
            "log10_lr_vs_null": "log10 [P(data|H) / P(data|component null)]; nulls in NULL_MODELS",
            "null_models": NULL_MODELS,
            "bayes_factors": "over the intersection of shared active channels only",
        },
        "hypotheses": scored,
        "tier3_quarantine": quarantine,
        "pairwise_bayes_factors": [
            compare_pair(scored[a], scored[b]) for a, b in itertools.combinations(sorted(scored), 2)
        ],
    }
    if cfg.headline_pair:
        a, b = cfg.headline_pair
        hl = compare_pair(scored[a], scored[b])
        hl["headline"] = headline_summary(hl, cfg.include_illustrative_in_headline)
        results["headline"] = hl
    if cfg.ir_pair and "infrared" in ctx.surveys:
        results["ir_calibration_sweep"] = ir_reversal_sweep(ctx, *cfg.ir_pair)
    if ctx.is_multi_survey_radio:
        # v0.5.0a: emitted ONLY when multi-survey or non-default radio is active so all 11
        # canonical v0.4.2 single-survey results_sha256 digests stay byte-identical.
        results["multi_survey_radio"] = _multi_survey_results_summary(ctx)
    if grid is not None:  # keys added only when marginalising: single-T results unchanged
        results[LOOKBACK_MARGINALIZATION] = {
            "enabled": True,
            **grid.as_dict(),
            "space": MARGINAL_SPACE,
            "term_semantics": MARGINAL_TERM_SEMANTICS,
            "hypotheses": {
                hid: {
                    "marginalized": h[LOOKBACK_MARGINALIZATION]["marginalized"],
                    "not_marginalized_reason": h[LOOKBACK_MARGINALIZATION][
                        "not_marginalized_reason"
                    ],
                }
                for hid, h in scored.items()
            },
        }
        if "ir_calibration_sweep" in results:
            results["ir_calibration_sweep"]["lookback_note"] = (
                "calibration sweep evaluated at the fixed registry lookback default, "
                "not lookback-marginalised"
            )
    return ctx, results


def run_comparison(
    graph: FactorGraph, cfg: RunConfig, hypothesis_ids: Sequence[str] | None = None
) -> dict:
    """Score hypotheses and assemble a RunReceipt (dict, JSON-ready)."""
    ctx, results = score_hypotheses(graph, cfg, hypothesis_ids)
    git_sha, git_head = git_state(graph.root)
    cfg_dict = asdict(cfg)
    if cfg.recovery_model_override is None:
        cfg_dict.pop("recovery_model_override", None)
    else:
        cfg_dict["recovery_model_override"] = cfg.recovery_model_override.as_dict()
    if not cfg.recovery_models_by_survey:
        cfg_dict.pop("recovery_models_by_survey", None)
    else:
        cfg_dict["recovery_models_by_survey"] = {
            sid: rm.as_dict() for sid, rm in cfg.recovery_models_by_survey
        }
    if cfg.radio_survey_ids is None:
        cfg_dict.pop("radio_survey_ids", None)
    else:
        cfg_dict["radio_survey_ids"] = list(cfg.radio_survey_ids)
    created = datetime.now(UTC)
    digest = hashlib.sha256(json.dumps(cfg_dict, sort_keys=True).encode()).hexdigest()[:10]
    extra: dict = {}
    if cfg.geometry == FINITE_DISK:
        extra["disk_profile"] = cfg.disk_profile
    if cfg.marginalize_lookback:  # prior bounds, grid and weights (also inside results)
        marg = results[LOOKBACK_MARGINALIZATION]
        extra[LOOKBACK_MARGINALIZATION] = {k: marg[k] for k in ("parameter", "prior", "quadrature")}
    if ctx.is_multi_survey_radio:
        extra["radio_survey_ids"] = [sv.id for sv in ctx.radio_surveys]
        if ctx.multi_survey_ledgers:
            extra["sensitivity_ledgers"] = {
                sid: led.file_sha256 for sid, led in ctx.multi_survey_ledgers.items()
            }
    return {
        **extra,
        "receipt_schema_version": RECEIPT_SCHEMA_VERSION,
        "run_id": f"{created.strftime('%Y%m%dT%H%M%S%fZ')}-{digest}",
        "created_at_utc": created.isoformat(),
        "git_sha": git_sha,
        "git_head": git_head,
        "rng_seed": cfg.seed,
        "geometry_mode": cfg.geometry,
        "radio_mode": cfg.radio_mode,
        "radio_mark_id": cfg.radio_mark_id,
        "condition_on_earth_unreached": cfg.condition_on_earth_unreached,
        "config": cfg_dict,
        "active_surveys": _active_surveys(ctx),
        "evidence_claims": [c.model_dump() for c in ctx.evidence_claims],
        # Receipt schema v5: the policy is always stated; merge_provenance is None unless
        # union_targets_by_pointing actually merged an extension into its parent.
        "pointing_merge_policy": cfg.pointing_merge_policy,
        "merge_provenance": ctx.merge_provenance.model_dump() if ctx.merge_provenance else None,
        # v0.2.1b: provenance of the merged background field (None unless merged): pinned
        # SHA-256, tier, clean code_git_sha, exact N_bg, de-duplication counters including
        # suspected_unmatched_primary (ruling v0.2.1-R3) and the retrieved-vs-published scope.
        "background_field": ctx.background_field.summary() if ctx.background_field else None,
        "held_out_extension_surveys": list(ctx.held_out_surveys),
        "data_tiers_used": _data_tiers(ctx),
        "headline_policy": HEADLINE_WITH_ILLUSTRATIVE
        if cfg.include_illustrative_in_headline
        else HEADLINE_VERIFIED,
        "headline_log10_bf": results["headline"]["headline"]["log10_bf"]
        if "headline" in results
        else None,
        "headline_exclusion_notes": results["headline"]["headline"]["headline_exclusion_notes"]
        if "headline" in results
        else [],
        "results": results,
    }


def canonical_sha256(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=True).encode()).hexdigest()


def results_digest(receipt: dict) -> str:
    """SHA-256 of the canonical numeric results block (deterministic-replay fingerprint)."""
    return canonical_sha256(receipt["results"])


def write_receipt(receipt: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt = {**receipt, "results_sha256": results_digest(receipt)}
    path = out_dir / f"{receipt['run_id']}.json"
    path.write_text(json.dumps(receipt, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path
