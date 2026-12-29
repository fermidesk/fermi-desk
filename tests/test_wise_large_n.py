"""Large-N W3 centroid false-alarm pipeline (v0.2.3a) - offline tests only.

Kernels (``fermi_desk.models.wise_large_n``), the schema / registry verifier and the offline
modes of ``scripts/run_wise_large_n_controls.py``. Every cutout here is SYNTHETIC
(``synthetic_proxy``); no archive is queried (conftest blocks every outbound socket) and
nothing is written inside the project tree.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import math

import astropy.units as u
import numpy as np
import pytest
import yaml
from astropy.coordinates import SkyCoord
from pydantic import ValidationError
from scipy.stats import norm

from conftest import ROOT
from fermi_desk.errors import (
    FermiDeskError,
    LeakageError,
    ProvenanceError,
    SchemaValidationError,
    UnitValidationError,
)
from fermi_desk.models import hephaistos
from fermi_desk.models import wise_large_n as ln
from fermi_desk.queue import runners
from fermi_desk.queue.store import JOB_DEFINITIONS
from fermi_desk.registry import (
    large_n_bytes,
    load_factor_graph,
    run_validation,
    seal_large_n,
    verify_large_n,
)
from fermi_desk.schemas import (
    WISE_LARGE_N_MAX_BYTES,
    WISE_LARGE_N_MIN_ABS_B_DEG,
    WISE_LARGE_N_MIN_PATCH_SEPARATION_DEG,
    WISE_LARGE_N_MIN_PATCHES,
    WISE_LARGE_N_MIN_PRIOR_SEPARATION_DEG,
    WISE_LARGE_N_MIN_WITHHELD,
    WISE_LARGE_N_PATH,
    InfraredSpec,
    WiseLargeNFalseAlarmFile,
)

IR = "hephaistos_wise_mid_ir"
SURVEY_YAML = "data/surveys/hephaistos_wise_mid_ir.yaml"
# The five artifacts locked before v0.2.3.
LOCKED = {
    "data/catalogs/bl_692_targets.csv": (
        "c299d61df3cd5f7eb9f2a28111fbcb1ae0c375a1dc7f219b2e86fdb005716ee2"
    ),
    "data/calibrations/wise_sigma_sys_control.json": (
        "2da2a234ee0ccb07fb571431f5f178e362ff4d9d4f96d4ee878b921916127b7a"
    ),
    "data/calibrations/wise_fits_gate2_withheld.json": (
        "d4818c100b02cea98d5beafcdea66e679c072e5d47e28fe8d3a960f78c64da99"
    ),
    "data/catalogs/bl_gbt_lband_background_summary.json": (
        "eb43b118ab4d0258d9fe20474b73d187cb62a98018b20790b4112f875b0018a9"
    ),
    "data/calibrations/unwise_w3_gate_withheld.json": (
        "b49e997054726bcfebd5b7ba5ca255a4071c3627af9ce7f871eee2799302f238"
    ),
}
slow = pytest.mark.slow


# ------------------------------------------------------------------- fixtures
@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location(
        "run_wise_large_n_controls", ROOT / "scripts" / "run_wise_large_n_controls.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def gate1_script():
    spec = importlib.util.spec_from_file_location(
        "run_wise_control_experiment", ROOT / "scripts" / "run_wise_control_experiment.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def locked(script):
    return script.load_locked()


@pytest.fixture(scope="module")
def args(script):
    return script.build_parser().parse_args(["--dry-run"])


@pytest.fixture(scope="module")
def receipt(script, args, locked):
    """One full-size SYNTHETIC rehearsal (60 patches x 18 stars), shared by the module."""
    return script.rehearse(args, locked)


@pytest.fixture(scope="module")
def doc(script, receipt):
    return json.loads(large_n_bytes(script.artifact_doc(receipt, None)))


def _reseal(d: dict) -> dict:
    return json.loads(large_n_bytes(seal_large_n(d)))


def _gate1_withheld() -> tuple[list[dict], float, dict]:
    d = json.loads((ROOT / "data/calibrations/wise_sigma_sys_control.json").read_text("utf-8"))
    rows = [
        {**c, "gaia_dr3_source_id": str(c["gaia_dr3_source_id"])}
        for c in d["controls"]
        if c["split"] == "withheld"
    ]
    return rows, d["statistics"]["calibration"]["sigma_sys_arcsec"], d["statistics"]["withheld"]


# --------------------------------------------------------------- patch layout
def test_default_layout_is_60_disjoint_high_latitude_patches(script, args, locked):
    patches, draws, audit = script.draw_patches(args, locked)
    again, draws2, _ = script.draw_patches(args, locked)
    assert patches == again and draws == draws2  # deterministic seeded replay
    assert len(patches) == script.DEFAULT_N_PATCHES == 60 >= WISE_LARGE_N_MIN_PATCHES
    assert [p["patch_id"] for p in patches] == [f"L{i:02d}" for i in range(1, 61)]
    assert all(abs(p["b_deg"]) - p["radius_deg"] > WISE_LARGE_N_MIN_ABS_B_DEG for p in patches)
    centres = SkyCoord(
        l=[p["l_deg"] for p in patches] * u.deg,
        b=[p["b_deg"] for p in patches] * u.deg,
        frame="galactic",
    )
    for i, c in enumerate(centres):  # independent of the draw code: SkyCoord separations
        others = np.delete(c.separation(centres).deg, i)
        assert others.min() >= WISE_LARGE_N_MIN_PATCH_SEPARATION_DEG
        for prior in (locked.gate1_patches, locked.unwise_patches):
            sep = c.separation(prior.centres).deg.min()
            assert sep >= WISE_LARGE_N_MIN_PRIOR_SEPARATION_DEG
            # 2 deg cones around both centres cannot touch.
            assert sep > patches[i]["radius_deg"] + prior.radius.to_value(u.deg)
    assert audit["n_patches"] == 60 and audit["n_gate1_patches"] == 12
    assert audit["n_unwise_patches"] == 16
    assert audit["min_gate1_separation_deg"] >= 6.0 and audit["min_unwise_separation_deg"] >= 6.0
    assert audit["min_patch_separation_deg"] >= 12.0 and audit["min_cone_abs_b_deg"] > 30.0
    # Both hemispheres are sampled, and a different seed gives a different layout.
    assert 15 <= sum(p["b_deg"] > 0 for p in patches) <= 45
    other = argparse_copy(args, seed=7)
    assert script.draw_patches(other, locked)[0] != patches


def argparse_copy(args, **changes):
    import argparse

    return argparse.Namespace(**{**vars(args), **changes})


def test_patch_draw_needs_an_explicit_seed_and_unit_checked_angles(locked):
    g1, un = locked.gate1_patches, locked.unwise_patches
    with pytest.raises(TypeError):
        ln.choose_large_n_patches(42.0, g1, un, n_patches=4)
    with pytest.raises(UnitValidationError):
        ln.choose_large_n_patches(42, g1, un, n_patches=4, radius=2.0)
    with pytest.raises(RuntimeError, match="separation constraints"):
        ln.choose_large_n_patches(42, g1, un, n_patches=400, max_draws=20_000)


def test_layout_audit_raises_leakage_on_any_locked_cone(locked):
    g1, un = locked.gate1_patches, locked.unwise_patches

    def at(prior, d_lon=0.0):
        gal = prior.centres.galactic
        return {
            "patch_id": "X01",
            "l_deg": float(gal.l.deg[1]) + d_lon,
            "b_deg": float(gal.b.deg[1]),
            "radius_deg": 2.0,
        }

    for prior in (g1, un):
        with pytest.raises(LeakageError, match=prior.name):
            ln.patch_layout_audit([at(prior)], g1, un, min_abs_b=0.0 * u.deg)
        # 3 deg from a locked centre: the 2 deg cones overlap.
        b = math.radians(at(prior)["b_deg"])
        with pytest.raises(LeakageError):
            ln.patch_layout_audit([at(prior, 3.0 / math.cos(b))], g1, un, min_abs_b=0.0 * u.deg)
    ok = {"patch_id": "A", "l_deg": 120.0, "b_deg": 85.0, "radius_deg": 2.0}
    ln.patch_layout_audit([ok], g1, un)
    with pytest.raises(SchemaValidationError, match=r"\|b\|"):
        ln.patch_layout_audit([{**ok, "b_deg": 31.0}], g1, un)
    near = {**ok, "patch_id": "B", "b_deg": 80.0}
    with pytest.raises(SchemaValidationError, match="apart"):
        ln.patch_layout_audit([ok, near], g1, un)
    with pytest.raises(SchemaValidationError, match="duplicate patch id"):
        ln.patch_layout_audit([ok, ok], g1, un)
    lmc = {"patch_id": "C", "l_deg": 280.47, "b_deg": -32.89, "radius_deg": 0.5}
    with pytest.raises(SchemaValidationError, match="LMC"):
        ln.patch_layout_audit([lmc], g1, un)


# --------------------------------------------------------------- disjointness
def test_disjointness_verifier_raises_leakage_for_both_locked_samples(locked):
    fresh = ["9000000000000000001", "9000000000000000002"]
    out = ln.assert_disjoint_from_prior_samples(fresh, locked.gate1_ids, locked.unwise_ids)
    assert out == {
        "n_fresh": 2,
        "n_gate1_locked": 154,
        "n_shared_with_gate1": 0,
        "n_unwise_locked": 252,
        "n_shared_with_unwise": 0,
    }
    assert not set(locked.gate1_ids) & set(locked.unwise_ids)
    with pytest.raises(LeakageError, match="Gate #1"):
        ln.assert_disjoint_from_prior_samples(
            [*fresh, locked.gate1_ids[3]], locked.gate1_ids, locked.unwise_ids
        )
    # The locked v0.1.x file stores integers: an integer locked id still matches.
    with pytest.raises(LeakageError, match="Gate #1"):
        ln.assert_disjoint_from_prior_samples(
            [locked.gate1_ids[0]], [int(s) for s in locked.gate1_ids], []
        )
    with pytest.raises(LeakageError, match="unWISE"):
        ln.assert_disjoint_from_prior_samples(
            [*fresh, locked.unwise_ids[-1]], locked.gate1_ids, locked.unwise_ids
        )
    with pytest.raises(SchemaValidationError, match="duplicate"):
        ln.assert_disjoint_from_prior_samples([fresh[0], fresh[0]], [], [])
    with pytest.raises(SchemaValidationError, match="decimal string"):
        ln.assert_disjoint_from_prior_samples([9000000000000000001], [], [])


# ------------------------------------------------------------------ statistics
def test_sigma_levels_follow_the_gate1_convention():
    assert ln.level_false_alarm(3) == hephaistos.RAYLEIGH_3SIGMA_FALSE_ALARM == 0.0027
    assert ln.level_false_alarm(4) == pytest.approx(2 * norm.sf(4))
    assert ln.level_false_alarm(5) == pytest.approx(2 * norm.sf(5))
    for k in ln.SIGMA_LEVELS:
        thr = ln.level_threshold(k)
        assert math.exp(-(thr**2) / 2) == pytest.approx(ln.level_false_alarm(k))
    assert ln.level_threshold(3) == pytest.approx(3.4393323, abs=1e-6)
    with pytest.raises(ValueError):
        ln.level_false_alarm(2)
    s = ln.sigma_stat(np.array([8.0, 20.0]))
    assert s.unit.is_equivalent(u.arcsec)
    assert s.to_value(u.arcsec) == pytest.approx(
        6.5 / (hephaistos.FWHM_PER_SIGMA * np.array([8, 20]))
    )
    with pytest.raises(ValueError):
        ln.sigma_stat(0.0)


def test_floor_statistics_counts_intervals_and_rayleigh_tails():
    rng = np.random.default_rng(np.random.SeedSequence([42, 1]))
    z = np.sqrt(-2.0 * np.log(rng.uniform(size=20_000)))  # exact unit-Rayleigh draws
    st = ln.floor_statistics(z)
    assert st["n_stars"] == 20_000 and st["ks_rayleigh_p_value"] > 0.01
    for k in ln.SIGMA_LEVELS:
        row, raw = st["screen"][str(k)], st["normalized_offset_tail"][str(k)]
        n_flag = int((z > ln.level_threshold(k)).sum())
        assert row["n_flagged"] == n_flag and row["rate"] == n_flag / 20_000
        assert row["clopper_pearson_95"] == list(hephaistos.clopper_pearson(n_flag, 20_000))
        assert row["expected_count_under_rayleigh"] == pytest.approx(
            20_000 * ln.level_false_alarm(k)
        )
        assert row["excess_ratio"] == pytest.approx(row["rate"] / row["nominal_false_alarm"])
        assert raw["rayleigh_expectation"] == pytest.approx(math.exp(-(k**2) / 2))
        assert raw["n_flagged"] == int((z > k).sum())
    # A Rayleigh sample sits near its nominal tail rates ...
    assert 0.5 < st["screen"]["3"]["excess_ratio"] < 1.6
    assert st["normalized_offset_tail"]["3"]["excess_ratio"] == pytest.approx(1.0, abs=0.25)
    q, e = st["normalized_offset_quantiles"], st["rayleigh_expected_quantiles"]
    assert set(q) == set(e) == {"p50", "p95", "p99", "p99p5", "max"}
    assert q["p99"] == pytest.approx(e["p99"], rel=0.05)
    assert e["p50"] == pytest.approx(hephaistos.RAYLEIGH_MEDIAN)
    # ... and a 1% contamination at z = 6 is a measured heavy tail at every level.
    heavy = ln.floor_statistics(np.concatenate([z[:19_800], np.full(200, 6.0)]))
    assert heavy["screen"]["5"]["n_flagged"] >= 200
    assert heavy["screen"]["5"]["excess_ratio"] > 1e4
    assert heavy["screen"]["3"]["binomial_p_at_least_k_given_nominal"] < 1e-20
    assert heavy["ks_rayleigh_p_value"] < st["ks_rayleigh_p_value"]
    with pytest.raises(ValueError):
        ln.floor_statistics(np.array([]))
    with pytest.raises(ValueError):
        ln.floor_statistics(np.array([1.0, -0.1]))


def test_zero_false_alarms_in_1000_stars_bounds_the_rate_below_0p4_percent():
    lo, hi = hephaistos.clopper_pearson(0, WISE_LARGE_N_MIN_WITHHELD)
    assert lo == 0.0 and hi < 0.004
    assert hephaistos.clopper_pearson(0, 77)[1] == pytest.approx(0.0468, abs=1e-4)  # Gate #1


def test_evaluation_reproduces_the_locked_gate1_withheld_numbers():
    """The kernel, run on the locked Gate #1 withheld half, returns the locked statistics."""
    rows, sys_locked, stored = _gate1_withheld()
    ev = ln.evaluate_large_n(rows, sys_locked * u.arcsec, seed=42, n_boot=50)
    f = ev["floors"]
    assert ev["n_withheld"] == 77 and set(f) == set(ln.FLOOR_ROLES)
    for name, key in (
        ("locked_gate1", "out_of_sample_false_alarm_at_calibrated_floor"),
        ("legacy_baseline", "false_alarm_at_legacy_baseline_floor"),
        ("zero_floor", "false_alarm_with_no_floor"),
    ):
        s3 = f[name]["screen"]["3"]
        assert s3["n_flagged"] == stored[key]["n_flagged"]
        assert s3["clopper_pearson_95"] == pytest.approx(stored[key]["clopper_pearson_95"])
        assert f[name]["ks_rayleigh_p_value"] == pytest.approx(stored[key]["ks_rayleigh_p_value"])
        assert f[name]["sigma_sys_arcsec"] == pytest.approx(stored[key]["sigma_sys_arcsec"])
    assert f["locked_gate1"]["screen"]["3"]["n_flagged"] == 0
    assert f["zero_floor"]["screen"]["3"]["n_flagged"] == 11
    assert f["locked_gate1"]["ks_rayleigh_p_value"] == pytest.approx(0.448, abs=1e-3)
    assert ev["outliers_above_3sigma_locked_floor"] == []


