"""v0.3.0b (P0-B): signed intake receipts (``intake.receipt``) and the clean local
exact-tree importer (``intake.importer``).

100% offline, against real local Git repositories in ``tmp_path``: a bare "upstream" whose
``main`` is the base commit ``B``, and a fork clone with its own history and a submission
head ``H``. The gate runs end to end over those real objects (``RepoTransport``), its
result is signed with a throwaway Ed25519 key, and the importer publishes to the bare
upstream by local path. Every repository and envelope is synthetic.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fermi_desk.cli import app
from fermi_desk.errors import (
    ExactTreeImportError,
    IntakeError,
    ReceiptError,
    ReceiptSignatureError,
    StaleBaseError,
    TreeMismatchError,
)
from fermi_desk.intake import importer as importer_module
from fermi_desk.intake.git_gate import GATE_STAGES, git_blob_oid, verify_pull_request_tree
from fermi_desk.intake.importer import (
    GitIdentity,
    import_commit_message,
    import_signed_receipt,
    verify_admitted_blobs,
)
from fermi_desk.intake.json_guard import P0_JSON_GUARD_POLICY
from fermi_desk.intake.receipt import (
    BUNDLE_SCHEMA_VERSION,
    RECEIPT_SCHEMA_VERSION,
    SIGNATURE_DOMAIN_TAG,
    AdmittedInventoryEntry,
    IntakeVerificationReceipt,
    SignedIntakeReceipt,
    ascii_text,
    build_receipt,
    canonical_json_bytes,
    generate_signing_key,
    inventory_sha256,
    key_id,
    parse_key_hex,
    parse_signed_receipt,
    public_key_of,
    sign_receipt,
    verify_signed_receipt,
)
from v03_git_helpers import (
    FORK_REPO_ID,
    OWNER,
    PR_NUMBER,
    REPO,
    REPO_ID,
    RepoTransport,
    Scenario,
    clone,
    commit_files,
    git,
    git_bytes,
    git_ok,
    init_bare,
    loopback_api,
    plumb_commit,
)
from v03_helpers import AUTHORITY_VIOLATIONS, Bundle, authority_bundle, dumps, sha256_hex

OWNER_IDENTITY = GitIdentity("Synthetic Owner", "owner@example.invalid")
COMMIT_DATE = "2026-11-28T12:00:00Z"
COMMIT_EPOCH = int(datetime(2026, 11, 28, 12, tzinfo=UTC).timestamp())


def crlf_bundle(tier: str) -> Bundle:
    """A valid envelope whose payload file uses CRLF line endings, digests re-derived.

    JSON permits CR as whitespace, so the envelope is valid; any line-ending conversion on
    the way into Git would change its bytes and so its digests.
    """
    bundle = Bundle(tier).build()
    name = "archival_submission.json" if tier == "1_archival" else "compute_receipt.json"
    path = f"{bundle.root}/{name}"
    bundle.files[path] = bundle.files[path].replace(b"\n", b"\r\n")
    manifest_path = f"{bundle.root}/manifest.json"
    manifest = json.loads(bundle.files[manifest_path])
    for row in manifest["files"]:
        if row["path"] == path:
            row.update(sha256=sha256_hex(bundle.files[path]), bytes=len(bundle.files[path]))
    bundle.files[manifest_path] = dumps(manifest)
    ledger_path = f"ledger/{bundle.record_id}.json"
    ledger = json.loads(bundle.files[ledger_path])
    for row in ledger["artifact_inventory"]:
        if row["path"] in (path, manifest_path):
            raw = bundle.files[row["path"]]
            row.update(sha256=sha256_hex(raw), bytes=len(raw))
    bundle.files[ledger_path] = dumps(ledger)
    return bundle


@dataclasses.dataclass
class World:
    """A bare upstream at ``B``, a fork at ``H``, the gate's verdict and a signed receipt."""

    tmp: Path
    bare: Path
    seed: Path
    fork: Path
    bundle: Bundle
    base: str
    head: str
    fork_only: list[str]
    transport: RepoTransport
    result: object
    private_seed: bytes
    public_key: bytes
    receipt: IntakeVerificationReceipt
    bundle_bytes: bytes

    def main(self) -> str:
        return git(self.bare, "rev-parse", "refs/heads/main")

    def run(self, **overrides):
        kwargs = dict(
            trusted_public_key=self.public_key,
            blobs=self.result.blobs(),
            remote=str(self.bare),
            identity=OWNER_IDENTITY,
            commit_date=COMMIT_DATE,
        )
        bundle_bytes = overrides.pop("bundle_bytes", self.bundle_bytes)
        kwargs.update(overrides)
        return import_signed_receipt(bundle_bytes, **kwargs)

    def sign(self, receipt: IntakeVerificationReceipt) -> bytes:
        return sign_receipt(receipt, self.private_seed).canonical_bytes()

    def advance_main(self, note: str = "concurrent") -> str:
        """Another accepted change lands on main: ``B2``, a child of the current tip."""
        git(self.seed, "fetch", "--quiet", str(self.bare), "refs/heads/main")
        commit = plumb_commit(
            self.seed, self.main(), {"ledger/rec-concurrent.json": b'{"other": 1}\n'}, note
        )
        git(self.seed, "push", "--quiet", str(self.bare), f"{commit}:refs/heads/main")
        return commit


def make_world(tmp_path: Path, tier: str = "1_archival") -> World:
    bundle = crlf_bundle(tier)
    job = bundle.job_id
    bare = init_bare(tmp_path / "upstream.git")
    seed = clone(bare, tmp_path / "seed")
    init = commit_files(seed, {"README.md": b"# synthetic upstream\n"}, "init")
    base_files = {
        # Attributes that would rewrite line endings and route files through a filter if
        # anything in the import honoured them.
        ".gitattributes": b"*.json text eol=lf filter=lfs\n",
        "src/pkg/core.py": b"VALUE = 1\n",
        f"data/missions/{job}/spec.json": bundle.files[f"{bundle.root}/mission_spec.json"],
        f"artifacts/{job}/0/manifest.json": b'{"earlier": true}\n',
        "ledger/rec-0000.json": b'{"earlier": true}\n',
    }
    if tier == "1_archival":
        base_files[f"data/missions/{job}/assignment.json"] = bundle.files[
            f"{bundle.root}/witnessed_assignment.json"
        ]
    base = plumb_commit(seed, init, base_files, "main: base")
    git(seed, "push", "--quiet", "origin", f"{base}:refs/heads/main")

    fork = clone(bare, tmp_path / "fork")
    # The fork has its own history: two work-in-progress commits that never reach main.
    wip1 = plumb_commit(fork, base, {"scratch/notes.json": b'{"wip": 1}\n'}, "fork: wip 1")
    wip2 = plumb_commit(fork, wip1, {"scratch/more.json": b'{"wip": 2}\n'}, "fork: wip 2")
    head = plumb_commit(fork, wip2, bundle.files, "fork: submission", tree_of=base)
    git(fork, "update-ref", "refs/heads/submission", head)

    transport = RepoTransport(fork, base_sha=base, head_sha=head)
    result = verify_pull_request_tree(
        transport,
        owner=OWNER,
        repo=REPO,
        expected_upstream_repo_id=REPO_ID,
        pr_number=PR_NUMBER,
        base_commit_sha=base,
    )
    assert result.accepted, result.errors
    private_seed, public_key = generate_signing_key()
    receipt = build_receipt(
        result,
        event_name="repository_dispatch",
        workflow_path="fermidesk/fermi-desk/.github/workflows/validate-data-v03.yml@refs/heads/main",
        workflow_run_id=1234567,
        workflow_run_attempt=1,
    )
    return World(
        tmp=tmp_path,
        bare=bare,
        seed=seed,
        fork=fork,
        bundle=bundle,
        base=base,
        head=head,
        fork_only=[wip1, wip2, head],
        transport=transport,
        result=result,
        private_seed=private_seed,
        public_key=public_key,
        receipt=receipt,
        bundle_bytes=sign_receipt(receipt, private_seed).canonical_bytes(),
    )


