"""v0.3.0c (P1-A): the append-only ledger, the atomic board / queue rebuild, the contributor
CLI loop, the typed ``/api/queue`` and ``/api/board`` surface, the Mission 2 image-centroid
record checks and the stage-6 proof of consumption.

100% offline. Every envelope, star, cutout digest and witness is synthetic
(``synthetic_proxy``); the executed grid is the two-cell ``fast_grid_spec_doc``.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from conftest import ROOT
from fermi_desk.api import create_app, prewarm_app_caches
from fermi_desk.cli import app
from fermi_desk.errors import LedgerIntegrityError, ReceiptError, SubmissionError
from fermi_desk.intake import ledger as board_ledger
from fermi_desk.intake import mission_math
from fermi_desk.intake import submit as assembly
from fermi_desk.intake.artifact_validator import EnvelopeEntry, validate_envelope
from fermi_desk.intake.ledger import (
    BOARD_SCHEMA,
    claim_request,
    cli_steps,
    closing_refusal,
    job_contract,
    load_ledger,
    load_snapshot,
    queue_meta,
    read_board,
    rebuild,
)
from fermi_desk.intake.missions import load_mission, parse_mission
from fermi_desk.intake.receipt import build_receipt, confirm_consumption
from fermi_desk.intake.reconcile import (
    join_multiplicity,
    precut_multiset_sha256,
    render_adql,
    science_multiset_sha256,
)
from fermi_desk.intake.schemas import Phase0MissionSpec
from fermi_desk.intake.witness import build_witnessed_assignment
from fermi_desk.queue.store import JobStore
from fermi_desk.registry import load_factor_graph
from v03_git_helpers import Scenario, commit_files, git
from v03_helpers import (
    CODE_SHA,
    CREATED_AT_FOR_ROUND_42,
    CROWDING_JOB,
    HEAD_SHA,
    PRIOR_GRID_JOB,
    PULSE_42,
    Bundle,
    dumps,
    fast_grid_spec_doc,
    full_requery,
    registered_tree,
    sha256_hex,
    verifier_admission,
    write_mission,
)

OPERATOR = "synthetic-operator"


def _write(root: Path, files: dict[str, bytes]) -> Path:
    for rel, raw in files.items():
        target = root.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return root


def _memory(files: dict[str, bytes]):
    directories = set()
    for path in files:
        parts = path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    entries = [EnvelopeEntry(d, "dir") for d in sorted(directories)]
    entries += [EnvelopeEntry(p, "file", len(raw)) for p, raw in sorted(files.items())]
    return validate_envelope(entries, files.__getitem__)


def _codes(verdict) -> set[str]:
    assert not verdict.ok
    return {error.code for error in verdict.errors}


# ================================================================== ledger loading
def test_an_empty_or_absent_ledger_is_valid_and_gitkeep_is_ignored(tmp_path):
    assert load_ledger(tmp_path) == []
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / ".gitkeep").write_bytes(b"")
    assert load_ledger(tmp_path) == []
    snapshot = load_snapshot(tmp_path)
    assert snapshot.entries == () and snapshot.missions == {} and snapshot.states == {}
    assert (ROOT / "ledger" / ".gitkeep").read_bytes() == b""
    assert sorted(p.name for p in (ROOT / "ledger").iterdir()) == [".gitkeep"]
    assert load_ledger(ROOT) == []


def test_a_tier0_contributor_replayed_null_closes_its_job(tmp_path):
    subject = Bundle("0_compute").build()
    _write(tmp_path, registered_tree(subject))
    snapshot = load_snapshot(tmp_path)
    (entry,) = snapshot.entries
    assert entry.active and entry.effective_supersession == "active"
    assert entry.path == "ledger/rec-0001.json"
    assert entry.sha256 == sha256_hex(subject.files["ledger/rec-0001.json"])
    state = snapshot.states[subject.job_id]
    assert state.closing is entry and state.refusals == {}
    assert state.evidence_status == "offline_replayed"
    assert closing_refusal(entry, snapshot.missions[subject.job_id]) is None


def test_a_confirmation_of_the_closing_attempt_advances_the_job_evidence(tmp_path):
    subject = Bundle("0_compute").build()
    _write(tmp_path, registered_tree(subject))
    assert load_snapshot(tmp_path).states[subject.job_id].evidence_status == "offline_replayed"
    _write(tmp_path, verifier_admission(subject))  # an independent_confirmation, non-closing
    state = load_snapshot(tmp_path).states[subject.job_id]
    # The contributor's record still closes the job; the confirmation is the newest check.
    assert state.closing.record.record_id == "rec-0001" and state.refusals == {}
    assert state.evidence_status == "independent_confirmation"
    assert [e.record.author_role for e in state.records] == ["contributor", "verifier"]


def test_a_tier1_job_is_closed_only_by_a_verifier_100_percent_audit(tmp_path):
    subject = Bundle("1_archival").build()
    _write(tmp_path, registered_tree(subject))
    state = load_snapshot(tmp_path).states[subject.job_id]
    assert state.closing is None and state.evidence_status == "archive_audited(0/4)"
    audit = verifier_admission(
        subject,
        kind="archive_audit",
        evidence_status="archive_audited(4/4)",
        requery=full_requery(subject),
        closes_job=True,
    )
    _write(tmp_path, audit)
    snapshot = load_snapshot(tmp_path)
    state = snapshot.states[subject.job_id]
    assert state.closing.record.record_id == "ver-0001" and state.refusals == {}
    assert state.evidence_status == "archive_audited(4/4)"
    assert [e.record.record_id for e in snapshot.entries] == [
        "rec-0001",
        "ver-0001",
    ]  # oldest first
    # The contributor's record stays active and stays a non-closing 0/4.
    assert snapshot.entries[0].active and not snapshot.entries[0].record.closes_job


CLOSING_CLAIMS_THAT_CLOSE_NOTHING = {
    # (tier, changes to an otherwise closing record on main, fragment of the refusal)
    "tier1_contributor_self_audit": (
        "1_archival",
        {"evidence_status": "archive_audited(4/4)", "closes_job": True},
        "verifier's archive_audited(K/K)",
    ),
    "tier1_verifier_partial_audit": (
        "1_archival",
        {
            "evidence_status": "archive_audited(3/4)",
            "closes_job": True,
            "author_role": "verifier",
            "subject_record_id": "rec-0000",
        },
        "not a 100% audit",
    ),
    "tier1_verifier_wrong_k": (
        "1_archival",
        {
            "evidence_status": "archive_audited(8/8)",
            "closes_job": True,
            "author_role": "verifier",
            "subject_record_id": "rec-0000",
        },
        "not a 100% audit of the 4 drawn cone",
    ),
    "tier1_verifier_confirmation": (
        "1_archival",
        {
            "evidence_status": "independent_confirmation",
            "closes_job": True,
            "author_role": "verifier",
            "subject_record_id": "rec-0000",
        },
        "verifier's archive_audited(K/K)",
    ),
    "tier0_verifier_record": (
        "0_compute",
        {"author_role": "verifier", "subject_record_id": "rec-0000"},
        "contributor's offline_replayed",
    ),
    "tier0_other_evidence": (
        "0_compute",
        {"evidence_status": "independent_confirmation"},
        "contributor's offline_replayed",
    ),
    "tier0_stale_spec": ("0_compute", {"spec_sha256": "ab" * 32}, "another spec or assignment"),
}


@pytest.mark.parametrize("name", sorted(CLOSING_CLAIMS_THAT_CLOSE_NOTHING))
def test_a_closing_claim_outside_its_authority_stays_on_the_board_and_closes_nothing(
    tmp_path, name
):
    """These records could only reach main by bypassing admission; the board still holds."""
    tier, changes, fragment = CLOSING_CLAIMS_THAT_CLOSE_NOTHING[name]
    bundle = Bundle(tier)
    bundle.ledger_edit = lambda ledger: ledger.update(changes)
    bundle.build()
    tree = registered_tree(bundle)
    if "subject_record_id" in changes:  # a referenced record must exist: add a plain one
        other = Bundle(tier, attempt_id="0")
        other.record_id = "rec-0000"
        other.closes_job = False
        other.build()
        tree.update({k: v for k, v in other.files.items() if k not in tree})
    _write(tmp_path, tree)
    snapshot = load_snapshot(tmp_path)
    state = snapshot.states[bundle.job_id]
    assert state.closing is None
    assert fragment in state.refusals["rec-0001"]


def test_a_correction_supersedes_without_touching_the_original_file(tmp_path):
    subject = Bundle("0_compute").build()
    _write(tmp_path, registered_tree(subject))
    original = (tmp_path / "ledger" / "rec-0001.json").read_bytes()
    assert load_snapshot(tmp_path).states[subject.job_id].closing is not None
    _write(
        tmp_path,
        verifier_admission(
            subject,
            record_id="ver-fix-1",
            kind="correction",
            evidence_status="offline_replayed",
            supersedes_record_id="rec-0001",
            supersedes_as="corrected_by",
            scientific_outcome="inconclusive",
            qualified_null_controls_passed=False,
        ),
    )
    snapshot = load_snapshot(tmp_path)
    by_id = {entry.record.record_id: entry for entry in snapshot.entries}
    assert by_id["rec-0001"].effective_supersession == "corrected_by:ver-fix-1"
    assert by_id["rec-0001"].record.supersession == "active"  # the stored field is unchanged
    assert (tmp_path / "ledger" / "rec-0001.json").read_bytes() == original
    state = snapshot.states[subject.job_id]
    assert state.closing is None  # the job is open again
    assert "corrected_by:ver-fix-1" in state.refusals["rec-0001"]
    assert state.evidence_status == "offline_replayed"  # of the newest active record


def _ledger_tree(tmp_path: Path) -> tuple[Path, Bundle]:
    subject = Bundle("0_compute").build()
    _write(tmp_path, registered_tree(subject))
    return tmp_path, subject


def _edit_record(root: Path, record_id: str, **changes) -> None:
    path = root / "ledger" / f"{record_id}.json"
    doc = json.loads(path.read_bytes())
    doc.update(changes)
    path.write_bytes(dumps(doc))


def test_ledger_integrity_violations_are_refused(tmp_path):
    root, _subject = _ledger_tree(tmp_path)
    ledger = root / "ledger"
    good = (ledger / "rec-0001.json").read_bytes()

    def refused(match: str) -> None:
        with pytest.raises(LedgerIntegrityError, match=match):
            load_snapshot(root)

    (ledger / "notes.txt").write_text("x", encoding="utf-8")
    refused("only regular <record_id>.json files")
    (ledger / "notes.txt").unlink()
    (ledger / "sub").mkdir()
    refused("only regular <record_id>.json files")
    (ledger / "sub").rmdir()
    (ledger / "rec-0002.json").write_bytes(good)  # the record names itself rec-0001
    refused("is not its name")
    (ledger / "rec-0002.json").write_bytes(b'{"a": 1, "a": 2}')
    refused("JsonGuardError")
    (ledger / "rec-0002.json").unlink()
    # References must resolve inside the ledger, to a record of the same job.
    _edit_record(
        root, "rec-0001", author_role="verifier", subject_record_id="rec-9999", closes_job=False
    )
    refused("not in the ledger")
    (ledger / "rec-0001.json").write_bytes(good)
    _edit_record(root, "rec-0001", supersession="superseded_by:rec-9999", closes_job=False)
    refused("not in the ledger")
    (ledger / "rec-0001.json").write_bytes(good)
    # Only a verifier supersedes: a contributor record that claims to is not admissible.
    twin = Bundle("0_compute", attempt_id="2")
    twin.record_id = "rec-0002"
    twin.closes_job = False
    twin.ledger_edit = lambda doc: doc.update(
        supersedes_record_id="rec-0001", supersedes_as="superseded_by"
    )
    twin.build()
    _write(root, {k: v for k, v in twin.files.items()})
    refused("only a verifier record supersedes")
    _edit_record(root, "rec-0002", author_role="verifier")
    snapshot = load_snapshot(root)  # as a verifier's record it is a valid supersession
    assert {e.record.record_id: e.effective_supersession for e in snapshot.entries} == {
        "rec-0001": "superseded_by:rec-0002",
        "rec-0002": "active",
    }
    # A second superseder of the same target is refused; so is a supersession cycle.
    third = Bundle("0_compute", attempt_id="3")
    third.record_id = "rec-0003"
    third.closes_job = False
    third.ledger_edit = lambda doc: doc.update(
        author_role="verifier", supersedes_record_id="rec-0001", supersedes_as="corrected_by"
    )
    third.build()
    _write(root, {k: v for k, v in third.files.items()})
    refused("already superseded by")
    _edit_record(root, "rec-0003", supersedes_record_id="rec-0002")
    _edit_record(
        root,
        "rec-0001",
        author_role="verifier",
        closes_job=False,
        supersedes_record_id="rec-0003",
        supersedes_as="corrected_by",
    )
    refused("supersession cycle")


def test_a_record_must_be_backed_by_its_artifacts_and_by_a_registered_mission(tmp_path):
    root, subject = _ledger_tree(tmp_path)
    receipt = root / subject.root / "compute_receipt.json"
    original = receipt.read_bytes()
    receipt.write_bytes(original + b" ")
    with pytest.raises(LedgerIntegrityError, match=r"is not the .* bytes"):
        load_snapshot(root)
    assert len(load_ledger(root, check_artifacts=False)) == 1  # the explicit opt-out
    receipt.unlink()
    with pytest.raises(LedgerIntegrityError, match="which is not in the tree"):
        load_snapshot(root)
    receipt.write_bytes(original)
    assert load_snapshot(root).states[subject.job_id].closing is not None
    shutil.rmtree(root / "data" / "missions" / subject.job_id)
    with pytest.raises(LedgerIntegrityError, match="has no mission under data/missions"):
        load_snapshot(root)


def test_a_reference_to_a_record_of_another_job_is_refused(tmp_path):
    root, _subject = _ledger_tree(tmp_path)
    other = Bundle("0_compute")
    other.spec["job_id"] = "another_compute_mission"
    other.record_id = "rec-other"
    other.closes_job = False
    other.ledger_edit = lambda doc: doc.update(author_role="verifier", subject_record_id="rec-0001")
    other.build()
    _write(root, registered_tree(other))
    with pytest.raises(LedgerIntegrityError, match="a record of another job"):
        load_snapshot(root)


def test_the_ledger_keep_file_on_main_does_not_disturb_the_git_gate():
    """`ledger/.gitkeep` is committed in v0.3.0c; a submission beside it is still admitted."""
    for tier in ("0_compute", "1_archival"):
        scenario = Scenario(tier=tier, base_extra={"ledger/.gitkeep": b""})
        result = scenario.verify()
        assert result.accepted, result.errors
        assert "ledger/.gitkeep" not in {blob.path for blob in result.admitted}
    # A pull request cannot add, change or remove the keep file itself.
    for extra, remove, code in (
        ({"ledger/.gitkeep": b"x"}, (), "record_id_collision"),
        ({}, ("ledger/.gitkeep",), "deletion"),
    ):
        scenario = Scenario(
            tier="0_compute",
            base_extra={"ledger/.gitkeep": b""},
            head_extra=extra,
            head_remove=remove,
        )
        result = scenario.verify()
        assert not result.accepted and code in {error.code for error in result.errors}


# ============================================================= typed job contract
def test_cli_steps_are_structured_never_shell_strings(tmp_path):
    write_mission(tmp_path, fast_grid_spec_doc())
    mission = load_mission(tmp_path, PRIOR_GRID_JOB)
    steps = cli_steps(PRIOR_GRID_JOB, "0_compute", mission)
    assert [s["step"] for s in steps] == ["show", "claim", "run", "replay", "submit", "validate"]
    for step in steps:
        assert set(step) == {"step", "executable", "verb", "args", "inputs"}
        assert step["executable"] == "fermi-desk"
        assert isinstance(step["verb"], list) and all(" " not in word for word in step["verb"])
        assert isinstance(step["args"], dict) and isinstance(step["inputs"], list)
        for value in (*step["verb"], *step["args"].values(), *step["inputs"]):
            assert "uv run" not in str(value) and ";" not in str(value) and "&&" not in str(value)
    by = {s["step"]: s for s in steps}
    assert by["run"] == {
        "step": "run",
        "executable": "fermi-desk",
        "verb": ["queue", "run"],
        "args": {"job_id": PRIOR_GRID_JOB, "seed": 42},  # the frozen seed of the spec
        "inputs": [],
    }
    assert by["claim"]["inputs"] == ["by"] and by["submit"]["verb"] == ["submit"]
    assert by["validate"] == {
        "step": "validate",
        "executable": "fermi-desk",
        "verb": ["validate"],
        "args": {},
        "inputs": ["artifact_only"],
    }
    # A built-in job has no Data-Lane spec: no submit step, and no lane.
    builtin = cli_steps("lookback_window_t_sweep", "0_compute", None)
    assert [s["step"] for s in builtin] == ["show", "claim", "run", "replay"]
    assert [
        s["step"] for s in cli_steps("wise_independent_control_fields", "1_archival", None)
    ] == [
        "show",
        "claim",
    ]
    contract = job_contract("lookback_window_t_sweep", "0_compute", None, None, "abc")
    assert contract["lane"] is None and contract["spec_sha256"] is None
    assert contract["mission_registered"] is False and contract["issue_url"] is None
    assert contract["as_of_commit"] == "abc" and contract["cli_invocation"] == builtin[0]
    mine = job_contract(PRIOR_GRID_JOB, "0_compute", mission, None, "abc")
    assert mine["lane"] == "data" and mine["spec_sha256"] == mission.spec_sha256
    assert mine["assignment_sha256"] is None and mine["assignment_status"] == "not_applicable"
    assert mine["evidence_status"] is None and mine["closed_by_record_id"] is None
    # No issue number is invented: only the title convention and a search for it.
    assert mine["issue_url"] is None and mine["issue_title"] == f"mission: {PRIOR_GRID_JOB}"
    assert mine["issue_search_url"].startswith("https://github.com/fermidesk/fermi-desk/issues?q=")


def test_a_tier1_claim_request_names_the_digests_and_grants_nothing():
    subject = Bundle("1_archival").build()
    mission = parse_mission(
        subject.job_id,
        subject.files[f"{subject.root}/mission_spec.json"],
        subject.files[f"{subject.root}/witnessed_assignment.json"],
    )
    request = claim_request(mission, "some-operator")
    assert request["exclusive"] is False
    assert request["spec_sha256"] == mission.spec_sha256
    assert request["assignment_sha256"] == mission.assignment_sha256
    assert request["assigned_cones"] == list(mission.assigned_cones)
    body = request["comment_body"]
    for needle in (subject.job_id, mission.spec_sha256, mission.assignment_sha256, "draw-1"):
        assert needle in body
    assert "a request, not a lease" in body and "@" not in body
    steps = cli_steps(subject.job_id, "1_archival", mission)
    assert [s["step"] for s in steps] == ["show", "claim", "submit", "validate"]
    assert steps[2]["inputs"] == ["by", "archival_submission"]


# ====================================================== rebuild: board + queue.sqlite
@pytest.fixture(scope="module")
def desk(tmp_path_factory) -> Path:
    """A committed project tree: the fast Mission 1 spec plus a witnessed synthetic Tier-1."""
    root = tmp_path_factory.mktemp("desk")
    shutil.copytree(ROOT / "data", root / "data", ignore=shutil.ignore_patterns("cache", "fits"))
    shutil.copy(ROOT / "CITATION.cff", root / "CITATION.cff")
    write_mission(root, fast_grid_spec_doc())
    tier1 = Bundle("1_archival").build()
    _write(
        root,
        {k: v for k, v in registered_tree(tier1).items() if k.startswith("data/missions/")},
    )
    (root / "ledger").mkdir()
    (root / "ledger" / ".gitkeep").write_bytes(b"")
    (root / ".gitignore").write_text("runs/\n", encoding="utf-8")
    git(root, "init", "--quiet", ".")
    commit_files(root, {}, "synthetic desk")
    return root


@pytest.fixture(scope="module")
def submitted(desk) -> assembly.Submission:
    """claim -> run -> replay -> submit on the fast grid; the envelope is committed on main."""
    graph = load_factor_graph(desk)
    store = JobStore(desk / "runs" / "queue.sqlite")
    store.seed(graph)
    store.claim(PRIOR_GRID_JOB, "tester")
    run = store.run(graph, PRIOR_GRID_JOB, 42, desk / "runs" / "queue")
    replay = store.replay(graph, PRIOR_GRID_JOB, desk / "runs" / "queue")
    store.close()
    bundle = assembly.assemble_compute_submission(
        load_mission(desk, PRIOR_GRID_JOB),
        json.loads(Path(run["output_path"]).read_text("utf-8")),
        json.loads(Path(replay["output_path"]).read_text("utf-8")),
        operator=OPERATOR,
        created_at_utc="2026-11-28T12:00:00Z",
    )
    before = _rebuild(desk)
    # v0.4.0: the desk copies the real data tree, where both the Gaia DR4 audit and the BL-692
    # fixed-power recovery audit are completed by pinned artifacts; no mission is ledger-closed yet.
    assert before.board["counts"]["missions_closed_by_ledger"] == 0
    assert before.board["counts"]["missions_completed"] == 2
    commit_files(desk, dict(bundle.files), "intake: import the contributor record")
    return bundle


def _rebuild(root: Path, **kwargs):
    return rebuild(load_factor_graph(root), **kwargs)


def test_rebuild_writes_a_matching_board_and_queue_from_one_snapshot(desk, submitted):
    head = git(desk, "rev-parse", "HEAD")
    result = _rebuild(desk)
    board_path, queue_path = desk / "runs" / "board.json", desk / "runs" / "queue.sqlite"
    assert (result.board_path, result.queue_path) == (board_path, queue_path)
    board = read_board(board_path)
    assert board == result.board and board["schema"] == BOARD_SCHEMA
    assert board_path.read_bytes().endswith(b"\n")
    assert sha256_hex(board_path.read_bytes()) == result.board_sha256
    # Strictly git-backed: a clean committed tree gives the commit id itself.
    assert board["as_of_commit"] == board["as_of_head"] == head == result.as_of_commit
    assert board["generated_at_utc"] == result.generated_at_utc
    assert len(board["generated_at_utc"]) == 20 and board["generated_at_utc"].endswith("Z")
    meta = queue_meta(queue_path)
    assert meta == {
        "schema": BOARD_SCHEMA,
        "as_of_commit": head,
        "as_of_head": head,
        "generated_at_utc": board["generated_at_utc"],
        "board_sha256": result.board_sha256,
    }
    # The ledger closed Mission 1: both files say so, with the receipt's own digest.
    assert result.completed_by_ledger == (PRIOR_GRID_JOB,)
    job = next(j for j in board["jobs"] if j["job_id"] == PRIOR_GRID_JOB)
    assert (
        job["status"] == "completed" and job["output_sha256"] == submitted.payload["output_sha256"]
    )
    assert job["code_git_sha"] == submitted.ledger["code_git_sha"]
    assert job["closed_by_record_id"] == submitted.record_id
    assert job["evidence_status"] == "offline_replayed" and job["lane"] == "data"
    store = JobStore(queue_path, read_only=True)
    row = store.get(PRIOR_GRID_JOB)
    assert len(store.list()) == 10  # v0.4.0b-prep: + bl692_fixed_power_recovery_audit
    store.close()
    assert row["status"] == "completed" and row["rng_seed"] == 42
    assert row["output_sha256"] == submitted.payload["output_sha256"]
    assert row["output_path"] == f"{submitted.attempt_root}/compute_receipt.json"
    assert row["completed_at"] == "2026-11-28T12:00:00Z"
    assert row["claimed_by"] is None  # local claims are not part of main
    mission = next(m for m in board["missions"] if m["job_id"] == PRIOR_GRID_JOB)
    assert mission["status"] == "completed" and mission["n_records"] == 1
    (record,) = board["ledger"]
    assert record["closes_job_effective"] is True and record["closing_refusal"] is None
    assert record["operator"] == OPERATOR and record["author_role"] == "contributor"
    # v0.3.0d: what the Contributions view shows, derived and never self-declared.
    assert (record["tier"], record["credit_roles"]) == ("0_compute", ["Investigation"])
    assert record["output_sha256"] == submitted.payload["output_sha256"]
    assert record["referenced_by"] == []
    assert board["counts"] == {
        # The fast Mission 1, the real Mission 2 spec, the synthetic Tier-1, the Gaia DR4
        # audit (v0.3.0e-prep), and the BL-692 recovery audit (v0.4.0b-prep: 5 missions, 10 jobs).
        # v0.4.0: Gaia DR4 & BL-692 recovery are completed by pinned artifacts, Mission 1 by ledger.
        "missions": 5,
        "missions_completed": 3,
        "missions_closed_by_ledger": 1,
        "missions_completed_by_artifact": 2,
        "jobs": 10,
        "jobs_completed": 5,  # the four artifact-completed Tier-1 jobs and Mission 1
        "ledger_records": 1,
        "ledger_records_active": 1,
    }
    gaia = next(m for m in board["missions"] if m["job_id"] == "gaia_dr4_bl692_astrometric_audit")
    assert gaia["status"] == "completed" and gaia["completed_by"] == "pinned_artifact"
    assert gaia["closed_by_record_id"] is None and gaia["evidence_status"] is None
    assert gaia["artifact_evidence"]["decision"]["outcome"] == "qualified_null"
    assert mission["completed_by"] == "ledger_record" and mission["artifact_evidence"] is None
    # A mission with no queue job (the synthetic Tier-1) is on the board, witnessed and open.
    tier1 = next(m for m in board["missions"] if m["job_id"] == "synthetic_cone_mission")
    assert tier1["status"] == "open" and tier1["assignment_status"] == "witnessed"
    assert len(tier1["assigned_cones"]) == 4 and tier1["drand_round"] == 42
    assert tier1["n_assigned_cones"] == 4 and tier1["assignment_id"] is not None
    assert "synthetic_cone_mission" not in {j["job_id"] for j in board["jobs"]}
    # No temporary file is left beside either destination.
    assert sorted(p.name for p in (desk / "runs").iterdir() if p.is_file()) == [
        "board.json",
        "queue.sqlite",
    ]


def test_rebuild_is_all_or_nothing_and_replaces_read_only_files(desk, submitted, tmp_path):
    _rebuild(desk)
    board_path, queue_path = desk / "runs" / "board.json", desk / "runs" / "queue.sqlite"
    board_before, queue_before = board_path.read_bytes(), queue_path.read_bytes()
    # A corrupt ledger is found before anything is written: both files are untouched.
    stray = desk / "ledger" / "stray.json"
    stray.write_bytes(b"{}")
    try:
        with pytest.raises(LedgerIntegrityError):
            _rebuild(desk)
    finally:
        stray.unlink()
    assert board_path.read_bytes() == board_before and queue_path.read_bytes() == queue_before
    assert sorted(p.name for p in (desk / "runs").iterdir() if p.is_file()) == [
        "board.json",
        "queue.sqlite",
    ]
    # The image leaves both files 0444; a later rebuild still replaces them.
    for path in (board_path, queue_path):
        os.chmod(path, stat.S_IREAD)
    again = _rebuild(desk, generated_at_utc="2027-01-01T00:00:00Z")
    assert read_board(board_path)["generated_at_utc"] == "2027-01-01T00:00:00Z"
    assert queue_meta(queue_path)["generated_at_utc"] == "2027-01-01T00:00:00Z"
    assert again.board["as_of_commit"] == git(desk, "rev-parse", "HEAD")
    # Explicit destinations are honoured, and a tree with local edits is stamped `dirty`.
    out = tmp_path / "elsewhere"
    scratch = desk / "scratch.txt"
    scratch.write_text("uncommitted", encoding="utf-8")
    try:
        dirty = _rebuild(desk, queue_path=out / "q.sqlite", board_path=out / "b.json")
    finally:
        scratch.unlink()
    assert dirty.as_of_commit == "dirty" and read_board(out / "b.json")["as_of_commit"] == "dirty"
    assert queue_meta(out / "q.sqlite")["as_of_commit"] == "dirty"
    assert read_board(tmp_path / "missing.json") is None and queue_meta(tmp_path / "none") is None
    (tmp_path / "not_a_board.json").write_text('{"schema": "x"}', encoding="utf-8")
    assert read_board(tmp_path / "not_a_board.json") is None


def test_rebuild_reflects_a_verifier_correction_by_reopening_the_job(desk, submitted, tmp_path):
    """Admission is exercised elsewhere; here the tree simply gains the verifier's files."""
    work = tmp_path / "tree"
    shutil.copytree(desk, work, ignore=shutil.ignore_patterns("runs", ".git"))
    subject_ledger = submitted.ledger
    note_root = f"artifacts/{PRIOR_GRID_JOB}/audit-1"
    note = dumps(
        {
            "protocol_version": "fermi-desk/v0.3/p0",
            "job_id": PRIOR_GRID_JOB,
            "attempt_id": "audit-1",
            "record_id": "ver-fix-1",
            "subject_record_id": submitted.record_id,
            "subject_attempt_id": submitted.attempt_id,
            "kind": "correction",
            "statement": "synthetic correction",
        }
    )
    record = {
        **subject_ledger,
        "record_id": "ver-fix-1",
        "attempt_id": "audit-1",
        "operator": "synthetic-verifier",
        "author_role": "verifier",
        "subject_record_id": submitted.record_id,
        "supersedes_record_id": submitted.record_id,
        "supersedes_as": "corrected_by",
        "scientific_outcome": "inconclusive",
        "qualified_null_controls_passed": False,
        "closes_job": False,
        "artifact_inventory": [
            {"path": f"{note_root}/audit_note.json", "sha256": sha256_hex(note), "bytes": len(note)}
        ],
        "created_at_utc": "2026-11-30T12:00:00Z",
    }
    _write(work, {f"{note_root}/audit_note.json": note, "ledger/ver-fix-1.json": dumps(record)})
    result = _rebuild(work)
    assert result.completed_by_ledger == ()
    board = result.board
    job = next(j for j in board["jobs"] if j["job_id"] == PRIOR_GRID_JOB)
    assert job["status"] == "open" and job["closed_by_record_id"] is None
    rows = {r["record_id"]: r for r in board["ledger"]}
    assert rows[submitted.record_id]["effective_supersession"] == "corrected_by:ver-fix-1"
    assert rows[submitted.record_id]["closes_job_effective"] is False
    assert "corrected_by:ver-fix-1" in rows[submitted.record_id]["closing_refusal"]
    assert rows["ver-fix-1"]["effective_supersession"] == "active"
    # v0.3.0d: the later record is linked from the one it is about and corrects.
    assert rows[submitted.record_id]["referenced_by"] == [
        {"record_id": "ver-fix-1", "relation": "subject_of"},
        {"record_id": "ver-fix-1", "relation": "corrected_by"},
    ]
    assert rows["ver-fix-1"]["referenced_by"] == []
    assert rows["ver-fix-1"]["credit_roles"] == ["Validation"]
    assert rows["ver-fix-1"]["output_sha256"] is None  # an audit note is not a result payload
    # v0.4.0: + BL-692 fixed-power recovery, completed by its pinned artifact (3 -> 4).
    assert board["counts"]["ledger_records_active"] == 1 and board["counts"]["jobs_completed"] == 4
    assert board["counts"]["missions_closed_by_ledger"] == 0


