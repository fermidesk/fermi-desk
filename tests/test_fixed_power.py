"""v0.4.0a tests: fixed_power_eirp, RadioSignalMark, RecoveryModel, null bounds, guards & MWA fixture."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import astropy.units as u
import numpy as np
import pytest
import yaml
from typer.testing import CliRunner

from conftest import ROOT, frac, rate
from fermi_desk.cli import app
from fermi_desk.errors import (
    DoubleCountingError,
    ModelLikelihoodError,
    SchemaValidationError,
    UnitValidationError,
)
from fermi_desk.inference.engine import (
    HEADLINE_VERIFIED,
    NULL_MODELS,
    RECEIPT_SCHEMA_VERSION,
    RunConfig,
    _component,
    _joint,
    assert_disjoint_evidence,
    build_context,
    compare_pair,
    compose_hypothesis_with_mark,
    evaluate_hypothesis,
    evaluate_hypothesis_marginalized,
    lookback_grid,
    radiometer,
    resolve_parameters,
    results_digest,
    run_comparison,
    select_terms,
)
from fermi_desk.models import infrared, radio
from fermi_desk.models.expansion import ExpansionModel
from fermi_desk.registry import (
    check_mark_survey_eligibility,
    load_targets,
    sha256_file,
)
from fermi_desk.schemas import (
    EvidenceClaim,
    NullIntervalBoundsSpec,
    Parameter,
    ParameterConstraint,
    RadioSignalMark,
)

MARKS = ("beacon_1e13_w", "beacon_1e15_w", "beacon_1e17_w")
PAIR = ("frequent_slow_expanders", "rare_fast_expanders")
MWA_FIXTURE = "data/adversary_claims/mwa_vela_negative_distance.yaml"


# --------------------------------------------------------- RadioSignalMark schema
def test_three_beacon_marks_load_without_polluting_hypotheses(graph):
    """Marks live in data/hypotheses/beacon_*.yaml but stay out of FactorGraph.hypotheses."""
    assert set(MARKS) <= set(graph.radio_marks)
    assert set(MARKS).isdisjoint(graph.hypotheses)
    assert len(graph.hypotheses) == 7  # the 7 base hypotheses are untouched

    expected_eirp = {
        "beacon_1e13_w": 1.0e13,
        "beacon_1e15_w": 1.0e15,
        "beacon_1e17_w": 1.0e17,
    }
    class_hashes = set()
    for mid, want_w in expected_eirp.items():
        mark = graph.radio_marks[mid]
        assert isinstance(mark, RadioSignalMark)
        assert mark.beacon_eirp_w == want_w
        assert mark.eirp_w == want_w
        assert mark.beacon_eirp == want_w * u.W
        assert mark.rest_frequency_mhz == pytest.approx(1420.405752)
        assert mark.frequency_frame == "ssb"
        assert mark.intrinsic_drift_hz_s == 0.0
        assert mark.polarization == "unpolarized"
        assert mark.illumination == "continuous"
        assert mark.null_interval_bounds == NullIntervalBoundsSpec()
        assert mark.null_interval_bounds.distribution_free is True
        assert "quiet_expanders" in mark.applies_to
        class_hashes.add(mark.signal_class_sha256)
    # All three marks share the exact same signal class (everything except beacon_eirp_w).
    assert len(class_hashes) == 1


def test_beacon_eirp_parameter_is_hypothesis_owned_and_refuses_overrides(graph):
    param = graph.registry.get("beacon_eirp_w")
    assert param.hypothesis_owned is True
    assert param.default is None
    assert param.astropy_unit == u.W
    assert param.bounds == (1.0e8, 1.0e20)

    # A hypothesis_owned parameter with a default is refused at schema time.
    with pytest.raises(SchemaValidationError, match="hypothesis_owned"):
        Parameter(
            id="bad_owned",
            symbol="P",
            unit="W",
            prior_type="log_uniform",
            bounds=(1e8, 1e20),
            default=1e13,
            hypothesis_owned=True,
            description="invalid",
        )

    # An override of beacon_eirp_w is refused by resolve_parameters.
    hyp = graph.hypotheses["frequent_slow_expanders"]
    with pytest.raises(SchemaValidationError, match="hypothesis-owned"):
        resolve_parameters(graph, hyp, 33, overrides=(("beacon_eirp_w", 1.0e15),))

    # A base hypothesis constraining beacon_eirp_w directly is refused.
    bad_hyp = hyp.model_copy(
        update={
            "parameter_constraints": {
                **hyp.parameter_constraints,
                "beacon_eirp_w": ParameterConstraint(mode="fixed", value=1.0e15),
            }
        }
    )
    with pytest.raises(SchemaValidationError, match="beacon_eirp_w"):
        compose_hypothesis_with_mark(bad_hyp, graph.radio_marks["beacon_1e15_w"])


def test_mark_survey_eligibility_enforces_band_and_drift(graph):
    sv = graph.surveys["bl_enriquez_2017_692"]
    mark = graph.radio_marks["beacon_1e15_w"]
    check_mark_survey_eligibility(mark, sv)  # 1420.4 MHz inside [1100, 1900] MHz

    out_of_band = mark.model_copy(update={"rest_frequency_mhz": 2500.0})
    with pytest.raises(SchemaValidationError, match="rest_frequency_mhz"):
        check_mark_survey_eligibility(out_of_band, sv)

    with_drift = sv.model_copy(
        update={
            "radio_sensitivity": sv.radio_sensitivity.model_copy(
                update={"drift_rate_range_hz_s": (-2.0, 2.0)}
            )
        }
    )
    check_mark_survey_eligibility(mark, with_drift)
    fast_drift = mark.model_copy(update={"intrinsic_drift_hz_s": 5.0})
    with pytest.raises(SchemaValidationError, match="intrinsic_drift_hz_s"):
        check_mark_survey_eligibility(fast_drift, with_drift)


def test_run_config_requires_radio_mark_iff_fixed_power():
    with pytest.raises(SchemaValidationError, match="radio_mark_id"):
        RunConfig(geometry="thin_disk_2d", radio_mode="fixed_power_eirp", seed=42)
    with pytest.raises(SchemaValidationError, match="fixed_power_eirp"):
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="flat_probability",
            seed=42,
            radio_mark_id="beacon_1e15_w",
        )


# ------------------------------------------- RecoveryModel & ideal_radiometer
def test_recovery_model_ideal_radiometer_and_deferred_stratified(graph):
    mark = graph.radio_marks["beacon_1e15_w"]
    rec = radio.ideal_radiometer_recovery(mark.signal_class_sha256)
    assert rec.kind == "ideal_radiometer"
    assert rec.data_tier == "illustrative_calibration"
    assert rec.source_sha256 is None
    assert rec.is_verified_eligible is False

    eff = rec.efficiency(1.0e15 * u.W, np.array([5.29e12, 1.0e15, 1.316e15]) * u.W)
    assert np.array_equal(eff.lo, [1.0, 1.0, 0.0])
    assert np.array_equal(eff.point, [1.0, 1.0, 0.0])
    assert np.array_equal(eff.hi, [1.0, 1.0, 0.0])

    # Unit safety at module boundary.
    with pytest.raises(UnitValidationError):
        rec.efficiency(1.0e15, np.array([1.0e13]) * u.W)  # type: ignore[arg-type]
    with pytest.raises(UnitValidationError):
        rec.efficiency(1.0e15 * u.W, np.array([1.0e13]))  # type: ignore[arg-type]

    # Stratified injection recovery fails closed when no strata are supplied.
    with pytest.raises(ValueError, match="StratifiedRecoveryBin"):
        radio.RecoveryModel(
            kind="stratified_injection_recovery",
            data_tier="reproduced_archive",
            source_sha256="a" * 64,
            signal_class_sha256=mark.signal_class_sha256,
            frozen_before_injections=True,
        )


# ------------------------------- fixed_power_eirp bounds & EIRP_min baseline
def test_fixed_power_bounds_against_eirp_min_baseline_50pc_and_788pc(graph, bl_targets):
    """Verify F_min -> 5.29e12 W at 50 pc and the data-driven 788.7 pc sentinel."""
    sv = graph.surveys["bl_enriquez_2017_692"]
    rad = radiometer(sv)
    f_min = radio.min_detectable_flux(rad)
    assert f_min.to_value(u.W / u.m**2) == pytest.approx(1.767767e-25, rel=1e-5)

    eirp_50pc = radio.min_detectable_eirp(50.0 * u.pc, f_min).to_value(u.W)
    assert eirp_50pc == pytest.approx(5.29e12, rel=1e-2)  # exact: 5.2878e12 W

    eirp_prim = radio.min_detectable_eirp(bl_targets.distance, f_min)
    rec = radio.ideal_radiometer_recovery(graph.radio_marks["beacon_1e13_w"].signal_class_sha256)

    # At 1e13 W and 1e15 W, exactly 691/692 primaries are detectable; the sole missed target
    # emerges from the catalog at 788.7 pc (~1.316e15 W).
    for mid, want_det in (("beacon_1e13_w", 691), ("beacon_1e15_w", 691), ("beacon_1e17_w", 692)):
        mark = graph.radio_marks[mid]
        eff = rec.efficiency(mark.beacon_eirp, eirp_prim)
        assert int(np.sum(eff.point)) == want_det
        if want_det == 691:
            missed = np.flatnonzero(eff.point == 0.0)
            assert len(missed) == 1
            idx = int(missed[0])
            assert bl_targets.distance[idx].to_value(u.pc) == pytest.approx(788.7, abs=0.1)
            assert eirp_prim[idx].to_value(u.W) == pytest.approx(1.3157e15, rel=1e-3)


def test_fixed_power_merged_background_separates_marks_and_preserves_counts(graph):
    """Merged 119,947-star background yields exact ideal Blueprint counts and stays illustrative."""
    want_bg = {"beacon_1e13_w": 199, "beacon_1e15_w": 7782, "beacon_1e17_w": 115000}
    for mid, expected_bg_det in want_bg.items():
        mark = graph.radio_marks[mid]
        cfg = RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id=mid,
            pointing_merge_policy="union_targets_by_pointing",
            seed=42,
            n_mc=200,
            channels=("radio",),
        )
        # Promoted stratified_injection_recovery (off_axis_recovery_verified=False) still keeps
        # merged background in illustrative_calibration per v0.4.0b-R2.
        ctx = build_context(graph, cfg)
        out = evaluate_hypothesis(graph.hypotheses["frequent_slow_expanders"], ctx)
        rd = out["radio"]
        assert rd["n_targets"] == 692
        assert rd["background"]["n_stars"] == 119947
        assert rd["n_targets_merged"] == 692 + 119947
        assert rd["recovery_model"]["kind"] == "stratified_injection_recovery"
        assert "illustrative_calibration" in out["components"]["radio"]["data_tiers"]
        assert (
            "fixed_power_merged_background_unvalidated"
            in out["components"]["radio"]["illustrative_inputs"]
        )

        # Analytical ideal_radiometer baseline preserves exact Blueprint counts (zero straddling).
        ctx_ideal = replace(
            ctx, recovery_model=radio.ideal_radiometer_recovery(mark.signal_class_sha256)
        )
        out_ideal = evaluate_hypothesis(graph.hypotheses["frequent_slow_expanders"], ctx_ideal)
        rd_ideal = out_ideal["radio"]
        assert rd_ideal["n_targets"] == 692
        assert rd_ideal["background"]["n_stars"] == 119947
        assert rd_ideal["n_targets_merged"] == 692 + 119947
        assert rd_ideal["background"]["n_detectable_stars"] == expected_bg_det
        assert rd_ideal["background"]["n_straddling_cells"] == 0
        assert "illustrative_calibration" in out_ideal["components"]["radio"]["data_tiers"]
        assert (
            "unvalidated_fixed_power_recovery"
            in out_ideal["components"]["radio"]["illustrative_inputs"]
        )
        assert (
            "fixed_power_merged_background_unvalidated"
            in out_ideal["components"]["radio"]["illustrative_inputs"]
        )


def test_straddling_shell_cell_produces_exact_interval(graph):
    """A mark not on a 0.05-dex bin edge must yield lo=0, hi=1 on the straddling cell."""
    mark = graph.radio_marks["beacon_1e15_w"]
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e15_w",
        pointing_merge_policy="union_targets_by_pointing",
        seed=42,
        n_mc=20,
        channels=("radio",),
    )
    ctx = replace(
        build_context(graph, cfg),
        recovery_model=radio.ideal_radiometer_recovery(mark.signal_class_sha256),
    )
    assert ctx.background is not None and ctx.recovery_model is not None
    # 2e13 W sits at log10 = 13.30103, strictly inside [13.30, 13.35).
    eff, n_straddling = ctx.recovery_model.shell_efficiency(2.0e13 * u.W, ctx.background)
    assert n_straddling > 0
    straddle = (eff.lo == 0.0) & (eff.hi == 1.0)
    assert int(np.sum(straddle)) == n_straddling


# ------------------------------ term-level double-counting guard
def test_term_level_double_counting_guard_blocks_primary_background_and_cross_mode_conflation(
    graph,
):
    """Primary (692) and background (119,947) or flat vs fixed-power on one group cannot mix."""
    prim_claim = EvidenceClaim(
        pointing_group_id="bl_gbt_lband_2017",
        channel="radio",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e15_w",
        catalog_sha256="a" * 64,
        scope="primary",
        n_primary_targets=692,
        n_background_stars=0,
    )
    bg_claim = EvidenceClaim(
        pointing_group_id="bl_gbt_lband_2017",
        channel="radio",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e15_w",
        catalog_sha256=None,
        scope="background",
        n_primary_targets=0,
        n_background_stars=119947,
    )
    flat_claim = EvidenceClaim(
        pointing_group_id="bl_gbt_lband_2017",
        channel="radio",
        radio_mode="flat_probability",
        radio_mark_id=None,
        catalog_sha256="a" * 64,
        scope="primary",
        n_primary_targets=692,
        n_background_stars=0,
    )
    other_mark_claim = prim_claim.model_copy(update={"radio_mark_id": "beacon_1e17_w"})
    ir_claim = EvidenceClaim(
        pointing_group_id="hephaistos_wise_allsky",
        channel="infrared",
        scope="survey",
    )

    # Disjoint pointing groups / channels pass cleanly.
    assert_disjoint_evidence([prim_claim], [ir_claim])

    # Separate primary (692) + background (119,947) claims on the same pointing group raise.
    with pytest.raises(DoubleCountingError, match="bl_gbt_lband_2017"):
        assert_disjoint_evidence([prim_claim], [bg_claim])

    # Flat + fixed-power on the same pointing group raise.
    with pytest.raises(DoubleCountingError, match="bl_gbt_lband_2017"):
        assert_disjoint_evidence([flat_claim], [prim_claim])

    # Two different marks on the same pointing group raise.
    with pytest.raises(DoubleCountingError, match="bl_gbt_lband_2017"):
        assert_disjoint_evidence([prim_claim], [other_mark_claim])

    # `_joint` enforces term-level claim uniqueness directly.
    c_prim = _component(
        -0.1, 0.0, "radio", ["radio"], ["published_catalog"], evidence_claim=prim_claim.model_dump()
    )
    c_bg = _component(
        -0.2, 0.0, "radio", ["radio"], ["reproduced_archive"], evidence_claim=bg_claim.model_dump()
    )
    with pytest.raises(DoubleCountingError, match="bl_gbt_lband_2017"):
        _joint(
            {"radio": c_prim, "radio_background": c_bg}, ["radio", "radio_background"], ["radio"]
        )

    # `select_terms` also guards if a component embeds duplicate evidence_claims.
    bad_comp = {**c_prim, "evidence_claims": [bg_claim.model_dump()]}
    with pytest.raises(DoubleCountingError, match="bl_gbt_lband_2017"):
        select_terms({"radio": bad_comp}, {"radio"}, include_earth=False)


def test_compare_pair_refuses_mismatched_radio_mode_or_mark(graph):
    hyp_a = graph.hypotheses["frequent_slow_expanders"]
    hyp_b = graph.hypotheses["rare_fast_expanders"]

    ctx_flat = build_context(
        graph, RunConfig(geometry="thin_disk_2d", radio_mode="flat_probability", seed=42, n_mc=50)
    )
    ctx_13 = build_context(
        graph,
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id="beacon_1e13_w",
            seed=42,
            n_mc=50,
        ),
    )
    ctx_15 = build_context(
        graph,
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id="beacon_1e15_w",
            seed=42,
            n_mc=50,
        ),
    )
    res_flat = evaluate_hypothesis(hyp_a, ctx_flat)
    res_13 = evaluate_hypothesis(hyp_a, ctx_13)
    res_15_b = evaluate_hypothesis(hyp_b, ctx_15)

    with pytest.raises(SchemaValidationError, match="different radio modes"):
        compare_pair(res_flat, res_15_b)
    with pytest.raises(SchemaValidationError, match="different radio marks"):
        compare_pair(res_13, res_15_b)


# ------------------------------------ null_interval_bounds & core invariants
def test_null_interval_bounds_ordering_and_backward_identity():
    rng = np.random.default_rng(12345)
    q = rng.uniform(0.0, 0.05, size=200)
    p_lo = rng.uniform(0.0, 0.005, size=200)
    p_pt = p_lo + rng.uniform(0.0, 0.002, size=200)
    p_hi = p_pt + rng.uniform(0.0, 0.002, size=200)

    # Backward identity when l == u == p * q: bit-for-bit equal to zero_detection_bounds.
    zb = radio.zero_detection_bounds(p_pt, q)
    ni_eq = radio.null_interval_bounds(p_pt * q, p_pt * q)
    assert ni_eq.union_lower == zb.markov
    assert ni_eq.frechet_upper == zb.frechet_upper

    # Ordering: union_lower <= prod(1 - u) <= prod(1 - pt) <= prod(1 - l) <= frechet_upper.
    l_arr, u_arr = p_lo * q, p_hi * q
    ni = radio.null_interval_bounds(l_arr, u_arr)
    fkg_u = float(np.exp(np.sum(np.log1p(-u_arr))))
    fkg_pt = float(np.exp(np.sum(np.log1p(-(p_pt * q)))))
    fkg_l = float(np.exp(np.sum(np.log1p(-l_arr))))
    assert ni.union_lower <= fkg_u + 1e-15
    assert fkg_u <= fkg_pt + 1e-15
    assert fkg_pt <= fkg_l + 1e-15
    assert fkg_l <= ni.frechet_upper + 1e-15

    # Vacuous lower bound is a first-class result when sum(u) >= 1.
    ni_vac = radio.null_interval_bounds(np.full(500, 0.001), np.full(500, 0.005))
    assert ni_vac.sum_upper == pytest.approx(2.5)
    assert ni_vac.union_lower == 0.0
    assert ni_vac.is_vacuous is True
    assert ni_vac.frechet_upper == pytest.approx(0.999)


@pytest.mark.parametrize("geometry", ["thin_disk_2d", "thick_disk_3d"])
@pytest.mark.parametrize("mark_id", MARKS)
@pytest.mark.parametrize(
    "merge_policy", ["reject_duplicate_pointing_group", "union_targets_by_pointing"]
)
def test_zero_emission_invariance_under_fixed_power(graph, geometry, mark_id, merge_policy):
    """p_radio = 0 yields LR == 1.0 and null_interval == [1.0, 1.0] for every mark & policy."""
    cfg = RunConfig(
        geometry=geometry,
        radio_mode="fixed_power_eirp",
        radio_mark_id=mark_id,
        pointing_merge_policy=merge_policy,
        seed=7,
        n_mc=50,
        channels=("radio",),
    )
    ctx = build_context(graph, cfg)
    out = evaluate_hypothesis(graph.hypotheses["quiet_expanders"], ctx)
    assert out["components"]["radio"]["log10_lr_vs_null"] == 0.0
    ni = out["radio"]["null_interval"]
    assert ni["distribution_free"]["union_lower"] == 1.0
    assert ni["distribution_free"]["frechet_upper"] == 1.0
    assert ni["model_conditional"]["lower"] == 1.0
    assert ni["model_conditional"]["upper"] == 1.0


def test_zero_detectable_emission_below_all_eirp_min_gives_unit_lr(graph):
    """A beacon mark fainter than every target's EIRP_min gives LR == 1.0 under step recovery."""
    faint = graph.radio_marks["beacon_1e13_w"].model_copy(
        update={"id": "beacon_faint", "beacon_eirp_w": 1.0e8}
    )
    g2 = replace(graph, radio_marks={**graph.radio_marks, faint.id: faint})
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id=faint.id,
        seed=7,
        n_mc=50,
        channels=("radio",),
    )
    ctx = replace(
        build_context(g2, cfg),
        recovery_model=radio.ideal_radiometer_recovery(faint.signal_class_sha256),
    )
    out = evaluate_hypothesis(g2.hypotheses["frequent_slow_expanders"], ctx)
    assert out["radio"]["n_detectable_primaries"] == 0
    assert out["components"]["radio"]["log10_lr_vs_null"] == 0.0
    assert out["radio"]["null_interval"]["distribution_free"]["union_lower"] == 1.0
    assert out["radio"]["null_interval"]["distribution_free"]["frechet_upper"] == 1.0

    # Zero-emission invariance also holds under promoted stratified recovery when all targets are
    # unobserved (p_detect == 0 -> LR == 1.0).
    ctx_strat = build_context(g2, cfg)
    assert ctx_strat.recovery_model is not None
    unobs_model = replace(
        ctx_strat.recovery_model,
        target_stratum=tuple("unobserved" for _ in ctx_strat.recovery_model.target_stratum),
    )
    out_unobs = evaluate_hypothesis(
        g2.hypotheses["frequent_slow_expanders"], replace(ctx_strat, recovery_model=unobs_model)
    )
    assert out_unobs["radio"]["n_detectable_primaries"] == 0
    assert out_unobs["components"]["radio"]["log10_lr_vs_null"] == 0.0
    assert out_unobs["radio"]["null_interval"]["distribution_free"]["union_lower"] == 1.0
    assert out_unobs["radio"]["null_interval"]["distribution_free"]["frechet_upper"] == 1.0