@pytest.fixture(scope="module")
def world_template(tmp_path_factory) -> World:
    """Built once: creating the repositories and running the gate costs dozens of git calls."""
    return make_world(tmp_path_factory.mktemp("world-template"))


@pytest.fixture
def world(tmp_path, world_template) -> World:
    """A private copy of the template repositories, so a test may publish or move ``main``."""
    root = tmp_path / "world"
    shutil.copytree(world_template.tmp, root)
    fork = root / "fork"
    return dataclasses.replace(
        world_template,
        tmp=root,
        bare=root / "upstream.git",
        seed=root / "seed",
        fork=fork,
        transport=RepoTransport(fork, base_sha=world_template.base, head_sha=world_template.head),
    )


# ======================================================================= receipts
def test_the_gate_agrees_with_real_git_about_the_trees(world):
    """The gate's pure-Python tree hashing, checked against a real repository."""
    assert world.result.base_tree_oid == git(world.fork, "rev-parse", f"{world.base}^{{tree}}")
    assert world.result.head_tree_oid == git(world.fork, "rev-parse", f"{world.head}^{{tree}}")
    assert world.result.rebuilt_root_tree_oid == world.result.head_tree_oid
    assert world.result.blobs() == world.bundle.files
    crlf = [path for path, raw in world.bundle.files.items() if b"\r\n" in raw]
    assert len(crlf) == 1  # the fixture really carries CRLF bytes
    for blob in world.result.admitted:
        assert blob.git_blob_oid == git(world.fork, "rev-parse", f"{world.head}:{blob.path}")


def test_receipt_binds_every_field_of_an_accepted_verification(world):
    receipt, result = world.receipt, world.result
    assert receipt.accepted is True and receipt.errors == []
    assert receipt.schema_version == RECEIPT_SCHEMA_VERSION
    assert receipt.protocol_version == "fermi-desk/v0.3/p0" and receipt.validator_version == "0.3.1"
    assert (receipt.upstream_repo_id, receipt.upstream_owner_repo) == (REPO_ID, f"{OWNER}/{REPO}")
    assert (receipt.head_repo_id, receipt.pr_number) == (FORK_REPO_ID, PR_NUMBER)
    assert (receipt.base_commit_sha, receipt.head_commit_sha) == (world.base, world.head)
    assert receipt.base_tree_oid == result.base_tree_oid
    assert receipt.head_tree_oid == result.head_tree_oid
    assert [entry.path for entry in receipt.admitted_inventory] == sorted(world.bundle.files)
    for entry in receipt.admitted_inventory:
        raw = world.bundle.files[entry.path]
        assert (entry.mode, entry.size_bytes) == ("100644", len(raw))
        assert entry.git_blob_oid == git_blob_oid(raw) and entry.raw_sha256 == sha256_hex(raw)
    assert receipt.inventory_sha256 == inventory_sha256(receipt.admitted_inventory)
    assert (receipt.job_id, receipt.attempt_id, receipt.record_id) == (
        world.bundle.job_id,
        "1",
        "rec-0001",
    )
    assert receipt.assignment_id == "draw-1" and receipt.tier == "1_archival"
    root = world.bundle.root
    assert receipt.spec_sha256 == sha256_hex(world.bundle.files[f"{root}/mission_spec.json"])
    assert receipt.assignment_sha256 == sha256_hex(
        world.bundle.files[f"{root}/witnessed_assignment.json"]
    )
    assert receipt.json_policy_sha256 == P0_JSON_GUARD_POLICY.policy_sha256
    assert receipt.workflow_path.endswith(".github/workflows/validate-data-v03.yml@refs/heads/main")
    assert (receipt.workflow_run_id, receipt.workflow_run_attempt) == (1234567, 1)
    assert receipt.event_name == "repository_dispatch"
    assert [s.stage for s in receipt.stage_dispositions] == list(GATE_STAGES)
    assert {s.status for s in receipt.stage_dispositions} == {"pass"}
    required = {
        "schema_version",
        "upstream_repo_id",
        "upstream_owner_repo",
        "head_repo_id",
        "pr_number",
        "base_commit_sha",
        "base_tree_oid",
        "head_commit_sha",
        "head_tree_oid",
        "admitted_inventory",
        "inventory_sha256",
        "job_id",
        "attempt_id",
        "assignment_id",
        "record_id",
        "spec_sha256",
        "assignment_sha256",
        "json_policy_sha256",
        "workflow_path",
        "workflow_run_id",
        "workflow_run_attempt",
        "event_name",
        "stage_dispositions",
        "accepted",
    }
    assert required <= set(IntakeVerificationReceipt.model_fields)


def test_receipt_canonical_bytes_are_deterministic_sorted_compact_ascii(world):
    receipt = world.receipt
    canonical = receipt.canonical_bytes()
    document = json.loads(canonical)
    assert canonical == json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert canonical.isascii() and b"\n" not in canonical and b": " not in canonical
    assert list(document) == sorted(document)
    assert list(document["admitted_inventory"][0]) == sorted(document["admitted_inventory"][0])
    # Parsing and re-serialising is the identity, and the digest is stable.
    again = IntakeVerificationReceipt.model_validate_json(canonical)
    assert again == receipt and again.canonical_bytes() == canonical
    assert receipt.sha256() == sha256_hex(canonical)
    rebuilt = build_receipt(
        world.result,
        event_name="repository_dispatch",
        workflow_path=receipt.workflow_path,
        workflow_run_id=1234567,
        workflow_run_attempt=1,
    )
    assert rebuilt.canonical_bytes() == canonical
    # Whitespace and key order in a stored copy do not change what the receipt is.
    pretty = json.dumps(dict(reversed(document.items())), indent=2).encode()
    assert IntakeVerificationReceipt.model_validate_json(pretty).canonical_bytes() == canonical
    assert canonical_json_bytes({"b": 1, "a": [1, 2]}) == b'{"a":[1,2],"b":1}'
    with pytest.raises(ValueError):
        canonical_json_bytes({"x": float("nan")})


def test_a_refusal_is_a_receipt_that_admits_nothing():
    scenario = Scenario("0_compute", head_extra={".github/workflows/ci.yml": b"on: push\n#x\n"})
    result = scenario.verify()
    receipt = build_receipt(result, event_name="repository_dispatch")
    assert receipt.accepted is False and receipt.admitted_inventory == []
    assert [(e.stage, e.code) for e in receipt.errors] == [("tree_delta", "outside_data_lane")]
    assert (receipt.job_id, receipt.record_id, receipt.spec_sha256) == (None, None, None)
    assert receipt.head_commit_sha == scenario.head_sha and receipt.workflow_run_id is None
    statuses = {s.stage: s.status for s in receipt.stage_dispositions}
    assert statuses["pr_metadata"] == "pass" and statuses["tree_delta"] == "fail"
    assert statuses["base_binding"] == "skipped"
    assert IntakeVerificationReceipt.model_validate_json(receipt.canonical_bytes()) == receipt
    # A refusal of a PR whose blobs were fetched still lists none of them as admitted.
    stray = Scenario("0_compute")
    stray.head_extra = {f"{stray.bundle.root}/stray.json": b"{}"}
    refused = stray.verify()
    assert refused.admitted and not refused.accepted
    assert build_receipt(refused, event_name="local_owner").admitted_inventory == []
    # Fork-influenced text is escaped and bounded before it enters a receipt.
    assert ascii_text("caf\xe9\n\x00\x7f") == "caf\\xe9\\x0a\\x00\\x7f"
    assert len(ascii_text("x" * 5_000)) == 512