# ==================================================================== CLI loop
def test_cli_queue_rebuild_show_and_list(desk, submitted):
    runner = CliRunner()
    done = runner.invoke(app, ["queue", "rebuild", "--root", str(desk), "--json"])
    assert done.exit_code == 0, done.output
    doc = json.loads(done.output)
    assert doc["completed_by_ledger"] == [PRIOR_GRID_JOB]
    assert doc["as_of_commit"] == git(desk, "rev-parse", "HEAD")
    assert doc["board_path"] == "runs/board.json" and doc["queue_path"] == "runs/queue.sqlite"
    text = runner.invoke(app, ["queue", "rebuild", "--root", str(desk)])
    flat = " ".join(text.output.split())
    assert text.exit_code == 0 and "as_of_commit=" in flat and "ledger records 1" in flat
    # A rebuild resets local queue state and says so.
    assert "local queue state was reset" in flat and PRIOR_GRID_JOB in flat

    shown = runner.invoke(app, ["queue", "show", PRIOR_GRID_JOB, "--root", str(desk)])
    flat = " ".join(shown.output.split())
    assert shown.exit_code == 0, shown.output
    mission = load_mission(desk, PRIOR_GRID_JOB)
    for needle in (
        mission.spec_sha256,
        "0_compute",
        "data",
        "not_applicable",
        "Qualified-null criteria",
        "Recovery controls",
        "completed",
        "offline_replayed",
        submitted.record_id,
        f"fermi-desk queue run {PRIOR_GRID_JOB} --seed 42",
        f"fermi-desk submit {PRIOR_GRID_JOB} --by <by>",
        "fermi-desk validate --artifact-only <artifact_only>",
    ):
        assert needle in flat, needle
    as_json = runner.invoke(app, ["queue", "show", PRIOR_GRID_JOB, "--root", str(desk), "--json"])
    doc = json.loads(as_json.output)
    assert doc["spec_sha256"] == mission.spec_sha256 and doc["lane"] == "data"
    assert doc["queue_status"] == "completed" and doc["evidence_status"] == "offline_replayed"
    assert doc["cli_invocation"] == {
        "step": "show",
        "executable": "fermi-desk",
        "verb": ["queue", "show"],
        "args": {"job_id": PRIOR_GRID_JOB},
        "inputs": [],
    }
    assert [s["step"] for s in doc["cli_steps"]] == [
        "show",
        "claim",
        "run",
        "replay",
        "submit",
        "validate",
    ]
    assert doc["qualified_null_criteria"]["min_n_effective"] == 2
    builtin = runner.invoke(app, ["queue", "show", "lookback_window_t_sweep", "--root", str(desk)])
    assert builtin.exit_code == 0 and "built-in job" in " ".join(builtin.output.split())
    unknown = runner.invoke(app, ["queue", "show", "no_such_job", "--root", str(desk)])
    assert unknown.exit_code == 1
    listed = runner.invoke(app, ["queue", "list", "--root", str(desk)])
    flat = " ".join(listed.output.split())
    assert listed.exit_code == 0 and PRIOR_GRID_JOB in flat
    assert "wise_low_latitude_crowding_boundary" in flat


