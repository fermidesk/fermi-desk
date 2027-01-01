"""v0.3.0c (P1-A): mission registry, the two pilot mission specs, the pure mission
arithmetic, the Mission 1 runner, ``fermi-desk submit`` and ``stamp-assignment``.

100% offline. The committed specs under ``data/missions/`` are read as they are; every
executed grid is the two-cell ``fast_grid_spec_doc`` (``synthetic_proxy`` sizes), every
archive row, star and witness is synthetic, and the only real external data are the two
historical drand quicknet pulses pinned as golden vectors.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import shutil
from dataclasses import replace
from pathlib import Path

import astropy.units as u
import pytest
from astropy.coordinates import SkyCoord
from scipy.stats import beta
from typer.testing import CliRunner

from conftest import ROOT, NetworkBlockedError, assert_toolchain_digest
from fermi_desk.cli import app
from fermi_desk.errors import (
    IntakeSchemaError,
    LeakageError,
    MissionRegistryError,
    ProvenanceError,
    QueueStateError,
    SchemaValidationError,
    SubmissionError,
    UnitValidationError,
    WitnessVerificationError,
)
from fermi_desk.inference.engine import RunConfig, canonical_sha256, score_hypotheses
from fermi_desk.intake import mission_math, stamp
from fermi_desk.intake import submit as assembly
from fermi_desk.intake.artifact_validator import validate_artifact_dir
from fermi_desk.intake.missions import (
    Mission,
    check_pinned_artifacts,
    load_mission,
    load_missions,
    parse_mission,
)
from fermi_desk.intake.receipt import read_public_key_file
from fermi_desk.intake.schemas import Phase0MissionSpec
from fermi_desk.models import wise_low_latitude as wl
from fermi_desk.queue import runners
from fermi_desk.queue.store import (
    JOB_DEFINITIONS,
    JobStore,
    compute_job_diagnostic,
    compute_job_eig,
    execute_job,
    job_parameters,
)
from fermi_desk.registry import (
    CITATION_CONCEPT_DOI,
    gate1_prior_patches,
    large_n_prior_patches,
    load_factor_graph,
    load_large_n,
    load_sigma_sys_calibration,
    load_unwise_gate,
    run_validation,
    unwise_prior_patches,
)
from v03_git_helpers import commit_files, git
from v03_helpers import (
    CREATED_AT_FOR_ROUND_42,
    CROWDING_JOB,
    PRIOR_GRID_JOB,
    ROUND_1_RANDOMNESS,
    ROUND_1_SIGNATURE,
    ROUND_42_RANDOMNESS,
    ROUND_42_SIGNATURE,
    dumps,
    fast_grid_spec_doc,
    sha256_hex,
    spec_doc,
    write_mission,
)

LOCKED = {
    "data/catalogs/bl_692_targets.csv": (
        "c299d61df3cd5f7eb9f2a28111fbcb1ae0c375a1dc7f219b2e86fdb005716ee2"
    ),
    "data/catalogs/bl_gbt_lband_background_summary.json": (
        "eb43b118ab4d0258d9fe20474b73d187cb62a98018b20790b4112f875b0018a9"
    ),
    "data/calibrations/wise_sigma_sys_control.json": (
        "2da2a234ee0ccb07fb571431f5f178e362ff4d9d4f96d4ee878b921916127b7a"
    ),
    "data/calibrations/unwise_w3_gate_withheld.json": (
        "b49e997054726bcfebd5b7ba5ca255a4071c3627af9ce7f871eee2799302f238"
    ),
    "data/calibrations/wise_large_n_false_alarm.json": (
        "dd4f1b35d89435e23f34354e67b37b8d6674d0dd91162f9d87b14443d31ca7a0"
    ),
}
PAIR = ("frequent_slow_expanders", "rare_fast_expanders")


def _file_sha(rel: str) -> str:
    return hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def missions() -> dict[str, Mission]:
    return load_missions(ROOT)


# ======================================================== locked artifacts are untouched
@pytest.mark.parametrize("rel", sorted(LOCKED))
def test_locked_empirical_artifacts_are_byte_identical(rel):
    assert _file_sha(rel) == LOCKED[rel]


def test_gate2_artifact_keeps_its_pinned_digest_prefix():
    assert _file_sha("data/calibrations/wise_fits_gate2_withheld.json").startswith("d4818c10")


def test_no_zenodo_json_no_claude_md_one_concept_doi_and_one_pinned_trust_root():
    assert not (ROOT / ".zenodo.json").exists()
    assert not (ROOT / "CLAUDE.md").exists()
    # v0.3.0c-witness pinned the maintainer's Ed25519 trust root: one public-key line, and
    # nothing else under data/intake/ (never a private key).
    intake = ROOT / "data" / "intake"
    assert sorted(p.name for p in intake.iterdir()) == ["trust_root.pub"]
    line = (intake / "trust_root.pub").read_bytes()
    assert line.startswith(b"ed25519:") and line.endswith(b"\n") and len(line) == 8 + 64 + 1
    assert all(c in b"0123456789abcdef" for c in line[8:-1])
    assert len(read_public_key_file(intake / "trust_root.pub")) == 32
    citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    # v0.3.3: the minted Zenodo Concept DOI is pinned, exactly once.
    assert citation.lower().count("doi") == 1 and f'doi: "{CITATION_CONCEPT_DOI}"' in citation
    assert CITATION_CONCEPT_DOI == "10.5281/zenodo.25074921"
    assert 'version: "0.4.2"' in citation
    assert 'version = "0.4.2"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


# ================================================================== pure arithmetic
@pytest.mark.parametrize(
    "k,n", [(0, 1), (1, 1), (0, 77), (2, 77), (41, 1248), (5, 144), (144, 144)]
)
def test_clopper_pearson_matches_the_beta_quantile_definition(k, n):
    lo, hi = mission_math.clopper_pearson_95(k, n)
    want_lo = 0.0 if k == 0 else float(beta.ppf(0.025, k, n - k + 1))
    want_hi = 1.0 if k == n else float(beta.ppf(0.975, k + 1, n - k))
    assert lo == pytest.approx(want_lo, abs=1e-12) and hi == pytest.approx(want_hi, abs=1e-12)
    assert 0.0 <= lo <= k / n <= hi <= 1.0


def test_clopper_pearson_reproduces_the_pinned_large_n_baseline_interval():
    doc = json.loads((ROOT / "data/calibrations/wise_large_n_false_alarm.json").read_bytes())
    screen = doc["evaluation"]["floors"]["locked_gate1"]["screen"]["3"]
    assert (screen["n_flagged"], screen["n_stars"]) == (41, 1248)
    lo, hi = mission_math.clopper_pearson_95(41, 1248)
    assert [lo, hi] == pytest.approx(screen["clopper_pearson_95"], abs=1e-10)
    assert mission_math.level_threshold(3, 0.0027) == pytest.approx(
        screen["threshold_normalized_offset"], abs=1e-12
    )
    assert mission_math.clopper_pearson_95(0, 0) == (0.0, 1.0)
    for bad in ((-1, 3), (4, 3), (1.0, 3)):
        with pytest.raises(ValueError):
            mission_math.clopper_pearson_95(*bad)


def test_screen_levels_and_separation_agree_with_the_frozen_kernel():
    from scipy.stats import norm

    from fermi_desk.models import wise_large_n

    for k in (3, 4, 5):
        assert mission_math.level_false_alarm(k, 0.0027) == pytest.approx(
            wise_large_n.level_false_alarm(k), rel=1e-12
        )
        assert mission_math.level_threshold(k, 0.0027) == pytest.approx(
            wise_large_n.level_threshold(k), rel=1e-12
        )
    assert mission_math.level_false_alarm(4, 0.0027) == pytest.approx(2 * norm.sf(4), rel=1e-12)
    with pytest.raises(ValueError):
        mission_math.level_false_alarm(2, 0.0027)
    assert (
        pytest.approx(float(wise_large_n.hephaistos.FWHM_PER_SIGMA)) == mission_math.FWHM_PER_SIGMA
    )
    for a, b in (((10.0, 20.0), (10.001, 20.0005)), ((359.9999, -45.0), (0.0002, -45.0003))):
        want = SkyCoord(a[0] * u.deg, a[1] * u.deg).separation(SkyCoord(b[0] * u.deg, b[1] * u.deg))
        assert mission_math.separation_arcsec(*a, *b) == pytest.approx(want.arcsec, abs=1e-9)
    z = mission_math.normalized_offset(1.0, 10.0, w3_fwhm_arcsec=6.5, floor_arcsec=0.4356)
    sigma_stat = float(wise_large_n.sigma_stat(10.0).to_value(u.arcsec))
    assert z == pytest.approx(1.0 / (sigma_stat**2 + 0.4356**2) ** 0.5, rel=1e-12)


def test_w3_decision_is_the_frozen_interval_rule_and_nothing_else():
    base = mission_math.rate_interval(41, 1248)

    def decide(k, n):
        return mission_math.w3_decision(mission_math.rate_interval(k, n), base)

    assert decide(0, 0) == "not_evaluable"
    assert decide(0, 144) == decide(5, 144) == decide(10, 144) == "qualified_null"
    # The first count whose lower bound clears the baseline's upper bound (0.04431).
    first = next(k for k in range(145) if decide(k, 144) == "qualified_failed_screen")
    assert mission_math.clopper_pearson_95(first, 144)[0] > base["clopper_pearson_95"][1]
    assert mission_math.clopper_pearson_95(first - 1, 144)[0] <= base["clopper_pearson_95"][1]
    assert all(decide(k, 144) == "qualified_failed_screen" for k in range(first, 145))


def test_candidate_order_key_is_a_pure_function_of_seed_cone_and_star():
    seed = bytes(range(32))
    key = mission_math.candidate_order_key(seed, "ll001", "4611686018427387904")
    assert key == mission_math.candidate_order_key(seed, "ll001", "4611686018427387904")
    assert len(key) == 64 and key == key.lower()
    others = {
        mission_math.candidate_order_key(bytes(32), "ll001", "4611686018427387904"),
        mission_math.candidate_order_key(seed, "ll002", "4611686018427387904"),
        mission_math.candidate_order_key(seed, "ll001", "4611686018427387905"),
    }
    assert key not in others and len(others) == 3
    with pytest.raises(ValueError):
        mission_math.candidate_order_key(b"short", "ll001", "1")


def _cell(**overrides):
    cell = {
        "cell_id": "c",
        "earth_unreached": -0.1,
        "radio": -0.01,
        "headline_log10_bf": -0.11,
        "results_sha256": "ab" * 32,
        "local_approx_status": "valid_finite_galaxy",
        "replay_results_sha256": "ab" * 32,
    }
    cell.update(overrides)
    return cell


def test_grid_statistic_decision_and_control_counts():
    cells = [_cell(), _cell(headline_log10_bf=0.3, earth_unreached=0.31)]
    assert mission_math.grid_statistic(cells) == 0.3
    assert mission_math.grid_decision(0.3, 0.5) == "qualified_null"
    assert mission_math.grid_decision(0.4999999, 0.5) == "qualified_null"
    assert mission_math.grid_decision(0.5, 0.5) == "qualified_failed_screen"  # strict inequality
    assert mission_math.grid_decision(None, 0.5) == "not_evaluable"
    assert mission_math.grid_control_summary(cells) == {
        "n_total": 2,
        "n_masked": 0,
        "n_unmasked": 2,
        "n_effective": 2,
        "n_controls_injected": 2,
        "n_controls_recovered": 2,
    }
    # A non-finite quantity or a violated geometry masks the cell: no statistic at all.
    for broken in (_cell(radio=None), _cell(local_approx_status="VIOLATED")):
        assert mission_math.grid_statistic([_cell(), broken]) is None
        assert mission_math.grid_control_summary([_cell(), broken])["n_masked"] == 1
    # No replay: no control was injected. A replay that differs: injected, not recovered.
    assert (
        mission_math.grid_control_summary([_cell(replay_results_sha256=None)])[
            "n_controls_injected"
        ]
        == 0
    )
    counts = mission_math.grid_control_summary([_cell(replay_results_sha256="cd" * 32)])
    assert (
        counts["n_controls_injected"],
        counts["n_controls_recovered"],
        counts["n_effective"],
    ) == (
        1,
        0,
        0,
    )
    assert mission_math.grid_statistic([]) is None


# ================================================================== schema extensions
def test_existing_fixture_specs_are_unaffected_by_the_optional_blocks():
    for tier in ("0_compute", "1_archival"):
        spec = Phase0MissionSpec.model_validate_json(dumps(spec_doc(tier)))
        assert spec.compute_grid is None and spec.image_centroid_protocol is None
        assert spec.auxiliary_queries == [] and spec.service_endpoints == []
        assert spec.title is None and spec.science_columns is None


def _mission2_doc() -> dict:
    return json.loads((ROOT / "data" / "missions" / CROWDING_JOB / "spec.json").read_bytes())


def _parse(doc: dict) -> Phase0MissionSpec:
    return Phase0MissionSpec.model_validate_json(dumps(doc))


def test_a_compute_spec_cannot_carry_archive_blocks_and_an_archival_spec_no_grid():
    grid = fast_grid_spec_doc()
    for field, value in (
        ("adql_service_id", "ari_gaia_tap"),
        ("science_columns", ["ra"]),
        ("service_endpoints", [{"service_id": "x", "url": "https://example.org/tap"}]),
    ):
        with pytest.raises(IntakeSchemaError, match="touches no archive"):
            _parse({**grid, field: value})
    with pytest.raises(IntakeSchemaError, match="no compute_grid"):
        _parse({**_mission2_doc(), "compute_grid": grid["compute_grid"]})


def test_compute_grid_rejects_duplicate_cells_and_a_reordered_record_list():
    doc = fast_grid_spec_doc()
    twin = copy.deepcopy(doc)
    twin["compute_grid"]["cells"][1] = {**twin["compute_grid"]["cells"][0], "cell_id": "other"}
    with pytest.raises(IntakeSchemaError, match="identical parameters"):
        _parse(twin)
    same_id = copy.deepcopy(doc)
    same_id["compute_grid"]["cells"][1]["cell_id"] = same_id["compute_grid"]["cells"][0]["cell_id"]
    with pytest.raises(IntakeSchemaError, match="duplicate grid cell_id"):
        _parse(same_id)
    reordered = copy.deepcopy(doc)
    reordered["compute_grid"]["recorded_per_cell"].reverse()
    with pytest.raises(IntakeSchemaError, match="recorded_per_cell"):
        _parse(reordered)
    bad_prior = copy.deepcopy(doc)
    bad_prior["compute_grid"]["cells"][0]["lookback_prior_bounds_gyr"] = [1e-2, 5e-5]
    with pytest.raises(IntakeSchemaError, match="0 < lower < upper"):
        _parse(bad_prior)
    no_radio = copy.deepcopy(doc)
    no_radio["compute_grid"]["engine"]["channels"] = ["infrared"]
    with pytest.raises(IntakeSchemaError, match="radio"):
        _parse(no_radio)


def test_pinned_tables_bind_to_the_template_of_their_own_service():
    doc = _mission2_doc()
    assert _parse(doc).adql_service_id == "ari_gaia_tap"
    # The AllWISE table is used only by the IRSA auxiliary query: on another service it is
    # no longer pinned to a template that queries it.
    moved = copy.deepcopy(doc)
    moved["auxiliary_queries"][0]["service_id"] = "ari_gaia_tap"
    with pytest.raises(IntakeSchemaError, match="allwise_p3as_psd is not used"):
        _parse(moved)
    orphan = copy.deepcopy(doc)
    del orphan["adql_service_id"]
    with pytest.raises(IntakeSchemaError, match="adql_service_id"):
        _parse(orphan)
    missing_url = copy.deepcopy(doc)
    missing_url["service_endpoints"].pop()
    with pytest.raises(IntakeSchemaError, match="service_endpoints"):
        _parse(missing_url)
    extra_brace = copy.deepcopy(doc)
    extra_brace["auxiliary_queries"][1]["adql_template"] += " {limit}"
    with pytest.raises(IntakeSchemaError, match="unknown placeholder"):
        _parse(extra_brace)


def test_release_tag_must_still_carry_a_version_digit_ruling_p5():
    """Ruling v0.3.0-P5 is not weakened: a bare `allwise` tag pins no release."""
    doc = _mission2_doc()
    doc["pinned_tables"][2]["release_tag"] = "allwise"
    with pytest.raises(IntakeSchemaError, match="no version digit"):
        _parse(doc)


def test_image_protocol_needs_a_measured_floor_and_consistent_caps():
    doc = _mission2_doc()
    wrong_floor = copy.deepcopy(doc)
    wrong_floor["image_centroid_protocol"]["floor_id"] = "nope"
    with pytest.raises(IntakeSchemaError, match="floor_id"):
        _parse(wrong_floor)
    too_many = copy.deepcopy(doc)
    too_many["image_centroid_protocol"]["max_stars_total"] = 145
    with pytest.raises(IntakeSchemaError, match="max_stars_total"):
        _parse(too_many)
    levels = copy.deepcopy(doc)
    levels["image_centroid_protocol"]["sigma_levels"] = [3, 4, 6]
    with pytest.raises(IntakeSchemaError, match="sigma_levels"):
        _parse(levels)
    synthetic_baseline = copy.deepcopy(doc)
    synthetic_baseline["image_centroid_protocol"]["baseline"]["data_tier"] = "synthetic_proxy"
    with pytest.raises(ProvenanceError, match="measured data tier"):
        _parse(synthetic_baseline)
    fits = copy.deepcopy(doc)
    fits["image_centroid_protocol"]["fits_in_git"] = True
    with pytest.raises(Exception, match="fits_in_git"):
        _parse(fits)
    # The injection control: a measured PSF width, a displacement the kernel can reach.
    synthetic_psf = copy.deepcopy(doc)
    synthetic_psf["image_centroid_protocol"]["injection_control"]["psf_data_tier"] = (
        "synthetic_proxy"
    )
    with pytest.raises(ProvenanceError, match="PSF width must be a measured data tier"):
        _parse(synthetic_psf)
    for too_far in (19.5, 30.0, 45.0):  # the core radius, the cutout half-size, beyond both
        outside = copy.deepcopy(doc)
        outside["image_centroid_protocol"]["injection_control"]["shift_arcsec"] = too_far
        with pytest.raises(IntakeSchemaError, match="displacement must lie inside"):
            _parse(outside)
    for fraction in (0.0, 1.5):
        flux = copy.deepcopy(doc)
        flux["image_centroid_protocol"]["injection_control"]["displaced_flux_fraction"] = fraction
        with pytest.raises(Exception, match="displaced_flux_fraction"):
            _parse(flux)
    no_pin = copy.deepcopy(doc)
    del no_pin["image_centroid_protocol"]["injection_control"]["psf_source_artifact_sha256"]
    with pytest.raises(Exception, match="psf_source_artifact_sha256"):
        _parse(no_pin)


# ====================================================================== registry
def test_registry_loads_both_pilot_missions_with_their_file_digests(missions):
    # v0.3.0e-prep: + Pilot Mission 3 (Gaia DR4 audit). v0.4.0b-prep: + BL-692 fixed-power
    # recovery audit (both Methods Lane). The two Data-Lane missions are pinned as before.
    gaia_audit = "gaia_dr4_bl692_astrometric_audit"
    fp_audit = "bl692_fixed_power_recovery_audit"
    assert sorted(missions) == [fp_audit, PRIOR_GRID_JOB, gaia_audit, CROWDING_JOB]
    for job_id, mission in missions.items():
        raw = (ROOT / "data" / "missions" / job_id / "spec.json").read_bytes()
        assert mission.spec_bytes == raw and mission.spec_sha256 == sha256_hex(raw)
        assert mission.lane == ("methods" if job_id in (gaia_audit, fp_audit) else "data")
        assert mission.spec.job_id == job_id
        assert raw.endswith(b"\n") and b"\r" not in raw and raw.isascii()
        names = sorted(p.name for p in (ROOT / "data" / "missions" / job_id).iterdir())
        assert names == (
            ["assignment.json", "spec.json"] if job_id == CROWDING_JOB else ["spec.json"]
        )
    grid, crowd = missions[PRIOR_GRID_JOB], missions[CROWDING_JOB]
    assert (grid.tier, grid.assignment_status) == ("0_compute", "not_applicable")
    assert grid.assignment is None and grid.assigned_cones == ()
    # v0.3.0c-witness: Mission 2's draw is committed and re-verified on every load (witness
    # round, BLS signature, seed, cone draw). The spec bytes it binds are unchanged.
    assert (crowd.tier, crowd.assignment_status) == ("1_archival", "witnessed")
    raw = (ROOT / "data" / "missions" / CROWDING_JOB / "assignment.json").read_bytes()
    assert crowd.assignment_bytes == raw and crowd.assignment_sha256 == sha256_hex(raw)
    assert crowd.assignment_sha256.startswith("dd24bcef9d537db5")
    assert crowd.spec_sha256.startswith("c3fad9d76514cd9f")
    assert crowd.assignment.freeze_sha256 == crowd.spec_sha256
    assert (crowd.assignment.assignment_id, crowd.assignment.drand_round) == ("m2-001", 34385204)
    assert crowd.assigned_cones == ("ll030", "ll058", "ll038", "ll010", "ll050", "ll013")
    assert len(crowd.assigned_cones) == crowd.spec.max_cones == 6
    assert load_mission(ROOT, "no_such_job") is None and load_mission(ROOT, "../etc") is None
    assert grid.queue_parameters()["cells"][0]["cell_id"] == "rgal12_uniform"
    assert crowd.queue_parameters() is None


def test_registry_refuses_stray_files_mismatched_ids_and_tier0_assignments(tmp_path):
    doc = fast_grid_spec_doc()
    write_mission(tmp_path, doc)
    assert load_missions(tmp_path)[PRIOR_GRID_JOB].tier == "0_compute"
    directory = tmp_path / "data" / "missions" / PRIOR_GRID_JOB
    (directory / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(MissionRegistryError, match="unexpected entry"):
        load_missions(tmp_path)
    (directory / "notes.txt").unlink()
    (directory / "assignment.json").write_bytes(b"{}")
    with pytest.raises(MissionRegistryError, match="0_compute mission has no witnessed"):
        load_missions(tmp_path)
    (directory / "assignment.json").unlink()
    (directory / "spec.json").write_bytes(dumps({**doc, "job_id": "another_job"}))
    with pytest.raises(MissionRegistryError, match="does not match its directory"):
        load_missions(tmp_path)
    (directory / "spec.json").write_bytes(b'{"a": 1, "a": 2}')  # the JSON guard runs first
    with pytest.raises(MissionRegistryError, match="JsonGuardError"):
        load_missions(tmp_path)
    (directory / "spec.json").unlink()
    with pytest.raises(MissionRegistryError, match=r"no spec\.json"):
        load_missions(tmp_path)
    shutil.rmtree(directory)
    (tmp_path / "data" / "missions" / "Bad-Name").mkdir()
    with pytest.raises(MissionRegistryError, match="not a valid job_id"):
        load_missions(tmp_path)
    shutil.rmtree(tmp_path / "data" / "missions" / "Bad-Name")
    (tmp_path / "data" / "missions" / "loose.json").write_bytes(b"{}")
    with pytest.raises(MissionRegistryError, match="only <job_id>/ directories"):
        load_missions(tmp_path)
    assert load_missions(tmp_path / "nowhere") == {}


def test_a_drifted_pinned_artifact_fails_the_mission(tmp_path, missions):
    crowd = missions[CROWDING_JOB]
    # The floor, the baseline and the Gate #2 artifact behind the injection control's PSF.
    assert check_pinned_artifacts(crowd, ROOT) == 3
    assert check_pinned_artifacts(missions[PRIOR_GRID_JOB], ROOT) == 0
    for rel in (
        "data/calibrations/wise_sigma_sys_control.json",
        "data/calibrations/wise_large_n_false_alarm.json",
        "data/calibrations/wise_fits_gate2_withheld.json",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / rel).read_bytes())
    assert check_pinned_artifacts(crowd, tmp_path) == 3
    gate2 = tmp_path / "data/calibrations/wise_fits_gate2_withheld.json"
    gate2.write_bytes(b"{}\n")
    with pytest.raises(ProvenanceError, match="injection control PSF pins"):
        check_pinned_artifacts(crowd, tmp_path)
    gate2.write_bytes((ROOT / "data/calibrations/wise_fits_gate2_withheld.json").read_bytes())
    (tmp_path / "data/calibrations/wise_large_n_false_alarm.json").write_bytes(b"{}\n")
    with pytest.raises(ProvenanceError, match="baseline pins"):
        check_pinned_artifacts(crowd, tmp_path)
    (tmp_path / "data/calibrations/wise_sigma_sys_control.json").unlink()
    with pytest.raises(ProvenanceError, match="does not exist"):
        check_pinned_artifacts(crowd, tmp_path)


# ================================================= committed spec: Pilot Mission 1
def test_mission1_spec_pins_the_engine_and_exactly_ten_cells(missions):
    spec = missions[PRIOR_GRID_JOB].spec
    grid = spec.compute_grid
    assert (spec.hypothesis_id, spec.competing_hypothesis_id) == PAIR
    assert grid.runner == PRIOR_GRID_JOB
    assert grid.engine.model_dump() == {
        "geometry": "finite_disk_3d",
        "radio_mode": "flat_probability",
        "headline_policy": "verified_channels_only",
        "marginalize_lookback": True,
        "seed": 42,
        "n_quad": 16,
        "n_mc": 20000,
        "n_importance": 16384,
        "channels": ["radio", "infrared", "solar_system"],
    }
    cells = {
        (c.galactic_disk_radius_kpc, c.disk_profile, *c.lookback_prior_bounds_gyr)
        for c in grid.cells
    }
    axis1 = {
        (r, profile, 5.0e-5, 1.0e-2)
        for r in (12.0, 15.0, 20.0)
        for profile in ("uniform", "exponential")
    }
    axis2 = {
        (15.0, profile, lo, hi)
        for lo, hi in ((5.0e-5, 1.0e-3), (2.0e-5, 5.0e-2))
        for profile in ("uniform", "exponential")
    }
    assert cells == axis1 | axis2 and len(grid.cells) == 10 and not axis1 & axis2
    assert [c.axis for c in grid.cells].count("r_gal_x_disk_profile") == 6
    assert [c.axis for c in grid.cells].count("t_prior_x_disk_profile") == 4
    rule = grid.decision_rule
    assert (rule.statistic, rule.threshold) == ("max_abs_headline_log10_bf", 0.5)
    assert grid.recorded_per_cell == [
        "earth_unreached",
        "radio",
        "headline_log10_bf",
        "results_sha256",
        "local_approx_status",
    ]
    # The controls are the deterministic replays of all ten cells, all of which must match.
    assert spec.recovery_control_rules.min_controls_injected == 10
    assert spec.recovery_control_rules.min_control_recovery_rate == 1.0
    assert spec.qualified_null_criteria.min_n_effective == 10
    assert spec.sky_mask is None and spec.pinned_tables == [] and spec.max_cones == 0


# ================================================= committed spec: Pilot Mission 2
def _priors(graph):
    survey = next(s for s in graph.surveys.values() if s.channel == "infrared")
    return [
        gate1_prior_patches(load_sigma_sys_calibration(survey, graph.root)),
        unwise_prior_patches(load_unwise_gate(survey, graph.root).record),
        large_n_prior_patches(load_large_n(survey, graph.root).record),
    ]


def test_mission2_spec_freezes_the_option_a_protocol(missions):
    spec = missions[CROWDING_JOB].spec
    protocol = spec.image_centroid_protocol
    assert protocol.ruling == "v0.2.3-R1" and protocol.fits_in_git is False
    assert protocol.measurement == "gate1_gaussian_windowed_w3_image_centroid"
    assert (protocol.cutout_size_arcsec, protocol.measurement_epoch) == (60.0, "J2010.5")
    assert (protocol.max_stars_per_cone, protocol.max_stars_total, spec.max_cones) == (24, 144, 6)
    assert protocol.audit_columns == ["allwise_catalog_offset_arcsec"]
    assert protocol.sigma_levels == [3, 4, 5] and protocol.interval == "clopper_pearson_95"
    (floor,) = spec.frozen_calibration_floors
    assert floor.floor_id == protocol.floor_id == "sigma_sys"
    assert round(floor.value, 4) == 0.4356 and floor.data_tier == "reproduced_archive"
    assert floor.source_artifact_sha256 == LOCKED["data/calibrations/wise_sigma_sys_control.json"]
    base = protocol.baseline
    assert (base.n_flagged, base.n_stars) == (41, 1248)
    assert base.source_artifact_sha256 == LOCKED["data/calibrations/wise_large_n_false_alarm.json"]
    tables = {(t.service_id, t.table_name, t.release_tag) for t in spec.pinned_tables}
    assert ("ari_gaia_tap", "gaiadr3.gaia_source", "gaiadr3") in tables
    assert ("irsa_tap", "allwise_p3as_psd", "allwise_p3as") in tables
    assert "gaiadr4" not in json.dumps(spec.model_dump(mode="json"))
    control = protocol.injection_control
    assert control.data_tier == "synthetic_proxy" and control.recovery_sigma_level == 3
    # A whole-source 6 arcsec displacement on a stamp as wide as the measured Atlas PSF.
    assert control.shift_arcsec == wl.INJECTION_SHIFT.to_value(u.arcsec) == 6.0
    assert control.displaced_flux_fraction == wl.INJECTION_DISPLACED_FLUX_FRACTION == 1.0
    assert control.psf_fwhm_arcsec == wl.INJECTION_PSF_FWHM.to_value(u.arcsec)
    assert round(control.psf_fwhm_arcsec, 2) == 13.69
    assert control.psf_data_tier == "reproduced_archive"
    assert control.psf_source_artifact_path == "data/calibrations/wise_fits_gate2_withheld.json"
    assert control.psf_source_artifact_sha256 == _file_sha(control.psf_source_artifact_path)
    gate2 = json.loads((ROOT / control.psf_source_artifact_path).read_bytes())
    assert control.psf_fwhm_arcsec == gate2["empirical_psf"]["fwhm_gaussian_arcsec"]
    # Inside the cutout and the centroid core radius; the screen itself keeps 6.5 arcsec.
    assert control.shift_arcsec < protocol.core_radius_fwhm * protocol.w3_fwhm_arcsec
    assert control.shift_arcsec < protocol.cutout_size_arcsec / 2.0
    assert protocol.w3_fwhm_arcsec == 6.5
    rules = spec.recovery_control_rules
    assert (rules.min_controls_injected, rules.min_control_recovery_rate) == (96, 0.9)
    assert "whole source is displaced by 6 arcsec" in rules.description
    # The registered EIG is named for what it is (ruling v0.2.3-R4), never as a forecast.
    for phrase in ("expected_eig_bits = 0.0019", "v0.2.3-R4", "n = 144", "not a forecast"):
        assert phrase in spec.question, phrase
    assert {q.query_id: q.scope for q in spec.auxiliary_queries} == {
        "allwise_w3_band": "per_cone",
        "gaia_isolation": "per_candidate",
    }
    assert "ORDER BY gs.source_id" in spec.adql_template
    assert {e.service_id for e in spec.service_endpoints} == {
        "ari_gaia_tap",
        "irsa_tap",
        "irsa_ibe",
    }
    assert spec.science_columns[-1] == "original_ext_source_id"
    assert {c.cut_id for c in spec.cuts} >= {"ruwe", "w3_snr_band", "per_cone_cap"}


def test_mission2_pool_is_the_canonical_construction_and_passes_the_independent_audit(
    graph, missions
):
    spec = missions[CROWDING_JOB].spec
    priors = _priors(graph)
    assert [(p.name, len(p.patch_ids)) for p in priors] == [
        ("gate1", 12),
        ("unwise", 16),
        ("large_n", 60),
    ]
    pool = wl.low_latitude_pool(priors)
    published = [c.model_dump() for c in spec.sky_mask.candidate_cones]
    keys = ("cone_id", "ra_deg", "dec_deg", "radius_deg")
    assert published == [{k: c[k] for k in keys} for c in pool]
    assert len(pool) == 82 and all(c["radius_deg"] == "2" for c in pool)
    assert wl.low_latitude_pool(priors) == pool  # deterministic: no random number generator
    audit = wl.audit_low_latitude_pool(published, priors)
    assert audit["n_cones"] == 82
    assert audit["min_cone_edge_abs_b_deg"] > 10.0 and audit["max_cone_edge_abs_b_deg"] < 30.0
    assert audit["min_pool_separation_deg"] >= 12.0
    assert min(audit["min_prior_separation_deg"].values()) >= 6.0
    assert audit["avoided_fields"] == ["LMC", "SMC", "M31"]
    # Both hemispheres are represented and every published position is a canonical string.
    north = sum(c["b_deg"] > 0 for c in pool)
    assert 0 < north < len(pool)
    for cone in published:
        for key in ("ra_deg", "dec_deg"):
            assert wl.canonical_degrees(float(cone[key])) == cone[key]


def test_pool_audit_catches_a_cone_that_leaves_the_band_or_nears_a_locked_patch(graph, missions):
    priors = _priors(graph)
    published = [c.model_dump() for c in missions[CROWDING_JOB].spec.sky_mask.candidate_cones]
    centre = priors[2].centres[0].icrs  # a locked large-N patch (|b| > 30 deg)
    moved = [dict(c) for c in published]
    moved[0].update(ra_deg=f"{centre.ra.deg:.4f}", dec_deg=f"{centre.dec.deg:.4f}")
    with pytest.raises(SchemaValidationError, match="not wholly inside"):
        wl.audit_low_latitude_pool(moved, priors)
    # Inside the band, but on top of a (synthetic) locked patch: leakage.
    fake = replace(
        priors[0],
        centres=SkyCoord(
            [float(published[0]["ra_deg"])] * u.deg, [float(published[0]["dec_deg"])] * u.deg
        ),
        patch_ids=("X",),
    )
    with pytest.raises(LeakageError, match="locked gate1 patch"):
        wl.audit_low_latitude_pool(published, [fake])
    close = [dict(c) for c in published]
    close[1].update(ra_deg=close[0]["ra_deg"], dec_deg=close[0]["dec_deg"])
    with pytest.raises(SchemaValidationError, match="apart"):
        wl.audit_low_latitude_pool(close, priors)
    with pytest.raises(SchemaValidationError, match="duplicate cone id"):
        wl.audit_low_latitude_pool([published[0], published[0]], priors)


def test_canonical_degrees_and_lattice():
    assert wl.canonical_degrees(12.34) == "12.34" and wl.canonical_degrees(2.0) == "2"
    assert wl.canonical_degrees(-0.00001) == "0" and wl.canonical_degrees(0.0) == "0"
    assert wl.canonical_degrees(-33.3163) == "-33.3163"
    lon, lat = wl.fibonacci_lattice(8)
    assert len(lon) == len(lat) == 8 and lat[0] > 0 > lat[-1]
    assert all(0.0 <= v < 360.0 for v in lon)
    with pytest.raises(ValueError):
        wl.fibonacci_lattice(0)


# ---------------------------------------------- the frozen injection-recovery control
INJECTION_SEED = bytes(range(32))
INJECTION_FLOOR = 0.4355811657792913 * u.arcsec  # the locked Gate #1 sigma_sys (0.4356")
INJECTION_SKY = (10.0 * u.deg, 20.0 * u.deg)
INJECTION_BASE_ID = 4611686018427387904
N_INJECTIONS = 400
MIN_RECOVERY = 0.9  # recovery_control_rules.min_control_recovery_rate of the frozen spec


def _recovered(snr, n: int = N_INJECTIONS, **kwargs) -> list[bool]:
    """``n`` controls of distinct stars; ``snr`` is a number or a function of the index."""
    return [
        wl.injection_control_recovered(
            INJECTION_SEED,
            str(INJECTION_BASE_ID + i),
            *INJECTION_SKY,
            snr(i) if callable(snr) else snr,
            INJECTION_FLOOR,
            **kwargs,
        )
        for i in range(n)
    ]


def _rate(flags: list[bool]) -> float:
    return sum(flags) / len(flags)


def test_injection_control_is_seeded_and_validates_its_inputs():
    def mixed(i):
        return 8.0 + i % 13  # W3 SNR 8 to 20

    first, again = _recovered(mixed, n=40), _recovered(mixed, n=40)
    assert first == again  # deterministic in (seed, source_id)
    other = [
        wl.injection_control_recovered(
            bytes(32), str(INJECTION_BASE_ID + i), *INJECTION_SKY, mixed(i), INJECTION_FLOOR
        )
        for i in range(40)
    ]
    assert sum(first) >= 38 and sum(other) >= 38
    with pytest.raises(ValueError):
        wl.injection_control_recovered(b"x", "1", *INJECTION_SKY, 10.0, INJECTION_FLOOR)
    with pytest.raises(UnitValidationError):
        wl.injection_control_recovered(INJECTION_SEED, "1", *INJECTION_SKY, 10.0, 0.4356)
    with pytest.raises(UnitValidationError):
        wl.injection_control_recovered(
            INJECTION_SEED, "1", *INJECTION_SKY, 10.0, INJECTION_FLOOR, psf_fwhm=13.69
        )
    with pytest.raises(UnitValidationError, match="positive"):
        wl.injection_control_recovered(
            INJECTION_SEED, "1", *INJECTION_SKY, 10.0, INJECTION_FLOOR, psf_fwhm=0.0 * u.arcsec
        )


def test_the_frozen_screen_cutoff_is_not_retuned_for_the_control():
    """The control is judged by the mission's own screen: sigma_stat from the nominal beam."""
    k3 = math.sqrt(-2.0 * math.log(0.0027))
    floor = INJECTION_FLOOR.to_value(u.arcsec)
    cutoff = {
        snr: k3 * math.hypot(wl.wise_large_n.sigma_stat(snr).to_value(u.arcsec), floor)
        for snr in (8.0, 20.0)
    }
    assert round(cutoff[8.0], 2) == 1.91 and round(cutoff[20.0], 2) == 1.57
    # If sigma_stat used the 13.69 arcsec Atlas PSF instead, the SNR 8 cutoff would be 2.91
    # arcsec. The frozen control clears that reading too, so it does not depend on which
    # width a reader assumes.
    wide = k3 * math.hypot(13.69 / (mission_math.FWHM_PER_SIGMA * 8.0), floor)
    assert round(wide, 2) == 2.91
    assert wl.INJECTION_SHIFT.to_value(u.arcsec) > 2.0 * wide


