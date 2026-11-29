"""Immutable Git tree/blob intake gate for Data-Lane pull requests
(docs/V0_3_SPEC.md Section 4.2, stages 2, 4 and 5; rulings v0.3.0-P2 and SPEC.md Sec. 4.6).

The gate decides whether a fork pull request is exactly "the base tree plus a few new
regular JSON files in the Data Lane", using only immutable Git objects addressed by OID.
It never checks out, clones, imports or executes anything from the fork, and never writes
to the repository.

What is read, and only this (GitHub Git Database API, behind ``GitObjectTransport``):

- ``GET /repos/{o}/{r}/pulls/{n}``            PR state, base ref / SHA, head SHA, repo ids
- ``GET /repos/{o}/{r}/git/ref/heads/main``   the live tip of ``main``
- ``GET /repos/{o}/{r}/git/commits/{sha}``    commit -> root tree OID, for ``B`` and ``H``
- ``GET /repos/{o}/{r}/git/trees/{oid}``      one tree listing
- ``GET /repos/{o}/{r}/git/blobs/{oid}``      one blob, as raw bytes

Never the Contents API, the pull-request files API (3,000-file cap, no modes), patches,
archives, or a fork checkout.

Stages, in order; the first failure stops the gate and later stages are ``skipped``:

1. ``pr_metadata``         the PR is open against ``main``, ``main`` is still ``B``, and
                           ``B`` / ``H`` resolve to root trees
2. ``tree_delta``          walk the subtrees that differ between ``B^{tree}`` and
                           ``H^{tree}``; every difference must be a new ``100644`` blob (or
                           a directory holding one) at a Data-Lane path, within budget
3. ``blob_fetch``          fetch every admitted blob and recompute its Git blob OID
4. ``tree_reconstruction`` rebuild the root tree from ``B``'s own listings plus only the
                           admitted blobs and require it to equal ``H^{tree}``
5. ``envelope:*``          the eleven stages of ``artifact_validator.validate_envelope``
                           over the verified in-memory bytes
6. ``base_binding``        the envelope's mission spec and (Tier-1) witnessed assignment
                           are byte-for-byte the blobs committed on ``B``

Every tree listing that is relied on is verified by recomputing its SHA-1 tree OID, so a
truncated, reordered or altered listing cannot be used even if the API does not flag it.
Stage 4 does not read ``H``'s listings at all: it proves that nothing else differs (no
mode flip, no empty tree, no path the walk missed).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from pydantic import ValidationError

from fermi_desk.errors import ArtifactStructureError, FermiDeskError, GitGateError
from fermi_desk.intake.artifact_validator import STAGES as ENVELOPE_STAGES
from fermi_desk.intake.artifact_validator import ArtifactVerdict, EnvelopeEntry, validate_envelope
from fermi_desk.intake.json_guard import validate_guarded_model
from fermi_desk.intake.paths import (
    ARTIFACTS_ROOT,
    LEDGER_ROOT,
    MAX_AGGREGATE_BYTES,
    MAX_DIR_LEVELS,
    MAX_FILE_BYTES_EXCLUSIVE,
    MAX_FILES,
    check_relative_path,
)
from fermi_desk.intake.schemas import Phase0MissionSpec

GITHUB_API_VERSION = "2022-11-28"
ACCEPT_JSON = "application/vnd.github+json"
ACCEPT_RAW = "application/vnd.github.raw+json"

MODE_FILE = "100644"
MODE_EXECUTABLE = "100755"
MODE_SYMLINK = "120000"
MODE_GITLINK = "160000"
MODE_TREE = "040000"
EMPTY_TREE_OID = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

DATA_LANE_ROOTS = (ARTIFACTS_ROOT, LEDGER_ROOT)
DEFAULT_REGISTRY_ROOT = "data/missions"
REGISTRY_SPEC_NAME = "spec.json"
REGISTRY_ASSIGNMENT_NAME = "assignment.json"
TARGET_BRANCH = "main"

GATE_STAGES = (
    "pr_metadata",
    "tree_delta",
    "blob_fetch",
    "tree_reconstruction",
    *(f"envelope:{name}" for name in ENVELOPE_STAGES),
    "base_binding",
)

_SHA1_RE = re.compile(r"[0-9a-f]{40}")
_MODE_RE = re.compile(r"[0-7]{6}")
_OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
# The identifier patterns of intake.schemas (JobId, AttemptId, RecordId), applied to paths.
_JOB_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]{0,63}")
_ATTEMPT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_RECORD_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,95}")
_REGISTRY_ROOT_RE = re.compile(r"[a-z0-9_]+(?:/[a-z0-9_]+){0,3}")
_MAX_PR_NUMBER = 999_999_999
_MAX_REPO_ID = 2**53 - 1


# ====================================================================== policy
@dataclass(frozen=True)
class GitGatePolicy:
    """Aggregate intake budgets. Defaults are the pilot ceilings of V0_3_SPEC Section 4.2."""

    max_logical_entries: int = 100_000  # tree entries examined, charged per logical path
    max_tree_reads: int = 128
    max_tree_response_bytes: int = 8 * 1024 * 1024
    max_tree_traffic_bytes: int = 32 * 1024 * 1024
    max_added_files: int = MAX_FILES
    max_blob_bytes: int = MAX_FILE_BYTES_EXCLUSIVE - 1  # 4,999,999
    max_total_blob_bytes: int = MAX_AGGREGATE_BYTES  # 12 MiB
    max_dir_levels: int = MAX_DIR_LEVELS  # directory levels above an admitted file
    max_metadata_response_bytes: int = 2 * 1024 * 1024
    registry_root: str = DEFAULT_REGISTRY_ROOT
    try_recursive_listing: bool = True

    def __post_init__(self) -> None:
        for name in (
            "max_logical_entries",
            "max_tree_reads",
            "max_tree_response_bytes",
            "max_tree_traffic_bytes",
            "max_added_files",
            "max_blob_bytes",
            "max_total_blob_bytes",
            "max_dir_levels",
            "max_metadata_response_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise GitGateError("invalid_policy", f"{name} must be an int >= 1")
        if type(self.try_recursive_listing) is not bool:
            raise GitGateError("invalid_policy", "try_recursive_listing must be a bool")
        if (
            type(self.registry_root) is not str
            or _REGISTRY_ROOT_RE.fullmatch(self.registry_root) is None
            or self.registry_root.split("/")[0] in DATA_LANE_ROOTS
        ):
            raise GitGateError(
                "invalid_policy",
                "registry_root must be a lowercase path of 1-4 components outside the Data Lane",
            )


P0_GIT_GATE_POLICY = GitGatePolicy()


# =================================================================== transport
@dataclass(frozen=True)
class GitRequest:
    """One read of the upstream repository.

    ``query`` is the complete query string as ordered pairs. A parameter that is not wanted
    is absent from it: GitHub treats ``recursive=0`` and ``recursive=false`` as true, so
    "not recursive" is only ever expressed by leaving the parameter out.
    """

    path: str
    query: tuple[tuple[str, str], ...] = ()
    accept: str = ACCEPT_JSON


class GitObjectTransport(Protocol):
    """Fetches one request and returns the response body.

    An implementation must count the octets it actually receives and raise
    ``GitGateError('response_too_large', ...)`` rather than return more than ``max_bytes``.
    """

    def fetch(self, request: GitRequest, *, max_bytes: int) -> bytes: ...


class GitHubRestTransport:
    """The production transport: read-only GitHub REST over ``urllib`` (standard library).

    Redirects are refused (a redirect would forward the token to another host), the body
    is streamed against ``max_bytes``, and only ``https`` is accepted, except plain
    ``http`` to a loopback address.
    """

    _CHUNK_BYTES = 65_536
    _PATH_RE = re.compile(r"(?:/[A-Za-z0-9._-]+)+")
    _LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

    def __init__(
        self,
        *,
        api_url: str = "https://api.github.com",
        token: str | None = None,
        timeout_s: float = 30.0,
        user_agent: str = "fermi-desk-intake",
    ) -> None:
        parts = urllib.parse.urlsplit(api_url)
        if parts.query or parts.fragment or parts.username or parts.password or not parts.hostname:
            raise GitGateError("invalid_api_url", "the API URL must be scheme://host[:port][/path]")
        if parts.scheme != "https" and not (
            parts.scheme == "http" and parts.hostname in self._LOOPBACK_HOSTS
        ):
            raise GitGateError("invalid_api_url", "the API URL must use https")
        if token is not None and (type(token) is not str or not token.isascii() or not token):
            raise GitGateError("invalid_token", "the token must be a non-empty ASCII string")
        self._base = api_url.rstrip("/")
        self._token = token
        self._timeout_s = timeout_s
        self._user_agent = user_agent

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None  # the 3xx then surfaces as an HTTPError below

        self._opener = urllib.request.build_opener(_NoRedirect)

    def url_for(self, request: GitRequest) -> str:
        if self._PATH_RE.fullmatch(request.path) is None or "/../" in f"{request.path}/":
            raise GitGateError("invalid_request", f"refusing request path {request.path!a}")
        url = self._base + request.path
        if request.query:
            url += "?" + urllib.parse.urlencode(request.query)
        return url

    def fetch(self, request: GitRequest, *, max_bytes: int) -> bytes:
        headers = {
            "Accept": request.accept,
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": self._user_agent,
        }
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        req = urllib.request.Request(self.url_for(request), headers=headers, method="GET")
        try:
            with self._opener.open(req, timeout=self._timeout_s) as response:
                if response.status != 200:
                    raise GitGateError("http_status", f"{request.path}: HTTP {response.status}")
                declared = response.headers.get("Content-Length")
                if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                    raise GitGateError(
                        "response_too_large", f"{request.path}: {declared} bytes > {max_bytes}"
                    )
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = response.read(self._CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise GitGateError(
                            "response_too_large", f"{request.path}: more than {max_bytes} bytes"
                        )
                    chunks.append(chunk)
                return b"".join(chunks)
        except urllib.error.HTTPError as exc:
            raise GitGateError("http_status", f"{request.path}: HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # The exception text can quote the URL but never carries the Authorization header.
            raise GitGateError(
                "transport_error", f"{request.path}: {type(exc).__name__}: {exc}"
            ) from None


# =========================================================== pure Git object hashing
@dataclass(frozen=True)
class TreeEntry:
    """One Git tree entry. ``size`` is API metadata (blobs only) and is not part of the OID."""

    name: str
    mode: str
    type: str  # "blob" | "tree" | "commit"
    oid: str
    size: int | None = None

    def same_object(self, other: TreeEntry) -> bool:
        return (self.mode, self.type, self.oid) == (other.mode, other.type, other.oid)


def git_blob_oid(data: bytes) -> str:
    """Git's SHA-1 blob OID: ``SHA1("blob " + decimal length + NUL + data)``."""
    if type(data) is not bytes:
        raise GitGateError("invalid_blob", "blob data must be bytes")
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\x00" + data).hexdigest()