def test_queue_show_never_creates_a_database(tmp_path):
    shutil.copytree(
        ROOT / "data", tmp_path / "data", ignore=shutil.ignore_patterns("cache", "fits")
    )
    done = CliRunner().invoke(app, ["queue", "show", CROWDING_JOB, "--root", str(tmp_path)])
    flat = " ".join(done.output.split())
    assert done.exit_code == 0, done.output
    assert not (tmp_path / "runs").exists()
    # v0.3.0c-witness: the committed registry holds Mission 2's witnessed draw.
    real = load_mission(ROOT, CROWDING_JOB)
    assert "witnessed" in flat and "pending_witness" not in flat and "1_archival" in flat
    assert real.spec_sha256 in flat and real.assignment_sha256 in flat
    assert "m2-001" in flat and "34385204" in flat
    assert "ll030, ll058, ll038, ll010, ll050, ll013" in flat
    # The same spec before its draw existed (a copy of the registry without the assignment).
    (tmp_path / "data" / "missions" / CROWDING_JOB / "assignment.json").unlink()
    done = CliRunner().invoke(app, ["queue", "show", CROWDING_JOB, "--root", str(tmp_path)])
    flat = " ".join(done.output.split())
    assert done.exit_code == 0, done.output
    assert not (tmp_path / "runs").exists()
    assert "pending_witness" in flat and "82-cone pool frozen" in flat and "1_archival" in flat
    assert real.spec_sha256 in flat and real.assignment_sha256 not in flat