@pytest.mark.parametrize("snr", [8.0, 20.0])
@pytest.mark.parametrize("psf_fwhm", [None, 13.69 * u.arcsec])
def test_frozen_injection_control_recovers_at_least_95_percent_at_snr_8_and_20(snr, psf_fwhm):
    """FWHM 13.69", sigma_sys 0.4356", the frozen 6" displacement, the frozen screen."""
    kwargs = {} if psf_fwhm is None else {"psf_fwhm": psf_fwhm}
    flags = _recovered(snr, **kwargs)
    assert len(flags) == N_INJECTIONS >= 4 * 96
    assert _rate(flags) >= 0.95
    if snr == 20.0:
        assert _rate(flags) >= 0.99


def test_the_three_arcsec_rehearsal_displacement_fails_the_floor_on_an_atlas_scale_stamp():
    """Why the control changed: 3" on a 13.69" stamp is not reliably seen at W3 SNR 8."""
    old_shift = 3.0 * u.arcsec
    atlas = _rate(_recovered(8.0, shift=old_shift))
    assert atlas < MIN_RECOVERY  # an honest run near SNR 8 would have failed its controls
    nominal = _rate(_recovered(8.0, shift=old_shift, psf_fwhm=6.5 * u.arcsec))
    assert nominal >= 0.95  # the old control passed only on a stamp half as wide as Atlas
    assert _rate(_recovered(8.0)) > atlas + 0.08