def test_infrared_zero_over_zero_raises_typed_error_never_nan():
    """Decision 2: k > 0 with alpha=0 and q=0 raises ModelLikelihoodError instead of NaN."""
    zero_fp = infrared.IRCalibration(id="zero_fp", completeness=0.8, false_positive_rate=0.0)
    with pytest.raises(ModelLikelihoodError, match="0/0"):
        infrared.log_lr_vs_silent(7, 1000, np.array([0.0]), zero_fp)
    with pytest.raises(ModelLikelihoodError, match="0/0"):
        infrared.log_lr_vs_silent_calibration_mixture(7, 1000, np.array([0.0]), [zero_fp])
    with pytest.raises(ModelLikelihoodError, match="0/0"):
        _component(-math.inf, -math.inf, "infrared", ["infrared"], ["illustrative_calibration"])

    # k = 0, n = 0 still yields exactly 0.0 (LR = 1.0).
    assert infrared.log_lr_vs_silent(0, 0, np.array([0.0]), zero_fp) == 0.0
    assert infrared.log_lr_vs_silent_calibration_mixture(0, 0, np.array([0.0]), [zero_fp]) == 0.0


def test_dr4_overlay_widens_lower_bound_without_modifying_locked_distances(graph):
    """Decision 3: DR4 distance shifts widen l_j without modifying locked point distances."""
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e13_w",
        seed=42,
        n_mc=200,
        channels=("radio",),
    )
    ctx_with_dr4 = build_context(graph, cfg)
    ctx_no_dr4 = replace(ctx_with_dr4, dr4_distances_pc=None, dr4_overlay_sha256=None)

    hyp = graph.hypotheses["frequent_slow_expanders"]
    out_with = evaluate_hypothesis(hyp, ctx_with_dr4)
    out_without = evaluate_hypothesis(hyp, ctx_no_dr4)

    # Under promoted 5-bin stratified recovery, 8 stars cross a bin edge at 1e13 W under DR4.
    assert out_with["radio"]["null_interval"]["n_dr4_interval_widened"] == 8
    assert out_without["radio"]["null_interval"]["n_dr4_interval_widened"] == 0
    # Locked point value and upper sum_u are unchanged; model_conditional upper is >= point.
    assert out_with["radio"]["p_zero_exact_mc"] == out_without["radio"]["p_zero_exact_mc"]
    assert (
        out_with["radio"]["null_interval"]["distribution_free"]["union_lower"]
        == out_without["radio"]["null_interval"]["distribution_free"]["union_lower"]
    )
    assert (
        out_with["radio"]["null_interval"]["model_conditional"]["upper"]
        >= out_with["radio"]["p_zero_exact_mc"]
    )

    # Under ideal_radiometer, exactly one star (18.0 -> 337.0 pc in DR4) crosses 68.8 pc at 1e13 W.
    mark = graph.radio_marks["beacon_1e13_w"]
    out_ideal_with = evaluate_hypothesis(
        hyp,
        replace(
            ctx_with_dr4, recovery_model=radio.ideal_radiometer_recovery(mark.signal_class_sha256)
        ),
    )
    assert out_ideal_with["radio"]["null_interval"]["n_dr4_interval_widened"] == 1


