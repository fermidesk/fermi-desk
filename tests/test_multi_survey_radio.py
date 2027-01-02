"""Offline unit tests for v0.5.0a Multi-Survey Radio Core, Per-Beam Sensitivity Ledger,
Cross-Survey Star Union, Extragalactic Quarantine, COSMIC Unlock Contract, Receipt Schema v7,
and Parkes UWL Fetcher Prep.

All fixtures here are SYNTHETIC (in-memory or ``tmp_path`` only); locked files under ``data/``
and ``ledger/`` are never modified, and the global non-loopback socket guard in ``conftest.py``
enforces 100% offline execution.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from pathlib import Path

import astropy.units as u
import numpy as np
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from conftest import ROOT
from fermi_desk.cli import app
from fermi_desk.errors import (
    ProvenanceError,
    SchemaValidationError,
    UnitValidationError,
)
from fermi_desk.inference.engine import (
    HEADLINE_VERIFIED,
    HEADLINE_WITH_ILLUSTRATIVE,
    MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT,
    RECEIPT_SCHEMA_VERSION,
    RunConfig,
    build_context,
    compare_pair,
    evaluate_hypothesis,
    run_comparison,
)
from fermi_desk.models import radio
from fermi_desk.registry import (
    FactorGraph,
    beam_ledger_from_file,
    check_commensal_ingest_unlock,
    load_cosmic_table3_claim,
    load_sensitivity_ledger,
    load_sensitivity_ledger_file,
    load_targets,
    seal_sensitivity_ledger,
    sensitivity_ledger_bytes,
)
from fermi_desk.schemas import (
    RECEIPT_SCHEMA_VERSION as SCHEMA_RECEIPT_VERSION,
)
from fermi_desk.schemas import (
    SENSITIVITY_LEDGER_MAX_BYTES,
    BeamSensitivityRow,
    RadioSensitivity,
    SensitivityLedgerFile,
    Survey,
    TargetBeamLink,
)

PAIR = ("frequent_slow_expanders", "rare_fast_expanders")


def _load_parkes_script():
    import sys

    path = ROOT / "scripts" / "fetch_parkes_uwl_barrett_2025.py"
    spec = importlib.util.spec_from_file_location("fetch_parkes_uwl_barrett_2025", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _beam_row(
    beam_id: str,
    *,
    pointing_id: str = "P1",
    session_id: str | None = "S1",
    ra_deg: float = 120.0,
    dec_deg: float = -30.0,
    beam_model: str = "gaussian_fwhm",
    beam_fwhm_arcmin: float | None = 14.4,
    freq_min_mhz: float = 704.0,
    freq_max_mhz: float = 4032.0,
    channel_bandwidth_hz: float = 2.79,
    integration_time_s: float = 300.0,
    snr_threshold: float = 10.0,
    n_pol: int = 2,
    sefd_jy: float | None = 35.0,
    minimum_flux_limit_jy: float | None = None,
    epoch_utc: str = "2024-06-10T04:15:00+00:00",
    domain_quarantine: str = "galactic_stellar",
    drift_rate_range_hz_s: list[float] | None = None,
) -> dict:
    row: dict = {
        "beam_id": beam_id,
        "pointing_id": pointing_id,
        "session_id": session_id,
        "ra_deg": ra_deg,
        "dec_deg": dec_deg,
        "beam_model": beam_model,
        "beam_fwhm_arcmin": beam_fwhm_arcmin,
        "freq_min_mhz": freq_min_mhz,
        "freq_max_mhz": freq_max_mhz,
        "channel_bandwidth_hz": channel_bandwidth_hz,
        "integration_time_s": integration_time_s,
        "snr_threshold": snr_threshold,
        "n_pol": n_pol,
        "sefd_jy": sefd_jy,
        "minimum_flux_limit_jy": minimum_flux_limit_jy,
        "epoch_utc": epoch_utc,
        "domain_quarantine": domain_quarantine,
    }
    if drift_rate_range_hz_s is not None:
        row["drift_rate_range_hz_s"] = drift_rate_range_hz_s
    return row


def _write_synthetic_ledger_survey(
    tmp_path: Path,
    *,
    survey_id: str = "synthetic_parkes_uwl",
    pointing_group_id: str = "synthetic_parkes_uwl_pg",
    data_tier: str = "published_catalog",
    rows: list[dict],
    links: list[dict],
    freq_ghz: tuple[float, float] = (0.704, 4.032),
    opt_in_only: bool = True,
    commensal_gate_claim_id: str | None = None,
) -> tuple[Survey, Path]:
    doc = seal_sensitivity_ledger(
        {
            "schema_version": 1,
            "survey_id": survey_id,
            "data_tier": data_tier,
            "source_citation": "SYNTHETIC offline test fixture (no archive queried)",
            "domain_quarantine_max_pc": 30000.0,
            "rows": rows,
            "target_beam_links": links,
        }
    )
    rel = Path("ledgers") / f"{survey_id}.json"
    full = tmp_path / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    blob = sensitivity_ledger_bytes(doc)
    full.write_bytes(blob)
    sha = hashlib.sha256(blob).hexdigest()

    sv = Survey(
        id=survey_id,
        name=f"SYNTHETIC {survey_id}",
        channel="radio",
        pointing_group_id=pointing_group_id,
        data_tier=data_tier,
        n_targets=len(links),
        observed_detections=0,
        frequency_ghz=freq_ghz,
        sensitivity_ledger_path=rel.as_posix(),
        sensitivity_ledger_sha256=sha,
        opt_in_only=opt_in_only,
        commensal_gate_claim_id=commensal_gate_claim_id,
        radio_sensitivity=RadioSensitivity(
            data_tier=data_tier,
            sefd_jy=35.0,
            snr_threshold=10.0,
            channel_bandwidth_hz=2.79,
            integration_time_s=300.0,
            n_pol=2,
            beam_fwhm_arcmin=14.4,
            drift_rate_range_hz_s=(-4.0, 4.0),
            citation="SYNTHETIC test fixture",
        ),
        citations=["SYNTHETIC offline unit test fixture"],
    )
    return sv, full


# =============================================== 1. Sensitivity ledger schemas & wrapper parity
def test_receipt_schema_version_is_7():
    assert RECEIPT_SCHEMA_VERSION == SCHEMA_RECEIPT_VERSION == 7


def test_beam_sensitivity_row_schema_n_pol_sqrt2_and_units():
    b1 = BeamSensitivityRow.model_validate(_beam_row("B_pol1", n_pol=1, sefd_jy=35.0))
    b2 = BeamSensitivityRow.model_validate(_beam_row("B_pol2", n_pol=2, sefd_jy=35.0))

    # Polarization scaling: F_min(n_pol=1) / F_min(n_pol=2) == sqrt(2) exactly.
    ratio_f = float(
        (b1.min_detectable_flux / b2.min_detectable_flux).to_value(u.dimensionless_unscaled)
    )
    assert ratio_f == pytest.approx(math.sqrt(2.0), rel=1e-12)

    # Matching EIRP ratio at any positive distance (e.g. TIC 370133522: 1.34e12 / 9.46e11 = 1.4165).
    d = 50.0 * u.pc
    e1 = radio.min_detectable_eirp(d, b1.min_detectable_flux)
    e2 = radio.min_detectable_eirp(d, b2.min_detectable_flux)
    assert float((e1 / e2).to_value(u.dimensionless_unscaled)) == pytest.approx(
        math.sqrt(2.0), rel=1e-12
    )
    assert math.isclose(1.34e12 / 9.46e11, math.sqrt(2.0), rel_tol=0.01)

    # Radiometer consistency cross-check when both sefd_jy and minimum_flux_limit_jy are set.
    s_min_expected = float(
        (
            b2.snr_threshold
            * (b2.sefd_jy * u.Jy)
            * math.sqrt(b2.channel_bandwidth_hz / (b2.n_pol * b2.integration_time_s))
        ).to_value(u.Jy)
    )
    ok_both = BeamSensitivityRow.model_validate(
        _beam_row("B_ok", n_pol=2, sefd_jy=35.0, minimum_flux_limit_jy=s_min_expected)
    )
    assert ok_both.minimum_flux_limit_jy == pytest.approx(s_min_expected)

    with pytest.raises(SchemaValidationError, match="disagrees with radiometer"):
        BeamSensitivityRow.model_validate(
            _beam_row("B_bad", n_pol=2, sefd_jy=35.0, minimum_flux_limit_jy=s_min_expected * 2.0)
        )

    # Reject missing sensitivity, missing gaussian FWHM, bad units, bad RA, extra fields.
    with pytest.raises(SchemaValidationError, match="at least one of sefd_jy"):
        BeamSensitivityRow.model_validate(
            _beam_row("B_none", sefd_jy=None, minimum_flux_limit_jy=None)
        )
    with pytest.raises(SchemaValidationError, match="beam_fwhm_arcmin"):
        BeamSensitivityRow.model_validate(
            _beam_row("B_nofwhm", beam_model="gaussian_fwhm", beam_fwhm_arcmin=None)
        )
    with pytest.raises(UnitValidationError):
        BeamSensitivityRow.model_validate({**_beam_row("B_u"), "flux_unit": "not_a_unit"})
    with pytest.raises(SchemaValidationError, match="ra_deg"):
        BeamSensitivityRow.model_validate(_beam_row("B_ra", ra_deg=361.0))
    with pytest.raises(ValidationError):
        BeamSensitivityRow.model_validate({**_beam_row("B_extra"), "unexpected": 1})


def test_sensitivity_ledger_string_gaia_ids_sha256_and_size_cap(tmp_path):
    # Integer Gaia ID must be rejected (v0.2.1-R4).
    with pytest.raises(ValidationError):
        TargetBeamLink.model_validate(
            {
                "target_name": "STAR_INT",
                "beam_id": "B1",
                "gaia_dr3_source_id": 3073619025268414208,  # int, forbidden
                "distance_pc": 25.0,
            }
        )

    sv, ledger_path = _write_synthetic_ledger_survey(
        tmp_path,
        rows=[_beam_row("B1")],
        links=[
            {
                "target_name": "SYNTHETIC_STAR_1",
                "beam_id": "B1",
                "gaia_dr3_source_id": "3073619025268414208",
                "distance_pc": 25.0,
                "domain_status": "galactic_stellar",
            }
        ],
    )
    loaded = load_sensitivity_ledger(sv, tmp_path)
    assert loaded is not None and loaded.n_bytes < SENSITIVITY_LEDGER_MAX_BYTES
    assert len(loaded.beam_ledger.observations) == 1

    # Tampering with file bytes trips SHA-256 verification.
    ledger_path.write_bytes(ledger_path.read_bytes() + b" ")
    with pytest.raises(ProvenanceError, match="checksum mismatch"):
        load_sensitivity_ledger(sv, tmp_path)

    # Size cap (< 5 MB) fails closed.
    with pytest.raises(ProvenanceError, match="strictly <"):
        load_sensitivity_ledger_file(
            ledger_path, pointing_group_id=sv.pointing_group_id, max_bytes=10
        )


def test_single_beam_wrapper_parity_with_bl_692(graph, bl_targets):
    sv = graph.surveys["bl_enriquez_2017_692"]
    rs = sv.radio_sensitivity
    assert rs is not None
    rad = radio.Radiometer(
        rs.sefd, rs.snr_threshold, rs.channel_bandwidth, rs.integration_time, rs.n_pol
    )
    expected_f_min = radio.min_detectable_flux(rad)
    expected_eirp = radio.min_detectable_eirp(bl_targets.distance, expected_f_min)

    ledger = radio.beam_ledger_from_survey(sv, bl_targets)
    assert len(ledger.beams) == len(bl_targets) == 692
    assert len(ledger.observations) == 692
    got_f_min = ledger.min_detectable_flux_array()
    got_eirp = ledger.min_detectable_eirp_array()
    assert np.all(got_f_min.to_value(u.W / u.m**2) == expected_f_min.to_value(u.W / u.m**2))
    assert np.all(got_eirp.to_value(u.W) == expected_eirp.to_value(u.W))
    # Wrapping preserves exact Gaia DR3 string IDs from bl_692_targets.csv.
    assert bl_targets.gaia_dr3_source_id is not None
    n_with_gaia = sum(o.gaia_dr3_source_id is not None for o in ledger.observations)
    assert n_with_gaia == 522


# =============================================== 2. Cross-survey star union & one latent beacon
def test_combine_star_efficiencies_and_intervals():
    assert radio.combine_star_efficiencies([]) == 0.0
    assert radio.combine_star_efficiencies([0.42]) == 0.42
    assert radio.combine_star_efficiencies([0.3, 1.0, 0.2]) == 1.0

    eps1, eps2 = 0.4, 0.6
    combined = radio.combine_star_efficiencies([eps1, eps2])
    expected = 1.0 - (1.0 - eps1) * (1.0 - eps2)
    assert combined == pytest.approx(expected, rel=1e-15)

    # Tiny efficiencies stay numerically accurate via log1p / expm1.
    tiny = 1e-12
    assert radio.combine_star_efficiencies([tiny, tiny]) == pytest.approx(2.0 * tiny, rel=1e-10)

    # Monotonic interval composition: lo <= pt <= hi preserved.
    lo, pt, hi = radio.combine_star_efficiency_intervals([0.2, 0.3], [0.4, 0.5], [0.6, 0.7])
    assert lo == pytest.approx(1.0 - 0.8 * 0.7, rel=1e-14)
    assert pt == pytest.approx(1.0 - 0.6 * 0.5, rel=1e-14)
    assert hi == pytest.approx(1.0 - 0.4 * 0.3, rel=1e-14)
    assert 0.0 <= lo <= pt <= hi <= 1.0


def test_cross_survey_union_one_latent_beacon_multi_epoch_and_shared_session(tmp_path, graph):
    # Survey A and Survey B have DISTINCT pointing_group_ids, share 1 overlapping Gaia DR3 star
    # ("1000000000000000001"), plus Survey B has:
    # - Multi-epoch single-pol + dual-pol observations of one star ("1000000000000000002", TIC pattern)
    # - Shared-session multi-planet labels ("TOI 836.01" & "TOI 836.02", "1000000000000000003")
    shared_gid = "1000000000000000001"
    multi_epoch_gid = "1000000000000000002"
    shared_session_gid = "1000000000000000003"

    sv_a, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_survey_a",
        pointing_group_id="synth_pg_a",
        data_tier="published_catalog",
        rows=[_beam_row("A_B1", pointing_id="A_P1", session_id="A_S1", ra_deg=10.0, dec_deg=5.0)],
        links=[
            {
                "target_name": "STAR_SHARED",
                "beam_id": "A_B1",
                "gaia_dr3_source_id": shared_gid,
                "ra_deg": 10.0,
                "dec_deg": 5.0,
                "distance_pc": 20.0,
            }
        ],
    )
    sv_b, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_survey_b",
        pointing_group_id="synth_pg_b",
        data_tier="published_catalog",
        rows=[
            _beam_row("B_SHARED", pointing_id="B_P1", session_id="B_S1", ra_deg=10.0, dec_deg=5.0),
            _beam_row(
                "B_TIC_POL1",
                pointing_id="B_P2",
                session_id="B_S2_E1",
                ra_deg=112.45,
                dec_deg=-41.20,
                n_pol=1,
            ),
            _beam_row(
                "B_TIC_POL2",
                pointing_id="B_P2",
                session_id="B_S2_E2",
                ra_deg=112.45,
                dec_deg=-41.20,
                n_pol=2,
            ),
            _beam_row(
                "B_TOI836",
                pointing_id="B_P3",
                session_id="B_S3_SHARED",
                ra_deg=225.08,
                dec_deg=-24.45,
                n_pol=2,
            ),
        ],
        links=[
            {
                "target_name": "STAR_SHARED_B",
                "beam_id": "B_SHARED",
                "gaia_dr3_source_id": shared_gid,
                "ra_deg": 10.0,
                "dec_deg": 5.0,
                "distance_pc": 20.0,
            },
            {
                "target_name": "TIC_MULTI_EPOCH",
                "beam_id": "B_TIC_POL1",
                "gaia_dr3_source_id": multi_epoch_gid,
                "ra_deg": 112.45,
                "dec_deg": -41.20,
                "distance_pc": 30.0,
            },
            {
                "target_name": "TIC_MULTI_EPOCH",
                "beam_id": "B_TIC_POL2",
                "gaia_dr3_source_id": multi_epoch_gid,
                "ra_deg": 112.45,
                "dec_deg": -41.20,
                "distance_pc": 30.0,
            },
            {
                "target_name": "TOI 836.01",
                "beam_id": "B_TOI836",
                "gaia_dr3_source_id": shared_session_gid,
                "ra_deg": 225.08,
                "dec_deg": -24.45,
                "distance_pc": 27.5,
                "session_id": "B_S3_SHARED",
            },
            {
                "target_name": "TOI 836.02",
                "beam_id": "B_TOI836",
                "gaia_dr3_source_id": shared_session_gid,
                "ra_deg": 225.08,
                "dec_deg": -24.45,
                "distance_pc": 27.5,
                "session_id": "B_S3_SHARED",
            },
        ],
    )

    led_a = load_sensitivity_ledger(sv_a, tmp_path)
    led_b = load_sensitivity_ledger(sv_b, tmp_path)
    assert led_a is not None and led_b is not None

    union = radio.deduplicate_multi_survey_targets([led_a.beam_ledger, led_b.beam_ledger])
    prov = union.provenance
    # 1 + 5 = 6 raw observations -> 3 unique physical stars:
    # - STAR_SHARED: 1 cross-survey overlap (2 distinct-survey observations)
    # - TIC_MULTI_EPOCH: 1 multi-epoch collapse (2 distinct-epoch observations on 1 star)
    # - TOI 836.01/.02: 1 shared-session collapse (1 physical host star, 1 effective observation)
    assert prov.n_raw_observations_total == 6
    assert prov.n_unique_physical_stars == 3
    assert prov.n_cross_survey_overlaps == 1
    assert prov.n_multi_epoch_collapses == 1
    assert prov.n_shared_session_collapses == 1

    by_g3 = {s.gaia_dr3_source_id: s for s in union.stars}
    assert len(by_g3[shared_gid].observations) == 2
    assert len(by_g3[multi_epoch_gid].observations) == 2
    assert len(by_g3[shared_session_gid].observations) == 1  # NOT 2!

    # Now verify exact one-latent-beacon efficiency combination inside the engine:
    # Give Survey A eps_1 = 0.4 and Survey B eps_2 = 0.5 on STAR_SHARED (single-star graph).
    sv_b_only_shared, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_survey_b_shared",
        pointing_group_id="synth_pg_b_shared",
        data_tier="published_catalog",
        rows=[
            _beam_row("B_SHARED", pointing_id="B_P1", session_id="B_S1", ra_deg=10.0, dec_deg=5.0)
        ],
        links=[
            {
                "target_name": "STAR_SHARED_B",
                "beam_id": "B_SHARED",
                "gaia_dr3_source_id": shared_gid,
                "ra_deg": 10.0,
                "dec_deg": 5.0,
                "distance_pc": 20.0,
            }
        ],
    )
    mark = graph.radio_marks["beacon_1e15_w"]
    eps1, eps2 = 0.4, 0.5
    rec_a = radio.stratified_injection_recovery(
        data_tier="reproduced_archive",
        source_sha256="a" * 64,
        signal_class_sha256=mark.signal_class_sha256,
        frozen_before_injections=True,
        strata=[
            radio.StratifiedRecoveryBin("s_a", "all", 0.0, 1e12, 0.3, eps1, 0.5),
        ],
        target_stratum=["all"],
    )
    rec_b = radio.stratified_injection_recovery(
        data_tier="reproduced_archive",
        source_sha256="b" * 64,
        signal_class_sha256=mark.signal_class_sha256,
        frozen_before_injections=True,
        strata=[
            radio.StratifiedRecoveryBin("s_b", "all", 0.0, 1e12, 0.4, eps2, 0.6),
        ],
        target_stratum=["all"],
    )
    g_custom = FactorGraph(
        root=tmp_path,
        registry=graph.registry,
        hypotheses=graph.hypotheses,
        surveys={
            **{k: v for k, v in graph.surveys.items() if v.channel != "radio"},
            sv_a.id: sv_a,
            sv_b_only_shared.id: sv_b_only_shared,
        },
        radio_marks=graph.radio_marks,
    )
    # Give every observation the stratum "all" via recovery_models_by_survey:
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="fixed_power_eirp",
        radio_mark_id=mark.id,
        radio_survey_ids=(sv_a.id, sv_b_only_shared.id),
        recovery_models_by_survey=((sv_a.id, rec_a), (sv_b_only_shared.id, rec_b)),
        seed=42,
        n_mc=200,
        channels=("radio",),
    )
    ctx = build_context(g_custom, cfg)
    # Attach strata "all" to the 2 observations of the single physical star.
    assert ctx.multi_survey_union is not None
    star0 = ctx.multi_survey_union.stars[0]
    obs_with_strata = tuple(
        radio.TargetObservation(
            survey_id=o.survey_id,
            pointing_group_id=o.pointing_group_id,
            beam_id=o.beam_id,
            target_name=o.target_name,
            gaia_dr3_source_id=o.gaia_dr3_source_id,
            gaia_dr4_source_id=o.gaia_dr4_source_id,
            ra_deg=o.ra_deg,
            dec_deg=o.dec_deg,
            distance=o.distance,
            xyz=o.xyz,
            dist_source=o.dist_source,
            f_min=o.f_min,
            theta=o.theta,
            beam_fwhm=o.beam_fwhm,
            session_id=o.session_id,
            epoch_utc=o.epoch_utc,
            domain_status=o.domain_status,
            source_class=o.source_class,
            stratum="all",
            n_pol=o.n_pol,
        )
        for o in star0.observations
    )
    from dataclasses import replace

    ctx2 = replace(
        ctx,
        multi_survey_union=replace(
            ctx.multi_survey_union,
            stars=(replace(star0, observations=obs_with_strata),),
        ),
    )
    fs = graph.hypotheses["frequent_slow_expanders"]
    res = evaluate_hypothesis(fs, ctx2)
    p_radio = fs.parameter_constraints["radio_detect_prob"].value
    assert p_radio is not None
    expected_eps_combined = 1.0 - (1.0 - eps1) * (1.0 - eps2)  # 0.7
    expected_p_detect = p_radio * expected_eps_combined
    assert res["radio"]["n_targets"] == 1
    assert res["radio"]["mean_p_detect_given_reached"] == pytest.approx(
        expected_p_detect, rel=1e-12
    )
    # Verify this is STRICTLY LESS than naive independent combination 1 - (1 - p*eps1)(1 - p*eps2).
    naive_p_detect = 1.0 - (1.0 - p_radio * eps1) * (1.0 - p_radio * eps2)
    assert expected_p_detect < naive_p_detect


# =============================================== 3. Zero-emission invariance across multi-survey
@pytest.mark.parametrize(
    ("mode", "mark_id"),
    [
        ("flat_probability", None),
        ("distance_scaled_eirp", None),
        ("fixed_power_eirp", "beacon_1e15_w"),
    ],
)
def test_multi_survey_zero_emission_invariance(tmp_path, graph, mode, mark_id):
    sv_a, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_z_a",
        pointing_group_id="synth_z_pg_a",
        rows=[_beam_row("ZA1", ra_deg=20.0, dec_deg=-10.0)],
        links=[
            {
                "target_name": "ZSTAR_1",
                "beam_id": "ZA1",
                "gaia_dr3_source_id": "2000000000000000001",
                "distance_pc": 15.0,
            }
        ],
    )
    sv_b, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_z_b",
        pointing_group_id="synth_z_pg_b",
        rows=[
            _beam_row("ZB1", ra_deg=20.0, dec_deg=-10.0),
            _beam_row("ZB2", ra_deg=45.0, dec_deg=-20.0),
        ],
        links=[
            {
                "target_name": "ZSTAR_1_B",
                "beam_id": "ZB1",
                "gaia_dr3_source_id": "2000000000000000001",
                "distance_pc": 15.0,
            },
            {
                "target_name": "ZSTAR_2",
                "beam_id": "ZB2",
                "gaia_dr3_source_id": "2000000000000000002",
                "distance_pc": 30.0,
            },
        ],
    )
    g2 = FactorGraph(
        root=tmp_path,
        registry=graph.registry,
        hypotheses=graph.hypotheses,
        surveys={
            **{k: v for k, v in graph.surveys.items() if v.channel != "radio"},
            sv_a.id: sv_a,
            sv_b.id: sv_b,
        },
        radio_marks=graph.radio_marks,
    )
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode=mode,
        radio_mark_id=mark_id,
        radio_survey_ids=(sv_a.id, sv_b.id),
        seed=42,
        n_mc=200,
        channels=("radio",),
    )
    ctx = build_context(g2, cfg)
    out = evaluate_hypothesis(graph.hypotheses["quiet_expanders"], ctx)
    assert out["components"]["radio"]["log10_lr_vs_null"] == 0.0
    assert out["radio"]["p_zero_exact_mc"] == 1.0
    if mode == "fixed_power_eirp":
        df_int = out["radio"]["null_interval"]["distribution_free"]
        assert df_int["union_lower"] == 1.0 and df_int["frechet_upper"] == 1.0


# =============================================== 4. Extragalactic distance quarantine (v0.5.0-R3)
def test_extragalactic_distance_quarantine_and_negative_distance_fail_closed(tmp_path):
    # Negative distance fails closed at TargetBeamLink schema boundary.
    with pytest.raises(SchemaValidationError, match="strictly positive"):
        TargetBeamLink.model_validate(
            {
                "target_name": "WISEA J090611.07-422218.5",
                "beam_id": "B1",
                "distance_pc": -2.076e6,
            }
        )

    # Extragalactic source_class marked galactic_stellar fails closed.
    with pytest.raises(SchemaValidationError, match="extragalactic_quarantined"):
        TargetBeamLink.model_validate(
            {
                "target_name": "QSO J0854+2006",
                "beam_id": "B1",
                "distance_pc": 90090.09,
                "source_class": "extragalactic_quasar",
                "domain_status": "galactic_stellar",
            }
        )

    # Distance > 30,000 pc marked galactic_stellar fails closed on SensitivityLedgerFile.
    unquarantined_doc = seal_sensitivity_ledger(
        {
            "schema_version": 1,
            "survey_id": "synth_extra",
            "data_tier": "synthetic_proxy",
            "source_citation": "SYNTHETIC",
            "rows": [_beam_row("B1")],
            "target_beam_links": [
                {
                    "target_name": "QSO J0854+2006",
                    "beam_id": "B1",
                    "distance_pc": 90090.09,
                    "source_class": "star",
                    "domain_status": "galactic_stellar",
                }
            ],
        }
    )
    with pytest.raises(SchemaValidationError, match="exceeds Galactic domain ceiling"):
        SensitivityLedgerFile.model_validate(unquarantined_doc)

    # Properly tagged extragalactic_quarantined row is excluded from Galactic stellar union and counted.
    quarantined_doc = seal_sensitivity_ledger(
        {
            "schema_version": 1,
            "survey_id": "synth_extra",
            "data_tier": "synthetic_proxy",
            "source_citation": "SYNTHETIC",
            "rows": [_beam_row("B1")],
            "target_beam_links": [
                {
                    "target_name": "GALACTIC_STAR",
                    "beam_id": "B1",
                    "gaia_dr3_source_id": "3000000000000000001",
                    "distance_pc": 50.0,
                    "source_class": "star",
                    "domain_status": "galactic_stellar",
                },
                {
                    "target_name": "QSO J0854+2006",
                    "beam_id": "B1",
                    "distance_pc": 90090.09,
                    "source_class": "extragalactic_quasar",
                    "domain_status": "extragalactic_quarantined",
                },
            ],
        }
    )
    rec = SensitivityLedgerFile.model_validate(quarantined_doc)
    led = beam_ledger_from_file(rec, pointing_group_id="synth_extra_pg")
    assert len(led.observations) == 1
    assert led.observations[0].target_name == "GALACTIC_STAR"
    assert led.n_quarantined_extragalactic == 1
    union = radio.deduplicate_multi_survey_targets([led])
    assert union.provenance.n_unique_physical_stars == 1
    assert union.provenance.n_quarantined_extragalactic == 1

    # CSV catalog loader (load_targets) also rejects unquarantined > 30 kpc target fail-closed.
    csv_rel = Path("catalogs/qso_bad.csv")
    csv_path = tmp_path / csv_rel
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_bytes = (
        b"target_name,ra_deg,dec_deg,dist_pc,dist_source,pointing_group_id,data_tier\n"
        b"QSO J0854+2006,133.7,20.1,90090.09,synthetic,pg_qso,synthetic_proxy\n"
    )
    csv_path.write_bytes(csv_bytes)
    bad_sv = Survey(
        id="qso_bad_sv",
        name="SYNTHETIC QSO test",
        channel="radio",
        pointing_group_id="pg_qso",
        data_tier="synthetic_proxy",
        n_targets=1,
        observed_detections=0,
        catalog_path=csv_rel.as_posix(),
        catalog_sha256=hashlib.sha256(csv_bytes).hexdigest(),
        radio_sensitivity=RadioSensitivity(
            data_tier="synthetic_proxy",
            sefd_jy=10.0,
            snr_threshold=25.0,
            channel_bandwidth_hz=3.0,
            integration_time_s=300.0,
            n_pol=2,
            citation="SYNTHETIC",
        ),
    )
    with pytest.raises(SchemaValidationError, match="Galactic domain ceiling"):
        load_targets(bad_sv, tmp_path)


# =============================================== 5. COSMIC Phase-0 unlock contract (v0.5.0-R4)
def test_cosmic_phase0_unlock_contract_blocks_and_passes_on_compliant_ledger(tmp_path):
    loaded_claim = load_cosmic_table3_claim(ROOT)
    assert loaded_claim.record.ingest_gate_status == "hold_physical_eirp_ingest"

    # Build a synthetic compliant 2-band ledger where 50/25 GHz flux & EIRP ratios reconcile.
    b_25 = _beam_row(
        "COSMIC_25GHZ",
        pointing_id="VLA_P1",
        session_id="VLA_S1",
        ra_deg=110.0,
        dec_deg=15.0,
        freq_min_mhz=24000.0,
        freq_max_mhz=26000.0,
        sefd_jy=None,
        minimum_flux_limit_jy=74.24,
    )
    b_50 = _beam_row(
        "COSMIC_50GHZ",
        pointing_id="VLA_P1",
        session_id="VLA_S2",
        ra_deg=110.0,
        dec_deg=15.0,
        freq_min_mhz=48000.0,
        freq_max_mhz=52000.0,
        sefd_jy=None,
        minimum_flux_limit_jy=193.02,
    )
    d_pc = 100.0
    eirp_25 = float(
        radio.min_detectable_eirp(
            d_pc * u.pc, (74.24 * u.Jy * 1.0 * u.Hz).to(u.W / u.m**2)
        ).to_value(u.W)
    )
    eirp_50 = float(
        radio.min_detectable_eirp(
            d_pc * u.pc, (193.02 * u.Jy * 1.0 * u.Hz).to_value(u.W / u.m**2) * (u.W / u.m**2)
        ).to_value(u.W)
    )
    compliant_links = [
        {
            "target_name": "STAR_COSMIC_ANCHOR",
            "beam_id": "COSMIC_25GHZ",
            "gaia_dr3_source_id": "3073619025268414208",
            "distance_pc": d_pc,
            "domain_status": "galactic_stellar",
            "printed_eirp_min_w": eirp_25,
        },
        {
            "target_name": "STAR_COSMIC_ANCHOR",
            "beam_id": "COSMIC_50GHZ",
            "gaia_dr3_source_id": "3073619025268414208",
            "distance_pc": d_pc,
            "domain_status": "galactic_stellar",
            "printed_eirp_min_w": eirp_50,
        },
        {
            "target_name": "QSO J0854+2006",
            "beam_id": "COSMIC_25GHZ",
            "distance_pc": 90090.09,
            "source_class": "extragalactic_quasar",
            "domain_status": "extragalactic_quarantined",
        },
    ]
    sv_cosmic, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_vla_cosmic",
        pointing_group_id=loaded_claim.record.pointing_group_id,
        data_tier="synthetic_proxy",
        rows=[b_25, b_50],
        links=compliant_links,
        freq_ghz=(24.0, 52.0),
        commensal_gate_claim_id=loaded_claim.record.id,
    )
    loaded_ledger = load_sensitivity_ledger(sv_cosmic, tmp_path)
    assert loaded_ledger is not None

    # 1. Active hold_physical_eirp_ingest blocks fail-closed even on an otherwise compliant ledger.
    with pytest.raises(ProvenanceError, match="hold_physical_eirp_ingest"):
        check_commensal_ingest_unlock(sv_cosmic, loaded_ledger, loaded_claim)

    # 2. When the claim is cleared AND all 3 invariants pass, unlock succeeds.
    cleared_claim = loaded_claim.record.model_copy(
        update={"ingest_gate_status": "cleared_for_ingest"}
    )
    rep_ok = check_commensal_ingest_unlock(sv_cosmic, loaded_ledger, cleared_claim)
    assert rep_ok.unlocked is True
    assert all(rep_ok.checks.values())
    assert rep_ok.n_galactic_links == 2 and rep_ok.n_quarantined_extragalactic == 1

    # 3. Unreconciled 3.81x printed EIRP ratio (0.683 instead of 2.60) fails invariant 2.
    bad_ratio_links = [
        compliant_links[0],
        {**compliant_links[1], "printed_eirp_min_w": eirp_25 * 0.683},
        compliant_links[2],
    ]
    sv_bad_ratio, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_vla_bad_ratio",
        pointing_group_id="pg_bad_ratio",
        data_tier="synthetic_proxy",
        rows=[b_25, b_50],
        links=bad_ratio_links,
        freq_ghz=(24.0, 52.0),
    )
    led_bad_ratio = load_sensitivity_ledger(sv_bad_ratio, tmp_path)
    with pytest.raises(ProvenanceError, match="sensitivity_ledger_provenance"):
        check_commensal_ingest_unlock(sv_bad_ratio, led_bad_ratio, cleared_claim)

    # 4. Missing Gaia ID on a Galactic link fails invariant 1 (multi_beam_pointing_accounting).
    no_gaia_links = [{**compliant_links[0], "gaia_dr3_source_id": None}]
    sv_no_gaia, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_vla_no_gaia",
        pointing_group_id="pg_no_gaia",
        data_tier="synthetic_proxy",
        rows=[b_25],
        links=no_gaia_links,
        freq_ghz=(24.0, 52.0),
    )
    led_no_gaia = load_sensitivity_ledger(sv_no_gaia, tmp_path)
    with pytest.raises(ProvenanceError, match="multi_beam_pointing_accounting"):
        check_commensal_ingest_unlock(sv_no_gaia, led_no_gaia, cleared_claim)

    # 5. All links quarantined (zero remaining Galactic links) fails invariant 3.
    sv_only_qso, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_vla_only_qso",
        pointing_group_id="pg_only_qso",
        data_tier="synthetic_proxy",
        rows=[b_25],
        links=[compliant_links[2]],
        freq_ghz=(24.0, 52.0),
    )
    led_only_qso = load_sensitivity_ledger(sv_only_qso, tmp_path)
    with pytest.raises(ProvenanceError, match="coordinate_and_distance_boundary_gates"):
        check_commensal_ingest_unlock(sv_only_qso, led_only_qso, cleared_claim)


# =============================================== 6. Weakest-link multi-survey tiering & CLI
def test_weakest_link_tiering_bl692_plus_synthetic_parkes(tmp_path, graph):
    # Stage a symlink/copy-free root? We can put the synthetic ledger under tmp_path, and
    # point a synthetic Parkes survey at tmp_path via a FactorGraph rooted at tmp_path
    # with symlinks to ROOT/data for BL-692!
    (tmp_path / "data").symlink_to(ROOT / "data")
    sv_parkes, _ = _write_synthetic_ledger_survey(
        tmp_path,
        survey_id="synth_parkes_uwl_2025",
        pointing_group_id="synth_parkes_uwl_pg",
        data_tier="published_catalog",
        rows=[
            _beam_row("PK_B1", ra_deg=112.45, dec_deg=-41.20, n_pol=1),
            _beam_row("PK_B2", ra_deg=112.45, dec_deg=-41.20, n_pol=2),
            _beam_row("PK_B3", ra_deg=225.08, dec_deg=-24.45, n_pol=2),
        ],
        links=[
            {
                "target_name": "SYNTHETIC_TIC_370133522",
                "beam_id": "PK_B1",
                "gaia_dr3_source_id": "9500000000000000101",
                "distance_pc": 30.0,
            },
            {
                "target_name": "SYNTHETIC_TIC_370133522",
                "beam_id": "PK_B2",
                "gaia_dr3_source_id": "9500000000000000101",
                "distance_pc": 30.0,
            },
            {
                "target_name": "SYNTHETIC_TOI_836.01",
                "beam_id": "PK_B3",
                "gaia_dr3_source_id": "9500000000000000201",
                "distance_pc": 27.5,
                "session_id": "S1",
            },
            {
                "target_name": "SYNTHETIC_TOI_836.02",
                "beam_id": "PK_B3",
                "gaia_dr3_source_id": "9500000000000000201",
                "distance_pc": 27.5,
                "session_id": "S1",
            },
        ],
        opt_in_only=True,
    )
    g2 = FactorGraph(
        root=tmp_path,
        registry=graph.registry,
        hypotheses=graph.hypotheses,
        surveys={**graph.surveys, sv_parkes.id: sv_parkes},
        radio_marks=graph.radio_marks,
    )

    # A. Default run (radio_survey_ids=None) stays strictly on bl_enriquez_2017_692 with zero
    #    multi_survey_radio key in results!
    default_rec = run_comparison(
        g2,
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="flat_probability",
            seed=42,
            n_mc=200,
            headline_pair=PAIR,
        ),
        list(PAIR),
    )
    assert "multi_survey_radio" not in default_rec["results"]
    assert (
        default_rec["results"]["hypotheses"][PAIR[0]]["radio"]["survey_id"]
        == "bl_enriquez_2017_692"
    )

    # B. Multi-survey flat_probability: BL-692 (published_catalog) + Parkes (published_catalog)
    #    -> enters verified_channels_only headline!
    flat_ms = run_comparison(
        g2,
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="flat_probability",
            radio_survey_ids=("bl_enriquez_2017_692", sv_parkes.id),
            seed=42,
            n_mc=200,
            headline_pair=PAIR,
        ),
        list(PAIR),
    )
    assert flat_ms["receipt_schema_version"] == 7
    assert "multi_survey_radio" in flat_ms["results"]
    ms_info = flat_ms["results"]["multi_survey_radio"]
    assert ms_info["survey_ids"] == ["bl_enriquez_2017_692", sv_parkes.id]
    assert ms_info["effective_radio_tier"] == "verified"
    # 692 BL stars + 2 unique Parkes host stars (after 1 multi-epoch + 1 shared-session collapse) = 694
    assert ms_info["merge_provenance"]["n_unique_physical_stars"] == 694
    hl_flat = flat_ms["results"]["headline"]["headline"]
    assert hl_flat["policy"] == HEADLINE_VERIFIED
    assert "radio" in hl_flat["terms"]
    assert "radio" not in hl_flat["excluded_illustrative_channels"]

    # C. Multi-survey fixed_power_eirp: BL-692 has promoted reproduced_archive recovery, but
    #    Parkes has NO blinded recovery artifact -> weakest-link drops combined radio term to
    #    illustrative_calibration and holds it out of verified_channels_only with a structured
    #    headline_exclusion_note!
    fp_ms = run_comparison(
        g2,
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id="beacon_1e15_w",
            radio_survey_ids=("bl_enriquez_2017_692", sv_parkes.id),
            seed=42,
            n_mc=200,
            headline_pair=PAIR,
        ),
        list(PAIR),
    )
    ms_fp = fp_ms["results"]["multi_survey_radio"]
    assert ms_fp["effective_radio_tier"] == "illustrative_calibration"
    assert ms_fp["unverified_recovery_survey_ids"] == [sv_parkes.id]
    hl_fp = fp_ms["results"]["headline"]["headline"]
    assert hl_fp["policy"] == HEADLINE_VERIFIED
    assert "radio" in hl_fp["excluded_illustrative_channels"]
    assert "radio" not in hl_fp["terms"]
    notes = hl_fp["headline_exclusion_notes"]
    radio_notes = [n for n in notes if n["channel"] == "radio"]
    assert len(radio_notes) == 1
    assert MULTI_SURVEY_UNVALIDATED_RECOVERY_INPUT in radio_notes[0]["illustrative_inputs"]
    assert "v0.2.3-R7" in radio_notes[0]["rulings"]

    # With include_illustrative_in_headline=True, radio enters under loud illustrative policy.
    fp_ms_incl = run_comparison(
        g2,
        RunConfig(
            geometry="thin_disk_2d",
            radio_mode="fixed_power_eirp",
            radio_mark_id="beacon_1e15_w",
            radio_survey_ids=("bl_enriquez_2017_692", sv_parkes.id),
            seed=42,
            n_mc=200,
            headline_pair=PAIR,
            include_illustrative_in_headline=True,
        ),
        list(PAIR),
    )
    assert fp_ms_incl["results"]["headline"]["headline"]["policy"] == HEADLINE_WITH_ILLUSTRATIVE
    assert "radio" in fp_ms_incl["results"]["headline"]["headline"]["terms"]

    # compare_pair refuses mismatched radio survey selections.
    with pytest.raises(SchemaValidationError, match="different radio survey selections"):
        compare_pair(
            default_rec["results"]["hypotheses"][PAIR[0]],
            flat_ms["results"]["hypotheses"][PAIR[1]],
        )


def test_cli_radio_surveys_option_and_duplicate_rejection(tmp_path):
    runner = CliRunner()
    # Explicit default single survey via --radio-surveys works cleanly offline.
    res = runner.invoke(
        app,
        [
            "compare",
            "--geometry",
            "thin_disk_2d",
            "--radio-mode",
            "flat_probability",
            "--seed",
            "42",
            "--n-mc",
            "100",
            "--radio-surveys",
            "bl_enriquez_2017_692",
            "--out-dir",
            str(tmp_path / "r1"),
        ],
    )
    assert res.exit_code == 0, res.output
    rec_files = list((tmp_path / "r1").glob("*.json"))
    assert len(rec_files) == 1
    rec = json.loads(rec_files[0].read_text("utf-8"))
    assert rec["receipt_schema_version"] == 7
    assert "multi_survey_radio" not in rec["results"]

    # Duplicate survey ID in --radio-surveys fails closed with DoubleCountingError.
    dup = runner.invoke(
        app,
        [
            "compare",
            "--geometry",
            "thin_disk_2d",
            "--radio-mode",
            "flat_probability",
            "--seed",
            "42",
            "--n-mc",
            "100",
            "--radio-surveys",
            "bl_enriquez_2017_692,bl_enriquez_2017_692",
            "--out-dir",
            str(tmp_path / "r2"),
        ],
    )
    assert dup.exit_code != 0


# =============================================== 7. Offline Parkes UWL fetcher tests
def test_parkes_uwl_fetcher_dry_run_and_promote_from_offline(tmp_path, capsys):
    mod = _load_parkes_script()

    # 1. --dry-run runs 100% offline under the socket guard and passes all physics checks.
    rc = mod.main(["--dry-run", "--seed", "42"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry_run"
    assert payload["data_tier"] == "synthetic_proxy"
    assert payload["extragalactic_fail_closed"] is True
    assert payload["negative_distance_fail_closed"] is True
    pi = payload["physics_integrity"]
    assert pi["passed"] is True
    assert pi["n_rows_input"] == 27
    assert pi["n_unique_physical_stars"] == 25  # 1 multi-epoch + 1 shared-session collapse
    assert pi["n_multi_epoch_collapses"] == 1
    assert pi["n_shared_session_collapses"] == 1
    assert len(pi["n_pol_ratio_checks"]) == 1
    chk = pi["n_pol_ratio_checks"][0]
    assert chk["passed"] is True
    assert chk["computed_ratio_npol1_over_npol2"] == pytest.approx(math.sqrt(2.0), rel=1e-12)
    assert chk["printed_ratio_npol1_over_npol2"] == pytest.approx(1.34e12 / 9.46e11, rel=1e-12)

    # 2. --promote-from refuses synthetic_proxy and dirty git SHA receipts.
    rows = mod.build_synthetic_dry_run_rows(seed=42)
    synth_ledger, synth_cat = mod.build_ledger_and_catalog(rows, data_tier="synthetic_proxy")
    bad_synth = tmp_path / "bad_synth_receipt.json"
    bad_synth.write_text(
        json.dumps(
            {
                "kind": mod.KIND,
                "status": "ok",
                "data_tier": "synthetic_proxy",
                "code_git_sha": "a" * 40,
                "sensitivity_ledger": synth_ledger,
                "catalog_rows": synth_cat,
            }
        ),
        encoding="utf-8",
    )
    assert (
        mod.promote(
            bad_synth,
            out_catalog=tmp_path / "out/cat.csv",
            out_ledger=tmp_path / "out/led.json",
            out_survey=tmp_path / "out/sv.yaml",
            root=tmp_path,
        )
        == 1
    )

    clean_sha = "1234567890abcdef1234567890abcdef12345678"
    prom_ledger, prom_cat = mod.build_ledger_and_catalog(
        rows, data_tier="reproduced_archive", code_git_sha=clean_sha
    )
    dirty_rec = tmp_path / "dirty_receipt.json"
    dirty_rec.write_text(
        json.dumps(
            {
                "kind": mod.KIND,
                "status": "ok",
                "data_tier": "reproduced_archive",
                "code_git_sha": "dirty",
                "sensitivity_ledger": prom_ledger,
                "catalog_rows": prom_cat,
            }
        ),
        encoding="utf-8",
    )
    assert (
        mod.promote(
            dirty_rec,
            out_catalog=tmp_path / "out/cat.csv",
            out_ledger=tmp_path / "out/led.json",
            out_survey=tmp_path / "out/sv.yaml",
            root=tmp_path,
        )
        == 1
    )

    # 3. --promote-from succeeds into tmp_path on a clean reproduced_archive receipt and
    #    produces a valid opt-in Survey + SHA-256-verified SensitivityLedgerFile + catalog CSV.
    good_rec = tmp_path / "good_receipt.json"
    good_rec.write_text(
        json.dumps(
            {
                "kind": mod.KIND,
                "status": "ok",
                "data_tier": "reproduced_archive",
                "code_git_sha": clean_sha,
                "sensitivity_ledger": prom_ledger,
                "catalog_rows": prom_cat,
            }
        ),
        encoding="utf-8",
    )
    out_cat = tmp_path / "data/catalogs/parkes_uwl_barrett_2025_targets.csv"
    out_led = tmp_path / "data/calibrations/parkes_uwl_barrett_2025_ledger.json"
    out_sv = tmp_path / "data/surveys/parkes_uwl_barrett_2025.yaml"
    assert (
        mod.promote(
            good_rec,
            out_catalog=out_cat,
            out_ledger=out_led,
            out_survey=out_sv,
            root=tmp_path,
        )
        == 0
    )
    assert out_cat.is_file() and out_led.is_file() and out_sv.is_file()
    import yaml

    sv = Survey.model_validate(yaml.safe_load(out_sv.read_text("utf-8")))
    assert sv.opt_in_only is True
    assert sv.fixed_power_recovery_path is None  # illustrative_calibration under fixed_power_eirp
    loaded_targets = load_targets(sv, tmp_path)
    loaded_led = load_sensitivity_ledger(sv, tmp_path)
    assert len(loaded_targets) == 25
    assert loaded_led is not None and loaded_led.n_bytes < SENSITIVITY_LEDGER_MAX_BYTES

    # 4. --promote-from refuses a tampered n_pol=1/n_pol=2 ratio (off from sqrt(2)).
    tampered_ledger = json.loads(json.dumps(prom_ledger))
    tampered_ledger["target_beam_links"][0]["printed_eirp_min_w"] = 5.0e12  # 5.3x instead of 1.414x
    tampered_ledger = seal_sensitivity_ledger(tampered_ledger)
    bad_npol_rec = tmp_path / "bad_npol_receipt.json"
    bad_npol_rec.write_text(
        json.dumps(
            {
                "kind": mod.KIND,
                "status": "ok",
                "data_tier": "reproduced_archive",
                "code_git_sha": clean_sha,
                "sensitivity_ledger": tampered_ledger,
                "catalog_rows": prom_cat,
            }
        ),
        encoding="utf-8",
    )
    assert (
        mod.promote(
            bad_npol_rec,
            out_catalog=tmp_path / "bad_out/cat.csv",
            out_ledger=tmp_path / "bad_out/led.json",
            out_survey=tmp_path / "bad_out/sv.yaml",
            root=tmp_path,
        )
        == 1
    )


# =============================================== 8. Promoted Parkes UWL (v0.5.0b) integrity
def test_promoted_parkes_uwl_barrett_2025_artifacts_and_physics_integrity():
    """Verify the promoted Barrett et al. (2025) Parkes UWL artifacts strictly offline."""
    from fermi_desk.registry import load_factor_graph, run_validation, sha256_file

    graph = load_factor_graph(ROOT)
    assert "parkes_uwl_barrett_2025" in graph.surveys
    pk = graph.surveys["parkes_uwl_barrett_2025"]
    bl = graph.surveys["bl_enriquez_2017_692"]

    assert pk.opt_in_only is True
    assert pk.data_tier == "published_catalog"
    assert pk.fixed_power_recovery_path is None
    assert pk.pointing_group_id == "parkes_uwl_barrett_2025_eclipse"
    assert pk.pointing_group_id != bl.pointing_group_id

    cat_sha = "00bebcd3b1cda40e4b719eaf6dfc1452cd2a5c51f22e080879ad82c6522cf247"
    led_sha = "aa498c0d8a6a75fcf45e6923811222ae72fa6dd00f851a82ff020b28e01ede58"
    assert pk.catalog_sha256 == cat_sha
    assert pk.sensitivity_ledger_sha256 == led_sha
    assert sha256_file(ROOT / pk.catalog_path) == cat_sha
    assert sha256_file(ROOT / pk.sensitivity_ledger_path) == led_sha

    targets = load_targets(pk, ROOT)
    assert len(targets) == 22
    assert targets.n_quarantined_extragalactic == 0
    assert targets.gaia_dr3_source_id is not None
    assert all(
        isinstance(gid, str) and gid.isdigit() for gid in targets.gaia_dr3_source_id.tolist()
    )
    dists_pc = targets.distance.to_value(u.pc)
    assert (dists_pc > 0.0).all() and (dists_pc <= 30_000.0).all()

    loaded_led = load_sensitivity_ledger(pk, ROOT)
    assert loaded_led is not None
    assert loaded_led.file_sha256 == led_sha
    assert loaded_led.n_bytes < SENSITIVITY_LEDGER_MAX_BYTES
    assert len(loaded_led.record.rows) == 24
    assert len(loaded_led.record.target_beam_links) == 28

    prov_path = ROOT / "data/catalogs/parkes_uwl_barrett_2025_targets.provenance.json"
    prov = json.loads(prov_path.read_text("utf-8"))
    assert prov["table1_counts"]["n_table1_exoplanets"] == 27
    assert prov["table1_counts"]["n_table1_sessions"] == 25
    assert prov["table1_counts"]["n_analyzed_host_stars"] == 22
    assert prov["table1_counts"]["n_analyzed_sessions"] == 24
    assert prov["bl692_overlap"]["n_gaia_dr3_id_overlaps"] == 0
    assert prov["bl692_overlap"]["n_angular_overlaps_within_5arcsec"] == 0
    pi = prov["physics_integrity"]
    assert pi["passed"] is True
    assert pi["n_shared_session_collapses"] == 4
    assert pi["n_multi_epoch_collapses"] == 2
    npol_checks = pi["n_pol_ratio_checks"]
    assert len(npol_checks) == 1 and npol_checks[0]["passed"] is True
    assert npol_checks[0]["computed_ratio_npol1_over_npol2"] == pytest.approx(
        math.sqrt(2.0), rel=1e-12
    )
    assert npol_checks[0]["printed_ratio_npol1_over_npol2"] == pytest.approx(
        1.34e12 / 9.46e11, rel=1e-3
    )

    # Deduplicating BL-692 + Parkes UWL yields 692 + 22 = 714 unique physical stars.
    bl_targets = load_targets(bl, ROOT)
    bl_ledger = radio.beam_ledger_from_survey(bl, bl_targets)
    union = radio.deduplicate_multi_survey_targets([bl_ledger, loaded_led.beam_ledger])
    merge_prov = union.provenance
    assert len(union.stars) == 714
    assert merge_prov.n_unique_physical_stars == 714
    assert merge_prov.n_cross_survey_overlaps == 0
    assert merge_prov.n_multi_epoch_collapses == 2
    assert merge_prov.n_shared_session_collapses == 4
    assert merge_prov.n_quarantined_extragalactic == 0

    # Validation checks for Parkes UWL all pass.
    rows = {r.name: r for r in run_validation(ROOT)}
    assert len(rows) == 62
    for check_name in (
        "survey:parkes_uwl_barrett_2025",
        "checksum:data/catalogs/parkes_uwl_barrett_2025_targets.csv",
        "catalog_schema:parkes_uwl_barrett_2025",
        "provenance:parkes_uwl_barrett_2025",
        "sensitivity_ledger:data/catalogs/parkes_uwl_barrett_2025_ledger.json",
    ):
        assert rows[check_name].ok, rows[check_name].detail


def test_promoted_parkes_uwl_tamper_fails_validation(data_copy):
    """Tampering with the pinned Parkes UWL ledger or catalog fails fermi-desk validate closed."""
    from fermi_desk.registry import run_validation

    led_path = data_copy / "data/catalogs/parkes_uwl_barrett_2025_ledger.json"
    orig_led = led_path.read_text("utf-8")
    # 1. Tamper a byte in the sensitivity ledger -> SHA-256 check fails closed.
    led_path.write_text(orig_led.replace("33.0", "33.1", 1), "utf-8")
    rows = {
        r.name: r
        for r in run_validation(
            data_copy,
            only={"sensitivity_ledger:data/catalogs/parkes_uwl_barrett_2025_ledger.json"},
        )
    }
    assert not rows["sensitivity_ledger:data/catalogs/parkes_uwl_barrett_2025_ledger.json"].ok
    led_path.write_text(orig_led, "utf-8")

    # 2. Tamper the catalog CSV -> checksum check fails closed.
    cat_path = data_copy / "data/catalogs/parkes_uwl_barrett_2025_targets.csv"
    orig_cat = cat_path.read_text("utf-8")
    cat_path.write_text(orig_cat + "\n", "utf-8")
    cat_rows = {
        r.name: r
        for r in run_validation(
            data_copy,
            only={"checksum:data/catalogs/parkes_uwl_barrett_2025_targets.csv"},
        )
    }
    assert not cat_rows["checksum:data/catalogs/parkes_uwl_barrett_2025_targets.csv"].ok