def test_injection_control_rejects_a_zero_shift_pipeline():
    """Nothing displaced: recovery stays far under the 90% floor at every SNR."""
    still = 0.0 * u.arcsec
    by_snr = {snr: _rate(_recovered(snr, shift=still)) for snr in (8.0, 12.0, 20.0)}
    assert by_snr[8.0] <= 0.65 and by_snr[12.0] <= 0.5 and by_snr[20.0] <= 0.2
    assert max(by_snr.values()) < MIN_RECOVERY - 0.2

    def mixed(i):
        return 8.0 + i % 13

    stars = [
        {"status": "measured", "injection_recovered": flag}
        for flag in _recovered(mixed, n=144, shift=still)
    ]
    counts = mission_math.w3_control_summary(stars)
    assert counts["n_controls_injected"] == 144
    assert counts["n_controls_recovered"] / counts["n_controls_injected"] < MIN_RECOVERY
    live = [{"status": "measured", "injection_recovered": f} for f in _recovered(mixed, n=144)]
    counts = mission_math.w3_control_summary(live)
    assert counts["n_controls_recovered"] / counts["n_controls_injected"] >= 0.95
    # On the nominal-beam stamp an undisplaced source is essentially never flagged.
    assert sum(_recovered(12.0, n=40, shift=still, psf_fwhm=6.5 * u.arcsec)) <= 2


