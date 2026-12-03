"""``fermi-desk intake stamp-assignment``: turn a frozen Tier-1 spec, the upstream push
witness and a drand quicknet pulse into ``data/missions/<job_id>/assignment.json``
(docs/V0_3_SPEC.md Section 5.1; SPEC.md Section 4.6).

Order of events (the maintainer's side of the two-step preregistration):

1. the frozen ``spec.json`` is committed and pushed to ``main``;
2. the first trusted upstream ``push`` workflow run on that commit is the *witness*: its
   GitHub server ``created_at`` is the only time input;
3. at least 1800 s later the witness round of drand quicknet exists; its pulse is fetched;
4. this module verifies the pulse, draws the cones and writes the assignment, which is
   committed before the mission's issue is opened.

Everything is checked, nothing is assumed:

- the witness is an original (attempt 1) ``push`` run on ``main`` of the expected
  repository, and the spec file in the witnessed commit is byte for byte the spec being
  stamped (``git cat-file``), so the freeze digest is the digest of what was pushed;
- the round is recomputed from the server timestamp (``intake.drand``); a pulse for any
  other round is refused;
- the pulse's BLS signature is verified against the pinned quicknet key, the randomness is
  ``SHA-256(signature)``, and the seed and draw are derived by ``intake.witness`` /
  ``intake.sampler``;
- the written assignment is re-verified from its bytes exactly as the Git gate will.

Offline by default: the witness and the pulse are read from JSON files. ``fetch_json`` is
the one function that opens a socket, and only when a caller asks for a live fetch.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fermi_desk.errors import FermiDeskError, MissionRegistryError, WitnessVerificationError
from fermi_desk.intake.drand import (
    QUICKNET_PROFILE,
    DrandPulse,
    round_time_unix_s,
    select_witness_round,
)
from fermi_desk.intake.json_guard import parse_guarded_json
from fermi_desk.intake.missions import (
    ASSIGNMENT_NAME,
    MISSIONS_ROOT,
    SPEC_NAME,
    Mission,
    parse_mission,
)
from fermi_desk.intake.witness import build_witnessed_assignment

GITHUB_API = "https://api.github.com"
DRAND_RELAY = "https://api.drand.sh"
ALLOWED_FETCH_HOSTS = ("api.github.com", "api.drand.sh")
MAX_FETCH_BYTES = 2 * 1024 * 1024
_SHA1_RE = re.compile(r"[0-9a-f]{40}")
_OWNER_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_ASSIGNMENT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_MAX_ID = 2**53 - 1


@dataclass(frozen=True)
class PushWitness:
    """The trusted upstream ``push`` run that witnessed the freeze.

    Parsed from the GitHub REST workflow-run document (``GET /repos/{o}/{r}/actions/runs/
    {run_id}``). A locally saved copy of that response is the maintainer's evidence, not a
    GitHub signature; it is kept with the assignment commit.
    """

    upstream_repo_id: int
    upstream_owner_repo: str
    workflow_run_id: int
    head_sha: str
    server_created_at_utc: str
    workflow_path: str | None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise WitnessVerificationError(message)


def _positive_int(value: object, what: str) -> int:
    _require(type(value) is int and 1 <= value <= _MAX_ID, f"{what} must be a positive integer")
    return value


def parse_push_witness(
    raw: bytes, *, expected_repo_id: int | None = None, expected_owner_repo: str | None = None
) -> PushWitness:
    """Parse and check a GitHub workflow-run document as a freeze witness.

    Required: ``event == "push"``, ``head_branch == "main"``, ``run_attempt == 1`` (the
    original run: a re-run has a later timestamp and must never choose another round), a
    40-hex ``head_sha``, a UTC ``created_at`` and the numeric repository id. ``expected_*``
    pin the upstream repository.
    """
    try:
        doc = parse_guarded_json(raw)
    except FermiDeskError as exc:
        raise WitnessVerificationError(
            f"the witness document is not acceptable JSON: {exc}"
        ) from exc
    _require(type(doc) is dict, "the witness document must be a JSON object")
    _require(doc.get("event") == "push", "the witness run's event must be 'push'")
    _require(doc.get("head_branch") == "main", "the witness run's head_branch must be 'main'")
    _require(
        doc.get("run_attempt") == 1 and type(doc.get("run_attempt")) is int,
        "the witness must be the original run (run_attempt 1), never a re-run",
    )
    run_id = _positive_int(doc.get("id"), "the witness run id")
    head_sha = doc.get("head_sha")
    _require(
        type(head_sha) is str and _SHA1_RE.fullmatch(head_sha) is not None,
        "the witness head_sha must be a 40-hex commit id",
    )
    created = doc.get("created_at")
    _require(type(created) is str, "the witness created_at must be a UTC timestamp string")
    select_witness_round(created)  # WitnessVerificationError on a malformed timestamp
    repository = doc.get("repository")
    _require(type(repository) is dict, "the witness document has no repository object")
    repo_id = _positive_int(repository.get("id"), "the witness repository id")
    full_name = repository.get("full_name")
    _require(
        type(full_name) is str and _OWNER_REPO_RE.fullmatch(full_name) is not None,
        "the witness repository full_name must be owner/name",
    )
    if expected_repo_id is not None:
        _require(
            repo_id == expected_repo_id,
            f"the witness is for repository id {repo_id}, not the expected {expected_repo_id}",
        )
    if expected_owner_repo is not None:
        _require(
            full_name.lower() == expected_owner_repo.lower(),
            f"the witness is for {full_name}, not the expected {expected_owner_repo}",
        )
    path = doc.get("path")
    return PushWitness(
        upstream_repo_id=repo_id,
        upstream_owner_repo=full_name,
        workflow_run_id=run_id,
        head_sha=head_sha,
        server_created_at_utc=created,
        workflow_path=path if type(path) is str else None,
    )


def parse_drand_pulse(raw: bytes) -> DrandPulse:
    """Parse a drand HTTP pulse (``{round, signature[, randomness]}``); nothing is trusted yet."""
    try:
        doc = parse_guarded_json(raw)
    except FermiDeskError as exc:
        raise WitnessVerificationError(f"the pulse document is not acceptable JSON: {exc}") from exc
    _require(type(doc) is dict, "the pulse document must be a JSON object")
    round_number, signature = doc.get("round"), doc.get("signature")
    _require(type(round_number) is int, "the pulse round must be an integer")
    _require(type(signature) is str, "the pulse signature must be a hex string")
    randomness = doc.get("randomness")
    _require(
        randomness is None or type(randomness) is str, "the pulse randomness must be a hex string"
    )
    return DrandPulse(round_number, signature, randomness)


def witness_round(witness: PushWitness) -> tuple[int, int]:
    """``(round, scheduled Unix time)`` of the witness round fixed by the server timestamp."""
    round_number = select_witness_round(witness.server_created_at_utc)
    return round_number, round_time_unix_s(round_number)


def drand_pulse_url(round_number: int) -> str:
    """The quicknet relay URL of one round, addressed by the pinned chain hash."""
    _positive_int(round_number, "round")
    return f"{DRAND_RELAY}/{QUICKNET_PROFILE.chain_hash}/public/{round_number}"


def github_run_url(owner_repo: str, run_id: int) -> str:
    _require(
        type(owner_repo) is str and _OWNER_REPO_RE.fullmatch(owner_repo) is not None,
        "the repository must be owner/name",
    )
    return f"{GITHUB_API}/repos/{owner_repo}/actions/runs/{_positive_int(run_id, 'run id')}"


def fetch_json(url: str, *, token: str | None = None, timeout_s: float = 30.0) -> bytes:
    """Fetch one JSON document over HTTPS from an allow-listed host. Opt-in, read-only.

    Redirects are refused, the body is bounded, and a token is sent to ``api.github.com``
    only. This is the only network access of the module.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_FETCH_HOSTS:
        raise WitnessVerificationError(f"refusing to fetch {url!r}: host is not allow-listed")
    headers = {"Accept": "application/json", "User-Agent": "fermi-desk-intake"}
    if token and parts.hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
        headers["X-GitHub-Api-Version"] = "2022-11-28"

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None

    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout_s) as reply:
            body = reply.read(MAX_FETCH_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise WitnessVerificationError(f"{parts.hostname}: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise WitnessVerificationError(f"{parts.hostname}: {type(exc).__name__}: {exc}") from None
    if len(body) > MAX_FETCH_BYTES:
        raise WitnessVerificationError(
            f"{parts.hostname}: the reply exceeds {MAX_FETCH_BYTES} bytes"
        )
    return body


def blob_at_commit(repo_dir: Path, commit: str, path: str) -> bytes:
    """The bytes of ``path`` in ``commit`` of the local repository (``git cat-file``)."""
    _require(_SHA1_RE.fullmatch(commit) is not None, "the commit must be a 40-hex id")
    try:
        done = subprocess.run(
            ["git", "cat-file", "blob", f"{commit}:{path}"],
            cwd=repo_dir,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise WitnessVerificationError(
            f"git is not available to read the witnessed commit: {exc}"
        ) from exc
    if done.returncode != 0:
        raise WitnessVerificationError(
            f"{path} cannot be read at the witnessed commit {commit}: fetch main first "
            f"({done.stderr.decode('utf-8', 'replace').strip()[:200]})"
        )
    return done.stdout


def assignment_bytes(assignment: Any) -> bytes:
    """The committed form of an assignment: sorted keys, two-space indent, one newline."""
    return (json.dumps(assignment.model_dump(mode="json"), indent=2, sort_keys=True) + "\n").encode(
        "ascii"
    )


@dataclass(frozen=True)
class StampResult:
    mission: Mission
    path: Path
    assignment_sha256: str
    drand_round: int
    round_time_unix_s: int
    written: bool


def stamp_assignment(
    root: Path,
    job_id: str,
    *,
    witness: PushWitness,
    pulse: DrandPulse,
    assignment_id: str,
    write: bool = True,
    verify_head_blob: bool = True,
) -> StampResult:
    """Build, verify and (``write``) save the witnessed assignment of a Tier-1 mission.

    ``root`` is the checkout that holds ``data/missions/<job_id>/spec.json``. With
    ``verify_head_blob`` (the default) the spec in the witnessed commit must equal the
    working file byte for byte. An existing ``assignment.json`` is never overwritten: a
    mission is drawn once, and every later attempt reuses that draw.
    """
    root = Path(root)
    if _ASSIGNMENT_ID_RE.fullmatch(assignment_id) is None:
        raise WitnessVerificationError(
            "assignment_id must be 1-32 characters of lower-case letters, digits, '_' or '-'"
        )
    directory = root / MISSIONS_ROOT / job_id
    spec_path, target = directory / SPEC_NAME, directory / ASSIGNMENT_NAME
    if not spec_path.is_file():
        raise MissionRegistryError(f"{MISSIONS_ROOT}/{job_id}/{SPEC_NAME} does not exist")
    if target.exists():
        raise MissionRegistryError(
            f"{MISSIONS_ROOT}/{job_id}/{ASSIGNMENT_NAME} already exists: a mission is drawn "
            "once and its assignment is never replaced"
        )
    spec_bytes = spec_path.read_bytes()
    mission = parse_mission(job_id, spec_bytes)
    if mission.tier != "1_archival":
        raise MissionRegistryError(f"{job_id} is a 0_compute mission: it has no sky assignment")
    if mission.is_fixed_catalog:
        raise MissionRegistryError(
            f"{job_id} audits a fixed catalog: it draws no cones and has no sky assignment"
        )
    if verify_head_blob:
        pushed = blob_at_commit(root, witness.head_sha, f"{MISSIONS_ROOT}/{job_id}/{SPEC_NAME}")
        if pushed != spec_bytes:
            raise WitnessVerificationError(
                f"the spec at the witnessed commit {witness.head_sha} is not the spec in this "
                "tree: the witness does not cover these bytes"
            )
    round_number, scheduled = witness_round(witness)
    if pulse.round != round_number:
        raise WitnessVerificationError(
            f"the pulse is for round {pulse.round}; the witness round fixed by the server "
            f"timestamp {witness.server_created_at_utc} is {round_number}"
        )
    assignment = build_witnessed_assignment(
        spec=mission.spec,
        spec_bytes=spec_bytes,
        assignment_id=assignment_id,
        upstream_repo_id=witness.upstream_repo_id,
        workflow_run_id=witness.workflow_run_id,
        head_sha=witness.head_sha,
        server_created_at_utc=witness.server_created_at_utc,
        pulse=pulse,
    )
    raw = assignment_bytes(assignment)
    stamped = parse_mission(job_id, spec_bytes, raw)  # re-verified exactly as the gate will
    if write:
        with open(target, "xb") as handle:  # never overwrites
            handle.write(raw)
    return StampResult(
        mission=stamped,
        path=target,
        assignment_sha256=hashlib.sha256(raw).hexdigest(),
        drand_round=round_number,
        round_time_unix_s=scheduled,
        written=write,
    )
