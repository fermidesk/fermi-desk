"""v0.3.0c (P1-A), ruling v0.3.0-P7: the P0 -> P1 security carry-overs.

- the ``positive_candidate`` control guard and the ``author_role`` field;
- the contributor gate refuses a verifier's record (``forged_verifier_role``);
- verifier ledger admission: the pure validator and the signed exact-tree import;
- ``fermi-desk intake keygen``, the pinned trust-root format and its default path;
- the optional OpenPGP (``-S``) passthrough to ``git commit-tree``.

100% offline: real local Git repositories in ``tmp_path``, throwaway Ed25519 keys, and
synthetic envelopes. No production key is generated or read anywhere in this module.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from conftest import ROOT
from fermi_desk.cli import app
from fermi_desk.errors import (
    ClosingRuleError,
    ExactTreeImportError,
    IntakeSchemaError,
    KeyFileError,
    ReceiptError,
    ReceiptSignatureError,
    StaleBaseError,
    VerifierAdmissionError,
)
from fermi_desk.intake import importer as importer_module
from fermi_desk.intake.artifact_validator import EnvelopeEntry, validate_envelope
from fermi_desk.intake.importer import (
    CommitSigning,
    GitIdentity,
    admit_verifier_record,
    import_signed_receipt,
)
from fermi_desk.intake.receipt import (
    DEFAULT_TRUST_ROOT_PATH,
    SIGNATURE_DOMAIN_TAG,
    VERIFIER_SIGNATURE_DOMAIN_TAG,
    SignedVerifierAdmission,
    format_public_key,
    generate_signing_key,
    git_worktree_of,
    key_id,
    parse_public_key_text,
    read_public_key_file,
    verify_signed_verifier_admission,
    write_keypair_files,
)
from fermi_desk.intake.schemas import LedgerRecord
from fermi_desk.intake.verifier_admission import (
    ADMISSION_STAGES,
    DictBaseTree,
    validate_verifier_admission,
)
from v03_git_helpers import (
    Scenario,
    clone,
    commit_files,
    git,
    git_bytes,
    init_bare,
    plumb_commit,
)
from v03_helpers import (
    Bundle,
    dumps,
    full_requery,
    ledger_doc,
    registered_tree,
    sha256_hex,
    verifier_admission,
)

OWNER = GitIdentity("Synthetic Maintainer", "maintainer@example.invalid")
COMMIT_DATE = "2026-11-29T12:00:00Z"


def _record(**overrides) -> LedgerRecord:
    return LedgerRecord.model_validate_json(dumps(ledger_doc(**overrides)))


def _memory(files: dict[str, bytes]):
    directories = set()
    for path in files:
        parts = path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    entries = [EnvelopeEntry(d, "dir") for d in sorted(directories)]
    entries += [EnvelopeEntry(p, "file", len(raw)) for p, raw in sorted(files.items())]
    return validate_envelope(entries, files.__getitem__)


def _admit(files: dict[str, bytes], base_files: dict[str, bytes]):
    directories = set()
    for path in files:
        parts = path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    entries = [EnvelopeEntry(d, "dir") for d in sorted(directories)]
    entries += [EnvelopeEntry(p, "file", len(raw)) for p, raw in sorted(files.items())]
    return validate_verifier_admission(entries, files.__getitem__, DictBaseTree(dict(base_files)))


def _codes(verdict) -> set[str]:
    assert not verdict.ok
    return {error.code for error in verdict.errors}


# ============================================== positive_candidate guard and author_role
def test_a_positive_candidate_needs_passing_controls_and_never_closes_a_job():
    ok = _record(scientific_outcome="positive_candidate", closes_job=False)
    assert ok.scientific_outcome == "positive_candidate" and ok.closes_job is False
    with pytest.raises(ClosingRuleError, match="a finding"):
        _record(
            scientific_outcome="positive_candidate",
            qualified_null_controls_passed=False,
            closes_job=False,
        )
    for role in ("contributor", "verifier"):
        with pytest.raises(ClosingRuleError, match="never allowed"):
            _record(scientific_outcome="positive_candidate", closes_job=True, author_role=role)
        with pytest.raises(ClosingRuleError, match="never allowed"):
            _record(
                scientific_outcome="positive_candidate",
                closes_job=True,
                author_role=role,
                evidence_status="independent_confirmation",
            )
    # The two qualified outcomes keep their own wording and rule.
    for outcome in ("qualified_null", "qualified_failed_screen"):
        with pytest.raises(ClosingRuleError, match="qualified outcome"):
            _record(
                scientific_outcome=outcome, qualified_null_controls_passed=False, closes_job=False
            )
    # A non-finding still does not need passing controls.
    for outcome in ("inconclusive", "underpowered", "not_applicable"):
        assert _record(
            scientific_outcome=outcome, qualified_null_controls_passed=False, closes_job=False
        )


def test_author_role_defaults_to_contributor_and_supersession_fields_pair_up():
    assert _record().author_role == "contributor"
    assert "author_role" in LedgerRecord.model_fields
    assert _record(author_role="verifier").author_role == "verifier"
    with pytest.raises(ValidationError, match="author_role"):
        _record(author_role="maintainer")
    with pytest.raises(ValidationError):
        _record(author_role=None)
    paired = _record(
        author_role="verifier",
        supersedes_record_id="rec-0000",
        supersedes_as="corrected_by",
        subject_record_id="rec-0000",
        closes_job=False,
    )
    assert (paired.supersedes_record_id, paired.supersedes_as) == ("rec-0000", "corrected_by")
    for half in ({"supersedes_record_id": "rec-0000"}, {"supersedes_as": "superseded_by"}):
        with pytest.raises(IntakeSchemaError, match="together or not at all"):
            _record(**half)
    with pytest.raises(ValidationError, match="supersedes_as"):
        _record(supersedes_record_id="rec-0000", supersedes_as="replaced_by")
    for field in ("supersedes_record_id", "subject_record_id"):
        extra = {"supersedes_as": "corrected_by"} if field == "supersedes_record_id" else {}
        with pytest.raises(IntakeSchemaError, match="cannot name the record itself"):
            _record(**{field: "rec-0001"}, **extra)


# ===================================== the contributor gate refuses a verifier's record
@pytest.mark.parametrize("tier", ["0_compute", "1_archival"])
def test_validate_envelope_refuses_author_role_verifier(tier):
    bundle = Bundle(tier)
    bundle.ledger_edit = lambda ledger: ledger.update(author_role="verifier")
    verdict = _memory(bundle.build().files)
    assert ("controls", "forged_verifier_role") in {(e.stage, e.code) for e in verdict.errors}
    assert "admit-verifier-record" in next(
        e.detail for e in verdict.errors if e.code == "forged_verifier_role"
    )
    # An explicit contributor role is the default and is admitted.
    explicit = Bundle(tier)
    explicit.ledger_edit = lambda ledger: ledger.update(author_role="contributor")
    assert _memory(explicit.build().files).ok


def test_a_contributor_cannot_supersede_or_name_a_subject():
    for edit in (
        {"supersedes_record_id": "rec-0000", "supersedes_as": "corrected_by"},
        {"subject_record_id": "rec-0000"},
    ):
        bundle = Bundle("0_compute")
        bundle.ledger_edit = lambda ledger, edit=edit: ledger.update(edit)
        assert "forged_record_reference" in _codes(_memory(bundle.build().files))


def test_the_git_gate_and_the_importer_inherit_the_role_refusal(tmp_path):
    bundle = Bundle("0_compute")
    bundle.ledger_edit = lambda ledger: ledger.update(author_role="verifier")
    scenario = Scenario(tier="0_compute", bundle=bundle.build())
    result = scenario.verify()
    assert not result.accepted
    assert ("envelope:controls", "forged_verifier_role") in {
        (e.stage, e.code) for e in result.errors
    }
    # `fermi-desk validate --artifact-only` is the same validator.
    bundle.write(tmp_path)
    done = CliRunner().invoke(app, ["validate", "--artifact-only", str(tmp_path)])
    assert done.exit_code == 1 and "forged_verifier_role" in done.output


def test_a_positive_candidate_from_failed_controls_is_refused_by_the_gate():
    passing = Bundle("0_compute").status(
        "completed", "positive_candidate", controls_passed=True, closes_job=False
    )
    assert _memory(passing.build().files).ok  # controlled candidate, non-closing: admissible
    failing = Bundle("0_compute").status(
        "completed", "positive_candidate", controls_passed=True, closes_job=False
    )
    failing.controls.update(n_controls_recovered=0)  # the recovery controls failed
    codes = _codes(_memory(failing.build().files))
    assert {"controls_flag_mismatch", "unqualified_outcome"} <= codes


# ================================================= verifier admission: pure validator
def test_stage_list_and_a_tier0_independent_confirmation_is_admitted():
    assert ADMISSION_STAGES == (
        "structure",
        "json_guard",
        "ledger",
        "inventory",
        "documents",
        "append_only",
        "mission_binding",
        "subject",
        "audit",
        "authority",
        "consumption",
    )
    subject = Bundle("0_compute").build()
    verdict = _admit(verifier_admission(subject), registered_tree(subject))
    assert verdict.ok, verdict.errors
    assert [s.status for s in verdict.stages] == ["pass"] * len(ADMISSION_STAGES)
    assert verdict.summary["evidence_status"] == "independent_confirmation"
    assert verdict.summary["subject_record_id"] == subject.record_id
    assert verdict.summary["tier"] == "0_compute" and verdict.summary["closes_job"] is False
    assert verdict.record.author_role == "verifier"
    doc = verdict.to_dict()
    assert doc["verdict"] == "pass" and len(doc["sha256_inventory"]) == 2


TIER0_REFUSALS = {
    "contributor_role": ({"author_role": "contributor"}, "not_a_verifier_record"),
    "no_subject": ({"subject_record_id": None}, "missing_subject"),
    "closes_tier0": ({"closes_job": True}, "verifier_premature_close"),
    "archive_audit_on_tier0": (
        {"evidence_status": "archive_audited(1/1)"},
        "evidence_not_applicable",
    ),
    "archive_drift_on_tier0": ({"evidence_status": "archive_drift"}, "evidence_not_applicable"),
    "originated_failed_screen": (
        {"scientific_outcome": "qualified_failed_screen"},
        "verifier_originated_finding",
    ),
    "originated_candidate": (
        {"scientific_outcome": "positive_candidate"},
        "verifier_originated_finding",
    ),
    "confirmation_with_another_outcome": (
        {"scientific_outcome": "inconclusive", "qualified_null_controls_passed": False},
        "confirmation_outcome_mismatch",
    ),
    "wrong_spec_digest": ({"spec_sha256": "ab" * 32}, "spec_sha256_mismatch"),
    "tier0_with_assignment": ({"assignment_sha256": "ab" * 32}, "assignment_sha256_mismatch"),
    "superseded_target_missing": (
        {"supersedes_record_id": "rec-9999", "supersedes_as": "corrected_by"},
        "reference_not_on_main",
    ),
    "non_active_target_missing": (
        {"supersession": "superseded_by:rec-9999"},
        "reference_not_on_main",
    ),
    "wrong_lane": ({"lane": "methods"}, "lane_mismatch"),
}


@pytest.mark.parametrize("name", sorted(TIER0_REFUSALS))
def test_tier0_admission_refusals(name):
    overrides, code = TIER0_REFUSALS[name]
    subject = Bundle("0_compute").build()
    verdict = _admit(verifier_admission(subject, **overrides), registered_tree(subject))
    assert code in _codes(verdict), verdict.errors


def test_admission_is_append_only_and_needs_the_subject_and_the_mission_on_main():
    subject = Bundle("0_compute").build()
    files = verifier_admission(subject)
    base = registered_tree(subject)
    assert _admit(files, base).ok
    # The record id already exists on main: a ledger file is never overwritten.
    taken = {**base, "ledger/ver-0001.json": b'{"earlier": true}\n'}
    assert "record_exists" in _codes(_admit(files, taken))
    # The verifier's attempt directory already exists on main.
    busy = {**base, f"artifacts/{subject.job_id}/audit-1/audit_note.json": b"{}\n"}
    assert "attempt_exists" in _codes(_admit(files, busy))
    # The subject was never admitted.
    no_subject = {k: v for k, v in base.items() if not k.startswith("ledger/")}
    assert "subject_not_on_main" in _codes(_admit(files, no_subject))
    # The mission is not registered on main.
    no_mission = {k: v for k, v in base.items() if not k.startswith("data/missions/")}
    assert "mission_not_registered" in _codes(_admit(files, no_mission))
    # The registered spec changed since the subject ran: its record no longer binds.
    other = Bundle("0_compute")
    other.spec["qualified_null_criteria"]["min_n_effective"] = 21
    other.build()
    drifted = {
        **base,
        f"data/missions/{subject.job_id}/spec.json": other.files[f"{other.root}/mission_spec.json"],
    }
    assert "spec_sha256_mismatch" in _codes(_admit(files, drifted))
    # A verifier record cannot use the subject's own attempt id.
    same_attempt = verifier_admission(subject, attempt_id=subject.attempt_id)
    assert "attempt_exists" in _codes(_admit(same_attempt, base))


def test_admission_documents_must_be_exactly_the_audit_files_and_match_the_inventory():
    subject = Bundle("0_compute").build()
    base = registered_tree(subject)
    files = verifier_admission(subject)
    root = f"artifacts/{subject.job_id}/audit-1"

    def with_inventory(extra: dict[str, bytes], drop: tuple[str, ...] = ()) -> dict[str, bytes]:
        out = {k: v for k, v in files.items() if k not in drop}
        out.update(extra)
        ledger = json.loads(out["ledger/ver-0001.json"])
        ledger["artifact_inventory"] = [
            {"path": p, "sha256": sha256_hex(out[p]), "bytes": len(out[p])}
            for p in sorted(out)
            if p.startswith("artifacts/")
        ]
        out["ledger/ver-0001.json"] = dumps(ledger)
        return out

    assert "unexpected_file" in _codes(
        _admit(with_inventory({f"{root}/manifest.json": b"{}\n"}), base)
    )
    assert "unexpected_file" in _codes(
        _admit(with_inventory({f"{root}/extra.json": b"{}\n"}), base)
    )
    # A re-query has no place in a record that claims no archive audit.
    requery = dumps(full_requery(Bundle("1_archival").build()) | {"job_id": subject.job_id})
    assert "unexpected_file" in _codes(
        _admit(with_inventory({f"{root}/verifier_requery.json": requery}), base)
    )
    undeclared = {**files, f"{root}/extra.json": b"{}\n"}
    assert "undeclared_file" in _codes(_admit(undeclared, base))
    tampered = {**files, f"{root}/audit_note.json": files[f"{root}/audit_note.json"] + b" "}
    assert "sha256_mismatch" in _codes(_admit(tampered, base))
    # The note must name this record, attempt and subject.
    for edit in (
        lambda note: note.update(record_id="ver-0002"),
        lambda note: note.update(subject_record_id="rec-0002"),
        lambda note: note.update(subject_attempt_id="2"),
    ):
        assert "note_binding_mismatch" in _codes(
            _admit(verifier_admission(subject, note_edit=edit), base)
        )
    wrong_kind = verifier_admission(subject, kind="archive_drift")
    assert "note_kind_mismatch" in _codes(_admit(wrong_kind, base))
    renamed = {("ledger/other.json" if k.startswith("ledger/") else k): v for k, v in files.items()}
    assert "record_id_mismatch" in _codes(_admit(renamed, base))


def test_a_correction_supersedes_a_record_once_and_only_once():
    subject = Bundle("0_compute").build()
    base = registered_tree(subject)
    correction = verifier_admission(
        subject,
        record_id="ver-fix-1",
        kind="correction",
        evidence_status="offline_replayed",
        supersedes_record_id=subject.record_id,
        supersedes_as="corrected_by",
        scientific_outcome="inconclusive",
        qualified_null_controls_passed=False,
    )
    verdict = _admit(correction, base)
    assert verdict.ok, verdict.errors
    assert verdict.summary["supersedes_as"] == "corrected_by"
    # Once it is on main, a second record cannot supersede the same target.
    after = {**base, **correction}
    second = verifier_admission(
        subject,
        record_id="ver-fix-2",
        attempt_id="audit-2",
        kind="correction",
        evidence_status="offline_replayed",
        supersedes_record_id=subject.record_id,
        supersedes_as="superseded_by",
        scientific_outcome="inconclusive",
        qualified_null_controls_passed=False,
    )
    assert "already_superseded" in _codes(_admit(second, after))
    # A correction note without anything to correct is not a correction.
    idle = verifier_admission(subject, kind="correction", evidence_status="offline_replayed")
    assert "note_kind_mismatch" in _codes(_admit(idle, base))
    # A verifier's own replay (not a confirmation) may record a downgrade, never a close.
    replay = verifier_admission(
        subject,
        kind="offline_replay",
        evidence_status="offline_replayed",
        scientific_outcome="inconclusive",
        qualified_null_controls_passed=False,
    )
    assert _admit(replay, base).ok


# ------------------------------------------------------------ Tier-1 archive audit
def _audit(subject: Bundle, evidence: str = "archive_audited(4/4)", requery=None, **overrides):
    fields = {"closes_job": True, **overrides}
    return verifier_admission(
        subject,
        kind="archive_audit",
        evidence_status=evidence,
        requery=full_requery(subject) if requery is None else requery,
        **fields,
    )


def test_a_passing_100_percent_cone_audit_closes_a_tier1_qualified_null():
    subject = Bundle("1_archival").build()
    contributor = json.loads(subject.files[f"ledger/{subject.record_id}.json"])
    assert (contributor["evidence_status"], contributor["closes_job"]) == (
        "archive_audited(0/4)",
        False,
    )
    verdict = _admit(_audit(subject), registered_tree(subject))
    assert verdict.ok, verdict.errors
    summary = verdict.summary
    assert (summary["n_cones_audited"], summary["n_cones_assigned"]) == (4, 4)
    assert summary["audit_classification"] == "qualified" and summary["audit_findings"] == []
    assert summary["evidence_status"] == "archive_audited(4/4)" and summary["closes_job"] is True
    assert summary["assignment_sha256"] == contributor["assignment_sha256"]


def test_the_audit_is_recomputed_never_declared():
    subject = Bundle("1_archival").build()
    base = registered_tree(subject)
    # No re-query: nothing to recompute the audit from.
    no_requery = verifier_admission(
        subject,
        kind="independent_confirmation",
        evidence_status="archive_audited(4/4)",
        closes_job=True,
    )
    assert "missing_requery" in _codes(_admit(no_requery, base))
    # K is the verified draw (4 cones), whatever the label says.
    assert "audit_wrong_k" in _codes(_admit(_audit(subject, "archive_audited(4/5)"), base))
    assert "audit_wrong_k" in _codes(_admit(_audit(subject, "archive_audited(8/8)"), base))
    # k is what the re-query covers, whatever the label says.
    assert "audit_k_mismatch" in _codes(
        _admit(_audit(subject, "archive_audited(3/4)", closes_job=False), base)
    )
    # The note's counts and digest are checked against the re-query actually admitted.
    lying_note = verifier_admission(
        subject,
        kind="archive_audit",
        evidence_status="archive_audited(4/4)",
        requery=full_requery(subject),
        closes_job=True,
        note_edit=lambda note: note.update(n_cones_audited=3),
    )
    assert "audit_note_mismatch" in _codes(_admit(lying_note, base))
    wrong_digest = verifier_admission(
        subject,
        kind="archive_audit",
        evidence_status="archive_audited(4/4)",
        requery=full_requery(subject),
        closes_job=True,
        note_edit=lambda note: note.update(requery_sha256="ab" * 32),
    )
    assert "audit_note_mismatch" in _codes(_admit(wrong_digest, base))
    # A re-query of another job is not this mission's audit.
    foreign = full_requery(subject) | {"job_id": "another_job"}
    assert "note_binding_mismatch" in _codes(_admit(_audit(subject, requery=foreign), base))


def test_a_partial_or_failing_audit_cannot_close_and_must_be_reported_as_such():
    subject = Bundle("1_archival").build()
    base = registered_tree(subject)
    partial = full_requery(subject)
    partial["cones"].pop()
    # 3 of 4 cones audited: it cannot close, and cannot keep the passing-controls flag.
    assert "verifier_premature_close" in _codes(
        _admit(_audit(subject, "archive_audited(3/4)", requery=partial), base)
    )
    assert "controls_flag_mismatch" in _codes(
        _admit(_audit(subject, "archive_audited(3/4)", requery=partial, closes_job=False), base)
    )
    honest = _audit(
        subject,
        "archive_audited(3/4)",
        requery=partial,
        closes_job=False,
        qualified_null_controls_passed=False,
        scientific_outcome="inconclusive",
    )
    verdict = _admit(honest, base)
    assert verdict.ok, verdict.errors
    assert verdict.summary["audit_classification"] == "audit_incomplete"
    assert verdict.summary["n_cones_audited"] == 3

    # All four cones re-queried, but the archive holds a star the submission omitted.
    mismatch = full_requery(subject)
    row = mismatch["cones"][0]["precut_rows"][0]
    extra = {**row, "source_id": str(int(row["source_id"]) + 999)}
    mismatch["cones"][0]["precut_rows"].append(extra)
    mismatch["cones"][0].update(count_star=6, declared_row_count=6)
    assert "verifier_premature_close" in _codes(_admit(_audit(subject, requery=mismatch), base))
    downgraded = _audit(
        subject,
        requery=mismatch,
        closes_job=False,
        qualified_null_controls_passed=False,
        scientific_outcome="inconclusive",
    )
    verdict = _admit(downgraded, base)
    assert verdict.ok, verdict.errors
    assert verdict.summary["audit_classification"] == "multiset_mismatch"
    assert any(f.startswith("omitted_source") for f in verdict.summary["audit_findings"])
    # An overflowed re-query cone was not audited: k drops, and 4/4 is a false label.
    overflow = full_requery(subject)
    overflow["cones"][1]["query_status_trailing"] = "OVERFLOW"
    assert "audit_k_mismatch" in _codes(_admit(_audit(subject, requery=overflow), base))


def test_other_tier1_verifier_labels_never_close_a_job():
    subject = Bundle("1_archival").build()
    base = registered_tree(subject)
    for evidence, kind in (
        ("independent_confirmation", "independent_confirmation"),
        ("independently_retrieved", "independently_retrieved"),
    ):
        open_record = verifier_admission(subject, kind=kind, evidence_status=evidence)
        assert _admit(open_record, base).ok
        closing = verifier_admission(subject, kind=kind, evidence_status=evidence, closes_job=True)
        assert "verifier_premature_close" in _codes(_admit(closing, base))
    drift = verifier_admission(
        subject,
        kind="archive_drift",
        evidence_status="archive_drift",
        scientific_outcome="inconclusive",
        qualified_null_controls_passed=False,
    )
    assert _admit(drift, base).ok
    closing_drift = verifier_admission(
        subject, kind="archive_drift", evidence_status="archive_drift", closes_job=True
    )
    assert "verifier_premature_close" in _codes(_admit(closing_drift, base))
    replayed = verifier_admission(
        subject, kind="offline_replay", evidence_status="offline_replayed"
    )
    assert "evidence_not_applicable" in _codes(_admit(replayed, base))
    # A mission whose assignment is not on main cannot be audited at all.
    unwitnessed = {k: v for k, v in base.items() if not k.endswith("/assignment.json")}
    assert "assignment_not_registered" in _codes(_admit(_audit(subject), unwitnessed))


# ================================================ verifier admission: signed git import
@dataclasses.dataclass
class World:
    tmp: Path
    bare: Path
    seed: Path
    subject: Bundle
    base: str
    private_seed: bytes
    public_key: bytes

    def main(self) -> str:
        return git(self.bare, "rev-parse", "refs/heads/main")

    def admit(self, files, **overrides):
        kwargs = dict(
            signing_seed=self.private_seed,
            trusted_public_key=self.public_key,
            remote=str(self.bare),
            identity=OWNER,
            commit_date=COMMIT_DATE,
        )
        kwargs.update(overrides)
        return admit_verifier_record(files, **kwargs)


def make_world(tmp_path: Path, tier: str = "1_archival") -> World:
    """A bare upstream whose ``main`` already holds an imported contributor envelope."""
    subject = Bundle(tier).build()
    bare = init_bare(tmp_path / "upstream.git")
    seed = clone(bare, tmp_path / "seed")
    init = commit_files(seed, {"README.md": b"# synthetic upstream\n"}, "init")
    tree = {
        ".gitattributes": b"*.json text eol=lf filter=lfs\n",  # must never be honoured
        "ledger/.gitkeep": b"",
        **registered_tree(subject),
    }
    base = plumb_commit(seed, init, tree, "main: contributor record imported")
    git(seed, "push", "--quiet", "origin", f"{base}:refs/heads/main")
    private_seed, public_key = generate_signing_key()
    return World(tmp_path, bare, seed, subject, base, private_seed, public_key)


def test_admission_builds_one_single_parent_commit_and_publishes_only_on_push(tmp_path):
    world = make_world(tmp_path)
    files = _audit(world.subject)
    dry = world.admit(files, work_dir=tmp_path / "kept")
    assert dry.dry_run and not dry.published and world.main() == world.base
    kept = Path(dry.repository)
    assert git(kept, "rev-parse", f"{dry.import_commit}^@").split() == [world.base]
    assert git(kept, "rev-parse", f"{dry.import_commit}^{{tree}}") == dry.tree
    assert dry.base_commit == world.base and dry.record_id == "ver-0001"
    # The tree is exactly the base tree plus the admitted blobs, byte for byte.
    changed = git(kept, "diff-tree", "-r", "--name-status", world.base, dry.import_commit)
    assert sorted(line.split("\t") for line in changed.splitlines()) == sorted(
        ["A", path] for path in files
    )
    for path, raw in files.items():
        assert git_bytes(kept, "cat-file", "blob", f"{dry.import_commit}:{path}") == raw
    message = dry.commit_message
    for line in (
        "intake: admit verifier record ver-0001 for rec-0001",
        f"Base: {world.base}",
        f"Tree: {dry.tree}",
        f"Receipt-SHA256: {dry.receipt_sha256}",
        f"Signing-Key-ID: {key_id(world.public_key)}",
        "Evidence-Status: archive_audited(4/4)",
        "Closes-Job: true",
        "Supersedes-Record-ID: none",
    ):
        assert line in message
    # The signed receipt verifies under the trust root and binds B and T.
    receipt = verify_signed_verifier_admission(dry.signed_receipt, world.public_key)
    assert (receipt.base_commit_sha, receipt.result_tree_oid) == (world.base, dry.tree)
    assert receipt.sha256() == dry.receipt_sha256 and receipt.closes_job is True
    assert (receipt.n_cones_audited, receipt.n_cones_assigned) == (4, 4)
    assert [e.path for e in receipt.admitted_inventory] == sorted(files)
    assert dry.verdict["verdict"] == "pass"
    # The dry run is reproducible: same inputs, same commit.
    assert world.admit(files).import_commit == dry.import_commit

    done = world.admit(files, dry_run=False)
    assert done.published and world.main() == done.import_commit == dry.import_commit
    assert git(world.bare, "rev-parse", f"{done.import_commit}^") == world.base
    assert (
        git_bytes(world.bare, "cat-file", "blob", "main:ledger/ver-0001.json")
        == files["ledger/ver-0001.json"]
    )
    # Append-only on the published main: the same record cannot be admitted twice.
    with pytest.raises(VerifierAdmissionError) as caught:
        world.admit(files, dry_run=False)
    assert caught.value.code == "record_exists" and world.main() == done.import_commit


def test_a_key_that_is_not_the_trust_root_admits_nothing(tmp_path):
    world = make_world(tmp_path, "0_compute")
    files = verifier_admission(world.subject)
    other_seed, other_public = generate_signing_key()
    with pytest.raises(ReceiptSignatureError, match="not the trust root"):
        world.admit(files, signing_seed=other_seed, dry_run=False)
    with pytest.raises(ReceiptSignatureError, match="not the trust root"):
        world.admit(files, trusted_public_key=other_public, dry_run=False)
    assert world.main() == world.base
    assert world.admit(files).import_commit  # the right pair still works


def test_stale_base_protection_and_refusals_publish_nothing(tmp_path):
    world = make_world(tmp_path, "0_compute")
    files = verifier_admission(world.subject)
    with pytest.raises(StaleBaseError, match="re-validate the admission"):
        world.admit(files, expected_base="ab" * 20, dry_run=False)
    assert world.admit(files, expected_base=world.base).base_commit == world.base
    # main moves between the fetch and the push: the admission is abandoned, not rebased.
    original = importer_module._CleanGit.remote_main
    moved = {}

    def racing(self, remote):
        if not moved:
            moved["to"] = plumb_commit(
                world.seed, world.main(), {"ledger/rec-concurrent.json": b'{"other": 1}\n'}, "race"
            )
            git(world.seed, "push", "--quiet", str(world.bare), f"{moved['to']}:refs/heads/main")
        return original(self, remote)

    importer_module._CleanGit.remote_main = racing
    try:
        with pytest.raises(StaleBaseError, match="main moved"):
            world.admit(files, dry_run=False)
    finally:
        importer_module._CleanGit.remote_main = original
    assert world.main() == moved["to"]
    # A refused admission raises with its code and every stage; nothing is committed.
    forged = verifier_admission(world.subject, closes_job=True)
    with pytest.raises(VerifierAdmissionError) as caught:
        world.admit(forged, dry_run=False)
    assert caught.value.code == "verifier_premature_close"
    assert caught.value.verdict.stages[-1].status == "skipped"
    assert world.main() == moved["to"]
    for bad in ({}, {"ledger/x.json": "not bytes"}):
        with pytest.raises(VerifierAdmissionError):
            world.admit(bad)
    with pytest.raises(ExactTreeImportError, match="expected_base"):
        world.admit(files, expected_base="main")


def test_a_correction_reopens_a_job_through_the_real_importer(tmp_path):
    world = make_world(tmp_path, "0_compute")
    correction = verifier_admission(
        world.subject,
        record_id="ver-fix-1",
        kind="correction",
        evidence_status="offline_replayed",
        supersedes_record_id=world.subject.record_id,
        supersedes_as="corrected_by",
        scientific_outcome="inconclusive",
        qualified_null_controls_passed=False,
    )
    done = world.admit(correction, dry_run=False)
    assert done.published and "Supersedes-Record-ID: rec-0001" in done.commit_message
    # The contributor's file is untouched: supersession is derived, never written back.
    subject_path = f"ledger/{world.subject.record_id}.json"
    assert (
        git_bytes(world.bare, "cat-file", "blob", f"main:{subject_path}")
        == world.subject.files[subject_path]
    )


def test_verifier_and_intake_signatures_are_domain_separated(tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    world = make_world(tmp_path, "0_compute")
    result = world.admit(verifier_admission(world.subject))
    bundle = SignedVerifierAdmission.model_validate_json(result.signed_receipt)
    assert VERIFIER_SIGNATURE_DOMAIN_TAG != SIGNATURE_DOMAIN_TAG
    # The same receipt signed under the pull-request intake tag does not verify here.
    private = Ed25519PrivateKey.from_private_bytes(world.private_seed)
    wrong = private.sign(SIGNATURE_DOMAIN_TAG + bundle.receipt.canonical_bytes()).hex()
    forged = bundle.model_copy(update={"signature": wrong}).canonical_bytes()
    with pytest.raises(ReceiptSignatureError, match="does not verify"):
        verify_signed_verifier_admission(forged, world.public_key)
    # An edited receipt no longer matches its digest; a flipped stage is not a receipt.
    doc = json.loads(result.signed_receipt)
    doc["receipt"]["closes_job"] = True
    with pytest.raises(ReceiptError):
        verify_signed_verifier_admission(dumps(doc), world.public_key)
    doc = json.loads(result.signed_receipt)
    doc["receipt"]["stage_dispositions"][0]["status"] = "fail"
    with pytest.raises(ReceiptError):
        verify_signed_verifier_admission(dumps(doc), world.public_key)
    with pytest.raises(ReceiptError):
        verify_signed_verifier_admission(b"{}", world.public_key)


# ============================================ fermi-desk intake admit-verifier-record
def _write(directory: Path, files: dict[str, bytes]) -> Path:
    for rel, raw in files.items():
        target = directory.joinpath(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return directory


def test_cli_admit_verifier_record_dry_run_then_push(tmp_path):
    world = make_world(tmp_path)
    admission = _write(tmp_path / "admission", _audit(world.subject))
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "seed.hex").write_text(world.private_seed.hex() + "\n", encoding="ascii")
    (keys / "trust_root.pub").write_text(format_public_key(world.public_key), encoding="ascii")
    base = [
        "intake",
        "admit-verifier-record",
        "--admission-dir",
        str(admission),
        "--signing-key-file",
        str(keys / "seed.hex"),
        "--verifying-key",
        str(keys / "trust_root.pub"),
        "--remote",
        str(world.bare),
        "--author-name",
        OWNER.name,
        "--author-email",
        OWNER.email,
        "--commit-date",
        COMMIT_DATE,
    ]
    runner = CliRunner()
    dry = runner.invoke(app, [*base, "--json", "--receipt-out", str(tmp_path / "receipt.json")])
    assert dry.exit_code == 0, dry.output
    doc = json.loads(dry.output)
    assert doc["dry_run"] is True and doc["published"] is False and world.main() == world.base
    assert doc["verdict"]["evidence_status"] == "archive_audited(4/4)"
    receipt = verify_signed_verifier_admission(
        (tmp_path / "receipt.json").read_bytes(), world.public_key
    )
    assert receipt.result_tree_oid == doc["tree"]
    done = runner.invoke(app, [*base, "--push"])
    assert done.exit_code == 0 and "PUBLISHED" in done.output, done.output
    assert world.main() == doc["import_commit"]
    again = runner.invoke(app, [*base, "--push"])
    assert again.exit_code == 1 and "record_exists" in again.output
    # Without --verifying-key the pinned trust root is used; it does not exist: fail closed.
    no_pin = runner.invoke(app, [*base[:6], *base[8:], "--root", str(tmp_path)])
    assert no_pin.exit_code == 1 and "no trust root is pinned" in " ".join(no_pin.output.split())
    orphan = runner.invoke(app, [*base, "--gpg-key-id", "ABCDEF0123456789"])
    assert orphan.exit_code == 2  # a key id without -S is a usage error


def test_cli_admission_refusal_prints_every_stage(tmp_path):
    world = make_world(tmp_path, "0_compute")
    admission = _write(tmp_path / "admission", verifier_admission(world.subject, closes_job=True))
    (tmp_path / "seed.hex").write_text(world.private_seed.hex() + "\n", encoding="ascii")
    (tmp_path / "root.pub").write_text(format_public_key(world.public_key), encoding="ascii")
    done = CliRunner().invoke(
        app,
        [
            "intake",
            "admit-verifier-record",
            "--admission-dir",
            str(admission),
            "--signing-key-file",
            str(tmp_path / "seed.hex"),
            "--trust-root",  # the v0.3.0b option name is kept as an alias
            str(tmp_path / "root.pub"),
            "--remote",
            str(world.bare),
            "--author-name",
            OWNER.name,
            "--author-email",
            OWNER.email,
            "--push",
        ],
    )
    flat = " ".join(done.output.split())
    assert done.exit_code == 1 and "verifier_premature_close" in flat
    assert "authority" in flat and "FAIL" in flat and world.main() == world.base


# ================================================================= keygen, trust root
def test_keygen_writes_the_pinned_format_and_never_overwrites(tmp_path):
    private, public = tmp_path / "maintainer.ed25519", tmp_path / "trust_root.pub"
    key = write_keypair_files(private, public)
    text = public.read_text(encoding="utf-8")
    assert text == f"ed25519:{key.hex()}\n" and text == format_public_key(key)
    assert len(text) == len("ed25519:") + 64 + 1 and text.isascii()
    seed_text = private.read_text(encoding="ascii")
    assert len(seed_text) == 65 and seed_text.endswith("\n") and seed_text.strip() != key.hex()
    assert read_public_key_file(public) == key == parse_public_key_text(text)
    from fermi_desk.intake.receipt import public_key_of

    assert public_key_of(bytes.fromhex(seed_text.strip())) == key
    for a, b in ((private, tmp_path / "p2.pub"), (tmp_path / "s2.key", public)):
        with pytest.raises(KeyFileError, match="already exists"):
            write_keypair_files(a, b)
    with pytest.raises(KeyFileError, match="different files"):
        write_keypair_files(tmp_path / "same", tmp_path / "same")
    with pytest.raises(KeyFileError, match="does not exist"):
        write_keypair_files(tmp_path / "nowhere" / "k", tmp_path / "k.pub")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["maintainer.ed25519", "trust_root.pub"]
    # Two calls give two different keys (never a fixed or derived key).
    other = write_keypair_files(tmp_path / "second.ed25519", tmp_path / "second.pub")
    assert other != key


def test_keygen_refuses_a_private_key_inside_any_git_work_tree(tmp_path):
    repo = tmp_path / "repo"
    (repo / "deep" / "er").mkdir(parents=True)
    git(repo, "init", "--quiet", ".")
    outside = tmp_path / "outside"
    outside.mkdir()
    assert git_worktree_of(repo) == repo and git_worktree_of(repo / "deep" / "er") == repo
    assert git_worktree_of(repo / ".git") is not None and git_worktree_of(outside) is None
    for inside in (repo / "key", repo / "deep" / "er" / "key", repo / ".git" / "key"):
        with pytest.raises(KeyFileError, match="inside the Git repository"):
            write_keypair_files(inside, outside / "trust_root.pub")
        assert not inside.exists()
    assert not (outside / "trust_root.pub").exists()  # nothing was written at all
    # The real repository is a work tree: the guard holds there too.
    with pytest.raises(KeyFileError, match="inside the Git repository"):
        write_keypair_files(ROOT / "data" / "intake" / "private.key", outside / "x.pub")
    # v0.3.0c-witness pinned the public trust root there; no private key ever joins it.
    assert not (ROOT / "data" / "intake" / "private.key").exists()
    assert sorted(p.name for p in (ROOT / "data" / "intake").iterdir()) == ["trust_root.pub"]
    # The public key may live in a repository; only the private one may not.
    key = write_keypair_files(outside / "seed", repo / "trust_root.pub")
    assert (repo / "trust_root.pub").read_text("ascii") == format_public_key(key)
    bare = init_bare(tmp_path / "bare.git")
    with pytest.raises(KeyFileError, match="inside the Git repository"):
        write_keypair_files(bare / "key", outside / "y.pub")


def test_public_key_text_has_exactly_one_spelling():
    key = bytes(range(32))
    line = f"ed25519:{key.hex()}"
    assert parse_public_key_text(line + "\n") == key == parse_public_key_text(line)
    assert parse_public_key_text(key.hex() + "\n") == key  # the v0.3.0b bare-hex form
    for bad in (
        line.upper(),
        f"ed25519:{key.hex().upper()}",
        f"ED25519:{key.hex()}",
        f" {line}",
        f"{line} ",
        f"{line}\n\n",
        f"{line}\n{line}\n",
        f"ed25519:{key.hex()[:-2]}",
        f"ed25519:{key.hex()}00",
        f"ed25519: {key.hex()}",
        f"ssh-ed25519 {key.hex()}",
        "",
        None,
        key,
    ):
        with pytest.raises(ReceiptSignatureError):
            parse_public_key_text(bad)


def test_the_default_trust_root_is_pinned_by_path_and_fails_closed_when_absent(tmp_path):
    assert DEFAULT_TRUST_ROOT_PATH == "data/intake/trust_root.pub"
    with pytest.raises(KeyFileError, match="no trust root is pinned yet"):
        read_public_key_file(tmp_path / "data" / "intake" / "trust_root.pub")
    # `import-receipt` without --verifying-key reads that path, and stops when it is absent.
    receipt = tmp_path / "receipt.json"
    receipt.write_bytes(b"{}")
    done = CliRunner().invoke(
        app,
        [
            "intake",
            "import-receipt",
            "--receipt",
            str(receipt),
            "--remote",
            str(tmp_path),
            "--author-name",
            "A",
            "--author-email",
            "a@example.invalid",
            "--blobs-dir",
            str(tmp_path),
            "--root",
            str(tmp_path),
        ],
    )
    flat = " ".join(done.output.split())
    assert done.exit_code == 1 and "no trust root is pinned yet" in flat
    assert "fermi-desk intake keygen" in flat and "--verifying-key" in flat
    # With a pinned file in place the same call gets past the key and fails on the receipt.
    pinned = tmp_path / "data" / "intake"
    pinned.mkdir(parents=True)
    (pinned / "trust_root.pub").write_text(format_public_key(bytes(32)), encoding="ascii")
    done = CliRunner().invoke(
        app,
        [
            "intake",
            "import-receipt",
            "--receipt",
            str(receipt),
            "--remote",
            str(tmp_path),
            "--author-name",
            "A",
            "--author-email",
            "a@example.invalid",
            "--blobs-dir",
            str(tmp_path),
            "--root",
            str(tmp_path),
        ],
    )
    assert done.exit_code == 1 and "ReceiptError" in done.output
    help_text = " ".join(
        CliRunner().invoke(app, ["intake", "import-receipt", "--help"]).output.split()
    )
    for option in ("--verifying-key", "--trust-root", "--gpg-sign", "-S", "--gpg-key-id"):
        assert option in help_text


def test_cli_keygen(tmp_path):
    runner = CliRunner()
    private, public = tmp_path / "k.ed25519", tmp_path / "trust_root.pub"
    done = runner.invoke(
        app, ["intake", "keygen", "--private-out", str(private), "--public-out", str(public)]
    )
    assert done.exit_code == 0, done.output
    assert public.read_text("ascii").startswith("ed25519:") and private.is_file()
    assert "data/intake/trust_root.pub" in " ".join(done.output.split())
    assert private.read_text("ascii").strip() not in done.output  # the seed is never printed
    again = runner.invoke(
        app, ["intake", "keygen", "--private-out", str(private), "--public-out", str(public)]
    )
    assert again.exit_code == 2 and "already exists" in " ".join(again.output.split())
    inside = runner.invoke(
        app,
        [
            "intake",
            "keygen",
            "--private-out",
            str(ROOT / "intake_private.key"),
            "--public-out",
            str(tmp_path / "p.pub"),
        ],
    )
    assert inside.exit_code == 2 and "inside the Git repository" in " ".join(inside.output.split())
    assert not (ROOT / "intake_private.key").exists()


@pytest.mark.parametrize(
    "name",
    [
        "maintainer.ed25519",
        "keys/intake.ed25519",
        "trust.pem",
        "deploy/private.pem",
        "intake-signing.key",
        "my_signing_backup.key",
        "intake_private",
        "intake_private.hex",
        "secrets/intake_private_key.txt",
    ],
)
def test_gitignore_blocks_private_key_names(name):
    done = subprocess.run(
        ["git", "check-ignore", "--quiet", "--no-index", name], cwd=ROOT, check=False
    )
    assert done.returncode == 0, name


@pytest.mark.parametrize(
    "name",
    [
        "data/intake/trust_root.pub",
        "ledger/rec-0001.json",
        "data/missions/x/spec.json",
        "CITATION.cff",
    ],
)
def test_gitignore_does_not_block_the_public_trust_root_or_data_lane_files(name):
    done = subprocess.run(
        ["git", "check-ignore", "--quiet", "--no-index", name], cwd=ROOT, check=False
    )
    assert done.returncode == 1, name


# ====================================================== optional OpenPGP passthrough
def test_commit_signing_arguments_and_validation():
    assert CommitSigning().arguments() == ["-S"] and CommitSigning().config() == []
    signing = CommitSigning(key_id="0xABCDEF0123456789", program="gpg2")
    assert signing.arguments() == ["-S0xABCDEF0123456789"]
    assert signing.config() == ["gpg.program=gpg2"]
    assert CommitSigning(key_id="maintainer@example.org").arguments() == [
        "-Smaintainer@example.org"
    ]
    for bad in ("", "-oProxyCommand=x", "abc", "key with space", "a" * 200, 7):
        with pytest.raises(ExactTreeImportError, match="key id"):
            CommitSigning(key_id=bad)
    for bad in ("-x", "gpg;rm", "$(id)", ""):
        with pytest.raises(ExactTreeImportError, match="signing program"):
            CommitSigning(program=bad)


class _Spy:
    """Records every `git commit-tree` call and runs it without the signing request."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        original = importer_module._CleanGit.run
        spy = self

        def run(self, *args, **kwargs):
            if args and args[0] == "commit-tree":
                spy.calls.append((args, tuple(kwargs.get("config", ()))))
                args = tuple(a for a in args if not a.startswith("-S"))
                kwargs = {k: v for k, v in kwargs.items() if k != "config"}
            return original(self, *args, **kwargs)

        monkeypatch.setattr(importer_module._CleanGit, "run", run)