def test_injection_control_rejects_a_broken_centroid_pipeline(monkeypatch):
    """A kernel that reports the catalogue position, or cannot measure, recovers nothing."""
    monkeypatch.setattr(
        wl.wise_large_n, "measure_w3_centroid", lambda *a, **k: {"offset_arcsec": 0.0}
    )
    assert not any(_recovered(8.0, n=24)) and not any(_recovered(20.0, n=24))

    def unusable(*args, **kwargs):
        raise wl.wise_large_n.CentroidMeasurementError("non_finite_pixels", "dead stamp")

    monkeypatch.setattr(wl.wise_large_n, "measure_w3_centroid", unusable)
    assert not any(_recovered(8.0, n=24))

    def diverged(*args, **kwargs):
        raise wl.wise_large_n.CentroidMeasurementError("centroid_diverged", "left the cutout")

    monkeypatch.setattr(wl.wise_large_n, "measure_w3_centroid", diverged)
    assert all(_recovered(8.0, n=24))  # a centroid that leaves the cutout was displaced


# ================================================================ fermi-desk validate
def test_validate_covers_citation_missions_and_ledger():
    rows = {r.name: r for r in run_validation(ROOT)}
    for name in (
        "citation:CITATION.cff",
        "mission_registry",
        f"mission:{PRIOR_GRID_JOB}",
        f"mission:{CROWDING_JOB}",
        "ledger",
    ):
        assert rows[name].ok, rows[name].detail
    assert "Zenodo Concept DOI 10.5281/zenodo.25074921" in rows["citation:CITATION.cff"].detail
    assert len(rows) == 57  # v0.4.1: + adversary_claim:data/adversary_claims/cosmic_table3.yaml
    assert "82-cone canonical pool" in rows[f"mission:{CROWDING_JOB}"].detail
    assert (
        "assignment witnessed (round 34385204, 6 cones re-drawn, sha256 dd24bcef9d537db5...)"
        in rows[f"mission:{CROWDING_JOB}"].detail
    )
    assert "10 cells" in rows[f"mission:{PRIOR_GRID_JOB}"].detail
    assert all(r.ok for r in rows.values())
    # Every locked empirical artifact is still covered by its own verification row.
    for name in (
        "checksum:data/catalogs/bl_692_targets.csv",
        "background_summary:data/catalogs/bl_gbt_lband_background_summary.json",
        "sigma_sys_calibration:data/calibrations/wise_sigma_sys_control.json",
        "fits_gate2:data/calibrations/wise_fits_gate2_withheld.json",
        "unwise_gate_promotion",
        "large_n_wise_promotion",
    ):
        assert rows[name].ok, name