def test_cli_tier1_claim_formats_a_request_and_changes_nothing(desk, tmp_path):
    runner = CliRunner()
    before = sorted(p.name for p in desk.rglob("*") if ".git" not in p.parts)
    done = runner.invoke(
        app,
        ["queue", "claim", "synthetic_cone_mission", "--by", "some-operator", "--root", str(desk)],
    )
    flat = " ".join(done.output.split())
    assert done.exit_code == 0, done.output
    mission = load_mission(desk, "synthetic_cone_mission")
    assert mission.spec_sha256 in flat and mission.assignment_sha256 in flat
    assert "non-exclusive" in flat and "grants nothing" in flat and "not a lease" in flat
    assert "Claimed" not in flat
    assert sorted(p.name for p in desk.rglob("*") if ".git" not in p.parts) == before
    bad = runner.invoke(
        app,
        ["queue", "claim", "synthetic_cone_mission", "--by", "not a login", "--root", str(desk)],
    )
    assert bad.exit_code == 2
    # The real Mission 2 is witnessed (v0.3.0c-witness): its claim is the same kind of
    # non-exclusive request, naming the committed digests, and it still writes nothing.
    shutil.copytree(
        ROOT / "data", tmp_path / "data", ignore=shutil.ignore_patterns("cache", "fits")
    )
    argv = ["queue", "claim", CROWDING_JOB, "--by", "some-operator", "--root", str(tmp_path)]
    real = load_mission(ROOT, CROWDING_JOB)
    witnessed = runner.invoke(app, argv)
    flat = " ".join(witnessed.output.split())
    assert witnessed.exit_code == 0, witnessed.output
    assert real.spec_sha256 in flat and real.assignment_sha256 in flat and "m2-001" in flat
    assert "non-exclusive" in flat and "grants nothing" in flat and "Claimed" not in flat
    assert not (tmp_path / "runs").exists()
    # Frozen but not witnessed (the registry without the assignment): nothing to claim yet.
    (tmp_path / "data" / "missions" / CROWDING_JOB / "assignment.json").unlink()
    pending = runner.invoke(app, argv)
    flat = " ".join(pending.output.split())
    assert pending.exit_code == 1 and "not witnessed yet" in flat
    assert not (tmp_path / "runs").exists()


