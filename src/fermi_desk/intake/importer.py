"""Clean local exact-tree importer (docs/V0_3_SPEC.md Section 4.2, stage 7; SPEC.md Sec. 4.6).

Turns a signed, accepted intake receipt plus the admitted blobs into one single-parent
commit on top of the base commit ``B`` whose tree is exactly the validated head tree, and
(optionally) publishes it to ``main`` with a non-force push. The fork's commits are never
fetched and never become ancestors of ``main``.

Everything Git does here happens in a private, disposable bare repository with the user's
and the system's Git configuration switched off: no hooks, no filters, no CRLF
conversion, no LFS, no replace refs, no submodule recursion, and a private index file.

Steps, in this order; any failure stops the import and nothing is published:

1. verify the Ed25519 signature against the external trust root; require ``accepted``;
   re-check the JSON guard policy digest and every blob's size, raw SHA-256 and Git OID
   against the signed inventory;
2. re-run the offline envelope validator over exactly those bytes;
3. ``git read-tree B`` into a private index, ``git hash-object -w --no-filters --stdin``
   each blob, ``git update-index -z --index-info`` each at mode ``100644``,
   ``git write-tree`` -> ``T``;
4. require ``T == receipt.head_tree_oid``;
5. ``git commit-tree T -p B`` -> ``I``; require ``I``'s only parent to be ``B`` and
   ``I^{tree} == T``;
6. require the remote ``refs/heads/main`` to still be ``B``; unless ``dry_run``, publish
   with ``git push <remote> I:refs/heads/main`` (no force). If ``main`` has moved, raise
   ``StaleBaseError``: the submission must be re-validated against the new base.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from fermi_desk.errors import (
    ExactTreeImportError,
    ReceiptError,
    StaleBaseError,
    TreeMismatchError,
)
from fermi_desk.intake.artifact_validator import EnvelopeEntry, validate_envelope
from fermi_desk.intake.drand import parse_utc_timestamp_ns
from fermi_desk.intake.git_gate import MODE_FILE, git_blob_oid
from fermi_desk.intake.json_guard import P0_JSON_GUARD_POLICY
from fermi_desk.intake.receipt import (
    IntakeVerificationReceipt,
    ascii_text,
    verify_signed_receipt,
)

TARGET_REF = "refs/heads/main"
BASE_TRACKING_REF = "refs/intake/base"
MIN_GIT_VERSION = (2, 32)  # GIT_CONFIG_GLOBAL

_SHA1_RE = re.compile(r"[0-9a-f]{40}")
_IDENTITY_RE = re.compile(r"[\x20-\x7e]{1,128}")
_HELPER_RE = re.compile(r"[A-Za-z0-9._/:\\ -]{1,200}")


@dataclass(frozen=True)
class GitIdentity:
    """Who the import commit is authored and committed by (the owner running the import)."""

    name: str
    email: str

    def __post_init__(self) -> None:
        for label, value in (("name", self.name), ("email", self.email)):
            if (
                type(value) is not str
                or _IDENTITY_RE.fullmatch(value) is None
                or value != value.strip()
                or any(ch in value for ch in "<>")
            ):
                raise ExactTreeImportError(f"commit identity {label} is not a plain ASCII line")
        if "@" not in self.email:
            raise ExactTreeImportError("commit identity email must contain '@'")


@dataclass(frozen=True)
class ImportResult:
    """The outcome of one import. ``published`` is true only after a successful push."""

    import_commit: str  # I
    tree: str  # T
    base_commit: str  # B
    source_head: str  # H (recorded in the message only; never fetched)
    receipt_sha256: str
    record_id: str
    remote: str
    target_ref: str
    dry_run: bool
    published: bool
    commit_message: str
    repository: str | None  # the kept bare repository holding I, when work_dir was given


# ------------------------------------------------------------------ clean git
class _CleanGit:
    """Runs ``git`` against one private bare repository with all ambient configuration off."""

    def __init__(
        self,
        scratch: Path,
        *,
        executable: str,
        identity: GitIdentity,
        commit_date: str | None,
        credential_helper: str | None,
        timeout_s: float,
    ) -> None:
        self.scratch = scratch
        self.git_dir = scratch / "repo.git"
        self.executable = executable
        self.timeout_s = timeout_s
        hooks = scratch / "no-hooks"
        self.template = scratch / "no-template"
        for directory in (hooks, self.template):
            directory.mkdir()
        # Start from the caller's environment minus every GIT_* variable (GIT_DIR,
        # GIT_WORK_TREE, GIT_CONFIG_COUNT, GIT_SSH_COMMAND, alternates, ...).
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_ATTR_NOSYSTEM="1",
            GIT_NO_REPLACE_OBJECTS="1",
            GIT_TERMINAL_PROMPT="0",
            GIT_OPTIONAL_LOCKS="0",
            GIT_INDEX_FILE=str(scratch / "index"),
            GIT_AUTHOR_NAME=identity.name,
            GIT_AUTHOR_EMAIL=identity.email,
            GIT_COMMITTER_NAME=identity.name,
            GIT_COMMITTER_EMAIL=identity.email,
            LC_ALL="C",
        )
        if commit_date is not None:
            epoch = parse_utc_timestamp_ns(commit_date) // 1_000_000_000
            env.update(GIT_AUTHOR_DATE=f"{epoch} +0000", GIT_COMMITTER_DATE=f"{epoch} +0000")
        self.env = env
        self.config = [
            f"core.hooksPath={hooks}",
            "core.autocrlf=false",
            "core.safecrlf=false",
            "core.fsmonitor=false",
            f"core.attributesFile={os.devnull}",
            "filter.lfs.smudge=",
            "filter.lfs.clean=",
            "filter.lfs.process=",
            "filter.lfs.required=false",
            "submodule.recurse=false",
            "fetch.recurseSubmodules=false",
            "push.recurseSubmodules=no",
            "protocol.ext.allow=never",
            "commit.gpgsign=false",
            "gc.auto=0",
            "maintenance.auto=false",
            "init.defaultBranch=main",
            "advice.detachedHead=false",
        ]
        self.network_config = (
            [] if credential_helper is None else [f"credential.helper={credential_helper}"]
        )

    def _command(self, args: tuple[str, ...], *, network: bool, in_repo: bool) -> list[str]:
        command = [self.executable]
        for item in self.config + (self.network_config if network else []):
            command += ["-c", item]
        command.append("--literal-pathspecs")
        if in_repo:
            command.append(f"--git-dir={self.git_dir}")
        return command + list(args)

    def run(
        self,
        *args: str,
        stdin: bytes | None = None,
        network: bool = False,
        in_repo: bool = True,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        try:
            done = subprocess.run(
                self._command(args, network=network, in_repo=in_repo),
                input=stdin,
                stdin=subprocess.DEVNULL if stdin is None else None,
                capture_output=True,
                env=self.env,
                cwd=self.scratch,
                timeout=self.timeout_s,
                check=False,
            )
        except FileNotFoundError:
            raise ExactTreeImportError(f"git executable {self.executable!r} not found") from None
        except subprocess.TimeoutExpired:
            raise ExactTreeImportError(f"git {args[0]} timed out") from None
        if check and done.returncode != 0:
            raise ExactTreeImportError(
                f"git {args[0]} failed ({done.returncode}): "
                + ascii_text(done.stderr.decode("utf-8", "replace").strip(), 400)
            )
        return done

    def text(self, *args: str, **kwargs) -> str:
        return self.run(*args, **kwargs).stdout.decode("ascii", "replace").strip()

    def oid(self, *args: str, **kwargs) -> str:
        value = self.text(*args, **kwargs)
        if _SHA1_RE.fullmatch(value) is None:
            raise ExactTreeImportError(f"git {args[0]} did not return one object id")
        return value

    def check_version(self) -> None:
        text = self.text("--version", in_repo=False)
        match = re.search(r"(\d+)\.(\d+)", text)
        if match is None or (int(match.group(1)), int(match.group(2))) < MIN_GIT_VERSION:
            raise ExactTreeImportError(
                f"git >= {MIN_GIT_VERSION[0]}.{MIN_GIT_VERSION[1]} is required, found "
                + ascii_text(text, 80)
            )

    def remote_main(self, remote: str) -> str:
        """The remote's current ``refs/heads/main`` commit id."""
        out = self.text("ls-remote", "--refs", remote, TARGET_REF, network=True)
        rows = [line.split("\t") for line in out.splitlines() if line]
        if len(rows) != 1 or len(rows[0]) != 2 or rows[0][1] != TARGET_REF:
            raise ExactTreeImportError(f"the remote has no unique {TARGET_REF}")
        if _SHA1_RE.fullmatch(rows[0][0]) is None:
            raise ExactTreeImportError(f"the remote returned a malformed id for {TARGET_REF}")
        return rows[0][0]