def _tree_sort_key(entry: TreeEntry) -> bytes:
    raw = entry.name.encode("utf-8")
    return raw + b"/" if entry.mode == MODE_TREE else raw


def git_tree_oid(entries: Sequence[TreeEntry]) -> str:
    """Git's SHA-1 tree OID, recomputed from a listing.

    Entries are ordered by the bytes of their name, a directory comparing as if its name
    ended in ``/``. Each is ``mode SP name NUL`` followed by the 20 raw OID bytes; a tree's
    mode is written ``40000`` (no leading zero).
    """
    body = bytearray()
    for entry in sorted(entries, key=_tree_sort_key):
        body += entry.mode.lstrip("0").encode("ascii") + b" " + entry.name.encode("utf-8")
        body += b"\x00" + bytes.fromhex(entry.oid)
    header = b"tree " + str(len(body)).encode("ascii") + b"\x00"
    return hashlib.sha1(header + bytes(body)).hexdigest()


def _safe(text: object, limit: int = 160) -> str:
    """Fork-controlled text for an error message: ASCII-escaped and bounded."""
    shown = ascii(text)
    return shown if len(shown) <= limit else shown[: limit - 3] + "..."


# ======================================================== API response parsing
def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _no_constants(token: str) -> Any:
    raise ValueError(f"non-finite number {token}")


def _load_json_object(raw: bytes, what: str) -> dict[str, Any]:
    try:
        doc = json.loads(
            raw.decode("utf-8", "strict"),
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_no_constants,
        )
    except (ValueError, RecursionError) as exc:
        raise GitGateError("malformed_api_response", f"{what}: {_safe(str(exc))}") from None
    if type(doc) is not dict:
        raise GitGateError("malformed_api_response", f"{what}: not a JSON object")
    return doc


def _field(doc: Any, what: str, *keys: str, kind: type) -> Any:
    """Walk ``keys`` into nested objects and require a value of exactly ``kind``."""
    value = doc
    for key in keys:
        if type(value) is not dict or key not in value:
            raise GitGateError("malformed_api_response", f"{what}: missing {'.'.join(keys)}")
        value = value[key]
    if type(value) is not kind:
        raise GitGateError(
            "malformed_api_response", f"{what}: {'.'.join(keys)} is not a {kind.__name__}"
        )
    return value


