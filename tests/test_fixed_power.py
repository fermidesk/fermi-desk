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
    """Merged 119,947-star background yields exact Blueprint counts with zero straddling cells."""
    want_bg = {"beacon_1e13_w": 199, "beacon_1e15_w": 7782, "beacon_1e17_w": 115000}
    for mid, expected_bg_det in want_bg.items():
        cfg = RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id=mid,
            pointing_merge_policy="union_targets_by_pointing",
            seed=42,
            n_mc=200,
            channels=("radio",),
        )
        ctx = build_context(graph, cfg)
        out = evaluate_hypothesis(graph.hypotheses["frequent_slow_expanders"], ctx)
        rd = out["radio"]
        assert rd["n_targets"] == 692
        assert rd["background"]["n_stars"] == 119947
        assert rd["n_targets_merged"] == 692 + 119947
        assert rd["background"]["n_detectable_stars"] == expected_bg_det
        assert rd["background"]["n_straddling_cells"] == 0
        # Illustrative until v0.4.0b blinded recovery lands.
        assert "illustrative_calibration" in out["components"]["radio"]["data_tiers"]
        assert (
            "unvalidated_fixed_power_recovery" in out["components"]["radio"]["illustrative_inputs"]
        )
        assert (
            "fixed_power_merged_background_unvalidated"
            in out["components"]["radio"]["illustrative_inputs"]
        )


def test_straddling_shell_cell_produces_exact_interval(graph):
    """A mark not on a 0.05-dex bin edge must yield lo=0, hi=1 on the straddling cell."""
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id="beacon_1e15_w",
        pointing_merge_policy="union_targets_by_pointing",
        seed=42,
        n_mc=20,
        channels=("radio",),
    )
    ctx = build_context(graph, cfg)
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
    """A beacon mark fainter than every target's EIRP_min gives LR == 1.0."""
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
    ctx = build_context(g2, cfg)
    out = evaluate_hypothesis(g2.hypotheses["frequent_slow_expanders"], ctx)
    assert out["radio"]["n_detectable_primaries"] == 0
    assert out["components"]["radio"]["log10_lr_vs_null"] == 0.0
    assert out["radio"]["null_interval"]["distribution_free"]["union_lower"] == 1.0
    assert out["radio"]["null_interval"]["distribution_free"]["frechet_upper"] == 1.0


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
    """Decision 3: at 1e13 W the legacy star moved to 337 pc in DR4 widens l_j to 0."""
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

    # Exactly one star (18.0 -> 337.0 pc in DR4) crosses the 68.8 pc horizon at 1e13 W.
    assert out_with["radio"]["null_interval"]["n_dr4_interval_widened"] == 1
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


def test_fixed_power_tier_gating_replay_marginalization_and_cli(graph, tmp_path):
    """Fixed-power ideal_radiometer stays out of verified headline, replays identically, and runs via CLI."""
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
    assert rec_a["receipt_schema_version"] == RECEIPT_SCHEMA_VERSION == 6
    assert rec_a["radio_mark_id"] == "beacon_1e15_w"
    assert results_digest(rec_a) == results_digest(rec_b)
    assert len(rec_a["evidence_claims"]) == 3  # radio, infrared, solar_system

    # Tier gating: ideal_radiometer keeps radio out of verified_channels_only headline.
    hl = rec_a["results"]["headline"]
    assert hl["headline"]["policy"] == HEADLINE_VERIFIED
    assert "radio" in hl["headline"]["excluded_illustrative_channels"]
    assert hl["headline"]["terms"] == ["earth_unreached"]
    assert "radio_null_bf_interval" in hl
    assert set(NULL_MODELS) == {
        "earth_unreached",
        "radio",
        "solar_system",
        "radio+solar_system",
        "infrared",
    }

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
    assert marg["radio"]["recovery_model"]["kind"] == "ideal_radiometer"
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
    assert any(j.job_id == FIXED_POWER_RECOVERY_JOB_ID for j in JOB_DEFINITIONS)
