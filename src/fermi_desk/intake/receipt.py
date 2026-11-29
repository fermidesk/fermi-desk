"""Canonical intake verification receipts and their Ed25519 signatures
(docs/V0_3_SPEC.md Section 4.2, stages 6 and 7; SPEC.md Section 4.6).

A receipt records what the Git gate verified about one pull request: the upstream
repository, the base commit ``B`` and its tree, the head commit ``H`` and its tree, the
exact admitted blobs, the logical keys, the digests of the mission spec and assignment on
``main``, the JSON guard policy in force, the workflow run, and every stage disposition.

Canonical bytes are ``json.dumps(..., sort_keys=True, separators=(",", ":"))`` encoded as
UTF-8. Every string field is restricted to printable ASCII, so those bytes are also plain
ASCII and there is exactly one encoding of a given receipt.

Signing is offline and uses Ed25519. The signature covers a fixed domain tag followed by
the canonical bytes. The public key that verifies it (the *trust root*) is never read from
the bundle: the caller supplies it from somewhere else. A bundle names the key it was
signed with only as a SHA-256 key id, which must match the caller's trust root.

The workflow on ``main`` holds no secret, so the receipt it uploads is unsigned. The owner
re-runs the gate locally and signs the receipt it produces; only a signed, accepted receipt
can drive ``intake.importer``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError, model_validator

from fermi_desk import __version__
from fermi_desk.errors import FermiDeskError, KeyFileError, ReceiptError, ReceiptSignatureError
from fermi_desk.intake.artifact_validator import VERDICT_SCHEMA
from fermi_desk.intake.git_gate import GATE_STAGES, MODE_FILE, GateResult
from fermi_desk.intake.json_guard import (
    P0_JSON_GUARD_POLICY,
    parse_guarded_json,
    stream_validate_json_bytes,
)
from fermi_desk.intake.paths import MAX_FILE_BYTES_EXCLUSIVE, MAX_FILES
from fermi_desk.intake.schemas import (
    JS_SAFE_INTEGER_MAX,
    PROTOCOL_VERSION,
    AssignmentId,
    AttemptId,
    EnvelopePath,
    JobId,
    ProtocolVersion,
    RecordId,
    Sha256Hex,
    Tier,
    _Strict,
)

RECEIPT_SCHEMA_VERSION = "fermi-desk/v0.3/p0/intake-receipt/1"
BUNDLE_SCHEMA_VERSION = "fermi-desk/v0.3/p0/signed-intake-receipt/1"
SIGNATURE_ALGORITHM = "ed25519"
SIGNATURE_DOMAIN_TAG = b"fermi-desk/v0.3/p0/intake-receipt-signature\x00"
ED25519_KEY_BYTES = 32
ED25519_SIGNATURE_BYTES = 64
MAX_DETAIL_CHARS = 512

GitSha1 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
OwnerRepo = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
]
AsciiText = Annotated[str, StringConstraints(pattern=r"^[\x20-\x7e]{0,512}$")]
AsciiToken = Annotated[str, StringConstraints(pattern=r"^[\x21-\x7e]{1,256}$")]
StageName = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}(?::[a-z_]{1,32})?$")]
SignatureHex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{128}$")]
PositiveId = Annotated[int, Field(ge=1, le=JS_SAFE_INTEGER_MAX)]


def ascii_text(text: object, limit: int = MAX_DETAIL_CHARS) -> str:
    """Printable ASCII, bounded: how free text (possibly fork-influenced) enters a receipt."""
    raw = str(text).encode("ascii", "backslashreplace").decode("ascii")
    shown = "".join(ch if " " <= ch <= "~" else f"\\x{ord(ch):02x}" for ch in raw)
    return shown if len(shown) <= limit else shown[: limit - 3] + "..."


def canonical_json_bytes(document: object) -> bytes:
    """Deterministic JSON: sorted keys, no insignificant whitespace, strict UTF-8."""
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8", "strict")


# ---------------------------------------------------------------------- models
class AdmittedInventoryEntry(_Strict):
    """One admitted blob: where it goes, its Git identity and its raw SHA-256."""

    path: EnvelopePath
    mode: Literal["100644"]
    git_blob_oid: GitSha1
    size_bytes: int = Field(ge=0, lt=MAX_FILE_BYTES_EXCLUSIVE)
    raw_sha256: Sha256Hex


class StageDisposition(_Strict):
    stage: StageName
    status: Literal["pass", "fail", "skipped"]
    detail: AsciiText


class ReceiptFinding(_Strict):
    """One reason a pull request was refused."""

    stage: StageName
    code: AsciiToken
    path: AsciiText | None
    detail: AsciiText


def inventory_sha256(inventory: list[AdmittedInventoryEntry]) -> str:
    """SHA-256 of the canonical JSON of the admitted inventory, in its listed order."""
    return hashlib.sha256(
        canonical_json_bytes([entry.model_dump(mode="json") for entry in inventory])
    ).hexdigest()


_ACCEPTED_REQUIRED = (
    "head_repo_id",
    "base_tree_oid",
    "head_commit_sha",
    "head_tree_oid",
    "job_id",
    "attempt_id",
    "record_id",
    "tier",
    "spec_sha256",
)


class IntakeVerificationReceipt(_Strict):
    """What the gate verified about one pull request, and whether it was accepted.

    A refusal is a receipt too (``accepted=false``): the fields the gate did not reach are
    ``null`` and ``errors`` says why. An acceptance has every binding present, every stage
    ``pass`` and no error.
    """

    schema_version: Literal["fermi-desk/v0.3/p0/intake-receipt/1"]
    protocol_version: ProtocolVersion
    validator_version: AsciiToken
    upstream_repo_id: PositiveId
    upstream_owner_repo: OwnerRepo
    head_repo_id: PositiveId | None
    pr_number: int = Field(ge=1, le=999_999_999)
    base_commit_sha: GitSha1
    base_tree_oid: GitSha1 | None
    head_commit_sha: GitSha1 | None
    head_tree_oid: GitSha1 | None
    admitted_inventory: list[AdmittedInventoryEntry] = Field(max_length=MAX_FILES)
    inventory_sha256: Sha256Hex
    job_id: JobId | None
    attempt_id: AttemptId | None
    assignment_id: AssignmentId | None
    record_id: RecordId | None
    tier: Tier | None
    spec_sha256: Sha256Hex | None
    assignment_sha256: Sha256Hex | None
    json_policy_sha256: Sha256Hex
    workflow_path: AsciiToken | None
    workflow_run_id: PositiveId | None
    workflow_run_attempt: PositiveId | None
    event_name: AsciiToken
    stage_dispositions: list[StageDisposition] = Field(min_length=1, max_length=64)
    errors: list[ReceiptFinding] = Field(max_length=64)
    accepted: bool

    @model_validator(mode="after")
    def _checks(self) -> IntakeVerificationReceipt:
        paths = [entry.path.encode("ascii") for entry in self.admitted_inventory]
        if any(a >= b for a, b in pairwise(paths)):
            raise ReceiptError("admitted_inventory must be strictly sorted by path")
        if self.inventory_sha256 != inventory_sha256(self.admitted_inventory):
            raise ReceiptError("inventory_sha256 is not the digest of admitted_inventory")
        if [stage.stage for stage in self.stage_dispositions] != list(GATE_STAGES):
            raise ReceiptError("stage_dispositions must list every gate stage, in order")
        all_passed = all(stage.status == "pass" for stage in self.stage_dispositions)
        if not self.accepted:
            if all_passed and not self.errors:
                raise ReceiptError("a refusal must carry a failed stage or an error")
            return self
        missing = [name for name in _ACCEPTED_REQUIRED if getattr(self, name) is None]
        if missing:
            raise ReceiptError(f"an accepted receipt must bind {', '.join(missing)}")
        if not all_passed or self.errors:
            raise ReceiptError("an accepted receipt has every stage 'pass' and no error")
        if not self.admitted_inventory:
            raise ReceiptError("an accepted receipt admits at least one blob")
        witnessed = (self.assignment_id is not None, self.assignment_sha256 is not None)
        if witnessed != ((self.tier == "1_archival"),) * 2:
            raise ReceiptError(
                "assignment_id and assignment_sha256 are bound for a 1_archival receipt and "
                "null for a 0_compute one"
            )
        return self

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.model_dump(mode="json"))

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


class SignedIntakeReceipt(_Strict):
    """A receipt plus its detached Ed25519 signature. It carries no public key."""

    bundle_schema_version: Literal["fermi-desk/v0.3/p0/signed-intake-receipt/1"]
    signature_algorithm: Literal["ed25519"]
    signing_key_id: Sha256Hex  # SHA-256 of the 32 raw public-key bytes
    receipt_sha256: Sha256Hex  # SHA-256 of the receipt's canonical bytes
    signature: SignatureHex
    receipt: IntakeVerificationReceipt

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.model_dump(mode="json"))


# ------------------------------------------------------------------- building
def build_receipt(
    result: GateResult,
    *,
    event_name: str,
    workflow_path: str | None = None,
    workflow_run_id: int | None = None,
    workflow_run_attempt: int | None = None,
) -> IntakeVerificationReceipt:
    """The receipt for one gate run. Nothing is taken from the fork except through ``result``."""
    inventory = [
        AdmittedInventoryEntry(
            path=blob.path,
            mode=MODE_FILE,
            git_blob_oid=blob.git_blob_oid,
            size_bytes=blob.size_bytes,
            raw_sha256=blob.raw_sha256,
        )
        for blob in sorted(result.admitted, key=lambda blob: blob.path.encode("ascii"))
    ]
    if not result.accepted:
        # A refusal lists no admitted inventory: nothing from a refused PR is importable.
        inventory = []
    return IntakeVerificationReceipt(
        schema_version=RECEIPT_SCHEMA_VERSION,
        protocol_version=PROTOCOL_VERSION,
        validator_version=__version__,
        upstream_repo_id=result.upstream_repo_id,
        upstream_owner_repo=result.upstream_owner_repo,
        head_repo_id=result.head_repo_id,
        pr_number=result.pr_number,
        base_commit_sha=result.base_commit_sha,
        base_tree_oid=result.base_tree_oid,
        head_commit_sha=result.head_commit_sha,
        head_tree_oid=result.head_tree_oid,
        admitted_inventory=inventory,
        inventory_sha256=inventory_sha256(inventory),
        job_id=result.job_id,
        attempt_id=result.attempt_id,
        assignment_id=result.assignment_id,
        record_id=result.record_id,
        tier=result.tier,
        spec_sha256=result.spec_sha256,
        assignment_sha256=result.assignment_sha256,
        json_policy_sha256=P0_JSON_GUARD_POLICY.policy_sha256,
        workflow_path=workflow_path,
        workflow_run_id=workflow_run_id,
        workflow_run_attempt=workflow_run_attempt,
        event_name=event_name,
        stage_dispositions=[
            StageDisposition(stage=s.stage, status=s.status, detail=ascii_text(s.detail))
            for s in result.stages
        ],
        errors=[
            ReceiptFinding(
                stage=e.stage,
                code=ascii_text(e.code, 256).replace(" ", "_") or "error",
                path=None if e.path is None else ascii_text(e.path),
                detail=ascii_text(e.detail),
            )
            for e in result.errors[:64]
        ],
        accepted=result.accepted,
    )


# ----------------------------------------------------------------- Ed25519 keys
def _raw_key(value: object, what: str) -> bytes:
    if type(value) is not bytes or len(value) != ED25519_KEY_BYTES:
        raise ReceiptSignatureError(f"{what} must be exactly {ED25519_KEY_BYTES} raw bytes")
    return value


def parse_key_hex(text: str, what: str = "key") -> bytes:
    """A 32-byte Ed25519 key written as 64 lower-case hex characters (one line)."""
    stripped = text.strip() if type(text) is str else ""
    if len(stripped) != 2 * ED25519_KEY_BYTES or any(c not in "0123456789abcdef" for c in stripped):
        raise ReceiptSignatureError(f"{what} must be 64 lower-case hex characters")
    return bytes.fromhex(stripped)


def key_id(public_key: bytes) -> str:
    """The SHA-256 of the raw public key: how a bundle names the key that signed it."""
    return hashlib.sha256(_raw_key(public_key, "public key")).hexdigest()


def generate_signing_key() -> tuple[bytes, bytes]:
    """A fresh ``(private seed, public key)`` pair, 32 raw bytes each."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
    )

    private = Ed25519PrivateKey.generate()
    seed = private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return seed, private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def public_key_of(private_seed: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    private = Ed25519PrivateKey.from_private_bytes(_raw_key(private_seed, "private seed"))
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


# ------------------------------------------------------------ sign and verify
def sign_receipt(receipt: IntakeVerificationReceipt, private_seed: bytes) -> SignedIntakeReceipt:
    """Sign ``domain tag || canonical receipt bytes`` with an Ed25519 private seed."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not isinstance(receipt, IntakeVerificationReceipt):
        raise ReceiptError("only an IntakeVerificationReceipt can be signed")
    private = Ed25519PrivateKey.from_private_bytes(_raw_key(private_seed, "private seed"))
    canonical = receipt.canonical_bytes()
    signature = private.sign(SIGNATURE_DOMAIN_TAG + canonical)
    return SignedIntakeReceipt(
        bundle_schema_version=BUNDLE_SCHEMA_VERSION,
        signature_algorithm=SIGNATURE_ALGORITHM,
        signing_key_id=key_id(public_key_of(private_seed)),
        receipt_sha256=hashlib.sha256(canonical).hexdigest(),
        signature=signature.hex(),
        receipt=receipt,
    )


def parse_signed_receipt(bundle_bytes: bytes) -> SignedIntakeReceipt:
    """Guard and strictly parse a bundle. This establishes structure only, not trust."""
    if type(bundle_bytes) is not bytes:
        raise ReceiptError("a receipt bundle must be bytes")
    try:
        stream_validate_json_bytes(bundle_bytes, P0_JSON_GUARD_POLICY)
        return SignedIntakeReceipt.model_validate_json(bundle_bytes)
    except ReceiptError:
        raise
    except (FermiDeskError, ValidationError) as exc:
        raise ReceiptError(f"malformed receipt bundle: {ascii_text(exc, 300)}") from None


def verify_signed_receipt(
    bundle_bytes: bytes, trusted_public_key: bytes
) -> IntakeVerificationReceipt:
    """Return the receipt only if its signature verifies under the external trust root.

    The verified message is rebuilt from the parsed receipt (its canonical bytes), so what
    is trusted afterwards is exactly what was signed, however the bundle was spelled.
    """
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    trusted = _raw_key(trusted_public_key, "trust-root public key")
    bundle = parse_signed_receipt(bundle_bytes)
    canonical = bundle.receipt.canonical_bytes()
    if not hmac.compare_digest(hashlib.sha256(canonical).hexdigest(), bundle.receipt_sha256):
        raise ReceiptError("receipt_sha256 is not the digest of the receipt's canonical bytes")
    if not hmac.compare_digest(key_id(trusted), bundle.signing_key_id):
        raise ReceiptSignatureError(
            "the bundle was signed by a key that is not the trust root "
            f"(bundle key id {bundle.signing_key_id[:16]}..., trust root {key_id(trusted)[:16]}...)"
        )
    signature = bytes.fromhex(bundle.signature)
    if len(signature) != ED25519_SIGNATURE_BYTES:
        raise ReceiptSignatureError("an Ed25519 signature is exactly 64 bytes")
    try:
        Ed25519PublicKey.from_public_bytes(trusted).verify(
            signature, SIGNATURE_DOMAIN_TAG + canonical
        )
    except InvalidSignature:
        raise ReceiptSignatureError(
            "the Ed25519 signature does not verify under the trust root"
        ) from None
    except ValueError as exc:
        raise ReceiptSignatureError(f"unusable trust-root key: {ascii_text(exc, 120)}") from None
    return bundle.receipt


# ===================================================== key files and the pinned trust root
DEFAULT_TRUST_ROOT_PATH = "data/intake/trust_root.pub"
PUBLIC_KEY_PREFIX = "ed25519:"
_HEX_DIGITS = frozenset("0123456789abcdef")


def format_public_key(public_key: bytes) -> str:
    """The trust-root file format: one line, ``ed25519:<64 lower-case hex>`` plus a newline."""
    return f"{PUBLIC_KEY_PREFIX}{_raw_key(public_key, 'public key').hex()}\n"


def parse_public_key_text(text: object, what: str = "public key") -> bytes:
    """Parse a verifying-key file: ``ed25519:<64 hex>`` on a single line.

    A bare line of 64 lower-case hex characters (the v0.3.0b format) is still accepted.
    Anything else, including a second line, an upper-case digit or surrounding text, is
    refused: there is exactly one way to write a given key.
    """
    if type(text) is not str:
        raise ReceiptSignatureError(f"{what} must be text")
    line = text[:-1] if text.endswith("\n") else text
    if line.endswith("\r"):
        line = line[:-1]
    body = line.removeprefix(PUBLIC_KEY_PREFIX)
    if len(body) != 2 * ED25519_KEY_BYTES or not set(body) <= _HEX_DIGITS:
        raise ReceiptSignatureError(
            f"{what} must be a single line '{PUBLIC_KEY_PREFIX}<64 lower-case hex characters>'"
        )
    return bytes.fromhex(body)


def read_public_key_file(path: Path, what: str = "verifying key") -> bytes:
    """Read a verifying-key file, failing closed with a clear reason when it is absent."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise KeyFileError(
            f"the {what} file {Path(path).as_posix()} does not exist: no trust root is pinned "
            "yet. Generate a key pair with `fermi-desk intake keygen`, commit only the public "
            f"key at {DEFAULT_TRUST_ROOT_PATH}, or pass --verifying-key explicitly"
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise KeyFileError(f"cannot read the {what} file {Path(path).as_posix()}: {exc}") from exc
    return parse_public_key_text(text, what)


def git_worktree_of(path: Path) -> Path | None:
    """The Git work tree (or repository) that contains ``path``, if any.

    Walks up from the resolved path looking for a ``.git`` entry (a directory, or the
    file a linked work tree or submodule has) or a bare repository layout. Used to refuse
    writing a private key anywhere Git could pick it up.
    """
    resolved = Path(path).resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
        if (candidate / "HEAD").is_file() and (candidate / "objects").is_dir():
            return candidate  # inside a bare repository or a .git directory
    return None


def write_keypair_files(private_out: Path, public_out: Path) -> bytes:
    """Generate an Ed25519 key pair and write both files; return the public key.

    The private seed is written as 64 lower-case hex characters plus a newline, readable by
    its owner only where the platform supports it. It is refused inside any Git work tree
    or repository, and neither file is ever overwritten. The public key is written in the
    trust-root format (``format_public_key``).
    """
    private_out, public_out = Path(private_out), Path(public_out)
    inside = git_worktree_of(private_out.resolve().parent)
    if inside is not None:
        raise KeyFileError(
            f"refusing to write a private key inside the Git repository at {inside.as_posix()}: "
            "choose a --private-out path outside every work tree"
        )
    if private_out.resolve() == public_out.resolve():
        raise KeyFileError("--private-out and --public-out must be different files")
    for path, label in ((private_out, "--private-out"), (public_out, "--public-out")):
        if path.exists() or path.is_symlink():
            raise KeyFileError(f"{label} {path.as_posix()} already exists; nothing was written")
        if not path.resolve().parent.is_dir():
            raise KeyFileError(f"{label}: the directory of {path.as_posix()} does not exist")
    seed, public = generate_signing_key()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(private_out, flags, 0o600)
        try:
            os.write(fd, (seed.hex() + "\n").encode("ascii"))
        finally:
            os.close(fd)
        fd = os.open(public_out, flags, 0o644)
        try:
            os.write(fd, format_public_key(public).encode("ascii"))
        finally:
            os.close(fd)
    except OSError as exc:
        raise KeyFileError(f"could not write the key files: {exc}") from exc
    return public


# ============================================ verifier admission receipt (v0.3.0-P7)
VERIFIER_RECEIPT_SCHEMA_VERSION = "fermi-desk/v0.3/p1/verifier-admission-receipt/1"
VERIFIER_BUNDLE_SCHEMA_VERSION = "fermi-desk/v0.3/p1/signed-verifier-admission/1"
# A distinct domain tag: a signature over a pull-request intake receipt can never be
# replayed as a verifier admission, or the reverse.
VERIFIER_SIGNATURE_DOMAIN_TAG = b"fermi-desk/v0.3/p1/verifier-admission-signature\x00"
OperatorLogin = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")]


class VerifierAdmissionReceipt(_Strict):
    """What a maintainer verified about one verifier-authored ledger record.

    Binds the base commit ``B`` and its tree, the exact admitted blobs, the tree that
    results from adding them to ``B``, the record and the record it is about, the mission
    digests on ``B``, the JSON guard policy and every admission stage. There is no pull
    request and no fork head: the record is authored and admitted by the maintainer.
    """

    schema_version: Literal["fermi-desk/v0.3/p1/verifier-admission-receipt/1"]
    protocol_version: ProtocolVersion
    validator_version: AsciiToken
    base_commit_sha: GitSha1
    base_tree_oid: GitSha1
    result_tree_oid: GitSha1
    admitted_inventory: list[AdmittedInventoryEntry] = Field(min_length=1, max_length=MAX_FILES)
    inventory_sha256: Sha256Hex
    record_id: RecordId
    job_id: JobId
    attempt_id: AttemptId
    tier: Tier
    operator: OperatorLogin
    subject_record_id: RecordId
    supersedes_record_id: RecordId | None
    spec_sha256: Sha256Hex
    assignment_sha256: Sha256Hex | None
    execution_status: AsciiToken
    scientific_outcome: AsciiToken
    evidence_status: AsciiToken
    closes_job: bool
    audit_classification: AsciiToken | None
    n_cones_audited: int | None = Field(ge=0, le=64)
    n_cones_assigned: int | None = Field(ge=1, le=64)
    json_policy_sha256: Sha256Hex
    stage_dispositions: list[StageDisposition] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _checks(self) -> VerifierAdmissionReceipt:
        paths = [entry.path.encode("ascii") for entry in self.admitted_inventory]
        if any(a >= b for a, b in pairwise(paths)):
            raise ReceiptError("admitted_inventory must be strictly sorted by path")
        if self.inventory_sha256 != inventory_sha256(self.admitted_inventory):
            raise ReceiptError("inventory_sha256 is not the digest of admitted_inventory")
        if not all(stage.status == "pass" for stage in self.stage_dispositions):
            raise ReceiptError("a verifier admission receipt has every stage 'pass'")
        return self

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.model_dump(mode="json"))

    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()