def test_run_validation_only_filter_runs_exactly_the_named_rows(monkeypatch):
    """v0.3.3: ``only`` selects rows by name; an unnamed row is neither run nor returned."""
    import fermi_desk.registry as registry_module

    names = {"citation:CITATION.cff", "parameters.yaml", "ledger"}
    full = {r.name: r for r in run_validation(ROOT, only=None)}

    def never(*args, **kwargs):
        raise AssertionError("an unselected check was executed")

    # The expensive artifact re-verifications are not selected, so they must not run.
    for fn in ("load_background_summary", "_check_gaia_dr4_overlay_promotion", "load_fits_gate2"):
        monkeypatch.setattr(registry_module, fn, never)
    some = run_validation(ROOT, only=names)
    assert {r.name for r in some} == names and len(some) == 3
    assert all((r.ok, r.detail) == (full[r.name].ok, full[r.name].detail) for r in some)
    # Order is the full run's order; an unknown name selects nothing and is not an error.
    order = [name for name in full if name in names]
    assert [r.name for r in some] == order
    assert run_validation(ROOT, only={"no_such_check"}) == []
    assert run_validation(ROOT, only=set()) == []


def test_validate_fails_on_a_missing_citation_a_wrong_doi_or_a_zenodo_json(data_copy):
    def citation(root):
        (row,) = run_validation(root, only={"citation:CITATION.cff"})
        return row

    assert citation(data_copy).ok
    assert "Zenodo Concept DOI 10.5281/zenodo.25074921" in citation(data_copy).detail
    text = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    pinned = 'doi: "10.5281/zenodo.25074921"\n'
    assert text.count(pinned) == 1
    # v0.3.3: the pinned Concept DOI is required. Removing it, changing one digit, or
    # adding a second DOI under `identifiers` is refused.
    for tampered in (
        text.replace(pinned, ""),
        text.replace(pinned, 'doi: "10.5281/zenodo.25074922"\n'),
        text.replace(pinned, 'doi: "10.5281/zenodo.0000000"\n'),
    ):
        (data_copy / "CITATION.cff").write_text(tampered, "utf-8")
        bad = citation(data_copy)
        assert not bad.ok and "not the minted Zenodo Concept DOI" in bad.detail, bad.detail
    extra = text + 'identifiers:\n  - type: doi\n    value: "10.5281/zenodo.0000000"\n'
    (data_copy / "CITATION.cff").write_text(extra, "utf-8")
    assert not citation(data_copy).ok and "further DOI" in citation(data_copy).detail
    (data_copy / "CITATION.cff").write_text(text.replace('"0.4.2"', '"0.4.3"'), "utf-8")
    assert not citation(data_copy).ok and "package version" in citation(data_copy).detail
    (data_copy / "CITATION.cff").write_text(text.replace("fermidesk/fermi-desk", "x/y"), "utf-8")
    assert not citation(data_copy).ok
    (data_copy / "CITATION.cff").write_text(text, "utf-8")
    (data_copy / ".zenodo.json").write_text("{}", "utf-8")
    assert not citation(data_copy).ok and ".zenodo.json" in citation(data_copy).detail
    (data_copy / ".zenodo.json").unlink()
    (data_copy / "CITATION.cff").unlink()
    assert not citation(data_copy).ok


def test_validate_fails_when_a_mission_spec_is_edited(data_copy):
    def rows(root):  # v0.3.3: only the two rows this test reads are run
        only = {f"mission:{CROWDING_JOB}", "mission_registry"}
        return {r.name: r for r in run_validation(root, only=only)}

    assert rows(data_copy)[f"mission:{CROWDING_JOB}"].ok
    path = data_copy / "data" / "missions" / CROWDING_JOB / "spec.json"
    doc = json.loads(path.read_bytes())
    doc["sky_mask"]["candidate_cones"][0]["ra_deg"] = "178.1816"  # one pool cone nudged
    path.write_bytes(dumps(doc))
    # Under the witnessed assignment any edit of the spec is refused first of all: the
    # spec no longer hashes to the freeze the drand draw was bound to.
    bad = rows(data_copy)[f"mission:{CROWDING_JOB}"]
    assert not bad.ok and "freeze_sha256 is not the SHA-256 of the mission spec" in bad.detail
    # The spec's own invariants, checked as they were before the draw existed (a copy of
    # the registry without the assignment).
    (path.parent / "assignment.json").unlink()
    bad = rows(data_copy)[f"mission:{CROWDING_JOB}"]
    assert not bad.ok and "canonical pool" in bad.detail
    doc = _mission2_doc()
    doc["image_centroid_protocol"]["baseline"]["n_flagged"] = 40  # not the artifact's count
    path.write_bytes(dumps(doc))
    bad = rows(data_copy)[f"mission:{CROWDING_JOB}"]
    assert not bad.ok and "baseline" in bad.detail
    # The injection control must be the frozen one, on the PSF the pinned artifact measured.
    for field, value, message in (
        ("psf_fwhm_arcsec", 13.69, "Gate #2"),
        ("psf_data_tier", "published_catalog", "Gate #2"),
        ("shift_arcsec", 3.0, "frozen injection control"),
        ("displaced_flux_fraction", 0.5, "frozen injection control"),
    ):
        doc = _mission2_doc()
        doc["image_centroid_protocol"]["injection_control"][field] = value
        path.write_bytes(dumps(doc))
        bad = rows(data_copy)[f"mission:{CROWDING_JOB}"]
        assert not bad.ok and message in bad.detail, (field, bad.detail)
    shutil.rmtree(path.parent)
    missing = rows(data_copy)
    assert f"mission:{CROWDING_JOB}" not in missing and missing["mission_registry"].ok
    (data_copy / "data" / "missions" / "stray.json").write_bytes(b"{}")
    assert not rows(data_copy)["mission_registry"].ok


# ============================================================================ queue
def test_queue_run_refuses_a_mission_job_from_a_dirty_tree_before_executing(
    graph, tmp_path, monkeypatch
):
    """v0.3.3 preflight: a mission run from a modified tree stops before any cell runs."""
    import fermi_desk.queue.store as store_module

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet", ".")
    commit_files(repo, {"tracked.txt": b"clean\n"}, "clean tree")
    store_module.require_clean_tree_for_mission(repo, PRIOR_GRID_JOB)  # clean: no error
    (repo / "tracked.txt").write_bytes(b"edited\n")
    with pytest.raises(QueueStateError) as refused:
        store_module.require_clean_tree_for_mission(repo, PRIOR_GRID_JOB)
    message = str(refused.value)
    assert "uncommitted changes" in message and "git status --short" in message
    assert "uv run fermi-desk queue rebuild" in message and "Commit or stash" in message
    # Only mission jobs are checked; the built-in diagnostic jobs run from any tree, and a
    # directory without git is not "dirty".
    assert PRIOR_GRID_JOB in store_module.MISSION_JOB_IDS
    assert "lookback_window_t_sweep" not in store_module.MISSION_JOB_IDS
    store_module.require_clean_tree_for_mission(repo, "lookback_window_t_sweep")
    store_module.require_clean_tree_for_mission(tmp_path, PRIOR_GRID_JOB)

    # Through the real store: the job stays `claimed` and nothing is executed.
    def never(*args, **kwargs):
        raise AssertionError("the job was executed from a dirty tree")

    monkeypatch.setattr(store_module, "execute_job", never)
    store = JobStore(tmp_path / "queue.sqlite")
    store.seed(graph)
    store.claim(PRIOR_GRID_JOB, "tester")
    with pytest.raises(QueueStateError, match="queue rebuild"):
        store.run(replace(graph, root=repo), PRIOR_GRID_JOB, 42, tmp_path / "out")
    assert store.require(PRIOR_GRID_JOB)["status"] == "claimed"
    assert not (tmp_path / "out").exists()
    store.close()
    # `submit` names the same reset when a run recorded a dirty tree anyway.
    with pytest.raises(SubmissionError, match="queue rebuild"):
        assembly._require_clean_sha("dirty", "the run's code_git_sha")


def _job(job_id: str):
    return next(j for j in JOB_DEFINITIONS if j.job_id == job_id)


def test_both_missions_are_queue_jobs_and_mission1_takes_its_parameters_from_the_spec(
    graph, missions
):
    grid, crowd = _job(PRIOR_GRID_JOB), _job(CROWDING_JOB)
    assert grid.mission and crowd.mission
    assert (grid.tier, grid.parameters) == ("0_compute", {})
    assert job_parameters(graph, grid) == missions[PRIOR_GRID_JOB].queue_parameters()
    # Explicit parameters still win: this is how a test shrinks any job.
    assert job_parameters(graph, replace(grid, parameters={"x": 1})) == {"x": 1}
    eig = compute_job_eig(graph, grid)
    assert eig.bits == 0.0  # Tier-0: no sky photons, never a fabricated bit
    impact, priority = compute_job_diagnostic(graph, grid)
    assert priority == 5 and "R_gal = 12, 15, 20 kpc" in impact
    assert "uniform" in impact and "exponential" in impact and "< 0.5" in impact
    priorities = [j.diagnostic_priority for j in JOB_DEFINITIONS if j.tier == "0_compute"]
    assert sorted(priorities) == [1, 2, 3, 4, 5]
    # Mission 2: the registered I(C;K) definition at the mission's 144-star cap.
    # v0.3.0d: its opt-in runner is registered in code; the frozen spec does not name it.
    assert (crowd.tier, crowd.archival_script) == (
        "1_archival",
        "scripts/run_wise_low_latitude.py",
    )
    assert crowd.parameters["n_control_stars"] == 144
    eig2 = compute_job_eig(graph, crowd)
    assert 0.0 < eig2.bits <= eig2.details["max_identifiable_bits"] + 1e-12
    assert eig2.details["n_control_stars"] == 144
    assert eig2.bits < compute_job_eig(graph, _job("wise_independent_control_fields")).bits
    # The queue note states that number and what it is (ruling v0.2.3-R4), as does the spec.
    assert round(eig2.bits, 4) == 0.0019
    for phrase in ("expected_eig_bits = 0.0019 bits", "I(C;K)", "v0.2.3-R4", "n = 144"):
        assert phrase in crowd.notes, phrase
        assert phrase in missions[CROWDING_JOB].spec.question, phrase
    assert "not a forecast" in crowd.notes
    assert (
        CROWDING_JOB not in runners.TIER0_RUNNERS
        and CROWDING_JOB not in runners.ARCHIVAL_COMPLETIONS
    )


def test_a_mission_backed_job_without_its_spec_is_refused(tmp_path, graph):
    orphan = replace(graph, root=tmp_path)
    with pytest.raises(QueueStateError, match="no mission spec is registered"):
        job_parameters(orphan, _job(PRIOR_GRID_JOB))


