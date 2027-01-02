"""FastAPI desk (docs/MILESTONE_3.md Part B) - offline TestClient tests.

Every test uses an isolated tmp_path SQLite queue, queue output directory and runs/
directory, so runs/queue.sqlite is never touched. The network guard in conftest.py
blocks any outbound connection.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from conftest import ROOT
from fermi_desk.api import create_app, is_loopback_host, json_safe
from fermi_desk.queue.store import JOB_DEFINITIONS

# v0.2.3a: SHA-256 of the promoted data/calibrations/wise_large_n_false_alarm.json
LARGE_N_SHA256 = "dd4f1b35d89435e23f34354e67b37b8d6674d0dd91162f9d87b14443d31ca7a0"
# v0.2.2b: SHA-256 of the promoted data/calibrations/unwise_w3_gate_withheld.json
UNWISE_GATE_SHA256 = "b49e997054726bcfebd5b7ba5ca255a4071c3627af9ce7f871eee2799302f238"

FAST_JOBS = {
    "lookback_window_t_sweep": {
        "n_points": 2,
        "geometries": ["thin_disk_2d"],
        "channels": ["radio"],
        "n_mc": 100,
    },
    "hephaistos_blend_recovery_grid": {
        "separations_arcsec": [1.0, 6.0],
        "flux_fractions": [0.5],
        "n_trials": 4,
    },
}


def _jobs():
    return [
        replace(j, parameters={**j.parameters, **FAST_JOBS[j.job_id]})
        if j.job_id in FAST_JOBS
        else j
        for j in JOB_DEFINITIONS
    ]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("desk")
    (tmp / "runs").mkdir()
    static = tmp / "dist"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>Fermi Desk</title>", "utf-8")
    app = create_app(
        ROOT,
        queue_path=tmp / "queue.sqlite",
        queue_out_dir=tmp / "queue_out",
        runs_dir=tmp / "runs",
        static_dir=static,
        compare_n_mc=1000,
        compare_n_importance=1024,
        lookback_grid_points=4,
        ir_n_trials=4,
        adversary_n_mc=200,
        seed_jobs=_jobs(),
    )
    return TestClient(app), tmp


@pytest.fixture(scope="module")
def client(env):
    return env[0]


def _ok(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------------------------------- reads
def test_health_reports_provenance(client):
    h = _ok(client, "/api/health")
    assert h["status"] == "ok" and h["validation_passed"] is True
    assert h["validation_checks_passed"] == h["validation_checks_total"] >= 30
    assert h["catalog_sha256"].startswith("c299d61d")
    assert h["wise_calibration_sha256"].startswith("2da2a234")
    assert h["receipt_schema_version"] == 7 and h["git_sha"]
    assert h["version"] == "0.5.0"  # v0.2.0-R6: one version string everywhere
    # v0.2.3: a read-write (loopback) server answers every seed and is not prewarmed.
    assert h["read_only"] is False and h["allowed_seeds"] is None and h["prewarmed"] is False
    # v0.2.3a: the promoted large-N campaign at the frozen Gate #1 floor, read from the file.
    assert h["large_n_control_sha256"] == LARGE_N_SHA256
    assert h["large_n_control_data_tier"] == "reproduced_archive"
    assert h["large_n_n_controls"] == 1248
    fa = h["large_n_false_alarm_3sigma"]
    assert (fa["n_flagged"], fa["n_stars"], fa["nominal_false_alarm"]) == (41, 1248, 0.0027)
    assert fa["rate"] == pytest.approx(41 / 1248)
    assert fa["clopper_pearson_95"] == pytest.approx([0.0237, 0.0443], abs=1e-4)
    # v0.1.2: live control-sample provenance, read from the verified calibration files.
    assert (h["n_controls"], h["n_calibration"], h["n_withheld"]) == (154, 77, 77)
    assert h["calibration_data_tier"] == "reproduced_archive"
    assert h["fits_gate2_data_tier"] == "reproduced_archive" and len(h["fits_gate2_sha256"]) == 64
    # v0.2.2b: the promoted unsmoothed unWISE W3 fresh-split gate, read from the verified file.
    assert h["unwise_gate_data_tier"] == "reproduced_archive"
    assert h["unwise_gate_sha256"] == UNWISE_GATE_SHA256
    assert (h["unwise_n_controls"], h["unwise_n_calibration"], h["unwise_n_withheld"]) == (
        252,
        126,
        126,
    )


def test_registry_groups_tiers_with_monoculture_audits(client):
    r = _ok(client, "/api/registry")
    t3 = {h["id"]: h for h in r["hypotheses"]["tier_3"]}
    assert set(t3) == {"zoo_hypothesis", "dark_forest"}
    for h in t3.values():
        assert h["is_quarantined"] and h["empirical_score"] is None
        assert set(h["monoculture_audit"]) >= {
            "required_compliance_fraction",
            "timescale_gyr",
            "defector_vulnerability",
        }
    assert {p["id"] for p in r["parameters"]} >= {"origin_rate_per_kpc2_gyr", "expansion_speed_c"}
    assert all("data_tier" in s for s in r["surveys"])


def test_radio_drilldown_targets_hip1692_and_beam_pairs(client):
    r = _ok(client, "/api/radio/drilldown")
    assert r["n_targets"] == len(r["targets"]) == 692
    keys = {
        "target_name",
        "ra_deg",
        "dec_deg",
        "dist_pc",
        "dist_source",
        "dist_legacy_pc",
        "eirp_min_w",
        "eirp_revision_factor",
    }
    assert keys <= set(r["targets"][0])
    hip = next(t for t in r["targets"] if t["target_name"] == "HIP 1692")
    assert hip["dist_pc"] == pytest.approx(788.7067) and hip["dist_legacy_pc"] == 23.0
    dists = {k: v["distance_pc"] for k, v in r["hip1692_audit"]["distances"].items()}
    assert sorted(round(d, 2) for d in dists.values()) == [23.0, 752.61, 788.71]
    assert len(r["beam_sharing_pairs"]) == 16


def test_infrared_drilldown_payload(client):
    r = _ok(client, "/api/infrared/drilldown?seed=42")
    res = r["results"]
    labels = {f["label"]: f["sigma_sys_arcsec"] for f in res["registration_floors"]}
    assert labels["legacy_baseline"] == 0.5
    assert labels["measured_reproduced_archive"] == pytest.approx(0.4356, abs=1e-4)
    assert res["floor_shift"]["centroid_recovery_delta"]
    b = res["small_sample_false_alarm_bounds"]
    assert b["withheld_at_measured_floor"]["n_flagged"] == 0
    assert b["calibration_in_sample_tail"]["n_flagged"] == 2
    assert b["withheld_with_no_floor"]["n_flagged"] == 11
    assert res["control_experiment"]["n_controls"] == 154
    assert "smoothing" in res["atlas_smoothing_caveat"]
    assert {a["candidate"] for a in res["anchor_benchmarks"]} == {"D", "E"}
    gate = res["real_fits_gate2"]
    assert gate["data_tier"] == "reproduced_archive" and gate["n_withheld"] == 77
    assert set(gate["screens"]) == {"centroid", "image", "naive_flux_excess"}
    side = res["blend_survival_side_by_side"]
    assert side["real_fits"]["data_tier"] == "reproduced_archive"
    assert side["synthetic"]["data_tier"] == "illustrative_calibration"
    assert res["data_tier"] == "illustrative_calibration"  # synthetic grid keeps its tier
    assert r["rng_seed"] == 42
    assert client.get("/api/infrared/drilldown?seed=-3").status_code == 422


def test_infrared_drilldown_exposes_the_promoted_unwise_w3_gate(client):
    """v0.2.2b: the unWISE W3 block and its three-source comparison, tiers never blended."""
    r = client.get("/api/infrared/drilldown?seed=42")
    assert r.status_code == 200, r.text
    res = r.json()["results"]
    u = res["unwise_w3_gate"]
    assert u["data_tier"] == "reproduced_archive" and u["file_sha256"] == UNWISE_GATE_SHA256
    assert len(u["code_git_sha"]) == 40 and u["rule_version"] == "unwise-gate-v1"
    assert (u["n_controls"], u["n_calibration"], u["n_withheld"]) == (252, 126, 126)
    assert u["frozen_before_withheld_fetch"] is True
    assert u["latest_calibration_fetch_utc"] < u["frozen_at_utc"] < u["earliest_withheld_fetch_utc"]
    assert u["conformal_alpha_requested"] == 0.01 and u["conformal_alpha_fallback"] is False
    assert set(u["screens"]) == {
        "centroid_locked",
        "centroid_fresh",
        "image_scalar_chi2",
        "image_gls_chi2",
        "image_scalar_conformal",
        "image_gls_conformal",
        "naive_flux_excess",
    }
    assert u["locked_sigma_sys_arcsec"] == pytest.approx(0.4356, abs=1e-4)
    assert u["fresh_sigma_sys"]["sigma_sys_arcsec"] != u["locked_sigma_sys_arcsec"]

    c = u["comparison"]
    src = c["sources"]
    assert set(src) == {"unwise_w3", "allwise_atlas_gate2", "synthetic_gaussian"}
    assert (
        src["unwise_w3"]["data_tier"]
        == src["allwise_atlas_gate2"]["data_tier"]
        == ("reproduced_archive")
    )
    assert src["synthetic_gaussian"]["data_tier"] == "illustrative_calibration"
    assert c["nominal_w3_fwhm_arcsec"] == src["synthetic_gaussian"]["psf_fwhm_arcsec"] == 6.5
    gate2 = res["real_fits_gate2"]
    assert (
        src["allwise_atlas_gate2"]["psf_fwhm_arcsec"]
        == (gate2["empirical_psf"]["fwhm_gaussian_arcsec"])
    )
    assert src["allwise_atlas_gate2"]["psf_fwhm_arcsec"] == pytest.approx(13.69, abs=5e-3)
    assert src["unwise_w3"]["psf_fwhm_arcsec"] == u["empirical_psf"]["fwhm_gaussian_arcsec"]
    assert src["unwise_w3"]["pixel_scale_arcsec"] == 2.75
    assert len(src["unwise_w3"]["pixel_covariance_lag1_correlation"]) == 2
    assert src["allwise_atlas_gate2"]["pixel_covariance_lag1_correlation"] is None

    image = {row["screen"]: row for row in c["image_screens"]}
    assert list(image) == [
        "image_scalar_chi2",
        "image_gls_chi2",
        "image_scalar_conformal",
        "image_gls_conformal",
    ]
    assert [(r_["statistic"], r_["threshold_rule"]) for r_ in image.values()] == [
        ("scalar", "chi2"),
        ("gls", "chi2"),
        ("scalar", "conformal"),
        ("gls", "conformal"),
    ]
    floors = {row["screen"]: row for row in c["centroid_floors"]}
    assert list(floors) == ["centroid_locked", "centroid_fresh"]
    for name, row in {**image, **floors}.items():
        cell = row["unwise_w3"]
        assert cell == {
            "n_stars": 126,
            "null_false_alarm": u["screens"][name]["null_false_alarm"],
            "blend_survival_within_3p25_arcsec": u["screens"][name][
                "blend_survival_within_3p25_arcsec"
            ],
            "arm_b_false_rejection_pooled": u["screens"][name]["arm_b_false_rejection_pooled"],
        }
        fa = cell["null_false_alarm"]
        lo, hi = fa["clopper_pearson_95"]  # Clopper-Pearson 95% bounds on the withheld null FA
        assert fa["n"] == 126 and 0.0 <= lo <= fa["rate"] <= hi <= 1.0
        assert row["calibration_false_alarm_in_sample"]["n"] == 126
    # Gate #2 and the synthetic grid appear only where they applied the same rule.
    like = image["image_scalar_chi2"]
    assert like["counterpart"] == "image"
    assert (
        like["allwise_atlas_gate2"]["null_false_alarm"]
        == gate2["screens"]["image"]["null_false_alarm"]
    )
    assert like["allwise_atlas_gate2"]["null_false_alarm"]["k"] == 5  # Gate #2: 5/77
    assert like["allwise_atlas_gate2"]["blend_survival_within_3p25_arcsec"] == pytest.approx(
        0.934, abs=5e-4
    )
    assert like["synthetic_gaussian"]["arm_b_false_rejection_pooled"] is None
    assert (
        floors["centroid_locked"]["allwise_atlas_gate2"]["null_false_alarm"]
        == (gate2["screens"]["centroid"]["null_false_alarm"])
    )
    for name in ("image_gls_chi2", "image_scalar_conformal", "image_gls_conformal"):
        assert image[name]["allwise_atlas_gate2"] is None
        assert image[name]["synthetic_gaussian"] is None and image[name]["counterpart"] is None
    assert floors["centroid_fresh"]["allwise_atlas_gate2"] is None
    assert floors["centroid_locked"]["sigma_sys_source"] == "locked"
    assert floors["centroid_fresh"]["sigma_sys_arcsec"] == u["fresh_sigma_sys"]["sigma_sys_arcsec"]
    for name in ("image_scalar_conformal", "image_gls_conformal"):
        assert image[name]["alpha_guaranteed"] == pytest.approx(1 / 127)

    prov = c["provenance"]
    assert prov["file_sha256"] == UNWISE_GATE_SHA256 and prov["n_gate1_star_overlap"] == 0
    assert (prov["n_fresh_stars"], prov["n_gate1_stars"], prov["n_patches"]) == (252, 154, 16)
    assert prov["disjoint_from_gate1_sha256"].startswith("2da2a234")
    assert prov["min_abs_b_deg"] > 30.0
    assert prov["frozen_at_utc"] < prov["earliest_withheld_fetch_utc"]
    # Ruling v0.2.1-R4: no Gaia id anywhere in the block is a JSON number.
    for key, value in _walk(u):
        if key == "gaia_dr3_source_id":
            assert isinstance(value, str) and value.isdigit(), value
        if isinstance(value, int) and not isinstance(value, bool):
            assert abs(value) <= MAX_SAFE_JSON_INT, (key, value)
    import re

    assert re.search(r'"gaia_dr3_source_id":\s*[0-9-]', r.text) is None
    assert re.search(r'"star_ids":\s*\[\s*[0-9]', r.text) is None
    # The synthetic grid keeps its own tier; the IR drill-down tier is unchanged.
    assert res["data_tier"] == "illustrative_calibration"
    assert res["blend_survival_side_by_side"]["real_fits"]["data_tier"] == "reproduced_archive"


def test_adversary_receipt(client):
    r = _ok(client, "/api/adversary?seed=42")
    checks = {f["check"]: f for f in r["results"]["findings"]}
    assert checks["local_approximation"]["status"] == "finding"
    # v0.2.1: the merge-policy audit runs with the feed and cites its sources.
    overlap = checks["pointing_overlap"]
    assert overlap["status"] == "pass" and overlap["citations"]
    assert overlap["details"]["keep_first_refused_by_registry"] is True
    assert len(checks["duplicate_pointings"]["details"]["beam_sharing_pairs"]) == 16
    assert all(f["repro_command"].endswith("--seed 42") for f in checks.values())
    assert checks["hip1692_distance_revision"]["citations"]
    assert len(r["results_sha256"]) == 64
    # v0.2.1c (ruling v0.2.1-R5): the catalog declination sign-flip audit is in the feed,
    # next to HIP 1692 and the 16 beam-sharing pairs, citing its claim file.
    flip = checks["catalog_dec_sign_audit"]
    assert (flip["status"], flip["severity"]) == ("finding", "warning")
    assert any("Isaacson et al. 2017" in c for c in flip["citations"])
    d = flip["details"]
    assert d["n_affected_targets"] == 14 and len(d["affected_targets"]) == 14
    assert d["locked_catalog"]["sha256"].startswith("c299d61d")
    assert d["locked_catalog"]["modified_by_this_audit"] is False
    assert d["band_census"]["n_targets_in_mirror_band"] == 0
    ids = [t["gaia_dr3_source_id"] for t in d["affected_targets"]]
    assert sum(i is None for i in ids) == 3  # three targets have no Gaia DR3 id in the catalog
    assert all(i is None or (isinstance(i, str) and i.isdigit()) for i in ids)
    assert {c["target_name"] for c in d["northern_controls"]} == {"HIP 59608", "HIP 92283"}
    (sec,) = d["secondary_discrepancies"]
    assert len(sec["records"]) == 3 and sec["inherited_by_locked_catalog"] is False
    # v0.4.1: BL-692 GBT pointing-header audit & VLA COSMIC Table 3 integrity gate.
    hdr = checks["bl692_pointing_headers"]
    assert (hdr["status"], hdr["severity"]) == ("finding", "warning")
    assert hdr["citations"] and hdr["details"]["n_total_audited"] == 17
    assert hdr["details"]["isaacson_minus_10"]["n_confirmed_south"] == 13
    assert [a["target_name"] for a in hdr["details"]["isaacson_minus_10"]["anomalies"]] == [
        "HIP 76219"
    ]
    cosmic = checks["cosmic_table3_integrity"]
    assert (cosmic["status"], cosmic["severity"]) == ("finding", "warning")
    assert any("Myburgh et al. 2026" in c for c in cosmic["citations"])
    assert cosmic["details"]["ingest_gate_status"] == "hold_physical_eirp_ingest"
    assert (
        cosmic["details"]["flux_eirp_consistency"]["target_gaia_dr3_source_id"]
        == "3073619025268414208"
    )


def test_runs_feed_lists_receipts_newest_first(env):
    client, tmp = env
    (tmp / "runs" / "a.json").write_text('{"kind": "adversary", "rng_seed": 1}', "utf-8")
    (tmp / "runs" / "broken.json").write_text("{not json", "utf-8")
    r = _ok(client, "/api/runs")
    assert r["limit"] == 50
    assert [x["kind"] for x in r["runs"]] == ["adversary"]  # unparsable receipts skipped


# --------------------------------------------------------------------- compare
def test_compare_default_is_verified_and_opt_in_folds_illustrative(client):
    d = client.post("/api/compare", json={"seed": 42})
    assert d.status_code == 200, d.text
    d = d.json()
    assert d["headline_policy"] == "verified_channels_only"
    head = d["receipt"]["results"]["headline"]["headline"]
    assert head["terms"] == ["earth_unreached", "radio"]
    i = client.post("/api/compare", json={"seed": 42, "include_illustrative": True}).json()
    assert i["headline_policy"] == "including_illustrative_channels"
    assert i["headline_log10_bf"] != d["headline_log10_bf"]
    again = client.post("/api/compare", json={"seed": 42})
    assert again.json()["cached"] is True
    assert again.json()["receipt"] == d["receipt"]  # deterministic cache hit


def test_compare_distance_scaled_returns_exclusion_notes(client):
    r = client.post("/api/compare", json={"radio_mode": "distance_scaled_eirp"}).json()
    notes = {n["channel"]: n for n in r["headline_exclusion_notes"]}
    assert "radio" in notes and "luminosity function" in notes["radio"]["reasons"][0]


def test_compare_never_scores_tier3_and_flags_local_validity(client):
    rec = client.post("/api/compare", json={}).json()["receipt"]["results"]
    assert {"zoo_hypothesis", "dark_forest"}.isdisjoint(rec["hypotheses"])
    assert {q["hypothesis_id"] for q in rec["tier3_quarantine"]} == {
        "zoo_hypothesis",
        "dark_forest",
    }
    assert all(q["empirical_score"] is None for q in rec["tier3_quarantine"])
    fast = rec["hypotheses"]["rare_fast_expanders"]["expansion"]
    assert fast["local_approximation_valid"] is False
    assert fast["t_valid_kyr"] == pytest.approx(52.2, abs=0.05)


@pytest.mark.parametrize(
    "body",
    [
        {"geometry_mode": "disk"},
        {"seed": "42"},
        {"seed": -1},
        {"seed": 2**40},
        {"channels": []},
        {"channels": ["radio", "radio"]},
        {"channels": ["xray"]},
        {"include_illustrative": "yes"},
        {"unknown_field": 1},
    ],
)
def test_compare_rejects_invalid_requests(client, body):
    assert client.post("/api/compare", json=body).status_code == 422


# ----------------------------------------------------------------------- queue
def test_queue_lists_split_tiers(client):
    q = _ok(client, "/api/queue")
    t1, t0 = q["tier1_archival"], q["tier0_compute"]
    assert t1[0]["job_id"] == "wise_independent_control_fields"
    assert [j["utility_score"] for j in t1] == sorted(
        (j["utility_score"] for j in t1), reverse=True
    )
    assert t1[0]["linked_evidence"]["withheld_at_measured_floor"]["n_stars"] == 77
    assert t1[0]["commands"]["script"] == (
        "uv run python scripts/run_wise_large_n_controls.py --dry-run"
    )
    # v0.2.1: the background-extension job points at its opt-in script, offline mode only.
    bg = next(j for j in t1 if j["job_id"] == "wlodarczyk_sroka_288k_background_extension")
    assert bg["archival_script"] == "scripts/fetch_wlodarczyk_sroka_288k.py"
    assert bg["commands"]["script"].endswith("fetch_wlodarczyk_sroka_288k.py --dry-run")
    # v0.2.1b: executed live and promoted, so the job is completed BY its pinned artifact;
    # the registered synthetic-proxy prediction stays in expected_eig_bits.
    pin = _ok(client, "/api/health")["background_summary_sha256"]
    assert bg["status"] == "completed" and bg["output_sha256"] == pin and len(pin) == 64
    assert len(bg["code_git_sha"]) == 40 and bg["commands"]["report"].endswith("background-field")
    assert bg["expected_eig_bits"] == pytest.approx(0.0145226, rel=1e-4)
    ev = bg["linked_evidence"]
    assert ev["kind"] == "background_field_eig" and ev["summary_sha256"] == pin
    assert ev["summary_data_tier"] == "reproduced_archive" and ev["n_background_stars"] == 119947
    assert {r["radio_mode"] for r in ev["comparison"]} == {
        "distance_scaled_eirp",
        "flat_probability",
    }
    assert "692" in ev["statement"] and "1,327" in ev["statement"] and "288,315" in ev["statement"]
    # v0.2.3a: the WISE control-fields job is completed BY the pinned large-N artifact. Its
    # registered prediction (1.058 bits for 200,000 controls) stays; the Gate #1 small-sample
    # bounds keep their keys and the realized outcome is linked beside them.
    wise = t1[0]
    assert wise["status"] == "completed" and wise["output_sha256"] == LARGE_N_SHA256
    assert len(wise["code_git_sha"]) == 40 and wise["rng_seed"] == 42
    assert wise["expected_eig_bits"] == pytest.approx(1.0584, abs=1e-4)
    assert wise["commands"]["report"] == "uv run fermi-desk ir-drilldown --seed 42"
    assert wise["archival_script"] == "scripts/run_wise_large_n_controls.py"
    big = wise["linked_evidence"]["large_n_control_campaign"]
    assert big["kind"] == "large_n_false_alarm" and big["artifact_sha256"] == LARGE_N_SHA256
    assert big["artifact_data_tier"] == "reproduced_archive" and big["n_withheld"] == 1248
    assert big["false_alarm_locked_floor"]["3"]["n_flagged"] == 41
    assert big["false_alarm_locked_floor"]["5"]["n_flagged"] == 15
    assert big["predicted_eig_bits"] == pytest.approx(1.0584, abs=1e-4)
    assert big["predicted_n_control_stars"] == 200000
    assert big["realized"]["commensurability"]["commensurable"] is False
    assert big["n_shared_with_gate1"] == big["n_shared_with_unwise"] == 0
    assert "41/1248" in big["statement"] and "200,000" in big["statement"]
    assert all(j["expected_eig_bits"] == 0.0 and j["diagnostic_impact"] for j in t0)
    assert [j["diagnostic_priority"] for j in t0] == sorted(j["diagnostic_priority"] for j in t0)
    assert "queue.sqlite" in q["queue_path"]


def test_tier1_run_is_refused_with_script_path(client):
    r = client.post("/api/queue/wise_independent_control_fields/run", json={"seed": 42})
    assert r.status_code == 400
    assert r.json()["detail"]["archival_script"] == "scripts/run_wise_large_n_controls.py"


def test_tier0_run_then_replay_matches(env):
    client, tmp = env
    run = client.post(
        "/api/queue/lookback_window_t_sweep/run",
        json={"seed": 42, "contributor": "local-desk-ui"},
    )
    assert run.status_code == 200, run.text
    run = run.json()
    assert run["job"]["status"] == "completed" and run["job"]["claimed_by"] == "local-desk-ui"
    assert run["output_json"]["results"]["thresholds"]
    rep = client.post("/api/queue/lookback_window_t_sweep/replay").json()
    assert rep["match"] is True
    assert rep["recorded_sha256"] == rep["replayed_sha256"] == run["output_sha256"]
    # a completed job is not silently re-run
    assert client.post("/api/queue/lookback_window_t_sweep/run", json={}).status_code == 409
    assert not (ROOT / "runs" / "queue_out").exists()
    assert (tmp / "queue.sqlite").is_file()


@pytest.mark.parametrize("job_id", ["no_such_job", "..", "UPPER", "a" * 200])
def test_unknown_or_malformed_job_ids_are_404(client, job_id):
    # ".." is normalised away by the URL layer (405, never reaches the handler)
    assert client.post(f"/api/queue/{job_id}/run", json={}).status_code in (404, 405)


def test_bad_contributor_rejected(client):
    r = client.post("/api/queue/disk_scale_height_sweep/run", json={"contributor": "<script>"})
    assert r.status_code == 422


# -------------------------------------------------------------------- static
def test_static_bundle_and_api_share_one_app(client):
    r = client.get("/")
    assert r.status_code == 200 and "Fermi Desk" in r.text
    assert client.get("/api/health").status_code == 200
    cors = client.options(
        "/api/health",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert cors.headers.get("access-control-allow-origin") == "http://localhost:5173"
    evil = client.options(
        "/api/health",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in evil.headers


def test_json_safe_maps_non_finite_to_null():
    import numpy as np

    assert json_safe({"a": float("inf"), "b": [np.float64("nan"), np.int64(3)]}) == {
        "a": None,
        "b": [None, 3],
    }


# ------------------------------------------------------ v0.1.1 launch safety
def test_health_reports_read_write_mode_by_default(client):
    assert _ok(client, "/api/health")["read_only"] is False


def _preseed(path):
    """Seed a queue database the way an image build does, then make the file read-only."""
    from fermi_desk.queue.store import JobStore
    from fermi_desk.registry import load_factor_graph

    store = JobStore(path)
    try:
        store.seed(load_factor_graph(ROOT), _jobs())
    finally:
        store.close()
    path.chmod(0o444)


@pytest.fixture(scope="module")
def ro_env(tmp_path_factory):
    """A public-host app: read-only, default seed allowlist, pre-seeded 0444 queue."""
    tmp = tmp_path_factory.mktemp("desk_ro")
    _preseed(tmp / "queue.sqlite")
    app = create_app(
        ROOT,
        queue_path=tmp / "queue.sqlite",
        queue_out_dir=tmp / "queue_out",
        runs_dir=tmp / "runs",
        compare_n_mc=1000,
        compare_n_importance=1024,
        lookback_grid_points=4,
        ir_n_trials=4,
        adversary_n_mc=200,
        seed_jobs=_jobs(),
        read_only=True,
    )
    return TestClient(app), tmp


def test_read_only_health_flag_and_403_on_run_and_replay(ro_env):
    client, tmp = ro_env
    assert _ok(client, "/api/health")["read_only"] is True
    before = {j["job_id"]: j["status"] for j in _ok(client, "/api/queue")["tier0_compute"]}
    for path, body in (
        ("/api/queue/lookback_window_t_sweep/run", {"seed": 42}),
        ("/api/queue/lookback_window_t_sweep/replay", None),
        ("/api/queue/no_such_job/run", {}),  # refused before any job lookup
        ("/api/queue/wise_independent_control_fields/run", {}),
    ):
        r = client.post(path, json=body)
        assert r.status_code == 403, (path, r.text)
        assert r.json()["detail"] == (
            "Server is running in read-only mode; run or replay jobs locally via CLI."
        )
    after = {j["job_id"]: j["status"] for j in _ok(client, "/api/queue")["tier0_compute"]}
    assert after == before and set(after.values()) == {"open"}
    assert not (tmp / "queue_out").exists()
    # reads are unaffected
    assert client.post("/api/compare", json={"channels": ["radio"]}).status_code == 200


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("127.0.0.1", True),
        ("localhost", True),
        ("::1", True),
        ("[::1]", True),
        ("127.0.0.2", True),
        ("0.0.0.0", False),
        ("::", False),
        ("192.168.1.10", False),
        ("desk.example.org", False),
    ],
)
def test_loopback_host_classification(host, loopback):
    assert is_loopback_host(host) is loopback


def _serve(monkeypatch, *args):
    import uvicorn
    from typer.testing import CliRunner

    from fermi_desk.cli import app as cli_app

    launched = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: launched.append((app, kw)))
    return CliRunner().invoke(cli_app, ["serve", *args]), launched


def test_serve_refuses_public_bind_without_read_only(monkeypatch):
    result, launched = _serve(monkeypatch, "--host", "0.0.0.0")
    assert result.exit_code != 0 and launched == []
    assert "--read-only" in result.output and "Refusing" in result.output


def test_serve_public_bind_with_read_only_starts_a_read_only_app(monkeypatch):
    result, launched = _serve(monkeypatch, "--host", "0.0.0.0", "--read-only", "--port", "8799")
    assert result.exit_code == 0, result.output
    ((app, kw),) = launched
    assert kw == {"host": "0.0.0.0", "port": 8799}
    assert TestClient(app).post("/api/queue/disk_scale_height_sweep/replay").status_code == 403


def test_eirp_sweep_cpu_estimate_is_240s(client):
    (job,) = [j for j in JOB_DEFINITIONS if j.job_id == "eirp_luminosity_function_sweep"]
    assert job.est_cpu_seconds == 240.0
    t0 = {j["job_id"]: j for j in _ok(client, "/api/queue")["tier0_compute"]}
    assert t0["eirp_luminosity_function_sweep"]["est_cpu_seconds"] == 240.0


def test_reseed_refreshes_stale_cpu_estimate_without_touching_state(tmp_path):
    from fermi_desk.queue.store import JobStore
    from fermi_desk.registry import load_factor_graph

    graph = load_factor_graph(ROOT)
    s = JobStore(tmp_path / "queue.sqlite")
    try:
        s.seed(graph, _jobs())
        s.conn.execute(
            "UPDATE jobs SET est_cpu_seconds=30.0, status='claimed', claimed_by='x' "
            "WHERE job_id='eirp_luminosity_function_sweep'"
        )
        s.conn.commit()
        # v0.2.1: a queue seeded before the fetch script existed gets its pointer refreshed.
        s.conn.execute(
            "UPDATE jobs SET archival_script='(not yet written)' "
            "WHERE job_id='wlodarczyk_sroka_288k_background_extension'"
        )
        s.conn.commit()
        assert s.seed(graph, _jobs()) == []
        row = s.get("eirp_luminosity_function_sweep")
        assert row["est_cpu_seconds"] == 240.0
        assert row["status"] == "claimed" and row["claimed_by"] == "x"
        bg = s.get("wlodarczyk_sroka_288k_background_extension")
        assert bg["archival_script"] == "scripts/fetch_wlodarczyk_sroka_288k.py"
        # v0.2.1b: the promoted, pinned artifact completes the job; its registered EIG
        # prediction is untouched (tests/test_background_field.py covers the transitions).
        assert bg["status"] == "completed" and len(bg["output_sha256"]) == 64
        assert bg["expected_eig_bits"] == pytest.approx(0.0145226, rel=1e-4)
    finally:
        s.close()


# ------------------------------------------- v0.2.0: finite disk & lookback marginalisation
FINITE = {"geometry_mode": "finite_disk_3d", "channels": ["radio"]}


def _post(client, body):
    r = client.post("/api/compare", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_compare_default_response_is_intact_and_echoes_new_defaults(client):
    """Landing defaults are the v0.1.2 run: thin disk, fixed T, verified headline."""
    d = _post(client, {})
    assert d["request"] == {
        "geometry_mode": "thin_disk_2d",
        "radio_mode": "flat_probability",
        "condition_on_earth_unreached": True,
        "channels": ["radio", "infrared", "solar_system"],
        "include_illustrative": False,
        "seed": 42,
        "disk_profile": "uniform",
        "marginalize_lookback": False,
        "pointing_merge_policy": "reject_duplicate_pointing_group",
    }
    rec = d["receipt"]
    assert rec["geometry_mode"] == "thin_disk_2d" and rec["receipt_schema_version"] == 7
    assert rec["pointing_merge_policy"] == "reject_duplicate_pointing_group"
    assert rec["merge_provenance"] is None  # the default policy never merges
    assert d["headline_policy"] == "verified_channels_only"
    assert rec["results"]["headline"]["headline"]["terms"] == ["earth_unreached", "radio"]
    assert "lookback_marginalization" not in rec and "disk_profile" not in rec
    assert "lookback_marginalization" not in rec["results"]
    fast = rec["results"]["hypotheses"]["rare_fast_expanders"]["expansion"]
    assert fast["local_approximation_valid"] is False and "local_approx" not in fast
    assert fast["t_valid_kyr"] == pytest.approx(52.185, abs=5e-4)
    # explicit defaults are the same request (same cache entry, same receipt)
    again = _post(client, {"disk_profile": "uniform", "marginalize_lookback": False})
    assert again["cached"] is True and again["receipt"] == rec


def test_compare_finite_disk_clears_local_approx_violation(client):
    d = _post(client, FINITE)
    assert d["request"]["geometry_mode"] == "finite_disk_3d"
    assert d["request"]["disk_profile"] == "uniform"
    rec = d["receipt"]
    assert rec["geometry_mode"] == "finite_disk_3d" and rec["disk_profile"] == "uniform"
    assert d["headline_policy"] == "verified_channels_only"
    hyps = rec["results"]["hypotheses"]
    fast = hyps["rare_fast_expanders"]["expansion"]
    assert fast["local_approximation_valid"] is True
    assert fast["local_approx"] == "valid_finite_galaxy"
    assert (
        fast["t_valid_kyr"] is None and "finite Galactic disk" in fast["local_validity_criterion"]
    )
    assert fast["finite_disk"]["galactic_disk_radius_kpc"] == 15.0
    assert fast["finite_disk"]["solar_galactocentric_distance_kpc"] == 8.178
    # same hypothesis under the infinite thick disk: still VIOLATED, and far more reachable
    thick = _post(client, {"geometry_mode": "thick_disk_3d", "channels": ["radio"]})["receipt"]
    t_fast = thick["results"]["hypotheses"]["rare_fast_expanders"]["expansion"]
    assert t_fast["local_approximation_valid"] is False
    assert t_fast["t_valid_kyr"] == pytest.approx(52.185, abs=5e-4)
    assert fast["p_earth_reached"] < 0.05 * t_fast["p_earth_reached"]
    # finite-disk reach numbers carry their Monte Carlo error
    fd = hyps["frequent_slow_expanders"]["radio"]["finite_disk_reach"]
    assert fd["n_importance_samples"] == 1024 and fd["expected_reached_se"] > 0
    assert {"zoo_hypothesis", "dark_forest"}.isdisjoint(hyps)


def test_compare_disk_profile_is_applied_to_finite_disk_and_cache_keyed(client):
    uni = _post(client, FINITE)
    exp = _post(client, {**FINITE, "disk_profile": "exponential"})
    assert exp["cached"] is False and exp["receipt"]["disk_profile"] == "exponential"
    p = {
        k: v["receipt"]["results"]["hypotheses"]["rare_fast_expanders"]["expansion"]
        for k, v in (("uniform", uni), ("exponential", exp))
    }
    assert p["exponential"]["finite_disk"]["disk_profile"] == "exponential"
    assert p["exponential"]["finite_disk"]["radial_scale_length_kpc"] == 2.6
    assert p["exponential"]["p_earth_reached"] != p["uniform"]["p_earth_reached"]
    assert p["exponential"]["local_approx"] == "valid_finite_galaxy"
    # exact cache keying on the full request: each profile is its own entry
    assert _post(client, {**FINITE, "disk_profile": "exponential"})["cached"] is True
    assert _post(client, FINITE)["cached"] is True
    # validated but not applied outside finite_disk_3d: identical results to the default
    thin = _post(client, {"channels": ["radio"]})
    thin_exp = _post(client, {"channels": ["radio"], "disk_profile": "exponential"})
    assert thin_exp["request"]["disk_profile"] == "exponential"
    assert thin_exp["receipt"]["results"] == thin["receipt"]["results"]
    assert thin_exp["receipt"]["config"]["disk_profile"] == "uniform"


def test_compare_marginalize_lookback(client):
    fixed = _post(client, {"channels": ["radio"]})
    marg = _post(client, {"channels": ["radio"], "marginalize_lookback": True})
    assert marg["cached"] is False and marg["request"]["marginalize_lookback"] is True
    rec = marg["receipt"]
    lm = rec["lookback_marginalization"]
    assert lm["parameter"] == "lookback_window_gyr"
    assert lm["prior"]["type"] == "log_uniform"
    assert lm["prior"]["effective_bounds_gyr"] == [5.0e-5, 1.0e-2]
    assert lm["quadrature"]["n_points"] == 4 == len(lm["quadrature"]["weights"])
    assert sum(lm["quadrature"]["weights"]) == pytest.approx(1.0, abs=1e-12)
    assert rec["config"]["marginalize_lookback"] is True
    assert marg["headline_policy"] == "verified_channels_only"
    head = rec["results"]["headline"]["headline"]
    assert head["terms"] == ["earth_unreached", "radio"]
    assert marg["headline_log10_bf"] != fixed["headline_log10_bf"]
    fs = rec["results"]["hypotheses"]["frequent_slow_expanders"]
    assert len(fs["lookback_marginalization"]["per_node"]) == 4
    assert fs["parameters"]["lookback_window_gyr"]["value"] is None
    # the infinite disk is still flagged: rare/fast is VIOLATED on part of the grid
    fast = rec["results"]["hypotheses"]["rare_fast_expanders"]["expansion"]
    assert fast["local_approximation_valid"] is False and fast["local_approx"] == "VIOLATED"
    assert fast["local_approx_nodes_violated"] >= 1
    assert _post(client, {"channels": ["radio"], "marginalize_lookback": True})["cached"] is True
    # combined with the finite disk the violation clears on every node
    both = _post(client, {**FINITE, "marginalize_lookback": True})["receipt"]
    b_fast = both["results"]["hypotheses"]["rare_fast_expanders"]["expansion"]
    assert b_fast["local_approx"] == "valid_finite_galaxy" and b_fast["t_valid_kyr"] is None
    assert b_fast["local_approx_nodes_violated"] == 0


@pytest.mark.parametrize(
    "body",
    [
        {"geometry_mode": "finite_disk"},
        {"geometry_mode": "finite_disk_2d"},
        {"geometry_mode": "FINITE_DISK_3D"},
        {"geometry_mode": "finite_disk_3d", "disk_profile": "sech2"},
        {"disk_profile": "Uniform Slab"},
        {"disk_profile": None},
        {"disk_profile": 1},
        {"marginalize_lookback": "yes"},
        {"marginalize_lookback": 1},
        {"marginalize_lookback": None},
        {"geometry_mode": "finite_disk_3d", "lookback_grid_points": 64},
        {"geometry_mode": "finite_disk_3d", "n_importance": 10},
    ],
)
def test_compare_rejects_invalid_v020_requests(client, body):
    assert client.post("/api/compare", json=body).status_code == 422


def test_health_and_registry_expose_v020_parameters_offline(client):
    h = _ok(client, "/api/health")
    assert h["status"] == "ok" and h["validation_checks_passed"] == h["validation_checks_total"]
    assert h["validation_checks_total"] >= 38 and h["receipt_schema_version"] == 7
    r = _ok(client, "/api/registry")
    params = {p["id"]: p for p in r["parameters"]}
    assert params["galactic_disk_radius_kpc"]["default"] == 15.0
    assert params["solar_galactocentric_radius_kpc"]["default"] == 8.178
    assert params["galactic_radial_scale_length_kpc"]["default"] == 2.6
    for pid in ("galactic_disk_radius_kpc", "galactic_radial_scale_length_kpc"):
        assert params[pid]["unit"] == "kpc" and params[pid]["geometry_modes"] == ["finite_disk_3d"]
    assert params["lookback_window_gyr"]["marginalization_prior_bounds"] == [5.0e-5, 1.0e-2]
    assert params["disk_scale_height_pc"]["geometry_modes"] is None


# ------------------------------- v0.2.1: merge policy at the API boundary, version sync
def test_compare_refuses_keep_first_with_an_explicit_domain_error(client):
    r = client.post("/api/compare", json={"pointing_merge_policy": "keep_first"})
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "MergePolicyError"
    assert "keep_first" in body["detail"] and "load order" in body["detail"]
    for bad in ("keep_last", "union", "", None, 1):
        assert client.post("/api/compare", json={"pointing_merge_policy": bad}).status_code == 422


def test_compare_accepts_union_policy_and_reports_no_merge_without_an_extension(client):
    """union_targets_by_pointing is a valid request. While no survey declares a parent
    pointing (v0.2.1a) it has nothing to merge and the run is the single-survey run
    (identical results, merge_provenance null); once v0.2.1b pins a background extension
    the same request must carry a merge_provenance instead."""
    from fermi_desk.registry import load_factor_graph

    base = {"channels": ["radio"], "seed": 7}
    plain = _post(client, base)["receipt"]
    d = _post(client, {**base, "pointing_merge_policy": "union_targets_by_pointing"})
    rec = d["receipt"]
    assert d["request"]["pointing_merge_policy"] == "union_targets_by_pointing"
    assert rec["pointing_merge_policy"] == "union_targets_by_pointing"
    assert rec["held_out_extension_surveys"] == []  # union never holds an extension out
    if any(s.is_pointing_extension for s in load_factor_graph(ROOT).surveys.values()):
        assert rec["merge_provenance"]["policy"] == "union_targets_by_pointing"
    else:
        assert rec["merge_provenance"] is None
        assert rec["results"] == plain["results"]
        assert [s["id"] for s in rec["active_surveys"]] == ["bl_enriquez_2017_692"]


def test_version_is_synchronised_across_pyproject_package_and_api(client, env):
    """v0.2.0-R6: pyproject.toml is the single source; the package, the installed
    distribution metadata, the FastAPI app, /openapi.json and /api/health all agree."""
    import tomllib
    from importlib.metadata import version as installed_version

    import fermi_desk

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    declared = pyproject["project"]["version"]
    assert declared == "0.5.0"
    assert fermi_desk.__version__ == declared
    assert installed_version("fermi-desk") == declared, "stale install: run `uv sync`"
    assert client.app.version == declared
    assert _ok(client, "/openapi.json")["info"]["version"] == declared
    assert _ok(client, "/api/health")["version"] == declared
    # The version is not written anywhere else in the package sources.
    for path in (ROOT / "src" / "fermi_desk").rglob("*.py"):
        text = path.read_text("utf-8")
        assert 'version="0.' not in text and '__version__ = "' not in text, path


# ----------------------------- v0.2.1b: promoted background field, R2 guard, string Gaia ids
MAX_SAFE_JSON_INT = 2**53 - 1
BG_JOB = "wlodarczyk_sroka_288k_background_extension"


def _walk(obj, key=None):
    """Yield (key, scalar) for every scalar in a JSON payload (lists inherit their key)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, k)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, key)
    else:
        yield key, obj