def test_gpg_sign_is_passed_through_to_commit_tree(tmp_path, monkeypatch):
    """No host key is needed: the request is observed on the command line, then removed."""
    world = make_world(tmp_path, "0_compute")
    files = verifier_admission(world.subject)
    plain = world.admit(files)
    assert plain.gpg_signed is False
    spy = _Spy(monkeypatch)
    signed = world.admit(files, signing=CommitSigning(key_id="ABCDEF0123456789", program="gpg2"))
    ((args, config),) = spy.calls
    assert args[:4] == ("commit-tree", signed.tree, "-p", world.base)
    assert "-SABCDEF0123456789" in args and config == ("gpg.program=gpg2",)
    assert args.index("-SABCDEF0123456789") < args.index("-F")
    assert signed.gpg_signed is True and signed.tree == plain.tree
    default = world.admit(files, signing=CommitSigning())
    assert "-S" in spy.calls[-1][0] and spy.calls[-1][1] == () and default.gpg_signed is True
    world.admit(files)  # without signing nothing is added
    assert not any(a.startswith("-S") for a in spy.calls[-1][0])
    with pytest.raises(ExactTreeImportError, match="CommitSigning"):
        world.admit(files, signing="-S")


def test_gpg_sign_reaches_the_contributor_importer_too(tmp_path, monkeypatch):
    from test_v03_importer import make_world as make_import_world

    world = make_import_world(tmp_path, "0_compute")
    spy = _Spy(monkeypatch)
    result = world.run(signing=CommitSigning(key_id="maintainer@example.org"))
    ((args, config),) = spy.calls
    assert "-Smaintainer@example.org" in args and config == ()
    assert result.gpg_signed is True and world.main() == world.base
    assert world.run().gpg_signed is False
    assert import_signed_receipt.__kwdefaults__["signing"] is None


def test_a_signing_program_that_cannot_sign_fails_closed(tmp_path):
    """The real passthrough: Git is asked to sign, cannot, and nothing is published."""
    world = make_world(tmp_path, "0_compute")
    files = verifier_admission(world.subject)
    broken = CommitSigning(key_id="ABCDEF0123456789", program="fermi-desk-no-such-signing-program")
    with pytest.raises(ExactTreeImportError, match="git commit-tree failed"):
        world.admit(files, signing=broken, dry_run=False)
    assert world.main() == world.base