def test_the_locked_floor_is_an_input_and_fresh_estimators_are_diagnostics_only():
    rng = np.random.default_rng(np.random.SeedSequence([42, 2]))
    n, true_sys = 600, 0.70
    snr = rng.uniform(8.0, 20.0, n)
    scale = np.hypot(ln.sigma_stat(snr).to_value(u.arcsec), true_sys)
    r = scale * np.sqrt(-2.0 * np.log(rng.uniform(size=n)))
    controls = [
        {
            "gaia_dr3_source_id": str(9_000_000_000_000_000_000 + i),
            "patch_id": f"L{1 + i % 5:02d}",
            "offset_arcsec": float(r[i]),
            "w3snr": float(snr[i]),
        }
        for i in range(n)
    ]
    locked_floor = 0.4356 * u.arcsec
    ev = ln.evaluate_large_n(controls, locked_floor, seed=42, n_boot=40, n_centroid_diverged=2)
    floors = ev["floors"]
    # The evaluation floor is exactly the input, however badly it fits this sample.
    assert floors["locked_gate1"]["sigma_sys_arcsec"] == 0.4356
    assert floors["locked_gate1"]["out_of_sample"] is True
    assert floors["legacy_baseline"]["sigma_sys_arcsec"] == 0.5
    assert floors["zero_floor"]["sigma_sys_arcsec"] == 0.0
    fresh = ev["fresh_sigma_sys"]
    assert fresh["diagnostic_only"] is True and "never refitted" in fresh["note"]
    assert set(fresh["by_estimator_arcsec"]) == {"robust_median", "rayleigh_mle", "moment"}
    assert fresh["by_estimator_arcsec"]["robust_median"] == pytest.approx(true_sys, abs=0.08)
    assert floors["fresh_robust_median"]["out_of_sample"] is False
    assert "DIAGNOSTIC" in floors["fresh_robust_median"]["role"]
    # A floor that is too small shows up as excess false alarms and a failed KS test.
    assert floors["locked_gate1"]["screen"]["3"]["excess_ratio"] > 5
    assert floors["locked_gate1"]["ks_rayleigh_p_value"] < 1e-6
    assert floors["fresh_robust_median"]["ks_rayleigh_p_value"] > 0.01
    # Every 3-sigma star is listed, worst first, with its audit fields.
    out = ev["outliers_above_3sigma_locked_floor"]
    assert len(out) == floors["locked_gate1"]["screen"]["3"]["n_flagged"] > 0
    z = [o["normalized_offset_locked_floor"] for o in out]
    assert z == sorted(z, reverse=True) and min(z) > ln.level_threshold(3)
    assert all(3 in o["exceeds_sigma_levels"] and o["gaia_dr3_source_id"] for o in out)
    assert sum(p["n_flagged_3sigma_locked_floor"] for p in ev["per_patch"]) == len(out)
    # Diverged centroids are counted as flagged in the conservative rows only.
    cons = ev["centroid_diverged"]["locked_floor_conservative"]["3"]
    assert ev["centroid_diverged"]["n_stars"] == 2
    assert (cons["n_flagged"], cons["n_stars"]) == (len(out) + 2, n + 2)
    # Deterministic replay; a different seed changes only the bootstrap.
    assert (
        ln.evaluate_large_n(controls, locked_floor, seed=42, n_boot=40, n_centroid_diverged=2) == ev
    )
    other = ln.evaluate_large_n(controls, locked_floor, seed=43, n_boot=40, n_centroid_diverged=2)
    assert other["floors"] == floors and other["fresh_sigma_sys"]["bootstrap"] != fresh["bootstrap"]
    with pytest.raises(UnitValidationError):
        ln.evaluate_large_n(controls, 0.4356, seed=42)
    with pytest.raises(TypeError):
        ln.evaluate_large_n(controls, locked_floor, seed=None)
    with pytest.raises(SchemaValidationError, match="FWHM"):
        ln.evaluate_large_n(
            [{**controls[0], "sigma_stat_arcsec": 0.5}, *controls[1:]], locked_floor, seed=42
        )