class SignedVerifierAdmission(_Strict):
    """A verifier admission receipt plus its detached Ed25519 signature (no public key)."""

    bundle_schema_version: Literal["fermi-desk/v0.3/p1/signed-verifier-admission/1"]
    signature_algorithm: Literal["ed25519"]
    signing_key_id: Sha256Hex
    receipt_sha256: Sha256Hex
    signature: SignatureHex
    receipt: VerifierAdmissionReceipt

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.model_dump(mode="json"))


def sign_verifier_admission(
    receipt: VerifierAdmissionReceipt, private_seed: bytes
) -> SignedVerifierAdmission:
    """Sign ``verifier domain tag || canonical receipt bytes`` with an Ed25519 seed."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not isinstance(receipt, VerifierAdmissionReceipt):
        raise ReceiptError("only a VerifierAdmissionReceipt can be signed here")
    private = Ed25519PrivateKey.from_private_bytes(_raw_key(private_seed, "private seed"))
    canonical = receipt.canonical_bytes()
    return SignedVerifierAdmission(
        bundle_schema_version=VERIFIER_BUNDLE_SCHEMA_VERSION,
        signature_algorithm=SIGNATURE_ALGORITHM,
        signing_key_id=key_id(public_key_of(private_seed)),
        receipt_sha256=hashlib.sha256(canonical).hexdigest(),
        signature=private.sign(VERIFIER_SIGNATURE_DOMAIN_TAG + canonical).hex(),
        receipt=receipt,
    )


def verify_signed_verifier_admission(
    bundle_bytes: bytes, trusted_public_key: bytes
) -> VerifierAdmissionReceipt:
    """Return the receipt only if its signature verifies under the external trust root."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    trusted = _raw_key(trusted_public_key, "trust-root public key")
    if type(bundle_bytes) is not bytes:
        raise ReceiptError("a receipt bundle must be bytes")
    try:
        stream_validate_json_bytes(bundle_bytes, P0_JSON_GUARD_POLICY)
        bundle = SignedVerifierAdmission.model_validate_json(bundle_bytes)
    except ReceiptError:
        raise
    except (FermiDeskError, ValidationError) as exc:
        raise ReceiptError(f"malformed receipt bundle: {ascii_text(exc, 300)}") from None
    canonical = bundle.receipt.canonical_bytes()
    if not hmac.compare_digest(hashlib.sha256(canonical).hexdigest(), bundle.receipt_sha256):
        raise ReceiptError("receipt_sha256 is not the digest of the receipt's canonical bytes")
    if not hmac.compare_digest(key_id(trusted), bundle.signing_key_id):
        raise ReceiptSignatureError(
            "the admission was signed by a key that is not the trust root "
            f"(bundle key id {bundle.signing_key_id[:16]}..., trust root {key_id(trusted)[:16]}...)"
        )
    try:
        Ed25519PublicKey.from_public_bytes(trusted).verify(
            bytes.fromhex(bundle.signature), VERIFIER_SIGNATURE_DOMAIN_TAG + canonical
        )
    except InvalidSignature:
        raise ReceiptSignatureError(
            "the Ed25519 signature does not verify under the trust root"
        ) from None
    except ValueError as exc:
        raise ReceiptSignatureError(f"unusable trust-root key: {ascii_text(exc, 120)}") from None
    return bundle.receipt