# ------------------------------------------------------------------ pure checks
def verify_admitted_blobs(
    receipt: IntakeVerificationReceipt, blobs: Mapping[str, bytes]
) -> dict[str, bytes]:
    """The blobs, keyed by path, each proven to be the one the signed inventory names."""
    wanted = {entry.path: entry for entry in receipt.admitted_inventory}
    if set(blobs) != set(wanted):
        extra = sorted(set(blobs) - set(wanted))
        missing = sorted(set(wanted) - set(blobs))
        raise ReceiptError(
            "the supplied blobs are not exactly the signed inventory "
            f"(missing {ascii_text(missing, 200)}, unexpected {ascii_text(extra, 200)})"
        )
    verified: dict[str, bytes] = {}
    for path, entry in wanted.items():
        data = blobs[path]
        if type(data) is not bytes:
            raise ReceiptError(f"{path}: blob data must be bytes")
        if entry.mode != MODE_FILE:
            raise ReceiptError(f"{path}: only mode {MODE_FILE} can be imported")
        if len(data) != entry.size_bytes:
            raise ReceiptError(f"{path}: {len(data)} bytes, the receipt signed {entry.size_bytes}")
        if hashlib.sha256(data).hexdigest() != entry.raw_sha256:
            raise ReceiptError(f"{path}: the raw SHA-256 is not the one the receipt signed")
        if git_blob_oid(data) != entry.git_blob_oid:
            raise ReceiptError(f"{path}: the Git blob OID is not the one the receipt signed")
        verified[path] = data
    return verified