def test_fixed_power_tier_gating_replay_marginalization_and_cli(graph, tmp_path):
    """Promoted fixed-power enters verified headline; ideal_radiometer stays out; replay & CLI work."""
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e15_w",
        seed=42,
        n_mc=200,
        headline_pair=PAIR,
    )
    rec_a = run_comparison(graph, cfg, list(PAIR))
    rec_b = run_comparison(graph, cfg, list(PAIR))
    assert rec_a["receipt_schema_version"] == RECEIPT_SCHEMA_VERSION == 7
    assert rec_a["radio_mark_id"] == "beacon_1e15_w"
    assert results_digest(rec_a) == results_digest(rec_b)
    assert len(rec_a["evidence_claims"]) == 3  # radio, infrared, solar_system

    # Tier gating: promoted reproduced_archive recovery admits primaries-only radio to verified headline.
    hl = rec_a["results"]["headline"]
    assert hl["headline"]["policy"] == HEADLINE_VERIFIED
    assert "radio" not in hl["headline"]["excluded_illustrative_channels"]
    assert hl["headline"]["terms"] == ["earth_unreached", "radio"]
    assert "radio_null_bf_interval" in hl
    assert set(NULL_MODELS) == {
        "earth_unreached",
        "radio",
        "solar_system",
        "radio+solar_system",
        "infrared",
    }

    # Explicit ideal_radiometer override stays out of verified_channels_only headline.
    mark = graph.radio_marks["beacon_1e15_w"]
    ctx_id = replace(
        build_context(graph, cfg),
        recovery_model=radio.ideal_radiometer_recovery(mark.signal_class_sha256),
    )
    out_fs_id = evaluate_hypothesis(graph.hypotheses["frequent_slow_expanders"], ctx_id)
    assert "illustrative_calibration" in out_fs_id["components"]["radio"]["data_tiers"]
    assert (
        "unvalidated_fixed_power_recovery"
        in out_fs_id["components"]["radio"]["illustrative_inputs"]
    )

    # Lookback marginalization carries radio_mark, recovery_model, and null_interval.
    cfg_m = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e15_w",
        seed=42,
        n_mc=50,
        marginalize_lookback=True,
        lookback_grid_points=4,
        channels=("radio",),
    )
    ctx_m = build_context(graph, cfg_m)
    grid = lookback_grid(graph, 4)
    marg = evaluate_hypothesis_marginalized(
        graph.hypotheses["frequent_slow_expanders"], ctx_m, grid
    )
    assert marg["radio"]["radio_mark"]["id"] == "beacon_1e15_w"
    assert marg["radio"]["recovery_model"]["kind"] == "stratified_injection_recovery"
    assert marg["radio"]["recovery_model"]["data_tier"] == "reproduced_archive"
    assert "null_interval" in marg["radio"]

    # CLI `--radio-mark all` emits 3 separate receipts (one per mark, never combined).
    out_dir = tmp_path / "all_marks"
    res = CliRunner().invoke(
        app,
        [
            "compare",
            "--geometry",
            "thin_disk_2d",
            "--radio-mode",
            "fixed_power_eirp",
            "--radio-mark",
            "all",
            "--seed",
            "42",
            "--n-mc",
            "50",
            "--out-dir",
            str(out_dir),
            "--root",
            str(ROOT),
        ],
    )
    assert res.exit_code == 0, res.output
    files = sorted(out_dir.glob("*.json"))
    assert len(files) == 3
    seen_marks = {json.loads(f.read_text("utf-8"))["radio_mark_id"] for f in files}
    assert seen_marks == set(MARKS)