def _sha1(doc: Any, what: str, *keys: str) -> str:
    value = _field(doc, what, *keys, kind=str)
    if _SHA1_RE.fullmatch(value) is None:
        raise GitGateError(
            "malformed_api_response", f"{what}: {'.'.join(keys)} is not a 40-hex SHA-1 object id"
        )
    return value


def _parse_tree_response(raw: bytes, oid: str) -> tuple[list[tuple[str, TreeEntry]], bool]:
    """``(path, entry)`` pairs and the ``truncated`` flag of one tree response."""
    what = f"tree {oid}"
    doc = _load_json_object(raw, what)
    if _sha1(doc, what, "sha") != oid:
        raise GitGateError("malformed_api_response", f"{what}: the response is for another tree")
    truncated = _field(doc, what, "truncated", kind=bool)
    pairs: list[tuple[str, TreeEntry]] = []
    for item in _field(doc, what, "tree", kind=list):
        path = _field(item, what, "path", kind=str)
        mode = _field(item, what, "mode", kind=str)
        kind = _field(item, what, "type", kind=str)
        if not path or "\x00" in path or _MODE_RE.fullmatch(mode) is None:
            raise GitGateError("malformed_api_response", f"{what}: bad entry {_safe(path)}")
        expected = "tree" if mode == MODE_TREE else "commit" if mode == MODE_GITLINK else "blob"
        if kind != expected:
            raise GitGateError(
                "malformed_api_response",
                f"{what}: entry {_safe(path)} has mode {mode} with type {_safe(kind)}",
            )
        size = None
        if kind == "blob":
            size = _field(item, what, "size", kind=int)
            if size < 0:
                raise GitGateError("malformed_api_response", f"{what}: negative blob size")
        try:
            path.encode("utf-8")
        except UnicodeEncodeError:
            raise GitGateError(
                "malformed_api_response", f"{what}: entry name is not valid Unicode"
            ) from None
        pairs.append((path, TreeEntry(path, mode, kind, _sha1(item, what, "sha"), size)))
    return pairs, truncated


def _require_unique_names(entries: Sequence[TreeEntry], what: str) -> None:
    names = [entry.name for entry in entries]
    if len(set(names)) != len(names):
        raise GitGateError("malformed_api_response", f"{what}: a name is listed twice")


def _decompose_recursive_listing(
    pairs: list[tuple[str, TreeEntry]], root_oid: str
) -> dict[str, tuple[TreeEntry, ...]]:
    """Split a complete recursive listing into per-tree listings keyed by tree OID.

    Every tree in it, and the root, is verified by recomputing its OID from its direct
    children, so a listing that silently omits an entry cannot pass.
    """
    children: dict[str, list[TreeEntry]] = {"": []}
    oid_at: dict[str, str] = {"": root_oid}
    for path, entry in pairs:
        parent, _, name = path.rpartition("/")
        if not name:
            raise GitGateError("malformed_api_response", f"tree {root_oid}: bad path {_safe(path)}")
        children.setdefault(parent, []).append(replace(entry, name=name))
        if entry.type == "tree":
            if path in oid_at:
                raise GitGateError(
                    "malformed_api_response", f"tree {root_oid}: {_safe(path)} is listed twice"
                )
            oid_at[path] = entry.oid
            children.setdefault(path, [])
    by_oid: dict[str, tuple[TreeEntry, ...]] = {}
    for directory, entries in children.items():
        if directory not in oid_at:
            raise GitGateError(
                "malformed_api_response",
                f"tree {root_oid}: entries under {_safe(directory)} have no parent tree entry",
            )
        _require_unique_names(entries, f"tree {oid_at[directory]}")
        if git_tree_oid(entries) != oid_at[directory]:
            raise GitGateError(
                "tree_oid_mismatch",
                f"the recursive listing of {root_oid} does not hash to tree "
                f"{oid_at[directory]} at {_safe(directory or '<root>')}",
            )
        by_oid[oid_at[directory]] = tuple(entries)
    return by_oid