# ------------------------------------------------------------------ measurement
def test_windowed_centroid_is_the_gate1_estimator_verbatim(gate1_script):
    rng = np.random.default_rng(np.random.SeedSequence([42, 3]))
    for _ in range(5):
        img, _ = ln.synthetic_atlas_cutout(
            rng, 150.0 * u.deg, 40.0 * u.deg, 12.0, rng.normal(0, 0.8, 2) * u.arcsec
        )
        x0, y0 = 22.0 + rng.uniform(-1, 1), 22.0 + rng.uniform(-1, 1)
        s_pix = 6.5 / hephaistos.FWHM_PER_SIGMA / 1.375
        assert ln.windowed_centroid(img, x0, y0, s_pix) == gate1_script.windowed_centroid(
            img, x0, y0, s_pix
        )
    assert ln.W3_FWHM.to_value(u.arcsec) == gate1_script.W3_FWHM_ARCSEC
    assert ln.ATLAS_PIXEL_SCALE.to_value(u.arcsec) == gate1_script.W3_PIXEL_ARCSEC
    assert gate1_script.ALLWISE_MEAN_EPOCH_YR == ln.ALLWISE_MEAN_EPOCH_YR


def test_measurement_recovers_an_injected_shift_and_refuses_bad_cutouts(monkeypatch):
    rng = np.random.default_rng(np.random.SeedSequence([42, 4]))
    ra, dec = 150.0 * u.deg, 40.0 * u.deg
    shift = np.array([1.5, -2.0]) * u.arcsec  # east, north
    img, wcs = ln.synthetic_atlas_cutout(rng, ra, dec, 500.0, shift)
    m = ln.measure_w3_centroid(img, wcs, ra, dec)
    assert m["offset_arcsec"] == pytest.approx(2.5, abs=0.05)
    east = (m["w3_centroid_ra_deg"] - 150.0) * math.cos(math.radians(40.0)) * 3600.0
    north = (m["w3_centroid_dec_deg"] - 40.0) * 3600.0
    assert (east, north) == pytest.approx((1.5, -2.0), abs=0.05)
    assert m["offset_position_angle_deg"] == pytest.approx(
        math.degrees(math.atan2(1.5, -2.0)) % 360, abs=1.5
    )
    assert m["offset_arcsec"] == pytest.approx(
        ln.separation_arcsec(150.0, 40.0, m["w3_centroid_ra_deg"], m["w3_centroid_dec_deg"])
    )
    with pytest.raises(UnitValidationError):
        ln.measure_w3_centroid(img, wcs, 150.0, 40.0)
    with pytest.raises(TypeError):
        ln.synthetic_atlas_cutout(None, ra, dec, 12.0, shift)

    def kind(image, w):
        with pytest.raises(ln.CentroidMeasurementError) as exc:
            ln.measure_w3_centroid(image, w, ra, dec)
        return exc.value.kind

    coarse = wcs.deepcopy()
    coarse.wcs.cd = np.asarray(wcs.wcs.cd) * 2.0  # 2.75 arcsec pixels: not an Atlas cutout
    assert kind(img, coarse) == "unusable_content"
    assert kind(img[:, :20], wcs) == "unusable_content"  # truncated at a tile edge
    holed = img.copy()
    holed[22, 22] = np.nan
    assert kind(holed, wcs) == "unusable_content"
    # A steep flux ramp drags the centroid to the cutout edge. It is still measured (a huge
    # offset, so it is flagged, never silently dropped): the estimator converges on the edge.
    ramp = np.exp(np.mgrid[0:45, 0:45][1].astype(float) / 1.5)
    assert ln.measure_w3_centroid(ramp, wcs, ra, dec)["offset_arcsec"] > 20.0
    # Should an estimate ever land outside the cutout it is reported as centroid_diverged,
    # which the campaign counts and treats as flagged in its conservative rows.
    monkeypatch.setattr(ln, "windowed_centroid", lambda *a, **k: (60.0, 22.0))
    assert kind(img, wcs) == "centroid_diverged"