def test_cli_submit_of_a_tier1_mission_applies_the_contributor_ceilings(desk, submitted, tmp_path):
    """`submit --archival-submission`: 0/K audited, never closing, whatever is asked for."""
    tier1 = Bundle("1_archival").build()  # the same deterministic draw the desk registers
    payload = tmp_path / "archival_submission.json"
    payload.write_bytes(tier1.files[f"{tier1.root}/archival_submission.json"])
    base = ["submit", "synthetic_cone_mission", "--by", OPERATOR, "--root", str(desk)]
    runner = CliRunner()
    missing = runner.invoke(app, [*base, "--out-dir", str(tmp_path / "a")])
    assert missing.exit_code == 2  # a Tier-1 mission needs --archival-submission
    # The controls pass and this synthetic spec freezes no decision rule: say the outcome.
    unstated = runner.invoke(
        app, [*base, "--archival-submission", str(payload), "--out-dir", str(tmp_path / "b")]
    )
    assert unstated.exit_code == 1 and "--outcome" in " ".join(unstated.output.split())
    done = runner.invoke(
        app,
        [
            *base,
            "--archival-submission",
            str(payload),
            "--outcome",
            "qualified_null",
            "--out-dir",
            str(tmp_path / "c"),
            "--harness",
            "pytest",
        ],
    )
    assert done.exit_code == 0, done.output
    envelope = tmp_path / "c" / "envelope"
    (record_path,) = list((envelope / "ledger").iterdir())
    record = json.loads(record_path.read_bytes())
    assert record["evidence_status"] == "archive_audited(0/4)" and record["closes_job"] is False
    assert record["author_role"] == "contributor" and record["supersession"] == "active"
    assert record["scientific_outcome"] == "qualified_null"
    assert record["code_git_sha"] == git(desk, "rev-parse", "HEAD")
    assert record["harness_telemetry"]["harness"] == "pytest"
    assert (
        record["assignment_sha256"]
        == load_mission(desk, "synthetic_cone_mission").assignment_sha256
    )
    handoff = (tmp_path / "c" / "PR_HANDOFF.md").read_text(encoding="utf-8")
    assert "drand quicknet round `42`" in handoff and "**PASS**" in handoff
    assert "`archive_audited(0/4)`" in handoff


# ======================================================= typed /api/queue and /api/board
LEGACY_T1_KEYS = {
    "job_id", "tier", "title", "status", "expected_eig_bits", "est_cpu_seconds",
    "est_reviewer_minutes", "source", "rng_seed", "code_git_sha", "output_sha256",
    "completed_at", "parameters", "utility_score", "eig_prior", "eig_basis", "eig_details",
    "archival_script", "commands", "linked_evidence",
}  # fmt: skip
LEGACY_T0_KEYS = {
    "job_id", "tier", "title", "status", "expected_eig_bits", "est_cpu_seconds",
    "est_reviewer_minutes", "source", "rng_seed", "code_git_sha", "output_sha256",
    "completed_at", "parameters", "diagnostic_priority", "diagnostic_impact", "eig_note",
    "commands",
}  # fmt: skip
TYPED_KEYS = {
    "lane", "mission_registered", "spec_sha256", "assignment_sha256", "assignment_status",
    "evidence_status", "closed_by_record_id", "issue_url", "issue_title", "issue_search_url",
    "as_of_commit", "cli_invocation", "cli_steps",
    "assignment_id", "drand_round", "n_assigned_cones",  # v0.3.0d: the witnessed draw
}  # fmt: skip