# ============================================================== budgeted reader
@dataclass
class _Reader:
    """All network reads of one gate run, with their budgets and OID-keyed caches.

    The caches save network reads only. Logical entries are charged by the caller every
    time a listing is examined at a path, whether or not it came from a cache, so a subtree
    mounted at many paths costs its full size at each of them.
    """

    transport: GitObjectTransport
    repo_path: str  # "/repos/{owner}/{repo}"
    policy: GitGatePolicy
    trees: dict[str, tuple[TreeEntry, ...]] = field(default_factory=dict)
    blobs: dict[str, bytes] = field(default_factory=dict)
    tree_reads: int = 0
    tree_bytes: int = 0
    entries_examined: int = 0
    blob_bytes: int = 0
    recursive_attempts: int = 0
    recursive_truncated: int = 0
    recursive_disabled: bool = False

    def _fetch(self, request: GitRequest, max_bytes: int) -> bytes:
        try:
            raw = self.transport.fetch(request, max_bytes=max_bytes)
        except GitGateError:
            raise
        except Exception as exc:  # any transport failure is a refusal, never a crash
            raise GitGateError("transport_error", f"{request.path}: {type(exc).__name__}") from exc
        if type(raw) is not bytes:
            raise GitGateError("transport_error", f"{request.path}: transport returned non-bytes")
        if len(raw) > max_bytes:
            raise GitGateError(
                "response_too_large", f"{request.path}: {len(raw)} bytes > {max_bytes}"
            )
        return raw

    def metadata(self, suffix: str, what: str) -> dict[str, Any]:
        raw = self._fetch(
            GitRequest(self.repo_path + suffix), self.policy.max_metadata_response_bytes
        )
        return _load_json_object(raw, what)

    def _fetch_tree(self, oid: str, *, recursive: bool) -> bytes:
        policy = self.policy
        if self.tree_reads + 1 > policy.max_tree_reads:
            raise GitGateError(
                "too_many_tree_reads", f"more than {policy.max_tree_reads} tree reads"
            )
        remaining = policy.max_tree_traffic_bytes - self.tree_bytes
        cap = min(policy.max_tree_response_bytes, remaining)
        if cap < 1:
            raise GitGateError(
                "tree_traffic_exceeded",
                f"more than {policy.max_tree_traffic_bytes} bytes of tree responses",
            )
        self.tree_reads += 1
        query = (("recursive", "1"),) if recursive else ()
        try:
            raw = self._fetch(GitRequest(f"{self.repo_path}/git/trees/{oid}", query), cap)
        except GitGateError as exc:
            if exc.code == "response_too_large" and cap < policy.max_tree_response_bytes:
                raise GitGateError(
                    "tree_traffic_exceeded",
                    f"more than {policy.max_tree_traffic_bytes} bytes of tree responses",
                ) from None
            if exc.code == "response_too_large":
                raise GitGateError(
                    "tree_response_too_large",
                    f"tree {oid}: more than {policy.max_tree_response_bytes} bytes",
                ) from None
            raise
        self.tree_bytes += len(raw)
        return raw

    def tree(self, oid: str) -> tuple[TreeEntry, ...]:
        """One tree's direct entries, read non-recursively by OID and verified by hash."""
        cached = self.trees.get(oid)
        if cached is not None:
            return cached
        pairs, truncated = _parse_tree_response(self._fetch_tree(oid, recursive=False), oid)
        if truncated:
            raise GitGateError("truncated_tree", f"tree {oid}: the listing is truncated")
        entries = tuple(entry for _, entry in pairs)
        if any("/" in entry.name for entry in entries):
            raise GitGateError("malformed_api_response", f"tree {oid}: nested path in a listing")
        _require_unique_names(entries, f"tree {oid}")
        if git_tree_oid(entries) != oid:
            raise GitGateError(
                "tree_oid_mismatch", f"the listing of tree {oid} does not hash to it"
            )
        self.trees[oid] = entries
        return entries

    def prefetch_recursive(self, oid: str) -> bool:
        """Try to read a whole subtree in one request. False when GitHub truncated it.

        A truncated listing is discarded completely: nothing from it enters the cache, and
        the caller falls back to non-recursive reads by OID.
        """
        self.recursive_attempts += 1
        pairs, truncated = _parse_tree_response(self._fetch_tree(oid, recursive=True), oid)
        if truncated:
            self.recursive_truncated += 1
            self.recursive_disabled = True  # after one truncation, read by OID only
            return False
        for tree_oid, entries in _decompose_recursive_listing(pairs, oid).items():
            self.trees.setdefault(tree_oid, entries)
        return True

    def examine(self, n_entries: int) -> None:
        self.entries_examined += n_entries
        if self.entries_examined > self.policy.max_logical_entries:
            raise GitGateError(
                "too_many_entries",
                f"more than {self.policy.max_logical_entries} logical tree entries examined",
            )

    def blob(self, oid: str, max_bytes: int) -> bytes:
        """One blob as raw bytes, verified against its Git OID."""
        cached = self.blobs.get(oid)
        if cached is not None:
            return cached
        data = self._fetch(
            GitRequest(f"{self.repo_path}/git/blobs/{oid}", accept=ACCEPT_RAW), max_bytes
        )
        if git_blob_oid(data) != oid:
            raise GitGateError(
                "blob_oid_mismatch", f"the bytes fetched for blob {oid} do not hash to it"
            )
        self.blobs[oid] = data
        return data

    def usage(self) -> dict[str, int]:
        return {
            "tree_reads": self.tree_reads,
            "tree_bytes": self.tree_bytes,
            "logical_entries_examined": self.entries_examined,
            "blob_bytes": self.blob_bytes,
            "recursive_attempts": self.recursive_attempts,
            "recursive_truncated": self.recursive_truncated,
        }


# ================================================================ delta walker
def _join(directory: str, name: str) -> str:
    return f"{directory}/{name}" if directory else name


def _fold(name: str) -> str:
    """The key under which two names collide on a case-insensitive or normalising filesystem."""
    return unicodedata.normalize("NFKC", name).casefold().rstrip(". ")


@dataclass(frozen=True)
class _PendingBlob:
    path: str
    oid: str
    size: int