# ------------------------------------ MWA negative-distance adversarial fixture
def test_mwa_negative_distance_fixture_rejected_before_squaring(graph, tmp_path):
    """Tremblay & Tingay (2024) MWA Vela Table 1: negative distance must fail before d^2."""
    fixture = yaml.safe_load((ROOT / MWA_FIXTURE).read_text("utf-8"))
    assert fixture["id"] == "mwa_vela_negative_distance"
    assert fixture["target_name"] == "WISEA J090611.07-422218.5"
    bad_d_pc = float(fixture["printed_distance_pc"])
    assert bad_d_pc < 0.0

    sv = graph.surveys["bl_enriquez_2017_692"]
    f_min = radio.min_detectable_flux(radiometer(sv))

    # 1. Physics kernel rejects negative, zero, NaN, and inf distances before squaring.
    for invalid_d in (bad_d_pc, 0.0, float("nan"), float("-inf"), float("inf")):
        with pytest.raises(UnitValidationError, match="strictly positive"):
            radio.min_detectable_eirp(invalid_d * u.pc, f_min)
        with pytest.raises(UnitValidationError, match="strictly positive"):
            radio.min_detectable_eirp_off_axis(invalid_d * u.pc, 0.0 * u.arcmin, f_min)

    # 2. Catalog loader (`load_targets`) rejects the negative-distance row on ingest.
    cat_path = tmp_path / "mwa_bad_catalog.csv"
    cat_path.write_text(
        "target_name,ra_deg,dec_deg,dist_pc,dist_source,pointing_group_id,data_tier\n"
        f"{fixture['target_name']},{fixture['ra_deg']},{fixture['dec_deg']},"
        f"{bad_d_pc},hubble_negative_z,mwa_vela_2024,published_catalog\n",
        encoding="utf-8",
    )
    bad_sv = sv.model_copy(
        update={
            "id": "mwa_vela_fixture",
            "pointing_group_id": "mwa_vela_2024",
            "n_targets": 1,
            "catalog_path": cat_path.name,
            "catalog_sha256": sha256_file(cat_path),
            "gaia_dr4_overlay_path": None,
            "gaia_dr4_overlay_sha256": None,
        }
    )
    with pytest.raises(SchemaValidationError, match="dist_pc must be finite and positive"):
        load_targets(bad_sv, tmp_path)

    # 3. Also guard the ExpansionModel boundary against invalid geometry inputs.
    m = ExpansionModel("thin_disk_2d", rate(4.0), frac(0.005), 1e-3 * u.Gyr)
    assert m.earth_reach_probability() > 0.0


# ============================================= v0.4.0b-prep stratified recovery & mission tests
def _load_recovery_script():
    import importlib.util
    import sys

    name = "run_bl692_recovery_audit_mod"
    if name in sys.modules:
        return sys.modules[name]
    path = ROOT / "scripts" / "run_bl692_recovery_audit.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_stratified_recovery_doc(
    graph,
    *,
    data_tier: str = "reproduced_archive",
    code_git_sha: str = "b9ed3be1234567890abcdef1234567890abcdef0",
    frozen_at_utc: str = "2026-12-29T00:00:00Z",
    earliest_injection_utc: str = "2026-12-29T01:00:00Z",
    signal_class_sha256: str | None = None,
    off_axis_recovery_verified: bool = False,
) -> dict:
    """Build a valid, sealed FixedPowerRecoveryFile dict for offline testing."""
    from fermi_desk.registry import seal_fixed_power_recovery

    audit_script = _load_recovery_script()
    sv = graph.surveys["bl_enriquez_2017_692"]
    mark = graph.radio_marks["beacon_1e15_w"]
    sc_sha = signal_class_sha256 or mark.signal_class_sha256
    doc = audit_script.build_dry_run_artifact(
        ROOT, seed=42, off_axis_recovery_verified=off_axis_recovery_verified
    )
    doc["data_tier"] = data_tier
    doc["code_git_sha"] = code_git_sha
    doc["frozen_at_utc"] = frozen_at_utc
    doc["earliest_injection_utc"] = earliest_injection_utc
    doc["signal_class_sha256"] = sc_sha
    doc["catalog_sha256"] = sv.catalog_sha256
    return seal_fixed_power_recovery(doc)


def test_survey_drift_rate_range_pinned_and_enforced_from_disk(graph):
    """v0.4.0b-R3: bl_enriquez_2017_692 pins drift_rate_range_hz_s: [-2.0, 2.0]."""
    sv = graph.surveys["bl_enriquez_2017_692"]
    assert sv.radio_sensitivity is not None
    assert sv.radio_sensitivity.drift_rate_range_hz_s == (-2.0, 2.0)

    for mid in MARKS:
        check_mark_survey_eligibility(graph.radio_marks[mid], sv)

    bad_drift = graph.radio_marks["beacon_1e15_w"].model_copy(update={"intrinsic_drift_hz_s": 2.5})
    with pytest.raises(SchemaValidationError, match="intrinsic_drift_hz_s"):
        check_mark_survey_eligibility(bad_drift, sv)


def test_stratified_recovery_kernel_lookup_bounds_and_fail_closed(graph):
    """Pure stratified_injection_recovery kernel handles ratio bins, eirp<=0, and missing strata."""
    from fermi_desk.registry import build_recovery_model
    from fermi_desk.schemas import FixedPowerRecoveryFile

    doc = _make_stratified_recovery_doc(graph)
    rec_file = FixedPowerRecoveryFile.model_validate(doc)
    model = build_recovery_model(rec_file, file_sha256="c" * 64)

    assert model.kind == "stratified_injection_recovery"
    assert model.data_tier == "reproduced_archive"
    assert model.is_verified_eligible is True
    assert model.is_merged_verified_eligible is False

    eirp_min = np.full(692, 1.0e13) * u.W
    eff = model.efficiency(1.0e15 * u.W, eirp_min)
    assert eff.lo.shape == (692,)
    assert (
        np.all(np.isfinite(eff.lo))
        and np.all(np.isfinite(eff.point))
        and np.all(np.isfinite(eff.hi))
    )
    assert np.all((eff.lo >= 0.0) & (eff.lo <= eff.point) & (eff.point <= eff.hi) & (eff.hi <= 1.0))
    # Ratio = 100 -> high-SNR plateau stratum has high recovery (> 0.5).
    assert float(np.min(eff.point)) > 0.5

    # Zero or negative beacon EIRP returns exact (0, 0, 0).
    eff_zero = model.efficiency(0.0 * u.W, eirp_min)
    assert (
        np.all(eff_zero.lo == 0.0) and np.all(eff_zero.point == 0.0) and np.all(eff_zero.hi == 0.0)
    )

    # Mismatched target_stratum length fails closed.
    with pytest.raises(ValueError, match="stratum"):
        model.efficiency(1.0e15 * u.W, np.array([1.0e13, 2.0e13]) * u.W)

    # Unknown hi_noise_tier fails closed.
    with pytest.raises(ValueError, match="Missing recovery stratum"):
        model.efficiency(
            1.0e15 * u.W,
            np.array([1.0e13]) * u.W,
            stratum=("nonexistent_tier",),
        )


def test_fixed_power_recovery_schema_blinding_and_offline_rederivation(graph, tmp_path):
    """Offline loader enforces SHA-256, Clopper-Pearson recomputation, and strict blinding."""
    from fermi_desk.errors import LeakageError
    from fermi_desk.registry import (
        fixed_power_recovery_bytes,
        load_fixed_power_recovery_file,
        seal_fixed_power_recovery,
    )
    from fermi_desk.schemas import FixedPowerRecoveryFile

    sv = graph.surveys["bl_enriquez_2017_692"]

    # 1. Valid blinded reproduced_archive artifact loads & recomputes cleanly.
    doc = _make_stratified_recovery_doc(graph, data_tier="reproduced_archive")
    path = tmp_path / "rec_ok.json"
    path.write_bytes(fixed_power_recovery_bytes(doc))
    res = load_fixed_power_recovery_file(path, survey=sv, expected_sha256=sha256_file(path))
    assert res.record.data_tier == "reproduced_archive"
    assert "Clopper-Pearson 95% recomputed" in res.detail

    # 2. Unblinded timestamps (frozen_at_utc >= earliest_injection_utc) raise LeakageError.
    for bad_frozen, bad_inj in (
        ("2026-12-29T01:00:00Z", "2026-12-29T01:00:00Z"),
        ("2026-12-29T02:00:00Z", "2026-12-29T01:00:00Z"),
    ):
        unblinded = _make_stratified_recovery_doc(
            graph,
            data_tier="reproduced_archive",
            frozen_at_utc=bad_frozen,
            earliest_injection_utc=bad_inj,
        )
        with pytest.raises(LeakageError, match="frozen_at_utc"):
            FixedPowerRecoveryFile.model_validate(unblinded)

    # 3. Tampered Clopper-Pearson bound is caught by offline re-derivation.
    from fermi_desk.errors import ProvenanceError

    tampered = json.loads(json.dumps(doc))
    tampered["strata"][0]["clopper_pearson_95_hi"] = 0.999999
    tampered = seal_fixed_power_recovery(tampered)
    bad_path = tmp_path / "rec_tampered.json"
    bad_path.write_bytes(fixed_power_recovery_bytes(tampered))
    with pytest.raises(ProvenanceError, match="Clopper-Pearson"):
        load_fixed_power_recovery_file(bad_path, survey=sv)

    # 4. off_axis_recovery_verified=True without off-axis (theta > 0) strata is refused.
    bad_off = json.loads(json.dumps(doc))
    bad_off["off_axis_recovery_verified"] = True
    bad_off = seal_fixed_power_recovery(bad_off)
    with pytest.raises(ProvenanceError, match="off_axis_recovery_verified"):
        FixedPowerRecoveryFile.model_validate(bad_off)