def test_health_exposes_the_promoted_background_sha_and_tier(client):
    from fermi_desk.registry import load_factor_graph

    h = _ok(client, "/api/health")
    survey = load_factor_graph(ROOT).surveys["bl_gbt_lband_background_gaia_dr3"]
    assert h["background_survey_id"] == survey.id
    assert h["background_summary_sha256"] == survey.background_summary_sha256
    assert h["background_summary_data_tier"] == "reproduced_archive"
    assert len(h["background_summary_code_git_sha"]) == 40
    assert (h["n_background_stars"], h["n_suspected_unmatched_primary"]) == (119947, 49)
    # v0.2.1c (ruling v0.2.1-R5): the pinned pointing-correction overlay and its state.
    assert h["pointing_corrections_path"] == survey.pointing_corrections_path
    assert h["pointing_corrections_sha256"] == survey.pointing_corrections_sha256
    assert (h["n_corrected_pointings"], h["n_uncorrected_flipped_cones"]) == (14, 0)
    assert h["status"] == "ok" and h["validation_checks_total"] >= 41
    assert h["catalog_sha256"].startswith("c299d61d")  # the locked primaries are untouched


def test_radio_drilldown_exposes_the_background_field_extension(client):
    r = client.get("/api/radio/drilldown")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["n_targets"] == 692  # the primary drill-down is unchanged
    bf = d["background_field"]
    assert bf["promoted"] is True
    prov = bf["provenance"]
    health = _ok(client, "/api/health")
    assert prov["file_sha256"] == health["background_summary_sha256"]
    assert prov["data_tier"] == "reproduced_archive" and len(prov["code_git_sha"]) == 40
    assert all(len(s) == 40 for s in prov["cone_cache_code_git_shas"])
    assert (prov["n_pointings"], prov["beam_fwhm_arcmin"], prov["cone_radius_arcmin"]) == (
        692,
        8.4,
        4.2,
    )
    assert (prov["n_background_stars"], prov["n_cells"]) == (119947, 46888)
    assert prov["query_window_utc"][0] < prov["query_window_utc"][1] < prov["assembled_at_utc"]
    # Distance cuts and de-duplication counters, including the reported suspected primaries.
    cuts, mp, da = prov["distance_cuts"], prov["merge_provenance"], prov["dedup_audit"]
    assert (cuts["n_cone_sightings_raw"], cuts["n_dropped_beyond_d_max"]) == (258927, 132)
    assert (mp["n_dedup_gaia_id"], mp["n_dedup_angular_fallback"]) == (4281, 106)
    assert (mp["n_multi_beam_resolved"], mp["n_background_absorbed_by_primary"]) == (3764, 647)
    assert da["n_duplicate_gaia_ids_vs_primary"] == 0
    assert (da["n_suspected_unmatched_primary"], da["n_suspected_unmatched_primary_stars"]) == (
        49,
        47,
    )
    assert "ruling v0.2.1-R3" in da["suspected_unmatched_primary_policy"]
    assert len(bf["suspected_unmatched_primary"]) == 49
    # Scope contrast against the published catalogue.
    pub, got = prov["scope"]["published"], prov["scope"]["retrieved"]
    assert (pub["n_pointings"], pub["n_stars_total"], pub["gaia_release"]) == (
        1327,
        288315,
        "Gaia DR2",
    )
    assert pub["n_stars_gbt_l_band"]["verified_against_paper"] is False
    assert (got["n_pointings"], got["n_background_stars"], got["gaia_release"]) == (
        692,
        119947,
        "Gaia DR3",
    )
    # Realized vs predicted EIG, both radio modes, never labelled as verified.
    rows = {x["radio_mode"]: x for x in bf["eig"]["comparison"]}
    assert rows["distance_scaled_eirp"]["label"] == "physical"
    assert rows["flat_probability"]["label"] == "unphysical"
    assert rows["distance_scaled_eirp"]["predicted_eig_bits"] == pytest.approx(0.01452, abs=5e-6)
    assert rows["distance_scaled_eirp"]["realized_eig_bits"] == pytest.approx(0.00234721, rel=1e-5)
    assert rows["flat_probability"]["predicted_eig_bits"] == pytest.approx(0.827, abs=5e-4)
    assert rows["flat_probability"]["realized_eig_bits"] == pytest.approx(0.650681, rel=1e-5)
    for row in rows.values():
        assert row["data_tiers"] == ["illustrative_calibration", "reproduced_archive"]
    # Harris-FKG / Frechet bounds, shell summary, off-axis attenuation, pointing-centre audit.
    assert len(bf["bounds"]) == 4
    for b in bf["bounds"]:
        assert b["p_zero_markov_lower"] <= b["p_zero_fkg_lower"] <= b["p_zero_frechet_upper"]
    assert "LOWER bound" in bf["correlation_assumption"]
    assert bf["shells"]["n_stars"] == 119947 and bf["shells"]["eirp_min_cumulative_by_decade"]
    assert bf["attenuation"]["median_eirp_min_ratio_background_over_primary"] > 1e3
    # Ruling v0.2.1-R5: the 14 Isaacson -10 deg erratum cones are corrected by the pinned
    # overlay; none is left uncorrected; the locked catalog is untouched.
    audit, pc = bf["pointing_centre_audit"], prov["pointing_corrections"]
    assert audit["uncorrected_flipped_cones"]["n"] == 0
    assert audit["corrected_via_overlay"]["n"] == 14
    assert audit["corrected_via_overlay"]["overlay_sha256"] == health["pointing_corrections_sha256"]
    assert audit["corrected_via_overlay"]["locked_catalog_modified"] is False
    assert (pc["n_corrected_pointings"], pc["n_uncorrected_pointings"]) == (14, 0)
    assert pc["pointing_corrections_sha256"] == health["pointing_corrections_sha256"]
    assert pc["locked_catalog_sha256"] == health["catalog_sha256"]
    assert len(pc["corrected_pointings"]) == 14
    assert all(
        c["cone_dec_deg"] < -10.0 < 10.0 <= c["catalog_dec_deg"] for c in pc["corrected_pointings"]
    )
    dense = audit["densest_band_of_unfound_primaries"]
    assert dense["n_no_counterpart"] == 3 and dense["sign_flip_signature"] is False
    assert bf["commands"]["report"] == "uv run fermi-desk background-field"
    # Ruling v0.2.1-R4: every Gaia id in the response is a string, never a JSON number.
    ids = [v for k, v in _walk(bf) if k == "gaia_dr3_source_id"]
    assert len(ids) == 49 and all(isinstance(v, str) and v.isdigit() for v in ids)
    assert any(int(v) > MAX_SAFE_JSON_INT for v in ids)
    import re

    assert re.search(r'"gaia_dr3_source_id":\s*[0-9-]', r.text) is None