@dataclass
class _DeltaWalker:
    """Walks the subtrees that differ between the base and head root trees."""

    reader: _Reader
    policy: GitGatePolicy
    base_listings: dict[str, tuple[TreeEntry, ...]] = field(default_factory=dict)
    added: list[_PendingBlob] = field(default_factory=list)
    declared_bytes: int = 0

    # ------------------------------------------------------------ both sides exist
    def walk_pair(self, directory: str, base_oid: str, head_oid: str) -> None:
        base = self.reader.tree(base_oid)
        self.reader.examine(len(base))
        head = self.reader.tree(head_oid)
        self.reader.examine(len(head))
        self.base_listings[directory] = base
        base_by_name = {entry.name: entry for entry in base}
        head_by_name = {entry.name: entry for entry in head}
        for name in sorted(set(base_by_name) - set(head_by_name)):
            path = _join(directory, name)
            self._require_lane(path)
            raise GitGateError(
                "deletion", f"{_safe(path)} exists on main and is removed", path=path
            )
        additions: list[TreeEntry] = []
        for name in sorted(head_by_name):
            ours, theirs = base_by_name.get(name), head_by_name[name]
            path = _join(directory, name)
            if ours is None:
                self._require_lane(path)
                additions.append(theirs)
            elif not ours.same_object(theirs):
                self._modified(path, ours, theirs)
        self._check_names(directory, base, additions)
        for entry in additions:
            self._admit(_join(directory, entry.name), entry)

    def _require_lane(self, path: str) -> None:
        if path.split("/")[0] not in DATA_LANE_ROOTS:
            raise GitGateError(
                "outside_data_lane",
                f"{_safe(path)} is outside the Data-Lane roots {DATA_LANE_ROOTS}",
                path=path,
            )

    def _modified(self, path: str, ours: TreeEntry, theirs: TreeEntry) -> None:
        """An entry that exists on both sides and differs: only three directories may."""
        self._require_lane(path)
        parts = path.split("/")
        if ours.type == "tree" and theirs.type == "tree":
            if parts in ([ARTIFACTS_ROOT], [LEDGER_ROOT]) or (
                len(parts) == 2 and parts[0] == ARTIFACTS_ROOT
            ):
                self.walk_pair(path, ours.oid, theirs.oid)
                return
            if parts[0] == ARTIFACTS_ROOT and len(parts) >= 3:
                raise GitGateError(
                    "attempt_collision",
                    f"artifacts/{parts[1]}/{parts[2]} already exists on main: an attempt is "
                    "never extended or edited",
                    path=path,
                )
            raise GitGateError("overwrite", f"{_safe(path)} exists on main", path=path)
        if ours.type != theirs.type:
            raise GitGateError(
                "type_swap",
                f"{_safe(path)} is a {ours.type} on main and a {theirs.type} in the PR",
                path=path,
            )
        if parts[0] == LEDGER_ROOT and len(parts) == 2:
            raise GitGateError(
                "record_id_collision",
                f"{_safe(path)} already exists on main: a ledger record is never edited",
                path=path,
            )
        if ours.oid == theirs.oid:
            raise GitGateError(
                "mode_change",
                f"{_safe(path)} changes mode {ours.mode} -> {theirs.mode}",
                path=path,
            )
        raise GitGateError("overwrite", f"{_safe(path)} exists on main and is changed", path=path)

    # ----------------------------------------------------------------- names
    def _check_names(
        self, directory: str, base: Sequence[TreeEntry], additions: Sequence[TreeEntry]
    ) -> None:
        """New names against every sibling on the base, changed or not, and each other."""
        seen = {_fold(entry.name): entry.name for entry in base}
        for entry in sorted(additions, key=lambda e: e.name):
            path = _join(directory, entry.name)
            try:
                check_relative_path(entry.name)
            except ArtifactStructureError as exc:
                raise GitGateError(exc.code, f"{_safe(path)}: unsafe name", path=path) from None
            other = seen.setdefault(_fold(entry.name), entry.name)
            if other != entry.name:
                raise GitGateError(
                    "case_fold_collision",
                    f"{_safe(path)} collides with the existing sibling {_safe(other)}",
                    path=path,
                )

    # -------------------------------------------------------------- additions
    def _admit(self, path: str, entry: TreeEntry) -> None:
        self._require_lane(path)
        if entry.mode == MODE_EXECUTABLE:
            raise GitGateError("executable", f"{_safe(path)} has mode 100755", path=path)
        if entry.mode == MODE_SYMLINK:
            raise GitGateError("symlink", f"{_safe(path)} is a symbolic link", path=path)
        if entry.mode == MODE_GITLINK:
            raise GitGateError("gitlink", f"{_safe(path)} is a gitlink (submodule)", path=path)
        if entry.mode == MODE_TREE and entry.type == "tree":
            self._admit_directory(path, entry)
        elif entry.mode == MODE_FILE and entry.type == "blob":
            self._admit_file(path, entry)
        else:
            raise GitGateError(
                "invalid_mode", f"{_safe(path)} has mode {entry.mode} ({entry.type})", path=path
            )

    def _template_error(self, path: str) -> GitGateError:
        return GitGateError(
            "path_outside_template",
            f"{_safe(path)}: expected artifacts/<job_id>/<attempt_id>/... or "
            "ledger/<record_id>.json",
            path=path,
        )

    def _check_artifact_ids(self, path: str, parts: list[str]) -> None:
        if len(parts) >= 2 and _JOB_ID_RE.fullmatch(parts[1]) is None:
            raise self._template_error(path)
        if len(parts) >= 3 and _ATTEMPT_ID_RE.fullmatch(parts[2]) is None:
            raise self._template_error(path)

    def _admit_directory(self, path: str, entry: TreeEntry) -> None:
        parts = path.split("/")
        if parts[0] == LEDGER_ROOT and len(parts) > 1:
            raise self._template_error(path)  # ledger/ holds records, never directories
        self._check_artifact_ids(path, parts)
        if len(parts) > self.policy.max_dir_levels:
            raise GitGateError(
                "too_deep",
                f"{_safe(path)}: more than {self.policy.max_dir_levels} directory levels",
                path=path,
            )
        if entry.oid == EMPTY_TREE_OID:
            raise GitGateError("empty_tree", f"{_safe(path)} is an empty directory", path=path)
        if (
            self.policy.try_recursive_listing
            and not self.reader.recursive_disabled
            and entry.oid not in self.reader.trees
        ):
            # One request for the whole new subtree. If GitHub truncates it, nothing of it
            # is kept and the read below fetches this tree alone, by OID.
            self.reader.prefetch_recursive(entry.oid)
        children = self.reader.tree(entry.oid)
        self.reader.examine(len(children))
        if not children:
            raise GitGateError("empty_tree", f"{_safe(path)} is an empty directory", path=path)
        self._check_names(path, (), children)
        for child in sorted(children, key=lambda e: e.name):
            self._admit(_join(path, child.name), child)

    def _admit_file(self, path: str, entry: TreeEntry) -> None:
        parts = path.split("/")
        policy = self.policy
        if parts[0] == LEDGER_ROOT:
            if (
                len(parts) != 2
                or not parts[1].endswith(".json")
                or _RECORD_ID_RE.fullmatch(parts[1][: -len(".json")]) is None
            ):
                raise self._template_error(path)
        else:
            if len(parts) < 4:
                raise self._template_error(path)
            self._check_artifact_ids(path, parts)
            if len(parts) - 1 > policy.max_dir_levels:
                raise GitGateError(
                    "too_deep",
                    f"{_safe(path)}: more than {policy.max_dir_levels} directory levels",
                    path=path,
                )
        if not path.endswith(".json"):
            raise GitGateError(
                "non_json_extension", f"{_safe(path)}: only .json files are allowed", path=path
            )
        if len(self.added) + 1 > policy.max_added_files:
            raise GitGateError(
                "too_many_files", f"more than {policy.max_added_files} added files", path=path
            )
        size = entry.size
        if type(size) is not int or size < 0:
            raise GitGateError("malformed_api_response", f"{_safe(path)}: no blob size", path=path)
        if size > policy.max_blob_bytes:
            raise GitGateError(
                "blob_too_large",
                f"{_safe(path)}: {size} bytes; every blob must be <= {policy.max_blob_bytes}",
                path=path,
            )
        self.declared_bytes += size
        if self.declared_bytes > policy.max_total_blob_bytes:
            raise GitGateError(
                "aggregate_too_large",
                f"more than {policy.max_total_blob_bytes} bytes of added blobs",
                path=path,
            )
        self.added.append(_PendingBlob(path, entry.oid, size))


# ======================================================== root-tree reconstruction
def rebuild_root_tree(
    base_listings: Mapping[str, Sequence[TreeEntry]], blobs: Mapping[str, str]
) -> str:
    """The root tree OID of "the base tree plus these blobs at mode 100644".

    ``base_listings`` maps a directory path (``""`` is the root) to that directory's
    entries on the base commit; a directory absent from it is taken to be new. ``blobs``
    maps each added path to its Git blob OID. Only these two inputs are used: nothing is
    read from the head tree.
    """
    directories = {""}
    for path in blobs:
        parts = path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    rebuilt: dict[str, str] = {}
    for directory in sorted(directories, key=lambda d: (-d.count("/") - bool(d), d)):
        entries = {entry.name: entry for entry in base_listings.get(directory, ())}
        for path, oid in blobs.items():
            parent, _, name = path.rpartition("/")
            if parent != directory:
                continue
            if name in entries:
                raise GitGateError(
                    "overwrite", f"{_safe(path)} already exists on the base tree", path=path
                )
            entries[name] = TreeEntry(name, MODE_FILE, "blob", oid)
        for child in directories:
            parent, _, name = child.rpartition("/")
            if child and parent == directory:
                existing = entries.get(name)
                if existing is not None and existing.type != "tree":
                    raise GitGateError(
                        "type_swap", f"{_safe(child)} is not a directory on the base tree"
                    )
                entries[name] = TreeEntry(name, MODE_TREE, "tree", rebuilt[child])
        rebuilt[directory] = git_tree_oid(list(entries.values()))
    return rebuilt[""]