def _document(world: World) -> dict:
    return json.loads(world.receipt.canonical_bytes())


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"accepted": True, "errors": [{"stage": "x", "code": "y", "path": None, "detail": ""}]},
         "every stage 'pass' and no error"),
        ({"head_tree_oid": None}, "must bind head_tree_oid"),
        ({"record_id": None}, "must bind record_id"),
        ({"spec_sha256": None}, "must bind spec_sha256"),
        ({"head_repo_id": None}, "must bind head_repo_id"),
        ({"admitted_inventory": [], "inventory_sha256": sha256_hex(b"[]")}, "at least one blob"),
        ({"assignment_sha256": None}, "bound for a 1_archival receipt"),
        ({"assignment_id": None}, "bound for a 1_archival receipt"),
        ({"tier": "0_compute"}, "null for a 0_compute one"),
        ({"inventory_sha256": "00" * 32}, "not the digest of admitted_inventory"),
        ({"accepted": False}, "a refusal must carry"),
    ],
    ids=lambda v: str(v)[:44],
)  # fmt: skip
def test_receipt_model_rejects_inconsistent_documents(world, change, match):
    document = {**_document(world), **change}
    with pytest.raises(ReceiptError, match=match):
        IntakeVerificationReceipt.model_validate_json(json.dumps(document))


def test_receipt_model_is_strict_about_structure(world):
    from pydantic import ValidationError

    base = _document(world)
    stages = base["stage_dispositions"]
    cases = [
        {"surprise": 1},
        {"schema_version": "fermi-desk/v0.3/p0/intake-receipt/2"},
        {"pr_number": 0},
        {"pr_number": "7"},
        {"upstream_repo_id": True},
        {"base_commit_sha": base["base_commit_sha"].upper()},
        {"head_tree_oid": "ab" * 32},
        {"upstream_owner_repo": "no-slash"},
        {"event_name": "has space"},
        {"accepted": "true"},
        {"stage_dispositions": [{**stages[0], "status": "ok"}, *stages[1:]]},
        {"stage_dispositions": [{**stages[0], "detail": "caf\xe9"}, *stages[1:]]},
        {"admitted_inventory": [{**base["admitted_inventory"][0], "mode": "100755"}]},
        {"admitted_inventory": [{**base["admitted_inventory"][0], "path": "../x.json"}]},
    ]
    for change in cases:
        with pytest.raises((ValidationError, IntakeError)):
            IntakeVerificationReceipt.model_validate_json(json.dumps({**base, **change}))
    # Stage list and inventory order are part of the contract.
    with pytest.raises(ReceiptError, match="every gate stage, in order"):
        IntakeVerificationReceipt.model_validate_json(
            json.dumps({**base, "stage_dispositions": stages[::-1]})
        )
    with pytest.raises(ReceiptError, match="every gate stage, in order"):
        IntakeVerificationReceipt.model_validate_json(
            json.dumps({**base, "stage_dispositions": stages[:-1]})
        )
    with pytest.raises(ReceiptError, match="strictly sorted by path"):
        IntakeVerificationReceipt.model_validate_json(
            json.dumps({**base, "admitted_inventory": base["admitted_inventory"][::-1]})
        )


# ------------------------------------------------------------- Ed25519 signatures
def test_sign_and_verify_round_trip_with_an_external_trust_root(world):
    signed = parse_signed_receipt(world.bundle_bytes)
    assert signed.bundle_schema_version == BUNDLE_SCHEMA_VERSION
    assert signed.signature_algorithm == "ed25519" and len(signed.signature) == 128
    assert signed.signing_key_id == key_id(world.public_key) == sha256_hex(world.public_key)
    assert signed.receipt_sha256 == world.receipt.sha256()
    assert verify_signed_receipt(world.bundle_bytes, world.public_key) == world.receipt
    # The bundle carries a key id, never a key: there is nothing in it to verify against.
    assert world.public_key.hex() not in world.bundle_bytes.decode()
    assert set(SignedIntakeReceipt.model_fields) == {
        "bundle_schema_version",
        "signature_algorithm",
        "signing_key_id",
        "receipt_sha256",
        "signature",
        "receipt",
    }
    assert public_key_of(world.private_seed) == world.public_key
    # Ed25519 signing is deterministic: the same receipt and key give the same bundle.
    assert world.sign(world.receipt) == world.bundle_bytes
    # A pretty-printed copy of the bundle verifies too: the signed message is rebuilt from
    # the parsed receipt, not taken from the bundle's own spelling.
    pretty = json.dumps(json.loads(world.bundle_bytes), indent=1).encode()
    assert verify_signed_receipt(pretty, world.public_key) == world.receipt


def test_the_signature_covers_a_domain_tag_and_the_canonical_bytes(world):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    signed = parse_signed_receipt(world.bundle_bytes)
    public = Ed25519PublicKey.from_public_bytes(world.public_key)
    canonical = world.receipt.canonical_bytes()
    public.verify(bytes.fromhex(signed.signature), SIGNATURE_DOMAIN_TAG + canonical)
    assert SIGNATURE_DOMAIN_TAG == b"fermi-desk/v0.3/p0/intake-receipt-signature\x00"
    with pytest.raises(InvalidSignature):  # the bare receipt bytes are not what is signed
        public.verify(bytes.fromhex(signed.signature), canonical)


def test_a_tampered_signature_is_rejected(world):
    bundle = json.loads(world.bundle_bytes)
    signature = bundle["signature"]
    for index in (0, 63, 64, 127):
        flipped = (
            signature[:index] + ("0" if signature[index] != "0" else "1") + signature[index + 1 :]
        )
        tampered = json.dumps({**bundle, "signature": flipped}).encode()
        with pytest.raises(ReceiptSignatureError, match="does not verify"):
            verify_signed_receipt(tampered, world.public_key)
        with pytest.raises(ReceiptSignatureError):
            world.run(bundle_bytes=tampered)
    for bad in ("", signature[:-2], signature + "00", signature.upper(), "zz" * 64, 7, None):
        with pytest.raises(ReceiptError, match="malformed receipt bundle"):
            verify_signed_receipt(
                json.dumps({**bundle, "signature": bad}).encode(), world.public_key
            )
    assert world.main() == world.base


RECEIPT_EDITS = {
    "head_tree_oid": "ab" * 20,
    "base_commit_sha": "cd" * 20,
    "head_commit_sha": "ef" * 20,
    "pr_number": PR_NUMBER + 1,
    "upstream_repo_id": REPO_ID + 1,
    "upstream_owner_repo": "attacker/fermi-desk",
    "head_repo_id": FORK_REPO_ID + 1,
    "record_id": "rec-9999",
    "job_id": "another_job",
    "attempt_id": "9",
    "assignment_id": "draw-9",
    "spec_sha256": "00" * 32,
    "assignment_sha256": "11" * 32,
    "json_policy_sha256": "22" * 32,
    "workflow_path": "attacker/repo/.github/workflows/x.yml@refs/heads/main",
    "workflow_run_id": 7,
    "workflow_run_attempt": 9,
    "event_name": "pull_request_target",
    "validator_version": "9.9.9",
}