@pytest.fixture(scope="module")
def api(desk, submitted, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("api")
    client = TestClient(create_app(desk, queue_path=tmp / "queue.sqlite", runs_dir=tmp / "runs"))
    return client, tmp


def test_api_queue_keeps_every_legacy_key_and_adds_the_typed_contract(api, desk, submitted):
    client, _tmp = api
    reply = client.get("/api/queue")
    assert reply.status_code == 200, reply.text
    doc = reply.json()
    assert {"queue_path", "tier1_archival", "tier0_compute"} <= set(doc)
    assert doc["schema_version"] == "fermi-desk/v0.3/p1/queue/1"
    assert doc["contract_source"] == "live" and doc["generated_at_utc"] is None
    assert doc["as_of_commit"] == git(desk, "rev-parse", "HEAD")
    # v0.3.0e-prep: + Gaia DR4 audit (3 -> 4). v0.4.0b-prep: + BL-692 recovery audit (4 -> 5).
    assert len(doc["tier1_archival"]) == 5 and len(doc["tier0_compute"]) == 5
    for job in doc["tier1_archival"]:
        assert set(job) == LEGACY_T1_KEYS | TYPED_KEYS, job["job_id"]
        assert set(job["commands"]) == {"claim", "script", "report"}
    for job in doc["tier0_compute"]:
        assert set(job) == LEGACY_T0_KEYS | TYPED_KEYS, job["job_id"]
        assert set(job["commands"]) == {"claim", "run", "replay"}
    for job in (*doc["tier1_archival"], *doc["tier0_compute"]):
        invocation = job["cli_invocation"]
        assert invocation["executable"] == "fermi-desk" and invocation["verb"] == ["queue", "show"]
        assert invocation["args"] == {"job_id": job["job_id"]}
        assert job["as_of_commit"] == doc["as_of_commit"]
        assert all(isinstance(step["verb"], list) for step in job["cli_steps"])
    by = {j["job_id"]: j for j in (*doc["tier1_archival"], *doc["tier0_compute"])}
    grid = by[PRIOR_GRID_JOB]
    mission = load_mission(desk, PRIOR_GRID_JOB)
    assert (grid["lane"], grid["spec_sha256"]) == ("data", mission.spec_sha256)
    assert grid["assignment_sha256"] is None and grid["expected_eig_bits"] == 0.0
    # The live database knows only its local state; the ledger's evidence is typed beside it.
    assert grid["evidence_status"] == "offline_replayed"
    assert grid["closed_by_record_id"] == submitted.record_id and grid["issue_url"] is None
    crowd = by[CROWDING_JOB]
    assert crowd["tier"] == "1_archival" and crowd["lane"] == "data" and crowd["status"] == "open"
    real = load_mission(ROOT, CROWDING_JOB)
    assert crowd["assignment_status"] == "witnessed"
    assert crowd["assignment_sha256"] == real.assignment_sha256
    assert crowd["spec_sha256"] == real.spec_sha256
    assert crowd["expected_eig_bits"] > 0 and crowd["utility_score"] > 0
    # v0.3.0d: the mission's opt-in runner, offered in its offline mode only.
    assert crowd["archival_script"] == "scripts/run_wise_low_latitude.py"
    assert crowd["commands"]["script"] == (
        "uv run python scripts/run_wise_low_latitude.py --dry-run"
    )
    assert crowd["linked_evidence"] is None
    assert (crowd["assignment_id"], crowd["drand_round"], crowd["n_assigned_cones"]) == (
        "m2-001",
        34385204,
        6,
    )
    assert (grid["assignment_id"], grid["drand_round"]) == (None, None)
    assert [s["step"] for s in crowd["cli_steps"]] == ["show", "claim", "submit", "validate"]
    legacy = by["lookback_window_t_sweep"]
    assert legacy["lane"] is None and legacy["spec_sha256"] is None
    assert legacy["mission_registered"] is False


def test_api_board_is_assembled_in_memory_when_read_write_and_writes_nothing(api, desk):
    client, tmp = api
    client.get("/api/queue")
    before = sorted(str(p.relative_to(tmp)) for p in tmp.rglob("*"))
    reply = client.get("/api/board")
    assert reply.status_code == 200, reply.text
    doc = reply.json()
    assert doc["schema"] == BOARD_SCHEMA and doc["source"] == "live"
    assert doc["queue_consistent"] is None
    assert doc["as_of_commit"] == git(desk, "rev-parse", "HEAD")
    assert {m["job_id"] for m in doc["missions"]} == {
        PRIOR_GRID_JOB,
        CROWDING_JOB,
        "gaia_dr4_bl692_astrometric_audit",  # v0.3.0e-prep: Pilot Mission 3 (Methods Lane)
        "bl692_fixed_power_recovery_audit",  # v0.4.0b-prep: BL-692 cadence recovery (Methods Lane)
        "synthetic_cone_mission",
    }
    assert len(doc["jobs"]) == 10 and len(doc["ledger"]) == 1
    assert sorted(str(p.relative_to(tmp)) for p in tmp.rglob("*")) == before  # no board written
    assert not (tmp / "board.json").exists()


def _tree_state(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_read_only_server_serves_the_prebuilt_board_and_never_writes(desk, submitted, tmp_path):
    runs = tmp_path / "runs"
    result = _rebuild(desk, queue_path=runs / "queue.sqlite", board_path=runs / "board.json")
    for path in (result.queue_path, result.board_path):
        os.chmod(path, stat.S_IREAD)
    state = _tree_state(runs)
    app_ = create_app(desk, queue_path=runs / "queue.sqlite", runs_dir=runs, read_only=True)
    client = TestClient(app_)
    board = client.get("/api/board")
    assert board.status_code == 200, board.text
    doc = board.json()
    assert doc["source"] == "prebuilt" and doc["queue_consistent"] is True
    assert doc["generated_at_utc"] == result.generated_at_utc
    assert doc["as_of_commit"] == result.as_of_commit == doc["as_of_commit_built"]
    assert doc["counts"] == result.board["counts"]
    queue = client.get("/api/queue").json()
    assert queue["contract_source"] == "prebuilt_board"
    assert queue["generated_at_utc"] == result.generated_at_utc
    assert queue["as_of_commit"] == result.as_of_commit
    grid = next(j for j in queue["tier0_compute"] if j["job_id"] == PRIOR_GRID_JOB)
    assert grid["status"] == "completed" and grid["evidence_status"] == "offline_replayed"
    assert grid["closed_by_record_id"] == submitted.record_id
    assert grid["output_sha256"] == submitted.payload["output_sha256"]
    assert set(grid) == LEGACY_T0_KEYS | TYPED_KEYS
    # Run and replay stay refused, and nothing under runs/ changed: zero disk writes.
    assert client.post(f"/api/queue/{PRIOR_GRID_JOB}/run").status_code == 403
    assert client.post(f"/api/queue/{PRIOR_GRID_JOB}/replay").status_code == 403
    assert _tree_state(runs) == state
    # A board from another rebuild than the queue is served, and flagged as inconsistent.
    os.chmod(result.board_path, stat.S_IREAD | stat.S_IWRITE)
    doc = json.loads(result.board_path.read_bytes())
    doc["generated_at_utc"] = "2020-01-01T00:00:00Z"
    result.board_path.write_bytes(dumps(doc))
    assert client.get("/api/board").json()["queue_consistent"] is False


def test_read_only_server_answers_503_without_a_prebuilt_board_and_creates_nothing(
    desk, submitted, tmp_path
):
    runs = tmp_path / "runs"
    runs.mkdir()
    store = JobStore(runs / "queue.sqlite")  # pre-seeded queue, but no board
    store.seed(load_factor_graph(desk))
    store.close()
    state = _tree_state(runs)
    client = TestClient(
        create_app(desk, queue_path=runs / "queue.sqlite", runs_dir=runs, read_only=True)
    )
    reply = client.get("/api/board")
    assert reply.status_code == 503
    detail = reply.json()["detail"]
    assert detail["error"] == "board_not_prebuilt" and "queue rebuild" in detail["message"]
    # The queue still answers (typed fields read from the tree), and nothing was written.
    queue = client.get("/api/queue")
    assert queue.status_code == 200 and queue.json()["contract_source"] == "live"
    assert _tree_state(runs) == state and not (runs / "board.json").exists()
    # Neither file exists: the board is 503, the queue is 503, the directory stays empty.
    empty = tmp_path / "empty"
    client = TestClient(
        create_app(desk, queue_path=empty / "queue.sqlite", runs_dir=empty, read_only=True)
    )
    assert client.get("/api/board").status_code == 503
    assert client.get("/api/queue").status_code == 503
    assert not empty.exists()


def test_prewarm_includes_the_board_and_tolerates_its_absence(desk, submitted, tmp_path):
    runs = tmp_path / "runs"
    app_ = create_app(desk, queue_path=runs / "queue.sqlite", runs_dir=runs, read_only=True)
    names = [name for name, _ in app_.state.prewarm_targets]
    assert names[-2:] == ["queue", "board"]
    # Only the two file-backed targets are exercised here; the engine targets are slow.
    app_.state.prewarm_targets = [
        t for t in app_.state.prewarm_targets if t[0] in ("queue", "board")
    ]
    timings = prewarm_app_caches(app_)
    assert set(timings) == {"queue", "board"}
    assert app_.state.prewarm_unavailable == {
        "queue": "queue_not_preseeded",
        "board": "board_not_prebuilt",
    }
    _rebuild(desk, queue_path=runs / "queue.sqlite", board_path=runs / "board.json")
    prewarm_app_caches(app_)
    assert app_.state.prewarm_unavailable == {}


def test_a_git_less_image_reports_the_declared_commit_for_a_board_built_unknown(
    desk, submitted, tmp_path, monkeypatch
):
    """Ruling v0.2.3-R6: the board is stamped strictly git-backed; only the server maps it."""
    runs = tmp_path / "runs"
    _rebuild(desk, queue_path=runs / "queue.sqlite", board_path=runs / "board.json")
    doc = json.loads((runs / "board.json").read_bytes())
    doc["as_of_commit"] = doc["as_of_head"] = "unknown"  # what an image build writes
    for job in (*doc["jobs"], *doc["missions"]):
        job["as_of_commit"] = "unknown"
    (runs / "board.json").write_bytes(dumps(doc))
    declared = "c" * 40
    monkeypatch.setenv("FERMI_DESK_GIT_SHA", declared)
    # A working checkout always wins over the declaration.
    client = TestClient(
        create_app(desk, queue_path=runs / "queue.sqlite", runs_dir=runs, read_only=True)
    )
    served = client.get("/api/board").json()
    assert served["as_of_commit"] == git(desk, "rev-parse", "HEAD")
    assert served["as_of_commit_built"] == "unknown"
    # Without git (an image), the declared commit is reported; the file keeps `unknown`.
    image = tmp_path / "image"
    shutil.copytree(desk, image, ignore=shutil.ignore_patterns("runs", ".git"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    client = TestClient(
        create_app(image, queue_path=runs / "queue.sqlite", runs_dir=runs, read_only=True)
    )
    served = client.get("/api/board").json()
    assert served["as_of_commit"] == declared and served["as_of_commit_built"] == "unknown"
    assert {j["as_of_commit"] for j in served["jobs"]} == {declared}
    assert client.get("/api/queue").json()["as_of_commit"] == declared
    assert json.loads((runs / "board.json").read_bytes())["as_of_commit"] == "unknown"
    # The rebuild itself never honours the declaration.
    assert (
        _rebuild(
            image, queue_path=tmp_path / "q.sqlite", board_path=tmp_path / "b.json"
        ).as_of_commit
        == "unknown"
    )


def test_the_runs_feed_skips_the_board_and_assembled_submissions(desk, submitted, tmp_path):
    from fermi_desk.api import list_runs

    runs = tmp_path / "runs"
    _rebuild(desk, queue_path=runs / "queue.sqlite", board_path=runs / "board.json")
    assembly.write_envelope(submitted, runs / "submissions" / PRIOR_GRID_JOB / "a")
    (runs / "queue").mkdir()
    (runs / "queue" / "x-run-seed42-1.json").write_text(
        json.dumps({"kind": "run", "job_id": "x", "rng_seed": 42, "output_sha256": "ab" * 32}),
        encoding="utf-8",
    )
    feed = list_runs(runs, tmp_path)
    assert [row["kind"] for row in feed] == ["queue_run"]


# ================================================ Mission 2: image-centroid records
def _crowding_mission():
    spec_raw = (ROOT / "data" / "missions" / CROWDING_JOB / "spec.json").read_bytes()
    spec = Phase0MissionSpec.model_validate_json(spec_raw)
    assignment = build_witnessed_assignment(
        spec=spec,
        spec_bytes=spec_raw,
        assignment_id="draw-1",
        upstream_repo_id=987654321,
        workflow_run_id=12345678901,
        head_sha=HEAD_SHA,
        server_created_at_utc=CREATED_AT_FOR_ROUND_42,
        pulse=PULSE_42,
    )
    return parse_mission(CROWDING_JOB, spec_raw, dumps(assignment.model_dump(mode="json")))


def crowding_payload(
    mission, *, per_cone: int = 20, flagged: int = 4, attempt_id: str = "1"
) -> dict:
    """A synthetic, fully self-consistent Mission 2 result (no archive, no image).

    ``per_cone`` stars per drawn cone are measured; ``flagged`` of them (in the first cone)
    carry a 3 arcsec centroid offset, the rest 0.2 arcsec. Six further pre-cut rows per cone
    are excluded by the RUWE cut.
    """
    spec = mission.spec
    protocol = spec.image_centroid_protocol
    floor = spec.frozen_calibration_floors[0].value
    seed = bytes.fromhex(mission.assignment.derived_seed_sha256)
    columns = list(spec.science_columns)
    pool = {cone.cone_id: cone for cone in spec.pool()}
    receipts, stars = [], []
    for c_index, cone_id in enumerate(mission.assigned_cones):
        cone = pool[cone_id]
        ra0, dec0 = float(cone.ra_deg), float(cone.dec_deg)
        ids = [str(4_611_686_018_427_387_904 + 10_000 * c_index + k) for k in range(per_cone + 6)]
        ordered = sorted(ids, key=lambda sid: mission_math.candidate_order_key(seed, cone_id, sid))
        selected = ordered[:per_cone]
        rows = []
        for k, sid in enumerate(ids):
            cells = [
                f"{ra0 + 0.001 * k:.6f}",
                f"{dec0 + 0.001 * k:.6f}",
                "10.5",
                "20.5",
                "1.25",
                "-2.5",
                "2016.0",
                "5.5",
                "55.0",
                "2.1",
                "13.25",
                "1.05",
                f"J{sid[-12:]}",
            ]
            rows.append({"source_id": sid, "science_values": cells})
        receipts.append(
            {
                "cone_id": cone_id,
                "adql": render_adql(spec.adql_template, cone),
                "count_star": len(rows),
                "declared_row_count": len(rows),
                "maxrec": None,
                "votable_complete": True,
                "query_status_leading": "OK",
                "query_status_trailing": None,
                "raw_response_sha256": sha256_hex(f"raw:{cone_id}".encode()),
                "precut_rows": rows,
                "precut_multiset_sha256": precut_multiset_sha256(cone_id, ids),
                "science_multiset_sha256": science_multiset_sha256(
                    cone_id, columns, [(r["source_id"], r["science_values"]) for r in rows]
                ),
                "n_distinct_sources": len(ids),
                "join_multiplicity": join_multiplicity(ids),
                "exclusion_counts": {"ruwe": len(ids) - per_cone},
                "n_after_cuts": per_cone,
            }
        )
        for s_index, sid in enumerate(selected):
            k = ids.index(sid)
            ra, dec = ra0 + 0.001 * k, dec0 + 0.001 * k
            shift = 3.0 if (c_index == 0 and s_index < flagged) else 0.2
            centroid_dec = dec + shift / 3600.0
            stars.append(
                {
                    "cone_id": cone_id,
                    "source_id": sid,
                    "allwise_designation": f"J{sid[-12:]}",
                    "coadd_id": f"{1000 + c_index:04d}p{100 + s_index:03d}_ac51",
                    "cutout_sha256": sha256_hex(f"cutout:{sid}".encode()),
                    "cutout_bytes": 20160,
                    "status": "measured",
                    "w3snr": 12.0,
                    "gaia_ra_epoch_deg": ra,
                    "gaia_dec_epoch_deg": dec,
                    "w3_centroid_ra_deg": ra,
                    "w3_centroid_dec_deg": centroid_dec,
                    "offset_arcsec": mission_math.separation_arcsec(ra, dec, ra, centroid_dec),
                    "allwise_catalog_offset_arcsec": 0.05,
                    "injection_recovered": True,
                }
            )
    summary = mission_math.w3_summary(
        stars,
        floor_arcsec=floor,
        w3_fwhm_arcsec=protocol.w3_fwhm_arcsec,
        three_sigma_false_alarm=protocol.three_sigma_false_alarm,
        baseline_flagged=protocol.baseline.n_flagged,
        baseline_stars=protocol.baseline.n_stars,
    )
    return {
        "protocol_version": "fermi-desk/v0.3/p0",
        "job_id": CROWDING_JOB,
        "attempt_id": attempt_id,
        "science_columns": columns,
        "cones": receipts,
        "control_summary": mission_math.w3_control_summary(stars),
        "w3_centroid": {"floor_arcsec": floor, "stars": stars, "summary": summary},
    }


@pytest.fixture(scope="module")
def crowding():
    return _crowding_mission()


def _crowding_submission(mission, payload: dict, **kwargs) -> assembly.Submission:
    return assembly.assemble_archival_submission(
        mission,
        dumps(payload),
        operator=OPERATOR,
        code_git_sha=CODE_SHA,
        created_at_utc="2026-12-05T12:00:00Z",
        **kwargs,
    )


def test_a_mission2_submission_validates_under_the_contributor_ceilings(crowding):
    payload = crowding_payload(crowding)
    assert len(crowding.assigned_cones) == 6 and len(payload["w3_centroid"]["stars"]) == 120
    summary = payload["w3_centroid"]["summary"]
    assert summary["screens"]["3"]["n_flagged"] == 4 and summary["screens"]["3"]["n_stars"] == 120
    assert summary["baseline_three_sigma"]["n_flagged"] == 41
    assert summary["decision"] == "qualified_null"
    bundle = _crowding_submission(crowding, payload)
    ledger = bundle.ledger
    # Ruling v0.3.0-P6, applied by `submit` rather than offered: 0/K audited, never closing.
    assert ledger["evidence_status"] == "archive_audited(0/6)" and ledger["closes_job"] is False
    assert ledger["scientific_outcome"] == "qualified_null"
    assert ledger["assignment_sha256"] == crowding.assignment_sha256
    assert bundle.mechanical_decision == "qualified_null"
    verdict = _memory(bundle.files)
    assert verdict.ok, verdict.errors
    assert verdict.summary["mechanical_decision"] == "qualified_null"
    assert verdict.summary["tier"] == "1_archival"
    text = assembly.render_handoff(crowding, bundle, verdict)
    for needle in (
        "drand quicknet round `42`",
        "3-sigma: 4/120 flagged",
        "41/1248",
        "`archive_audited(0/6)`",
    ):
        assert needle in text, needle
    assert [text.index(f"## {t}") for t in assembly.HANDOFF_SECTIONS] == sorted(
        text.index(f"## {t}") for t in assembly.HANDOFF_SECTIONS
    )


def test_a_crowding_breakdown_is_a_qualified_failed_screen_not_a_candidate(crowding):
    payload = crowding_payload(crowding, flagged=20)
    summary = payload["w3_centroid"]["summary"]
    assert summary["screens"]["3"]["n_flagged"] == 20
    assert (
        summary["screens"]["3"]["clopper_pearson_95"][0]
        > summary["baseline_three_sigma"]["clopper_pearson_95"][1]
    )
    bundle = _crowding_submission(crowding, payload)
    assert bundle.ledger["scientific_outcome"] == "qualified_failed_screen"
    assert bundle.ledger["closes_job"] is False and _memory(bundle.files).ok


def test_an_underpowered_mission2_run_is_recorded_as_such(crowding):
    payload = crowding_payload(crowding, per_cone=10)  # 60 stars < the frozen 96
    bundle = _crowding_submission(crowding, payload)
    assert bundle.ledger["scientific_outcome"] == "underpowered"
    assert bundle.ledger["qualified_null_controls_passed"] is False
    assert {"too_few_unmasked", "too_few_controls", "underpowered_n_effective"} <= set(
        bundle.control_findings
    )
    assert _memory(bundle.files).ok
    with pytest.raises(SubmissionError, match="another job"):
        _crowding_submission(crowding, {**payload, "job_id": "other_job"})
    with pytest.raises(SubmissionError, match="not a commit id"):
        assembly.assemble_archival_submission(
            crowding,
            dumps(payload),
            operator=OPERATOR,
            code_git_sha="dirty",
            created_at_utc="2026-12-05T12:00:00Z",
        )
    spec_bytes = (ROOT / "data" / "missions" / CROWDING_JOB / "spec.json").read_bytes()
    with pytest.raises(SubmissionError, match="no witnessed assignment"):
        _crowding_submission(parse_mission(CROWDING_JOB, spec_bytes), payload)


def _reseal_archival(
    bundle: assembly.Submission, payload: dict, ledger_edit=None
) -> dict[str, bytes]:
    files = dict(bundle.files)
    root = bundle.attempt_root
    files[f"{root}/archival_submission.json"] = dumps(payload)
    manifest = json.loads(files[f"{root}/manifest.json"])
    for row in manifest["files"]:
        row.update(sha256=sha256_hex(files[row["path"]]), bytes=len(files[row["path"]]))
    files[f"{root}/manifest.json"] = dumps(manifest)
    ledger = json.loads(files[f"ledger/{bundle.record_id}.json"])
    for row in ledger["artifact_inventory"]:
        row.update(sha256=sha256_hex(files[row["path"]]), bytes=len(files[row["path"]]))
    if ledger_edit is not None:
        ledger_edit(ledger)
    files[f"ledger/{bundle.record_id}.json"] = dumps(ledger)
    return files


def _w3(payload: dict) -> dict:
    return payload["w3_centroid"]


W3_TAMPERS = {
    "floor": (lambda p: _w3(p).update(floor_arcsec=0.5), "w3_floor_mismatch"),
    "summary_count": (
        lambda p: _w3(p)["summary"]["screens"]["3"].update(n_flagged=0),
        "w3_summary_mismatch",
    ),
    "summary_interval": (
        lambda p: _w3(p)["summary"]["screens"]["3"]["clopper_pearson_95"].__setitem__(1, 0.01),
        "w3_summary_mismatch",
    ),
    "summary_decision": (
        lambda p: _w3(p)["summary"].update(decision="qualified_failed_screen"),
        "w3_summary_mismatch",
    ),
    "summary_baseline": (
        lambda p: _w3(p)["summary"]["baseline_three_sigma"].update(n_flagged=400),
        "w3_summary_mismatch",
    ),
    "offset_not_the_separation": (
        lambda p: _w3(p)["stars"][0].update(offset_arcsec=0.01),
        "w3_offset_mismatch",
    ),
    "star_outside_its_cone": (
        lambda p: _w3(p)["stars"][0].update(source_id="4611686018427999999"),
        "w3_star_not_in_precut",
    ),
    "wrong_designation": (
        lambda p: _w3(p)["stars"][0].update(allwise_designation="J000000000000"),
        "w3_designation_mismatch",
    ),
    "snr_out_of_band": (lambda p: _w3(p)["stars"][0].update(w3snr=25.0), "w3_snr_out_of_band"),
    "reordered_stars": (
        lambda p: _w3(p)["stars"].__setitem__(slice(0, 2), _w3(p)["stars"][1::-1]),
        "w3_order_mismatch",
    ),
    "dropped_star": (lambda p: _w3(p)["stars"].pop(5), "w3_selection_count_mismatch"),
    "inflated_controls": (
        lambda p: p["control_summary"].update(n_controls_recovered=119),
        "w3_control_summary_mismatch",
    ),
    "science_columns": (lambda p: p["science_columns"].reverse(), "science_columns_mismatch"),
    "block_removed": (lambda p: p.update(w3_centroid=None), "w3_block_missing"),
}


@pytest.mark.parametrize("name", sorted(W3_TAMPERS))
def test_validator_rederives_every_image_centroid_claim(crowding, name):
    edit, code = W3_TAMPERS[name]
    bundle = _crowding_submission(crowding, crowding_payload(crowding))
    payload = copy.deepcopy(bundle.payload)
    edit(payload)
    assert code in _codes(_memory(_reseal_archival(bundle, payload)))


def test_mission2_caps_outcome_and_contributor_ceilings_are_enforced(crowding):
    bundle = _crowding_submission(crowding, crowding_payload(crowding))

    def claim(**changes):
        return _reseal_archival(
            bundle, copy.deepcopy(bundle.payload), lambda doc: doc.update(changes)
        )

    assert "outcome_decision_mismatch" in _codes(
        _memory(claim(scientific_outcome="positive_candidate"))
    )
    assert "outcome_decision_mismatch" in _codes(
        _memory(claim(scientific_outcome="qualified_failed_screen"))
    )
    assert "tier1_premature_close" in _codes(_memory(claim(closes_job=True)))
    assert "forged_evidence_status" in _codes(
        _memory(claim(evidence_status="archive_audited(6/6)"))
    )
    assert "forged_verifier_role" in _codes(_memory(claim(author_role="verifier")))
    # 25 stars in one cone: over the frozen per-cone cap of 24.
    over = crowding_payload(crowding, per_cone=25)
    over_bundle = _crowding_submission(crowding, crowding_payload(crowding))
    assert "w3_cap_exceeded" in _codes(_memory(_reseal_archival(over_bundle, over)))
    # A star whose centroid left the cutout is counted, never silently dropped.
    diverged = crowding_payload(crowding)
    star = _w3(diverged)["stars"][-1]
    star.update(
        status="centroid_diverged",
        w3_centroid_ra_deg=None,
        w3_centroid_dec_deg=None,
        offset_arcsec=None,
        injection_recovered=None,
    )
    protocol, floor = crowding.spec.image_centroid_protocol, _w3(diverged)["floor_arcsec"]
    _w3(diverged)["summary"] = mission_math.w3_summary(
        _w3(diverged)["stars"],
        floor_arcsec=floor,
        w3_fwhm_arcsec=protocol.w3_fwhm_arcsec,
        three_sigma_false_alarm=protocol.three_sigma_false_alarm,
        baseline_flagged=41,
        baseline_stars=1248,
    )
    diverged["control_summary"] = mission_math.w3_control_summary(_w3(diverged)["stars"])
    summary = _w3(diverged)["summary"]
    assert (summary["n_measured"], summary["n_centroid_diverged"]) == (119, 1)
    assert summary["conservative_three_sigma"] == mission_math.rate_interval(5, 120)
    assert summary["screens"]["3"]["n_flagged"] == 4  # the primary row counts measured stars only
    assert _memory(_crowding_submission(crowding, diverged).files).ok


def test_an_image_block_on_a_spec_without_a_protocol_is_refused():
    bundle = Bundle("1_archival")
    bundle.payload_edit = lambda payload: payload.update(
        w3_centroid={
            "floor_arcsec": 0.4356,
            "stars": [],
            "summary": {
                "n_selected": 0,
                "n_measured": 0,
                "n_centroid_diverged": 0,
                "n_unusable_cutout": 0,
                "screens": {k: mission_math.rate_interval(0, 0) for k in ("3", "4", "5")},
                "conservative_three_sigma": mission_math.rate_interval(0, 0),
                "baseline_three_sigma": mission_math.rate_interval(41, 1248),
                "decision": "not_evaluable",
            },
        }
    )
    assert "w3_block_unexpected" in _codes(_memory(bundle.build().files))


# ================================================== stage 6: proof of consumption
def _gate_receipt(tier: str = "0_compute") -> tuple[bytes, dict[str, bytes]]:
    scenario = Scenario(tier=tier)
    result = scenario.verify()
    assert result.accepted, result.errors
    return build_receipt(result, event_name="repository_dispatch").canonical_bytes(), result.blobs()


def test_confirm_consumption_requires_the_isolated_run_to_match_the_receipt():
    receipt, blobs = _gate_receipt()
    verdict = _memory(blobs).to_dict()
    detail = confirm_consumption(receipt, dumps(verdict))
    assert f"{len(blobs)} blob(s)" in detail and "rec-0001" in detail

    def refused(doc: dict, match: str) -> None:
        with pytest.raises(ReceiptError, match=match):
            confirm_consumption(receipt, dumps(doc))

    refused({**verdict, "verdict": "fail"}, "did not pass")
    refused({**verdict, "schema": "something-else"}, "not a fermi-desk artifact verdict")
    refused({**verdict, "json_guard_policy_sha256": "ab" * 32}, "different JSON guard policy")
    rows = verdict["sha256_inventory"]
    refused(
        {**verdict, "sha256_inventory": [{**rows[0], "consumed_by": None}, *rows[1:]]}, "unconsumed"
    )
    refused({**verdict, "sha256_inventory": rows[1:]}, "exactly the admitted blobs")
    refused(
        {**verdict, "sha256_inventory": [*rows, {**rows[0], "path": "artifacts/x/1/extra.json"}]},
        "exactly the admitted blobs",
    )
    refused(
        {**verdict, "sha256_inventory": [{**rows[0], "sha256": "ab" * 32}, *rows[1:]]},
        "exactly the admitted blobs",
    )
    refused({**verdict, "n_consumed": len(rows) - 1}, "file counts")
    refused({**verdict, "record_id": "rec-9999"}, "record_id")
    with pytest.raises(ReceiptError, match="malformed"):
        confirm_consumption(receipt, b"not json")
    with pytest.raises(ReceiptError, match="malformed"):
        confirm_consumption(b"{}", dumps(verdict))
    # A refusal receipt admits nothing: there is nothing to confirm.
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda doc: doc.update(author_role="verifier")
    refused_result = Scenario(tier="0_compute", bundle=bundle.build()).verify()
    refusal = build_receipt(refused_result, event_name="repository_dispatch").canonical_bytes()
    with pytest.raises(ReceiptError, match="records a refusal"):
        confirm_consumption(refusal, dumps(verdict))


def test_cli_confirm_consumption_exit_codes(tmp_path):
    receipt, blobs = _gate_receipt("1_archival")
    _write(tmp_path / "blobs", blobs)
    runner = CliRunner()
    # The container's stdout: `fermi-desk validate --json --artifact-only <dir>`.
    printed = runner.invoke(app, ["validate", "--json", "--artifact-only", str(tmp_path / "blobs")])
    assert printed.exit_code == 0
    (tmp_path / "receipt.json").write_bytes(receipt)
    (tmp_path / "verdict.json").write_text(printed.output, encoding="utf-8")
    base = ["intake", "confirm-consumption", "--receipt", str(tmp_path / "receipt.json")]
    done = runner.invoke(app, [*base, "--verdict", str(tmp_path / "verdict.json")])
    assert done.exit_code == 0 and "consumption confirmed" in done.output, done.output
    doc = json.loads(printed.output)
    doc["sha256_inventory"].pop()
    (tmp_path / "short.json").write_text(json.dumps(doc), encoding="utf-8")
    short = runner.invoke(app, [*base, "--verdict", str(tmp_path / "short.json")])
    assert short.exit_code == 1 and "ReceiptError" in short.output
    missing = runner.invoke(app, [*base, "--verdict", str(tmp_path / "absent.json")])
    assert missing.exit_code == 1


def test_board_module_has_no_sqlite_or_file_write_outside_rebuild():
    """`load_snapshot`, `read_board` and `queue_meta` are read paths: mode=ro and no writes."""
    source = Path(board_ledger.__file__).read_text(encoding="utf-8")
    body = source.split("def rebuild(")[0]
    assert "write_bytes" not in body and "write_text" not in body and "os.replace" in body
    assert body.count("sqlite3.connect") == 1 and "?mode=ro" in body
    assert sqlite3.sqlite_version_info >= (3, 8)