def _revalidate(receipt: IntakeVerificationReceipt, blobs: Mapping[str, bytes]) -> None:
    """Step 2: the offline validator again, over the exact admitted bytes."""
    directories: set[str] = set()
    for path in blobs:
        parts = path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    entries = [EnvelopeEntry(directory, "dir") for directory in sorted(directories)]
    entries += [EnvelopeEntry(path, "file", len(raw)) for path, raw in sorted(blobs.items())]
    verdict = validate_envelope(entries, blobs.__getitem__, root=f"receipt:{receipt.record_id}")
    if not verdict.ok:
        reasons = "; ".join(f"{e.stage}/{e.code}" for e in verdict.errors[:6])
        raise ReceiptError(f"the admitted blobs no longer validate offline: {reasons}")
    for name in (
        "job_id",
        "attempt_id",
        "record_id",
        "tier",
        "spec_sha256",
        "assignment_sha256",
        "assignment_id",
    ):
        if verdict.summary.get(name) != getattr(receipt, name):
            raise ReceiptError(f"the receipt's {name} is not what the admitted blobs declare")


def import_commit_message(receipt: IntakeVerificationReceipt, receipt_sha256: str) -> str:
    """The structured provenance message of the import commit."""
    return (
        f"intake: import Data-Lane record {receipt.record_id} from PR #{receipt.pr_number}\n"
        "\n"
        "Exact-tree import of a validated Data-Lane envelope (docs/V0_3_SPEC.md Section 4.2,\n"
        "stage 7). This commit's tree is the validated head tree; its only parent is the\n"
        "validation base. The fork's commit history is not imported.\n"
        "\n"
        f"PR: #{receipt.pr_number}\n"
        f"Source-Head: {receipt.head_commit_sha}\n"
        f"Source-Head-Tree: {receipt.head_tree_oid}\n"
        f"Base: {receipt.base_commit_sha}\n"
        f"Receipt-SHA256: {receipt_sha256}\n"
        f"Record-ID: {receipt.record_id}\n"
        f"Job-ID: {receipt.job_id}\n"
        f"Attempt-ID: {receipt.attempt_id}\n"
        f"Upstream-Repo-ID: {receipt.upstream_repo_id}\n"
        f"Head-Repo-ID: {receipt.head_repo_id}\n"
    )