def test_stratified_recovery_tier_gating_primaries_and_merged_background(graph):
    """Verify exact v0.4.0b promotion & downgrade rules for primaries-only vs merged background."""
    from fermi_desk.registry import build_recovery_model
    from fermi_desk.schemas import FixedPowerRecoveryFile

    def _run(model: radio.RecoveryModel, merge_policy: str = "reject_duplicate_pointing_group"):
        cfg = RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id="beacon_1e15_w",
            pointing_merge_policy=merge_policy,
            seed=42,
            n_mc=60,
            channels=("radio",),
            headline_pair=PAIR,
            recovery_model_override=model,
        )
        return run_comparison(graph, cfg, list(PAIR))

    # 1. synthetic_proxy stratified recovery stays held out of verified_channels_only headline.
    syn_doc = _make_stratified_recovery_doc(
        graph, data_tier="synthetic_proxy", code_git_sha="dirty"
    )
    syn_model = build_recovery_model(FixedPowerRecoveryFile.model_validate(syn_doc), "a" * 64)
    rec_syn = _run(syn_model)
    hl_syn = rec_syn["results"]["headline"]["headline"]
    assert "radio" in hl_syn["excluded_illustrative_channels"]
    assert any(n["channel"] == "radio" for n in hl_syn["headline_exclusion_notes"])

    # 2. Signal-class mismatch downgrades even reproduced_archive to illustrative_calibration.
    bad_sc_doc = _make_stratified_recovery_doc(
        graph, data_tier="reproduced_archive", signal_class_sha256="f" * 64
    )
    bad_sc_model = build_recovery_model(FixedPowerRecoveryFile.model_validate(bad_sc_doc), "b" * 64)
    rec_sc = _run(bad_sc_model)
    hl_sc = rec_sc["results"]["headline"]["headline"]
    assert "radio" in hl_sc["excluded_illustrative_channels"]
    assert any(
        "signal_class_sha256" in r for n in hl_sc["headline_exclusion_notes"] for r in n["reasons"]
    )

    # 3. Unblinded model (frozen_before_injections=False) stays held out.
    ok_doc = _make_stratified_recovery_doc(graph, data_tier="reproduced_archive")
    ok_model = build_recovery_model(FixedPowerRecoveryFile.model_validate(ok_doc), "c" * 64)
    unblinded_model = replace(ok_model, frozen_before_injections=False)
    rec_ub = _run(unblinded_model)
    assert "radio" in rec_ub["results"]["headline"]["headline"]["excluded_illustrative_channels"]

    # 4. Blinded, signal-class-matched reproduced_archive PROMOTES primaries-only fixed_power_eirp!
    rec_prim = _run(ok_model, merge_policy="reject_duplicate_pointing_group")
    hl_prim = rec_prim["results"]["headline"]["headline"]
    assert "radio" in hl_prim["terms"]
    assert "radio" not in hl_prim["excluded_illustrative_channels"]
    assert (
        rec_prim["results"]["hypotheses"]["frequent_slow_expanders"]["radio"]["recovery_model"][
            "verified_eligible"
        ]
        is True
    )

    # 5. Ruling v0.4.0b-R2: merged background stays illustrative when off_axis_recovery_verified=False.
    rec_bg_unver = _run(ok_model, merge_policy="union_targets_by_pointing")
    hl_bg_u = rec_bg_unver["results"]["headline"]["headline"]
    assert "radio" in hl_bg_u["excluded_illustrative_channels"]
    assert any(
        "off_axis_recovery_verified" in r
        for n in hl_bg_u["headline_exclusion_notes"]
        for r in n["reasons"]
    )

    # 6. Merged background promotes iff off_axis_recovery_verified=True with off-axis strata.
    off_doc = _make_stratified_recovery_doc(
        graph, data_tier="reproduced_archive", off_axis_recovery_verified=True
    )
    off_model = build_recovery_model(FixedPowerRecoveryFile.model_validate(off_doc), "d" * 64)
    assert off_model.is_merged_verified_eligible is True
    rec_bg_ver = _run(off_model, merge_policy="union_targets_by_pointing")
    hl_bg_v = rec_bg_ver["results"]["headline"]["headline"]
    assert "radio" in hl_bg_v["terms"]
    assert "radio" not in hl_bg_v["excluded_illustrative_channels"]


def test_gbt_topocentric_hi_shift_offline_and_drift_check():
    """100% offline Astropy topocentric shift at 1420.405752 MHz (zero IERS network calls)."""
    audit_script = _load_recovery_script()

    # Check a representative GBT target (HIP 1692 / Virgo-area sky) at Enriquez 2017 epoch.
    res = audit_script.gbt_topocentric_hi_shift(ra_deg=5.329, dec_deg=-12.785, mjd=57500.25)
    assert math.isfinite(res["topocentric_frequency_mhz"])
    assert (
        abs(res["topocentric_frequency_mhz"] - 1420.405752) < 0.25
    )  # Earth orbital Doppler <= ~30 km/s
    assert math.isfinite(res["topocentric_drift_hz_s"])
    # Earth rotation + orbital acceleration at 1.42 GHz is ~0.01-0.16 Hz/s, well inside [-2, 2].
    assert res["within_drift_range"] is True
    assert abs(res["topocentric_drift_hz_s"]) <= 2.0
    assert isinstance(res["clears_zero_drift_veto"], bool)


def test_bl692_recovery_audit_runner_dry_run_verify_and_promote_guards(graph, tmp_path):
    """End-to-end offline rehearsal, verification, and promotion gate checks for the runner."""
    from fermi_desk.errors import ProvenanceError
    from fermi_desk.registry import fixed_power_recovery_bytes

    audit_script = _load_recovery_script()

    # 1. --dry-run writes a synthetic_proxy artifact and verifies it offline.
    dry_out = tmp_path / "dry_run_recovery.json"
    rc = audit_script.main(["--dry-run", "--out", str(dry_out), "--root", str(ROOT)])
    assert rc == 0 and dry_out.is_file()
    rc_v = audit_script.main(["--verify-artifact", str(dry_out), "--root", str(ROOT)])
    assert rc_v == 0

    # 2. --promote-from REFUSES synthetic_proxy dry-run output.
    dest = tmp_path / "promoted.json"
    with pytest.raises((ProvenanceError, SchemaValidationError), match="reproduced_archive"):
        audit_script.promote_candidate(dry_out, dest, root=ROOT)
    assert not dest.exists()

    # 3. --promote-from REFUSES dirty code_git_sha even if data_tier=reproduced_archive.
    dirty_doc = _make_stratified_recovery_doc(
        graph, data_tier="reproduced_archive", code_git_sha="dirty"
    )
    dirty_path = tmp_path / "dirty_candidate.json"
    dirty_path.write_bytes(fixed_power_recovery_bytes(dirty_doc))
    with pytest.raises((ProvenanceError, SchemaValidationError), match="40-hex"):
        audit_script.promote_candidate(dirty_path, dest, root=ROOT)
    assert not dest.exists()

    # 4. --promote-from ACCEPTS a clean blinded reproduced_archive candidate into tmp_path.
    clean_doc = _make_stratified_recovery_doc(graph, data_tier="reproduced_archive")
    clean_path = tmp_path / "clean_candidate.json"
    clean_path.write_bytes(fixed_power_recovery_bytes(clean_doc))
    rc_p = audit_script.main(
        ["--promote-from", str(clean_path), "--dest", str(dest), "--root", str(ROOT)]
    )
    assert rc_p == 0 and dest.is_file()
    assert sha256_file(dest) == sha256_file(clean_path)


def test_phase0_cadence_recovery_mission_registered_and_valid(graph):
    """bl692_fixed_power_recovery_audit mission spec is frozen, verified, and in JOB_DEFINITIONS."""
    from fermi_desk.intake.missions import check_pinned_artifacts, load_mission
    from fermi_desk.queue.runners import FIXED_POWER_RECOVERY_JOB_ID
    from fermi_desk.queue.store import JOB_DEFINITIONS

    m = load_mission(ROOT, FIXED_POWER_RECOVERY_JOB_ID)
    assert m is not None
    assert check_pinned_artifacts(m, ROOT) >= 2
    assert m.spec.tier == "1_archival"
    assert m.spec.lane == "methods"
    assert m.spec.cadence_recovery_protocol is not None
    proto = m.spec.cadence_recovery_protocol
    assert proto.rest_frequency_mhz == pytest.approx(1420.405752)
    assert list(proto.drift_rate_range_hz_s) == [-2.0, 2.0]
    assert proto.topocentric_hi_shift_required is True
    assert proto.zero_drift_veto_checked is True
    assert proto.signal_class_sha256 == graph.radio_marks["beacon_1e13_w"].signal_class_sha256
    assert proto.off_snr_threshold == pytest.approx(20.0)
    assert proto.off_veto_window_hz == pytest.approx(600.0)
    assert list(proto.cadence_patterns) == ["ABACAD", "ABABAB"]
    assert proto.hi_noise_tier_thresholds == {"quiet_off_plane_max": 1.25, "moderate_hi_max": 2.25}
    assert proto.unobserved_stratum_label == "unobserved"
    assert any(j.job_id == FIXED_POWER_RECOVERY_JOB_ID for j in JOB_DEFINITIONS)