# ============================================================== base registry
@dataclass(frozen=True)
class RegisteredMission:
    """A mission's frozen Phase-0 spec and (Tier-1) witnessed assignment, as on ``main``."""

    spec_bytes: bytes
    assignment_bytes: bytes | None


class BaseRegistry(Protocol):
    """Returns the mission registered on the trusted base commit, or ``None``."""

    def lookup(self, job_id: str) -> RegisteredMission | None: ...


@dataclass(frozen=True)
class StaticBaseRegistry:
    """Trusted base-tree bytes supplied by the caller (for example read from a checkout of B)."""

    missions: Mapping[str, RegisteredMission]

    def lookup(self, job_id: str) -> RegisteredMission | None:
        return self.missions.get(job_id)


@dataclass
class _TreeBaseRegistry:
    """Reads ``<registry_root>/<job_id>/{spec,assignment}.json`` from the base root tree."""

    reader: _Reader
    base_tree_oid: str
    policy: GitGatePolicy

    def _entry(self, tree_oid: str, name: str) -> TreeEntry | None:
        entries = self.reader.tree(tree_oid)
        self.reader.examine(len(entries))
        return next((entry for entry in entries if entry.name == name), None)

    def _file(self, directory_oid: str, name: str, path: str) -> bytes | None:
        entry = self._entry(directory_oid, name)
        if entry is None:
            return None
        if entry.mode != MODE_FILE or entry.type != "blob":
            raise GitGateError(
                "registry_invalid", f"{path} on main is not a regular file", path=path
            )
        if entry.size is None or entry.size > self.policy.max_blob_bytes:
            raise GitGateError("registry_invalid", f"{path} on main is too large", path=path)
        return self.reader.blob(entry.oid, self.policy.max_blob_bytes)

    def lookup(self, job_id: str) -> RegisteredMission | None:
        tree_oid = self.base_tree_oid
        mission_dir = f"{self.policy.registry_root}/{job_id}"
        for name in mission_dir.split("/"):
            entry = self._entry(tree_oid, name)
            if entry is None:
                return None
            if entry.type != "tree":
                raise GitGateError(
                    "registry_invalid", f"{mission_dir} on main is not a directory tree"
                )
            tree_oid = entry.oid
        spec = self._file(tree_oid, REGISTRY_SPEC_NAME, f"{mission_dir}/{REGISTRY_SPEC_NAME}")
        if spec is None:
            return None
        assignment = self._file(
            tree_oid, REGISTRY_ASSIGNMENT_NAME, f"{mission_dir}/{REGISTRY_ASSIGNMENT_NAME}"
        )
        return RegisteredMission(spec, assignment)


# ====================================================================== result
@dataclass(frozen=True)
class AdmittedBlob:
    """One verified new file: its path, Git blob OID, size, raw SHA-256 and exact bytes."""

    path: str
    mode: str
    git_blob_oid: str
    size_bytes: int
    raw_sha256: str
    data: bytes = field(repr=False, compare=False)


@dataclass(frozen=True)
class GateError:
    stage: str
    code: str
    path: str | None
    detail: str


@dataclass(frozen=True)
class GateStage:
    stage: str
    status: str  # "pass" | "fail" | "skipped"
    detail: str


@dataclass(frozen=True)
class GateResult:
    """The gate's verdict. ``accepted`` is true only if every stage passed."""

    accepted: bool
    upstream_owner_repo: str
    upstream_repo_id: int
    pr_number: int
    base_commit_sha: str
    base_tree_oid: str | None
    head_commit_sha: str | None
    head_tree_oid: str | None
    head_repo_id: int | None
    rebuilt_root_tree_oid: str | None
    admitted: tuple[AdmittedBlob, ...]
    job_id: str | None
    attempt_id: str | None
    record_id: str | None
    assignment_id: str | None
    tier: str | None
    spec_sha256: str | None
    assignment_sha256: str | None
    stages: tuple[GateStage, ...]
    errors: tuple[GateError, ...]
    usage: dict[str, int]
    verdict: ArtifactVerdict | None = field(default=None, repr=False)

    def blobs(self) -> dict[str, bytes]:
        return {blob.path: blob.data for blob in self.admitted}


@dataclass
class _Run:
    owner_repo: str
    expected_repo_id: int
    pr_number: int
    base_commit_sha: str
    stage: str = GATE_STAGES[0]
    stages: dict[str, tuple[str, str]] = field(default_factory=dict)
    errors: list[GateError] = field(default_factory=list)
    base_tree_oid: str | None = None
    head_commit_sha: str | None = None
    head_tree_oid: str | None = None
    head_repo_id: int | None = None
    rebuilt_root_tree_oid: str | None = None
    admitted: list[AdmittedBlob] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    verdict: ArtifactVerdict | None = None

    def passed(self, detail: str) -> None:
        self.stages[self.stage] = ("pass", detail)

    def failed(self, error: GitGateError) -> None:
        self.errors.append(GateError(self.stage, error.code, error.path, error.detail))
        self.stages[self.stage] = ("fail", f"{error.code}: {error.detail}"[:480])

    def result(self, usage: dict[str, int]) -> GateResult:
        stages = tuple(
            GateStage(name, *self.stages.get(name, ("skipped", "not run: an earlier stage failed")))
            for name in GATE_STAGES
        )
        accepted = not self.errors and all(stage.status == "pass" for stage in stages)
        return GateResult(
            accepted=accepted,
            upstream_owner_repo=self.owner_repo,
            upstream_repo_id=self.expected_repo_id,
            pr_number=self.pr_number,
            base_commit_sha=self.base_commit_sha,
            base_tree_oid=self.base_tree_oid,
            head_commit_sha=self.head_commit_sha,
            head_tree_oid=self.head_tree_oid,
            head_repo_id=self.head_repo_id,
            rebuilt_root_tree_oid=self.rebuilt_root_tree_oid,
            admitted=tuple(self.admitted),
            job_id=self.summary.get("job_id"),
            attempt_id=self.summary.get("attempt_id"),
            record_id=self.summary.get("record_id"),
            assignment_id=self.summary.get("assignment_id"),
            tier=self.summary.get("tier"),
            spec_sha256=self.summary.get("spec_sha256"),
            assignment_sha256=self.summary.get("assignment_sha256"),
            stages=stages,
            errors=tuple(self.errors),
            usage=usage,
            verdict=self.verdict,
        )