def test_no_api_payload_carries_a_gaia_id_or_integer_javascript_would_round(client):
    """Ruling v0.2.1-R4 across the API, including ids read from the locked v0.1.x
    artifacts (which keep their integer form on disk and are stringified at the boundary)."""
    n_ids = 0
    for path in (
        "/api/health",
        "/api/registry",
        "/api/radio/drilldown",
        "/api/infrared/drilldown?seed=42",
        "/api/adversary?seed=42",
        "/api/queue",
        "/api/runs",
    ):
        for key, value in _walk(_ok(client, path)):
            if isinstance(value, bool) or not isinstance(value, int):
                if key == "gaia_dr3_source_id":
                    # null = the catalog has no Gaia DR3 id for that target (ruling v0.2.1-R5:
                    # "a quoted string or null"); an id that exists is always a decimal string.
                    assert value is None or (isinstance(value, str) and value.isdigit()), (
                        path,
                        value,
                    )
                    n_ids += value is not None
                continue
            assert abs(value) <= MAX_SAFE_JSON_INT, (path, key, value)
            assert key != "gaia_dr3_source_id", (path, value)
    assert n_ids >= 49 + 2  # background suspects + the Hephaistos D / E anchors


def test_json_safe_stringifies_source_ids_and_unsafe_integers():
    import numpy as np

    big = 6898272528885931234
    out = json_safe(
        {
            "gaia_dr3_source_id": big,
            "nested": [{"gaia_dr3_source_id": np.int64(5)}],  # ALWAYS a string under an id key
            "star_ids": [big, 7],
            "psf_star_ids": np.array([big]),
            "rng_seed": 42,
            "n_stars": np.int64(119947),
            "survey_id": "bl",
            "flag": True,
            "unsafe": 2**53,
            "safe": 2**53 - 1,
            "negative_unsafe": -(2**60),
        }
    )
    assert out == {
        "gaia_dr3_source_id": str(big),
        "nested": [{"gaia_dr3_source_id": "5"}],
        "star_ids": [str(big), "7"],
        "psf_star_ids": [str(big)],
        "rng_seed": 42,
        "n_stars": 119947,
        "survey_id": "bl",
        "flag": True,
        "unsafe": str(2**53),
        "safe": 2**53 - 1,
        "negative_unsafe": str(-(2**60)),
    }
    assert int(float(big)) != big  # what a JavaScript number would have done to it