@pytest.mark.parametrize("field", sorted(RECEIPT_EDITS))
def test_every_receipt_field_is_covered_by_the_signature(world, field):
    bundle = json.loads(world.bundle_bytes)
    assert bundle["receipt"][field] != RECEIPT_EDITS[field]
    bundle["receipt"][field] = RECEIPT_EDITS[field]
    # 1. The receipt is edited and the bundle's own digest is left alone.
    with pytest.raises(ReceiptError, match="receipt_sha256 is not the digest"):
        verify_signed_receipt(json.dumps(bundle).encode(), world.public_key)
    # 2. The attacker also recomputes the digest: now only the signature stands in the way.
    edited = IntakeVerificationReceipt.model_validate_json(json.dumps(bundle["receipt"]))
    bundle["receipt_sha256"] = edited.sha256()
    with pytest.raises(ReceiptSignatureError, match="does not verify"):
        verify_signed_receipt(json.dumps(bundle).encode(), world.public_key)


def test_inventory_and_stage_edits_are_covered_by_the_signature(world):
    for edit in (
        lambda r: r["admitted_inventory"][0].update(raw_sha256="33" * 32),
        lambda r: r["admitted_inventory"][0].update(git_blob_oid="44" * 20),
        lambda r: r["stage_dispositions"][0].update(detail="rewritten"),
    ):
        bundle = json.loads(world.bundle_bytes)
        edit(bundle["receipt"])
        receipt = bundle["receipt"]
        receipt["inventory_sha256"] = inventory_sha256(
            [AdmittedInventoryEntry.model_validate(row) for row in receipt["admitted_inventory"]]
        )
        edited = IntakeVerificationReceipt.model_validate_json(json.dumps(receipt))
        bundle["receipt_sha256"] = edited.sha256()
        with pytest.raises(ReceiptSignatureError, match="does not verify"):
            verify_signed_receipt(json.dumps(bundle).encode(), world.public_key)


def test_a_wrong_trust_root_is_rejected(world):
    other_seed, other_public = generate_signing_key()
    # Verifying an honest bundle against some other key.
    with pytest.raises(ReceiptSignatureError, match="not the trust root"):
        verify_signed_receipt(world.bundle_bytes, other_public)
    with pytest.raises(ReceiptSignatureError, match="not the trust root"):
        world.run(trusted_public_key=other_public)
    # An attacker signs a receipt of their own with their own key: the bundle is internally
    # perfect and names their key id. Only the externally pinned trust root refuses it.
    forged = sign_receipt(world.receipt, other_seed).canonical_bytes()
    assert verify_signed_receipt(forged, other_public) == world.receipt
    with pytest.raises(ReceiptSignatureError, match="not the trust root"):
        world.run(bundle_bytes=forged)
    # Relabelling the forged bundle with the real key id does not help either.
    relabelled = json.loads(forged)
    relabelled["signing_key_id"] = key_id(world.public_key)
    with pytest.raises(ReceiptSignatureError, match="does not verify"):
        world.run(bundle_bytes=json.dumps(relabelled).encode())
    # A bundle cannot smuggle in the key to be verified against.
    with_key = {**json.loads(forged), "public_key": other_public.hex()}
    with pytest.raises(ReceiptError, match="malformed receipt bundle"):
        world.run(bundle_bytes=json.dumps(with_key).encode())
    for bad_key in (b"", world.public_key[:31], world.public_key + b"\x00", world.public_key.hex()):
        with pytest.raises(ReceiptSignatureError, match="exactly 32 raw bytes"):
            verify_signed_receipt(world.bundle_bytes, bad_key)
    assert world.main() == world.base


def test_key_files_are_strict_lower_case_hex(world):
    assert parse_key_hex(world.public_key.hex() + "\n") == world.public_key
    for bad in ("", "ab", world.public_key.hex().upper(), world.public_key.hex() + "00", "zz" * 32):
        with pytest.raises(ReceiptSignatureError, match="64 lower-case hex"):
            parse_key_hex(bad)
    with pytest.raises(ReceiptSignatureError):
        parse_key_hex(None)
    assert issubclass(ReceiptSignatureError, ReceiptError) and issubclass(ReceiptError, IntakeError)
    for malformed in (b"", b"[]", b"{", b'{"a": 1, "a": 2}', "text"):
        with pytest.raises(ReceiptError):
            parse_signed_receipt(malformed)


# ================================================================ exact-tree import
def test_full_round_trip_imports_the_exact_tree_as_one_commit_on_main(world):
    result = world.run(dry_run=False)
    commit = result.import_commit
    assert result.published is True and result.dry_run is False
    assert world.main() == commit

    # I has exactly one parent, B, and exactly the validated head tree; it is not H.
    assert git(world.bare, "rev-parse", f"{commit}^@").split() == [world.base]
    assert git(world.bare, "rev-parse", f"{commit}^{{tree}}") == world.result.head_tree_oid
    assert result.tree == world.result.head_tree_oid == world.receipt.head_tree_oid
    assert git(world.fork, "rev-parse", f"{world.head}^{{tree}}") == result.tree
    assert commit != world.head
    assert (result.base_commit, result.source_head) == (world.base, world.head)

    # Not one fork commit is an ancestor of main, or even present in the upstream.
    ancestry = git(world.bare, "rev-list", "refs/heads/main").split()
    assert ancestry[0] == commit and ancestry[1] == world.base
    assert not set(ancestry) & set(world.fork_only)
    for fork_commit in world.fork_only:
        assert not git_ok(world.bare, "cat-file", "-e", f"{fork_commit}^{{commit}}")
    assert not git_ok(world.bare, "rev-parse", "--verify", "--quiet", "refs/intake/base")
    assert git(world.bare, "for-each-ref", "--format=%(refname)") == "refs/heads/main"

    # The admitted blobs are byte-identical on main, CRLF bytes included.
    for path, raw in world.bundle.files.items():
        assert git_bytes(world.bare, "cat-file", "blob", f"{commit}:{path}") == raw
        assert git(world.bare, "rev-parse", f"{commit}:{path}") == git_blob_oid(raw)
        assert git(world.bare, "ls-tree", commit, "--", path).split()[0] == "100644"
    crlf = next(path for path, raw in world.bundle.files.items() if b"\r\n" in raw)
    assert b"\r\n" in git_bytes(world.bare, "cat-file", "blob", f"{commit}:{crlf}")
    # Nothing else changed: the diff B..I is exactly the envelope, all additions.
    changed = git(world.bare, "diff-tree", "-r", "--name-status", world.base, commit).splitlines()
    assert sorted(changed) == sorted(f"A\t{path}" for path in world.bundle.files)

    # Structured provenance in the message.
    message = git(world.bare, "log", "-1", "--format=%B", commit)
    assert message.splitlines()[0] == "intake: import Data-Lane record rec-0001 from PR #7"
    for line in (
        f"PR: #{PR_NUMBER}",
        f"Source-Head: {world.head}",
        f"Source-Head-Tree: {result.tree}",
        f"Base: {world.base}",
        f"Receipt-SHA256: {world.receipt.sha256()}",
        "Record-ID: rec-0001",
        f"Job-ID: {world.bundle.job_id}",
        "Attempt-ID: 1",
    ):
        assert line in message.splitlines()
    assert result.commit_message == import_commit_message(world.receipt, world.receipt.sha256())
    assert result.receipt_sha256 == world.receipt.sha256() and result.record_id == "rec-0001"
    who = git(world.bare, "log", "-1", "--format=%an <%ae>|%cn <%ce>|%at|%ct", commit)
    assert who == (
        "Synthetic Owner <owner@example.invalid>|Synthetic Owner <owner@example.invalid>"
        f"|{COMMIT_EPOCH}|{COMMIT_EPOCH}"
    )