# ====================================================================== stages
def _stage_pr_metadata(
    run: _Run, reader: _Reader, expected_head_sha: str | None
) -> tuple[str, str]:
    """Stage 1. Returns ``(base_tree_oid, head_tree_oid)``."""
    what = f"pull request #{run.pr_number}"
    pr = reader.metadata(f"/pulls/{run.pr_number}", what)
    if _field(pr, what, "number", kind=int) != run.pr_number:
        raise GitGateError("pr_mismatch", f"{what}: the response is for another pull request")
    state = _field(pr, what, "state", kind=str)
    if state != "open":
        raise GitGateError("pr_not_open", f"{what} is {_safe(state)}, not open")
    base_ref = _field(pr, what, "base", "ref", kind=str)
    if base_ref != TARGET_BRANCH:
        raise GitGateError("wrong_base_ref", f"{what} targets {_safe(base_ref)}, not main")
    repo_id = _field(pr, what, "base", "repo", "id", kind=int)
    if repo_id != run.expected_repo_id:
        raise GitGateError(
            "upstream_repo_mismatch",
            f"{what}: base repository id {repo_id} is not the expected {run.expected_repo_id}",
        )
    full_name = _field(pr, what, "base", "repo", "full_name", kind=str)
    if full_name.lower() != run.owner_repo.lower():
        raise GitGateError(
            "upstream_repo_mismatch", f"{what}: base repository is {_safe(full_name)}"
        )
    if _sha1(pr, what, "base", "sha") != run.base_commit_sha:
        raise GitGateError(
            "base_moved",
            f"{what}: base.sha {pr['base']['sha']} is not the validation base "
            f"{run.base_commit_sha}; the contributor must update the branch",
        )
    head_sha = _sha1(pr, what, "head", "sha")
    run.head_commit_sha = head_sha
    if expected_head_sha is not None and head_sha != expected_head_sha:
        raise GitGateError(
            "head_changed", f"{what}: head is {head_sha}, not the expected {expected_head_sha}"
        )
    head = _field(pr, what, "head", kind=dict)
    if type(head.get("repo")) is not dict:
        raise GitGateError("head_repo_missing", f"{what}: the head repository no longer exists")
    run.head_repo_id = _field(head, what, "repo", "id", kind=int)

    what = "refs/heads/main"
    ref = reader.metadata(f"/git/ref/heads/{TARGET_BRANCH}", what)
    if _field(ref, what, "ref", kind=str) != f"refs/heads/{TARGET_BRANCH}":
        raise GitGateError("malformed_api_response", f"{what}: the response is for another ref")
    if _field(ref, what, "object", "type", kind=str) != "commit":
        raise GitGateError("malformed_api_response", f"{what} does not point at a commit")
    tip = _sha1(ref, what, "object", "sha")
    if tip != run.base_commit_sha:
        raise GitGateError(
            "base_moved", f"main is now {tip}, not the validation base {run.base_commit_sha}"
        )

    trees = []
    for sha in (run.base_commit_sha, head_sha):
        what = f"commit {sha}"
        commit = reader.metadata(f"/git/commits/{sha}", what)
        if _sha1(commit, what, "sha") != sha:
            raise GitGateError("malformed_api_response", f"{what}: response is for another commit")
        trees.append(_sha1(commit, what, "tree", "sha"))
    run.base_tree_oid, run.head_tree_oid = trees
    return trees[0], trees[1]


def _stage_tree_delta(
    reader: _Reader, policy: GitGatePolicy, base_tree: str, head_tree: str
) -> _DeltaWalker:
    if base_tree == head_tree:
        raise GitGateError("no_changes", "the pull request changes no file")
    walker = _DeltaWalker(reader, policy)
    walker.walk_pair("", base_tree, head_tree)
    if not walker.added:
        raise GitGateError("no_changes", "the pull request adds no file")
    return walker


def _stage_blob_fetch(run: _Run, reader: _Reader, walker: _DeltaWalker) -> None:
    policy = reader.policy
    for pending in sorted(walker.added, key=lambda blob: blob.path):
        try:
            # The cap is the size the tree declares: no octet beyond it is accepted.
            data = reader.blob(pending.oid, pending.size)
        except GitGateError as exc:
            code = "blob_size_mismatch" if exc.code == "response_too_large" else exc.code
            raise GitGateError(code, exc.detail, path=pending.path) from None
        if len(data) != pending.size:
            raise GitGateError(
                "blob_size_mismatch",
                f"{_safe(pending.path)}: the tree declares {pending.size} bytes, "
                f"{len(data)} were received",
                path=pending.path,
            )
        reader.blob_bytes += len(data)
        if reader.blob_bytes > policy.max_total_blob_bytes:
            raise GitGateError(
                "aggregate_too_large",
                f"more than {policy.max_total_blob_bytes} bytes of added blobs",
                path=pending.path,
            )
        run.admitted.append(
            AdmittedBlob(
                path=pending.path,
                mode=MODE_FILE,
                git_blob_oid=pending.oid,
                size_bytes=len(data),
                raw_sha256=hashlib.sha256(data).hexdigest(),
                data=data,
            )
        )


def _envelope_entries(admitted: Sequence[AdmittedBlob]) -> list[EnvelopeEntry]:
    directories: set[str] = set()
    for blob in admitted:
        parts = blob.path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    entries = [EnvelopeEntry(directory, "dir") for directory in sorted(directories)]
    entries += [EnvelopeEntry(blob.path, "file", blob.size_bytes) for blob in admitted]
    return entries