def test_compare_union_flat_holds_radio_out_and_carries_background_provenance(client):
    base = {
        "channels": ["radio"],
        "seed": 7,
        "pointing_merge_policy": "union_targets_by_pointing",
        "radio_mode": "flat_probability",
    }
    d = _post(client, base)
    rec = d["receipt"]
    assert d["headline_policy"] == "verified_channels_only"
    (note,) = d["headline_exclusion_notes"]
    assert note["channel"] == "radio" and note["rulings"] == ["v0.2.1-R2"]
    assert note["held_out_of_reported_headline"] is True
    assert "d^2 / B(theta)" in note["reasons"][0]
    assert note["merged_background"]["n_background_stars"] == 119947
    head = rec["results"]["headline"]["headline"]
    assert head["terms"] == ["earth_unreached"]
    assert "radio" in rec["results"]["headline"]["log10_bf_by_term"]  # still in the table
    assert abs(d["headline_log10_bf"]) < 1e-9 and note["log10_bf_term"] < -0.5
    bf = rec["background_field"]
    assert bf["data_tier"] == "reproduced_archive" and bf["n_background_stars"] == 119947
    assert bf["dedup_audit"]["n_suspected_unmatched_primary"] == 49
    assert rec["merge_provenance"]["n_merged_targets"] == 692 + 119947
    assert rec["held_out_extension_surveys"] == []
    # Opt-in: the term enters the headline under the loud policy.
    loud = _post(client, {**base, "include_illustrative": True})
    assert loud["headline_policy"] == "including_illustrative_channels"
    assert loud["headline_log10_bf"] == pytest.approx(note["log10_bf_term"], abs=1e-6)
    assert loud["headline_exclusion_notes"][0]["held_out_of_reported_headline"] is False
    # Default policy: 692 primaries only, the extension listed as held out.
    plain = _post(client, {"channels": ["radio"], "seed": 7})["receipt"]
    assert plain["background_field"] is None and plain["merge_provenance"] is None
    assert [h["survey_id"] for h in plain["held_out_extension_surveys"]] == [
        "bl_gbt_lband_background_gaia_dr3"
    ]
    assert plain["results"]["headline"]["headline"]["terms"] == ["earth_unreached", "radio"]