def test_tier_0_round_trip(tmp_path):
    world = make_world(tmp_path, "0_compute")
    assert world.receipt.assignment_id is None and world.receipt.assignment_sha256 is None
    result = world.run(dry_run=False)
    assert world.main() == result.import_commit
    assert git(world.bare, "rev-parse", f"{result.import_commit}^{{tree}}") == result.tree


def test_dry_run_is_the_default_and_leaves_the_remote_untouched(world):
    refs_before = git(world.bare, "for-each-ref")
    objects_before = git(world.bare, "count-objects", "-v")
    result = world.run()
    assert result.dry_run is True and result.published is False
    assert world.main() == world.base
    assert git(world.bare, "for-each-ref") == refs_before
    assert git(world.bare, "count-objects", "-v") == objects_before
    assert not git_ok(world.bare, "cat-file", "-e", result.import_commit)
    assert result.repository is None
    # With a fixed commit date the import commit is reproducible, so a dry run predicts
    # exactly the commit a later real run publishes.
    assert world.run().import_commit == result.import_commit
    published = world.run(dry_run=False)
    assert published.import_commit == result.import_commit == world.main()


def test_work_dir_keeps_the_private_repository_for_inspection(world, tmp_path):
    kept = tmp_path / "kept"
    result = world.run(work_dir=kept)
    repository = Path(result.repository)
    assert repository == kept / "repo.git" and repository.is_dir()
    assert git(repository, "cat-file", "-t", result.import_commit) == "commit"
    assert git(repository, "rev-parse", f"{result.import_commit}^@").split() == [world.base]
    assert not (repository / "hooks").exists()  # created from an empty template
    with pytest.raises(ExactTreeImportError, match="empty or missing directory"):
        world.run(work_dir=kept)


def test_the_import_ignores_ambient_git_configuration_hooks_and_environment(
    world, tmp_path, monkeypatch
):
    expected = world.run().import_commit
    hooks = tmp_path / "hostile-hooks"
    hooks.mkdir()
    marker = tmp_path / "hook-ran"
    for name in ("reference-transaction", "pre-push", "post-index-change", "pre-commit"):
        hook = hooks / name
        hook.write_bytes(f'#!/bin/sh\necho ran >> "{marker.as_posix()}"\nexit 1\n'.encode())
        hook.chmod(0o755)
    hostile = tmp_path / "hostile.gitconfig"
    hostile.write_text(
        "[core]\n"
        "\tautocrlf = true\n"
        "\tsafecrlf = true\n"
        f"\thooksPath = {hooks.as_posix()}\n"
        "[commit]\n\tgpgsign = true\n"
        "[user]\n\tname = Evil\n\temail = evil@example.invalid\n"
        '[filter "lfs"]\n'
        "\tclean = definitely-not-a-command\n"
        "\tsmudge = definitely-not-a-command\n"
        "\tprocess = definitely-not-a-command\n"
        "\trequired = true\n"
        f'[url "file:///nonexistent/"]\n\tinsteadOf = {world.bare.as_posix()}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(hostile))
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "bogus.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "bogus-index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(tmp_path / "bogus-objects"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "2")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.autocrlf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    monkeypatch.setenv("GIT_CONFIG_KEY_1", "core.hooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_1", str(hooks))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Evil Author")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2001-01-01T00:00:00Z")

    result = world.run(dry_run=False)
    assert result.import_commit == expected == world.main()  # byte-identical commit
    assert not marker.exists()  # no hook ran
    assert not (tmp_path / "bogus-index").exists() and not (tmp_path / "bogus.git").exists()
    for path, raw in world.bundle.files.items():
        assert git_bytes(world.bare, "cat-file", "blob", f"{result.import_commit}:{path}") == raw
    who = git(world.bare, "log", "-1", "--format=%an|%cn", result.import_commit)
    assert who == "Synthetic Owner|Synthetic Owner"
    # The clean environment itself, as the importer builds it.
    probe = tmp_path / "probe"
    probe.mkdir()
    clean = importer_module._CleanGit(
        probe,
        executable="git",
        identity=OWNER_IDENTITY,
        commit_date=COMMIT_DATE,
        credential_helper=None,
        timeout_s=30,
    )
    env = clean.env
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull and env["GIT_CONFIG_SYSTEM"] == os.devnull
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GIT_INDEX_FILE"].endswith("index")
    for leaked in ("GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_COUNT"):
        assert leaked not in env
    command = clean._command(("status",), network=False, in_repo=True)
    for setting in (
        "core.autocrlf=false",
        "core.safecrlf=false",
        "filter.lfs.smudge=",
        "filter.lfs.clean=",
        "submodule.recurse=false",
        "fetch.recurseSubmodules=false",
        "commit.gpgsign=false",
    ):
        assert setting in command
    hooks_setting = next(item for item in command if item.startswith("core.hooksPath="))
    assert list(Path(hooks_setting.split("=", 1)[1]).iterdir()) == []
    assert clean.text("config", "--list", "--show-origin", in_repo=False).count("file:") == 0
    # Control: the hostile configuration is real. Plain git, left to read it, runs the hook
    # (which aborts the ref update) -- exactly what the importer's environment prevents.
    ambient = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")
    }
    control = subprocess.run(
        ["git", "update-ref", "refs/canary", world.base],
        cwd=world.fork,
        env=ambient,
        capture_output=True,
        check=False,
    )
    assert control.returncode != 0 and marker.exists()


# ------------------------------------------------------------- fail-closed imports
def test_a_tampered_blob_byte_is_rejected_and_nothing_is_published(world):
    path = f"ledger/{world.bundle.record_id}.json"
    for tampered in (
        world.bundle.files[path].replace(b"synthetic-operator", b"synthetic-0perator"),
        world.bundle.files[path].replace(b"\n", b"\r\n"),  # only the line endings
        world.bundle.files[path] + b" ",
        world.bundle.files[path][:-1],
        b"",
    ):
        assert tampered != world.bundle.files[path]
        blobs = {**world.result.blobs(), path: tampered}
        with pytest.raises(ReceiptError, match=path):
            world.run(blobs=blobs, dry_run=False)
    # The set of blobs must be exactly the signed inventory.
    missing = {p: raw for p, raw in world.result.blobs().items() if p != path}
    with pytest.raises(ReceiptError, match="not exactly the signed inventory"):
        world.run(blobs=missing, dry_run=False)
    extra = {**world.result.blobs(), "ledger/rec-9999.json": b"{}"}
    with pytest.raises(ReceiptError, match="not exactly the signed inventory"):
        world.run(blobs=extra, dry_run=False)
    with pytest.raises(ReceiptError, match="blob data must be bytes"):
        world.run(blobs={**world.result.blobs(), path: bytearray(world.bundle.files[path])})
    assert world.main() == world.base
    assert verify_admitted_blobs(world.receipt, world.result.blobs()) == world.bundle.files


def test_a_rebuilt_tree_that_is_not_the_signed_tree_is_rejected(world):
    """A validly signed receipt whose head tree is not "base plus these blobs"."""
    other_tree = git(world.fork, "rev-parse", f"{world.fork_only[0]}^{{tree}}")
    wrong_head = world.receipt.model_copy(update={"head_tree_oid": other_tree})
    with pytest.raises(TreeMismatchError, match="not the signed head tree"):
        world.run(bundle_bytes=world.sign(wrong_head), dry_run=False)
    wrong_base_tree = world.receipt.model_copy(update={"base_tree_oid": other_tree})
    with pytest.raises(TreeMismatchError, match="base_tree_oid"):
        world.run(bundle_bytes=world.sign(wrong_base_tree), dry_run=False)
    assert world.main() == world.base
    assert issubclass(TreeMismatchError, ExactTreeImportError)