def test_kernel_reproduces_the_locked_gate1_offsets_from_cached_real_cutouts(script):
    """On the real AllWISE Atlas cutouts Gate #2 cached, the kernel returns Gate #1's offsets.

    The cutouts live in the gitignored ``data/cache/wise_fits/`` (never fetched here), so
    this like-for-like check is skipped in a fresh clone.
    """
    cache = ROOT / "data" / "cache" / "wise_fits"
    files = sorted(cache.glob("*-w3-int-3_c60as.fits")) if cache.is_dir() else []
    if len(files) < 100:
        pytest.skip("Gate #2 cutout cache (gitignored) is not present")
    d = json.loads((ROOT / "data/calibrations/wise_sigma_sys_control.json").read_text("utf-8"))
    by_id = {f.name.split("_", 1)[0]: f for f in files}
    worst, n = 0.0, 0
    for c in d["controls"]:
        f = by_id.get(str(c["gaia_dr3_source_id"]))
        if f is None:
            continue
        control = {
            "gaia_ra_epoch_wise_deg": c["gaia_ra_epoch_allwise_deg"],
            "gaia_dec_epoch_wise_deg": c["gaia_dec_epoch_allwise_deg"],
        }
        m = script.measure(f.read_bytes(), control)  # the --fetch measurement path
        worst = max(worst, abs(m["offset_arcsec"] - c["offset_arcsec"]))
        assert c["sigma_stat_arcsec"] == pytest.approx(
            ln.sigma_stat(c["w3snr"]).to_value(u.arcsec), abs=1e-12
        )
        n += 1
    assert n >= 100 and worst < 1e-8, (n, worst)


# ---------------------------------------------------------------- information
def test_information_summary_keeps_prediction_and_realized_update_apart(graph):
    job = next(j for j in JOB_DEFINITIONS if j.job_id == "wise_independent_control_fields")
    registered = runners.eig_control_fields(graph, job.parameters)
    rates = {c.id: c.false_positive_rate for c in graph.surveys[IR].infrared.calibrations}
    assert ln.binomial_rate_eig_bits(200_000, rates) == pytest.approx(registered.bits, abs=1e-9)
    assert registered.bits == pytest.approx(1.058, abs=1e-3)
    info = ln.information_summary(
        1200, 0, gate1_n=77, gate1_flagged=0, calibration_rates=rates,
        predicted_n_control_stars=200_000,
    )  # fmt: skip
    assert info["predicted"]["eig_bits"] == pytest.approx(registered.bits, abs=1e-9)
    assert info["predicted"]["data_tier"] == "illustrative_calibration"
    same = info["same_definition_at_realized_n"]
    assert 0 < same["eig_bits"] < 0.05 and same["fraction_of_prediction"] < 0.05
    # The screen's nominal rate exceeds every calibration false-positive rate.
    assert info["commensurability"]["commensurable"] is False
    upd = info["screen_false_alarm_update"]
    assert (upd["prior"]["a"], upd["prior"]["b"]) == (0.5, 77.5)
    assert (upd["posterior"]["a"], upd["posterior"]["b"]) == (0.5, 1277.5)
    assert upd["posterior"]["upper_95"] < upd["prior"]["upper_95"]
    assert upd["realized_information_bits"] > 0
    # No new data, no information: KL(prior || prior) = 0.
    none = ln._beta_kl_bits(0.5, 77.5, 0.5, 77.5)
    assert none == pytest.approx(0.0, abs=1e-12)
    many = ln.information_summary(
        1200, 30, gate1_n=77, gate1_flagged=0, calibration_rates=rates,
        predicted_n_control_stars=200_000,
    )["screen_false_alarm_update"]  # fmt: skip
    assert many["posterior_probability_rate_exceeds_nominal"] > 0.999
    assert many["realized_information_bits"] > upd["realized_information_bits"]
    with pytest.raises(ValueError):
        ln.information_summary(
            10, 11, gate1_n=77, gate1_flagged=0, calibration_rates=rates,
            predicted_n_control_stars=200_000,
        )  # fmt: skip


# ------------------------------------------------------- synthetic rehearsal
def test_rehearsal_is_a_strictly_withheld_synthetic_sample(script, receipt, locked):
    assert receipt["status"] == "ok" and receipt["data_tier"] == "synthetic_proxy"
    controls = receipt["sample"]["controls"]
    assert len(controls) == 60 * 18 >= WISE_LARGE_N_MIN_WITHHELD
    assert {c["split"] for c in controls} == {"withheld"}
    assert all(int(c["gaia_dr3_source_id"]) >= script.SYNTHETIC_ID_BASE for c in controls)
    counts = receipt["sample"]["cut_counts_total"]
    assert counts["selected_controls"] == 1080
    # The four decoys per patch each fail exactly one cut.
    assert counts["joined_candidates"] - counts["after_ruwe_cut"] == 60
    assert counts["after_ruwe_cut"] - counts["after_cc_flags_0000"] == 60
    assert counts["after_cc_flags_0000"] - counts["after_ext_flg_0"] == 60
    # The neighbour decoy is rejected when examined, or never reached once the cap is full.
    assert (
        counts["rejected_gaia_neighbour_within_isolation"] + counts["unexamined_candidates"] == 60
    )
    assert counts["after_prior_sample_exclusion"] == counts["after_hephaistos_exclusion"]
    ev = receipt["evaluation"]
    assert ev["floors"]["locked_gate1"]["sigma_sys_arcsec"] == locked.sigma_sys.to_value(u.arcsec)
    # The three stars displaced by 3 arcsec head the outlier table.
    out = ev["outliers_above_3sigma_locked_floor"]
    assert len(out) >= script.REHEARSAL_N_OUTLIERS
    assert all(o["offset_arcsec"] > 2.0 for o in out[:3])
    assert all(5 in o["exceeds_sigma_levels"] for o in out[:3])
    assert receipt["fetch"]["n_failed"] == 0 and receipt["fetch"]["n_patch_failures"] == 0
    assert receipt["locked_artifacts_verified"] == LOCKED == script.LOCKED_ARTIFACTS
    assert receipt["sample"]["selection"]["disjointness"]["n_shared_with_gate1"] == 0
    assert receipt["sample"]["selection"]["disjointness"]["n_shared_with_unwise"] == 0