def test_read_only_server_shows_the_promoted_evidence_without_writing(ro_env):
    client, _ = ro_env
    q = _ok(client, "/api/queue")
    bg = next(j for j in q["tier1_archival"] if j["job_id"] == BG_JOB)
    assert bg["linked_evidence"]["kind"] == "background_field_eig"
    # Recorded when the queue was pre-seeded (image build); the read-only server only reads it.
    assert bg["status"] == "completed"


# ------------------------------- v0.2.3: public-host --read-only contract (SPEC Sec. 4.5)
def _snapshot(path):
    import hashlib

    st = path.stat()
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_mtime_ns, st.st_size


def test_allowed_seeds_default_to_42_only_when_read_only():
    from fermi_desk.api import READ_ONLY_DEFAULT_SEEDS, resolve_allowed_seeds

    assert READ_ONLY_DEFAULT_SEEDS == (42,)
    assert resolve_allowed_seeds(None, read_only=True) == (42,)
    assert resolve_allowed_seeds(None, read_only=False) is None  # every valid seed
    assert resolve_allowed_seeds([7, 42, 7], read_only=False) == (7, 42)
    assert resolve_allowed_seeds((99,), read_only=True) == (99,)
    for bad in ([], [-1], [2**32], [True], [1.5]):
        with pytest.raises(ValueError):
            resolve_allowed_seeds(bad, read_only=True)
    with pytest.raises(ValueError):
        create_app(ROOT, read_only=True, allowed_seeds=())


def test_read_only_refuses_seeds_outside_the_allowlist_with_400(ro_env):
    client, _ = ro_env
    h = _ok(client, "/api/health")
    assert h["read_only"] is True and h["allowed_seeds"] == [42]
    requests = (
        ("post", "/api/compare", {"json": {"seed": 99, "channels": ["radio"]}}, "compare"),
        ("get", "/api/infrared/drilldown?seed=99", {}, "ir-drilldown"),
        ("get", "/api/adversary?seed=99", {}, "adversary run"),
    )
    for method, path, kw, command in requests:
        r = getattr(client, method)(path, **kw)
        assert r.status_code == 400, (path, r.text)
        d = r.json()["detail"]
        assert d["error"] == "seed_not_allowed" and d["requested_seed"] == 99
        assert d["allowed_seeds"] == [42]
        # The message names the allowed seeds and points at the local CLI.
        assert "[42]" in d["message"] and "locally" in d["message"]
        assert d["local_cli"].startswith("uv run fermi-desk") and command in d["local_cli"]
        assert "--seed 99" in d["local_cli"] and d["local_cli"] in d["message"]
    # The allowed seed is served by all three, explicitly and by default.
    assert client.post("/api/compare", json={"seed": 42, "channels": ["radio"]}).status_code == 200
    assert _ok(client, "/api/infrared/drilldown?seed=42")["rng_seed"] == 42
    assert _ok(client, "/api/adversary?seed=42")["rng_seed"] == 42
    assert _ok(client, "/api/adversary")["rng_seed"] == 42
    # Malformed seeds are still a validation error, not an allowlist answer.
    assert client.get("/api/adversary?seed=-1").status_code == 422
    assert client.post("/api/compare", json={"seed": "42"}).status_code == 422


def test_read_write_server_answers_any_seed_unless_explicitly_restricted(client, tmp_path):
    assert client.post("/api/compare", json={"seed": 99, "channels": ["radio"]}).status_code == 200
    app = create_app(
        ROOT,
        queue_path=tmp_path / "queue.sqlite",
        runs_dir=tmp_path / "runs",
        compare_n_mc=200,
        seed_jobs=_jobs(),
        allowed_seeds=(7,),
    )
    restricted = TestClient(app)
    assert app.state.allowed_seeds == (7,) and app.state.prewarm_seed == 7
    r = restricted.post("/api/compare", json={"channels": ["radio"]})  # default seed 42
    assert r.status_code == 400 and r.json()["detail"]["allowed_seeds"] == [7]
    assert (
        restricted.post("/api/compare", json={"seed": 7, "channels": ["radio"]}).status_code == 200
    )
    assert restricted.get("/api/adversary").status_code == 400


def test_read_only_refuses_the_marginalised_merged_comparison_with_400(ro_env, client):
    ro, _ = ro_env
    heavy = {
        "marginalize_lookback": True,
        "pointing_merge_policy": "union_targets_by_pointing",
        "channels": ["radio"],
    }
    r = ro.post("/api/compare", json=heavy)
    assert r.status_code == 400, r.text
    d = r.json()["detail"]
    assert d["error"] == "heavy_request_refused"
    assert "17 minutes" in d["message"] and "locally" in d["message"]
    assert "--marginalize-lookback" in d["local_cli"]
    assert "--pointing-merge-policy union_targets_by_pointing" in d["local_cli"]
    assert d["local_cli"].startswith("uv run fermi-desk compare")
    # A disallowed seed is reported first: nothing about the request is evaluated.
    r = ro.post("/api/compare", json={**heavy, "seed": 5})
    assert r.json()["detail"]["error"] == "seed_not_allowed"
    # Each half on its own is still served by a read-only host.
    for body in (
        {"marginalize_lookback": True, "channels": ["radio"]},
        {"pointing_merge_policy": "union_targets_by_pointing", "channels": ["radio"]},
    ):
        assert ro.post("/api/compare", json=body).status_code == 200, body
    # The guard is a public-host rule: the request model itself accepts the combination.
    from fermi_desk.api import CompareRequest

    assert CompareRequest.model_validate(heavy).marginalize_lookback is True