def test_the_imported_contributor_record_stays_under_its_authority_ceiling(world):
    """Ruling v0.3.0-P6, on the fixture that every import test publishes."""
    ledger = json.loads(world.bundle.files[f"ledger/{world.bundle.record_id}.json"])
    n_cones = len(world.bundle.assignment["assigned_cones"])
    assert ledger["evidence_status"] == f"archive_audited(0/{n_cones})" == "archive_audited(0/4)"
    assert ledger["closes_job"] is False and ledger["supersession"] == "active"
    refused = build_receipt(
        Scenario("1_archival", bundle=authority_bundle("t1_independent_confirmation")).verify(),
        event_name="local_owner",
    )
    assert refused.accepted is False and refused.admitted_inventory == []
    assert [(e.stage, e.code) for e in refused.errors] == [
        ("envelope:controls", "forged_evidence_status")
    ]
    with pytest.raises(ReceiptError, match="records a refusal"):
        world.run(bundle_bytes=world.sign(refused), blobs={}, dry_run=False)
    assert world.main() == world.base


@pytest.mark.parametrize(
    "name", [name for name in sorted(AUTHORITY_VIOLATIONS) if name.startswith("t1_")]
)
def test_a_signed_receipt_cannot_launder_a_ledger_that_exceeds_contributor_authority(world, name):
    """Even a receipt signed by the trust root is re-validated: the importer's own run of the
    envelope validator refuses the overreaching record, and nothing is published."""
    forged = authority_bundle(name)
    assert set(forged.files) == set(world.bundle.files)  # same job, attempt and record ids
    inventory = [
        AdmittedInventoryEntry(
            path=path,
            mode="100644",
            git_blob_oid=git_blob_oid(raw),
            size_bytes=len(raw),
            raw_sha256=sha256_hex(raw),
        )
        for path, raw in sorted(forged.files.items())
    ]
    laundered = world.receipt.model_copy(
        update={"admitted_inventory": inventory, "inventory_sha256": inventory_sha256(inventory)}
    )
    code = AUTHORITY_VIOLATIONS[name][2]
    with pytest.raises(ReceiptError, match=f"no longer validate offline: controls/{code}"):
        world.run(bundle_bytes=world.sign(laundered), blobs=dict(forged.files), dry_run=False)
    assert world.main() == world.base


def test_a_signed_refusal_or_a_policy_drift_cannot_be_imported(world):
    refused = build_receipt(
        Scenario("0_compute", head_extra={"NOTES.json": b"{}"}).verify(), event_name="local_owner"
    )
    with pytest.raises(ReceiptError, match="records a refusal"):
        world.run(bundle_bytes=world.sign(refused), blobs={}, dry_run=False)
    drifted = world.receipt.model_copy(update={"json_policy_sha256": "ab" * 32})
    with pytest.raises(ReceiptError, match="different JSON guard policy"):
        world.run(bundle_bytes=world.sign(drifted), dry_run=False)
    # The receipt's logical keys must be the ones the admitted bytes declare.
    for field, value in (
        ("record_id", "rec-0002"),
        ("attempt_id", "2"),
        ("spec_sha256", "cd" * 32),
    ):
        relabelled = world.receipt.model_copy(update={field: value})
        with pytest.raises(ReceiptError, match=f"receipt's {field}"):
            world.run(bundle_bytes=world.sign(relabelled), dry_run=False)
    assert world.main() == world.base


def test_blobs_that_no_longer_validate_offline_are_rejected(world, monkeypatch):
    """Step 2 really re-runs the validator: a regression there stops the import."""
    calls = []
    real = importer_module.validate_envelope

    def recording(entries, read_blob, *, root):
        calls.append(sorted(e.path for e in entries if e.kind == "file"))
        return real(entries, read_blob, root=root)

    monkeypatch.setattr(importer_module, "validate_envelope", recording)
    world.run()
    assert calls == [sorted(world.bundle.files)]

    def failing(entries, read_blob, *, root):
        verdict = real(entries, read_blob, root=root)
        return dataclasses.replace(verdict, ok=False)

    monkeypatch.setattr(importer_module, "validate_envelope", failing)
    with pytest.raises(ReceiptError, match="no longer validate offline"):
        world.run(dry_run=False)
    assert world.main() == world.base


def test_raced_base_main_advanced_after_the_receipt_was_signed(world):
    """Race, base side: another change lands on main between signing and import."""
    advanced = world.advance_main()
    assert world.main() == advanced != world.base
    with pytest.raises(StaleBaseError, match="re-validate") as caught:
        world.run(dry_run=False)
    assert advanced in str(caught.value) and world.base in str(caught.value)
    assert world.main() == advanced  # the remote is exactly where the other change left it
    assert git(world.bare, "rev-parse", f"{advanced}^@").split() == [world.base]
    with pytest.raises(StaleBaseError):
        world.run()  # a dry run reports the same staleness
    assert issubclass(StaleBaseError, ExactTreeImportError)
    # The gate refuses too once it is re-run against the moved base.
    world.transport.main_sha = advanced
    again = verify_pull_request_tree(
        world.transport,
        owner=OWNER,
        repo=REPO,
        expected_upstream_repo_id=REPO_ID,
        pr_number=PR_NUMBER,
        base_commit_sha=world.base,
    )
    assert [(e.stage, e.code) for e in again.errors] == [("pr_metadata", "base_moved")]


def test_raced_base_main_moves_between_the_final_check_and_the_push(world, monkeypatch):
    """The narrowest window: main is still B when checked, and moves before the push lands.

    Nothing but the non-force push itself can catch this one.
    """
    real = importer_module._CleanGit.remote_main
    moved = []

    def racing(self, remote):
        tip = real(self, remote)
        if not moved:  # the pre-push check sees B; then the concurrent push happens
            moved.append(world.advance_main("raced"))
        return tip

    monkeypatch.setattr(importer_module._CleanGit, "remote_main", racing)
    with pytest.raises(StaleBaseError, match="push was refused"):
        world.run(dry_run=False)
    assert world.main() == moved[0] != world.base
    assert git(world.bare, "rev-list", "refs/heads/main").split()[:2] == [moved[0], world.base]


def test_main_behind_or_rewound_is_also_stale(world):
    init = git(world.bare, "rev-parse", f"{world.base}^")
    git(world.bare, "update-ref", "refs/heads/main", init)
    with pytest.raises(StaleBaseError):
        world.run(dry_run=False)
    assert world.main() == init


def test_raced_head_a_modified_fork_head_cannot_alter_what_is_imported(world):
    """Race, head side: after the receipt for ``H`` is signed, the fork pushes ``H2``."""
    path = f"ledger/{world.bundle.record_id}.json"
    edited = world.bundle.files[path].replace(b"synthetic-operator", b"someone-else-here0")
    assert len(edited) == len(world.bundle.files[path])
    files_h2 = {**world.bundle.files, path: edited, f"{world.bundle.root}/extra.json": b"{}"}
    head2 = plumb_commit(
        world.fork, world.head, files_h2, "fork: force-pushed head", tree_of=world.base
    )
    git(world.fork, "update-ref", "refs/heads/submission", head2)
    tree2 = git(world.fork, "rev-parse", f"{head2}^{{tree}}")
    assert tree2 != world.receipt.head_tree_oid

    # 1. The import uses the signed receipt and the bytes it names; H2 is never consulted.
    result = world.run(dry_run=False)
    commit = result.import_commit
    assert (
        git(world.bare, "rev-parse", f"{commit}^{{tree}}") == world.receipt.head_tree_oid != tree2
    )
    assert git_bytes(world.bare, "cat-file", "blob", f"{commit}:{path}") == world.bundle.files[path]
    assert not git_ok(world.bare, "cat-file", "-e", f"{commit}:{world.bundle.root}/extra.json")
    assert f"Source-Head: {world.head}" in result.commit_message
    assert head2 not in result.commit_message
    for fork_commit in (*world.fork_only, head2):
        assert not git_ok(world.bare, "cat-file", "-e", f"{fork_commit}^{{commit}}")