# ================================ isolated validation: proof of consumption (stage 6)
def confirm_consumption(receipt_bytes: bytes, verdict_bytes: bytes) -> str:
    """Require an isolated validator run to have consumed exactly the admitted blobs.

    ``receipt_bytes`` is the gate's (unsigned) receipt; ``verdict_bytes`` is the JSON that
    ``fermi-desk validate --artifact-only --json`` printed inside the no-egress container
    over the admitted blobs. Acceptance requires: an accepted receipt; a ``pass`` verdict
    under the same JSON guard policy; every file consumed by a typed validator; and the
    same paths with the same raw SHA-256 digests on both sides, for the same record.
    Returns a one-line summary; raises ``ReceiptError`` otherwise.
    """
    if type(receipt_bytes) is not bytes or type(verdict_bytes) is not bytes:
        raise ReceiptError("the receipt and the verdict must be bytes")
    try:
        stream_validate_json_bytes(receipt_bytes, P0_JSON_GUARD_POLICY)
        receipt = IntakeVerificationReceipt.model_validate_json(receipt_bytes)
        verdict = parse_guarded_json(verdict_bytes)
    except ReceiptError:
        raise
    except (FermiDeskError, ValidationError) as exc:
        raise ReceiptError(f"malformed receipt or verdict: {ascii_text(exc, 300)}") from None
    if not receipt.accepted:
        raise ReceiptError("the receipt records a refusal: there is nothing to confirm")
    if type(verdict) is not dict or verdict.get("schema") != VERDICT_SCHEMA:
        raise ReceiptError("the verdict is not a fermi-desk artifact verdict")
    if verdict.get("verdict") != "pass":
        raise ReceiptError("the isolated validator did not pass the admitted blobs")
    if verdict.get("json_guard_policy_sha256") != receipt.json_policy_sha256:
        raise ReceiptError("the isolated validator ran under a different JSON guard policy")
    rows = verdict.get("sha256_inventory")
    if type(rows) is not list or not all(type(row) is dict for row in rows):
        raise ReceiptError("the verdict carries no inventory")
    unconsumed = [row.get("path") for row in rows if row.get("consumed_by") is None]
    if unconsumed:
        raise ReceiptError(f"unconsumed blob(s): {ascii_text(unconsumed, 200)}")
    seen = {row.get("path"): row.get("sha256") for row in rows}
    admitted = {entry.path: entry.raw_sha256 for entry in receipt.admitted_inventory}
    if seen != admitted or len(rows) != len(admitted):
        raise ReceiptError(
            "the isolated validator did not see exactly the admitted blobs "
            f"(missing {ascii_text(sorted(set(admitted) - set(seen)), 160)}, unexpected "
            f"{ascii_text(sorted(set(map(str, seen)) - set(admitted)), 160)})"
        )
    if verdict.get("n_consumed") != len(admitted) or verdict.get("n_files") != len(admitted):
        raise ReceiptError("the verdict's file counts do not match the admitted inventory")
    for name in ("record_id", "job_id", "attempt_id"):
        if verdict.get(name) != getattr(receipt, name):
            raise ReceiptError(f"the verdict's {name} is not the receipt's")
    return (
        f"{len(admitted)} blob(s) of record {receipt.record_id} consumed by the isolated "
        f"validator (verdict pass, policy {receipt.json_policy_sha256[:16]}...)"
    )