def test_rehearsal_payload_validates_and_recomputes_offline(doc, locked):
    model = WiseLargeNFalseAlarmFile.model_validate(doc)
    assert model.data_tier == "synthetic_proxy" and model.n_withheld == 1080
    assert model.locked_sigma_sys_sha256 == model.disjoint_from_gate1_sha256
    assert model.locked_sigma_sys_sha256 == LOCKED["data/calibrations/wise_sigma_sys_control.json"]
    assert (
        model.disjoint_from_unwise_sha256
        == (LOCKED["data/calibrations/unwise_w3_gate_withheld.json"])
    )
    assert len(large_n_bytes(doc)) < WISE_LARGE_N_MAX_BYTES
    detail = verify_large_n(doc, model, locked.calibration, locked.unwise)
    assert "1080 withheld controls in 60 patches" in detail and "never refitted" in detail
    assert "0 of 1080 ids among the 154 Gate #1 or the 252 unWISE controls" in detail
    got = ln.recompute_large_n(doc)
    assert got["max_offset_separation_residual_arcsec"] < 1e-9
    assert (
        got["evaluation"]["floors"]["locked_gate1"]["screen"]
        == (doc["evaluation"]["floors"]["locked_gate1"]["screen"])
    )


def test_every_gaia_id_in_the_artifact_is_a_string(doc):
    """Ruling v0.2.1-R4: a Gaia DR3 id is a decimal JSON string wherever it appears."""

    def walk(obj, key=None):
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield from walk(v, k)
        elif isinstance(obj, list):
            for v in obj:
                yield from walk(v, key)
        else:
            yield key, obj

    ids = [v for k, v in walk(doc) if k == "gaia_dr3_source_id"]
    assert len(ids) >= 1080 and all(isinstance(v, str) and v.isdigit() for v in ids)
    assert all(not isinstance(v, int) or abs(v) < 2**53 for _, v in walk(doc))
    as_int = copy.deepcopy(doc)
    as_int["sample"]["controls"][0]["gaia_dr3_source_id"] = int(ids[0])
    with pytest.raises(ValidationError):
        WiseLargeNFalseAlarmFile.model_validate(_reseal(as_int))


def test_schema_refuses_a_refitted_floor_and_broken_provenance(doc):
    def bad(mutate, exc, match=None):
        d = copy.deepcopy(doc)
        mutate(d)
        with pytest.raises(exc, match=match):
            WiseLargeNFalseAlarmFile.model_validate(_reseal(d))

    fresh = doc["evaluation"]["floors"]["fresh_robust_median"]["sigma_sys_arcsec"]

    def refit(d):
        d["evaluation"]["floors"]["locked_gate1"]["sigma_sys_arcsec"] = fresh

    bad(refit, LeakageError, "refitted")
    bad(lambda d: d.update(disjoint_from_unwise_sha256="0" * 64), ProvenanceError, "unWISE")
    bad(lambda d: d.update(disjoint_from_gate1_sha256="0" * 64), ProvenanceError)
    bad(lambda d: d.update(locked_sigma_sys_sha256="zz"), ProvenanceError, "64-hex")
    bad(lambda d: d["sample"]["controls"][0].update(split="calibration"), ValidationError)
    bad(lambda d: d["sample"]["controls"][0].update(ruwe=1.5), ValidationError)
    bad(lambda d: d["sample"]["controls"][0].update(b_deg=10.0), SchemaValidationError, "patch")
    bad(lambda d: d["sample"]["patches"][0].update(b_deg=31.0), SchemaValidationError, r"\|b\|")
    bad(
        lambda d: d["sample"]["patches"][0].update(nearest_gate1_patch_separation_deg=3.0),
        LeakageError,
        "Gate #1",
    )
    bad(
        lambda d: d["sample"]["patches"][0].update(nearest_unwise_patch_separation_deg=3.0),
        LeakageError,
        "unWISE",
    )
    bad(lambda d: d["evaluation"]["floors"].pop("zero_floor"), SchemaValidationError)
    bad(lambda d: d["evaluation"].update(n_withheld=7), SchemaValidationError)
    # A reproduced_archive file needs a clean commit, its receipt and >= 1000 controls.
    bad(
        lambda d: d.update(data_tier="reproduced_archive", code_git_sha="dirty"),
        ProvenanceError,
        "clean",
    )

    def clean_no_receipt(d):
        sha = "a" * 40
        d.update(data_tier="reproduced_archive", code_git_sha=sha)
        for c in d["sample"]["controls"]:
            c["cutout_code_git_sha"] = sha
        for p in d["sample"]["patches"]:
            p["catalog_code_git_sha"] = sha

    bad(clean_no_receipt, ProvenanceError, "source_receipt")


def test_offline_recompute_catches_resealed_tampering(doc, locked):
    def tampered(mutate, exc, match=None):
        d = copy.deepcopy(doc)
        mutate(d)
        d = _reseal(d)
        model = WiseLargeNFalseAlarmFile.model_validate(d)
        with pytest.raises(exc, match=match):
            verify_large_n(d, model, locked.calibration, locked.unwise)

    c0 = doc["sample"]["controls"][0]
    # An offset edited without its positions; an offset and position edited without the stats.
    tampered(lambda d: d["sample"]["controls"][0].update(offset_arcsec=9.0), ProvenanceError)
    tampered(
        lambda d: d["evaluation"]["floors"]["locked_gate1"]["screen"]["3"].update(n_flagged=0),
        ProvenanceError,
        "evaluation",
    )
    tampered(
        lambda d: d["evaluation"]["outliers_above_3sigma_locked_floor"].pop(0),
        ProvenanceError,
    )
    tampered(
        lambda d: d["information"]["screen_false_alarm_update"].update(
            realized_information_bits=5.0
        ),
        ProvenanceError,
        "information",
    )
    tampered(
        lambda d: d["sample"]["controls"][0].update(gaia_dr3_source_id=locked.gate1_ids[0]),
        LeakageError,
        "Gate #1",
    )
    tampered(
        lambda d: d["sample"]["controls"][0].update(gaia_dr3_source_id=locked.unwise_ids[0]),
        LeakageError,
        "unWISE",
    )
    tampered(
        lambda d: d["sample"]["patches"][0].update(nearest_gate1_patch_id="P99"),
        ProvenanceError,
        "misrecorded",
    )
    assert c0["sigma_stat_arcsec"] == pytest.approx(
        ln.sigma_stat(c0["w3snr"]).to_value(u.arcsec), abs=1e-12
    )

    def other_floor(d):  # a floor that is not the locked Gate #1 number, applied consistently
        d["locked_inputs"]["sigma_sys_arcsec"] = 0.5
        d["evaluation"]["floors"]["locked_gate1"]["sigma_sys_arcsec"] = 0.5

    tampered(other_floor, LeakageError, "never be refitted")


