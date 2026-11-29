"""Offline tests of ``scripts/run_wise_low_latitude.py`` (v0.3.0d, Pilot Mission 2 runner).

Everything runs against the real committed registry: the frozen ``spec.json`` and the
witnessed assignment ``m2-001`` (drand round 34385204). The archive is the script's seeded
in-memory SYNTHETIC stand-in (``synthetic_proxy``); no test opens a socket, and the live
modes are driven through an injected opener.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from conftest import ROOT
from fermi_desk.cli import app
from fermi_desk.errors import ProvenanceError, SubmissionError
from fermi_desk.intake import reconcile
from fermi_desk.intake import submit as assembly
from fermi_desk.intake.artifact_validator import validate_artifact_dir
from fermi_desk.intake.importer import GitIdentity, admit_verifier_record
from fermi_desk.intake.receipt import generate_signing_key
from fermi_desk.intake.schemas import ArchivalSubmission, VerifierConeQuery, VerifierRequery
from fermi_desk.queue import runners
from fermi_desk.queue.store import JOB_DEFINITIONS
from v03_git_helpers import clone, commit_files, git, init_bare, plumb_commit

JOB = "wise_low_latitude_crowding_boundary"
SPEC_SHA256 = "c3fad9d76514cd9fc36d8ebfd4dd8491771560ff1837c5540e1936832d892abd"
ASSIGNMENT_SHA256_PREFIX = "dd24bcef9d537db5"
CONES = ("ll030", "ll058", "ll038", "ll010", "ll050", "ll013")
CLEAN_SHA = "a" * 40
SCRIPT = "scripts/run_wise_low_latitude.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("run_wise_low_latitude", ROOT / SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve their module by name
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mod():
    return _load_script()


@pytest.fixture(scope="module")
def frozen(mod):
    return mod.load_frozen(ROOT)


@pytest.fixture(scope="module")
def rehearsal(mod, frozen):
    """One contributor rehearsal and its assembled envelope (read-only for the tests)."""
    result, doc, synthetic = mod.rehearse(frozen, "offline-test")
    raw = assembly.dumps(doc)
    bundle = assembly.assemble_archival_submission(
        frozen.mission,
        raw,
        operator="offline-test",
        code_git_sha=CLEAN_SHA,
        attempt_id="offline-test",
        created_at_utc="2026-11-29T15:00:00Z",
    )
    return {"result": result, "doc": doc, "raw": raw, "bundle": bundle, "synthetic": synthetic}


@pytest.fixture(scope="module")
def verifier(mod, frozen):
    """An independent verifier pass over the same synthetic archive, in its own cache."""
    result, doc, _ = mod.rehearse(frozen, "offline-verifier")
    return {"result": result, "doc": doc, "requery": mod.requery_doc(frozen, result)}


def _git_root(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
    return done.stdout


def _copy(doc):
    return json.loads(json.dumps(doc))


def _admission(mod, frozen, rehearsal, verifier, **overrides):
    kwargs = dict(
        subject_ledger=rehearsal["bundle"].ledger,
        subject_submission=rehearsal["raw"],
        requery=verifier["requery"],
        parity=mod.replay_parity(rehearsal["doc"], verifier["doc"]),
        operator="offline-verifier",
        attempt_id="offline-audit",
        record_id=f"{JOB}-offline-audit",
        code_git_sha=CLEAN_SHA,
        created_at_utc="2026-11-29T16:00:00Z",
    )
    kwargs.update(overrides)
    return mod.assemble_verifier_admission(frozen.mission, **kwargs)


# ================================================================ frozen registry
def test_runner_binds_the_witnessed_assignment_and_the_three_pins(mod, frozen):
    mission = frozen.mission
    assert mission.spec_sha256 == SPEC_SHA256 == mod.SPEC_SHA256
    assert mission.assignment_sha256.startswith(ASSIGNMENT_SHA256_PREFIX)
    assert mission.assignment_sha256 == mod.ASSIGNMENT_SHA256
    assert (mission.assignment.assignment_id, mission.assignment.drand_round) == (
        "m2-001",
        34385204,
    )
    assert tuple(c.cone_id for c in frozen.cones) == CONES == tuple(mission.assigned_cones)
    assert frozen.n_pins == 3
    assert frozen.floor_arcsec == pytest.approx(0.4355811657792913, abs=0.0)
    assert frozen.n_prior == {"gate1": 154, "unwise": 252, "large_n": 1248}
    # The Gate #1 cuts, with only the latitude band replaced by the mission's own.
    cuts = frozen.cuts
    assert (cuts.ruwe_max, cuts.w3snr_min, cuts.w3snr_max) == (1.4, 8.0, 20.0)
    assert cuts.isolation.to_value("arcsec") == 15.0
    assert frozen.protocol.max_stars_per_cone == 24 and frozen.spec.max_cones == 6


def test_a_registry_that_is_not_the_frozen_one_is_refused(mod, monkeypatch):
    monkeypatch.setattr(mod, "SPEC_SHA256", "0" * 64)
    with pytest.raises(ProvenanceError, match="not the frozen"):
        mod.load_frozen(ROOT)
    monkeypatch.undo()
    monkeypatch.setattr(mod, "ASSIGNMENT_SHA256", "0" * 64)
    with pytest.raises(ProvenanceError, match="not the witnessed"):
        mod.load_frozen(ROOT)


def test_templates_render_the_drawn_cones_and_the_count_twin(mod, frozen):
    assert len(mod.validate_templates(frozen)) == 5
    cone = frozen.cones[0]
    adql = mod.main_adql(frozen, cone)
    assert adql == reconcile.render_adql(frozen.spec.adql_template, cone)
    assert "CIRCLE('ICRS', 225.3942, -39.2371, 2)" in adql
    count = mod.count_star_adql(adql)
    assert count.startswith("SELECT COUNT(*) AS n FROM gaiadr3.gaia_source AS gs JOIN ")
    assert " ORDER BY " not in count
    assert count.partition(" FROM ")[2] == adql.partition(" FROM ")[2].rpartition(" ORDER BY ")[0]
    with pytest.raises(mod.RunnerError):
        mod.count_star_adql("SELECT 1")
    iso = mod.isolation_adql(frozen, 10.123456789, -5.5)
    assert "CIRCLE('ICRS', 10.1234568, -5.5000000, 0.0041667)" in iso
    url = mod.cutout_url(frozen, "0749m349_ac51", 75.5, -34.25)
    assert url.startswith(frozen.endpoints["irsa_ibe"] + "07/0749/0749m349_ac51/")
    assert url.endswith("?center=75.5,-34.25&size=60arcsec&gzip=false")
    with pytest.raises(mod.ArchiveReplyError):
        mod.cutout_url(frozen, "../../etc", 1.0, 1.0)


# ======================================================================= dry run
def test_dry_run_passes_end_to_end_and_writes_nothing(mod, capsys):
    before = mod._snapshot(ROOT)
    status_before = _git_root("status", "--porcelain")
    assert mod.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert mod._snapshot(ROOT) == before
    assert _git_root("status", "--porcelain") == status_before
    for needle in (
        f"spec.json        sha256 {SPEC_SHA256}  OK",
        "drand round 34385204",
        "3 of 3 SHA-256 pins verified",
        "SYNTHETIC in-memory archive",
        "144 selected, 144 measured",
        "evidence_status=archive_audited(0/6) closes_job=False",
        "reconcile (intake/reconcile.py): qualified",
        "evidence_status=archive_audited(6/6) closes_job=True",
        "files written inside the repository: 0",
        "DRY RUN PASSED",
    ):
        assert needle in out, needle
    # Every validator stage of both sides passed, and every rehearsed refusal was caught.
    assert out.count("PASS    ") == 11 + 11 and "FAIL" not in out
    assert out.count("CAUGHT  ") == 3 and "MISSED" not in out


def test_modes_are_mutually_exclusive_and_one_is_required(mod):
    for argv in ([], ["--dry-run", "--fetch"], ["--fetch", "--verify-requery"]):
        with pytest.raises(SystemExit):
            mod.main(argv)
    assert mod.main(["--dry-run", "--min-interval", "0.1"]) == mod.EXIT_REFUSED


# ============================================================ contributor envelope
def test_rehearsal_follows_the_frozen_protocol(mod, frozen, rehearsal):
    doc, result = rehearsal["doc"], rehearsal["result"]
    assert result.complete and [c["cone_id"] for c in doc["cones"]] == list(CONES)
    seed = frozen.derived_seed
    stars = doc["w3_centroid"]["stars"]
    assert len(stars) == 144 and len({s["source_id"] for s in stars}) == 144
    for cone in doc["cones"]:
        assert cone["query_status_leading"] == "OK" and cone["votable_complete"]
        assert cone["count_star"] == cone["declared_row_count"] == len(cone["precut_rows"]) == 34
        assert cone["maxrec"] == mod.MAXREC and cone["adql"].endswith("ORDER BY gs.source_id")
        mine = [s for s in stars if s["cone_id"] == cone["cone_id"]]
        assert len(mine) == cone["n_after_cuts"] == 24  # the per-cone cap
        assert sum(cone["exclusion_counts"].values()) + 24 == 34
        assert cone["exclusion_counts"]["ruwe"] == 2  # RUWE 1.9 and an empty RUWE
        assert cone["exclusion_counts"]["per_cone_cap"] >= 4
        keys = [
            assembly.mission_math.candidate_order_key(seed, cone["cone_id"], s["source_id"])
            for s in mine
        ]
        assert keys == sorted(keys)  # the SHA-256 order keyed by the witnessed seed
        # Cells are the archive's own text, never JSON numbers.
        assert all(
            v is None or type(v) is str for r in cone["precut_rows"] for v in r["science_values"]
        )
        assert all(type(r["source_id"]) is str for r in cone["precut_rows"])
    assert doc["w3_centroid"]["floor_arcsec"] == frozen.floor_arcsec
    baseline = doc["w3_centroid"]["summary"]["baseline_three_sigma"]
    assert (baseline["n_flagged"], baseline["n_stars"]) == (41, 1248)
    assert baseline["clopper_pearson_95"][1] == pytest.approx(0.0443, abs=5e-5)
    assert set(doc["w3_centroid"]["summary"]["screens"]) == {"3", "4", "5"}
    for star in stars:
        assert len(star["cutout_sha256"]) == 64 and star["cutout_bytes"] > 0
        assert star["coadd_id"].endswith("_ac51") and star["status"] == "measured"
        assert star["offset_arcsec"] is not None
        assert star["allwise_catalog_offset_arcsec"] == pytest.approx(0.05, abs=1e-3)
    controls = doc["control_summary"]
    assert controls["n_controls_injected"] == 144 and controls["n_controls_recovered"] >= 130
    # One data query per drawn cone, and one request for everything else it needed.
    assert rehearsal["synthetic"].n_requests["irsa_ibe"] == 144
    assert result.n_sent["cone_data"] == 6 and result.n_sent["cone_count"] == 6


def test_envelope_is_json_only_and_passes_validate_artifact_only(tmp_path, rehearsal):
    bundle = rehearsal["bundle"]
    envelope = assembly.write_envelope(bundle, tmp_path / "submission")
    files = [p for p in envelope.rglob("*") if p.is_file()]
    assert len(files) == 5 and {p.suffix for p in files} == {".json"}
    assert not any(b"SIMPLE  =" in p.read_bytes() for p in files)  # no FITS bytes anywhere
    verdict = validate_artifact_dir(envelope)
    assert verdict.ok, [e.code for e in verdict.errors]
    ledger = bundle.ledger
    assert ledger["evidence_status"] == "archive_audited(0/6)" and ledger["closes_job"] is False
    assert ledger["author_role"] == "contributor" and ledger["supersession"] == "active"
    assert ledger["scientific_outcome"] == rehearsal["doc"]["w3_centroid"]["summary"]["decision"]
    assert ledger["spec_sha256"] == SPEC_SHA256
    # The same check through the CLI verb a contributor runs.
    result = CliRunner().invoke(app, ["validate", "--artifact-only", str(envelope)])
    assert result.exit_code == 0, result.output
    handoff = assembly.render_handoff(_mission(), bundle, verdict)
    assert all(f"## {title}" in handoff for title in assembly.HANDOFF_SECTIONS)
    assert "34385204" in handoff


def _mission():
    from fermi_desk.intake.missions import load_mission

    return load_mission(ROOT, JOB)


def test_overflow_ends_the_attempt_as_an_honest_technical_failure(mod, frozen, tmp_path):
    result, doc, synthetic = mod.rehearse(frozen, "offline-overflow", overflow_cones=["ll038"])
    assert not result.complete and "overflow" in result.ended_by
    # ll030 and ll058 are complete; ll038 has a rowless receipt; nothing later was queried.
    assert [c["cone_id"] for c in doc["cones"]] == ["ll030", "ll058", "ll038"]
    failed = doc["cones"][2]
    assert failed["query_status_trailing"] == "OVERFLOW" and failed["precut_rows"] == []
    assert (failed["n_after_cuts"], failed["exclusion_counts"]) == (0, {})
    assert result.n_sent["cone_data"] == 3 and synthetic.n_requests["irsa_ibe"] == 48
    bundle = assembly.assemble_archival_submission(
        frozen.mission,
        assembly.dumps(doc),
        operator="offline-test",
        code_git_sha=CLEAN_SHA,
        attempt_id="offline-overflow",
        created_at_utc="2026-11-29T15:00:00Z",
    )
    ledger = bundle.ledger
    assert (ledger["execution_status"], ledger["scientific_outcome"]) == (
        "technical_failure",
        "not_applicable",
    )
    assert not ledger["qualified_null_controls_passed"] and not ledger["closes_job"]
    assert validate_artifact_dir(assembly.write_envelope(bundle, tmp_path / "s")).ok


# ================================================== verifier re-query and admission
def test_verifier_requery_reconciles_and_is_admitted(mod, frozen, rehearsal, verifier):
    requery = VerifierRequery.model_validate_json(assembly.dumps(verifier["requery"]))
    assert [c.cone_id for c in requery.cones] == list(CONES)
    assert set(verifier["requery"]["cones"][0]) == set(VerifierConeQuery.model_fields)
    assert mod.replay_parity(rehearsal["doc"], verifier["doc"]) == []
    files, report = _admission(mod, frozen, rehearsal, verifier)
    assert report.classification == "qualified" and report.qualified_null_eligible
    assert sorted(p.rsplit("/", 1)[1] for p in files) == [
        "audit_note.json",
        "verifier_requery.json",
        f"{JOB}-offline-audit.json",
    ]
    verdict = mod.check_admission(
        files, mod.registered_tree(frozen.mission, rehearsal["bundle"].files)
    )
    assert verdict.ok, [(e.stage, e.code) for e in verdict.errors]
    record = json.loads(files[f"ledger/{JOB}-offline-audit.json"])
    assert record["author_role"] == "verifier" and record["closes_job"] is True
    assert record["evidence_status"] == "archive_audited(6/6)"
    assert record["subject_record_id"] == rehearsal["bundle"].record_id
    note = json.loads(files[f"artifacts/{JOB}/offline-audit/audit_note.json"])
    assert (note["kind"], note["n_cones_audited"], note["n_cones_assigned"]) == (
        "archive_audit",
        6,
        6,
    )
    assert (
        note["requery_sha256"]
        == hashlib.sha256(files[f"artifacts/{JOB}/offline-audit/verifier_requery.json"]).hexdigest()
    )


def test_admit_verifier_record_accepts_the_runner_admission(
    mod, frozen, rehearsal, verifier, tmp_path
):
    """Parity with the maintainer path: the signed exact-tree admission takes these files."""
    files, _ = _admission(mod, frozen, rehearsal, verifier)
    bare = init_bare(tmp_path / "upstream.git")
    seed = clone(bare, tmp_path / "seed")
    init = commit_files(seed, {"README.md": b"# synthetic upstream\n"}, "init")
    tree = {
        "ledger/.gitkeep": b"",
        **mod.registered_tree(frozen.mission, rehearsal["bundle"].files),
    }
    base = plumb_commit(seed, init, tree, "main: contributor record imported")
    git(seed, "push", "--quiet", "origin", f"{base}:refs/heads/main")
    private_seed, public_key = generate_signing_key()
    admitted = admit_verifier_record(
        files,
        signing_seed=private_seed,
        trusted_public_key=public_key,
        remote=str(bare),
        identity=GitIdentity("Synthetic Maintainer", "maintainer@example.invalid"),
        commit_date="2026-11-29T16:30:00Z",
        work_dir=tmp_path / "kept",
    )
    assert admitted.dry_run and not admitted.published and admitted.base_commit == base
    assert admitted.record_id == f"{JOB}-offline-audit"
    changed = git(
        Path(admitted.repository), "diff-tree", "-r", "--name-only", base, admitted.import_commit
    )
    assert sorted(changed.splitlines()) == sorted(files)


def test_partial_requery_is_recorded_as_a_partial_audit_that_closes_nothing(
    mod, frozen, rehearsal, verifier
):
    partial = _copy(verifier["requery"])
    partial["cones"] = partial["cones"][:4]
    files, report = _admission(mod, frozen, rehearsal, verifier, requery=partial)
    record = json.loads(files[f"ledger/{JOB}-offline-audit.json"])
    assert report.classification == "audit_incomplete"
    assert record["evidence_status"] == "archive_audited(4/6)"
    assert (record["execution_status"], record["scientific_outcome"]) == (
        "audit_pending",
        "inconclusive",
    )
    assert record["closes_job"] is False and record["qualified_null_controls_passed"] is False
    assert mod.check_admission(
        files, mod.registered_tree(frozen.mission, rehearsal["bundle"].files)
    ).ok


# ============================================================== tamper detection
def test_swapped_source_id_is_caught(mod, frozen, rehearsal, verifier):
    doc = rehearsal["doc"]
    selected = {s["source_id"] for s in doc["w3_centroid"]["stars"]}
    mission = frozen.mission

    def swap(forged):
        cone = forged["cones"][0]
        row = next(r for r in cone["precut_rows"] if r["source_id"] not in selected)
        row["source_id"] = str(int(row["source_id"]) + 400)
        return cone

    # 1. A bare edit breaks the receipt's own digests: the envelope cannot be assembled.
    naive = _copy(doc)
    swap(naive)
    codes = {
        f.code
        for f in reconcile.check_submission(
            ArchivalSubmission.model_validate_json(assembly.dumps(naive)),
            assigned_cones=mission.assigned_cones,
            spec=mission.spec,
        )
    }
    assert {"submitted_multiset_digest_mismatch", "submitted_science_digest_mismatch"} <= codes
    with pytest.raises(SubmissionError, match="internally inconsistent"):
        assembly.assemble_archival_submission(
            mission,
            assembly.dumps(naive),
            operator="forger",
            code_git_sha=CLEAN_SHA,
            attempt_id="offline-test",
            created_at_utc="2026-11-29T15:00:00Z",
        )

    # 2. A self-consistent forgery (equal count, digests recomputed) passes the contributor
    #    validator and is caught by the verifier's complete re-query.
    forged = _copy(doc)
    cone = swap(forged)
    ids = [r["source_id"] for r in cone["precut_rows"]]
    cone["precut_multiset_sha256"] = reconcile.precut_multiset_sha256(cone["cone_id"], ids)
    cone["science_multiset_sha256"] = reconcile.science_multiset_sha256(
        cone["cone_id"],
        forged["science_columns"],
        [(r["source_id"], r["science_values"]) for r in cone["precut_rows"]],
    )
    raw = assembly.dumps(forged)
    bundle = assembly.assemble_archival_submission(
        mission,
        raw,
        operator="forger",
        code_git_sha=CLEAN_SHA,
        attempt_id="offline-test",
        created_at_utc="2026-11-29T15:00:00Z",
    )
    assert bundle.ledger["scientific_outcome"] == "qualified_null"  # nothing local notices
    files, report = _admission(
        mod, frozen, rehearsal, verifier, subject_ledger=bundle.ledger, subject_submission=raw
    )
    assert report.classification == "multiset_mismatch"
    assert {"omitted_source", "unexpected_source"} <= set(report.codes())
    record = json.loads(files[f"ledger/{JOB}-offline-audit.json"])
    assert record["closes_job"] is False and record["scientific_outcome"] == "inconclusive"
    base = mod.registered_tree(mission, bundle.files)
    assert mod.check_admission(files, base).ok  # an honest non-closing audit record
    # A verifier record that still claimed to close the job is refused at admission.
    record["closes_job"], record["scientific_outcome"] = True, "qualified_null"
    record["qualified_null_controls_passed"] = True
    closing = {**files, f"ledger/{JOB}-offline-audit.json": assembly.dumps(record)}
    verdict = mod.check_admission(closing, base)
    assert not verdict.ok
    assert {"verifier_premature_close", "controls_flag_mismatch"} <= {
        e.code for e in verdict.errors
    }


def test_altered_cutout_digest_is_caught(mod, frozen, rehearsal, verifier, tmp_path):
    forged = _copy(rehearsal["doc"])
    star = forged["w3_centroid"]["stars"][7]
    star["cutout_sha256"] = hashlib.sha256(b"another image").hexdigest()
    # 1. The verifier's separately fetched cutout does not hash to the submitted digest.
    findings = mod.replay_parity(forged, verifier["doc"])
    assert [(f["code"], f["where"]) for f in findings] == [
        ("cutout_digest_mismatch", star["source_id"])
    ]
    with pytest.raises(mod.RunnerError, match="does not reproduce the submission"):
        _admission(mod, frozen, rehearsal, verifier, parity=findings)
    # 2. Editing the digest inside an assembled envelope breaks its SHA-256 bindings.
    envelope = assembly.write_envelope(rehearsal["bundle"], tmp_path / "submission")
    path = envelope / "artifacts" / JOB / "offline-test" / "archival_submission.json"
    original = rehearsal["doc"]["w3_centroid"]["stars"][7]["cutout_sha256"]
    path.write_bytes(path.read_bytes().replace(original.encode(), star["cutout_sha256"].encode()))
    verdict = validate_artifact_dir(envelope)
    assert not verdict.ok and "sha256_mismatch" in {e.code for e in verdict.errors}
    # 3. A changed measurement or selection is a replay difference too.
    moved = _copy(rehearsal["doc"])
    moved["w3_centroid"]["stars"][0]["offset_arcsec"] += 0.5
    assert {f["code"] for f in mod.replay_parity(moved, verifier["doc"])} == {
        "measurement_mismatch"
    }
    dropped = _copy(rehearsal["doc"])
    del dropped["w3_centroid"]["stars"][3]
    assert "selection_mismatch" in {f["code"] for f in mod.replay_parity(dropped, verifier["doc"])}


# ================================================================ VOTable transport
def test_votable_decoding_and_fail_closed_query_status(mod):
    rows = [["1", "1.50", None], ["2", "1.5", "x"]]
    reply = mod.parse_votable(mod.render_votable(["source_id", "A", "b"], rows, nrows=True))
    assert reply.ok() and reply.columns == ("source_id", "a", "b")
    assert reply.rows == (("1", "1.50", None), ("2", "1.5", "x"))  # text, exactly as sent
    assert (reply.n_tr, reply.declared_row_count) == (2, 2)
    raw = mod.render_votable(["source_id"], [["1"]])
    assert reply.raw_sha256 != mod.parse_votable(raw).raw_sha256
    assert mod.parse_votable(raw).raw_sha256 == hashlib.sha256(raw).hexdigest()

    overflow = mod.parse_votable(mod.render_votable(["source_id"], [["1"]], trailing="OVERFLOW"))
    assert not overflow.ok() and overflow.query_status_trailing == "OVERFLOW"
    error = mod.parse_votable(mod.render_votable(["source_id"], [], status="ERROR"))
    assert not error.ok() and error.query_status_leading == "ERROR"
    silent = mod.parse_votable(mod.render_votable(["source_id"], [["1"]], status=None))
    assert not silent.ok() and silent.query_status_leading is None  # no explicit OK
    cut = mod.parse_votable(mod.render_votable(["source_id"], [["1"], ["2"]], truncate=True))
    assert not cut.votable_complete and not cut.ok()
    assert cut.query_status_leading == "OK"  # read before the stream broke
    assert not mod.parse_votable(b"<html>Service unavailable</html>").ok()
    assert not mod.parse_votable(b"not xml at all").votable_complete
    # A row with the wrong number of cells is counted but not decoded.
    ragged = mod.render_votable(["source_id", "a"], [["1", "x"]]).replace(
        b"<TR><TD>1</TD><TD>x</TD></TR>", b"<TR><TD>1</TD><TD>x</TD></TR><TR><TD>2</TD></TR>"
    )
    bad = mod.parse_votable(ragged)
    assert (bad.n_tr, bad.declared_row_count, len(bad.rows)) == (2, 2, 1)
    with pytest.raises(mod.ArchiveReplyError, match="document type"):
        mod.parse_votable(b'<!DOCTYPE x [<!ENTITY a "b">]>' + raw)
    binary = raw.replace(b"<TABLEDATA>", b"<BINARY>").replace(b"</TABLEDATA>", b"</BINARY>")
    with pytest.raises(mod.ArchiveReplyError, match="TABLEDATA is required"):
        mod.parse_votable(binary)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({}, None),
        ({"query_status_leading": None}, "missing_query_status"),
        ({"query_status_trailing": "OVERFLOW"}, "overflow"),
        ({"query_status_leading": "ERROR"}, "query_error"),
        ({"votable_complete": False}, "votable_incomplete"),
        ({"count_star": 3}, "row_count_mismatch"),
        ({"declared_row_count": 1}, "row_count_mismatch"),
        ({"maxrec": 2}, "maxrec_too_small"),
    ],
)
def test_transport_rule_matches_intake_reconcile(mod, change, code):
    doc = {
        "cone_id": "ll030",
        "count_star": 2,
        "declared_row_count": 2,
        "maxrec": 16384,
        "votable_complete": True,
        "query_status_leading": "OK",
        "query_status_trailing": None,
        "precut_rows": [
            {"source_id": "1", "science_values": []},
            {"source_id": "2", "science_values": []},
        ],
        **change,
    }
    mine = mod.transport_problems(doc)
    theirs = reconcile._transport_findings("x", VerifierConeQuery.model_validate(doc))
    assert sorted(mine) == sorted(f.code.removeprefix("x_") for f in theirs)
    assert mine == ([] if code is None else [code])


# ============================================================ rate-limit discipline
class FakeTime:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now


def _client(mod, opener, clock, **kwargs):
    return mod.RateLimitedClient(
        opener,
        allowed_prefixes=("https://archive.example/tap", "https://other.example/"),
        rng=np.random.default_rng(7),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        **kwargs,
    )


def _scripted(mod, script):
    calls = []

    def opener(url, data):
        calls.append(url)
        step = script[len(calls) - 1]
        if isinstance(step, Exception):
            raise step
        return step

    return opener, calls


URL = "https://archive.example/tap/sync"


def test_retries_are_bounded_jittered_and_honour_retry_after(mod):
    clock = FakeTime()
    opener, calls = _scripted(
        mod,
        [mod.HttpFailure(429, "slow down", 40.0), mod.HttpFailure(503, "busy"), b"ok"],
    )
    client = _client(mod, opener, clock)
    assert client.fetch(URL) == b"ok" and len(calls) == 3  # 1 attempt + 2 retries
    first, second = clock.sleeps
    assert first == 40.0  # never sooner than Retry-After (base backoff 5-7.5 s)
    assert 10.0 <= second <= 15.0  # base 5 s * 2**1, plus at most 50% jitter
    assert client.consecutive_failures == 0 and not client.open  # a success resets it
    # The jitter is seeded: the same generator gives the same waits.
    again = FakeTime()
    opener2, _ = _scripted(
        mod, [mod.HttpFailure(429, "slow down", 40.0), mod.HttpFailure(503, "busy"), b"ok"]
    )
    _client(mod, opener2, again).fetch(URL)
    assert again.sleeps == clock.sleeps
    with pytest.raises(ValueError):
        _client(mod, opener, clock, max_retries=3)
    with pytest.raises(TypeError):
        mod.RateLimitedClient(opener, allowed_prefixes=(), rng=None)


def test_circuit_breaker_opens_after_three_consecutive_failures_and_sends_nothing(mod):
    clock = FakeTime()
    opener, calls = _scripted(mod, [mod.HttpFailure(500, "down")] * 3 + [b"never"])
    client = _client(mod, opener, clock)
    with pytest.raises(mod.CircuitOpenError, match="3 consecutive failed attempts"):
        client.fetch(URL)
    assert len(calls) == 3 and client.open and len(clock.sleeps) == 2
    for url in (URL, "https://other.example/x"):  # every endpoint: the run is over
        with pytest.raises(mod.CircuitOpenError):
            client.fetch(url)
    assert len(calls) == 3  # nothing more was sent
    assert issubclass(mod.CircuitOpenError, mod.TransportError)


def test_a_refusal_is_not_retried_and_repeated_refusals_open_the_circuit(mod):
    clock = FakeTime()
    opener, calls = _scripted(mod, [mod.HttpFailure(403, "forbidden")] * 3)
    client = _client(mod, opener, clock)
    for expected in (mod.TransportError, mod.TransportError, mod.CircuitOpenError):
        with pytest.raises(expected):
            client.fetch(URL)
    assert len(calls) == 3 and clock.sleeps == [1.0, 1.0]  # spacing only: no retry of a 403
    assert client.open
    # A Retry-After beyond the cap stops the request instead of parking the run.
    opener2, calls2 = _scripted(mod, [mod.HttpFailure(429, "later", 5000.0), b"never"])
    with pytest.raises(mod.TransportError, match="Retry-After"):
        _client(mod, opener2, FakeTime()).fetch(URL)
    assert len(calls2) == 1


def test_one_request_in_flight_per_endpoint_spacing_and_allowlist(mod):
    clock = FakeTime()
    seen = []

    def opener(url, data):
        seen.append((url, clock.now))
        if len(seen) == 1:
            with pytest.raises(mod.RunnerError, match="already in flight"):
                client.fetch(URL)  # a second request to the same endpoint, mid-flight
        return b"ok"

    client = _client(mod, opener, clock, min_interval=2.0)
    client.fetch(URL)
    client.fetch(URL)
    client.fetch("https://other.example/cutout")
    assert [t for _, t in seen] == [0.0, 2.0, 2.0]  # per-endpoint spacing
    assert clock.sleeps == [2.0]
    with pytest.raises(mod.RunnerError, match="outside the mission's frozen endpoints"):
        client.fetch("https://evil.example/tap/sync")
    assert len(seen) == 3 and client.n_requests["archive.example"] == 2
    assert mod.parse_retry_after("120") == 120.0 and mod.parse_retry_after("soon") is None
    assert mod.parse_retry_after(None) is None


# ======================================================================== cache
def test_cache_is_manifested_bound_and_kept_out_of_the_data_lane(mod, frozen, tmp_path):
    binding = frozen.binding("contributor")
    cache = mod.Cache(tmp_path / "cache", binding)
    cache.put("x.fits", b"SIMPLE", {"kind": "cutout"})
    assert cache.get("x.fits") == b"SIMPLE" and cache.count("cutout") == 1
    manifest = json.loads((tmp_path / "cache" / "manifest.json").read_text("utf-8"))
    assert manifest["x.fits"]["sha256"] == hashlib.sha256(b"SIMPLE").hexdigest()
    (tmp_path / "cache" / "x.fits").write_bytes(b"tampered")
    assert mod.Cache(tmp_path / "cache", binding).get("x.fits") is None  # digest mismatch
    with pytest.raises(ProvenanceError, match="never"):
        mod.Cache(tmp_path / "cache", frozen.binding("verifier"))  # roles never share one
    assert mod.check_cache_root(tmp_path / "anywhere") == (tmp_path / "anywhere").resolve()
    assert mod.check_cache_root(ROOT / "data/cache/wise_low_latitude")
    for inside in ("artifacts/x", "ledger", "data/cache", "data/catalogs/x", "runs/x"):
        with pytest.raises(mod.RunnerError, match="never enter"):
            mod.check_cache_root(ROOT / inside)
    assert mod.CACHE_DIR != mod.VERIFIER_CACHE_DIR
    ignored = _git_root("check-ignore", "data/cache/wise_low_latitude/manifest.json")
    assert ignored.strip() == "data/cache/wise_low_latitude/manifest.json"


# ==================================================================== live modes
def _no_network(*_args, **_kwargs):
    raise AssertionError("a live opener was built")


def test_fetch_and_verify_refuse_a_dirty_tree_before_any_request(
    mod, monkeypatch, capsys, tmp_path
):
    monkeypatch.setattr(mod, "git_state", lambda root: ("dirty", CLEAN_SHA))
    monkeypatch.setattr(mod, "urllib_opener", _no_network)
    out_dir = tmp_path / "out"
    fetch = ["--fetch", "--by", "octocat", "--attempt-id", "m2-a1", "--out-dir", str(out_dir)]
    assert mod.main(fetch) == mod.EXIT_REFUSED
    verify = ["--verify-requery", "--attempt-id", "m2-v1", "--out-dir", str(out_dir)]
    assert mod.main(verify) == mod.EXIT_REFUSED
    out = capsys.readouterr().out
    assert out.count("REFUSED: RunnerError: git_sha is 'dirty'") == 2
    assert not out_dir.exists()
    # Identity is required before anything else, clean tree or not.
    monkeypatch.setattr(mod, "git_state", lambda root: (CLEAN_SHA, CLEAN_SHA))
    assert mod.main(["--fetch", "--attempt-id", "m2-a1"]) == mod.EXIT_REFUSED
    assert mod.main(["--fetch", "--by", "octocat", "--attempt-id", "Not Valid"]) == mod.EXIT_REFUSED
    assert mod.main(["--fetch", "--by", "not a login", "--attempt-id", "m2-a1"]) == mod.EXIT_REFUSED
    bad_record = ["--fetch", "--by", "octocat", "--attempt-id", "m2-a1", "--record-id", "Bad Id"]
    assert mod.main(bad_record) == mod.EXIT_REFUSED
    assert mod.main(["--verify-requery"]) == mod.EXIT_REFUSED
    assert not out_dir.exists()


def _live(mod, frozen, monkeypatch, sha=CLEAN_SHA, **synthetic_kwargs):
    """Point the live modes at the synthetic archive through the real rate-limited client."""
    synthetic = mod.SyntheticArchive(frozen, **synthetic_kwargs)
    monkeypatch.setattr(mod, "git_state", lambda root: (sha, CLEAN_SHA))
    monkeypatch.setattr(mod, "urllib_opener", lambda *a, **k: synthetic.fetch)
    monkeypatch.setattr(mod, "DEFAULT_MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    return synthetic


def test_fetch_writes_a_submittable_envelope_and_resumes_from_the_cache(
    mod, frozen, monkeypatch, tmp_path, capsys
):
    synthetic = _live(mod, frozen, monkeypatch)
    cache, out = tmp_path / "cache", tmp_path / "out"
    argv = ["--fetch", "--by", "octocat", "--attempt-id", "m2-a1", "--cache-dir", str(cache)]
    argv += ["--min-interval", "0", "--harness", "pytest", "--model", "none"]
    assert mod.main([*argv, "--out-dir", str(out)]) == mod.EXIT_OK
    text = capsys.readouterr().out
    assert "evidence_status=archive_audited(0/6) closes_job=False" in text
    envelope = out / "envelope"
    assert validate_artifact_dir(envelope).ok
    assert (out / "PR_HANDOFF.md").read_text("utf-8").count("\n## ") == 5
    written = [p for p in out.rglob("*") if p.is_file()]
    assert {p.suffix for p in written} == {".json", ".md"}  # no image left the cache
    ledger = json.loads((envelope / "ledger" / f"{JOB}-m2-a1.json").read_bytes())
    assert ledger["operator"] == "octocat" and ledger["code_git_sha"] == CLEAN_SHA
    assert ledger["harness_telemetry"] == {
        "harness": "pytest",
        "model": "none",
        "model_family": None,
    }
    manifest = json.loads((cache / "manifest.json").read_text("utf-8"))
    assert manifest["_binding"]["role"] == "contributor"
    kinds = [e["kind"] for k, e in manifest.items() if k != "_binding"]
    assert kinds.count("cutout") == 144 and kinds.count("cone_data") == 6
    assert len(list(cache.glob("*.fits"))) == 144
    for name, entry in manifest.items():
        if name != "_binding":
            assert hashlib.sha256((cache / name).read_bytes()).hexdigest() == entry["sha256"]
    # The same attempt directory is never overwritten.
    assert mod.main([*argv, "--out-dir", str(out)]) == mod.EXIT_REFUSED
    # A second run sends nothing: every reply is served from the cache, byte for byte.
    sent = sum(synthetic.n_requests.values())
    again = tmp_path / "again"
    assert mod.main([*argv, "--out-dir", str(again)]) == mod.EXIT_OK
    assert sum(synthetic.n_requests.values()) == sent
    first = (envelope / "artifacts" / JOB / "m2-a1" / "archival_submission.json").read_bytes()
    second = (
        again / "envelope" / "artifacts" / JOB / "m2-a1" / "archival_submission.json"
    ).read_bytes()
    assert first == second
    # The contributor's cache is never reused by the verifier.
    verify = ["--verify-requery", "--attempt-id", "m2-v1", "--cache-dir", str(cache)]
    assert (
        mod.main([*verify, "--out-dir", str(tmp_path / "v"), "--min-interval", "0"])
        == mod.EXIT_REFUSED
    )


def test_allow_dirty_is_a_transport_test_that_writes_no_envelope(
    mod, frozen, monkeypatch, tmp_path, capsys
):
    _live(mod, frozen, monkeypatch, sha="dirty")
    out = tmp_path / "out"
    argv = ["--fetch", "--by", "octocat", "--attempt-id", "m2-a1", "--allow-dirty"]
    argv += ["--cache-dir", str(tmp_path / "cache"), "--out-dir", str(out), "--min-interval", "0"]
    assert mod.main(argv) == mod.EXIT_REFUSED
    assert "No envelope is written from a dirty tree" in capsys.readouterr().out
    assert not out.exists()


def test_a_throttled_archive_stops_the_run_cleanly_and_records_nothing(
    mod, frozen, monkeypatch, tmp_path, capsys
):
    synthetic = _live(mod, frozen, monkeypatch)
    answered = []

    def throttled(url, data):
        if len(answered) >= 5:  # the archive starts refusing mid-run
            raise mod.HttpFailure(429, "rate limited", 1.0)
        answered.append(url)
        return synthetic.fetch(url, data)

    monkeypatch.setattr(mod, "urllib_opener", lambda *a, **k: throttled)
    out, cache = tmp_path / "out", tmp_path / "cache"
    argv = ["--fetch", "--by", "octocat", "--attempt-id", "m2-a1", "--cache-dir", str(cache)]
    argv += ["--out-dir", str(out), "--min-interval", "0"]
    assert mod.main(argv) == mod.EXIT_STOPPED
    text = capsys.readouterr().out
    assert "STOPPED by transport" in text and "circuit breaker open" in text
    assert not out.exists()  # nothing recorded
    manifest = json.loads((cache / "manifest.json").read_text("utf-8"))
    assert len(manifest) - 1 == 5  # what arrived is kept for the resume
    # The verifier side reports audit_pending and writes nothing either.
    answered.clear()
    verify = ["--verify-requery", "--attempt-id", "m2-v1", "--cache-dir", str(tmp_path / "vc")]
    assert (
        mod.main([*verify, "--out-dir", str(tmp_path / "v"), "--min-interval", "0"])
        == mod.EXIT_STOPPED
    )
    assert "audit_pending" in capsys.readouterr().out and not (tmp_path / "v").exists()


def test_verify_requery_writes_an_admissible_requery(mod, frozen, rehearsal, monkeypatch, tmp_path):
    _live(mod, frozen, monkeypatch)
    out = tmp_path / "verifier"
    argv = ["--verify-requery", "--attempt-id", "m2-v1", "--cache-dir", str(tmp_path / "vcache")]
    assert mod.main([*argv, "--out-dir", str(out), "--min-interval", "0"]) == mod.EXIT_OK
    path = out / "admission" / "artifacts" / JOB / "m2-v1" / "verifier_requery.json"
    requery = VerifierRequery.model_validate_json(path.read_bytes())
    report = reconcile.reconcile_archival_submission(
        ArchivalSubmission.model_validate_json(rehearsal["raw"]),
        requery,
        assigned_cones=frozen.mission.assigned_cones,
        rules=frozen.spec.recovery_control_rules,
        criteria=frozen.spec.qualified_null_criteria,
        spec=frozen.spec,
    )
    assert report.classification == "qualified" and report.n_rows_verifier == 204
    replay = json.loads((out / "verifier_replay.json").read_bytes())
    assert replay["parity"] is None and replay["ended_by"] is None
    assert mod.replay_parity(rehearsal["doc"], replay["replay"]) == []
    manifest = json.loads((tmp_path / "vcache" / "manifest.json").read_text("utf-8"))
    assert manifest["_binding"]["role"] == "verifier"
    assert {p.suffix for p in out.rglob("*") if p.is_file()} == {".json"}


# ================================================================ queue wiring
def test_queue_and_skill_point_to_the_runner():
    job = next(j for j in JOB_DEFINITIONS if j.job_id == runners.CROWDING_JOB_ID)
    assert job.archival_script == SCRIPT and (ROOT / SCRIPT).is_file()
    skill = (ROOT / "skills/contribute/SKILL.md").read_text("utf-8")
    assert f"uv run python {SCRIPT} --dry-run" in skill
    assert f"uv run python {SCRIPT} --fetch --by" in skill
    assert f"uv run python {SCRIPT} --verify-requery" in skill
    # The registry itself is untouched: the script is wired in code, never in the spec.
    spec = (ROOT / "data/missions" / JOB / "spec.json").read_bytes()
    assert hashlib.sha256(spec).hexdigest() == SPEC_SHA256 and b"run_wise_low_latitude" not in spec