def test_read_only_queue_is_served_from_a_0444_database_with_zero_writes(ro_env, monkeypatch):
    import sqlite3

    from fermi_desk.queue import store as store_mod

    client, tmp = ro_env
    db = tmp / "queue.sqlite"
    before = _snapshot(db)
    listing = sorted(p.name for p in tmp.iterdir())
    opened, statements = [], []
    real_connect = sqlite3.connect

    def spy_connect(database, *args, **kwargs):
        opened.append((str(database), kwargs))
        conn = real_connect(database, *args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(store_mod.sqlite3, "connect", spy_connect)
    for _ in range(2):
        q = _ok(client, "/api/queue")
        # v0.3.0c: the six built-in jobs plus the two pilot missions. v0.3.0e-prep: plus
        # the Tier-1 Methods-Lane Gaia DR4 audit. v0.4.0b-prep: plus bl692_fixed_power_recovery_audit.
        assert len(q["tier1_archival"]) == 5 and len(q["tier0_compute"]) == 5
    # Opened through the SQLite URI with mode=ro, and only ever read.
    assert len(opened) == 2
    for database, kwargs in opened:
        assert database.startswith("file:") and database.endswith("?mode=ro")
        assert kwargs == {"uri": True}
    assert statements, "the spy saw no SQL"
    verbs = {sql.strip().split()[0].upper() for sql in statements}
    assert verbs <= {"SELECT", "PRAGMA"}, verbs
    assert not any(v in verbs for v in ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE"))
    # Byte-identical file, same mtime, and no journal / WAL / output files beside it.
    assert _snapshot(db) == before
    assert sorted(p.name for p in tmp.iterdir()) == listing
    assert not (tmp / "queue_out").exists()
    # Mutations stay 403 and are refused before any job lookup or database access.
    opened.clear()
    for path in (
        "/api/queue/lookback_window_t_sweep/run",
        "/api/queue/lookback_window_t_sweep/replay",
        "/api/queue/no_such_job/run",
    ):
        assert client.post(path, json={}).status_code == 403, path
    assert opened == [] and _snapshot(db) == before


def test_read_only_job_store_cannot_write(ro_env):
    import sqlite3

    from fermi_desk.errors import QueueStateError, QueueUnavailableError
    from fermi_desk.queue.store import JobStore

    _, tmp = ro_env
    db = tmp / "queue.sqlite"
    before = _snapshot(db)
    s = JobStore(db, read_only=True)
    try:
        assert len(s.list()) == 10 and s.read_only is True  # 10 since v0.4.0b-prep
        for call in (
            lambda: s.claim("disk_scale_height_sweep", "x"),
            lambda: s.reject("disk_scale_height_sweep", "x"),
            lambda: s.seed(None),
            lambda: s.sync_archival_completions(None),
            lambda: s.run(None, "disk_scale_height_sweep", 42, tmp / "out"),
            lambda: s.replay(None, "disk_scale_height_sweep", tmp / "out"),
        ):
            with pytest.raises(QueueStateError, match="read-only"):
                call()
        # Even raw SQL cannot write through a mode=ro connection.
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            s.conn.execute("UPDATE jobs SET status='claimed'")
    finally:
        s.close()
    assert _snapshot(db) == before and not (tmp / "out").exists()
    with pytest.raises(QueueUnavailableError, match="does not exist"):
        JobStore(tmp / "absent.sqlite", read_only=True)
    assert not (tmp / "absent.sqlite").exists()


def test_read_only_without_a_preseeded_queue_is_503_and_creates_nothing(tmp_path):
    import sqlite3

    missing = tmp_path / "nowhere" / "queue.sqlite"
    app = create_app(ROOT, queue_path=missing, runs_dir=tmp_path / "runs", read_only=True)
    client = TestClient(app)
    r = client.get("/api/queue")
    assert r.status_code == 503, r.text
    d = r.json()["detail"]
    assert d["error"] == "queue_not_preseeded"
    assert "fermi-desk queue seed" in d["message"] and "never creates" in d["message"]
    assert not missing.exists() and not missing.parent.exists()  # not even the directory
    # An existing but empty database (no tables) is not seeded either.
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(empty).close()
    empty.touch()
    size = empty.stat().st_size
    app = create_app(ROOT, queue_path=empty, runs_dir=tmp_path / "runs", read_only=True)
    r = TestClient(app).get("/api/queue")
    assert r.status_code == 503 and "no jobs table" in r.json()["detail"]["message"]
    assert empty.stat().st_size == size
    # Everything that does not need the queue still answers.
    assert client.get("/api/health").status_code == 200
    assert client.post("/api/queue/disk_scale_height_sweep/run", json={}).status_code == 403


def test_prewarm_fills_the_seed_42_caches_offline(ro_env):
    from fermi_desk.api import prewarm_app_caches

    client, tmp = ro_env
    app = client.app
    before = _snapshot(tmp / "queue.sqlite")
    assert _ok(client, "/api/health")["prewarmed"] is False
    assert app.state.prewarm_seed == 42
    timings = prewarm_app_caches(app)  # conftest blocks every outbound socket
    assert list(timings) == [
        "health",
        "compare:thin_disk_2d",
        "compare:finite_disk_3d",
        "radio_drilldown",
        "gaia_dr4_audit",  # v0.3.0e: the pinned overlay, parsed and re-verified once
        "infrared_drilldown",
        "adversary",
        "queue",  # v0.2.3b: the read-only /api/queue load
        "board",  # v0.3.0c: the prebuilt runs/board.json (a file read)
    ]
    assert all(t >= 0 for t in timings.values())
    # The pre-seeded queue was readable. This host was seeded with `queue seed`, not
    # `queue rebuild`, so it has no prebuilt board: that target is skipped and reported.
    assert app.state.prewarm_unavailable == {"board": "board_not_prebuilt"}
    assert _ok(client, "/api/health")["prewarmed"] is True
    # The landing requests are now cache hits.
    for body in ({}, {"geometry_mode": "finite_disk_3d"}):
        r = client.post("/api/compare", json=body)
        assert r.status_code == 200 and r.json()["cached"] is True, body
    assert _ok(client, "/api/infrared/drilldown")["rng_seed"] == 42
    assert _ok(client, "/api/radio/drilldown")["n_targets"] == 692
    # A second prewarm is a no-op on the caches (and still writes nothing).
    again = prewarm_app_caches(app)
    assert sum(again.values()) < 5.0
    assert _snapshot(tmp / "queue.sqlite") == before


def test_prewarm_loads_the_queue_read_only_and_serves_it_from_cache(ro_env, monkeypatch):
    """v0.2.3b: /api/queue is a prewarm target; on a public host it opens the DB mode=ro."""
    import fermi_desk.api as api_mod
    from fermi_desk.api import prewarm_app_caches
    from fermi_desk.queue import runners

    client, tmp = ro_env
    app = client.app
    before = _snapshot(tmp / "queue.sqlite")
    targets = dict(app.state.prewarm_targets)
    assert list(targets)[-2:] == ["queue", "board"]
    opened = []
    real_store = api_mod.JobStore

    class SpyStore(real_store):
        def __init__(self, path, *, read_only=False):
            opened.append(read_only)
            super().__init__(path, read_only=read_only)

    monkeypatch.setattr(api_mod, "JobStore", SpyStore)
    monkeypatch.setattr(app.state, "prewarm_targets", [("queue", targets["queue"])])
    timings = prewarm_app_caches(app)
    assert list(timings) == ["queue"] and app.state.prewarm_unavailable == {}
    assert opened == [True]  # the only store ever opened was the read-only one
    assert _snapshot(tmp / "queue.sqlite") == before  # zero writes
    # The first visitor's request re-uses the warmed linked evidence: the campaign block is
    # never recomputed (the evidence builder is not called again).
    calls = []
    real_evidence = runners.control_fields_evidence
    monkeypatch.setattr(
        runners,
        "control_fields_evidence",
        lambda *a, **k: calls.append(1) or real_evidence(*a, **k),
    )
    q = _ok(client, "/api/queue")
    assert calls == []
    job = next(j for j in q["tier1_archival"] if j["job_id"] == runners.CONTROL_FIELDS_JOB_ID)
    assert job["status"] == "completed" and job["output_sha256"] == LARGE_N_SHA256
    assert job["linked_evidence"]["large_n_control_campaign"]["artifact_sha256"] == LARGE_N_SHA256
    assert _snapshot(tmp / "queue.sqlite") == before


def test_prewarm_skips_an_unseeded_read_only_queue_and_creates_nothing(tmp_path):
    from fastapi import HTTPException

    from fermi_desk.api import prewarm_app_caches

    missing = tmp_path / "nowhere" / "queue.sqlite"
    app = create_app(ROOT, queue_path=missing, runs_dir=tmp_path / "runs", read_only=True)
    targets = dict(app.state.prewarm_targets)
    app.state.prewarm_targets = [("queue", targets["queue"])]
    timings = prewarm_app_caches(app)
    # HTTP 503 (queue_not_preseeded) is recorded and skipped: the desk still starts.
    assert list(timings) == ["queue"] and app.state.prewarmed is True
    assert app.state.prewarm_unavailable == {"queue": "queue_not_preseeded"}
    assert not missing.exists() and not missing.parent.exists()

    # Any other failure is not swallowed.
    def boom():
        raise HTTPException(status_code=400, detail="bad request")

    app.state.prewarm_targets = [("boom", boom)]
    with pytest.raises(HTTPException) as err:
        prewarm_app_caches(app)
    assert err.value.status_code == 400


# ------------------------------------------------- v0.2.3b: container git provenance
def _no_git(monkeypatch, exc):
    import fermi_desk.inference.engine as engine

    def refuse(*args, **kwargs):
        raise exc

    monkeypatch.setattr(engine.subprocess, "run", refuse)
    return engine


@pytest.mark.parametrize(
    "exc",
    [FileNotFoundError("git"), __import__("subprocess").CalledProcessError(128, ["git"])],
    ids=["no-git-binary", "not-a-repository"],
)
def test_git_state_env_fallback_is_opt_in_and_takes_full_commit_ids_only(
    monkeypatch, tmp_path, exc
):
    """Ruling v0.2.3-R6: strictly git-backed by default; the declared SHA is opt-in."""
    engine = _no_git(monkeypatch, exc)
    sha1, sha256 = "0123456789abcdef0123456789abcdef01234567", "ab" * 32
    monkeypatch.delenv(engine.GIT_SHA_ENV, raising=False)
    assert engine.GIT_SHA_ENV == "FERMI_DESK_GIT_SHA"
    assert engine.git_state(tmp_path) == ("unknown", "unknown")
    assert engine.git_state(tmp_path, allow_env_fallback=True) == ("unknown", "unknown")
    for declared, expected in (
        (sha1, sha1),
        (f"  {sha1.upper()}\n", sha1),  # trimmed and lower-cased
        (sha256, sha256),  # SHA-256 object format
    ):
        monkeypatch.setenv(engine.GIT_SHA_ENV, declared)
        assert engine.declared_git_sha() == expected
        # Default call (CLI, queue, every promotion script): the declaration is ignored.
        assert engine.git_state(tmp_path) == ("unknown", "unknown"), declared
        assert engine.git_state(tmp_path, allow_env_fallback=False) == ("unknown", "unknown")
        # Runtime serving opts in.
        assert engine.git_state(tmp_path, allow_env_fallback=True) == (expected, expected)
    # Anything that is not a full commit id is never reported as one, even when opted in.
    for bad in (
        "",
        "unknown",
        "main",
        "v0.2.3",
        sha1[:7],
        sha1[:39],
        sha1 + "0",
        "g" * 40,
        "dirty",
    ):
        monkeypatch.setenv(engine.GIT_SHA_ENV, bad)
        assert engine.declared_git_sha() is None, bad
        assert engine.git_state(tmp_path, allow_env_fallback=True) == ("unknown", "unknown"), bad


def test_git_state_keeps_its_one_argument_signature():
    """Promotion-script tests monkeypatch ``git_state`` with ``lambda root: ...``."""
    import inspect

    import fermi_desk.inference.engine as engine

    params = inspect.signature(engine.git_state).parameters
    assert list(params) == ["root", "allow_env_fallback"]
    assert params["allow_env_fallback"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["allow_env_fallback"].default is False


def test_a_working_checkout_always_wins_over_the_declared_sha(monkeypatch, client):
    import subprocess

    import fermi_desk.inference.engine as engine

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        head, dirty = git("rev-parse", "HEAD"), git("status", "--porcelain")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not running from a git checkout")
    declared = "f" * 40
    assert head != declared
    monkeypatch.setenv(engine.GIT_SHA_ENV, declared)
    live = ("dirty" if dirty else head, head)
    assert engine.git_state(ROOT) == live
    assert engine.git_state(ROOT, allow_env_fallback=True) == live
    # The server reports the live tree too: a dirty tree is never dressed up as a commit.
    h = _ok(client, "/api/health")
    assert (h["git_sha"], h["git_head"]) == live


def test_only_runtime_serving_honours_the_declared_sha(monkeypatch, client, graph):
    """Ruling v0.2.3-R6, end to end in a git-less process with a valid declaration.

    The server (health and the provenance of served compare / IR / adversary payloads)
    reports the declared commit; the engine functions the CLI, the queue and the promotion
    scripts call still say ``unknown``.
    """
    from fermi_desk.adversary.checks import run_adversary
    from fermi_desk.inference.engine import RunConfig, run_comparison

    engine = _no_git(monkeypatch, FileNotFoundError("git"))
    declared = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setenv(engine.GIT_SHA_ENV, declared)

    # Runtime serving.
    h = _ok(client, "/api/health")
    assert h["git_sha"] == declared and h["git_head"] == declared
    assert h["validation_passed"] is True
    cmp_ = client.post("/api/compare", json={}).json()
    assert cmp_["receipt"]["git_sha"] == declared and cmp_["receipt"]["git_head"] == declared
    ir = _ok(client, "/api/infrared/drilldown")
    assert ir["git_sha"] == declared
    adv = _ok(client, "/api/adversary")
    assert adv["git_sha"] == declared and adv["git_head"] == declared

    # Everything else: strictly git-backed, so "unknown" despite the declaration.
    assert engine.git_state(ROOT) == ("unknown", "unknown")
    cfg = RunConfig(
        geometry="thin_disk_2d",
        radio_mode="flat_probability",
        seed=42,
        n_mc=200,
        headline_pair=("frequent_slow_expanders", "rare_fast_expanders"),
    )
    rec = run_comparison(graph, cfg, ["frequent_slow_expanders", "rare_fast_expanders"])
    assert rec["git_sha"] == "unknown" and rec["git_head"] == "unknown"
    adv_cli = run_adversary(
        graph, seed=42, pair=("frequent_slow_expanders", "rare_fast_expanders"), n_mc=200
    )
    assert adv_cli["git_sha"] == "unknown"
    # Same results as the served adversary payload (provenance never enters the hash).
    assert adv_cli["results_sha256"] == adv["results_sha256"]

    # Without a declaration the server says "unknown" as well.
    monkeypatch.delenv(engine.GIT_SHA_ENV)
    h = _ok(client, "/api/health")
    assert h["git_sha"] == "unknown" and h["git_head"] == "unknown"


PROMOTION_SCRIPTS = (
    "fetch_wlodarczyk_sroka_288k.py",
    "run_unwise_gate.py",
    "run_wise_large_n_controls.py",
    "run_wise_fits_gate2.py",
    "run_wise_control_experiment.py",
)


@pytest.mark.parametrize("name", PROMOTION_SCRIPTS)
def test_promotion_scripts_never_honour_the_declared_sha(monkeypatch, name):
    """Ruling v0.2.3-R6: a clean-commit gate needs a clean live .git tree."""
    import importlib.util
    import re

    source = (ROOT / "scripts" / name).read_text("utf-8")
    # The scripts neither opt in nor read the variable themselves ...
    assert "allow_env_fallback" not in source and "FERMI_DESK_GIT_SHA" not in source
    assert "declared_git_sha" not in source and "os.environ" not in source
    # ... and every call is the strict one-argument form.
    calls = re.findall(r"git_state\(([^)]*)\)", source)
    assert calls and all(c.strip() == "ROOT" for c in calls), calls

    spec = importlib.util.spec_from_file_location(f"r6_{name[:-3]}", ROOT / "scripts" / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    engine = _no_git(monkeypatch, FileNotFoundError("git"))
    assert mod.git_state is engine.git_state
    monkeypatch.setenv(engine.GIT_SHA_ENV, "0123456789abcdef0123456789abcdef01234567")
    # In a git-less tree the script sees "unknown", which every gate refuses.
    assert mod.git_state(mod.ROOT) == ("unknown", "unknown")


def test_container_image_declares_its_release_commit():
    """Dockerfile: ARG GIT_SHA -> ENV FERMI_DESK_GIT_SHA (text checks; no build here)."""
    import fermi_desk.inference.engine as engine

    docker = (ROOT / "Dockerfile").read_text("utf-8")
    lines = [ln.strip() for ln in docker.splitlines()]
    assert "ARG GIT_SHA=unknown" in lines
    assert f"ENV {engine.GIT_SHA_ENV}=${{GIT_SHA}}" in lines
    # The default must be rejected by the helper, so an image built without the argument
    # reports "unknown" rather than a made-up commit.
    assert engine._DECLARED_GIT_SHA_RE.fullmatch("unknown") is None
    # Declared in the runtime stage (an ARG does not cross stages), before the server starts.
    runtime = docker.index("AS runtime")
    assert runtime < docker.index("ARG GIT_SHA=unknown") < docker.index("ENV FERMI_DESK_GIT_SHA")
    assert docker.index("ENV FERMI_DESK_GIT_SHA") < docker.rindex("CMD [")
    assert "--build-arg GIT_SHA=" in docker
    compose = (ROOT / "compose.yaml").read_text("utf-8")
    assert "--build-arg GIT_SHA=" in compose
    assert "rate" in compose.lower() and "marginalize_lookback" in compose


def test_serve_cli_wires_allowed_seeds_and_prewarm(monkeypatch):
    import fermi_desk.api as api_mod

    warmed = []
    monkeypatch.setattr(api_mod, "prewarm_app_caches", lambda app: warmed.append(app) or {"x": 0.0})
    result, launched = _serve(
        monkeypatch, "--host", "0.0.0.0", "--read-only", "--prewarm", "--allowed-seeds", "42, 7"
    )
    assert result.exit_code == 0, result.output
    ((app, _),) = launched
    assert warmed == [app] and app.state.allowed_seeds == (7, 42)
    assert "seeds served: [7, 42]" in result.output and "prewarmed seed 42" in result.output
    # Default: read-only serves seed 42 only and does not prewarm; loopback serves any seed.
    warmed.clear()
    result, launched = _serve(monkeypatch, "--host", "0.0.0.0", "--read-only")
    assert result.exit_code == 0 and warmed == []
    assert launched[0][0].state.allowed_seeds == (42,)
    result, launched = _serve(monkeypatch)
    assert result.exit_code == 0 and launched[0][0].state.allowed_seeds is None
    assert "seeds served: any" in result.output
    for bad in ("forty-two", "", "-3"):
        result, launched = _serve(monkeypatch, "--read-only", "--allowed-seeds", bad)
        assert result.exit_code != 0 and launched == [], bad


def test_container_packaging_runs_the_read_only_prewarmed_server():
    """Dockerfile / compose.yaml state the public-host contract (text checks; no build here)."""
    import yaml

    docker = (ROOT / "Dockerfile").read_text("utf-8")
    assert docker.count("FROM ") == 2 and "AS web" in docker and "npm run build" in docker
    assert "COPY --from=web /build/web/dist ./web/dist" in docker
    # v0.3.0c: `queue rebuild` (board + queue from one snapshot) replaces `queue seed`.
    for step in (
        "fermi-desk validate",
        "fermi-desk queue rebuild",
        "chmod 444 runs/queue.sqlite runs/board.json",
    ):
        assert step in docker, step
    assert docker.index("fermi-desk validate") < docker.index("USER fermi") < docker.index("CMD [")
    cmd = docker[docker.rindex("CMD [") :]
    for token in (
        "uv",
        "run",
        "fermi-desk",
        "serve",
        "0.0.0.0",
        "8000",
        "--read-only",
        "--prewarm",
    ):
        assert f'"{token}"' in cmd, token
    assert '"--static-dir", "web/dist"' in cmd and "--allow" not in cmd
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))
    desk = compose["services"]["desk"]
    assert desk["read_only"] is True and any(t.startswith("/tmp") for t in desk["tmpfs"])
    assert desk["cap_drop"] == ["ALL"] and desk["build"] == "."
    ignored = (ROOT / ".dockerignore").read_text("utf-8").split()
    for entry in (".git", "runs", "data/cache", "web/node_modules", "web/dist", ".venv"):
        assert entry in ignored, entry


# ------------------------------------------ v0.3.3 public-host compare guard & headers
def _fake_receipt(tag: str = "fake") -> dict:
    return {
        "git_sha": tag,
        "git_head": tag,
        "headline_policy": "verified_channels_only",
        "headline_log10_bf": 0.0,
        "headline_exclusion_notes": [],
        "results": {"hypotheses": {}},
    }


def _guard_app(tmp_path, **kwargs):
    return create_app(
        ROOT, queue_path=tmp_path / "queue.sqlite", runs_dir=tmp_path / "runs", **kwargs
    )


def test_compare_cache_key_is_normalised_over_inert_options(tmp_path, monkeypatch):
    """An option that cannot change the computation must not cost a second Monte Carlo."""
    import fermi_desk.api as api_mod

    calls = []

    def counting(graph, cfg):
        calls.append(cfg)
        return _fake_receipt()

    monkeypatch.setattr(api_mod, "run_comparison", counting)
    client = TestClient(_guard_app(tmp_path))
    base = {"channels": ["radio", "solar_system"]}
    first = _post(client, base)
    assert first["cached"] is False and len(calls) == 1
    # disk_profile is applied to finite_disk_3d only: under thin_disk_2d it is inert.
    inert = _post(client, {**base, "disk_profile": "exponential"})
    assert inert["cached"] is True and len(calls) == 1
    assert inert["request"]["disk_profile"] == "exponential"  # the echo is the request
    assert inert["receipt"] == first["receipt"]
    # Channel order is inert too.
    assert _post(client, {"channels": ["solar_system", "radio"]})["cached"] is True
    assert (
        _post(client, {**base, "geometry_mode": "thick_disk_3d", "disk_profile": "exponential"})[
            "cached"
        ]
        is False
    )
    assert _post(client, {**base, "geometry_mode": "thick_disk_3d"})["cached"] is True
    assert len(calls) == 2
    # Under finite_disk_3d the profile is a real input: each value is its own entry.
    assert _post(client, {**FINITE, "disk_profile": "uniform"})["cached"] is False
    assert _post(client, {**FINITE, "disk_profile": "exponential"})["cached"] is False
    assert [c.disk_profile for c in calls[2:]] == ["uniform", "exponential"]
    # Every option that changes the computation still has its own entry.
    for extra in (
        {"marginalize_lookback": True},
        {"include_illustrative": True},
        {"condition_on_earth_unreached": False},
        {"radio_mode": "distance_scaled_eirp"},
        {"seed": 7},
    ):
        assert _post(client, {**base, **extra})["cached"] is False, extra
    assert len(calls) == 9


def test_compare_single_flight_and_cold_compute_limit_return_503(tmp_path, monkeypatch):
    """One computation per uncached key; a cold key beyond the limit is refused at once."""
    import threading

    import fermi_desk.api as api_mod

    started, release = threading.Event(), threading.Event()
    calls, lock = [], threading.Lock()

    def gated(graph, cfg):
        with lock:
            calls.append(cfg.seed)
        if cfg.seed != 1:  # seed 1 is the pre-cached key and never blocks
            started.set()
            assert release.wait(timeout=60)
        return _fake_receipt(f"seed{cfg.seed}")

    monkeypatch.setattr(api_mod, "run_comparison", gated)
    app = _guard_app(tmp_path, compare_cold_limit=1)
    assert app.state.compare_cold_limit == 1
    main = TestClient(app)
    warm = {"channels": ["radio"], "seed": 1}
    assert _post(main, warm)["cached"] is False

    results: list = []

    def ask() -> None:
        r = TestClient(app).post("/api/compare", json={"channels": ["radio"], "seed": 2})
        results.append((r.status_code, r.json()))

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for t in threads:
        t.start()
    assert started.wait(timeout=60)
    try:
        # The one slot is taken. A cache hit bypasses the semaphore and answers at once...
        assert _post(main, warm)["cached"] is True
        # ...while a new cold key fails fast with 503 and Retry-After, without waiting.
        busy = main.post("/api/compare", json={"channels": ["radio"], "seed": 3})
        assert busy.status_code == 503 and busy.headers["Retry-After"] == "30"
        detail = busy.json()["detail"]
        assert detail["error"] == "compare_busy" and detail["cold_compute_limit"] == 1
        assert detail["retry_after_s"] == 30 and "Retry in about 30 seconds" in detail["message"]
        assert busy.headers["X-Content-Type-Options"] == "nosniff"
    finally:
        release.set()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive()
    # Four concurrent requests for one cold key: one computation, one shared result.
    assert sorted(calls) == [1, 2]
    assert [code for code, _ in results] == [200] * 4
    assert all(body["receipt"]["git_sha"] == "seed2" for _, body in results)
    # The slot was released: the key refused a moment ago is now computed, then cached.
    assert _post(main, {"channels": ["radio"], "seed": 3})["cached"] is False
    assert _post(main, {"channels": ["radio"], "seed": 3})["cached"] is True
    assert _post(main, {"channels": ["radio"], "seed": 2})["cached"] is True


def test_compare_guard_releases_its_slot_when_a_computation_fails(tmp_path, monkeypatch):
    import fermi_desk.api as api_mod
    from fermi_desk.errors import SchemaValidationError

    outcomes = iter([SchemaValidationError("boom"), _fake_receipt()])

    def flaky(graph, cfg):
        out = next(outcomes)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(api_mod, "run_comparison", flaky)
    client = TestClient(_guard_app(tmp_path, compare_cold_limit=1))
    failed = client.post("/api/compare", json={"channels": ["radio"]})
    assert failed.status_code == 422 and failed.json()["error"] == "SchemaValidationError"
    # A failure is not cached and does not leak the only slot.
    assert _post(client, {"channels": ["radio"]})["cached"] is False


def test_compare_cold_limit_comes_from_the_argument_then_the_environment(monkeypatch):
    from fermi_desk.api import COMPARE_COLD_LIMIT_ENV, resolve_compare_cold_limit

    monkeypatch.delenv(COMPARE_COLD_LIMIT_ENV, raising=False)
    assert resolve_compare_cold_limit(None) == 2
    monkeypatch.setenv(COMPARE_COLD_LIMIT_ENV, "5")
    assert resolve_compare_cold_limit(None) == 5 and resolve_compare_cold_limit(3) == 3
    for bad in ("0", "-1", "two"):
        monkeypatch.setenv(COMPARE_COLD_LIMIT_ENV, bad)
        with pytest.raises(ValueError):
            resolve_compare_cold_limit(None)
    for bad in (0, -2, True, 1.5):
        with pytest.raises(ValueError):
            resolve_compare_cold_limit(bad)


def test_marginalize_lookback_stays_usable_under_the_compare_guard(ro_env):
    """The live UI toggle: served by a read-only host under the default limit of 2."""
    client, _ = ro_env
    assert client.app.state.compare_cold_limit == 2
    r = client.post("/api/compare", json={"channels": ["radio"], "marginalize_lookback": True})
    assert r.status_code == 200 and r.json()["request"]["marginalize_lookback"] is True


def test_security_headers_are_set_on_every_response(client, ro_env):
    from fermi_desk.api import SECURITY_HEADERS

    assert SECURITY_HEADERS["X-Content-Type-Options"] == "nosniff"
    assert SECURITY_HEADERS["X-Frame-Options"] == "DENY"
    assert SECURITY_HEADERS["Referrer-Policy"] == "no-referrer"
    assert SECURITY_HEADERS["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
    csp = SECURITY_HEADERS["Content-Security-Policy-Report-Only"]
    # Self-origin scripts; inline styles and data: images for the SVG-only bundle.
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "frame-ancestors 'none'",
    ):
        assert directive in csp, directive
    assert "http:" not in csp and "https:" not in csp and "*" not in csp
    # Report-only: the enforcing header is never sent, so the policy cannot break a page.
    responses = [
        client.get("/api/registry"),  # JSON
        client.get("/"),  # the static bundle
        client.get("/api/no_such_route"),  # 404
        client.post("/api/compare", json={"seed": "42"}),  # 422
        ro_env[0].post("/api/queue/lookback_window_t_sweep/run", json={"seed": 42}),  # 403
    ]
    assert [r.status_code for r in responses] == [200, 200, 404, 422, 403]
    for r in responses:
        for name, value in SECURITY_HEADERS.items():
            assert r.headers[name] == value, (r.url, name)
        assert "Content-Security-Policy" not in r.headers


def test_read_only_server_serves_no_interactive_api_docs(client, ro_env):
    ro, _ = ro_env
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert ro.get(path).status_code == 404, path
    assert ro.app.docs_url is None and ro.app.redoc_url is None and ro.app.openapi_url is None
    # A local read-write desk keeps them.
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200 and client.get("/redoc").status_code == 200


# ========================================== v0.4.0 fixed_power_eirp API tests
def test_health_and_registry_expose_fixed_power_marks_and_recovery_tier(client):
    h = _ok(client, "/api/health")
    assert h["fixed_power_recovery_tier"] == "reproduced_archive"
    assert h["receipt_schema_version"] == 7
    assert h["version"] == "0.5.0"
    fp_sum = h["fixed_power_recovery_summary"]
    assert fp_sum is not None
    assert (fp_sum["n_recovered"], fp_sum["n_injected"]) == (309, 900)
    assert (fp_sum["n_decoy_false_positives"], fp_sum["n_decoys"]) == (2, 90)
    assert (fp_sum["n_observed"], fp_sum["n_targets"]) == (649, 692)

    reg = _ok(client, "/api/registry")
    marks = {m["id"]: m for m in reg["radio_marks"]}
    assert list(marks) == ["beacon_1e13_w", "beacon_1e15_w", "beacon_1e17_w"]
    assert marks["beacon_1e13_w"]["beacon_eirp_w"] == 1.0e13
    assert marks["beacon_1e15_w"]["beacon_eirp_w"] == 1.0e15
    assert marks["beacon_1e17_w"]["beacon_eirp_w"] == 1.0e17
    for m in marks.values():
        assert m["rest_frequency_mhz"] == pytest.approx(1420.405752)
        assert m["intrinsic_drift_hz_s"] == 0.0
        assert len(m["signal_class_sha256"]) == 64
        assert m["drift_rate_range_hz_s"] == [-2.0, 2.0]
        assert "frequent_slow_expanders" in m["applies_to"]


def test_compare_fixed_power_eirp_single_mark_validation_and_cache_isolation(client):
    # Validation: radio_mark_id required iff radio_mode == "fixed_power_eirp".
    assert client.post("/api/compare", json={"radio_mode": "fixed_power_eirp"}).status_code == 422
    assert (
        client.post(
            "/api/compare", json={"radio_mode": "fixed_power_eirp", "radio_mark_id": "   "}
        ).status_code
        == 422
    )
    bad_unknown = client.post(
        "/api/compare",
        json={"radio_mode": "fixed_power_eirp", "radio_mark_id": "beacon_9e99_w"},
    )
    assert bad_unknown.status_code == 422
    assert bad_unknown.json()["error"] == "SchemaValidationError"
    assert (
        client.post(
            "/api/compare",
            json={"radio_mode": "flat_probability", "radio_mark_id": "beacon_1e13_w"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/compare",
            json={"radio_mode": "distance_scaled_eirp", "radio_mark_id": "beacon_1e13_w"},
        ).status_code
        == 422
    )

    # Independent single-mark runs: separate cache keys, distinct results_sha256, exact counts
    # over the 649 observed primaries under the promoted reproduced_archive recovery artifact.
    expected_det = {"beacon_1e13_w": 648, "beacon_1e15_w": 649, "beacon_1e17_w": 649}
    seen_shas = set()
    for mid, want_det in expected_det.items():
        body = {"radio_mode": "fixed_power_eirp", "radio_mark_id": mid, "channels": ["radio"]}
        r1 = _post(client, body)
        assert r1["cached"] is False
        rec = r1["receipt"]
        assert rec["radio_mark_id"] == mid
        assert len(rec["results_sha256"]) == 64
        seen_shas.add(rec["results_sha256"])
        fs_radio = rec["results"]["hypotheses"]["frequent_slow_expanders"]["radio"]
        assert fs_radio["n_detectable_primaries"] == want_det
        assert fs_radio["recovery_model"]["kind"] == "stratified_injection_recovery"
        assert fs_radio["recovery_model"]["data_tier"] == "reproduced_archive"
        assert "distribution_free" in fs_radio["null_interval"]
        assert "radio_null_bf_interval" in rec["results"]["headline"]
        assert "radio" in rec["results"]["headline"]["headline"]["terms"]
        # Second identical request hits cache without polluting other marks.
        r2 = _post(client, body)
        assert r2["cached"] is True
        assert r2["receipt"]["results_sha256"] == rec["results_sha256"]
    assert len(seen_shas) == 3


def test_queue_exposes_bl692_fixed_power_recovery_audit_with_dry_run_command(client):
    q = _ok(client, "/api/queue")
    by_id = {j["job_id"]: j for j in q["tier1_archival"]}
    assert "bl692_fixed_power_recovery_audit" in by_id
    job = by_id["bl692_fixed_power_recovery_audit"]
    assert job["lane"] == "methods"
    assert (
        job["commands"]["script"] == "uv run python scripts/run_bl692_recovery_audit.py --dry-run"
    )


# ========================================== v0.5.0 multi-survey radio API tests
def test_v050_health_and_radio_drilldown_expose_parkes_uwl_and_cosmic_gate(client):
    h = _ok(client, "/api/health")
    assert h["validation_checks_passed"] == h["validation_checks_total"] == 62
    assert h["parkes_uwl_survey_id"] == "parkes_uwl_barrett_2025"
    assert (
        h["parkes_uwl_ledger_sha256"]
        == "aa498c0d8a6a75fcf45e6923811222ae72fa6dd00f851a82ff020b28e01ede58"
    )
    assert (
        h["parkes_uwl_catalog_sha256"]
        == "00bebcd3b1cda40e4b719eaf6dfc1452cd2a5c51f22e080879ad82c6522cf247"
    )
    assert h["parkes_uwl_data_tier"] == "published_catalog"
    assert h["parkes_uwl_n_targets"] == 22
    assert h["cosmic_ingest_gate_status"] == "hold_physical_eirp_ingest"

    rd = _ok(client, "/api/radio/drilldown")
    reg_surveys = {s["survey_id"]: s for s in rd["registered_radio_surveys"]}
    assert "bl_enriquez_2017_692" in reg_surveys
    assert "parkes_uwl_barrett_2025" in reg_surveys
    assert reg_surveys["bl_enriquez_2017_692"]["opt_in_only"] is False
    assert reg_surveys["parkes_uwl_barrett_2025"]["opt_in_only"] is True
    assert reg_surveys["parkes_uwl_barrett_2025"]["n_targets"] == 22
    assert reg_surveys["parkes_uwl_barrett_2025"]["fixed_power_verified_eligible"] is False
    assert (
        reg_surveys["parkes_uwl_barrett_2025"]["fixed_power_recovery_tier"]
        == "illustrative_calibration"
    )

    pk = rd["parkes_uwl_pathfinder"]
    assert pk is not None
    assert pk["data_tier"] == "published_catalog"
    assert pk["opt_in_only"] is True
    assert pk["fixed_power_recovery_tier"] == "illustrative_calibration"
    assert pk["table1_counts"]["n_table1_exoplanets"] == 27
    assert pk["table1_counts"]["n_table1_sessions"] == 25
    assert pk["ledger_summary"]["n_unique_physical_stars"] == 22
    assert pk["ledger_summary"]["n_beams"] == 24
    assert pk["ledger_summary"]["n_shared_session_collapses"] == 4
    assert pk["ledger_summary"]["n_multi_epoch_collapses"] == 2
    assert pk["bl692_overlap"]["n_gaia_dr3_id_overlaps"] == 0
    assert pk["physics_integrity"]["passed"] is True
    assert pk["physics_integrity"]["n_pol_ratio_checks"][0]["passed"] is True
    assert pk["sensitivity_ledger_sha256"] == h["parkes_uwl_ledger_sha256"]

    cosmic = rd["cosmic_phase0_gate"]
    assert cosmic is not None
    assert cosmic["ingest_gate_status"] == "hold_physical_eirp_ingest"
    assert cosmic["invariants"]["require_pointing_group_deduplication"] is True
    assert cosmic["invariants"]["forbid_keep_first_merge"] is True
    assert cosmic["invariants"]["require_string_gaia_source_ids"] is True
    assert cosmic["invariants"]["require_per_beam_sensitivity_ledger"] is True

    # GET /api/queue remains strictly structured (zero raw shell strings in cli_invocation).
    q = _ok(client, "/api/queue")
    for bucket in ("tier1_archival", "tier0_compute"):
        for job in q[bucket]:
            inv = job["cli_invocation"]
            assert isinstance(inv, dict) and {"executable", "verb", "args"} <= set(inv)


def test_v050_compare_multi_survey_radio_cache_key_weakest_link_and_validation(client):
    # 1. Default (radio_survey_ids omitted) and explicit ["bl_enriquez_2017_692"] share one
    #    normalized cache key and omit multi_survey_radio.
    base = _post(client, {"channels": ["radio"]})
    explicit_bl = _post(
        client,
        {"channels": ["radio"], "radio_survey_ids": ["bl_enriquez_2017_692"]},
    )
    assert explicit_bl["cached"] is True
    assert explicit_bl["receipt"]["results_sha256"] == base["receipt"]["results_sha256"]
    assert "multi_survey_radio" not in base["receipt"]["results"]

    # 2. Multi-survey flat_probability: BL-692 + Parkes UWL -> verified, 714 unique stars,
    #    and reversed order hits the exact same normalized cache key.
    ms_ab = _post(
        client,
        {
            "channels": ["radio"],
            "radio_survey_ids": ["bl_enriquez_2017_692", "parkes_uwl_barrett_2025"],
        },
    )
    assert ms_ab["cached"] is False
    ms_info = ms_ab["receipt"]["results"]["multi_survey_radio"]
    assert ms_info["effective_radio_tier"] == "verified"
    assert ms_info["merge_provenance"]["n_unique_physical_stars"] == 714
    assert ms_info["merge_provenance"]["n_cross_survey_overlaps"] == 0
    assert ms_info["merge_provenance"]["n_multi_epoch_collapses"] == 2
    assert ms_info["merge_provenance"]["n_shared_session_collapses"] == 4
    assert "radio" in ms_ab["receipt"]["results"]["headline"]["headline"]["terms"]

    ms_ba = _post(
        client,
        {
            "channels": ["radio"],
            "radio_survey_ids": ["parkes_uwl_barrett_2025", "bl_enriquez_2017_692"],
        },
    )
    assert ms_ba["cached"] is True
    assert ms_ba["receipt"]["results_sha256"] == ms_ab["receipt"]["results_sha256"]

    # 3. Multi-survey fixed_power_eirp obeys weakest-link tiering (v0.5.0-R4 / v0.2.3-R7).
    ms_fp = _post(
        client,
        {
            "channels": ["radio"],
            "radio_mode": "fixed_power_eirp",
            "radio_mark_id": "beacon_1e15_w",
            "radio_survey_ids": ["bl_enriquez_2017_692", "parkes_uwl_barrett_2025"],
        },
    )
    fp_info = ms_fp["receipt"]["results"]["multi_survey_radio"]
    assert fp_info["effective_radio_tier"] == "illustrative_calibration"
    assert fp_info["unverified_recovery_survey_ids"] == ["parkes_uwl_barrett_2025"]
    hl = ms_fp["receipt"]["results"]["headline"]["headline"]
    assert "radio" not in hl["terms"]
    assert "radio" in hl["excluded_illustrative_channels"]
    assert any(n["channel"] == "radio" for n in hl["headline_exclusion_notes"])

    # 4. Validation rejects unknown survey IDs, non-radio surveys, empty lists, and duplicate
    #    pointing_group_id combinations with HTTP 422.
    for bad_surveys in (
        [],
        ["nonexistent_radio_survey"],
        ["wise_allwise_m_dwarfs"],
        ["bl_enriquez_2017_692", "bl_gbt_lband_background_gaia_dr3"],
    ):
        resp = client.post(
            "/api/compare",
            json={"channels": ["radio"], "radio_survey_ids": bad_surveys},
        )
        assert resp.status_code == 422, (bad_surveys, resp.status_code, resp.text)