# ----------------------------------------------------------- promotion refusals
def _write(tmp_path, name, rec):
    p = tmp_path / name
    p.write_text(json.dumps(rec), encoding="utf-8")
    return p


def test_promote_refuses_dirty_synthetic_undersized_or_leaked_receipts(
    script, receipt, locked, tmp_path, capsys
):
    out = tmp_path / "promoted.json"
    clean = script._as_archive(receipt)
    dirty = copy.deepcopy(clean)
    dirty["sample"]["controls"][5]["cutout_code_git_sha"] = "dirty"
    head_dirty = {**copy.deepcopy(clean), "code_git_sha": "dirty"}
    small = copy.deepcopy(clean)
    small["sample"]["controls"] = small["sample"]["controls"][:999]
    incomplete = {**copy.deepcopy(clean), "status": "incomplete"}
    failed_patch = {**copy.deepcopy(clean), "patch_failures": [{"patch_id": "L07"}]}
    stale = {**copy.deepcopy(clean), "locked_artifacts_verified": {"x": "y"}}
    leak_g1, leak_un = copy.deepcopy(clean), copy.deepcopy(clean)
    leak_g1["sample"]["controls"][0]["gaia_dr3_source_id"] = locked.gate1_ids[0]
    leak_un["sample"]["controls"][0]["gaia_dr3_source_id"] = locked.unwise_ids[0]
    cases = (
        ("synthetic", receipt, "synthetic rehearsal payload can never be promoted"),
        ("dirty_cutout", dirty, "not built from a clean commit"),
        ("dirty_head", head_dirty, "not built from a clean commit"),
        ("undersized", small, "undersized sample: n_withheld = 999"),
        ("incomplete", incomplete, "receipt status 'incomplete'"),
        ("failed_patch", failed_patch, "patch failure"),
        ("stale_locks", stale, "five locked artifacts"),
        ("leak_gate1", leak_g1, "leakage violation: LeakageError"),
        ("leak_unwise", leak_un, "leakage violation: LeakageError"),
    )
    for name, rec, message in cases:
        assert script.promote(_write(tmp_path, f"{name}.json", rec), out) == 1, name
        assert message in capsys.readouterr().err, name
        assert not out.exists(), name
    # The refusals reported by the dry run are the same ones.
    assert all(ok for *_, ok in script.refusal_cases(receipt, locked))
    assert all(ok for _, ok in script.leakage_guards(receipt, locked))


def test_promote_writes_a_sealed_artifact_and_prints_the_pin(script, receipt, tmp_path, capsys):
    """Positive control: the same payload relabelled as a clean archive run IS promotable,
    so every refusal above is caused by the property it names. Written to tmp_path only."""
    out = tmp_path / "wise_large_n_false_alarm.json"
    path = _write(tmp_path, "clean.json", script._as_archive(receipt))
    assert script.promote(path, out) == 0
    printed = capsys.readouterr().out
    raw = out.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    assert f'large_n_control_path: "{WISE_LARGE_N_PATH}"' in printed
    assert f'large_n_control_sha256: "{sha}"' in printed
    assert len(raw) < WISE_LARGE_N_MAX_BYTES and raw.endswith(b"\n")
    d = json.loads(raw)
    model = WiseLargeNFalseAlarmFile.model_validate(d)
    assert model.data_tier == "reproduced_archive" and model.source_receipt is not None
    assert model.source_receipt.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert seal_large_n(d)["content_sha256"] == d["content_sha256"]
    assert not (ROOT / WISE_LARGE_N_PATH).exists() or (
        hashlib.sha256((ROOT / WISE_LARGE_N_PATH).read_bytes()).hexdigest() != sha
    )


# ------------------------------------------------------------ cache & resume
class _FailingCutouts:
    def __init__(self, inner, script):
        self._inner, self._script = inner, script
        self.data_tier, self.label, self.log = inner.data_tier, inner.label, inner.log

    def candidates(self, patch, args):
        return self._inner.candidates(patch, args)

    def n_neighbours(self, row, radius):
        return self._inner.n_neighbours(row, radius)

    def cutout(self, control):
        raise self._script.LiveFetchError("irsa.ipac.caltech.edu: HTTP 503: maintenance")


def _small(script, args, **changes):
    base = {"n_patches": 24, "per_patch_cap": 2, "n_boot": 20, "min_controls": 10}
    return argparse_copy(args, max_patches=None, max_new_cutouts=None, **{**base, **changes})


def test_cached_patches_and_cutouts_are_reused_and_the_protocol_is_immutable(script, args, locked):
    small = _small(script, args)
    cache = script.Cache(None)
    git = ("0" * 40, "0" * 40)
    first = script.run_campaign(
        script.SyntheticArchive(42, 2, locked.sigma_sys), cache, locked, small, git
    )
    assert first["status"] == "ok" and first["fetch"]["n_measured"] == 48
    kinds = [e["kind"] for e in cache.manifest.values()]
    assert (kinds.count("patch"), kinds.count("cutout"), kinds.count("protocol")) == (24, 48, 1)
    # A resumed run sends no catalog query and fetches no cutout.
    resumed_archive = _FailingCutouts(script.SyntheticArchive(42, 2, locked.sigma_sys), script)
    resumed = script.run_campaign(resumed_archive, cache, locked, small, git)
    assert resumed_archive.log == []
    assert resumed["evaluation"] == first["evaluation"]
    assert resumed["sample"]["controls"] == first["sample"]["controls"]
    # A different protocol over the same cache is refused, never silently redrawn.
    with pytest.raises(ProvenanceError, match="different protocol"):
        script.run_campaign(
            script.SyntheticArchive(42, 2, locked.sigma_sys),
            cache,
            locked,
            _small(script, args, per_patch_cap=3),
            git,
        )
    # A cached cutout whose bytes changed is not trusted.
    name = next(n for n, e in cache.manifest.items() if e["kind"] == "cutout")
    cache._mem[name] = cache._mem[name] + b"x"
    assert cache.get(name) is None
    with pytest.raises(ProvenanceError, match="immutable"):
        cache.put_json(script.PROTOCOL_NAME, {}, {"kind": "protocol"})


def test_three_consecutive_failures_open_the_circuit_breaker(script, args, locked):
    small = _small(script, args)
    archive = _FailingCutouts(script.SyntheticArchive(42, 2, locked.sigma_sys), script)
    rec = script.run_campaign(archive, script.Cache(None), locked, small, ("0" * 40, "0" * 40))
    kinds = [f["kind"] for f in rec["fetch"]["failures"]]
    assert kinds.count("transport") == script.MAX_CONSECUTIVE_FAILURES == 3
    assert kinds.count("not_attempted") == 48 - 3
    assert rec["status"] == "incomplete" and rec["evaluation"] is None
    assert any("status" in p for p in script.promotion_problems(rec))
    # A smoke test (--max-patches) is incomplete by construction and cannot be promoted.
    smoke = script.run_campaign(
        script.SyntheticArchive(42, 2, locked.sigma_sys),
        script.Cache(None),
        locked,
        argparse_copy(small, max_patches=3),
        ("0" * 40, "0" * 40),
    )
    assert smoke["status"] == "incomplete" and smoke["n_patches_done"] == 3
    assert smoke["n_patches_planned"] == 24