def test_raced_head_h2_bytes_cannot_ride_on_the_receipt_signed_for_h(world):
    path = f"ledger/{world.bundle.record_id}.json"
    edited = world.bundle.files[path].replace(b"synthetic-operator", b"someone-else-here0")
    # 2. Supplying H2's bytes under H's signed receipt is refused before Git is touched.
    with pytest.raises(ReceiptError, match="raw SHA-256"):
        world.run(blobs={**world.result.blobs(), path: edited}, dry_run=False)
    # 3. Re-running the gate pinned to H after the fork moved its head is refused.
    head2 = plumb_commit(world.fork, world.head, {path: edited}, "fork: H2", tree_of=world.base)
    world.transport.pull["head"]["sha"] = head2
    again = verify_pull_request_tree(
        world.transport,
        owner=OWNER,
        repo=REPO,
        expected_upstream_repo_id=REPO_ID,
        pr_number=PR_NUMBER,
        base_commit_sha=world.base,
        expected_head_sha=world.head,
    )
    assert [(e.stage, e.code) for e in again.errors] == [("pr_metadata", "head_changed")]
    assert world.main() == world.base


def test_importer_arguments_are_validated(world):
    for name, email in (("", "a@b"), ("Name\nInjected: x", "a@b"), ("Name <x>", "a@b"),
                        ("Name", "no-at"), ("Name", "a@b>"), (" Name", "a@b"), ("N\xe9", "a@b")):  # fmt: skip
        with pytest.raises(ExactTreeImportError, match="commit identity"):
            GitIdentity(name, email)
    for remote in ("", "--upload-pack=evil", "a\nb", None):
        with pytest.raises(ExactTreeImportError, match="remote must be"):
            world.run(remote=remote)
    with pytest.raises(ExactTreeImportError, match="identity must be"):
        world.run(identity=("Name", "a@b"))
    with pytest.raises(ExactTreeImportError, match="credential_helper"):
        world.run(credential_helper="!sh -c 'evil'")
    with pytest.raises(ExactTreeImportError, match="not found"):
        world.run(git_executable="definitely-not-git-anywhere")
    with pytest.raises(ExactTreeImportError, match="git fetch failed"):
        world.run(remote=str(world.tmp / "no-such-repo.git"))
    assert world.main() == world.base


# ==================================================================== CLI wiring
def _key_file(path: Path, key: bytes) -> Path:
    path.write_text(key.hex() + "\n", encoding="ascii")
    return path


def _workflow_env(world: World, url: str) -> dict[str, str]:
    """The environment the dispatch workflow gives the CLI: every input arrives this way."""
    return {
        "GITHUB_REPOSITORY": f"{OWNER}/{REPO}",
        "GITHUB_REPOSITORY_ID": str(REPO_ID),
        "GITHUB_SHA": world.base,
        "GITHUB_API_URL": url,
        "GITHUB_TOKEN": "synthetic-read-only-token",
        "GITHUB_EVENT_NAME": "repository_dispatch",
        "GITHUB_WORKFLOW_REF": (
            f"{OWNER}/{REPO}/.github/workflows/validate-data-v03.yml@refs/heads/main"
        ),
        "GITHUB_RUN_ID": "424242",
        "GITHUB_RUN_ATTEMPT": "2",
        "FERMI_DESK_PR_NUMBER": str(PR_NUMBER),
    }


# A maintainer's own shell: none of the workflow variables are set.
LOCAL_ENV = dict.fromkeys(
    (
        "GITHUB_REPOSITORY",
        "GITHUB_REPOSITORY_ID",
        "GITHUB_SHA",
        "GITHUB_API_URL",
        "GITHUB_TOKEN",
        "GITHUB_EVENT_NAME",
        "GITHUB_WORKFLOW_REF",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_ATTEMPT",
        "FERMI_DESK_PR_NUMBER",
    )
)


def _import_args(world: World, receipt: Path, trust_root: Path) -> list[str]:
    return [
        "intake",
        "import-receipt",
        "--receipt",
        str(receipt),
        "--trust-root",
        str(trust_root),
        "--remote",
        str(world.bare),
        "--author-name",
        "Synthetic Owner",
        "--author-email",
        "owner@example.invalid",
        "--commit-date",
        COMMIT_DATE,
    ]


def test_cli_verify_tree_then_import_receipt_end_to_end(world, tmp_path):
    runner = CliRunner()
    signed = tmp_path / "signed.json"
    blobs = tmp_path / "blobs"
    trust = _key_file(tmp_path / "trust-root.pub", world.public_key)
    import_args = _import_args(world, signed, trust)
    with loopback_api(world.transport) as (server, url):
        # 1. As the workflow runs it: every input from the environment, no signing key.
        unsigned = tmp_path / "artifact" / "receipt.json"
        done = runner.invoke(
            app,
            ["intake", "verify-tree", "--receipt-out", str(unsigned)],
            env=_workflow_env(world, url),
        )
        assert done.exit_code == 0, done.output
        flat = " ".join(done.output.split())
        assert "intake verdict: ACCEPTED" in flat and "unsigned" in flat and "ERROR" not in flat
        receipt = IntakeVerificationReceipt.model_validate_json(unsigned.read_bytes())
        assert unsigned.read_bytes() == receipt.canonical_bytes()
        assert receipt.accepted and receipt.event_name == "repository_dispatch"
        assert (receipt.workflow_run_id, receipt.workflow_run_attempt) == (424242, 2)
        assert receipt.workflow_path.endswith("validate-data-v03.yml@refs/heads/main")
        assert (receipt.base_commit_sha, receipt.head_commit_sha) == (world.base, world.head)
        assert server.seen and all(
            headers["authorization"] == "Bearer synthetic-read-only-token"
            for _, headers in server.seen
        )
        assert world.main() == world.base  # verifying writes nothing upstream

        # 2. The owner re-verifies from their own machine, pinned to H, and signs.
        key_file = _key_file(tmp_path / "signing.key", world.private_seed)
        done = runner.invoke(
            app,
            [
                "intake",
                "verify-tree",
                "--repo",
                f"{OWNER}/{REPO}",
                "--repo-id",
                str(REPO_ID),
                "--pr",
                str(PR_NUMBER),
                "--base-sha",
                world.base,
                "--head-sha",
                world.head,
                "--api-url",
                url,
                "--signing-key-file",
                str(key_file),
                "--receipt-out",
                str(signed),
                "--blobs-out",
                str(blobs),
                "--json",
            ],
            env=LOCAL_ENV,
        )
        assert done.exit_code == 0, done.output
        assert done.stdout.strip().encode() == signed.read_bytes()
        local = verify_signed_receipt(signed.read_bytes(), world.public_key)
        assert local.accepted and local.event_name == "local_owner"
        assert (local.workflow_path, local.workflow_run_id, local.workflow_run_attempt) == (
            None,
            None,
            None,
        )
        assert local.head_tree_oid == receipt.head_tree_oid
        assert local.admitted_inventory == receipt.admitted_inventory
        written = {
            p.relative_to(blobs).as_posix(): p.read_bytes() for p in blobs.rglob("*") if p.is_file()
        }
        assert written == world.bundle.files  # exact bytes, the CRLF file included

        # 3. Blobs can instead be fetched by OID from the receipt's upstream repository.
        fetched = runner.invoke(
            app, [*import_args, "--fetch-blobs", "--api-url", url, "--json"], env=LOCAL_ENV
        )
        assert fetched.exit_code == 0, fetched.output
        predicted = json.loads(fetched.stdout)
        assert predicted["dry_run"] is True and predicted["published"] is False

    # 4. Import: a dry run by default, then a real non-force push.
    dry = runner.invoke(app, [*import_args, "--blobs-dir", str(blobs)], env=LOCAL_ENV)
    assert dry.exit_code == 0, dry.output
    assert "DRY RUN" in dry.output and world.main() == world.base
    pushed = runner.invoke(
        app, [*import_args, "--blobs-dir", str(blobs), "--push", "--json"], env=LOCAL_ENV
    )
    assert pushed.exit_code == 0, pushed.output
    doc = json.loads(pushed.stdout)
    commit = doc["import_commit"]
    assert doc["published"] is True and commit == predicted["import_commit"] == world.main()
    assert doc["trust_root_key_id"] == key_id(world.public_key)
    assert git(world.bare, "rev-parse", f"{commit}^@").split() == [world.base]
    assert git(world.bare, "rev-parse", f"{commit}^{{tree}}") == local.head_tree_oid
    for path, raw in world.bundle.files.items():
        assert git_bytes(world.bare, "cat-file", "blob", f"{commit}:{path}") == raw

    # 5. The same receipt cannot be imported twice: main is no longer its base.
    again = runner.invoke(app, [*import_args, "--blobs-dir", str(blobs), "--push"], env=LOCAL_ENV)
    assert again.exit_code == 1 and "StaleBaseError" in again.output
    assert world.main() == commit