def test_lookback_prior_copy_changes_one_field_and_revalidates(graph):
    same = runners.graph_with_lookback_prior(graph, (5.0e-5, 1.0e-2))
    assert same.registry == graph.registry and same.root == graph.root
    other = runners.graph_with_lookback_prior(graph, (2.0e-5, 5.0e-2))
    before = {p.id: p for p in graph.registry.parameters}
    after = {p.id: p for p in other.registry.parameters}
    changed = [pid for pid in before if before[pid] != after[pid]]
    assert changed == ["lookback_window_gyr"]
    assert after["lookback_window_gyr"].marginalization_prior_bounds == (2.0e-5, 5.0e-2)
    assert graph.registry.get("lookback_window_gyr").marginalization_prior_bounds == (
        5.0e-5,
        1.0e-2,
    )
    for bad in ((1.0e-2, 5.0e-5), (1.0e-9, 1.0e-3), (1.0e-3, 50.0)):
        with pytest.raises(SchemaValidationError):
            runners.graph_with_lookback_prior(graph, bad)


# ==================================================================== the runner
@pytest.fixture(scope="module")
def fast_params() -> dict:
    doc = fast_grid_spec_doc()
    return mission_math.grid_job_parameters(doc["compute_grid"], PAIR)


@pytest.fixture(scope="module")
def fast_run(fast_params) -> dict:
    return execute_job(load_factor_graph(ROOT), PRIOR_GRID_JOB, fast_params, 42)


def test_runner_is_deterministic_and_its_digest_is_the_validators(fast_params, fast_run):
    graph = load_factor_graph(ROOT)
    again = execute_job(graph, PRIOR_GRID_JOB, fast_params, 42)
    assert again == fast_run
    results = fast_run["results"]
    assert fast_run["output_sha256"] == mission_math.grid_output_sha256(
        PRIOR_GRID_JOB, fast_params, 42, results
    )
    other = execute_job(graph, PRIOR_GRID_JOB, fast_params, 43)
    assert other["output_sha256"] != fast_run["output_sha256"]
    assert other["results"]["engine"]["seed"] == 43
    assert [c["cell_id"] for c in results["cells"]] == [c["cell_id"] for c in fast_params["cells"]]
    for cell in results["cells"]:
        assert cell["local_approx_status"] == "valid_finite_galaxy"
        assert cell["headline_log10_bf"] == pytest.approx(
            cell["earth_unreached"] + cell["radio"], abs=1e-12
        )
        assert "replay_results_sha256" not in cell
    assert results["max_abs_headline_log10_bf"] == max(
        abs(c["headline_log10_bf"]) for c in results["cells"]
    )
    assert results["decision"] == mission_math.grid_decision(
        results["max_abs_headline_log10_bf"], 0.5
    )


def test_each_cell_is_the_frozen_engine_itself_with_no_special_case(fast_params, fast_run):
    """A cell's digest is the digest of a plain `score_hypotheses` call with the same inputs."""
    graph = load_factor_graph(ROOT)
    for params, cell in zip(fast_params["cells"], fast_run["results"]["cells"], strict=True):
        cfg = RunConfig(
            geometry="finite_disk_3d",
            radio_mode="flat_probability",
            seed=42,
            n_mc=fast_params["n_mc"],
            channels=tuple(fast_params["channels"]),
            parameter_overrides=(("galactic_disk_radius_kpc", params["galactic_disk_radius_kpc"]),),
            headline_pair=PAIR,
            disk_profile=params["disk_profile"],
            marginalize_lookback=True,
            lookback_grid_points=fast_params["n_quad"],
            n_importance=fast_params["n_importance"],
        )
        cell_graph = runners.graph_with_lookback_prior(
            graph, tuple(params["lookback_prior_bounds_gyr"])
        )
        _, res = score_hypotheses(cell_graph, cfg, list(PAIR))
        assert canonical_sha256(res) == cell["results_sha256"]
        assert res["headline"]["headline"]["policy"] == "verified_channels_only"
        assert res["headline"]["headline"]["log10_bf"] == cell["headline_log10_bf"]
        bounds = res["lookback_marginalization"]["prior"]["declared_bounds_gyr"]
        assert bounds == params["lookback_prior_bounds_gyr"]
    # The canonical-prior cell is untouched by the copy: identical to the unmodified graph.
    first = fast_params["cells"][0]
    assert first["lookback_prior_bounds_gyr"] == [5.0e-5, 1.0e-2]


@pytest.mark.slow
def test_the_canonical_cell_reproduces_the_v0_2_3_marginalised_baseline(graph, missions):
    """One production-size cell (about 40 s): the frozen engine's own published number.

    docs/PLANNING_LEDGER.md Section 3, `finite_disk_3d` uniform `--marginalize-lookback`:
    headline -0.0856571 = earth_unreached -0.0855352 + radio -1.21949e-04. The grid's
    canonical cell (R_gal 15 kpc, uniform, T in [50 kyr, 10 Myr]) must be that comparison.
    """
    params = missions[PRIOR_GRID_JOB].queue_parameters()
    (cell,) = [c for c in params["cells"] if c["cell_id"] == "rgal15_uniform"]
    assert cell["lookback_prior_bounds_gyr"] == [5.0e-5, 1.0e-2]
    result = runners.run_finite_disk_prior_sensitivity_grid(graph, {**params, "cells": [cell]}, 42)
    (out,) = result["cells"]
    assert out["headline_log10_bf"] == pytest.approx(-0.0856571, abs=5e-8)
    assert out["earth_unreached"] == pytest.approx(-0.0855352, abs=5e-8)
    assert out["radio"] == pytest.approx(-1.21949e-04, abs=5e-10)
    assert out["local_approx_status"] == "valid_finite_galaxy"
    assert_toolchain_digest(
        out["results_sha256"],
        {
            "1.17": "3ba2dc62f5c545247b2f5addfb39d0e7d9a213ba28f6386b5e18167e60a45bad",
            "1.18": "76e5da3b583f92fe3a7a0a3e98bda3c635bff9b5dade809b185e15a10e2ccf4d",
        },
        label="mission1/rgal15_uniform",
    )
    assert result["decision"] == "qualified_null"  # of this one cell: |BF| < 0.5


# ============================================================== submit and validate
@pytest.fixture(scope="module")
def desk(tmp_path_factory) -> Path:
    """A committed project tree whose Mission 1 spec is the fast two-cell grid."""
    root = tmp_path_factory.mktemp("desk")
    shutil.copytree(ROOT / "data", root / "data", ignore=shutil.ignore_patterns("cache", "fits"))
    shutil.copy(ROOT / "CITATION.cff", root / "CITATION.cff")
    write_mission(root, fast_grid_spec_doc())
    (root / "ledger").mkdir()
    (root / "ledger" / ".gitkeep").write_bytes(b"")
    (root / ".gitignore").write_text("runs/\n", encoding="utf-8")
    git(root, "init", "--quiet", ".")
    commit_files(root, {}, "synthetic desk")
    return root


@pytest.fixture(scope="module")
def desk_run(desk) -> dict:
    """claim -> run -> replay on the fast grid, through the real queue store."""
    graph = load_factor_graph(desk)
    store = JobStore(desk / "runs" / "queue.sqlite")
    store.seed(graph)
    store.claim(PRIOR_GRID_JOB, "tester")
    run = store.run(graph, PRIOR_GRID_JOB, 42, desk / "runs" / "queue")
    replay = store.replay(graph, PRIOR_GRID_JOB, desk / "runs" / "queue")
    store.close()
    assert replay["matches_recorded"] is True
    return {
        "run": json.loads(Path(run["output_path"]).read_text("utf-8")),
        "replay": json.loads(Path(replay["output_path"]).read_text("utf-8")),
    }


def _assemble(desk, desk_run, replay=True, **kwargs) -> assembly.Submission:
    return assembly.assemble_compute_submission(
        load_mission(desk, PRIOR_GRID_JOB),
        desk_run["run"],
        desk_run["replay"] if replay else None,
        operator="synthetic-operator",
        created_at_utc="2026-11-28T12:00:00Z",
        **kwargs,
    )


def test_submit_assembles_a_valid_closing_envelope_from_a_run_and_its_replay(
    desk, desk_run, tmp_path
):
    bundle = _assemble(desk, desk_run)
    head = git(desk, "rev-parse", "HEAD")
    assert desk_run["run"]["code_git_sha"] == head  # a clean, committed tree
    ledger = bundle.ledger
    assert ledger["author_role"] == "contributor" and ledger["code_git_sha"] == head
    assert (ledger["evidence_status"], ledger["supersession"]) == ("offline_replayed", "active")
    grid = bundle.payload["grid"]
    assert ledger["scientific_outcome"] == grid["decision"] == "qualified_null"
    assert ledger["qualified_null_controls_passed"] is True and ledger["closes_job"] is True
    assert bundle.payload["control_summary"] == {
        "n_total": 2,
        "n_masked": 0,
        "n_unmasked": 2,
        "n_effective": 2,
        "n_controls_injected": 2,
        "n_controls_recovered": 2,
    }
    assert bundle.attempt_id == f"synthetic-operator-{bundle.payload['output_sha256'][:8]}"
    assert bundle.record_id == f"{PRIOR_GRID_JOB}-{bundle.attempt_id}"
    assert sorted(bundle.files) == sorted(
        [
            f"{bundle.attempt_root}/compute_receipt.json",
            f"{bundle.attempt_root}/manifest.json",
            f"{bundle.attempt_root}/mission_spec.json",
            f"ledger/{bundle.record_id}.json",
        ]
    )
    # The spec copy is the registered spec, byte for byte.
    mission = load_mission(desk, PRIOR_GRID_JOB)
    assert bundle.files[f"{bundle.attempt_root}/mission_spec.json"] == mission.spec_bytes
    envelope = assembly.write_envelope(bundle, tmp_path / "out")
    verdict = validate_artifact_dir(envelope)
    assert verdict.ok, verdict.errors
    assert verdict.summary["mechanical_decision"] == "qualified_null"
    assert all(f.consumed_by for f in verdict.files)
    with pytest.raises(SubmissionError, match="already holds a submission"):
        assembly.write_envelope(bundle, tmp_path / "out")


def test_handoff_has_the_five_typed_sections_in_order(desk, desk_run, tmp_path):
    bundle = _assemble(desk, desk_run)
    mission = load_mission(desk, PRIOR_GRID_JOB)
    verdict = validate_artifact_dir(assembly.write_envelope(bundle, tmp_path / "out"))
    text = assembly.render_handoff(mission, bundle, verdict)
    positions = [text.index(f"## {title}") for title in assembly.HANDOFF_SECTIONS]
    assert positions == sorted(positions) and len(set(positions)) == 5
    assert assembly.HANDOFF_SECTIONS == (
        "1. Question & Spec Digest",
        "2. Frozen Assignment / Witness Reference",
        "3. Input & Method Provenance",
        "4. Quantitative Result, Uncertainty & Controls",
        "5. Reproducibility & Deviations",
    )
    for needle in (
        mission.spec_sha256,
        bundle.payload["output_sha256"],
        bundle.ledger["code_git_sha"],
        "`qualified_null`",
        "`offline_replayed`",
        "2/2 recovered",
        "**PASS**",
        "no archive, no network",
        "rgal15_uniform",
        "| match |",
        "Not applicable: a `0_compute` mission",
    ):
        assert needle in text, needle
    assert text.count("## ") == 5