# --------------------------------------------------------- live code path, offline
def test_no_network_outside_fetch_and_no_fetch_from_a_dirty_tree(script, monkeypatch, capsys):
    with pytest.raises(script.LiveFetchError, match="outside --fetch"):
        script._http(script.IBE_ATLAS + "00/0000/0000m016_ac51/0000m016_ac51-w3-int-3.fits")
    monkeypatch.setattr(script, "_NETWORK_ALLOWED", True)
    with pytest.raises(script.LiveFetchError, match="non-allowlisted"):
        script._http("https://example.org/cutout.fits")  # refused before any socket is opened
    monkeypatch.setattr(script, "_NETWORK_ALLOWED", False)
    monkeypatch.setattr(script, "git_state", lambda root: ("dirty", "abc"))
    assert script.main(["--fetch"]) == 2
    assert "Refusing a live fetch from a dirty git tree" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        script.main([])  # a mode is required
    with pytest.raises(SystemExit):
        script.main(["--dry-run", "--fetch"])  # and only one


def test_declared_build_sha_cannot_pass_the_clean_commit_gate(script, monkeypatch, capsys):
    """Ruling v0.2.3-R6: in a git-less tree, $FERMI_DESK_GIT_SHA does not unlock a live fetch."""
    import fermi_desk.inference.engine as engine

    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(engine.subprocess, "run", no_git)
    monkeypatch.setenv(engine.GIT_SHA_ENV, "0123456789abcdef0123456789abcdef01234567")
    assert engine.declared_git_sha() is not None  # a valid declaration is present ...
    assert script.git_state(script.ROOT) == ("unknown", "unknown")  # ... and is ignored
    assert script.main(["--fetch"]) == 2
    assert "Refusing a live fetch from a unknown git tree" in capsys.readouterr().err


def test_atlas_cutout_url_reproduces_every_locked_gate1_url(script):
    """The tile path derived from coadd_id equals all 154 URLs IRSA SIA gave Gate #1."""
    d = json.loads((ROOT / "data/calibrations/wise_sigma_sys_control.json").read_text("utf-8"))
    for c in d["controls"]:
        coadd = c["image"].rsplit("/", 1)[1].removesuffix("-w3-int-3.fits")
        url = script.cutout_url(coadd, 10.5, -20.25)
        assert url == c["image"] + "?center=10.5,-20.25&size=60arcsec&gzip=false"
        assert url.startswith(script.ALLOWED_URL_PREFIXES)
    for bad in (None, "", "2017m409", "2017m409_ab41", "../../etc_ac51"):
        with pytest.raises(script.LiveFetchError, match="coadd_id"):
            script.cutout_url(bad, 1.0, 2.0)


def test_live_catalog_code_path_parses_canned_tap_replies_offline(script, args, monkeypatch):
    """The --fetch catalog stage on canned CSV replies: no socket is ever opened."""
    big = "6138023116601198720"  # > 2^53: must survive the CSV round trip as text
    gaia_csv = "\n".join(
        [
            "source_id,ra,dec,l,b,pmra,pmdec,ref_epoch,parallax,parallax_over_error,bp_rp,"
            "phot_g_mean_mag,ruwe,original_ext_source_id",
            f"{big},200.5,41.25,100.0,45.5,-120.0,60.0,2016.0,8.5,90.0,2.4,13.9,1.02,"
            "J132200.00+411500.0",
            "4611686018427387904,200.6,41.30,100.1,45.6,,,2016.0,5.5,40.0,2.0,14.5,1.10,"
            "J132224.00+411800.0",
            "",
        ]
    )
    wise_csv = "\n".join(
        [
            "designation,ra,dec,w1mpro,w2mpro,w3snr,w3mpro,w3sigmpro,w3rchi2,cc_flags,ext_flg,"
            "nb,na,ph_qual,coadd_id",
            "J132200.00+411500.0,200.5001,41.2501,9.8,9.7,11.5,10.9,0.09,,0000,0,1,0,AAAB,"
            "2006p408_ac51",
            "J999999.99+999999.9,10.0,10.0,9.0,9.0,9.0,11.0,0.1,1.0,0000,0,1,0,AAAB,0100p106_ac51",
            "",
        ]
    )
    neighbours_csv = "\n".join(["source_id,phot_g_mean_mag", f"{big},13.9", "77,19.5", ""])
    sent = []

    def fake_http(url, data=None, timeout=300, tries=3):
        sent.append((url, data))
        if url.startswith(script.IBE_ATLAS):
            return b"SIMPLE-fits-bytes"
        query = data.decode()
        if url == script.IRSA_TAP:
            return wise_csv.encode()
        return (neighbours_csv if "phot_g_mean_mag+FROM" in query else gaia_csv).encode()

    monkeypatch.setattr(script, "_http", fake_http)
    archive = script.LiveArchive(0.0, script.Clock())
    patch = {"patch_id": "L01", "ra_deg": 200.5, "dec_deg": 41.25, "radius_deg": 2.0}
    rows, meta = archive.candidates(patch, args)
    assert meta == {"gaia_m_dwarfs_in_cone": 2, "allwise_w3_band_rows_in_cone": 2}
    assert len(rows) == 1  # inner join on the AllWISE designation
    row = rows[0]
    assert row["gaia_dr3_source_id"] == big and row["allwise"] == "J132200.00+411500.0"
    assert (row["cc_flags"], row["ext_flg"], row["coadd_id"]) == ("0000", 0, "2006p408_ac51")
    assert (row["w1mpro"], row["w3rchi2"], row["nb"], row["na"]) == (9.8, None, 1, 0)
    assert (row["ra_allwise_deg"], row["dec_allwise_deg"]) == (200.5001, 41.2501)
    assert archive.n_neighbours(row, 15.0 * u.arcsec) == 1  # one OTHER Gaia source in the cone
    ra, dec = script.propagate(row)  # back to epoch 2010.5 with the proper motion
    assert dec == pytest.approx(41.25 - 60.0 * 5.5 / 3.6e6)
    assert ra > 200.5  # negative pmra, propagated backwards
    control = {**row, "gaia_ra_epoch_wise_deg": ra, "gaia_dec_epoch_wise_deg": dec}
    data, url = archive.cutout(control)
    assert data == b"SIMPLE-fits-bytes" and url == script.cutout_url("2006p408_ac51", ra, dec)
    assert "/p3am_cdd/20/2006/2006p408_ac51/2006p408_ac51-w3-int-3.fits?center=" in url
    assert [q["role"] for q in archive.log] == ["gaia_m_dwarfs", "allwise_w3_band", "isolation"]
    assert sent[0][0] == script.ARI_TAP and b"allwise_best_neighbour" in sent[0][1]
    assert sent[1][0] == script.IRSA_TAP and b"coadd_id" in sent[1][1]
    assert all(u_.startswith(script.ALLOWED_URL_PREFIXES) for u_, _ in sent)
    # The WHERE clauses are the Gate #1 ones; only audit columns were added to the SELECT.


def test_adql_matches_gate1_selection(script, gate1_script):
    assert script.GAIA_ADQL == gate1_script.GAIA_ADQL
    assert script.ISOLATION_ADQL == gate1_script.ISOLATION_ADQL
    assert script.ALLWISE_ADQL.split(" FROM ")[1] == gate1_script.IRSA_ADQL.split(" FROM ")[1]
    for column in ("w3snr", "cc_flags", "ext_flg", "coadd_id", "w3rchi2", "w1mpro"):
        assert column in script.ALLWISE_ADQL.split(" FROM ")[0]