# ------------------------------------------------------------------ entry point
def import_signed_receipt(
    bundle_bytes: bytes,
    *,
    trusted_public_key: bytes,
    blobs: Mapping[str, bytes],
    remote: str,
    identity: GitIdentity,
    dry_run: bool = True,
    commit_date: str | None = None,
    work_dir: Path | str | None = None,
    credential_helper: str | None = None,
    git_executable: str = "git",
    timeout_s: float = 300.0,
) -> ImportResult:
    """Build (and, unless ``dry_run``, publish) the exact-tree import commit for a receipt.

    ``remote`` is the upstream repository: a URL or a local path. ``blobs`` maps each
    admitted path to its bytes. ``commit_date`` (UTC, ``YYYY-MM-DDTHH:MM:SSZ``) fixes the
    commit timestamps, which makes ``I`` reproducible. With ``work_dir`` (an empty or
    missing directory) the private bare repository is kept there after the call, so that a
    dry run's commit can be inspected; otherwise it is deleted.
    """
    # 1. Signature, acceptance, policy digest, and every blob against the signed inventory.
    receipt = verify_signed_receipt(bundle_bytes, trusted_public_key)
    if not receipt.accepted:
        raise ReceiptError("the receipt records a refusal: there is nothing to import")
    if receipt.json_policy_sha256 != P0_JSON_GUARD_POLICY.policy_sha256:
        raise ReceiptError(
            "the receipt was produced under a different JSON guard policy: re-validate"
        )
    verified = verify_admitted_blobs(receipt, blobs)
    receipt_sha256 = receipt.sha256()
    # 2. The offline envelope validator, again.
    _revalidate(receipt, verified)

    if type(remote) is not str or not remote or remote.startswith("-") or "\n" in remote:
        raise ExactTreeImportError("remote must be a repository URL or path")
    if not isinstance(identity, GitIdentity):
        raise ExactTreeImportError("identity must be a GitIdentity")
    if credential_helper is not None and (
        type(credential_helper) is not str or _HELPER_RE.fullmatch(credential_helper) is None
    ):
        raise ExactTreeImportError("credential_helper must be a plain helper name or path")
    base, head_tree = receipt.base_commit_sha, receipt.head_tree_oid

    def build(scratch: Path) -> ImportResult:
        git = _CleanGit(
            scratch,
            executable=git_executable,
            identity=identity,
            commit_date=commit_date,
            credential_helper=credential_helper,
            timeout_s=timeout_s,
        )
        git.check_version()
        git.run(
            "init",
            "--bare",
            "--quiet",
            f"--template={git.template}",
            str(git.git_dir),
            in_repo=False,
        )
        # Only main is fetched. The pull request head is never requested from anywhere.
        git.run(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            remote,
            f"+{TARGET_REF}:{BASE_TRACKING_REF}",
            network=True,
        )
        tip = git.oid("rev-parse", "--verify", f"{BASE_TRACKING_REF}^{{commit}}")
        if tip != base:
            raise StaleBaseError(
                f"main is at {tip}, not the base {base} the receipt was verified against: "
                "re-validate the submission against the new base"
            )
        if git.oid("rev-parse", "--verify", f"{base}^{{tree}}") != receipt.base_tree_oid:
            raise TreeMismatchError("the base commit's tree is not the receipt's base_tree_oid")

        # 3. Private index: base tree, plus each admitted blob at mode 100644.
        git.run("read-tree", base)
        taken = git.run("ls-files", "-z", "--", *sorted(verified)).stdout
        attempt_root = f"artifacts/{receipt.job_id}/{receipt.attempt_id}"
        taken += git.run("ls-files", "-z", "--", attempt_root).stdout
        if taken:
            raise ExactTreeImportError(
                "a logical key of this submission already exists on main: "
                + ascii_text(taken.split(b"\x00")[0].decode("utf-8", "replace"), 200)
            )
        index_info = bytearray()
        for path in sorted(verified):
            entry = next(e for e in receipt.admitted_inventory if e.path == path)
            written = git.oid("hash-object", "-w", "--no-filters", "--stdin", stdin=verified[path])
            if written != entry.git_blob_oid:
                raise TreeMismatchError(f"{path}: git stored blob {written}, not the signed OID")
            index_info += f"{MODE_FILE} {written}\t{path}".encode("ascii") + b"\x00"
        git.run("update-index", "-z", "--index-info", stdin=bytes(index_info))
        tree = git.oid("write-tree")

        # 4. The rebuilt tree is the signed head tree, or nothing happens.
        if tree != head_tree:
            raise TreeMismatchError(
                f"the base tree plus the admitted blobs is tree {tree}, not the signed head "
                f"tree {head_tree}"
            )

        # 5. One commit, one parent.
        message = import_commit_message(receipt, receipt_sha256)
        commit = git.oid("commit-tree", tree, "-p", base, "-F", "-", stdin=message.encode("ascii"))
        parents = git.text("rev-parse", f"{commit}^@").split()
        if parents != [base]:
            raise ExactTreeImportError(f"the import commit's parents are {parents}, not [{base}]")
        if git.oid("rev-parse", "--verify", f"{commit}^{{tree}}") != tree:
            raise TreeMismatchError("the import commit's tree is not the rebuilt tree")
        # Every admitted path is a 100644 blob with the signed OID in the commit. The blob
        # objects are content-addressed and were written from the verified bytes above.
        listed = git.run("ls-tree", "-r", "-z", commit, "--", *sorted(verified)).stdout
        in_commit: dict[str, list[str]] = {}
        for record in listed.split(b"\x00"):
            if record:
                meta, _, path = record.partition(b"\t")
                in_commit[path.decode("ascii")] = meta.decode("ascii").split()
        for entry in receipt.admitted_inventory:
            if in_commit.get(entry.path) != [MODE_FILE, "blob", entry.git_blob_oid]:
                raise TreeMismatchError(
                    f"{entry.path}: the import commit does not hold the admitted blob at "
                    f"mode {MODE_FILE}"
                )

        # 6. Publication, only onto an unmoved main, never forced.
        tip = git.remote_main(remote)
        if tip != base:
            raise StaleBaseError(
                f"main moved to {tip} while the import was being built: re-validate the "
                "submission against the new base"
            )
        published = False
        if not dry_run:
            pushed = git.run(
                "push",
                "--quiet",
                "--no-recurse-submodules",
                remote,
                f"{commit}:{TARGET_REF}",
                network=True,
                check=False,
            )
            tip = git.remote_main(remote)
            if pushed.returncode != 0:
                if tip not in (base, commit):
                    raise StaleBaseError(
                        f"the push was refused: main moved to {tip}. Nothing was published; "
                        "re-validate the submission against the new base"
                    )
                raise ExactTreeImportError(
                    "git push failed: "
                    + ascii_text(pushed.stderr.decode("utf-8", "replace").strip(), 400)
                )
            if tip != commit:
                raise ExactTreeImportError(f"after the push main is {tip}, not {commit}")
            published = True
        return ImportResult(
            import_commit=commit,
            tree=tree,
            base_commit=base,
            source_head=receipt.head_commit_sha,
            receipt_sha256=receipt_sha256,
            record_id=receipt.record_id,
            remote=remote,
            target_ref=TARGET_REF,
            dry_run=dry_run,
            published=published,
            commit_message=message,
            repository=str(git.git_dir) if work_dir is not None else None,
        )

    if work_dir is not None:
        kept = Path(work_dir)
        if kept.exists() and (not kept.is_dir() or any(kept.iterdir())):
            raise ExactTreeImportError("work_dir must be an empty or missing directory")
        kept.mkdir(parents=True, exist_ok=True)
        return build(kept)
    with tempfile.TemporaryDirectory(prefix="fermi-intake-", ignore_cleanup_errors=True) as tmp:
        return build(Path(tmp))