def test_without_a_replay_the_record_is_honest_non_closing_and_still_valid(
    desk, desk_run, tmp_path
):
    bundle = _assemble(desk, desk_run, replay=False)
    ledger = bundle.ledger
    assert ledger["scientific_outcome"] == "inconclusive"
    assert ledger["qualified_null_controls_passed"] is False and ledger["closes_job"] is False
    assert bundle.controls_classification == "technical_failure"
    assert "no_recovery_controls" in bundle.control_findings
    verdict = validate_artifact_dir(assembly.write_envelope(bundle, tmp_path / "out"))
    assert verdict.ok, verdict.errors
    text = assembly.render_handoff(load_mission(desk, PRIOR_GRID_JOB), bundle, verdict)
    assert "not replayed" in text and "0/0 recovered" in text


def test_submit_refuses_a_dirty_tree_a_foreign_run_and_an_edited_grid(desk, desk_run):
    run = desk_run["run"]
    for sha in ("dirty", "unknown", None):
        with pytest.raises(SubmissionError, match="not a commit id"):
            _assemble(desk, {**desk_run, "run": {**run, "code_git_sha": sha}})
    with pytest.raises(SubmissionError, match="not a `queue run`"):
        _assemble(desk, {**desk_run, "run": {**run, "job_id": "other"}})
    shorter = {**run, "parameters": {**run["parameters"], "n_mc": 10}}
    with pytest.raises(SubmissionError, match="parameters the mission spec freezes"):
        _assemble(desk, {**desk_run, "run": shorter})
    with pytest.raises(SubmissionError, match="freezes seed 42"):
        _assemble(desk, {**desk_run, "run": {**run, "rng_seed": 7}})
    edited = copy.deepcopy(run)
    edited["results"]["cells"][0]["headline_log10_bf"] = 0.0
    with pytest.raises(SubmissionError, match="does not match its own contents"):
        _assemble(desk, {**desk_run, "run": edited})
    with pytest.raises(SubmissionError, match="not a replay of this run"):
        _assemble(desk, {**desk_run, "replay": {**desk_run["replay"], "rng_seed": 7}})
    with pytest.raises(SubmissionError, match="another commit"):
        _assemble(desk, {**desk_run, "replay": {**desk_run["replay"], "code_git_sha": "ab" * 20}})
    with pytest.raises(SubmissionError, match="GitHub login"):
        assembly.assemble_compute_submission(
            load_mission(desk, PRIOR_GRID_JOB),
            run,
            desk_run["replay"],
            operator="not a login!",
            created_at_utc="2026-11-28T12:00:00Z",
        )
    with pytest.raises(SubmissionError, match="attempt_id"):
        _assemble(desk, desk_run, attempt_id="UPPER")
    with pytest.raises(SubmissionError, match="not a Tier-0 compute-grid mission"):
        assembly.assemble_compute_submission(
            load_mission(ROOT, CROWDING_JOB),
            run,
            None,
            operator="synthetic-operator",
            created_at_utc="2026-11-28T12:00:00Z",
        )


def _reseal(files: dict[str, bytes], bundle: assembly.Submission, receipt: dict, ledger_edit=None):
    """Re-derive the manifest and ledger digests after the compute receipt was edited."""
    root = bundle.attempt_root
    files = dict(files)
    files[f"{root}/compute_receipt.json"] = dumps(receipt)
    manifest = json.loads(files[f"{root}/manifest.json"])
    for row in manifest["files"]:
        raw = files[row["path"]]
        row.update(sha256=sha256_hex(raw), bytes=len(raw))
    files[f"{root}/manifest.json"] = dumps(manifest)
    ledger = json.loads(files[f"ledger/{bundle.record_id}.json"])
    for row in ledger["artifact_inventory"]:
        raw = files[row["path"]]
        row.update(sha256=sha256_hex(raw), bytes=len(raw))
    if ledger_edit is not None:
        ledger_edit(ledger)
    files[f"ledger/{bundle.record_id}.json"] = dumps(ledger)
    return files


def _codes(files: dict[str, bytes], tmp_path: Path) -> set[str]:
    for rel, raw in files.items():
        target = tmp_path.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    verdict = validate_artifact_dir(tmp_path)
    assert not verdict.ok
    return {error.code for error in verdict.errors}


GRID_TAMPERS = {
    # A self-consistent envelope (every digest re-derived) whose grid is not the frozen one.
    "engine_n_mc": (lambda r: r["grid"]["engine"].update(n_mc=51), "grid_engine_mismatch"),
    "seed": (lambda r: r.update(rng_seed=7), "grid_engine_mismatch"),
    "runner": (lambda r: r["grid"].update(runner="another_runner"), "grid_engine_mismatch"),
    "dropped_cell": (lambda r: r["grid"]["cells"].pop(), "grid_cells_mismatch"),
    "reordered_cells": (lambda r: r["grid"]["cells"].reverse(), "grid_cells_mismatch"),
    "edited_radius": (
        lambda r: r["grid"]["cells"][0].update(galactic_disk_radius_kpc=16.0),
        "grid_cells_mismatch",
    ),
    "edited_prior": (
        lambda r: r["grid"]["cells"][0].update(lookback_prior_bounds_gyr=[5.0e-5, 2.0e-2]),
        "grid_cells_mismatch",
    ),
    "headline_not_the_sum": (
        lambda r: r["grid"]["cells"][0].update(headline_log10_bf=0.0),
        "grid_term_sum_mismatch",
    ),
    "shrunk_statistic": (
        lambda r: r["grid"].update(max_abs_headline_log10_bf=0.0),
        "grid_summary_mismatch",
    ),
    "flipped_decision": (
        lambda r: r["grid"].update(decision="qualified_failed_screen"),
        "grid_summary_mismatch",
    ),
    "inflated_controls": (
        lambda r: r["control_summary"].update(n_effective=1),
        "grid_control_summary_mismatch",
    ),
    "forged_replay_digest": (
        lambda r: r["grid"]["cells"][0].update(replay_results_sha256="ab" * 32),
        "grid_control_summary_mismatch",
    ),
    "edited_cell_digest": (
        lambda r: r["grid"]["cells"][0].update(
            results_sha256="cd" * 32, replay_results_sha256="cd" * 32
        ),
        "grid_output_sha256_mismatch",
    ),
    "output_digest": (lambda r: r.update(output_sha256="ef" * 32), "grid_output_sha256_mismatch"),
    "grid_removed": (lambda r: r.update(grid=None), "grid_missing"),
}


@pytest.mark.parametrize("name", sorted(GRID_TAMPERS))
def test_validator_rederives_every_grid_claim(desk, desk_run, tmp_path, name):
    edit, code = GRID_TAMPERS[name]
    bundle = _assemble(desk, desk_run)
    receipt = copy.deepcopy(bundle.payload)
    edit(receipt)
    assert code in _codes(_reseal(bundle.files, bundle, receipt), tmp_path)


def test_validator_holds_the_outcome_to_the_frozen_decision_rule(desk, desk_run, tmp_path):
    """With passing controls the outcome is the rule's, not the contributor's."""
    bundle = _assemble(desk, desk_run)

    def claim(outcome, closes):
        def edit(ledger):
            ledger.update(scientific_outcome=outcome, closes_job=closes)

        return _reseal(bundle.files, bundle, copy.deepcopy(bundle.payload), edit)

    for outcome in ("qualified_failed_screen", "positive_candidate", "inconclusive"):
        assert "outcome_decision_mismatch" in _codes(claim(outcome, False), tmp_path / outcome)
    # A large recorded Bayes factor cannot be reported as a null: the statistic decides.
    big = copy.deepcopy(bundle.payload)
    cell = big["grid"]["cells"][0]
    cell.update(earth_unreached=-0.9, headline_log10_bf=-0.9 + cell["radio"])
    big["grid"].update(
        max_abs_headline_log10_bf=abs(cell["headline_log10_bf"]), decision="qualified_failed_screen"
    )
    big["output_sha256"] = mission_math.grid_output_sha256(
        PRIOR_GRID_JOB, load_mission(desk, PRIOR_GRID_JOB).queue_parameters(), 42, big["grid"]
    )
    codes = _codes(_reseal(bundle.files, bundle, big), tmp_path / "big")
    assert codes == {"outcome_decision_mismatch"}  # everything else about it is consistent


def test_a_grid_block_on_a_gridless_spec_is_refused(tmp_path):
    from v03_helpers import Bundle

    bundle = Bundle("0_compute")
    bundle.payload_edit = lambda payload: payload.update(
        grid={
            "runner": "x",
            "engine": fast_grid_spec_doc()["compute_grid"]["engine"],
            "cells": [
                {
                    "cell_id": "c",
                    "axis": "a",
                    "galactic_disk_radius_kpc": 15.0,
                    "disk_profile": "uniform",
                    "lookback_prior_bounds_gyr": [5e-5, 1e-2],
                    "earth_unreached": 0.0,
                    "radio": 0.0,
                    "headline_log10_bf": 0.0,
                    "results_sha256": "ab" * 32,
                    "local_approx_status": "valid_finite_galaxy",
                }
            ],
            "max_abs_headline_log10_bf": 0.0,
            "decision": "qualified_null",
        }
    )
    assert "grid_unexpected" in _codes(bundle.build().files, tmp_path)


# ================================================================= fermi-desk submit
def test_cli_submit_writes_the_envelope_the_handoff_and_passes_validation(desk, desk_run, tmp_path):
    out = tmp_path / "submission"
    result = CliRunner().invoke(
        app,
        [
            "submit",
            PRIOR_GRID_JOB,
            "--by",
            "synthetic-operator",
            "--out-dir",
            str(out),
            "--root",
            str(desk),
        ],
    )
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    for title in assembly.HANDOFF_SECTIONS:
        assert title in flat
    assert "scientific_outcome=qualified_null" in flat and "closes_job=True" in flat
    handoff = (out / "PR_HANDOFF.md").read_text(encoding="utf-8")
    assert "**PASS**" in handoff and "\r" not in handoff
    envelope = out / "envelope"
    assert sorted(p.name for p in envelope.iterdir()) == ["artifacts", "ledger"]
    assert validate_artifact_dir(envelope).ok
    cli = CliRunner().invoke(app, ["validate", "--artifact-only", str(envelope)])
    assert cli.exit_code == 0 and "artifact-only verdict: PASS" in " ".join(cli.output.split())
    # A second submit into the same directory never overwrites the first.
    again = CliRunner().invoke(
        app,
        [
            "submit",
            PRIOR_GRID_JOB,
            "--by",
            "synthetic-operator",
            "--out-dir",
            str(out),
            "--root",
            str(desk),
        ],
    )
    assert again.exit_code == 1 and "already holds a submission" in " ".join(again.output.split())
    unknown = CliRunner().invoke(
        app, ["submit", "lookback_window_t_sweep", "--by", "x", "--root", str(desk)]
    )
    assert unknown.exit_code == 1 and "no mission spec" in " ".join(unknown.output.split())