def _stage_base_binding(run: _Run, registry: BaseRegistry) -> str:
    """Ruling v0.3.0-P2: the spec and assignment in the envelope are the blobs on ``main``."""
    job_id = run.summary["job_id"]
    mission = registry.lookup(job_id)
    if mission is None:
        raise GitGateError(
            "mission_not_registered",
            f"no frozen Phase-0 spec for job {_safe(job_id)} is committed on main",
        )
    if type(mission.spec_bytes) is not bytes:
        raise GitGateError("registry_invalid", "the registered spec is not bytes")
    if hashlib.sha256(mission.spec_bytes).hexdigest() != run.summary["spec_sha256"]:
        raise GitGateError(
            "spec_sha256_mismatch",
            "the submission's spec_sha256 is not the SHA-256 of the mission spec committed on main",
        )
    try:
        spec = validate_guarded_model(Phase0MissionSpec, mission.spec_bytes)
    except (FermiDeskError, ValidationError) as exc:
        raise GitGateError(
            "registry_invalid", f"the mission spec on main does not parse: {type(exc).__name__}"
        ) from None
    if spec.job_id != job_id or spec.lane != "data" or spec.tier != run.summary["tier"]:
        raise GitGateError(
            "registry_invalid", "the mission spec on main is for another job, lane or tier"
        )
    if spec.tier != "1_archival":
        return "spec_sha256 matches the mission spec committed on main (0_compute: no assignment)"
    if type(mission.assignment_bytes) is not bytes:
        raise GitGateError(
            "assignment_not_registered",
            f"no witnessed assignment for job {_safe(job_id)} is committed on main",
        )
    if hashlib.sha256(mission.assignment_bytes).hexdigest() != run.summary["assignment_sha256"]:
        raise GitGateError(
            "assignment_sha256_mismatch",
            "the submission's assignment_sha256 is not the SHA-256 of the witnessed assignment "
            "committed on main",
        )
    return "spec_sha256 and assignment_sha256 match the blobs committed on main"


# ================================================================== entry point
def _check_inputs(
    owner: str, repo: str, expected_upstream_repo_id: int, pr_number: int, base_commit_sha: str
) -> None:
    if type(owner) is not str or _OWNER_RE.fullmatch(owner) is None:
        raise GitGateError("invalid_input", "owner is not a GitHub login")
    if type(repo) is not str or _REPO_RE.fullmatch(repo) is None or repo in (".", ".."):
        raise GitGateError("invalid_input", "repo is not a GitHub repository name")
    if (
        type(expected_upstream_repo_id) is not int
        or not 1 <= expected_upstream_repo_id <= _MAX_REPO_ID
    ):
        raise GitGateError("invalid_input", "expected_upstream_repo_id must be a positive int")
    if type(pr_number) is not int or not 1 <= pr_number <= _MAX_PR_NUMBER:
        raise GitGateError(
            "invalid_input", f"pr_number must be an int between 1 and {_MAX_PR_NUMBER}"
        )
    if type(base_commit_sha) is not str or _SHA1_RE.fullmatch(base_commit_sha) is None:
        raise GitGateError("invalid_input", "base_commit_sha must be a 40-hex commit id")


def verify_pull_request_tree(
    transport: GitObjectTransport,
    *,
    owner: str,
    repo: str,
    expected_upstream_repo_id: int,
    pr_number: int,
    base_commit_sha: str,
    expected_head_sha: str | None = None,
    policy: GitGatePolicy = P0_GIT_GATE_POLICY,
    registry: BaseRegistry | None = None,
) -> GateResult:
    """Run the whole gate over one pull request and return its verdict.

    ``base_commit_sha`` is ``B``, the commit of ``main`` the caller is validating from (in
    the workflow, the commit that was checked out). ``registry`` overrides where the
    mission's frozen spec and assignment are read from; by default they are read from
    ``B^{tree}`` itself. A caller's own misuse (bad arguments) raises ``GitGateError``;
    anything wrong with the pull request is reported in the returned ``GateResult``.
    """
    _check_inputs(owner, repo, expected_upstream_repo_id, pr_number, base_commit_sha)
    if expected_head_sha is not None and (
        type(expected_head_sha) is not str or _SHA1_RE.fullmatch(expected_head_sha) is None
    ):
        raise GitGateError("invalid_input", "expected_head_sha must be a 40-hex commit id")
    if not isinstance(policy, GitGatePolicy):
        raise GitGateError("invalid_policy", "policy must be a GitGatePolicy")
    run = _Run(f"{owner}/{repo}", expected_upstream_repo_id, pr_number, base_commit_sha)
    reader = _Reader(transport, f"/repos/{owner}/{repo}", policy)
    try:
        run.stage = "pr_metadata"
        base_tree, head_tree = _stage_pr_metadata(run, reader, expected_head_sha)
        run.passed(f"open against main at {base_commit_sha[:12]}; head {run.head_commit_sha[:12]}")

        run.stage = "tree_delta"
        walker = _stage_tree_delta(reader, policy, base_tree, head_tree)
        run.passed(
            f"{len(walker.added)} new regular file(s) in the Data Lane; "
            f"{reader.entries_examined} entries examined in {reader.tree_reads} tree read(s)"
        )

        run.stage = "blob_fetch"
        _stage_blob_fetch(run, reader, walker)
        run.passed(
            f"{len(run.admitted)} blob(s), {reader.blob_bytes} bytes, each matching its Git OID"
        )

        run.stage = "tree_reconstruction"
        rebuilt = rebuild_root_tree(
            walker.base_listings, {blob.path: blob.git_blob_oid for blob in run.admitted}
        )
        run.rebuilt_root_tree_oid = rebuilt
        if rebuilt != head_tree:
            raise GitGateError(
                "tree_reconstruction_mismatch",
                f"the base tree plus the admitted blobs is tree {rebuilt}, not the head tree "
                f"{head_tree}: the pull request holds a change the walk did not admit",
            )
        run.passed(f"rebuilt root tree {rebuilt[:12]} equals the head tree")
    except GitGateError as exc:
        run.failed(exc)
        return run.result(reader.usage())

    # Stage 5: the offline envelope validator, over exactly the verified bytes.
    blobs = {blob.path: blob.data for blob in run.admitted}
    verdict = validate_envelope(
        _envelope_entries(run.admitted),
        blobs.__getitem__,
        root=f"{owner}/{repo}#{pr_number}@{run.head_commit_sha}",
    )
    run.verdict = verdict
    run.summary = dict(verdict.summary)
    for stage in verdict.stages:
        run.stages[f"envelope:{stage.stage}"] = (stage.status, stage.detail)
    for error in verdict.errors:
        run.errors.append(
            GateError(f"envelope:{error.stage}", error.code, error.path, error.detail)
        )
    consumed = sum(row.consumed_by is not None for row in verdict.files)
    if verdict.ok and (
        consumed != len(run.admitted) or {row.path for row in verdict.files} != set(blobs)
    ):
        run.stage = "envelope:consumption"
        run.failed(GitGateError("unconsumed_blob", "an admitted blob was not validated"))
    if not verdict.ok or run.errors:
        return run.result(reader.usage())

    try:
        run.stage = "base_binding"
        run.passed(
            _stage_base_binding(
                run,
                registry if registry is not None else _TreeBaseRegistry(reader, base_tree, policy),
            )
        )
    except GitGateError as exc:
        run.failed(exc)
    return run.result(reader.usage())