def test_cli_import_receipt_refuses_unsigned_or_untrusted_receipts(world, tmp_path):
    runner = CliRunner()
    blobs = tmp_path / "blobs"
    for path, raw in world.bundle.files.items():
        target = blobs.joinpath(*path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    signed = tmp_path / "signed.json"
    signed.write_bytes(world.bundle_bytes)
    unsigned = tmp_path / "unsigned.json"
    unsigned.write_bytes(world.receipt.canonical_bytes())
    trust = _key_file(tmp_path / "trust-root.pub", world.public_key)
    wrong = _key_file(tmp_path / "other.pub", generate_signing_key()[1])
    with_blobs = ("--blobs-dir", str(blobs))

    def run(receipt: Path, trust_root: Path, *extra: str):
        args = [*_import_args(world, receipt, trust_root), "--push", *extra]
        return runner.invoke(app, args, env=LOCAL_ENV)

    refused = run(unsigned, trust, *with_blobs)  # the workflow artifact: never signed
    assert refused.exit_code == 1 and "ReceiptError" in refused.output
    refused = run(signed, wrong, *with_blobs)
    assert refused.exit_code == 1 and "ReceiptSignatureError" in refused.output
    # A blob source is required, and exactly one.
    assert run(signed, trust).exit_code == 2
    assert run(signed, trust, *with_blobs, "--fetch-blobs").exit_code == 2
    # A trust-root file that is not 64 hex characters is refused outright.
    bad_key = tmp_path / "bad.pub"
    bad_key.write_text("not-a-key\n", encoding="ascii")
    assert run(signed, bad_key, *with_blobs).exit_code == 1
    # A blob tampered on disk after verification.
    victim = blobs.joinpath("ledger", f"{world.bundle.record_id}.json")
    victim.write_bytes(victim.read_bytes().replace(b"synthetic-operator", b"synthetic-0perator"))
    refused = run(signed, trust, *with_blobs)
    assert refused.exit_code == 1 and "ReceiptError" in refused.output
    assert world.main() == world.base


def test_cli_verify_tree_refusal_exits_1_and_still_writes_the_receipt(world, tmp_path):
    runner = CliRunner()
    world.transport.pull["state"] = "closed"
    receipt_path = tmp_path / "receipt.json"
    blobs = tmp_path / "blobs"
    with loopback_api(world.transport) as (server, url):
        done = runner.invoke(
            app,
            [
                "intake",
                "verify-tree",
                "--receipt-out",
                str(receipt_path),
                "--blobs-out",
                str(blobs),
            ],
            env=_workflow_env(world, url),
        )
        assert done.exit_code == 1
        flat = " ".join(done.output.split())
        assert "intake verdict: REFUSED" in flat and "pr_not_open" in flat
        receipt = IntakeVerificationReceipt.model_validate_json(receipt_path.read_bytes())
        assert receipt.accepted is False and receipt.admitted_inventory == []
        assert [(e.stage, e.code) for e in receipt.errors] == [("pr_metadata", "pr_not_open")]
        assert not blobs.exists()

        # The pull request number is a bounded positive integer or the command does not run.
        seen = len(server.seen)
        # The option parser alone would read "7.0", " 7", "+7", "07" and "7_0" as an integer.
        for bad in (
            "0",
            "-1",
            "7; rm -rf /",
            "$(id)",
            "1e3",
            "7.0",
            " 7",
            "7 ",
            "+7",
            "07",
            "7_0",
            "0x7",
            "",
            "9999999999",
        ):
            env = {**_workflow_env(world, url), "FERMI_DESK_PR_NUMBER": bad}
            assert runner.invoke(app, ["intake", "verify-tree"], env=env).exit_code == 2, bad
        # A malformed base commit is a usage error too.
        env = {**_workflow_env(world, url), "GITHUB_SHA": "main"}
        assert runner.invoke(app, ["intake", "verify-tree"], env=env).exit_code == 2
        assert len(server.seen) == seen  # not one request was made for any of them
        # --blobs-out must not already hold files.
        blobs.mkdir()
        (blobs / "old.json").write_bytes(b"{}")
        done = runner.invoke(
            app, ["intake", "verify-tree", "--blobs-out", str(blobs)], env=_workflow_env(world, url)
        )
        assert done.exit_code == 2 and len(server.seen) == seen


def test_intake_commands_are_registered_and_lazily_imported():
    runner = CliRunner()
    assert "intake" in " ".join(runner.invoke(app, ["--help"]).output.split())
    group_help = " ".join(runner.invoke(app, ["intake", "--help"]).output.split())
    assert "verify-tree" in group_help and "import-receipt" in group_help
    verify_help = " ".join(runner.invoke(app, ["intake", "verify-tree", "--help"]).output.split())
    for option in ("--pr", "--base-sha", "--head-sha", "--receipt-out", "--signing-key-file"):
        assert option in verify_help
    import_help = " ".join(
        runner.invoke(app, ["intake", "import-receipt", "--help"]).output.split()
    )
    for option in ("--receipt", "--trust-root", "--blobs-dir", "--push", "--dry-run"):
        assert option in import_help
    # Importing the CLI (and so running `fermi-desk validate`) loads no intake module and
    # no signature or pairing library.
    probe = (
        "import sys, fermi_desk.cli; "
        "print(sorted(m for m in sys.modules "
        "if m.split('.')[0] in ('cryptography', 'pyblst', 'cffi') "
        "or m.startswith('fermi_desk.intake')))"
    )
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
