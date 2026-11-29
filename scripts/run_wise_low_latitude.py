#!/usr/bin/env python3
"""Opt-in runner and verifier re-query helper for Pilot Mission 2 (v0.3.0d).

Tier-1 Data-Lane mission ``wise_low_latitude_crowding_boundary``: does the W3 image-centroid
screen keep its false-alarm control at 10 deg < |b| < 30 deg under the frozen Gate #1 floor?
Everything that defines the run is read from the two committed, immutable registry files and
is never edited here:

- ``data/missions/wise_low_latitude_crowding_boundary/spec.json``        (frozen Phase-0 spec)
- ``data/missions/wise_low_latitude_crowding_boundary/assignment.json``  (witnessed draw
  ``m2-001``, drand quicknet round 34385204, 6 cones)

Both digests are pinned below and re-checked through ``fermi_desk.intake.missions`` (JSON
guard, strict schema, witness round, BLS signature, seed and cone re-draw) before anything
else happens. The three artifacts the spec pins by SHA-256 (the locked Gate #1 floor, the
large-N baseline, the Gate #2 PSF) are verified the same way.

Pipeline (one code path for the rehearsal, the contributor run and the verifier re-query;
the only thing that differs is where the bytes come from):

1. Per drawn cone, in drawn order: a ``COUNT(*)`` of the cone, then the frozen ADQL template
   once (TABLEDATA VOTable, explicit ``MAXREC``). The reply is judged by ruling v0.3.0-P4:
   an explicit ``QUERY_STATUS`` ``OK``, no other status, a cleanly closed stream, and
   declared rows = ``COUNT(*)`` = decoded rows. A reply that fails ends the attempt as a
   ``technical_failure`` (the spec's stopping rule): its receipt records the transport
   fields as received and no rows, and no later cone is queried.
2. The frozen cuts, in the spec's order, on the archive's own text cells (never re-typed):
   Hephaistos candidates, locked prior samples, the star's |b| band, RUWE < 1.4, the AllWISE
   W3 SNR band [8, 20], ``cc_flags == '0000'``, ``ext_flg == 0``, 15 arcsec Gaia isolation
   (tested in the SHA-256 candidate order keyed by the witnessed seed), at most 24 stars per
   cone.
3. Per selected star: one 60 arcsec AllWISE Atlas W3 cutout from the tile of its own catalog
   row, measured with the frozen Gate #1 kernel (``models/wise_large_n.py``) against the
   Gaia DR3 position propagated to 2010.5, plus one synthetic 6 arcsec pipeline-liveness
   injection on the Gate #2 13.69 arcsec PSF (``models/wise_low_latitude.py``).
4. Exact Clopper-Pearson 3/4/5-sigma rates against the locked baseline 41/1,248 and the
   frozen decision rule, computed by ``intake/mission_math.py`` (the validator's own code).

JSON-only Data Lane: a cutout is bound by its SHA-256 and ``coadd_id``. Raw replies and FITS
cutouts live only in a gitignored cache under ``data/cache/`` with a SHA-256 manifest; they
are never written under ``artifacts/`` or ``ledger/``.

Exactly one mode must be chosen:

``--dry-run``
    100% offline, writes nothing inside the repository. Verifies the registry and the three
    pinned artifacts, validates the ADQL templates and endpoints, rehearses the whole
    pipeline on a SYNTHETIC in-memory archive (``synthetic_proxy``) over the real 6
    witnessed cones, assembles a contributor envelope with ``intake/submit.py`` in a
    temporary directory outside the repository and validates it with the validator behind
    ``fermi-desk validate --artifact-only``, then rehearses the verifier side: an independent
    re-query, ``intake/reconcile.py``, and a verifier admission checked by
    ``intake/verifier_admission.py``.
``--fetch --by <login> --attempt-id <id>``
    LIVE contributor run. Refuses a dirty tree unless ``--allow-dirty`` (then nothing can be
    submitted: a record names the exact commit that produced it). Writes
    ``runs/submissions/<job_id>/<attempt_id>/envelope/`` (``artifacts/<job_id>/<attempt_id>/``
    and ``ledger/<record_id>.json``: exactly what the pull request adds) and
    ``PR_HANDOFF.md``.
``--verify-requery --attempt-id <id>``
    LIVE verifier run. Re-queries every drawn cone and re-fetches every cutout from scratch
    into a separate cache and writes ``verifier_requery.json`` in the admission layout of
    ``fermi-desk intake admit-verifier-record``. With ``--subject-record <record_id>`` and
    ``--by`` it also reconciles the contributor's submission, replays its selection and
    cutout digests, and writes the audit note and the verifier's ledger record.

Rate-limit discipline (docs/V0_3_SPEC.md Section 5.2), enforced by ``RateLimitedClient``: one
request in flight per endpoint, a minimum spacing, at most 2 retries with jitter that honour
``Retry-After``, and a circuit breaker that opens after 3 consecutive failed attempts and
then sends nothing. A blocked or throttled run stops cleanly; it never rotates addresses.
A stopped run keeps its cache and resumes from it: a reply already received is never
requested again.

TLS verification is never disabled. Usage:
    uv run python scripts/run_wise_low_latitude.py --dry-run
    uv run python scripts/run_wise_low_latitude.py --fetch --by <login> --attempt-id <id>
    uv run python scripts/run_wise_low_latitude.py --verify-requery --attempt-id <id>
        (add --subject-record <record_id> --by <login> to write the audit record)
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr

import astropy.units as u
import numpy as np
import yaml
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS, FITSFixedWarning

from fermi_desk.errors import FermiDeskError, IntakeError, ProvenanceError
from fermi_desk.inference.engine import git_state
from fermi_desk.intake import mission_math, reconcile
from fermi_desk.intake import submit as assembly
from fermi_desk.intake.artifact_validator import EnvelopeEntry, validate_artifact_dir
from fermi_desk.intake.missions import Mission, check_pinned_artifacts, load_mission
from fermi_desk.intake.paths import ARTIFACTS_ROOT, LEDGER_ROOT, MAX_FILE_BYTES_EXCLUSIVE
from fermi_desk.intake.sampler import ConeCandidate
from fermi_desk.intake.schemas import (
    PROTOCOL_VERSION,
    VERIFIER_NOTE_NAME,
    VERIFIER_REQUERY_NAME,
    ArchivalSubmission,
    LedgerRecord,
    VerifierAuditNote,
    VerifierRequery,
)
from fermi_desk.intake.verifier_admission import DictBaseTree, validate_verifier_admission
from fermi_desk.models import unwise_fits as uf
from fermi_desk.models import wise_large_n as ln
from fermi_desk.models import wise_low_latitude as ll
from fermi_desk.queue import runners
from fermi_desk.registry import (
    load_factor_graph,
    load_large_n,
    load_sigma_sys_calibration,
    load_unwise_gate,
)

ROOT = Path(__file__).resolve().parents[1]
JOB_ID = runners.CROWDING_JOB_ID
UA = "fermi-desk-wise-low-latitude/0.3 (MIT)"
# The freeze this script runs. A registry that hashes to anything else is refused.
SPEC_SHA256 = "c3fad9d76514cd9fc36d8ebfd4dd8491771560ff1837c5540e1936832d892abd"
ASSIGNMENT_SHA256 = "dd24bcef9d537db55aa86c066afb89c6743c08a1504367b44f0f20449124ab9a"
ASSIGNMENT_ID = "m2-001"
DRAND_ROUND = 34385204
N_PINNED_ARTIFACTS = 3  # the locked floor, the large-N baseline, the Gate #2 PSF
CLAIM = "data/adversary_claims/hephaistos_candidates_d_e.yaml"
CACHE_DIR = ROOT / "data/cache/wise_low_latitude"
VERIFIER_CACHE_DIR = ROOT / "data/cache/wise_low_latitude_verifier"
SUBMISSIONS_DIR = ROOT / "runs/submissions"
VERIFIER_DIR = ROOT / "runs/verifier"
MANIFEST_NAME = "manifest.json"
BINDING_KEY = "_binding"

# Transport constants. None of them is a scientific parameter: every threshold, cut and
# template comes from the frozen spec.
MAXREC = 16_384  # row cap sent with a cone query: the envelope schema's own row ceiling
AUX_MAXREC = 1_000_000  # row cap sent with the per-cone AllWISE auxiliary query
ISOLATION_MAXREC = 2_000
MAX_TAP_BYTES = 64 * 1024 * 1024
# TABLEDATA is required: the envelope records the archive's own text cells.
TAP_FORMAT = {"ari_gaia_tap": "votable/td", "irsa_tap": "votable"}
MAX_RETRIES = 2
BREAKER_THRESHOLD = 3
DEFAULT_MIN_INTERVAL_S = 1.0
RETRY_BASE_DELAY_S = 5.0
MAX_RETRY_AFTER_S = 900.0
HTTP_TIMEOUT_S = 300.0
SYNTHETIC_ID_BASE = 9_000_000_000_000_000_000  # above every real Gaia DR3 source_id
SYNTHETIC_SEED = 20261129
SYNTHETIC_GOOD_PER_CONE = 28  # more than the 24-star cap, so the cap itself is exercised
EXIT_OK, EXIT_REFUSED, EXIT_STOPPED = 0, 1, 3

_CELL_RE = re.compile(r"[\x21-\x7e]{1,64}")
_SOURCE_ID_RE = re.compile(r"[0-9]{1,20}")
_COADD_RE = re.compile(r"[0-9]{4}[pm][0-9]{3}_ac51")
_CIRCLE_RE = re.compile(r"CIRCLE\('ICRS',\s*([-0-9.]+),\s*([-0-9.]+),\s*([-0-9.]+)\)")
_ATTEMPT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_RECORD_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,95}")
_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_OPERATOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


# ====================================================================== errors
class RunnerError(FermiDeskError):
    """The run cannot continue (a refusal; nothing was fabricated to work around it)."""


class ArchiveReplyError(RunnerError):
    """An archive reply the frozen envelope schema cannot represent faithfully."""


class TransportError(RunnerError):
    """One request failed after its bounded retries."""


class CircuitOpenError(TransportError):
    """The circuit breaker is open: no further request is sent in this run."""


class HttpFailure(Exception):
    """One failed HTTP attempt (raised by an opener; never leaves ``RateLimitedClient``)."""

    def __init__(self, status: int | None, detail: str, retry_after: float | None = None) -> None:
        super().__init__(detail)
        self.status, self.detail, self.retry_after = status, detail, retry_after


# ============================================================== rate-limit discipline
Opener = Callable[[str, bytes | None], bytes]


def urllib_opener(max_bytes: int = MAX_TAP_BYTES) -> Opener:
    """The live opener: ``urllib`` with default TLS verification and a bounded read."""

    def open_url(url: str, data: bytes | None) -> bytes:
        request = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
                body = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read(300).decode("utf-8", errors="replace")
            raise HttpFailure(
                exc.code,
                " ".join(detail.split())[:200],
                parse_retry_after(exc.headers.get("Retry-After")),
            ) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise HttpFailure(None, f"{type(exc).__name__}: {exc}"[:200]) from exc
        if len(body) > max_bytes:
            raise ArchiveReplyError(f"a reply is larger than {max_bytes} bytes; not retried")
        return body

    return open_url


def parse_retry_after(value: object) -> float | None:
    """Seconds asked for by a ``Retry-After`` header (delta-seconds or an HTTP date)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.isdigit():
        return float(text)
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class RateLimitedClient:
    """docs/V0_3_SPEC.md Section 5.2 rate-limit discipline around one opener.

    - at most one request in flight per endpoint (host), and ``min_interval`` seconds
      between the end of one request and the start of the next to the same host;
    - a failed attempt is retried at most ``max_retries`` times, after
      ``base_delay * 2**attempt`` seconds with up to 50% seeded jitter, and never sooner
      than the server's ``Retry-After``;
    - HTTP 429, 5xx and connection errors are retried; any other status (403 included) is
      not: a refusal is not argued with;
    - ``breaker_threshold`` consecutive failed attempts open the circuit: the failing call
      and every later call raise ``CircuitOpenError`` and nothing more is sent;
    - only URLs under the mission's own frozen endpoints are requested.

    ``sleep``, ``monotonic`` and ``rng`` are injected so the discipline is testable offline;
    the jitter generator is explicit and seeded (it shapes waiting time only).
    """

    def __init__(
        self,
        opener: Opener,
        *,
        allowed_prefixes: Sequence[str],
        rng: np.random.Generator,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        min_interval: float = DEFAULT_MIN_INTERVAL_S,
        max_retries: int = MAX_RETRIES,
        breaker_threshold: int = BREAKER_THRESHOLD,
        base_delay: float = RETRY_BASE_DELAY_S,
        max_retry_after: float = MAX_RETRY_AFTER_S,
    ) -> None:
        if not isinstance(rng, np.random.Generator):
            raise TypeError("rng must be an explicit numpy.random.Generator")
        if max_retries < 0 or max_retries > MAX_RETRIES:
            raise ValueError(f"max_retries must be between 0 and {MAX_RETRIES}")
        self.opener, self.rng = opener, rng
        self.allowed_prefixes = tuple(allowed_prefixes)
        self.sleep, self.monotonic = sleep, monotonic
        self.min_interval, self.max_retries = float(min_interval), int(max_retries)
        self.breaker_threshold = int(breaker_threshold)
        self.base_delay, self.max_retry_after = float(base_delay), float(max_retry_after)
        self.consecutive_failures = 0
        self.open = False
        self.n_attempts = 0
        self.n_requests: Counter[str] = Counter()
        self._in_flight: set[str] = set()
        self._last_end: dict[str, float] = {}

    def fetch(self, url: str, data: bytes | None = None) -> bytes:
        if self.open:
            raise CircuitOpenError(
                f"circuit breaker open after {self.consecutive_failures} consecutive failed "
                "attempts: no further request is sent"
            )
        if not url.startswith(self.allowed_prefixes):
            raise RunnerError(f"refusing a URL outside the mission's frozen endpoints: {url!r}")
        host = urllib.parse.urlparse(url).netloc
        if host in self._in_flight:
            raise RunnerError(f"a request to {host} is already in flight (max 1 per endpoint)")
        self._in_flight.add(host)
        try:
            return self._fetch(host, url, data)
        finally:
            self._in_flight.discard(host)
            self._last_end[host] = self.monotonic()

    def _fetch(self, host: str, url: str, data: bytes | None) -> bytes:
        last = self._last_end.get(host)
        if last is not None:
            wait = self.min_interval - (self.monotonic() - last)
            if wait > 0:
                self.sleep(wait)
        self.n_requests[host] += 1
        for attempt in range(self.max_retries + 1):
            self.n_attempts += 1
            try:
                body = self.opener(url, data)
            except HttpFailure as exc:
                self.consecutive_failures += 1
                what = f"{host}: {'HTTP ' + str(exc.status) if exc.status else 'no reply'}"
                if self.consecutive_failures >= self.breaker_threshold:
                    self.open = True
                    raise CircuitOpenError(
                        f"{what} ({exc.detail}); {self.consecutive_failures} consecutive failed "
                        "attempts: circuit breaker open, nothing more is sent"
                    ) from exc
                retryable = exc.status is None or exc.status == 429 or exc.status >= 500
                if not retryable or attempt == self.max_retries:
                    raise TransportError(f"{what} ({exc.detail})") from exc
                if exc.retry_after is not None and exc.retry_after > self.max_retry_after:
                    raise TransportError(
                        f"{what}: Retry-After {exc.retry_after:.0f} s exceeds "
                        f"{self.max_retry_after:.0f} s; stop and resume later"
                    ) from exc
                delay = self.base_delay * 2**attempt * (1.0 + float(self.rng.uniform(0.0, 0.5)))
                if exc.retry_after is not None:
                    delay = max(delay, exc.retry_after)
                self.sleep(delay)
            else:
                self.consecutive_failures = 0
                return body
        raise AssertionError("unreachable")