def test_locked_artifact_drift_is_a_provenance_error(script, data_copy):
    script.load_locked(data_copy)  # the copy is pristine
    target = data_copy / "data/calibrations/unwise_w3_gate_withheld.json"
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(ProvenanceError, match="locked artifact"):
        script.load_locked(data_copy)


# ------------------------------------------------------------ schema & validate
def test_schema_constants_match_the_kernel():
    assert ln.MIN_WITHHELD == WISE_LARGE_N_MIN_WITHHELD == 1000
    assert ln.MIN_PATCHES == WISE_LARGE_N_MIN_PATCHES == 24
    assert ln.MIN_ABS_B.to_value(u.deg) == WISE_LARGE_N_MIN_ABS_B_DEG == 30.0
    assert ln.MIN_PRIOR_SEPARATION.to_value(u.deg) == WISE_LARGE_N_MIN_PRIOR_SEPARATION_DEG
    assert ln.MIN_PATCH_SEPARATION.to_value(u.deg) == WISE_LARGE_N_MIN_PATCH_SEPARATION_DEG
    assert WISE_LARGE_N_PATH == "data/calibrations/wise_large_n_false_alarm.json"


def test_survey_pin_fields_are_optional_and_checked(graph):
    ir = graph.surveys[IR].infrared
    base = ir.model_dump()
    base.update(large_n_control_path=None, large_n_control_sha256=None)
    InfraredSpec.model_validate(base)  # unpinned is valid
    InfraredSpec.model_validate(
        {**base, "large_n_control_path": WISE_LARGE_N_PATH, "large_n_control_sha256": "a" * 64}
    )
    with pytest.raises(ProvenanceError, match="together"):
        InfraredSpec.model_validate({**base, "large_n_control_path": WISE_LARGE_N_PATH})
    with pytest.raises(ProvenanceError, match="64-hex"):
        InfraredSpec.model_validate(
            {**base, "large_n_control_path": WISE_LARGE_N_PATH, "large_n_control_sha256": "abc"}
        )
    with pytest.raises(ProvenanceError, match="unWISE"):
        InfraredSpec.model_validate(
            {
                **base,
                "large_n_control_path": WISE_LARGE_N_PATH,
                "large_n_control_sha256": "a" * 64,
                "unwise_gate_path": None,
                "unwise_gate_sha256": None,
            }
        )


def _check(root, name="large_n_wise_promotion"):
    (res,) = [r for r in run_validation(root) if r.name == name]
    return res


def _pin(data_copy, sha):
    path = data_copy / SURVEY_YAML
    survey = yaml.safe_load(path.read_text("utf-8"))
    survey["infrared"]["large_n_control_path"] = WISE_LARGE_N_PATH
    survey["infrared"]["large_n_control_sha256"] = sha
    path.write_text(yaml.safe_dump(survey, sort_keys=False), "utf-8")


def test_validate_passes_unpinned_and_enforces_everything_once_pinned(
    script, receipt, data_copy, tmp_path
):
    # Start from an unpinned tree, whatever the repository currently pins.
    path = data_copy / SURVEY_YAML
    survey = yaml.safe_load(path.read_text("utf-8"))
    survey["infrared"].pop("large_n_control_path", None)
    survey["infrared"].pop("large_n_control_sha256", None)
    path.write_text(yaml.safe_dump(survey, sort_keys=False), "utf-8")
    target = data_copy / WISE_LARGE_N_PATH
    target.unlink(missing_ok=True)
    res = _check(data_copy)
    assert res.ok and "not promoted yet - belongs to Phase 1" in res.detail
    assert "n_withheld >= 1000" in res.detail

    # An artifact on disk that no survey pins is a provenance error.
    promoted = tmp_path / "promoted.json"
    assert (
        script.promote(_write(tmp_path, "clean.json", script._as_archive(receipt)), promoted) == 0
    )
    raw = promoted.read_bytes()
    target.write_bytes(raw)
    res = _check(data_copy)
    assert not res.ok and "no survey pins" in res.detail

    # Pinned: SHA-256, schema, disjointness and the recomputation all run and pass.
    _pin(data_copy, hashlib.sha256(raw).hexdigest())
    res = _check(data_copy)
    assert res.ok, res.detail
    assert "1080 withheld controls in 60 patches" in res.detail
    assert "0 of 1080 ids among the 154 Gate #1 or the 252 unWISE controls" in res.detail
    graph = load_factor_graph(data_copy)
    from fermi_desk.registry import load_large_n

    loaded = load_large_n(graph.surveys[IR], data_copy)
    summary = loaded.summary()
    assert summary["n_withheld"] == 1080 and summary["n_patches"] == 60
    assert summary["n_shared_with_gate1"] == summary["n_shared_with_unwise"] == 0
    assert summary["min_cone_abs_b_deg"] > 30.0

    # A changed byte breaks the pin; a re-pinned tampered file fails the recomputation.
    target.write_bytes(raw + b"\n")
    res = _check(data_copy)
    assert not res.ok and "sha256" in res.detail
    d = json.loads(raw)
    d["evaluation"]["floors"]["locked_gate1"]["screen"]["3"]["n_flagged"] = 0
    forged = large_n_bytes(seal_large_n(d))
    target.write_bytes(forged)
    _pin(data_copy, hashlib.sha256(forged).hexdigest())
    res = _check(data_copy)
    assert not res.ok and "ProvenanceError" in res.detail

    # A leaked Gate #1 star, re-sealed and re-pinned, is a LeakageError.
    d = json.loads(raw)
    gate1 = json.loads((ROOT / "data/calibrations/wise_sigma_sys_control.json").read_text("utf-8"))
    d["sample"]["controls"][0]["gaia_dr3_source_id"] = str(
        gate1["controls"][0]["gaia_dr3_source_id"]
    )
    leaked = large_n_bytes(seal_large_n(d))
    target.write_bytes(leaked)
    _pin(data_copy, hashlib.sha256(leaked).hexdigest())
    res = _check(data_copy)
    assert not res.ok and "LeakageError" in res.detail

    # A synthetic payload can never be pinned.
    synthetic = large_n_bytes(script.artifact_doc(receipt, None))
    target.write_bytes(synthetic)
    _pin(data_copy, hashlib.sha256(synthetic).hexdigest())
    res = _check(data_copy)
    assert not res.ok and "can never be pinned" in res.detail


def test_validate_runs_the_large_n_check_on_the_repository():
    res = _check(ROOT)
    assert res.ok, res.detail
    try:
        run_validation(ROOT)
    except FermiDeskError as exc:  # pragma: no cover - run_validation never raises
        pytest.fail(str(exc))


@slow
def test_dry_run_cli_rehearses_end_to_end_offline_and_writes_nothing(script, capsys):
    cache_before = script.CACHE_DIR.exists()
    artifact_before = (ROOT / WISE_LARGE_N_PATH).exists()
    assert script.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN OK: zero outbound network requests, no files written." in out
    assert out.count("LeakageError guard") == 5 and "NOT RAISED" not in out
    assert out.count("--promote-from refuses") == 5 and "NOT REFUSED" not in out
    for sha in LOCKED.values():
        assert sha in out
    assert "allwise_p3as_psd" in out and "gaiadr3.allwise_best_neighbour" in out
    assert script.CACHE_DIR.exists() == cache_before
    assert (ROOT / WISE_LARGE_N_PATH).exists() == artifact_before