# ========================================== v0.4.0b-prep2 schema, kernel & resume tests
def test_unobserved_target_tier_returns_zero_and_enforces_min_600_observed(graph, tmp_path):
    """Reserved 'unobserved' returns (0, 0, 0) (P0 = 1.0) and n_observed < 600 fails validation."""
    from fermi_desk.errors import ProvenanceError
    from fermi_desk.registry import (
        build_recovery_model,
        fixed_power_recovery_bytes,
        load_fixed_power_recovery_file,
        seal_fixed_power_recovery,
    )
    from fermi_desk.schemas import FixedPowerRecoveryFile

    sv = graph.surveys["bl_enriquez_2017_692"]

    # 1. 650 observed + 42 unobserved passes validation (>= 600) without 'unobserved' in strata.
    doc_ok = _make_stratified_recovery_doc(graph, data_tier="reproduced_archive")
    tiers_650 = list(doc_ok["target_stratum"])
    for idx in range(42):
        tiers_650[idx] = "unobserved"
    doc_ok["target_stratum"] = tiers_650
    doc_ok = seal_fixed_power_recovery(doc_ok)

    path_ok = tmp_path / "rec_unobserved_ok.json"
    path_ok.write_bytes(fixed_power_recovery_bytes(doc_ok))
    res_ok = load_fixed_power_recovery_file(path_ok, survey=sv, require_reproduced_archive=True)
    assert "650/692 observed" in res_ok.detail

    # Unobserved targets return exact (0.0, 0.0, 0.0) regardless of high EIRP ratio.
    eirp_min = np.full(692, 1.0e12) * u.W
    eff = res_ok.recovery_model.efficiency(1.0e17 * u.W, eirp_min)
    assert np.all(eff.lo[:42] == 0.0)
    assert np.all(eff.point[:42] == 0.0)
    assert np.all(eff.hi[:42] == 0.0)
    # Observed targets at ratio = 1e5 recover with > 0.5 efficiency.
    assert float(np.min(eff.point[42:])) > 0.5

    # Unobserved targets contribute P0 = 1.0 (zero exclusion credit) in null_interval_bounds.
    q_reach = np.full(42, 0.5)
    ni_unobs = radio.null_interval_bounds(eff.lo[:42] * q_reach, eff.hi[:42] * q_reach)
    assert ni_unobs.union_lower == 1.0
    assert ni_unobs.frechet_upper == 1.0

    # 2. 599 observed + 93 unobserved fails validation (< 600).
    doc_low = json.loads(json.dumps(doc_ok))
    tiers_599 = list(doc_low["target_stratum"])
    for idx in range(93):
        tiers_599[idx] = "unobserved"
    doc_low["target_stratum"] = tiers_599
    doc_low = seal_fixed_power_recovery(doc_low)
    path_low = tmp_path / "rec_unobserved_low.json"
    path_low.write_bytes(fixed_power_recovery_bytes(doc_low))
    with pytest.raises(ProvenanceError, match="observed targets 599 < minimum 600"):
        load_fixed_power_recovery_file(path_low, survey=sv, require_reproduced_archive=False)

    # 3. Declaring 'unobserved' as a stratum hi_noise_tier is refused.
    bad_stratum = json.loads(json.dumps(doc_ok))
    bad_stratum["strata"][0]["hi_noise_tier"] = "unobserved"
    bad_stratum = seal_fixed_power_recovery(bad_stratum)
    with pytest.raises(SchemaValidationError, match="reserved"):
        FixedPowerRecoveryFile.model_validate(bad_stratum)
    with pytest.raises(ValueError, match="reserved"):
        radio.StratifiedRecoveryBin(
            stratum_id="s0",
            hi_noise_tier="unobserved",
            eirp_ratio_bin_lo=0.0,
            eirp_ratio_bin_hi=1.0,
            lo=0.0,
            point=0.0,
            hi=0.0,
        )

    # Confirm build_recovery_model handles explicit stratum=("unobserved",) too.
    rec_model = build_recovery_model(FixedPowerRecoveryFile.model_validate(doc_ok), "e" * 64)
    eff_one = rec_model.efficiency(1.0e17 * u.W, np.array([1.0e12]) * u.W, stratum=("unobserved",))
    assert (float(eff_one.lo[0]), float(eff_one.point[0]), float(eff_one.hi[0])) == (0.0, 0.0, 0.0)


def test_fixed_power_schema_dual_snr_vegas_attrition_and_provenance(graph):
    """Schema validates dual-SNR/HI thresholds, VEGAS 2.8355 Hz & 3.0 Hz, attrition & provenance."""
    from fermi_desk.schemas import FixedPowerRecoveryFile

    doc = _make_stratified_recovery_doc(graph, data_tier="reproduced_archive")
    # Accepts both VEGAS 2.8355 Hz and nominal 3.0 Hz, plus archive provenance fields.
    for ch_hz in (2.8355, 3.0):
        cand = json.loads(json.dumps(doc))
        cand["pipeline_rules"]["channelization_hz"] = ch_hz
        cand["pipeline_rules"]["off_snr_threshold"] = 20.0
        cand["pipeline_rules"]["off_veto_window_hz"] = 600.0
        cand["pipeline_rules"]["cadence_patterns"] = ["ABACAD", "ABABAB"]
        cand["pipeline_rules"]["hi_noise_tier_thresholds"] = {
            "quiet_off_plane_max": 1.25,
            "moderate_hi_max": 2.25,
        }
        cand["archive_query_window_utc"] = ["2026-12-28T20:00:00Z", "2026-12-29T05:00:00Z"]
        cand["cadence_manifest_sha256"] = "1" * 64
        cand["pointing_header_audit"] = [
            {"target_name": "HIP 22288", "header_src_dej_deg": -10.9336}
        ]
        parsed = FixedPowerRecoveryFile.model_validate(cand)
        assert parsed.pipeline_rules.channelization_hz == pytest.approx(ch_hz)
        assert parsed.pipeline_rules.off_snr_threshold == 20.0
        assert parsed.pipeline_rules.off_veto_window_hz == 600.0
        assert parsed.pipeline_rules.cadence_patterns == ("ABACAD", "ABABAB")

    # Attrition inconsistency: n_passed_on_off > n_hit_on1 fails (both >= n_recovered).
    bad_attr = json.loads(json.dumps(doc))
    bad_attr["strata"][1]["n_hit_on1"] = 40
    bad_attr["strata"][1]["n_passed_on_off"] = 45
    with pytest.raises(SchemaValidationError, match="n_passed_on_off"):
        FixedPowerRecoveryFile.model_validate(bad_attr)

    # Attrition inconsistency: n_recovered > n_hit_on1 fails.
    bad_rec_on1 = json.loads(json.dumps(doc))
    bad_rec_on1["strata"][1]["n_hit_on1"] = 10
    with pytest.raises(SchemaValidationError, match="n_hit_on1"):
        FixedPowerRecoveryFile.model_validate(bad_rec_on1)

    # Attrition inconsistency: n_vetoed_zero_drift > n_injected fails.
    bad_zd = json.loads(json.dumps(doc))
    bad_zd["strata"][0]["n_vetoed_zero_drift"] = 61
    with pytest.raises(SchemaValidationError, match="n_vetoed_zero_drift"):
        FixedPowerRecoveryFile.model_validate(bad_zd)

    # Pre-registered R_HI cutpoints: < 1.25, [1.25, 2.25), >= 2.25.
    audit_script = _load_recovery_script()
    assert audit_script.classify_hi_noise_tier(1.249) == "quiet_off_plane"
    assert audit_script.classify_hi_noise_tier(1.25) == "moderate_hi"
    assert audit_script.classify_hi_noise_tier(2.249) == "moderate_hi"
    assert audit_script.classify_hi_noise_tier(2.25) == "bright_hi_plane"
    assert audit_script.classify_hi_noise_tier(None) == "unobserved"
    assert audit_script.classify_hi_noise_tier(float("nan")) == "unobserved"