# ======================================================================= cache
class Cache:
    """Raw archive replies and cutouts under a SHA-256 manifest.

    ``root=None`` keeps everything in memory (dry run and tests: nothing touches the disk).
    An entry is reused only if its bytes still hash to the manifest entry. A cache is bound
    to one (spec, assignment, role): it is never reused for another freeze or shared
    between the contributor and the verifier.
    """

    def __init__(self, root: Path | None, binding: Mapping[str, str]) -> None:
        self.root = root
        self._mem: dict[str, bytes] = {}
        if root is not None:
            root.mkdir(parents=True, exist_ok=True)
        raw = self._read(MANIFEST_NAME)
        self.manifest: dict[str, Any] = json.loads(raw) if raw is not None else {}
        stored = self.manifest.get(BINDING_KEY)
        if stored is None:
            if self.manifest:
                raise ProvenanceError("the cache has entries but no binding; use an empty one")
            self.manifest[BINDING_KEY] = dict(binding)
            self._flush()
        elif stored != dict(binding):
            raise ProvenanceError(
                f"the cache at {root} was made for {stored}, not {dict(binding)}: it is never "
                "reused across freezes or roles"
            )

    def _read(self, name: str) -> bytes | None:
        if self.root is None:
            return self._mem.get(name)
        path = self.root / name
        return path.read_bytes() if path.is_file() else None

    def _write(self, name: str, data: bytes) -> None:
        if self.root is None:
            self._mem[name] = data
        else:
            (self.root / name).write_bytes(data)

    def _flush(self) -> None:
        self._write(
            MANIFEST_NAME, (json.dumps(self.manifest, indent=1, sort_keys=True) + "\n").encode()
        )

    def get(self, name: str) -> bytes | None:
        entry, raw = self.manifest.get(name), self._read(name)
        if not entry or raw is None or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            return None
        return raw

    def put(self, name: str, data: bytes, entry: Mapping[str, Any]) -> None:
        self._write(name, data)
        self.manifest[name] = {
            **entry,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
        self._flush()

    def count(self, kind: str) -> int:
        return sum(
            isinstance(entry, dict) and entry.get("kind") == kind
            for entry in self.manifest.values()
        )


def check_cache_root(path: Path, root: Path = ROOT) -> Path:
    """A cache inside the repository must sit under the gitignored ``data/cache/``."""
    resolved, repo = path.resolve(), root.resolve()
    try:
        relative = resolved.relative_to(repo)
    except ValueError:
        return resolved  # outside the repository
    if relative.parts[:2] != ("data", "cache") or len(relative.parts) < 3:
        raise RunnerError(
            f"{relative.as_posix()} is inside the repository but not under data/cache/: raw "
            "replies and FITS cutouts never enter artifacts/, ledger/ or Git"
        )
    return resolved


# ===================================================================== VOTable
@dataclass(frozen=True)
class TapReply:
    """One TAP reply, decoded without interpreting a single cell."""

    columns: tuple[str, ...]
    rows: tuple[tuple[str | None, ...], ...]
    n_tr: int
    declared_row_count: int
    query_status_leading: str | None
    query_status_trailing: str | None
    votable_complete: bool
    raw_sha256: str

    def ok(self) -> bool:
        """Status and stream only (ruling v0.3.0-P4 a-c); row counts are judged apart."""
        present = [s for s in (self.query_status_leading, self.query_status_trailing) if s]
        return bool(present) and all(s == "OK" for s in present) and self.votable_complete


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _merge_status(current: str | None, new: str) -> str:
    return new if current is None or current == "OK" else current


def parse_votable(raw: bytes) -> TapReply:
    """Decode a TABLEDATA VOTable into text cells, statuses and row counts.

    ``declared_row_count`` is the ``nrows`` attribute of the TABLE when the service writes
    one, otherwise the number of ``<TR>`` elements the stream holds. ``rows`` holds only the
    rows that decoded (one cell per FIELD), so a malformed row shows up as a count
    disagreement. A truncated or malformed stream is ``votable_complete = False``. A
    document type declaration or a binary serialization is refused outright.
    """
    digest = hashlib.sha256(raw).hexdigest()
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ArchiveReplyError("the reply carries a document type declaration; refused")
    parser = ET.XMLPullParser(events=("start", "end"))
    fields: list[str] = []
    rows: list[tuple[str | None, ...]] = []
    leading = trailing = nrows = None
    n_tr = 0
    in_table = table_seen = table_done = root_closed = False
    complete = True
    parser.feed(raw)
    try:
        parser.close()
    except ET.ParseError:
        complete = False  # truncated stream: what was decoded before the cut is still read
    try:
        for event, elem in parser.read_events():
            tag = _local(elem.tag)
            if event == "start":
                if tag == "TABLE" and not table_seen:
                    table_seen = in_table = True
                    nrows = elem.get("nrows")
                elif tag in ("BINARY", "BINARY2", "FITS"):
                    raise ArchiveReplyError(
                        f"the reply uses the {tag} serialization; TABLEDATA is required so that "
                        "cells stay the archive's own text"
                    )
                continue
            if tag == "INFO" and elem.get("name") == "QUERY_STATUS":
                value = (elem.get("value") or "").strip() or "MISSING"
                if table_done:
                    trailing = _merge_status(trailing, value)
                else:
                    leading = _merge_status(leading, value)
            elif tag == "FIELD" and in_table:
                fields.append((elem.get("name") or "").strip().lower())
            elif tag == "TR" and in_table:
                n_tr += 1
                cells = [
                    ("".join(td.itertext()).strip() or None)
                    for td in elem
                    if _local(td.tag) == "TD"
                ]
                if len(cells) == len(fields):
                    rows.append(tuple(cells))
            elif tag == "TABLE" and in_table:
                in_table, table_done = False, True
            elif tag == "VOTABLE":
                root_closed = True
    except ET.ParseError:
        complete = False
    declared = int(nrows) if isinstance(nrows, str) and nrows.isdigit() else n_tr
    return TapReply(
        tuple(fields),
        tuple(rows),
        n_tr,
        declared,
        leading,
        trailing,
        complete and root_closed,
        digest,
    )


def render_votable(
    columns: Sequence[str],
    rows: Sequence[Sequence[str | None]],
    *,
    status: str | None = "OK",
    trailing: str | None = None,
    nrows: bool = False,
    truncate: bool = False,
) -> bytes:
    """A TABLEDATA VOTable (SYNTHETIC archive and tests only)."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>']
    out.append('<VOTABLE version="1.4" xmlns="http://www.ivoa.net/xml/VOTable/v1.3">')
    out.append('<RESOURCE type="results">')
    if status is not None:
        out.append(f'<INFO name="QUERY_STATUS" value={quoteattr(status)}/>')
    out.append(f"<TABLE{f' nrows={quoteattr(str(len(rows)))}' if nrows else ''}>")
    out += [f'<FIELD name={quoteattr(c)} datatype="char" arraysize="*"/>' for c in columns]
    out.append("<DATA><TABLEDATA>")
    for row in rows:
        cells = "".join(f"<TD>{'' if v is None else xml_escape(v)}</TD>" for v in row)
        out.append(f"<TR>{cells}</TR>")
    if truncate:
        return "\n".join(out).encode("utf-8")
    out.append("</TABLEDATA></DATA></TABLE>")
    if trailing is not None:
        out.append(f'<INFO name="QUERY_STATUS" value={quoteattr(trailing)}/>')
    out.append("</RESOURCE></VOTABLE>")
    return "\n".join(out).encode("utf-8")


def transport_problems(doc: Mapping[str, Any]) -> list[str]:
    """Ruling v0.3.0-P4 on one cone query document (the codes ``intake/reconcile`` gives)."""
    problems = []
    present = [
        s for s in (doc["query_status_leading"], doc["query_status_trailing"]) if s is not None
    ]
    if not present:
        problems.append("missing_query_status")
    problems += ["overflow" if s == "OVERFLOW" else "query_error" for s in present if s != "OK"]
    if not doc["votable_complete"]:
        problems.append("votable_incomplete")
    if not doc["declared_row_count"] == doc["count_star"] == len(doc["precut_rows"]):
        problems.append("row_count_mismatch")
    if doc["maxrec"] is not None and doc["maxrec"] < doc["count_star"] + 1:
        problems.append("maxrec_too_small")
    return problems


# ============================================================== frozen mission
class Frozen(NamedTuple):
    """Everything read (never written) from the registry and the locked artifacts."""

    mission: Mission
    cones: tuple[ConeCandidate, ...]  # the drawn cones, in drawn order
    derived_seed: bytes
    floor_arcsec: float
    endpoints: dict[str, str]
    aux: dict[str, Any]
    hephaistos_ids: frozenset[str]
    prior_ids: frozenset[str]
    n_prior: dict[str, int]
    n_pins: int
    cuts: uf.ControlCuts

    @property
    def spec(self):
        return self.mission.spec

    @property
    def protocol(self):
        return self.mission.spec.image_centroid_protocol

    def binding(self, role: str) -> dict[str, str]:
        return {
            "job_id": JOB_ID,
            "spec_sha256": self.mission.spec_sha256,
            "assignment_sha256": str(self.mission.assignment_sha256),
            "role": role,
        }


def load_frozen(root: Path = ROOT) -> Frozen:
    """Load and verify the frozen mission; ``ProvenanceError`` on any drift.

    The spec and assignment must hash to the digests pinned in this script, and pass the
    registry loader (schema, witness round, BLS signature, seed, cone re-draw). The spec's
    three SHA-256 pins must hold. The frozen protocol must be the one this script
    implements: any constant that differs is a refusal, never a silent substitution.
    """
    mission = load_mission(root, JOB_ID)
    if mission is None:
        raise ProvenanceError(f"no mission spec at data/missions/{JOB_ID}/spec.json")
    if mission.spec_sha256 != SPEC_SHA256:
        raise ProvenanceError(
            f"spec.json hashes to {mission.spec_sha256}, not the frozen {SPEC_SHA256}"
        )
    if mission.assignment is None or mission.assignment_sha256 != ASSIGNMENT_SHA256:
        raise ProvenanceError(
            f"assignment.json hashes to {mission.assignment_sha256}, not the witnessed "
            f"{ASSIGNMENT_SHA256}"
        )
    assignment, spec, protocol = (
        mission.assignment,
        mission.spec,
        mission.spec.image_centroid_protocol,
    )
    if (assignment.assignment_id, assignment.drand_round) != (ASSIGNMENT_ID, DRAND_ROUND):
        raise ProvenanceError("the assignment is not m2-001 of drand round 34385204")
    n_pins = check_pinned_artifacts(mission, root)
    if n_pins != N_PINNED_ARTIFACTS:
        raise ProvenanceError(f"the spec pins {n_pins} artifacts; expected {N_PINNED_ARTIFACTS}")
    if protocol is None:
        raise ProvenanceError("the spec freezes no image_centroid_protocol")

    pool = {cone.cone_id: cone for cone in spec.pool()}
    cones = tuple(pool[cone_id] for cone_id in mission.assigned_cones)
    floor = next(f for f in spec.frozen_calibration_floors if f.floor_id == protocol.floor_id)
    cuts = uf.ControlCuts(min_abs_b=ll.BAND_MIN_ABS_B)
    control = protocol.injection_control
    frozen_constants = (
        (len(cones), spec.max_cones, "number of drawn cones"),
        (protocol.w3_fwhm_arcsec, ln.W3_FWHM.to_value(u.arcsec), "W3 FWHM"),
        (protocol.pixel_scale_arcsec, ln.ATLAS_PIXEL_SCALE.to_value(u.arcsec), "pixel scale"),
        (protocol.cutout_size_arcsec, ln.CUTOUT_SIZE.to_value(u.arcsec), "cutout size"),
        (protocol.centroid_iterations, ln.CENTROID_ITERATIONS, "centroid iterations"),
        (protocol.core_radius_fwhm, ln.CORE_RADIUS_FWHM, "core radius"),
        (protocol.measurement_epoch, f"J{ln.ALLWISE_MEAN_EPOCH_YR}", "measurement epoch"),
        (protocol.w3snr_min, cuts.w3snr_min, "W3 SNR minimum"),
        (protocol.w3snr_max, cuts.w3snr_max, "W3 SNR maximum"),
        (protocol.isolation_radius_arcsec, cuts.isolation.to_value(u.arcsec), "isolation"),
        (control.shift_arcsec, ll.INJECTION_SHIFT.to_value(u.arcsec), "injection shift"),
        (control.psf_fwhm_arcsec, ll.INJECTION_PSF_FWHM.to_value(u.arcsec), "injection PSF"),
        (tuple(protocol.sigma_levels), ln.SIGMA_LEVELS, "sigma levels"),
        (protocol.fits_in_git, False, "fits_in_git"),
    )
    for got, want, name in frozen_constants:
        if got != want:
            raise ProvenanceError(f"the frozen {name} is {got!r}; this runner implements {want!r}")
    endpoints = {e.service_id: e.url for e in spec.service_endpoints}
    aux = {q.query_id: q for q in spec.auxiliary_queries}
    if set(aux) != {"allwise_w3_band", "gaia_isolation"} or spec.adql_service_id not in endpoints:
        raise ProvenanceError("the spec's queries are not the ones this runner implements")

    graph = load_factor_graph(root)
    survey = next(s for s in graph.surveys.values() if s.channel == "infrared")
    gate1 = load_sigma_sys_calibration(survey, root)
    unwise = load_unwise_gate(survey, root)
    large = load_large_n(survey, root)
    if gate1 is None or unwise is None or large is None:
        raise ProvenanceError("the locked Gate #1, unWISE and large-N samples must be pinned")
    if floor.value != gate1.sigma_sys.to_value(u.arcsec):
        raise ProvenanceError("the frozen floor is not the locked Gate #1 sigma_sys")
    prior = {
        "gate1": {str(int(c.gaia_dr3_source_id)) for c in gate1.record.controls},
        "unwise": {str(c.gaia_dr3_source_id) for c in unwise.record.sample.controls},
        "large_n": {str(c.gaia_dr3_source_id) for c in large.record.sample.controls},
    }
    claim = yaml.safe_load((root / CLAIM).read_text("utf-8"))
    return Frozen(
        mission=mission,
        cones=cones,
        derived_seed=bytes.fromhex(assignment.derived_seed_sha256),
        floor_arcsec=floor.value,
        endpoints=endpoints,
        aux=aux,
        hephaistos_ids=frozenset(str(int(c["gaia_dr3_source_id"])) for c in claim["candidates"]),
        prior_ids=frozenset().union(*prior.values()),
        n_prior={name: len(ids) for name, ids in prior.items()},
        n_pins=n_pins,
        cuts=cuts,
    )


# ============================================================ queries and requests
def main_adql(frozen: Frozen, cone: ConeCandidate) -> str:
    return reconcile.render_adql(frozen.spec.adql_template or "", cone)


def count_star_adql(adql: str) -> str:
    """``SELECT COUNT(*)`` over exactly the FROM / WHERE of a rendered template.

    The spec freezes the data query; its ``COUNT(*)`` twin is derived mechanically: the
    select list is replaced and the trailing ``ORDER BY`` removed. Nothing else changes.
    """
    head, sep, rest = adql.partition(" FROM ")
    body, order, _ = rest.rpartition(" ORDER BY ")
    if not head.startswith("SELECT ") or not sep or not order:
        raise RunnerError("the ADQL template is not SELECT ... FROM ... ORDER BY ...")
    return f"SELECT COUNT(*) AS n FROM {body}"


def aux_adql(frozen: Frozen, cone: ConeCandidate) -> str:
    return reconcile.render_adql(frozen.aux["allwise_w3_band"].adql_template, cone)


def isolation_adql(frozen: Frozen, ra_deg: float, dec_deg: float) -> str:
    """The per-candidate isolation cone: position to 7 decimals, radius 0.0041667 deg."""
    radius = frozen.cuts.isolation.to_value(u.deg)
    cone = ConeCandidate("iso", f"{ra_deg:.7f}", f"{dec_deg:.7f}", f"{radius:.7f}")
    return reconcile.render_adql(frozen.aux["gaia_isolation"].adql_template, cone)


def cutout_url(frozen: Frozen, coadd_id: str, ra_deg: float, dec_deg: float) -> str:
    if _COADD_RE.fullmatch(coadd_id) is None:
        raise ArchiveReplyError(f"unexpected AllWISE coadd_id {coadd_id!r}")
    return frozen.protocol.cutout_url_template.format(
        coadd2=coadd_id[:2], coadd4=coadd_id[:4], coadd_id=coadd_id, ra=ra_deg, dec=dec_deg
    )


def tap_body(service_id: str, adql: str, maxrec: int) -> bytes:
    return urllib.parse.urlencode(
        {
            "REQUEST": "doQuery",
            "LANG": "ADQL",
            "FORMAT": TAP_FORMAT[service_id],
            "MAXREC": str(maxrec),
            "QUERY": adql,
        }
    ).encode("ascii")


def validate_templates(frozen: Frozen) -> list[str]:
    """Offline checks of every template and endpoint; returns one line per check passed."""
    spec, protocol = frozen.spec, frozen.protocol
    lines = []
    for service_id, url in sorted(frozen.endpoints.items()):
        if not url.startswith("https://"):
            raise RunnerError(f"endpoint {service_id} is not https")
    needed = {spec.adql_service_id, protocol.image_service_id}
    needed |= {q.service_id for q in frozen.aux.values()}
    if not needed <= set(frozen.endpoints) or not {spec.adql_service_id, "irsa_tap"} <= set(
        TAP_FORMAT
    ):
        raise RunnerError("a template names a service the spec gives no endpoint for")
    lines.append(f"{len(frozen.endpoints)} https endpoints, each named by a frozen template")
    if not protocol.cutout_url_template.startswith(frozen.endpoints[protocol.image_service_id]):
        raise RunnerError("the cutout URL template is not under the frozen image endpoint")
    lines.append("cutout URL template sits under the frozen irsa_ibe endpoint")
    tables = {(t.service_id, t.table_name) for t in spec.pinned_tables}
    for cone in frozen.cones:
        for service_id, adql in (
            (spec.adql_service_id, main_adql(frozen, cone)),
            (spec.adql_service_id, count_star_adql(main_adql(frozen, cone))),
            ("irsa_tap", aux_adql(frozen, cone)),
            ("irsa_tap", count_star_adql(aux_adql(frozen, cone))),
        ):
            if "{" in adql or "}" in adql:
                raise RunnerError(f"cone {cone.cone_id}: an ADQL placeholder was not rendered")
            circle = _CIRCLE_RE.search(adql)
            if circle is None or circle.groups() != (cone.ra_deg, cone.dec_deg, cone.radius_deg):
                raise RunnerError(f"cone {cone.cone_id}: the rendered circle is not the cone")
            if not any(sid == service_id and name in adql for sid, name in tables):
                raise RunnerError(f"cone {cone.cone_id}: a query names no pinned table")
    lines.append(
        f"{4 * len(frozen.cones)} cone queries rendered (data + COUNT(*) on both services): "
        "no placeholder left, the circle is the drawn cone, every query names a pinned table"
    )
    probe = isolation_adql(frozen, 123.456789012, -12.345678901)
    if _CIRCLE_RE.search(probe).groups() != ("123.4567890", "-12.3456789", "0.0041667"):
        raise RunnerError("the isolation cone is not (ra, dec to 7 decimals, 0.0041667 deg)")
    lines.append("isolation query renders ra, dec to 7 decimals and radius 0.0041667 deg")
    select = (spec.adql_template or "").partition(" FROM ")[0]
    wanted = ", ".join(f"gs.{c}" for c in ["source_id", *spec.science_columns[:-1]])
    if select != f"SELECT {wanted}, xm.{spec.science_columns[-1]}":
        raise RunnerError("the template's select list is not source_id + science_columns")
    lines.append(f"select list is source_id + the {len(spec.science_columns)} science columns")
    return lines


# =============================================================== archive access
class Archive:
    """Cached, logged access to the three services through one transport."""

    def __init__(
        self,
        frozen: Frozen,
        fetch: Callable[[str, bytes | None], bytes],
        cache: Cache,
        *,
        clock: Callable[[], str],
    ) -> None:
        self.frozen, self._fetch, self.cache, self.clock = frozen, fetch, cache, clock
        self.n_sent: Counter[str] = Counter()
        self.n_cached: Counter[str] = Counter()

    def _get(self, kind: str, label: str, url: str, body: bytes | None, ext: str) -> bytes:
        key = hashlib.sha256(url.encode() + b"\0" + (body or b"")).hexdigest()[:24]
        name = f"{kind}_{label}_{key}.{ext}"
        hit = self.cache.get(name)
        if hit is not None:
            self.n_cached[kind] += 1
            return hit
        if kind == "cone_data" and self.n_sent[kind] >= self.frozen.spec.max_cones:
            raise RunnerError("more cone data queries than drawn cones: single pass only")
        data = self._fetch(url, body)
        self.n_sent[kind] += 1
        self.cache.put(
            name,
            data,
            {
                "kind": kind,
                "label": label,
                "url": url,
                "request_sha256": hashlib.sha256(body or b"").hexdigest(),
                "fetched_at_utc": self.clock(),
            },
        )
        return data

    def tap(self, kind: str, label: str, service_id: str, adql: str, maxrec: int) -> TapReply:
        raw = self._get(
            kind,
            label,
            self.frozen.endpoints[service_id],
            tap_body(service_id, adql, maxrec),
            "vot",
        )
        return parse_votable(raw)

    def count(self, kind: str, label: str, service_id: str, adql: str) -> int:
        reply = self.tap(kind, label, service_id, count_star_adql(adql), 10)
        if not reply.ok() or len(reply.rows) != 1 or len(reply.rows[0]) != 1:
            raise ArchiveReplyError(f"{label}: the COUNT(*) reply is not one OK row")
        value = reply.rows[0][0] or ""
        if not value.isdigit():
            raise ArchiveReplyError(f"{label}: COUNT(*) returned {value!r}")
        return int(value)

    def cutout(self, source_id: str, url: str) -> bytes:
        return self._get("cutout", source_id, url, None, "fits")


# ==================================================================== pipeline
def _cell(value: str | None, what: str) -> str | None:
    if value is not None and _CELL_RE.fullmatch(value) is None:
        raise ArchiveReplyError(f"{what}: cell {value[:80]!r} is not 1-64 printable ASCII chars")
    return value


def _float(value: str | None, what: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ArchiveReplyError(f"{what} is {value!r}, not a number") from None
    if not math.isfinite(number):
        raise ArchiveReplyError(f"{what} is not finite")
    return number


def propagate(
    ra_deg: float, dec_deg: float, pmra: float, pmdec: float, ref_epoch: float
) -> tuple[float, float]:
    """Gaia position at the AllWISE mean epoch 2010.5, proper motion only (Gate #1)."""
    dt = ln.ALLWISE_MEAN_EPOCH_YR - ref_epoch
    dec = dec_deg + pmdec * dt / 3.6e6
    ra = ra_deg + pmra * dt / 3.6e6 / math.cos(math.radians(dec_deg))
    return ra % 360.0, dec


def measure_cutout(data: bytes, ra_deg: float, dec_deg: float) -> dict[str, Any]:
    """The Gate #1 centroid measurement on one cutout reply.

    Returns ``{status, w3_centroid_ra_deg, w3_centroid_dec_deg}``; the centroid is ``None``
    unless the status is ``measured``.
    """
    empty = {"w3_centroid_ra_deg": None, "w3_centroid_dec_deg": None}
    if not data.startswith(b"SIMPLE"):
        return {"status": "unusable_cutout", **empty}
    try:
        with fits.open(io.BytesIO(data)) as hdul, warnings.catch_warnings():
            warnings.simplefilter("ignore", FITSFixedWarning)
            image = np.asarray(hdul[0].data, float)
            wcs = WCS(hdul[0].header)
        measured = ln.measure_w3_centroid(image, wcs, ra_deg * u.deg, dec_deg * u.deg)
    except ln.CentroidMeasurementError as exc:
        status = "centroid_diverged" if exc.kind == "centroid_diverged" else "unusable_cutout"
        return {"status": status, **empty}
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return {"status": "unusable_cutout", **empty}  # truncated or malformed FITS
    return {
        "status": "measured",
        "w3_centroid_ra_deg": float(measured["w3_centroid_ra_deg"]),
        "w3_centroid_dec_deg": float(measured["w3_centroid_dec_deg"]),
    }


def classify_rows(
    frozen: Frozen,
    cone_id: str,
    rows: Sequence[Mapping[str, Any]],
    allwise: Mapping[str, Mapping[str, str | None]],
) -> tuple[list[str | None], list[dict[str, Any]]]:
    """Catalog cuts of one cone, in the spec's order: the first failing cut names the row.

    Returns ``(reasons, candidates)``: one reason per pre-cut row (``None`` when the row
    passed every catalog cut) and the passing rows as candidates in the seeded candidate
    order (``mission_math.candidate_order_key``), ready for the isolation test.
    """
    columns = list(frozen.spec.science_columns)
    cuts = frozen.cuts
    lo, hi = ll.BAND_MIN_ABS_B.to_value(u.deg), ll.BAND_MAX_ABS_B.to_value(u.deg)
    reasons: list[str | None] = []
    candidates: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        sid = row["source_id"]
        cells = dict(zip(columns, row["science_values"], strict=True))
        what = f"cone {cone_id} source {sid}"
        b_deg = _float(cells["b"], f"{what} b")
        ruwe = None if cells["ruwe"] is None else _float(cells["ruwe"], f"{what} ruwe")
        aw = allwise.get(cells["original_ext_source_id"] or "")
        if sid in frozen.hephaistos_ids:
            reason = "hephaistos_candidate"
        elif sid in frozen.prior_ids:
            reason = "prior_sample_star"
        elif not lo < abs(b_deg) < hi:
            reason = "star_abs_b_band"
        elif ruwe is None or not ruwe < cuts.ruwe_max:
            reason = "ruwe"
        elif aw is None:
            reason = "w3_snr_band"
        else:
            w3snr = _float(aw["w3snr"], f"{what} w3snr")
            probe = {
                "b_deg": b_deg,
                "ruwe": ruwe,
                "w3snr": w3snr,
                "cc_flags": aw["cc_flags"] or "",
                "ext_flg": int(_float(aw["ext_flg"], f"{what} ext_flg")),
                "n_gaia_neighbours": None,
            }
            _, _, in_band, cc_ok, ext_ok, _ = cuts.passes(probe)  # the Gate #1 predicates
            reason = (
                "w3_snr_band"
                if not in_band
                else "cc_flags_0000"
                if not cc_ok
                else "ext_flg_0"
                if not ext_ok
                else None
            )
            if reason is None:
                candidates.append(
                    {
                        "index": index,
                        "source_id": sid,
                        "cells": cells,
                        "allwise": aw,
                        "w3snr": w3snr,
                    }
                )
        reasons.append(reason)
    ids = [c["source_id"] for c in candidates]
    if len(set(ids)) != len(ids):
        raise ArchiveReplyError(
            f"cone {cone_id}: a source passes every catalog cut in more than one join row; the "
            "frozen spec defines no cut for a duplicated candidate"
        )
    candidates.sort(
        key=lambda c: mission_math.candidate_order_key(frozen.derived_seed, cone_id, c["source_id"])
    )
    return reasons, candidates


def _allwise_rows(reply: TapReply, label: str) -> dict[str, dict[str, str | None]]:
    if "designation" not in reply.columns:
        raise ArchiveReplyError(f"{label}: the AllWISE reply has no designation column")
    out: dict[str, dict[str, str | None]] = {}
    for row in reply.rows:
        cells = dict(zip(reply.columns, row, strict=True))
        designation = cells["designation"]
        if designation is None or designation in out:
            raise ArchiveReplyError(f"{label}: empty or repeated AllWISE designation")
        out[designation] = cells
    return out


def run_cone(frozen: Frozen, cone: ConeCandidate, archive: Archive) -> tuple[dict, list[dict]]:
    """One drawn cone: ``(receipt, stars)``. A failed transfer returns a rowless receipt."""
    spec, protocol, cid = frozen.spec, frozen.protocol, cone.cone_id
    adql = main_adql(frozen, cone)
    count_star = archive.count("cone_count", cid, spec.adql_service_id, adql)
    reply = archive.tap("cone_data", cid, spec.adql_service_id, adql, MAXREC)
    expected = ("source_id", *spec.science_columns)
    if reply.votable_complete and reply.columns and reply.columns != expected:
        raise ArchiveReplyError(f"cone {cid}: columns {reply.columns} are not {expected}")
    rows = [
        {
            "source_id": row[0] or "",
            "science_values": [_cell(v, f"cone {cid} source {row[0]}") for v in row[1:]],
        }
        for row in reply.rows
    ]
    for row in rows:
        if _SOURCE_ID_RE.fullmatch(row["source_id"]) is None:
            raise ArchiveReplyError(f"cone {cid}: source_id {row['source_id']!r} is not decimal")
    receipt: dict[str, Any] = {
        "cone_id": cid,
        "count_star": count_star,
        "declared_row_count": reply.declared_row_count,
        "maxrec": MAXREC,
        "votable_complete": reply.votable_complete,
        "query_status_leading": reply.query_status_leading,
        "query_status_trailing": reply.query_status_trailing,
        "precut_rows": rows,
        "adql": adql,
        "raw_response_sha256": reply.raw_sha256,
    }
    transfer_failed = bool(transport_problems(receipt))
    if transfer_failed:
        # Rows of an incomplete transfer are not evidence: none is recorded, none is cut.
        receipt["precut_rows"] = rows = []
    ids = [row["source_id"] for row in rows]
    receipt.update(
        precut_multiset_sha256=reconcile.precut_multiset_sha256(cid, ids),
        science_multiset_sha256=reconcile.science_multiset_sha256(
            cid, spec.science_columns, [(r["source_id"], r["science_values"]) for r in rows]
        ),
        n_distinct_sources=len(set(ids)),
        join_multiplicity=reconcile.join_multiplicity(ids),
    )
    if transfer_failed:
        receipt.update(exclusion_counts={}, n_after_cuts=0)
        return receipt, []

    aux = aux_adql(frozen, cone)
    aux_count = archive.count("allwise_count", cid, "irsa_tap", aux)
    aux_reply = archive.tap("allwise_data", cid, "irsa_tap", aux, AUX_MAXREC)
    if not aux_reply.ok() or not aux_reply.declared_row_count == aux_count == len(aux_reply.rows):
        raise ArchiveReplyError(
            f"cone {cid}: the AllWISE auxiliary query is incomplete (statuses "
            f"{aux_reply.query_status_leading!r}/{aux_reply.query_status_trailing!r}, "
            f"{len(aux_reply.rows)} rows, COUNT(*) {aux_count})"
        )
    allwise = _allwise_rows(aux_reply, f"cone {cid}")
    reasons, candidates = classify_rows(frozen, cid, rows, allwise)

    selected: list[dict[str, Any]] = []
    for candidate in candidates:
        if len(selected) >= protocol.max_stars_per_cone:
            reasons[candidate["index"]] = "per_cone_cap"  # never examined: the cap was reached
            continue
        sid, cells = candidate["source_id"], candidate["cells"]
        ra = _float(cells["ra"], f"source {sid} ra")
        dec = _float(cells["dec"], f"source {sid} dec")
        iso = archive.tap(
            "isolation",
            sid,
            frozen.aux["gaia_isolation"].service_id,
            isolation_adql(frozen, ra, dec),
            ISOLATION_MAXREC,
        )
        if (
            not iso.ok()
            or iso.declared_row_count != len(iso.rows)
            or "source_id" not in iso.columns
        ):
            raise ArchiveReplyError(f"source {sid}: the isolation query is incomplete")
        column = iso.columns.index("source_id")
        if sum(row[column] != sid for row in iso.rows) > 0:
            reasons[candidate["index"]] = "gaia_neighbour_within_isolation"
            continue
        selected.append(candidate)

    stars = [measure_star(frozen, cid, candidate, archive) for candidate in selected]
    known = [cut.cut_id for cut in spec.cuts]
    counts = Counter(reason for reason in reasons if reason is not None)
    receipt.update(
        exclusion_counts={cut_id: counts[cut_id] for cut_id in known if counts[cut_id]},
        n_after_cuts=len(stars),
    )
    return receipt, stars


def measure_star(frozen: Frozen, cone_id: str, candidate: Mapping, archive: Archive) -> dict:
    """One selected star: its cutout digest, the frozen measurement and its liveness control."""
    sid, cells, aw = candidate["source_id"], candidate["cells"], candidate["allwise"]
    what = f"source {sid}"
    ra, dec = propagate(
        _float(cells["ra"], f"{what} ra"),
        _float(cells["dec"], f"{what} dec"),
        0.0 if cells["pmra"] is None else _float(cells["pmra"], f"{what} pmra"),
        0.0 if cells["pmdec"] is None else _float(cells["pmdec"], f"{what} pmdec"),
        _float(cells["ref_epoch"], f"{what} ref_epoch"),
    )
    coadd_id = aw.get("coadd_id") or ""
    data = archive.cutout(sid, cutout_url(frozen, coadd_id, ra, dec))
    if not data:
        raise ArchiveReplyError(f"{what}: the cutout reply is empty")
    measured = measure_cutout(data, ra, dec)
    offset = recovered = None
    if measured["status"] == "measured":
        offset = mission_math.separation_arcsec(
            ra, dec, measured["w3_centroid_ra_deg"], measured["w3_centroid_dec_deg"]
        )
        recovered = bool(
            ll.injection_control_recovered(
                frozen.derived_seed,
                sid,
                ra * u.deg,
                dec * u.deg,
                candidate["w3snr"],
                frozen.floor_arcsec * u.arcsec,
            )
        )
    catalog_offset = None
    if aw.get("ra") is not None and aw.get("dec") is not None:
        catalog_offset = mission_math.separation_arcsec(
            ra,
            dec,
            _float(aw["ra"], f"{what} AllWISE ra"),
            _float(aw["dec"], f"{what} AllWISE dec"),
        )
    return {
        "cone_id": cone_id,
        "source_id": sid,
        "allwise_designation": aw["designation"],
        "coadd_id": coadd_id,
        "cutout_sha256": hashlib.sha256(data).hexdigest(),
        "cutout_bytes": len(data),
        "status": measured["status"],
        "w3snr": candidate["w3snr"],
        "gaia_ra_epoch_deg": ra,
        "gaia_dec_epoch_deg": dec,
        "w3_centroid_ra_deg": measured["w3_centroid_ra_deg"],
        "w3_centroid_dec_deg": measured["w3_centroid_dec_deg"],
        "offset_arcsec": offset,
        "allwise_catalog_offset_arcsec": catalog_offset,
        "injection_recovered": recovered,
    }


@dataclass
class RunResult:
    """What one pass over the drawn cones produced."""

    receipts: list[dict] = field(default_factory=list)
    stars: list[dict] = field(default_factory=list)
    ended_by: str | None = None  # the transfer failure that ended the attempt, if any
    n_sent: dict[str, int] = field(default_factory=dict)
    n_cached: dict[str, int] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return self.ended_by is None


def run_pipeline(
    frozen: Frozen, archive: Archive, *, progress: Callable[[str], None] = lambda _line: None
) -> RunResult:
    """Every drawn cone once, in drawn order. Stops at the first failed cone transfer."""
    result = RunResult()
    try:
        for cone in frozen.cones:
            receipt, stars = run_cone(frozen, cone, archive)
            result.receipts.append(receipt)
            result.stars += stars
            problems = transport_problems(receipt)
            if problems:
                result.ended_by = f"cone {cone.cone_id}: {', '.join(problems)}"
                progress(f"      {cone.cone_id}: transfer failed ({', '.join(problems)}); stop")
                break
            excluded = sum(receipt["exclusion_counts"].values())
            progress(
                f"      {cone.cone_id}: COUNT(*) {receipt['count_star']}, "
                f"{len(receipt['precut_rows'])} pre-cut rows, {excluded} excluded, "
                f"{len(stars)} selected"
            )
    finally:
        result.n_sent, result.n_cached = dict(archive.n_sent), dict(archive.n_cached)
    return result


def submission_doc(frozen: Frozen, result: RunResult, attempt_id: str) -> dict[str, Any]:
    """The ``ArchivalSubmission`` document of a run (every number from the stars)."""
    protocol = frozen.protocol
    return {
        "protocol_version": PROTOCOL_VERSION,
        "job_id": JOB_ID,
        "attempt_id": attempt_id,
        "science_columns": list(frozen.spec.science_columns),
        "cones": result.receipts,
        "control_summary": mission_math.w3_control_summary(result.stars),
        "w3_centroid": {
            "floor_arcsec": frozen.floor_arcsec,
            "stars": result.stars,
            "summary": mission_math.w3_summary(
                result.stars,
                floor_arcsec=frozen.floor_arcsec,
                w3_fwhm_arcsec=protocol.w3_fwhm_arcsec,
                three_sigma_false_alarm=protocol.three_sigma_false_alarm,
                baseline_flagged=protocol.baseline.n_flagged,
                baseline_stars=protocol.baseline.n_stars,
            ),
        },
    }


def requery_doc(frozen: Frozen, result: RunResult) -> dict[str, Any]:
    """The ``VerifierRequery`` document of a run: the cone transfers and pre-cut rows only."""
    keys = (
        "cone_id",
        "count_star",
        "declared_row_count",
        "maxrec",
        "votable_complete",
        "query_status_leading",
        "query_status_trailing",
        "precut_rows",
    )
    return {
        "protocol_version": PROTOCOL_VERSION,
        "job_id": JOB_ID,
        "science_columns": list(frozen.spec.science_columns),
        "cones": [{key: receipt[key] for key in keys} for receipt in result.receipts],
    }


# ======================================================== verifier replay and admission
_PARITY_FIELDS = ("allwise_designation", "coadd_id", "cutout_sha256", "cutout_bytes", "status")
_PARITY_NUMBERS = (
    "w3snr",
    "gaia_ra_epoch_deg",
    "gaia_dec_epoch_deg",
    "w3_centroid_ra_deg",
    "w3_centroid_dec_deg",
    "offset_arcsec",
    "allwise_catalog_offset_arcsec",
)


def replay_parity(subject: Mapping[str, Any], replay: Mapping[str, Any]) -> list[dict[str, str]]:
    """Differences between a submission and the verifier's own replay of it.

    Compares what reconciliation of the pre-cut rows does not: the selected stars of every
    cone in order, each cutout digest, each measurement, the per-cone cut accounting and the
    summary. An empty list is parity. Codes: ``selection_mismatch``,
    ``cutout_digest_mismatch``, ``measurement_mismatch``, ``cut_accounting_mismatch``,
    ``summary_mismatch``.
    """
    findings: list[dict[str, str]] = []
    mine = {c["cone_id"]: c for c in subject["cones"]}
    for theirs in replay["cones"]:
        cid = theirs["cone_id"]
        cone = mine.get(cid)
        if cone is None:
            continue  # reconciliation reports a missing cone
        if (cone["exclusion_counts"], cone["n_after_cuts"]) != (
            theirs["exclusion_counts"],
            theirs["n_after_cuts"],
        ):
            findings.append(
                {
                    "code": "cut_accounting_mismatch",
                    "where": cid,
                    "detail": f"submitted {cone['exclusion_counts']} keeping "
                    f"{cone['n_after_cuts']}; replay {theirs['exclusion_counts']} keeping "
                    f"{theirs['n_after_cuts']}",
                }
            )
    a, b = subject["w3_centroid"]["stars"], replay["w3_centroid"]["stars"]
    order_a = [(s["cone_id"], s["source_id"]) for s in a]
    order_b = [(s["cone_id"], s["source_id"]) for s in b]
    if order_a != order_b:
        extra = sorted(set(order_a) - set(order_b))[:5]
        missing = sorted(set(order_b) - set(order_a))[:5]
        findings.append(
            {
                "code": "selection_mismatch",
                "where": "stars",
                "detail": f"submitted {len(a)} stars, replay {len(b)}; only submitted: {extra}; "
                f"only replayed: {missing}",
            }
        )
    theirs_by_id = {s["source_id"]: s for s in b}
    for star in a:
        other = theirs_by_id.get(star["source_id"])
        if other is None:
            continue
        if star["cutout_sha256"] != other["cutout_sha256"]:
            findings.append(
                {
                    "code": "cutout_digest_mismatch",
                    "where": star["source_id"],
                    "detail": f"submitted {star['cutout_sha256'][:16]}..., re-fetched "
                    f"{other['cutout_sha256'][:16]}...",
                }
            )
        same = all(star[k] == other[k] for k in _PARITY_FIELDS if k != "cutout_sha256") and all(
            mission_math.close_enough(star[k], other[k], mission_math.OFFSET_TOLERANCE_ARCSEC)
            for k in _PARITY_NUMBERS
        )
        if not same or star["injection_recovered"] != other["injection_recovered"]:
            findings.append(
                {
                    "code": "measurement_mismatch",
                    "where": star["source_id"],
                    "detail": "status, positions, offset or injection control differ on replay",
                }
            )
    if subject["w3_centroid"]["summary"] != replay["w3_centroid"]["summary"] and not findings:
        findings.append(
            {"code": "summary_mismatch", "where": "summary", "detail": "summaries differ"}
        )
    return findings


def assemble_verifier_admission(
    mission: Mission,
    *,
    subject_ledger: Mapping[str, Any],
    subject_submission: bytes,
    requery: Mapping[str, Any],
    parity: Sequence[Mapping[str, str]],
    operator: str,
    attempt_id: str,
    record_id: str,
    code_git_sha: str,
    created_at_utc: str,
    harness: Mapping[str, Any] | None = None,
) -> tuple[dict[str, bytes], reconcile.ReconciliationReport]:
    """A verifier's archive-audit admission about one contributor record.

    ``{path: bytes}`` in the layout ``fermi-desk intake admit-verifier-record`` reads:
    ``artifacts/<job_id>/<attempt_id>/verifier_requery.json``, ``audit_note.json`` and
    ``ledger/<record_id>.json``. The audit is recomputed here exactly as the admission
    recomputes it (``reconcile_archival_submission``); the record claims
    ``archive_audited(k/K)`` for the ``k`` cones the re-query covers with a complete
    transfer and closes the job only for a passing 100% audit of a ``qualified_null``.
    A replay that does not reproduce the submission is refused here: recording drift or a
    correction is a maintainer's decision, not this helper's.
    """
    if parity:
        raise RunnerError(
            f"the replay does not reproduce the submission ({len(parity)} difference(s), first: "
            f"{parity[0]['code']} at {parity[0]['where']}): no audit record is assembled"
        )
    if _GIT_SHA_RE.fullmatch(code_git_sha) is None:
        raise RunnerError(f"code_git_sha is {code_git_sha!r}, not a commit id")
    if _ATTEMPT_RE.fullmatch(attempt_id) is None or _RECORD_RE.fullmatch(record_id) is None:
        raise RunnerError("attempt_id / record_id are not valid identifiers")
    if attempt_id == subject_ledger["attempt_id"] or record_id == subject_ledger["record_id"]:
        raise RunnerError("a verifier record has its own attempt_id and record_id")
    submission = ArchivalSubmission.model_validate_json(subject_submission)
    parsed = VerifierRequery.model_validate_json(assembly.dumps(requery))
    assigned = list(mission.assigned_cones)
    report = reconcile.reconcile_archival_submission(
        submission,
        parsed,
        assigned_cones=assigned,
        rules=mission.spec.recovery_control_rules,
        criteria=mission.spec.qualified_null_criteria,
        spec=mission.spec,
    )
    broken = {f.cone_id for f in report.findings if f.code.startswith("verifier_")}
    requeried = {cone.cone_id for cone in parsed.cones}
    n_audited = sum(cone in requeried and cone not in broken for cone in assigned)
    audit_passed = report.qualified_null_eligible and n_audited == len(assigned)
    subject_outcome = subject_ledger["scientific_outcome"]
    controlled = subject_outcome in (
        "qualified_null",
        "qualified_failed_screen",
        "positive_candidate",
    )
    root = f"{ARTIFACTS_ROOT}/{mission.job_id}/{attempt_id}"
    files = {f"{root}/{VERIFIER_REQUERY_NAME}": assembly.dumps(requery)}
    requery_sha256 = hashlib.sha256(files[f"{root}/{VERIFIER_REQUERY_NAME}"]).hexdigest()
    codes = sorted({f.code for f in report.findings})
    note = {
        "protocol_version": PROTOCOL_VERSION,
        "job_id": mission.job_id,
        "attempt_id": attempt_id,
        "record_id": record_id,
        "subject_record_id": subject_ledger["record_id"],
        "subject_attempt_id": subject_ledger["attempt_id"],
        "kind": "archive_audit",
        "statement": (
            f"Independent re-query of {len(requeried)} of {len(assigned)} drawn cones "
            f"({n_audited} with a complete transfer) by scripts/run_wise_low_latitude.py "
            f"--verify-requery at {code_git_sha}. Reconciliation of the complete pre-cut "
            f"multisets, COUNT(*) and science cells: {report.classification}"
            f"{' (' + ', '.join(codes) + ')' if codes else ''}; {report.n_rows_submitted} "
            f"submitted rows, {report.n_rows_verifier} re-queried rows. Replay of the "
            "selection, cutout SHA-256 digests, measurements and summary from separately "
            "fetched cutouts: reproduced."
        ),
        "n_cones_audited": n_audited,
        "n_cones_assigned": len(assigned),
        "requery_sha256": requery_sha256,
    }
    VerifierAuditNote.model_validate_json(assembly.dumps(note))
    files[f"{root}/{VERIFIER_NOTE_NAME}"] = assembly.dumps(note)
    ledger = {
        "record_id": record_id,
        "job_id": mission.job_id,
        "attempt_id": attempt_id,
        "lane": "data",
        "operator": operator,
        "code_git_sha": code_git_sha,
        "spec_sha256": mission.spec_sha256,
        "assignment_sha256": mission.assignment_sha256,
        "execution_status": "completed" if n_audited == len(assigned) else "audit_pending",
        # A verifier never originates a finding, and a finding needs passing controls.
        "scientific_outcome": subject_outcome if audit_passed or not controlled else "inconclusive",
        "evidence_status": f"archive_audited({n_audited}/{len(assigned)})",
        "supersession": "active",
        "qualified_null_controls_passed": audit_passed,
        "closes_job": audit_passed and subject_outcome == "qualified_null",
        "artifact_inventory": [
            {"path": p, "sha256": hashlib.sha256(files[p]).hexdigest(), "bytes": len(files[p])}
            for p in sorted(files)
        ],
        "harness_telemetry": dict(harness) if harness else None,
        "created_at_utc": created_at_utc,
        "author_role": "verifier",
        "subject_record_id": subject_ledger["record_id"],
    }
    LedgerRecord.model_validate_json(assembly.dumps(ledger))
    files[f"{LEDGER_ROOT}/{record_id}.json"] = assembly.dumps(ledger)
    return files, report


def check_admission(files: Mapping[str, bytes], base_files: Mapping[str, bytes]):
    """Run ``intake/verifier_admission`` over an in-memory admission and base tree."""
    directories: set[str] = set()
    for path in files:
        parts = path.split("/")
        directories.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    entries = [EnvelopeEntry(d, "dir") for d in sorted(directories)]
    entries += [EnvelopeEntry(p, "file", len(raw)) for p, raw in sorted(files.items())]
    return validate_verifier_admission(
        entries, dict(files).__getitem__, DictBaseTree(dict(base_files))
    )


def registered_tree(mission: Mission, envelope: Mapping[str, bytes]) -> dict[str, bytes]:
    """``main`` after a contributor envelope was imported: registry, artifacts and ledger."""
    tree = {
        mission.spec_path: mission.spec_bytes,
        mission.assignment_path: mission.assignment_bytes,
    }
    tree.update(envelope)
    return tree


# ============================================================ SYNTHETIC archive
def pack_cutout(image: np.ndarray, wcs: WCS) -> bytes:
    """A FITS file in the layout of an IBE Atlas cutout (TAN WCS with a CD matrix)."""
    header = fits.Header()
    header["CTYPE1"], header["CTYPE2"] = "RA---TAN", "DEC--TAN"
    header["CRVAL1"], header["CRVAL2"] = (float(v) for v in wcs.wcs.crval)
    header["CRPIX1"], header["CRPIX2"] = (float(v) for v in wcs.wcs.crpix)
    cd = np.asarray(wcs.wcs.cd, float)
    header["CD1_1"], header["CD1_2"] = float(cd[0, 0]), float(cd[0, 1])
    header["CD2_1"], header["CD2_2"] = float(cd[1, 0]), float(cd[1, 1])
    buffer = io.BytesIO()
    fits.PrimaryHDU(np.asarray(image, np.float32), header).writeto(buffer)
    return buffer.getvalue()


class SyntheticArchive:
    """Seeded in-memory stand-in for all three services (``synthetic_proxy``; rehearsal only).

    It answers the exact requests the live run sends (same URLs, same form bodies) with
    TABLEDATA VOTables and FITS cutouts, so the rehearsal exercises the live code path end
    to end: VOTable decoding, ``QUERY_STATUS`` and ``COUNT(*)`` checks, the cuts, the seeded
    order, the cap, the cutout digests and the measurement.

    Stars are synthetic M-dwarf-like rows inside the real drawn cones, with ids above every
    real Gaia DR3 id, plus one decoy per catalog cut. Each cutout is a Gaussian-PSF stamp
    whose star is displaced from the Gaia position by a registration error drawn at the
    locked floor. ``overflow_cones`` makes those cones' data query report ``OVERFLOW``.
    """

    data_tier = "synthetic_proxy"
    label = "SYNTHETIC in-memory archive (no network; synthetic_proxy)"
    ALLWISE_COLUMNS = (
        "designation",
        "ra",
        "dec",
        "w1mpro",
        "w2mpro",
        "w3snr",
        "w3mpro",
        "w3sigmpro",
        "w3rchi2",
        "cc_flags",
        "ext_flg",
        "nb",
        "na",
        "ph_qual",
        "coadd_id",
    )

    def __init__(
        self,
        frozen: Frozen,
        seed: int = SYNTHETIC_SEED,
        *,
        n_good: int = SYNTHETIC_GOOD_PER_CONE,
        overflow_cones: Sequence[str] = (),
    ) -> None:
        self.frozen, self.seed, self.n_good = frozen, int(seed), int(n_good)
        self.overflow_cones = frozenset(overflow_cones)
        self.n_requests: Counter[str] = Counter()
        self._cones = {c.cone_id: self._build(i, c) for i, c in enumerate(frozen.cones)}
        self._by_circle = {(c.ra_deg, c.dec_deg, c.radius_deg): c.cone_id for c in frozen.cones}
        self._stars = {s["source_id"]: s for rows in self._cones.values() for s in rows}

    def _rng(self, *stream: int) -> np.random.Generator:
        return np.random.default_rng(np.random.SeedSequence([self.seed, 0x53594E, *stream]))

    def _build(self, index: int, cone: ConeCandidate) -> list[dict[str, Any]]:
        rng = self._rng(1, index)
        decoys = (
            {"ruwe": "1.9"},
            {"ruwe": None},
            {"cc_flags": "h000"},
            {"ext_flg": "1"},
            {"neighbours": 1},
            {"in_w3_band": False},
        )
        centre = SkyCoord(ra=float(cone.ra_deg) * u.deg, dec=float(cone.dec_deg) * u.deg)
        rows = []
        for i in range(self.n_good + len(decoys)):
            # A great-circle offset from the cone centre (one drawn cone covers the pole).
            position = centre.directional_offset_by(
                float(rng.uniform(0.0, 360.0)) * u.deg, float(rng.uniform(0.05, 1.5)) * u.deg
            )
            ra, dec = float(position.ra.deg) % 360.0, float(position.dec.deg)
            galactic = position.galactic
            sid = str(SYNTHETIC_ID_BASE + 1000 * (index + 1) + i)
            gaia = {
                "ra": f"{ra:.11f}",
                "dec": f"{dec:.11f}",
                "l": f"{float(galactic.l.deg):.11f}",
                "b": f"{float(galactic.b.deg):.11f}",
                "pmra": f"{float(rng.uniform(-60.0, 60.0)):.4f}",
                "pmdec": f"{float(rng.uniform(-60.0, 60.0)):.4f}",
                "ref_epoch": "2016.0",
                "parallax": f"{float(rng.uniform(3.5, 20.0)):.4f}",
                "parallax_over_error": f"{float(rng.uniform(12.0, 200.0)):.3f}",
                "bp_rp": f"{float(rng.uniform(1.9, 3.0)):.4f}",
                "phot_g_mean_mag": f"{float(rng.uniform(11.0, 15.5)):.4f}",
                "ruwe": f"{float(rng.uniform(0.9, 1.2)):.4f}",
                "original_ext_source_id": f"SYNJ{sid}",
            }
            star: dict[str, Any] = {
                "source_id": sid,
                "cone_id": cone.cone_id,
                "gaia": gaia,
                "w3snr": f"{float(rng.uniform(8.2, 19.8)):.1f}",
                "cc_flags": "0000",
                "ext_flg": "0",
                "coadd_id": f"{index:04d}p000_ac51",
                "neighbours": 0,
                "in_w3_band": True,
            }
            fail = dict(decoys[i - self.n_good]) if i >= self.n_good else {}
            if "ruwe" in fail:
                gaia["ruwe"] = fail.pop("ruwe")
            star.update(fail)
            star["epoch"] = propagate(
                float(gaia["ra"]),
                float(gaia["dec"]),
                float(gaia["pmra"]),
                float(gaia["pmdec"]),
                float(gaia["ref_epoch"]),
            )
            rows.append(star)
        return rows

    # ------------------------------------------------------------- replies
    def _gaia_rows(self, cone_id: str) -> list[list[str | None]]:
        columns = self.frozen.spec.science_columns
        rows = sorted(self._cones[cone_id], key=lambda s: int(s["source_id"]))
        return [[s["source_id"], *(s["gaia"][c] for c in columns)] for s in rows]

    def _allwise_rows(self, cone_id: str) -> list[list[str | None]]:
        out = []
        for star in self._cones[cone_id]:
            if not star["in_w3_band"]:
                continue
            ra, dec = star["epoch"]
            cells = {
                "designation": star["gaia"]["original_ext_source_id"],
                "ra": f"{ra:.7f}",
                "dec": f"{dec + 0.05 / 3600.0:.7f}",
                "w1mpro": "10.012",
                "w2mpro": "9.987",
                "w3snr": star["w3snr"],
                "w3mpro": "10.731",
                "w3sigmpro": "0.089",
                "w3rchi2": "0.9870",
                "cc_flags": star["cc_flags"],
                "ext_flg": star["ext_flg"],
                "nb": "1",
                "na": "0",
                "ph_qual": "AAAU",
                "coadd_id": star["coadd_id"],
            }
            out.append([cells[c] for c in self.ALLWISE_COLUMNS])
        # W3 sources with no Gaia M-dwarf counterpart: they join to nothing.
        field_row = ["1.0", "1.0", "9.1", "9.0", "9.5", "10.1", "0.1", "1.0", "0000", "0", "1", "0"]
        out += [
            [f"SYNJ-field-{cone_id}-{k}", *field_row, "AAAA", "0000p000_ac51"] for k in range(3)
        ]
        return sorted(out, key=lambda row: str(row[0]))

    def _cone_of(self, adql: str) -> str:
        circle = _CIRCLE_RE.search(adql)
        cone_id = self._by_circle.get(circle.groups()) if circle else None
        if cone_id is None:
            raise RunnerError("the synthetic archive was asked about a cone that was not drawn")
        return cone_id

    def _tap(self, service_id: str, adql: str) -> bytes:
        columns = ("source_id", *self.frozen.spec.science_columns)
        if service_id == "irsa_tap":
            rows = self._allwise_rows(self._cone_of(adql))
            if adql.startswith("SELECT COUNT(*)"):
                return render_votable(["n"], [[str(len(rows))]])
            return render_votable(self.ALLWISE_COLUMNS, rows)
        if "allwise_best_neighbour" in adql:
            cone_id = self._cone_of(adql)
            rows = self._gaia_rows(cone_id)
            if adql.startswith("SELECT COUNT(*)"):
                return render_votable(["n"], [[str(len(rows))]])
            if cone_id in self.overflow_cones:
                return render_votable(columns, rows[: len(rows) // 2], trailing="OVERFLOW")
            return render_votable(columns, rows, nrows=True)
        circle = _CIRCLE_RE.search(adql)
        ra, dec = circle.group(1), circle.group(2)
        star = next(
            s
            for s in self._stars.values()
            if (f"{float(s['gaia']['ra']):.7f}", f"{float(s['gaia']['dec']):.7f}") == (ra, dec)
        )
        rows = [[star["source_id"], star["gaia"]["phot_g_mean_mag"]]]
        rows += [[str(int(star["source_id"]) + 500 + k), "17.5"] for k in range(star["neighbours"])]
        return render_votable(["source_id", "phot_g_mean_mag"], rows)

    def _cutout(self, url: str) -> bytes:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        ra, dec = (float(v) for v in query["center"][0].split(","))
        star = min(
            self._stars.values(),
            key=lambda s: mission_math.separation_arcsec(ra, dec, *s["epoch"]),
        )
        rng = self._rng(2, int(star["source_id"]) % 2**31)
        shift = rng.normal(0.0, self.frozen.floor_arcsec, 2) * u.arcsec
        image, wcs = ln.synthetic_atlas_cutout(
            rng, ra * u.deg, dec * u.deg, float(star["w3snr"]), shift
        )
        return pack_cutout(image, wcs)

    def fetch(self, url: str, data: bytes | None = None) -> bytes:
        """Answer one request exactly as the live transport would be asked it."""
        endpoints = self.frozen.endpoints
        if data is None:
            if not url.startswith(endpoints["irsa_ibe"]):
                raise RunnerError(f"unexpected synthetic request {url!r}")
            self.n_requests["irsa_ibe"] += 1
            return self._cutout(url)
        service_id = next((sid for sid, base in endpoints.items() if base == url), None)
        form = urllib.parse.parse_qs(data.decode("ascii"))
        if service_id not in TAP_FORMAT or form.get("FORMAT") != [TAP_FORMAT[service_id]]:
            raise RunnerError(f"unexpected synthetic TAP request to {url!r}")
        self.n_requests[service_id] += 1
        return self._tap(service_id, form["QUERY"][0])


# =================================================================== reporting
class Clock:
    """UTC timestamps (wall clock; the only non-seeded input of a run, recorded as such)."""

    def __call__(self) -> str:
        return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rate(row: Mapping[str, Any]) -> str:
    lower, upper = row["clopper_pearson_95"]
    return f"{row['n_flagged']}/{row['n_stars']} (95% CP {lower:.4f} - {upper:.4f})"


def report_summary(doc: Mapping[str, Any], indent: str = "      ") -> None:
    summary, controls = doc["w3_centroid"]["summary"], doc["control_summary"]
    print(
        f"{indent}stars: {summary['n_selected']} selected, {summary['n_measured']} measured, "
        f"{summary['n_centroid_diverged']} diverged, {summary['n_unusable_cutout']} unusable"
    )
    for level in ("3", "4", "5"):
        print(f"{indent}{level}-sigma flagged: {_rate(summary['screens'][level])}")
    print(f"{indent}conservative 3-sigma: {_rate(summary['conservative_three_sigma'])}")
    print(f"{indent}locked baseline 3-sigma: {_rate(summary['baseline_three_sigma'])}")
    print(
        f"{indent}injection controls: {controls['n_controls_recovered']}/"
        f"{controls['n_controls_injected']} recovered; decision rule: {summary['decision']}"
    )


def print_verdict(verdict, indent: str = "      ") -> None:
    for stage in verdict.stages:
        print(f"{indent}{stage.stage:<16}{stage.status.upper():<8}{stage.detail}")
    for error in verdict.errors:
        print(f"{indent}ERROR [{error.stage}] {error.code}: {error.detail}")


def _rel(path: Path, root: Path = ROOT) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _snapshot(root: Path) -> set[str]:
    """Every file under the paths a run could write to (dry-run proof of zero writes)."""
    out: set[str] = set()
    for rel in ("artifacts", "ledger", "data/cache", "runs/submissions", "runs/verifier"):
        base = root / rel
        if base.is_dir():
            out |= {p.relative_to(root).as_posix() for p in base.rglob("*")}
    return out


# ===================================================================== dry run
def rehearse(
    frozen: Frozen, attempt_id: str, *, overflow_cones: Sequence[str] = ()
) -> tuple[RunResult, dict[str, Any], SyntheticArchive]:
    """One synthetic pass in a fresh in-memory cache."""
    synthetic = SyntheticArchive(frozen, overflow_cones=overflow_cones)
    archive = Archive(
        frozen, synthetic.fetch, Cache(None, frozen.binding("rehearsal")), clock=Clock()
    )
    result = run_pipeline(frozen, archive)
    return result, submission_doc(frozen, result, attempt_id), synthetic


def rehearsal_commit(root: Path) -> str:
    """A commit id for the rehearsal envelope: HEAD when git answers, else a zero id."""
    _, head = git_state(root)
    return head if _GIT_SHA_RE.fullmatch(head or "") else "0" * 40


def dry_run(args: argparse.Namespace) -> int:
    root = ROOT
    before = _snapshot(root)
    print(f"DRY RUN (offline): {JOB_ID}")
    frozen = load_frozen(root)
    mission, spec, protocol = frozen.mission, frozen.spec, frozen.protocol
    print("[1/7] mission registry (intake/missions.py)")
    print(f"      spec.json        sha256 {mission.spec_sha256}  OK")
    print(f"      assignment.json  sha256 {mission.assignment_sha256}  OK")
    print(
        f"      witnessed: assignment {mission.assignment.assignment_id}, drand round "
        f"{mission.assignment.drand_round} (BLS signature, seed and draw re-verified)"
    )
    for cone in frozen.cones:
        print(
            f"      cone {cone.cone_id}: ra {cone.ra_deg} dec {cone.dec_deg} r {cone.radius_deg} deg"
        )

    print(f"[2/7] pinned artifacts: {frozen.n_pins} of {N_PINNED_ARTIFACTS} SHA-256 pins verified")
    floor = next(f for f in spec.frozen_calibration_floors if f.floor_id == protocol.floor_id)
    print(f"      floor     {floor.source_artifact_path} -> {frozen.floor_arcsec:.4f} arcsec")
    print(
        f"      baseline  {protocol.baseline.source_artifact_path} -> "
        f"{protocol.baseline.n_flagged}/{protocol.baseline.n_stars}"
    )
    control = protocol.injection_control
    print(
        f"      PSF       {control.psf_source_artifact_path} -> {control.psf_fwhm_arcsec} arcsec"
        f" (injection {control.shift_arcsec:g} arcsec)"
    )
    print(
        f"      excluded: {len(frozen.hephaistos_ids)} Hephaistos candidates; locked samples "
        + ", ".join(f"{name} {n}" for name, n in frozen.n_prior.items())
    )

    print("[3/7] ADQL templates and endpoints")
    for line in validate_templates(frozen):
        print(f"      OK  {line}")
    for service_id, url in sorted(frozen.endpoints.items()):
        print(f"      {service_id:<13}{url}")
    first = frozen.cones[0]
    print(f"      data query ({first.cone_id}): {main_adql(frozen, first)}")
    print(f"      COUNT(*) twin: {count_star_adql(main_adql(frozen, first))[:96]}...")
    print(
        f"      discipline: 1 request in flight per endpoint, >= {DEFAULT_MIN_INTERVAL_S:g} s "
        f"apart, <= {MAX_RETRIES} retries with jitter honouring Retry-After, breaker at "
        f"{BREAKER_THRESHOLD} consecutive failures; {spec.max_cones} cone data queries, once each"
    )

    print(f"[4/7] contributor rehearsal over the {len(frozen.cones)} witnessed cones")
    print(f"      {SyntheticArchive.label}")
    attempt_id = "dry-run-rehearsal"
    result, doc, synthetic = rehearse(frozen, attempt_id)
    for receipt in result.receipts:
        excluded = sum(receipt["exclusion_counts"].values())
        print(
            f"      {receipt['cone_id']}: QUERY_STATUS {receipt['query_status_leading']}, COUNT(*) "
            f"{receipt['count_star']} = {len(receipt['precut_rows'])} rows, {excluded} excluded "
            f"{dict(receipt['exclusion_counts'])}, {receipt['n_after_cuts']} selected"
        )
    print(f"      requests answered in memory: {dict(synthetic.n_requests)}")
    report_summary(doc)

    print("[5/7] contributor envelope (intake/submit.py) and fermi-desk validate --artifact-only")
    submission_bytes = assembly.dumps(doc)
    bundle = assembly.assemble_archival_submission(
        mission,
        submission_bytes,
        operator="dry-run",
        code_git_sha=rehearsal_commit(root),
        attempt_id=attempt_id,
        created_at_utc=Clock()(),
        harness={
            "harness": "scripts/run_wise_low_latitude.py --dry-run",
            "model": None,
            "model_family": None,
        },
    )
    with tempfile.TemporaryDirectory(prefix="fermi-m2-dry-run-") as tmp:
        if Path(tmp).resolve().is_relative_to(root.resolve()):
            raise RunnerError("the temporary directory is inside the repository")
        envelope = assembly.write_envelope(bundle, Path(tmp) / "submission")
        verdict = validate_artifact_dir(envelope)
        handoff = assembly.render_handoff(mission, bundle, verdict)
        suffixes = sorted({p.suffix for p in envelope.rglob("*") if p.is_file()})
    print_verdict(verdict)
    ledger = bundle.ledger
    print(
        f"      {len(bundle.files)} files, suffixes {suffixes}; archival_submission.json "
        f"{len(submission_bytes)} bytes (< {MAX_FILE_BYTES_EXCLUSIVE})"
    )
    print(
        f"      record: execution_status={ledger['execution_status']} scientific_outcome="
        f"{ledger['scientific_outcome']} evidence_status={ledger['evidence_status']} "
        f"closes_job={ledger['closes_job']}"
    )
    sections = sum(f"## {title}" in handoff for title in assembly.HANDOFF_SECTIONS)
    print(f"      PR handoff rendered: {sections}/{len(assembly.HANDOFF_SECTIONS)} sections")
    ok = verdict.ok and suffixes == [".json"] and sections == len(assembly.HANDOFF_SECTIONS)

    print("[6/7] verifier rehearsal: independent re-query, reconcile, admission")
    v_result, v_doc, _ = rehearse(frozen, "dry-run-verifier")
    requery = requery_doc(frozen, v_result)
    parity = replay_parity(doc, v_doc)
    admission, report = assemble_verifier_admission(
        mission,
        subject_ledger=ledger,
        subject_submission=submission_bytes,
        requery=requery,
        parity=parity,
        operator="dry-run-verifier",
        attempt_id="dry-run-audit",
        record_id=f"{JOB_ID}-dry-run-audit",
        code_git_sha=rehearsal_commit(root),
        created_at_utc=Clock()(),
    )
    print(
        f"      verifier_requery.json: {len(requery['cones'])} cones, "
        f"{report.n_rows_verifier} rows; reconcile (intake/reconcile.py): {report.classification}"
    )
    print(
        f"      replay parity (selection, cutout digests, measurements): {len(parity)} difference(s)"
    )
    admitted = check_admission(admission, registered_tree(mission, bundle.files))
    print_verdict(admitted)
    record = json.loads(admission[f"{LEDGER_ROOT}/{JOB_ID}-dry-run-audit.json"])
    print(
        f"      verifier record: evidence_status={record['evidence_status']} "
        f"closes_job={record['closes_job']}"
    )
    ok = ok and admitted.ok and report.classification == "qualified" and not parity

    print("[7/7] refusals rehearsed (each must be caught)")
    cases = refusal_cases(frozen, doc, v_doc, requery)
    for label, caught in cases:
        print(f"      {'CAUGHT' if caught else 'MISSED'}  {label}")
    ok = ok and all(caught for _, caught in cases)

    written = sorted(_snapshot(root) - before)
    print(f"files written inside the repository: {len(written)}")
    for path in written[:10]:
        print(f"      {path}")
    ok = ok and not written
    print(
        "DRY RUN "
        + ("PASSED: no network request, nothing written to the repository" if ok else "FAILED")
    )
    return EXIT_OK if ok else EXIT_REFUSED


def refusal_cases(
    frozen: Frozen, doc: Mapping[str, Any], replay: Mapping[str, Any], requery: Mapping[str, Any]
) -> list[tuple[str, bool]]:
    """Tampered or failed runs the offline checks must catch: ``(label, caught)``."""
    mission = frozen.mission
    cases = []

    # 1. An equal-count source_id swap, with every digest of the forgery recomputed.
    forged = json.loads(json.dumps(doc))
    cone = forged["cones"][0]
    victim = next(
        row
        for row in cone["precut_rows"]
        if row["source_id"] not in {s["source_id"] for s in forged["w3_centroid"]["stars"]}
    )
    victim["source_id"] = str(int(victim["source_id"]) + 400)
    ids = [row["source_id"] for row in cone["precut_rows"]]
    cone["precut_multiset_sha256"] = reconcile.precut_multiset_sha256(cone["cone_id"], ids)
    cone["science_multiset_sha256"] = reconcile.science_multiset_sha256(
        cone["cone_id"],
        forged["science_columns"],
        [(r["source_id"], r["science_values"]) for r in cone["precut_rows"]],
    )
    report = reconcile.reconcile_archival_submission(
        ArchivalSubmission.model_validate_json(assembly.dumps(forged)),
        VerifierRequery.model_validate_json(assembly.dumps(requery)),
        assigned_cones=mission.assigned_cones,
        rules=mission.spec.recovery_control_rules,
        criteria=mission.spec.qualified_null_criteria,
        spec=mission.spec,
    )
    cases.append(
        (
            "equal-count source_id swap -> reconcile " + report.classification,
            report.classification == "multiset_mismatch"
            and {"omitted_source", "unexpected_source"} <= set(report.codes()),
        )
    )

    # 2. An altered cutout digest: the verifier's separately fetched cutout disagrees.
    forged = json.loads(json.dumps(doc))
    star = forged["w3_centroid"]["stars"][0]
    star["cutout_sha256"] = hashlib.sha256(b"not the cutout").hexdigest()
    codes = {finding["code"] for finding in replay_parity(forged, replay)}
    cases.append(
        (
            "altered cutout digest -> replay cutout_digest_mismatch",
            codes == {"cutout_digest_mismatch"},
        )
    )

    # 3. OVERFLOW on one cone: the attempt ends as an honest technical failure.
    failed, failed_doc, _ = rehearse(
        frozen, "dry-run-overflow", overflow_cones=[frozen.cones[1].cone_id]
    )
    bundle = assembly.assemble_archival_submission(
        mission,
        assembly.dumps(failed_doc),
        operator="dry-run",
        code_git_sha="0" * 40,
        attempt_id="dry-run-overflow",
        created_at_utc=Clock()(),
    )
    with tempfile.TemporaryDirectory(prefix="fermi-m2-dry-run-") as tmp:
        verdict = validate_artifact_dir(assembly.write_envelope(bundle, Path(tmp) / "submission"))
    cases.append(
        (
            f"OVERFLOW on {frozen.cones[1].cone_id} -> technical_failure record, "
            f"{len(failed.receipts)} of {len(frozen.cones)} cones, no later cone queried",
            not failed.complete
            and len(failed.receipts) == 2
            and failed.receipts[1]["precut_rows"] == []
            and bundle.ledger["execution_status"] == "technical_failure"
            and bundle.ledger["scientific_outcome"] == "not_applicable"
            and not bundle.ledger["qualified_null_controls_passed"]
            and verdict.ok,
        )
    )
    return cases


# =================================================================== live runs
def require_clean(root: Path, allow_dirty: bool) -> str:
    """The commit this run records, or a refusal (``--allow-dirty`` returns ``dirty``)."""
    sha, _ = git_state(root)
    if _GIT_SHA_RE.fullmatch(sha or ""):
        return sha
    if not allow_dirty:
        raise RunnerError(
            f"git_sha is {sha!r}: a live run records the exact commit that produced it. Commit "
            "or stash local changes, or pass --allow-dirty for a transport test that can "
            "never be submitted"
        )
    return sha


def live_archive(frozen: Frozen, args: argparse.Namespace, cache_dir: Path, role: str) -> Archive:
    cache = Cache(check_cache_root(cache_dir), frozen.binding(role))
    client = RateLimitedClient(
        urllib_opener(),
        allowed_prefixes=tuple(frozen.endpoints.values()),
        rng=np.random.default_rng(np.random.SeedSequence([args.jitter_seed, 0x4A4954])),
        min_interval=args.min_interval,
        sleep=time.sleep,
    )
    return Archive(frozen, client.fetch, cache, clock=Clock())


def _live_pass(frozen: Frozen, archive: Archive) -> RunResult | None:
    """One live pass; ``None`` when transport stopped it (the cache keeps what arrived)."""
    try:
        return run_pipeline(frozen, archive, progress=print)
    except TransportError as exc:
        print(f"STOPPED by transport: {exc}")
        print(
            "      Nothing is recorded and no address is rotated. The cache keeps every reply "
            "received; re-run the same command later to resume from it."
        )
    except ArchiveReplyError as exc:
        print(f"STOPPED by an archive reply the frozen schema cannot record: {exc}")
        print("      Report it on the mission issue; do not work around it.")
    return None


def _telemetry(args: argparse.Namespace) -> dict[str, Any] | None:
    if not args.harness:
        return None
    return {"harness": args.harness, "model": args.model, "model_family": None}


def check_identity(args: argparse.Namespace) -> None:
    """Refuse a malformed login or record id before any request is sent."""
    if args.by and _OPERATOR_RE.fullmatch(args.by) is None:
        raise RunnerError("--by must be a GitHub login (letters, digits, hyphens; 1-39 chars)")
    if args.record_id and _RECORD_RE.fullmatch(args.record_id) is None:
        raise RunnerError("--record-id must be 1-96 chars of lower-case letters, digits, _ or -")


def live_fetch(args: argparse.Namespace) -> int:
    if not args.by or not args.attempt_id:
        raise RunnerError("--fetch needs --by <github-login> and --attempt-id <granted id>")
    if _ATTEMPT_RE.fullmatch(args.attempt_id) is None:
        raise RunnerError("--attempt-id must be 1-32 chars of lower-case letters, digits, _ or -")
    check_identity(args)
    code_git_sha = require_clean(ROOT, args.allow_dirty)
    frozen = load_frozen(ROOT)
    validate_templates(frozen)
    out_dir = args.out_dir or SUBMISSIONS_DIR / JOB_ID / args.attempt_id
    if out_dir.exists() and any(out_dir.iterdir()):
        raise RunnerError(f"{_rel(out_dir)} already holds a submission; it is never overwritten")
    print(f"LIVE contributor run: {JOB_ID} / attempt {args.attempt_id} at {code_git_sha}")
    archive = live_archive(frozen, args, args.cache_dir or CACHE_DIR, "contributor")
    result = _live_pass(frozen, archive)
    print(f"      requests sent {dict(archive.n_sent)}, served from cache {dict(archive.n_cached)}")
    if result is None:
        return EXIT_STOPPED
    doc = submission_doc(frozen, result, args.attempt_id)
    report_summary(doc)
    if _GIT_SHA_RE.fullmatch(code_git_sha) is None:
        print("--allow-dirty: transport test only. No envelope is written from a dirty tree.")
        return EXIT_REFUSED
    bundle = assembly.assemble_archival_submission(
        frozen.mission,
        assembly.dumps(doc),
        operator=args.by,
        code_git_sha=code_git_sha,
        attempt_id=args.attempt_id,
        record_id=args.record_id,
        created_at_utc=Clock()(),
        harness=_telemetry(args),
    )
    envelope = assembly.write_envelope(bundle, out_dir)
    verdict = validate_artifact_dir(envelope)
    handoff_path = out_dir / assembly.HANDOFF_NAME
    handoff_path.write_text(
        assembly.render_handoff(frozen.mission, bundle, verdict), encoding="utf-8", newline="\n"
    )
    print_verdict(verdict)
    ledger = bundle.ledger
    print(
        f"record {bundle.record_id}: execution_status={ledger['execution_status']} "
        f"scientific_outcome={ledger['scientific_outcome']} evidence_status="
        f"{ledger['evidence_status']} closes_job={ledger['closes_job']}"
    )
    if result.ended_by:
        print(f"the attempt ended on a failed transfer ({result.ended_by}): technical_failure")
    print(f"envelope:   {_rel(envelope)} ({len(bundle.files)} JSON files)")
    print(f"PR handoff: {_rel(handoff_path)}")
    print("Next: copy envelope/artifacts/ and envelope/ledger/ into a branch of your fork and")
    print("open one pull request with PR_HANDOFF.md as its body (skills/contribute/SKILL.md).")
    return EXIT_OK if verdict.ok else EXIT_REFUSED


def _write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def verify_requery(args: argparse.Namespace) -> int:
    if not args.attempt_id or _ATTEMPT_RE.fullmatch(args.attempt_id) is None:
        raise RunnerError("--verify-requery needs a valid --attempt-id for the verifier's own run")
    if args.subject_record and not args.by:
        raise RunnerError("--subject-record needs --by <verifier-login> to write the record")
    check_identity(args)
    code_git_sha = require_clean(ROOT, args.allow_dirty)
    frozen = load_frozen(ROOT)
    validate_templates(frozen)
    mission = frozen.mission
    subject_ledger = subject_bytes = None
    if args.subject_record:
        ledger_path = ROOT / LEDGER_ROOT / f"{args.subject_record}.json"
        if _RECORD_RE.fullmatch(args.subject_record) is None or not ledger_path.is_file():
            raise RunnerError(f"{LEDGER_ROOT}/{args.subject_record}.json is not in this tree")
        subject_ledger = json.loads(ledger_path.read_bytes())
        submission_path = (
            ROOT / ARTIFACTS_ROOT / JOB_ID / subject_ledger["attempt_id"] / assembly.ARCHIVAL_FILE
        )
        if subject_ledger.get("job_id") != JOB_ID or not submission_path.is_file():
            raise RunnerError("the subject is not a submission of this mission in this tree")
        subject_bytes = submission_path.read_bytes()
    out_dir = args.out_dir or VERIFIER_DIR / JOB_ID / args.attempt_id
    if out_dir.exists() and any(out_dir.iterdir()):
        raise RunnerError(f"{_rel(out_dir)} already holds a verifier run; it is never overwritten")
    print(f"LIVE verifier re-query: {JOB_ID} / attempt {args.attempt_id} at {code_git_sha}")
    archive = live_archive(frozen, args, args.cache_dir or VERIFIER_CACHE_DIR, "verifier")
    result = _live_pass(frozen, archive)
    print(f"      requests sent {dict(archive.n_sent)}, served from cache {dict(archive.n_cached)}")
    if result is None:
        print("audit_pending: the re-query is incomplete; nothing was written")
        return EXIT_STOPPED
    requery = requery_doc(frozen, result)
    replay = submission_doc(frozen, result, args.attempt_id)
    report_summary(replay)
    admission_root = out_dir / "admission"
    attempt_root = admission_root / ARTIFACTS_ROOT / JOB_ID / args.attempt_id
    parity = None if subject_bytes is None else replay_parity(json.loads(subject_bytes), replay)
    files: dict[str, bytes] = {
        f"{ARTIFACTS_ROOT}/{JOB_ID}/{args.attempt_id}/{VERIFIER_REQUERY_NAME}": assembly.dumps(
            requery
        )
    }
    status = EXIT_OK
    if subject_ledger is not None and _GIT_SHA_RE.fullmatch(code_git_sha):
        for finding in parity or []:
            print(f"      REPLAY {finding['code']} [{finding['where']}]: {finding['detail']}")
        if parity:
            print("the replay does not reproduce the submission: no audit record is written")
            status = EXIT_REFUSED
        else:
            files, report = assemble_verifier_admission(
                mission,
                subject_ledger=subject_ledger,
                subject_submission=subject_bytes,
                requery=requery,
                parity=parity,
                operator=args.by,
                attempt_id=args.attempt_id,
                record_id=args.record_id or f"{JOB_ID}-{args.attempt_id}"[:96],
                code_git_sha=code_git_sha,
                created_at_utc=Clock()(),
                harness=_telemetry(args),
            )
            print(f"reconcile: {report.classification} {sorted(set(report.codes()))}")
    for rel, raw in files.items():
        _write_new(admission_root.joinpath(*rel.split("/")), raw)
    _write_new(
        out_dir / "verifier_replay.json",
        assembly.dumps({"replay": replay, "parity": parity, "ended_by": result.ended_by}),
    )
    print(f"verifier_requery.json: {_rel(attempt_root / VERIFIER_REQUERY_NAME)}")
    print(f"admission directory:   {_rel(admission_root)} ({len(files)} file(s))")
    if len(files) > 1:
        print(
            "Next (maintainer): uv run fermi-desk intake admit-verifier-record with this "
            "admission directory (see `--help` for the remote and identity options)."
        )
    else:
        print(
            "Re-query only: add --subject-record <record_id> --by <login> (on a clean commit) "
            "to write the audit note and the verifier's ledger record."
        )
    return status


# ========================================================================= CLI
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Opt-in runner and verifier re-query helper for {JOB_ID}.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="100%% offline rehearsal.")
    mode.add_argument("--fetch", action="store_true", help="LIVE contributor run.")
    mode.add_argument("--verify-requery", action="store_true", help="LIVE verifier re-query.")
    parser.add_argument("--by", help="Your GitHub login (the accountable operator).")
    parser.add_argument("--attempt-id", help="The attempt id (contributor: the granted one).")
    parser.add_argument("--record-id", help="Ledger record id (default: <job_id>-<attempt_id>).")
    parser.add_argument("--subject-record", help="Verifier: the contributor record to audit.")
    parser.add_argument("--allow-dirty", action="store_true", help="Transport test; no record.")
    parser.add_argument("--out-dir", type=Path, help="Empty directory to write into.")
    parser.add_argument("--cache-dir", type=Path, help="Cache directory (default data/cache/...).")
    parser.add_argument(
        "--min-interval",
        type=float,
        default=DEFAULT_MIN_INTERVAL_S,
        help="Seconds between requests to one endpoint (default %(default)s; never below it).",
    )
    parser.add_argument("--jitter-seed", type=int, default=0, help="Seed of the retry jitter.")
    parser.add_argument("--harness", help="Opt-in telemetry: the agent harness used.")
    parser.add_argument("--model", help="Opt-in telemetry: the model used.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.min_interval < DEFAULT_MIN_INTERVAL_S:
        print(f"REFUSED: --min-interval is never below {DEFAULT_MIN_INTERVAL_S:g} s")
        return EXIT_REFUSED
    try:
        if args.dry_run:
            return dry_run(args)
        if args.fetch:
            return live_fetch(args)
        return verify_requery(args)
    except (RunnerError, IntakeError, ProvenanceError) as exc:
        print(f"REFUSED: {type(exc).__name__}: {exc}")
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