# ============================================================== stamp-assignment
TIER1_JOB = "synthetic_cone_mission"


def _witness_doc(head_sha: str, **overrides) -> dict:
    """The shape of GET /repos/{o}/{r}/actions/runs/{id} (synthetic values)."""
    doc = {
        "id": 12345678901,
        "name": "freeze witness",
        "event": "push",
        "head_branch": "main",
        "head_sha": head_sha,
        "run_attempt": 1,
        "path": ".github/workflows/witness.yml",
        "created_at": CREATED_AT_FOR_ROUND_42,
        "status": "completed",
        "repository": {"id": 987654321, "full_name": "fermidesk/fermi-desk", "private": False},
    }
    doc.update(overrides)
    return doc


PULSE_42_DOC = {"round": 42, "signature": ROUND_42_SIGNATURE, "randomness": ROUND_42_RANDOMNESS}


@pytest.fixture
def tier1_repo(tmp_path) -> tuple[Path, str]:
    """A committed tree holding one frozen (synthetic) Tier-1 spec; returns (root, head)."""
    root = tmp_path / "repo"
    root.mkdir()
    raw = dumps(spec_doc("1_archival"))
    git(root, "init", "--quiet", ".")
    head = commit_files(root, {f"data/missions/{TIER1_JOB}/spec.json": raw}, "freeze")
    return root, head


def _stamp(root, head, *, witness=None, pulse=None, **kwargs):
    record = stamp.parse_push_witness(dumps(witness or _witness_doc(head)))
    return stamp.stamp_assignment(
        root,
        TIER1_JOB,
        witness=record,
        pulse=stamp.parse_drand_pulse(dumps(pulse or PULSE_42_DOC)),
        assignment_id=kwargs.pop("assignment_id", "draw-1"),
        **kwargs,
    )


def test_stamp_assignment_draws_verifies_and_writes_once(tier1_repo):
    root, head = tier1_repo
    result = _stamp(root, head)
    assert result.written and result.drand_round == 42
    assert result.round_time_unix_s == 1692803367 + 3 * 41
    raw = result.path.read_bytes()
    assert result.path == root / "data" / "missions" / TIER1_JOB / "assignment.json"
    assert sha256_hex(raw) == result.assignment_sha256 and raw.endswith(b"\n")
    mission = load_mission(root, TIER1_JOB)  # the registry re-verifies it end to end
    assert mission.assignment_status == "witnessed" and mission.assignment_sha256 == sha256_hex(raw)
    assignment = mission.assignment
    assert (assignment.head_sha, assignment.workflow_run_id) == (head, 12345678901)
    assert assignment.upstream_repo_id == 987654321 and assignment.assignment_id == "draw-1"
    assert assignment.server_created_at_utc == CREATED_AT_FOR_ROUND_42
    assert assignment.freeze_sha256 == mission.spec_sha256
    assert len(mission.assigned_cones) == 4 == mission.spec.max_cones
    assert set(mission.assigned_cones) <= {c.cone_id for c in mission.spec.sky_mask.candidate_cones}
    # Drawn once: a second stamp, even an identical one, never replaces the file.
    with pytest.raises(MissionRegistryError, match="never replaced"):
        _stamp(root, head)
    assert result.path.read_bytes() == raw


def test_stamp_assignment_is_reproducible_and_bound_to_the_assignment_id(tier1_repo):
    root, head = tier1_repo
    first = _stamp(root, head, write=False)
    assert not first.written and not first.path.exists()
    second = _stamp(root, head, write=False)
    assert first.assignment_sha256 == second.assignment_sha256
    assert first.mission.assigned_cones == second.mission.assigned_cones
    other = _stamp(root, head, write=False, assignment_id="draw-2")
    assert (
        other.mission.assignment.derived_seed_sha256 != first.mission.assignment.derived_seed_sha256
    )


def test_stamp_assignment_refuses_every_wrong_witness_or_pulse(tier1_repo):
    root, head = tier1_repo
    pulse_1 = {"round": 1, "signature": ROUND_1_SIGNATURE, "randomness": ROUND_1_RANDOMNESS}
    with pytest.raises(WitnessVerificationError, match=r"witness round .* is 42"):
        _stamp(root, head, pulse=pulse_1)  # an authentic pulse of another round
    relabelled = {**pulse_1, "round": 42}
    with pytest.raises(WitnessVerificationError):
        _stamp(root, head, pulse=relabelled)  # round 1's signature does not verify for 42
    zeroed = {**PULSE_42_DOC, "randomness": "00" * 32}
    with pytest.raises(WitnessVerificationError):
        _stamp(root, head, pulse=zeroed)
    # One second later the witness round is 43: the round-42 pulse no longer applies.
    later = _witness_doc(head, created_at="2023-08-23T14:41:31Z")
    with pytest.raises(WitnessVerificationError, match="is 43"):
        _stamp(root, head, witness=later)
    for bad, match in (
        ({"event": "workflow_dispatch"}, "event must be 'push'"),
        ({"head_branch": "feature"}, "head_branch must be 'main'"),
        ({"run_attempt": 2}, "original run"),
        ({"head_sha": "abc"}, "40-hex"),
        ({"created_at": "2023-08-23 14:41:30"}, "YYYY-MM-DD"),
        ({"repository": {"id": 0, "full_name": "a/b"}}, "repository id"),
        ({"id": "12"}, "run id"),
    ):
        with pytest.raises(WitnessVerificationError, match=match):
            stamp.parse_push_witness(dumps({**_witness_doc(head), **bad}))
    good = dumps(_witness_doc(head))
    with pytest.raises(WitnessVerificationError, match="repository id 987654321"):
        stamp.parse_push_witness(good, expected_repo_id=1)
    with pytest.raises(WitnessVerificationError, match="not the expected"):
        stamp.parse_push_witness(good, expected_owner_repo="someone/else")
    assert (
        stamp.parse_push_witness(good, expected_owner_repo="FermiDesk/Fermi-Desk").head_sha == head
    )
    with pytest.raises(WitnessVerificationError, match="not acceptable JSON"):
        stamp.parse_push_witness(b'{"id": 1, "id": 2}')
    with pytest.raises(WitnessVerificationError, match="assignment_id"):
        _stamp(root, head, assignment_id="Bad Id")
    assert not (root / "data" / "missions" / TIER1_JOB / "assignment.json").exists()


def test_stamp_assignment_requires_the_witnessed_commit_to_hold_these_spec_bytes(tier1_repo):
    root, head = tier1_repo
    path = root / "data" / "missions" / TIER1_JOB / "spec.json"
    committed = path.read_bytes()
    doc = json.loads(committed)
    doc["qualified_null_criteria"]["min_n_effective"] = 21  # edited after the witnessed push
    path.write_bytes(dumps(doc))
    with pytest.raises(WitnessVerificationError, match="does not cover these bytes"):
        _stamp(root, head)
    with pytest.raises(WitnessVerificationError, match="cannot be read at the witnessed commit"):
        _stamp(root, "ab" * 20)
    path.write_bytes(committed)
    assert _stamp(root, head, write=False).mission.spec_sha256 == sha256_hex(committed)


def test_stamp_assignment_refuses_a_tier0_mission_and_an_unknown_job(tmp_path):
    write_mission(tmp_path, fast_grid_spec_doc())
    record = stamp.parse_push_witness(dumps(_witness_doc("ab" * 20)))
    pulse = stamp.parse_drand_pulse(dumps(PULSE_42_DOC))
    with pytest.raises(MissionRegistryError, match="0_compute mission"):
        stamp.stamp_assignment(
            tmp_path,
            PRIOR_GRID_JOB,
            witness=record,
            pulse=pulse,
            assignment_id="d",
            verify_head_blob=False,
        )
    with pytest.raises(MissionRegistryError, match="does not exist"):
        stamp.stamp_assignment(tmp_path, "nope", witness=record, pulse=pulse, assignment_id="d")


def test_live_fetch_is_opt_in_allow_listed_and_never_reached_offline():
    assert stamp.drand_pulse_url(42) == (
        "https://api.drand.sh/52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
        "/public/42"
    )
    assert stamp.github_run_url("fermidesk/fermi-desk", 7) == (
        "https://api.github.com/repos/fermidesk/fermi-desk/actions/runs/7"
    )
    for url in (
        "http://api.drand.sh/x",
        "https://evil.example/x",
        "https://api.drand.sh.evil.example/x",
        "file:///etc/passwd",
    ):
        with pytest.raises(WitnessVerificationError, match="not allow-listed"):
            stamp.fetch_json(url)
    with pytest.raises(WitnessVerificationError):
        stamp.github_run_url("not a repo", 7)
    # An allow-listed host is still unreachable here: the suite blocks every outbound socket.
    with pytest.raises((WitnessVerificationError, NetworkBlockedError)):
        stamp.fetch_json(stamp.drand_pulse_url(42), timeout_s=2.0)


def test_cli_stamp_assignment_offline(tier1_repo, tmp_path):
    root, head = tier1_repo
    witness, pulse = tmp_path / "witness.json", tmp_path / "pulse.json"
    witness.write_bytes(dumps(_witness_doc(head)))
    pulse.write_bytes(dumps(PULSE_42_DOC))
    base = [
        "intake",
        "stamp-assignment",
        TIER1_JOB,
        "--assignment-id",
        "draw-1",
        "--root",
        str(root),
    ]
    runner = CliRunner()
    no_pulse = runner.invoke(app, [*base, "--witness", str(witness)])
    assert no_pulse.exit_code == 2
    assert "/public/42" in "".join(no_pulse.output.split())  # tells the maintainer what to fetch
    dry = runner.invoke(app, [*base, "--witness", str(witness), "--pulse", str(pulse), "--dry-run"])
    assert dry.exit_code == 0 and "DRY RUN" in dry.output
    assert not (root / "data" / "missions" / TIER1_JOB / "assignment.json").exists()
    wrong_repo = runner.invoke(
        app, [*base, "--witness", str(witness), "--pulse", str(pulse), "--repo-id", "5"]
    )
    assert wrong_repo.exit_code == 1 and "WitnessVerificationError" in wrong_repo.output
    done = runner.invoke(app, [*base, "--witness", str(witness), "--pulse", str(pulse)])
    assert done.exit_code == 0 and "WRITTEN" in done.output, done.output
    assert load_mission(root, TIER1_JOB).assignment_status == "witnessed"
    again = runner.invoke(app, [*base, "--witness", str(witness), "--pulse", str(pulse)])
    assert again.exit_code == 1 and "never replaced" in " ".join(again.output.split())
    both = runner.invoke(app, [*base, "--witness", str(witness), "--fetch-witness"])
    assert both.exit_code == 2
    # The stamped mission validates through the registry check used by `fermi-desk validate`.
    mission = parse_mission(
        TIER1_JOB,
        (root / "data" / "missions" / TIER1_JOB / "spec.json").read_bytes(),
        (root / "data" / "missions" / TIER1_JOB / "assignment.json").read_bytes(),
    )
    assert mission.assignment.drand_round == 42