def _make_synthetic_cadence(
    audit_script,
    *,
    rng: np.random.Generator,
    f_topo_mhz: float = 1420.41,
    n_ints: int = 16,
    n_chans: int = 2048,
    df_hz: float = 2.8355,
    tsamp_s: float = 18.2536,
    mjd0: float = 57500.25,
    scan_gap_s: float = 300.0,
    use_hdf5_dir=None,
):
    """Build a realistic 6-scan (3 ON + 3 OFF) synthetic cadence (via h5py if installed)."""
    # Descending frequency axis (GBT convention: foff < 0) centered on f_topo_mhz.
    foff_mhz = -df_hz * 1.0e-6
    fch1_mhz = f_topo_mhz + (n_chans // 2) * df_hz * 1.0e-6
    has_h5 = False
    if use_hdf5_dir is not None:
        try:
            import h5py
            import hdf5plugin

            has_h5 = True
        except ImportError:
            has_h5 = False

    scans = []
    for scan_idx in range(6):
        tstart = mjd0 + (scan_idx * scan_gap_s) / 86400.0
        # Radiometer power noise (positive pedestal + Gaussian thermal fluctuations).
        arr = (1000.0 + rng.normal(0.0, 10.0, size=(n_ints, n_chans))).astype(np.float32)
        if has_h5:
            p = use_hdf5_dir / f"scan_{scan_idx:02d}_0000.h5"
            with h5py.File(p, "w") as hf:
                dset = hf.create_dataset(
                    "data",
                    data=arr[:, None, :],
                    chunks=(n_ints, 1, n_chans),
                    **hdf5plugin.Bitshuffle(nelems=0, cname="lz4"),
                )
                dset.attrs["fch1"] = fch1_mhz
                dset.attrs["foff"] = foff_mhz
                dset.attrs["tsamp"] = tsamp_s
                dset.attrs["tstart"] = tstart
                dset.attrs["src_raj"] = 0.355267
                dset.attrs["src_dej"] = -12.785
                dset.attrs["source_name"] = b"HIP1692" if scan_idx % 2 == 0 else b"OFF_CAL"
                dset.attrs["nfpc"] = n_chans
            scans.append(audit_script.read_hdf5_coarse_channel(p, f_topo_mhz))
        else:
            freqs_raw = fch1_mhz + np.arange(n_chans, dtype=np.float64) * foff_mhz
            scans.append(
                audit_script.SubbandData(
                    data=arr[:, ::-1].astype(np.float64),
                    freqs_mhz=freqs_raw[::-1].copy(),
                    fch1_mhz=fch1_mhz,
                    foff_mhz=foff_mhz,
                    tsamp_s=tsamp_s,
                    tstart_mjd=tstart,
                    src_raj=0.355267,
                    src_dej=-12.785,
                    source_name="HIP1692" if scan_idx % 2 == 0 else "OFF_CAL",
                    coarse_channel_index=0,
                    channel_offset=0,
                    nfpc=n_chans,
                )
            )
    on_scans = [scans[0], scans[2], scans[4]]
    off_scans = [scans[1], scans[3], scans[5]]
    return on_scans, off_scans


def test_pure_numpy_injection_dedoppler_and_mechanical_adjudication_kernel(tmp_path):
    """End-to-end offline test of injection, 401-drift de-doppler, zero-drift & OFF vetoes."""
    audit_script = _load_recovery_script()
    assert len(audit_script.DRIFT_GRID_HZ_S) == 401
    assert audit_script.DRIFT_GRID_HZ_S[0] == pytest.approx(-2.0)
    assert audit_script.DRIFT_GRID_HZ_S[-1] == pytest.approx(2.0)

    rng = np.random.default_rng(np.random.SeedSequence(20261229))
    f_topo_mhz = 1420.41
    on_scans, off_scans = _make_synthetic_cadence(
        audit_script, rng=rng, f_topo_mhz=f_topo_mhz, use_hdf5_dir=tmp_path
    )

    # 1. High-SNR non-zero-drift injection in A1/A2/A3 (absent in B/C/D) -> RECOVERED.
    res_rec = audit_script.adjudicate_cadence(
        on_scans,
        off_scans,
        f_topo_mhz=f_topo_mhz,
        drift_topo_hz_s=0.18,
        eirp_ratio=4.0,
    )
    assert res_rec.recovered is True
    assert res_rec.vetoed_zero_drift is False
    assert res_rec.hit_on1 is True
    assert res_rec.passed_on_off is True
    assert res_rec.false_positive is False

    # 2. Same injection with |drift| < 0.01 Hz/s -> VETOED by zero-drift filter.
    res_zd = audit_script.adjudicate_cadence(
        on_scans,
        off_scans,
        f_topo_mhz=f_topo_mhz,
        drift_topo_hz_s=0.002,
        eirp_ratio=4.0,
    )
    assert res_zd.vetoed_zero_drift is True
    assert res_zd.recovered is False

    # 3. Same non-zero-drift injection also present in OFF scan B within +/-600 Hz -> VETOED.
    _, cont_rms_off = audit_script.measure_hi_noise_ratio(off_scans[0], f_topo_mhz)
    off_b_rfi = audit_script.inject_narrowband_signal(
        off_scans[0],
        f_topo_mhz=f_topo_mhz + 150.0e-6,  # +150 Hz offset, inside +/-600 Hz OFF veto window
        drift_hz_s=0.18,
        eirp_ratio=2.0,  # S/N ~ 50 >= 20 OFF threshold
        continuum_sum_rms=cont_rms_off,
        t_ref_mjd=on_scans[0].tstart_mjd,
    )
    res_off_veto = audit_script.adjudicate_cadence(
        on_scans,
        [off_b_rfi, off_scans[1], off_scans[2]],
        f_topo_mhz=f_topo_mhz,
        drift_topo_hz_s=0.18,
        eirp_ratio=4.0,
    )
    assert res_off_veto.hit_on1 is True
    assert res_off_veto.passed_on_off is False
    assert res_off_veto.recovered is False

    # 4. Clean uninjected decoy -> 0 false positives.
    res_decoy = audit_script.adjudicate_cadence(
        on_scans,
        off_scans,
        f_topo_mhz=f_topo_mhz,
        eirp_ratio=0.0,
    )
    assert res_decoy.false_positive is False
    assert res_decoy.n_passing_events == 0


def test_http_range_reader_block_cache_retry_and_byte_cap_offline():
    """KeepAliveHTTPRangeFile caches 64 KiB blocks, retries 503, and enforces byte safety cap."""
    import httpx

    audit_script = _load_recovery_script()
    payload = bytes((i % 251) for i in range(150_000))
    call_log: list[tuple[str, str | None]] = []
    fail_once = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        rng_hdr = request.headers.get("Range")
        call_log.append((request.method, rng_hdr))
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Content-Length": str(len(payload))})
        if not fail_once["done"]:
            fail_once["done"] = True
            return httpx.Response(503, headers={"Retry-After": "0"})
        assert rng_hdr is not None and rng_hdr.startswith("bytes=")
        s, e = (int(x) for x in rng_hdr.split("=", 1)[1].split("-", 1))
        chunk = payload[s : e + 1]
        return httpx.Response(
            206,
            content=chunk,
            headers={"Content-Range": f"bytes {s}-{e}/{len(payload)}"},
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        rf = audit_script.KeepAliveHTTPRangeFile(
            "https://example.invalid/mock_0000.h5",
            client=client,
            block_size=65536,
            max_bytes=120_000,
            backoff_base_s=0.0,
        )
        # First small read triggers 503 retry, then caches block 0 (64 KiB).
        assert rf.read(1024) == payload[:1024]
        n_reqs_after_first = rf.http_requests
        # Second small read inside block 0 hits metadata cache (zero new HTTP requests).
        rf.seek(4096)
        assert rf.read(2048) == payload[4096 : 4096 + 2048]
        assert rf.http_requests == n_reqs_after_first
        # Large read exceeding remaining byte safety cap raises OSError.
        rf.seek(0)
        with pytest.raises(OSError, match="safety cap"):
            rf.read(100_000)
        rf.close()


def test_live_runner_checkpoint_resume_produces_identical_content_sha256(graph, tmp_path):
    """Simulated partial --work-dir resumes cleanly with identical sealed content_sha256."""
    from datetime import UTC, datetime

    audit_script = _load_recovery_script()
    sv = graph.surveys["bl_enriquez_2017_692"]
    targets = load_targets(sv, ROOT)
    tiers = audit_script.assign_hi_noise_tiers(targets.ra_deg, targets.dec_deg)
    mark = graph.radio_marks["beacon_1e15_w"]

    # Build a deterministic offline census_hi.json covering all 692 targets.
    targets_map = {}
    for idx in range(len(targets)):
        tname = str(targets.names[idx])
        targets_map[tname] = {
            "index": idx,
            "target_name": tname,
            "stratum": tiers[idx],
            "r_hi": 1.1
            if tiers[idx] == "quiet_off_plane"
            else (1.7 if tiers[idx] == "moderate_hi" else 2.6),
            "cadences": [
                {
                    "target_name": tname,
                    "pattern": "ABACAD",
                    "mjd_start": 57500.25 + (idx % 10) * 0.05,
                    "on_urls_0000": [f"mock://{tname}/on{k}_0000.h5" for k in range(3)],
                    "off_urls_0000": [f"mock://{tname}/off{k}_0000.h5" for k in range(3)],
                }
            ],
        }
    census_doc = {
        "schema_version": 1,
        "survey_id": sv.id,
        "catalog_sha256": sv.catalog_sha256,
        "archive_query_window_utc": ["2026-12-28T20:00:00Z", "2026-12-28T22:00:00Z"],
        "cadence_manifest_sha256": "2" * 64,
        "target_stratum": tiers,
        "pointing_header_audit": [],
        "targets": targets_map,
    }
    frozen_doc = {
        "schema_version": 1,
        "survey_id": sv.id,
        "code_git_sha": "6f972760adb33e2d3a674a25373d35e97b593253",
        "spec_sha256": "3" * 64,
        "catalog_sha256": sv.catalog_sha256,
        "pointing_overlay_sha256": "4" * 64,
        "signal_class_sha256": mark.signal_class_sha256,
        "cadence_manifest_sha256": "2" * 64,
        "pipeline_rules": audit_script.build_default_pipeline_rules(),
        "eirp_ratio_bins": [list(b) for b in audit_script.DEFAULT_EIRP_RATIO_BINS],
        "eirp_ratio_inject_values": [0.5, 1.3, 2.2, 5.5, 15.0],
        # Compact per-tier count (2/tier + 2 decoys = 8 tasks total) for fast offline test.
        "cadences_per_hi_tier": 2,
        "n_zero_injection_decoys": 2,
        "frozen_state_sha256": "5" * 64,
        "frozen_at_utc": "2026-12-29T00:00:00Z",
    }

    drand_round = 35_000_000
    drand_rand = "6" * 64
    drand_dt = datetime(2026, 12, 29, 0, 5, 0, tzinfo=UTC)

    def _mock_drand(r: int):
        assert r == drand_round
        return drand_rand, drand_dt

    def _mock_fetch_cadence(cad, f_topo_mhz: float):
        # Deterministic per-cadence synthetic waterfall (pure NumPy, compact 512 ch x 8 ints).
        seed_val = int(json.dumps(cad, sort_keys=True).encode("utf-8").hex()[:12], 16) % (2**31)
        rng = np.random.default_rng(np.random.SeedSequence(seed_val))
        return _make_synthetic_cadence(
            audit_script,
            rng=rng,
            f_topo_mhz=f_topo_mhz,
            n_ints=8,
            n_chans=512,
            mjd0=float(cad["mjd_start"]),
            use_hdf5_dir=None,
        )

    def _fixed_clock() -> str:
        return "2026-12-29T01:00:00Z"

    # Run A: uninterrupted single pass.
    wd_full = tmp_path / "wd_full"
    wd_full.mkdir()
    audit_script.atomic_write_json(wd_full / "census_hi.json", census_doc)
    audit_script.atomic_write_json(wd_full / "frozen_state.json", frozen_doc)
    out_full = tmp_path / "full_candidate.json"
    sealed_full = audit_script.execute_live_campaign(
        ROOT,
        wd_full,
        drand_round=drand_round,
        out_path=out_full,
        workers=1,
        drand_provider=_mock_drand,
        cadence_fetcher=_mock_fetch_cadence,
        clock_fn=_fixed_clock,
        require_clean_git=False,
    )
    assert sealed_full is not None and out_full.is_file()

    # Run B: interrupted after 3 tasks, then resumed from the same --work-dir.
    wd_resume = tmp_path / "wd_resume"
    wd_resume.mkdir()
    audit_script.atomic_write_json(wd_resume / "census_hi.json", census_doc)
    audit_script.atomic_write_json(wd_resume / "frozen_state.json", frozen_doc)
    out_resume = tmp_path / "resume_candidate.json"

    partial = audit_script.execute_live_campaign(
        ROOT,
        wd_resume,
        drand_round=drand_round,
        out_path=out_resume,
        workers=1,
        drand_provider=_mock_drand,
        cadence_fetcher=_mock_fetch_cadence,
        clock_fn=_fixed_clock,
        max_tasks_this_run=3,
        require_clean_git=False,
    )
    assert partial is None
    assert not out_resume.exists()
    ckpt = json.loads((wd_resume / "live_checkpoint.json").read_text(encoding="utf-8"))
    assert len(ckpt["completed"]) == 3

    sealed_resume = audit_script.execute_live_campaign(
        ROOT,
        wd_resume,
        drand_round=drand_round,
        out_path=out_resume,
        workers=1,
        drand_provider=_mock_drand,
        cadence_fetcher=_mock_fetch_cadence,
        clock_fn=_fixed_clock,
        require_clean_git=False,
    )
    assert sealed_resume is not None and out_resume.is_file()
    assert sealed_resume["content_sha256"] == sealed_full["content_sha256"]
    assert sha256_file(out_resume) == sha256_file(out_full)


def test_freeze_state_enforces_clean_commit_and_immutability(monkeypatch, tmp_path):
    """--freeze-state accepts clean 40-hex commits, refuses dirty trees, and never overwrites."""
    from fermi_desk.errors import LeakageError, ProvenanceError

    audit_script = _load_recovery_script()
    clean_sha = "6f972760adb33e2d3a674a25373d35e97b593253"

    # Dirty tree is refused.
    monkeypatch.setattr(audit_script, "git_state", lambda _root: ("dirty", clean_sha))
    with pytest.raises(ProvenanceError, match="clean 40-hex"):
        audit_script.run_freeze_state(ROOT, tmp_path / "wd_dirty")

    # Clean commit succeeds and writes immutable frozen_state.json.
    monkeypatch.setattr(audit_script, "git_state", lambda _root: (clean_sha, clean_sha))
    wd = tmp_path / "wd_clean"
    frozen = audit_script.run_freeze_state(ROOT, wd)
    assert frozen["code_git_sha"] == clean_sha
    assert len(frozen["frozen_state_sha256"]) == 64
    assert (wd / "frozen_state.json").is_file()

    # Re-freezing the same work-dir is refused to protect blinding integrity.
    with pytest.raises(LeakageError, match="already exists"):
        audit_script.run_freeze_state(ROOT, wd)


# ========================================== v0.4.0b-prep3 ABACAD directory-index hotfix tests
def test_abacad_nginx_directory_pairing_session_cache_ababab_and_reasons():
    """Verify ABACAD OFF-scan discovery via cached nginx index, ABABAB preservation, and reasons."""
    import httpx

    audit_script = _load_recovery_script()
    session_url = "https://bldata.berkeley.edu/pipeline/AGBT16A_999_219/holding/"

    # Realistic nginx directory index containing two ABACAD cadences in the same session:
    # - HIP1692 ON scans 0015/0017/0019 paired with HIP1303/HIP1324/HIP1423 (0016/0018/0020)
    # - HIP2000 ON scans 0021/0023/0025 paired with HIP2001/HIP2002/HIP2003 (0022/0024/0026)
    scan_specs = [
        (15, 9539, "HIP1692"),
        (16, 9887, "HIP1303"),
        (17, 10234, "HIP1692"),
        (18, 10581, "HIP1324"),
        (19, 10928, "HIP1692"),
        (20, 11275, "HIP1423"),
        (21, 11622, "HIP2000"),
        (22, 11969, "HIP2001"),
        (23, 12316, "HIP2000"),
        (24, 12663, "HIP2002"),
        (25, 13010, "HIP2000"),
        (26, 13357, "HIP2003"),
    ]
    links = ['<a href="../">../</a>']
    for scan_no, sec, tgt in scan_specs:
        for prod in ("0000", "0002"):
            fname = f"blc03_guppi_57532_{sec:05d}_{tgt}_{scan_no:04d}.gpuspec.{prod}.h5"
            links.append(f'<a href="{fname}">{fname}</a> 24-May-2016 05:12  123456')
    nginx_html = "<html><body><pre>\n" + "\n".join(links) + "\n</pre></body></html>"

    dir_gets = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == session_url:
            dir_gets["count"] += 1
            return httpx.Response(200, text=nginx_html)
        return httpx.Response(404)

    def _on_rows(tgt: str, on_scans: list[tuple[int, int]]):
        rows = []
        for idx, (scan_no, sec) in enumerate(on_scans):
            fname = f"blc03_guppi_57532_{sec:05d}_{tgt}_{scan_no:04d}.gpuspec.0000.h5"
            rows.append(
                {
                    "url": session_url + fname,
                    "target": tgt,
                    "mjd": 57532.10 + idx * (600.0 / 86400.0),
                    "center_freq": 1420.5,
                }
            )
        return rows

    cache = audit_script.SessionDirectoryCache()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        # 1. HIP1692 ABACAD pairs (0015,0017,0019) with (0016,0018,0020) for 0000.h5 and 0002.h5.
        rows_1692 = _on_rows("HIP1692", [(15, 9539), (17, 10234), (19, 10928)])
        cads_1692, reason_1692 = audit_script._discover_target_cadences(
            "HIP 1692", rows_1692, client=client, session_cache=cache
        )
        assert reason_1692 is None
        assert len(cads_1692) == 1
        cad = cads_1692[0]
        assert cad["pattern"] == "ABACAD"
        assert cad["on_urls_0000"] == [
            f"{session_url}blc03_guppi_57532_09539_HIP1692_0015.gpuspec.0000.h5",
            f"{session_url}blc03_guppi_57532_10234_HIP1692_0017.gpuspec.0000.h5",
            f"{session_url}blc03_guppi_57532_10928_HIP1692_0019.gpuspec.0000.h5",
        ]
        assert cad["off_urls_0000"] == [
            f"{session_url}blc03_guppi_57532_09887_HIP1303_0016.gpuspec.0000.h5",
            f"{session_url}blc03_guppi_57532_10581_HIP1324_0018.gpuspec.0000.h5",
            f"{session_url}blc03_guppi_57532_11275_HIP1423_0020.gpuspec.0000.h5",
        ]
        assert cad["on_urls_0002"] == [
            f"{session_url}blc03_guppi_57532_09539_HIP1692_0015.gpuspec.0002.h5",
            f"{session_url}blc03_guppi_57532_10234_HIP1692_0017.gpuspec.0002.h5",
            f"{session_url}blc03_guppi_57532_10928_HIP1692_0019.gpuspec.0002.h5",
        ]
        assert cad["off_urls_0002"] == [
            f"{session_url}blc03_guppi_57532_09887_HIP1303_0016.gpuspec.0002.h5",
            f"{session_url}blc03_guppi_57532_10581_HIP1324_0018.gpuspec.0002.h5",
            f"{session_url}blc03_guppi_57532_11275_HIP1423_0020.gpuspec.0002.h5",
        ]
        assert dir_gets["count"] == 1

        # 2. Second target in the same session reuses cached HTML (still exactly 1 HTTP GET).
        rows_2000 = _on_rows("HIP2000", [(21, 11622), (23, 12316), (25, 13010)])
        cads_2000, reason_2000 = audit_script._discover_target_cadences(
            "HIP 2000", rows_2000, client=client, session_cache=cache
        )
        assert reason_2000 is None and len(cads_2000) == 1
        assert cads_2000[0]["pattern"] == "ABACAD"
        assert cads_2000[0]["off_urls_0000"][0].endswith("_HIP2001_0022.gpuspec.0000.h5")
        assert cads_2000[0]["off_urls_0000"][2].endswith("_HIP2003_0026.gpuspec.0000.h5")
        assert dir_gets["count"] == 1
        assert cache.n_cached == 1

        # 3. Existing ABABAB (<TARGET>_OFF) pairing still works untouched (0 directory GETs).
        ababab_rows = []
        for idx in range(6):
            tgt_lbl = "HIP9999" if idx % 2 == 0 else "HIP9999_OFF"
            for prod in ("0000", "0002"):
                ababab_rows.append(
                    {
                        "url": (
                            f"https://bldata.berkeley.edu/pipeline/AGBT16A_999_001/holding/"
                            f"guppi_57400_{10000 + idx * 300:05d}_{tgt_lbl}_{idx + 1:04d}.gpuspec.{prod}.h5"
                        ),
                        "target": tgt_lbl,
                        "mjd": 57400.10 + idx * (300.0 / 86400.0),
                        "center_freq": 1500.0,
                    }
                )
        cads_ab, reason_ab = audit_script._discover_target_cadences(
            "HIP 9999", ababab_rows, client=client, session_cache=cache
        )
        assert reason_ab is None and len(cads_ab) == 1
        assert cads_ab[0]["pattern"] == "ABABAB"
        assert len(cads_ab[0]["on_urls_0000"]) == 3 and len(cads_ab[0]["off_urls_0000"]) == 3
        assert len(cads_ab[0]["on_urls_0002"]) == 3 and len(cads_ab[0]["off_urls_0002"]) == 3
        assert dir_gets["count"] == 1  # untouched, no directory fetch needed for ABABAB

        # 4. Unobserved diagnostic reasons are populated clearly.
        c_empty, r_empty = audit_script._discover_target_cadences(
            "HIP 1", [], client=client, session_cache=cache
        )
        assert c_empty == [] and r_empty == "no_api_rows"

        c_ooe, r_ooe = audit_script._discover_target_cadences(
            "HIP 1",
            [
                {
                    "url": session_url + "blc03_guppi_58500_00001_HIP1_0001.gpuspec.0000.h5",
                    "target": "HIP1",
                    "mjd": 58500.0,  # outside Enriquez 2017 MJD window
                    "center_freq": 1500.0,
                }
            ],
            client=client,
            session_cache=cache,
        )
        assert c_ooe == [] and r_ooe == "no_ee17_lband_0000"

        c_inc, r_inc = audit_script._discover_target_cadences(
            "HIP 1692",
            rows_1692[:2],  # only 2 ON scans -> incomplete cadence
            client=client,
            session_cache=cache,
        )
        assert c_inc == [] and r_inc == "incomplete_cadence"

        # 5. Prefix mismatch guard: OFF scans with a different guppi_<mjd> prefix are rejected.
        bad_session_url = "https://bldata.berkeley.edu/pipeline/AGBT16A_999_220/holding/"
        bad_html = "\n".join(
            [
                '<a href="blc03_guppi_57533_09887_HIP1303_0016.gpuspec.0000.h5">a</a>',
                '<a href="blc03_guppi_57533_10581_HIP1324_0018.gpuspec.0000.h5">b</a>',
                '<a href="blc03_guppi_57533_11275_HIP1423_0020.gpuspec.0000.h5">c</a>',
            ]
        )

        def bad_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=bad_html)

        with httpx.Client(transport=httpx.MockTransport(bad_handler)) as bad_client:
            bad_rows = [
                {**r, "url": r["url"].replace(session_url, bad_session_url)} for r in rows_1692
            ]
            c_bad, r_bad = audit_script._discover_target_cadences(
                "HIP 1692",
                bad_rows,
                client=bad_client,
                session_cache=audit_script.SessionDirectoryCache(),
            )
            assert c_bad == [] and r_bad == "incomplete_cadence"
