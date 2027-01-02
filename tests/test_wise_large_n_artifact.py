"""Promoted large-N W3 centroid false-alarm campaign (reproduced_archive, v0.2.3a).

Offline checks only. The Atlas cutouts are never read here (they live in the gitignored
``data/cache/wise_large_n/``); only the committed artifact in ``data/calibrations/``, its pin
in the IR survey YAML and the two locked samples it must be disjoint from. Negative paths run
on ``data_copy`` trees; nothing is written inside the project tree.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

import astropy.units as u
import pytest
import yaml

from conftest import ROOT
from fermi_desk.errors import ProvenanceError
from fermi_desk.models import hephaistos
from fermi_desk.models import wise_large_n as ln
from fermi_desk.queue import runners
from fermi_desk.queue.store import JOB_DEFINITIONS, JobStore
from fermi_desk.registry import (
    large_n_bytes,
    load_factor_graph,
    load_large_n,
    load_sigma_sys_calibration,
    load_unwise_gate,
    run_validation,
    seal_large_n,
)
from fermi_desk.schemas import (
    WISE_LARGE_N_MAX_BYTES,
    WISE_LARGE_N_MIN_ABS_B_DEG,
    WISE_LARGE_N_MIN_PATCHES,
    WISE_LARGE_N_MIN_WITHHELD,
    WISE_LARGE_N_PATH,
)

IR = "hephaistos_wise_mid_ir"
JOB = "wise_independent_control_fields"
SURVEY_YAML = "data/surveys/hephaistos_wise_mid_ir.yaml"
PINNED_SHA = "dd4f1b35d89435e23f34354e67b37b8d6674d0dd91162f9d87b14443d31ca7a0"
PREP_COMMIT = "48a4828412f35884ddc092b63145c46fa6680ee8"
# The five artifacts locked before v0.2.3: byte-identical after the large-N promotion.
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


@pytest.fixture(scope="module")
def campaign(graph):
    g = load_large_n(graph.surveys[IR], graph.root)
    assert g is not None, "IR survey must pin the promoted large-N campaign"
    return g


@pytest.fixture(scope="module")
def raw():
    return (ROOT / WISE_LARGE_N_PATH).read_bytes()


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------ pin & provenance
def test_artifact_is_pinned_small_and_built_from_the_clean_prep_commit(campaign, raw, graph):
    ir = graph.surveys[IR].infrared
    assert ir.large_n_control_path == WISE_LARGE_N_PATH
    assert ir.large_n_control_sha256 == PINNED_SHA == hashlib.sha256(raw).hexdigest()
    assert campaign.file_sha256 == PINNED_SHA
    assert len(raw) < WISE_LARGE_N_MAX_BYTES and raw.endswith(b"\n")
    rec = campaign.record
    assert rec.data_tier == "reproduced_archive" and rec.rule_version == ln.RULE_VERSION
    assert rec.rng_seed == 42
    # One clean commit queried the archives and built the receipt: the v0.2.3a-prep commit.
    assert re.fullmatch(r"[0-9a-f]{40}", rec.code_git_sha) and rec.code_git_sha == PREP_COMMIT
    assert {c.cutout_code_git_sha for c in rec.sample.controls} == {PREP_COMMIT}
    assert {p.catalog_code_git_sha for p in rec.sample.patches} == {PREP_COMMIT}
    assert rec.source_receipt is not None and len(rec.source_receipt.sha256) == 64
    assert rec.source_receipt.path.startswith("runs/wise_large_n/")
    doc = json.loads(raw)
    assert seal_large_n(doc)["content_sha256"] == rec.content_sha256
    assert large_n_bytes(doc) == raw  # canonical serialisation, byte for byte
    # The true archive window (first catalog query to last cutout) precedes the assembly.
    start, end = (datetime.fromisoformat(t) for t in rec.query_window_utc)
    assert start < end <= datetime.fromisoformat(rec.fetch.assembled_at_utc)
    times = [datetime.fromisoformat(c.cutout_fetched_at_utc) for c in rec.sample.controls]
    assert start <= min(times) and max(times) == end
    assert rec.config["allow_dirty"] is False and rec.config["fetch"] is True
    assert rec.config["max_patches"] is None and rec.config["max_new_cutouts"] is None


def test_the_five_locked_artifacts_are_byte_identical():
    for rel, sha in LOCKED.items():
        assert _sha(ROOT / rel) == sha, rel
    assert len(LOCKED) == 5


# ---------------------------------------------------------------- sample & disjointness
def test_sample_is_large_strictly_withheld_and_high_latitude(campaign):
    rec = campaign.record
    controls, patches = rec.sample.controls, rec.sample.patches
    assert rec.n_withheld == len(controls) >= WISE_LARGE_N_MIN_WITHHELD
    assert len(patches) == 60 >= WISE_LARGE_N_MIN_PATCHES
    assert {c.split for c in controls} == {"withheld"}
    assert all(abs(c.b_deg) > WISE_LARGE_N_MIN_ABS_B_DEG for c in controls)
    assert all(abs(p.b_deg) - p.radius_deg > WISE_LARGE_N_MIN_ABS_B_DEG for p in patches)
    per_patch = {p.patch_id: 0 for p in patches}
    for c in controls:
        per_patch[c.patch_id] += 1
    assert max(per_patch.values()) <= rec.config["per_patch_cap"] == 24
    assert sum(v > 0 for v in per_patch.values()) >= WISE_LARGE_N_MIN_PATCHES
    # The Gate #1 cuts, unchanged.
    for c in controls:
        assert c.ruwe < 1.4 and 8.0 <= c.w3snr <= 20.0
        assert (c.cc_flags, c.ext_flg, c.n_gaia_neighbours) == ("0000", 0, 0)
        assert c.sigma_stat_arcsec == pytest.approx(
            ln.sigma_stat(c.w3snr).to_value(u.arcsec), abs=1e-12
        )
    fetch = rec.fetch
    assert fetch.n_patch_failures == 0
    assert (
        fetch.n_measured == len(controls) and fetch.n_selected == fetch.n_measured + fetch.n_failed
    )
    assert all(f["kind"] in ("unusable_content", "centroid_diverged") for f in fetch.failures)
    counts = rec.sample.cut_counts_total
    assert counts["selected_controls"] == fetch.n_selected
    # No candidate had to be removed for belonging to a locked sample: the cones are disjoint.
    assert counts["after_prior_sample_exclusion"] == counts["after_hephaistos_exclusion"]


def test_zero_gaia_id_overlap_with_gate1_and_unwise(campaign, graph):
    rec = campaign.record
    gate1 = load_sigma_sys_calibration(graph.surveys[IR], graph.root)
    unwise = load_unwise_gate(graph.surveys[IR], graph.root)
    fresh = {c.gaia_dr3_source_id for c in rec.sample.controls}
    gate1_ids = {str(c.gaia_dr3_source_id) for c in gate1.record.controls}
    unwise_ids = {c.gaia_dr3_source_id for c in unwise.record.sample.controls}
    assert (len(gate1_ids), len(unwise_ids)) == (154, 252)
    assert len(fresh) == rec.n_withheld and not fresh & gate1_ids and not fresh & unwise_ids
    assert all(isinstance(s, str) and s.isdigit() for s in fresh)  # ruling v0.2.1-R4
    assert rec.locked_sigma_sys_sha256 == rec.disjoint_from_gate1_sha256 == gate1.file_sha256
    assert rec.disjoint_from_unwise_sha256 == unwise.file_sha256
    assert (rec.locked_inputs.n_gate1_stars, rec.locked_inputs.n_unwise_stars) == (154, 252)
    assert all(p.nearest_gate1_patch_separation_deg >= 6.0 for p in rec.sample.patches)
    assert all(p.nearest_unwise_patch_separation_deg >= 6.0 for p in rec.sample.patches)
    s = campaign.summary()
    assert s["n_shared_with_gate1"] == s["n_shared_with_unwise"] == 0


def test_every_gaia_id_in_the_artifact_is_a_string(raw):
    def walk(obj, key=None):
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield from walk(v, k)
        elif isinstance(obj, list):
            for v in obj:
                yield from walk(v, key)
        else:
            yield key, obj

    doc = json.loads(raw)
    ids = [v for k, v in walk(doc) if k == "gaia_dr3_source_id"]
    assert len(ids) >= WISE_LARGE_N_MIN_WITHHELD
    assert all(isinstance(v, str) and v.isdigit() for v in ids)
    assert all(
        not isinstance(v, int) or isinstance(v, bool) or abs(v) < 2**53 for _, v in walk(doc)
    )


# -------------------------------------------------------------- frozen floor & results
def test_floor_is_the_locked_gate1_value_and_was_never_refitted(campaign, graph):
    rec = campaign.record
    gate1 = load_sigma_sys_calibration(graph.surveys[IR], graph.root)
    locked = float(gate1.sigma_sys.to_value(u.arcsec))
    floors = rec.evaluation["floors"]
    assert (
        rec.locked_inputs.sigma_sys_arcsec == locked == floors["locked_gate1"]["sigma_sys_arcsec"]
    )
    assert locked == pytest.approx(0.4356, abs=5e-5)
    assert floors["legacy_baseline"]["sigma_sys_arcsec"] == 0.5
    assert floors["zero_floor"]["sigma_sys_arcsec"] == 0.0
    fresh = rec.evaluation["fresh_sigma_sys"]
    assert fresh["diagnostic_only"] is True
    assert (
        floors["fresh_robust_median"]["sigma_sys_arcsec"]
        == (fresh["by_estimator_arcsec"]["robust_median"])
    )
    assert floors["fresh_robust_median"]["out_of_sample"] is False
    # The locked Gate #1 file still says what it said (and still hashes to its pin).
    assert gate1.file_sha256 == LOCKED["data/calibrations/wise_sigma_sys_control.json"]


def test_stored_statistics_are_recomputed_offline(campaign, raw):
    doc = json.loads(raw)
    got = ln.recompute_large_n(doc)
    assert got["max_offset_separation_residual_arcsec"] < 1e-6
    lock, stored = (
        got["evaluation"]["floors"]["locked_gate1"],
        doc["evaluation"]["floors"]["locked_gate1"],
    )
    n = campaign.record.n_withheld
    for k in ("3", "4", "5"):
        row = stored["screen"][k]
        assert lock["screen"][k]["n_flagged"] == row["n_flagged"]
        assert row["n_stars"] == n and row["rate"] == row["n_flagged"] / n
        assert row["clopper_pearson_95"] == pytest.approx(
            list(hephaistos.clopper_pearson(row["n_flagged"], n))
        )
    assert lock["ks_rayleigh_p_value"] == pytest.approx(stored["ks_rayleigh_p_value"], abs=1e-9)
    # Every star above 3 sigma is in the audit table, with its fields.
    out = doc["evaluation"]["outliers_above_3sigma_locked_floor"]
    assert len(out) == stored["screen"]["3"]["n_flagged"]
    assert all(o["normalized_offset_locked_floor"] > ln.level_threshold(3) for o in out)
    assert set(doc["evaluation"]["sigma_levels"]) == {"3", "4", "5"}
    assert "recomputed" in campaign.detail


def test_validate_enforces_the_promotion_end_to_end(campaign):
    res = {r.name: r for r in run_validation(ROOT)}
    row = res["large_n_wise_promotion"]
    assert row.ok, row.detail
    n = campaign.record.n_withheld
    for needle in (
        "pinned by hephaistos_wise_mid_ir",
        PINNED_SHA[:16],
        "reproduced_archive",
        f"{n} withheld controls in 60 patches",
        f"0 of {n} ids among the 154 Gate #1 or the 252 unWISE controls",
        "never refitted",
        "all statistics recomputed",
    ):
        assert needle in row.detail, needle
    assert all(r.ok for r in res.values()), [r.name for r in res.values() if not r.ok]
    # 43 through v0.2.3. v0.3.0c: + citation:CITATION.cff, mission_registry, the two
    # pilot missions and ledger. v0.3.0e-prep: + gaia_dr4_overlay_promotion and
    # mission:gaia_dr4_bl692_astrometric_audit. v0.4.0a: + unit:beacon_eirp_w and 3 radio_mark:* checks.
    # v0.4.0b-prep: + fixed_power_recovery_promotion and mission:bl692_fixed_power_recovery_audit.
    # v0.4.1: + adversary_claim:data/adversary_claims/cosmic_table3.yaml.
    # v0.5.0: + parkes_uwl_barrett_2025 (survey + checksum + catalog_schema + provenance + sensitivity_ledger).
    assert len(res) == 62


# ------------------------------------------------------------------- tamper rejection
def _check(data_copy):
    (res,) = [r for r in run_validation(data_copy) if r.name == "large_n_wise_promotion"]
    return res


class _Forger:
    """Writes a re-sealed, re-pinned variant of the artifact into a data_copy tree."""

    def __init__(self, root, raw):
        self.root, self.raw, self.pinned = root, raw, PINNED_SHA

    def __call__(self, mutate) -> str:
        d = json.loads(self.raw)
        mutate(d)
        data = large_n_bytes(seal_large_n(d))
        (self.root / WISE_LARGE_N_PATH).write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        path = self.root / SURVEY_YAML
        text = path.read_text("utf-8")
        assert text.count(self.pinned) == 1
        path.write_text(text.replace(self.pinned, sha), "utf-8")
        self.pinned = sha
        return _check(self.root).detail


def test_tampering_with_the_pinned_artifact_is_rejected(raw, data_copy, graph):
    target = data_copy / WISE_LARGE_N_PATH
    assert _check(data_copy).ok
    # 1. One changed byte breaks the SHA-256 pin.
    target.write_bytes(raw.replace(b'"withheld"', b'"Withheld"', 1))
    res = _check(data_copy)
    assert not res.ok and "sha256" in res.detail
    with pytest.raises(ProvenanceError, match="sha256"):
        load_large_n(load_factor_graph(data_copy).surveys[IR], data_copy)
    forged = _Forger(data_copy, raw)
    # 2. Re-sealed and re-pinned forgeries fail the offline recomputation.
    detail = forged(
        lambda d: d["evaluation"]["floors"]["locked_gate1"]["screen"]["3"].update(n_stars=7)
    )
    assert "ProvenanceError" in detail
    detail = forged(lambda d: d["sample"]["controls"][0].update(offset_arcsec=0.01))
    assert "ProvenanceError" in detail

    # 3. A refitted floor, a leaked Gate #1 star and a leaked unWISE star are leakage.
    def refit(d):
        fresh = d["evaluation"]["floors"]["fresh_robust_median"]["sigma_sys_arcsec"]
        d["evaluation"]["floors"]["locked_gate1"]["sigma_sys_arcsec"] = fresh
        d["locked_inputs"]["sigma_sys_arcsec"] = fresh

    assert "LeakageError" in forged(refit)
    gate1 = load_sigma_sys_calibration(graph.surveys[IR], graph.root)
    unwise = load_unwise_gate(graph.surveys[IR], graph.root)
    for donor in (
        str(gate1.record.controls[0].gaia_dr3_source_id),
        unwise.record.sample.controls[0].gaia_dr3_source_id,
    ):
        detail = forged(
            lambda d, donor=donor: d["sample"]["controls"][0].update(gaia_dr3_source_id=donor)
        )
        assert "LeakageError" in detail, donor
    # 4. A synthetic or dirty-commit file can never be pinned.
    assert "can never be pinned" in forged(lambda d: d.update(data_tier="synthetic_proxy"))
    detail = forged(lambda d: d.update(code_git_sha="dirty"))
    assert "ProvenanceError" in detail and "clean" in detail

    # 5. Fewer than 1000 withheld controls is refused as undersized.
    def shrink(d):
        d["sample"]["controls"] = d["sample"]["controls"][:999]
        d["fetch"]["n_measured"] = 999
        d["fetch"]["n_selected"] = 999 + d["fetch"]["n_failed"]
        d["evaluation"]["n_withheld"] = 999

    assert "undersized" in forged(shrink)


def test_unpinned_artifact_on_disk_is_a_provenance_error(data_copy):
    path = data_copy / SURVEY_YAML
    survey = yaml.safe_load(path.read_text("utf-8"))
    del survey["infrared"]["large_n_control_path"], survey["infrared"]["large_n_control_sha256"]
    path.write_text(yaml.safe_dump(survey, sort_keys=False), "utf-8")
    res = _check(data_copy)
    assert not res.ok and "no survey pins" in res.detail
    (data_copy / WISE_LARGE_N_PATH).unlink()
    res = _check(data_copy)
    assert res.ok and "not promoted yet" in res.detail


# --------------------------------------------------------------- surfaces & the queue
def test_ir_drilldown_reports_the_campaign_beside_gate1(graph, campaign):
    from fermi_desk.inference.ir_drilldown import large_n_control_campaign

    block = large_n_control_campaign(graph)
    assert block["file_sha256"] == PINNED_SHA and block["linked_archival_job"] == JOB
    assert block["data_tier"] == "reproduced_archive"
    cmp_ = block["gate1_comparison"]
    assert [r["floor"] for r in cmp_["floors"]] == ["locked_gate1", "legacy_baseline", "zero_floor"]
    n = campaign.record.n_withheld
    locked, legacy, zero = cmp_["floors"]
    # The Gate #1 column is the locked withheld half: 0/77 at the floor, 11/77 without it.
    g1 = locked["gate1_withheld"]
    assert (g1["n_stars"], g1["false_alarm"]["3"]["n_flagged"]) == (77, 0)
    assert g1["false_alarm"]["3"]["clopper_pearson_95"][1] == pytest.approx(0.0468, abs=1e-4)
    assert g1["ks_rayleigh_p_value"] == pytest.approx(0.448, abs=1e-3)
    assert legacy["gate1_withheld"]["ks_rayleigh_p_value"] == pytest.approx(0.014, abs=1e-3)
    assert zero["gate1_withheld"]["false_alarm"]["3"]["n_flagged"] == 11
    stored = campaign.record.evaluation["floors"]
    for row in cmp_["floors"]:
        cell = row["large_n"]
        assert cell["n_stars"] == n and set(cell["false_alarm"]) == {"3", "4", "5"}
        assert cell["false_alarm"] == {
            k: {key: stored[row["floor"]]["screen"][k][key] for key in cell["false_alarm"][k]}
            for k in ("3", "4", "5")
        }
        assert (
            cell["max_normalized_offset"]
            == stored[row["floor"]]["normalized_offset_quantiles"]["max"]
        )
    fresh = cmp_["fresh_sigma_sys"]
    assert fresh["gate1_calibration_half_locked"]["robust_median"] == pytest.approx(
        0.4356, abs=5e-5
    )
    assert set(fresh["large_n_diagnostic"]) == {"robust_median", "rayleigh_mle", "moment"}
    assert "never" in block["statement"] or "not refitted" in block["statement"]
    assert "illustrative_calibration" in block["tier_note"]
    assert (
        cmp_["samples"]["large_n"]["n_stars"] == n
        and cmp_["samples"]["gate1_withheld"]["n_stars"] == 77
    )


def test_queue_job_is_completed_by_the_artifact_and_keeps_its_prediction(graph, tmp_path, campaign):
    job = next(j for j in JOB_DEFINITIONS if j.job_id == JOB)
    assert job.archival_script == "scripts/run_wise_large_n_controls.py"
    done = runners.control_fields_completion(graph)
    assert done["output_sha256"] == PINNED_SHA and done["output_path"] == WISE_LARGE_N_PATH
    assert done["code_git_sha"] == PREP_COMMIT and done["rng_seed"] == 42
    s = JobStore(tmp_path / "queue.sqlite")
    try:
        s.seed(graph)
        row = s.get(JOB)
        assert row["status"] == "completed" and row["output_sha256"] == PINNED_SHA
        assert row["code_git_sha"] == PREP_COMMIT and row["output_path"] == WISE_LARGE_N_PATH
        # The registered prediction is untouched: 1.058 bits for 200,000 control stars.
        assert row["expected_eig_bits"] == pytest.approx(1.0584, abs=1e-4)
        assert json.loads(row["parameters_json"])["n_control_stars"] == 200000
        assert s.executions(JOB) == []  # a Tier-1 job is never run by the queue
        # Non-destructive: re-seeding changes nothing, and a rejected row is left alone.
        before = dict(row)
        assert s.seed(graph) == [] and s.get(JOB) == before
    finally:
        s.close()
    s = JobStore(tmp_path / "states.sqlite")
    try:
        s.seed(graph)
        # A rejected row is never resurrected ...
        s.conn.execute("UPDATE jobs SET status='rejected' WHERE job_id=?", (JOB,))
        s.conn.commit()
        assert JOB not in s.sync_archival_completions(graph)
        assert s.get(JOB)["status"] == "rejected"
        # ... and a claimed row is completed without losing its claim.
        s.conn.execute(
            "UPDATE jobs SET status='claimed', claimed_by='alice' WHERE job_id=?", (JOB,)
        )
        s.conn.commit()
        assert JOB in s.sync_archival_completions(graph)
        row = s.get(JOB)
        assert row["status"] == "completed" and row["claimed_by"] == "alice"
        assert row["expected_eig_bits"] == pytest.approx(1.0584, abs=1e-4)
    finally:
        s.close()
    ev = runners.control_fields_evidence(graph, job.parameters)
    assert ev["kind"] == "large_n_false_alarm" and ev["artifact_sha256"] == PINNED_SHA
    assert ev["predicted_eig_bits"] == pytest.approx(1.0584, abs=1e-4)
    assert ev["predicted_n_control_stars"] == 200000
    assert ev["n_withheld"] == campaign.record.n_withheld
    assert ev["realized"]["commensurability"]["commensurable"] is False
    assert 0 < ev["realized"]["same_definition_at_realized_n"]["eig_bits"] < 0.05
    assert ev["realized"]["screen_false_alarm_update"]["realized_information_bits"] > 0
    assert "1.058" in ev["statement"] and "illustrative_calibration" in ev["tier_note"]


def test_a_tree_without_the_pin_leaves_the_job_open(data_copy, tmp_path):
    path = data_copy / SURVEY_YAML
    survey = yaml.safe_load(path.read_text("utf-8"))
    del survey["infrared"]["large_n_control_path"], survey["infrared"]["large_n_control_sha256"]
    path.write_text(yaml.safe_dump(survey, sort_keys=False), "utf-8")
    (data_copy / WISE_LARGE_N_PATH).unlink()
    graph = load_factor_graph(data_copy)
    assert runners.control_fields_completion(graph) is None
    job = next(j for j in JOB_DEFINITIONS if j.job_id == JOB)
    assert runners.control_fields_evidence(graph, job.parameters) is None
    s = JobStore(tmp_path / "queue.sqlite")
    try:
        s.seed(graph)
        assert s.get(JOB)["status"] == "open"
    finally:
        s.close()
    assert load_large_n(graph.surveys[IR], data_copy) is None
