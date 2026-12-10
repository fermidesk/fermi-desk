#!/usr/bin/env python3
"""Opt-in runner for Pilot Mission 3: the Gaia DR4 astrometric audit of the BL 692 primaries.

Tier-1 Methods-Lane mission ``gaia_dr4_bl692_astrometric_audit``: do the distances of the
692 Breakthrough Listen primaries survive Gaia DR4? It audits a fixed, locked catalog: every
target is queried, nothing is drawn, so there is no witnessed assignment. Everything that
defines the run is read from files this script never edits:

- ``data/missions/gaia_dr4_bl692_astrometric_audit/spec.json``  (frozen Phase-0 spec: the
  pinned ``gaiadr4`` tables, every ADQL template, the two endpoints, the numeric rules, the
  transport discipline; its digest is pinned below);
- ``data/catalogs/bl_692_targets.csv``                          (locked catalog, SHA-256);
- ``data/adversary_claims/isaacson_2017_dec_sign_flip.yaml``    (14 pointing corrections,
  applied in memory, ruling v0.2.1-R5).

The science is ``fermi_desk.models.gaia_dr4_audit`` (identity ladder, back-propagation,
distance rule, EIRP ratio, classification). This script is transport and bookkeeping only.

Pipeline (one code path for the rehearsal, the live run and the mirror verification; the
only thing that differs is where the bytes come from):

0. Schema probe: the release's tables and columns from ``TAP_SCHEMA``. A pinned table or
   column the service does not publish stops the run before any science query.
1. ``gaiadr4.bright_source_astrometry`` (whole table).
2. Stage A: ``gaiadr4.dr3_neighbourhood`` for the 524 Gaia DR3 ids, then every edge that
   points at the same DR4 sources (reverse multiplicity).
3. Stage B: for each target Stage A did not resolve, the ``all_source_astrometry`` /
   ``gaia_source`` / ``all_source_flags`` join in a 60 arcsec cone; once more at 180 arcsec
   for a target still unmatched.
4. Stage C: the bright table, by id link or by back-propagated position.
5. The same layer join by id for identities not already read from a cone, and the six
   ``gaiadr4.nss_*`` tables (``nss_resolved_pair`` on both id columns).

Transport (docs/V0_3_SPEC.md Section 5.2, ruling v0.3.0-P4), fail-closed:

- every query is one asynchronous TAP job (``POST /async`` with ``PHASE=RUN``, poll
  ``/phase``, ``GET /results/result``, ``DELETE`` the job); one job at a time per endpoint;
- a ``COUNT(*)`` of the same FROM / WHERE runs first; the data query is sent with
  ``MAXREC = COUNT(*) + 1`` and never ``TOP``;
- a reply is accepted only with an explicit ``QUERY_STATUS`` of ``OK``, no ``OVERFLOW``,
  ``ERROR`` or unknown status anywhere, a cleanly closed TABLEDATA VOTable, the pinned
  columns in order, and decoded rows equal to ``COUNT(*)``;
- a batch above 25,000 rows, or one whose job times out, is bisected;
- at least 1.5 s between requests, at most 2 retries with seeded jitter that honour
  ``Retry-After`` on 429 / 5xx, no retry on any other 4xx, and a circuit breaker that stops
  the run after 3 consecutive failed batches. A stopped run keeps its cache and resumes.
  One narrow exception (v0.3.0e-prep2): an HTTP 400 whose body says ``Too many active
  jobs`` is Gaia@AIP's anonymous job queue being full, not a refused query; it is retried
  under the same two-retry and breaker limits, and every retry is recorded in the receipt.

Every 64-bit id stays a decimal string from the VOTable cell to the overlay. A null cell is
read in each of the spellings a service may use: an empty cell, the ``null`` value a FIELD
declares in ``<VALUES null="..."/>``, and (id columns only, in the kernel) Gaia@AIP's ``0``.

Exactly one mode must be chosen:

``--dry-run``
    100% offline, writes nothing inside the repository. Verifies the registry and the locked
    inputs, then runs the whole pipeline against a SYNTHETIC in-memory ``gaiadr4`` TAP service
    (``synthetic_proxy``) that answers the exact frozen ADQL, validates the rehearsal
    document against the overlay schema and ``recompute_gaia_dr4_overlay``, and rehearses
    every refusal of the transport, the mirror verification and the promotion gate.
``--fetch``
    LIVE run on one mirror (``--mirror esa`` by default). Refuses a dirty or unknown commit.
    Writes raw replies only to the gitignored cache ``data/cache/gaia_dr4_bl692/`` and a
    candidate overlay plus receipt under ``runs/gaia_dr4_audit/`` (gitignored).
    ``--max-batches N`` stops cleanly after N new batches.
``--verify-mirror --candidate <candidate.json>``
    LIVE re-query on the other mirror into a separate cache, then a diff of row counts,
    source-id sets and astrometric values against the candidate.
``--promote-from <candidate.json>``
    Re-verifies a candidate offline and writes ``data/catalogs/bl_692_gaia_dr4_overlay.json``.
    Refuses a dirty or unknown commit, anything but 692 distinct targets, any failed batch,
    any ``OVERFLOW``, and a file of 5 MB or more. Prints the SHA-256 pin.

An ESA archive login is optional and taken only from the environment
(``GAIA_ARCHIVE_USER`` / ``GAIA_ARCHIVE_PASSWORD``, session cookie from
``/tap-server/login``). The credentials are never printed and never written to a cache
manifest, a receipt or an overlay; only the fact that a login was used is recorded.

TLS verification is never disabled. Usage:
    uv run python scripts/run_gaia_dr4_bl692_audit.py --dry-run
    uv run python scripts/run_gaia_dr4_bl692_audit.py --fetch [--mirror esa] [--max-batches N]
    uv run python scripts/run_gaia_dr4_bl692_audit.py --verify-mirror --candidate <path>
    uv run python scripts/run_gaia_dr4_bl692_audit.py --promote-from <path>
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.cookiejar
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr

import astropy.units as u
import numpy as np
from pydantic import ValidationError

from fermi_desk.errors import FermiDeskError, ProvenanceError
from fermi_desk.inference.engine import git_state
from fermi_desk.intake.missions import check_pinned_artifacts, load_mission
from fermi_desk.models import gaia_dr4_audit as audit
from fermi_desk.queue import runners
from fermi_desk.registry import (
    GaiaDr4AuditInputs,
    gaia_dr4_sentinels,
    load_factor_graph,
    load_gaia_dr4_audit_inputs,
    verify_gaia_dr4_overlay,
)
from fermi_desk.schemas import (
    GAIA_DR4_OVERLAY_MAX_BYTES,
    GAIA_DR4_OVERLAY_PATH,
    GaiaDr4Bl692OverlayFile,
    GaiaDr4Bl692RehearsalFile,
)

ROOT = Path(__file__).resolve().parents[1]
JOB_ID = runners.GAIA_DR4_AUDIT_JOB_ID
UA = "fermi-desk-gaia-dr4-bl692-audit/0.3 (MIT)"
# The freeze this script runs. A registry that hashes to anything else is refused.
SPEC_SHA256 = "c33e24367b000e45dcc4c7dd4947c0038204faeae04d3871ae99c01c6c8885a7"
MIRRORS = {"esa": audit.PRIMARY_SERVICE_ID, "aip": audit.MIRROR_SERVICE_ID}
CACHE_DIR = ROOT / "data/cache/gaia_dr4_bl692"
VERIFIER_CACHE_DIR = ROOT / "data/cache/gaia_dr4_bl692_verifier"
RUNS_DIR = ROOT / "runs/gaia_dr4_audit"
MANIFEST_NAME = "manifest.json"
BINDING_KEY = "_binding"
# The one query that is not science data: the list of tables and columns a mirror publishes.
SCHEMA_PROBE_QUERY_ID = "schema_probe"
ESA_LOGIN_URL = "https://gea.esac.esa.int/tap-server/login"
ESA_LOGOUT_URL = "https://gea.esac.esa.int/tap-server/logout"
ENV_USER, ENV_PASSWORD = "GAIA_ARCHIVE_USER", "GAIA_ARCHIVE_PASSWORD"

# Transport constants. None is a scientific parameter: every rule, table and template
# comes from the frozen spec, and the batch sizes, spacing, retry and breaker limits below
# are checked against the spec's own transport block before anything is sent.
# TABLEDATA is required so that cells stay the archive's own text. These two FORMAT values
# are the one transport detail not verified against the live services in v0.3.0e-prep.
TAP_FORMAT = {audit.PRIMARY_SERVICE_ID: "votable_plain", audit.MIRROR_SERVICE_ID: "votable"}
MAX_TAP_BYTES = 256 * 1024 * 1024
MAX_RETRIES = 2
BREAKER_THRESHOLD = 3
DEFAULT_MIN_INTERVAL_S = 1.5
DEFAULT_ID_BATCH = 100
DEFAULT_POS_BATCH = 20
MAX_ROWS_PER_QUERY = 25_000
RETRY_BASE_DELAY_S = 5.0
MAX_RETRY_AFTER_S = 900.0
ERROR_BODY_BYTES = 4096  # how much of an HTTP error body is read to classify the failure
# Gaia@AIP (Daiquiri UWS) answers HTTP 400 with this text when the anonymous job queue is
# full. Matched case-insensitively; it is the only 4xx other than 429 that is ever retried.
QUEUE_FULL_MARKER = "too many active jobs"
HTTP_TIMEOUT_S = 300.0
POLL_INTERVAL_S = 3.0
JOB_TIMEOUT_S = 1800.0
CONE_SLACK_ARCSEC = 0.001  # float slack when a cone row is assigned to its target(s)
SYNTHETIC_ID_BASE = 9_000_000_000_000_000_000  # above every real Gaia source_id, below 2**63
SYNTHETIC_SEED = 20261202
EXIT_OK, EXIT_REFUSED, EXIT_STOPPED = 0, 1, 3
WAITING_PHASES = ("PENDING", "QUEUED", "EXECUTING", "SUSPENDED", "HELD")
FAILED_PHASES = ("ERROR", "ABORTED")

_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,127}")
_GIT_SHA_RE = re.compile(r"[0-9a-f]{40}")
_CIRCLE_RE = re.compile(r"CIRCLE\('ICRS', ([-0-9.]+), ([-0-9.]+), ([-0-9.]+)\)")
COUNT_HEAD = "SELECT COUNT(*) AS n"


# ====================================================================== errors
class RunnerError(FermiDeskError):
    """The run cannot continue (a refusal; nothing was fabricated to work around it)."""


class ArchiveReplyError(RunnerError):
    """An archive reply this pipeline cannot read faithfully."""


class TransportError(RunnerError):
    """One HTTP request failed after its bounded retries."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class JobFailed(RunnerError):
    """An asynchronous TAP job ended in ``ERROR`` or ``ABORTED``."""


class JobTimeout(RunnerError):
    """An asynchronous TAP job did not finish in time (the batch is bisected)."""


class TooManyRows(RunnerError):
    """A batch would return more rows than one query may (the batch is bisected)."""


class ReplyRefused(RunnerError):
    """A reply that fails ruling v0.3.0-P4."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("reply refused: " + ", ".join(problems))
        self.problems = list(problems)


class BatchFailed(RunnerError):
    """One batch failed and was recorded as failed."""


class RunIncomplete(RunnerError):
    """The run stopped before every target was complete. No overlay is assembled."""


class CircuitOpenError(RunIncomplete):
    """The circuit breaker is open: no further request is sent in this run."""


class BudgetReached(RunIncomplete):
    """``--max-batches`` new batches were sent; the run stops cleanly and can resume."""


class HttpFailure(Exception):
    """One failed HTTP attempt (raised by an opener; never leaves ``RateLimitedClient``).

    ``detail`` is the short text a failure message quotes; ``body`` is a longer bounded
    excerpt of the error body, read only to classify the failure (``is_queue_full``).
    """

    def __init__(
        self,
        status: int | None,
        detail: str,
        retry_after: float | None = None,
        body: str = "",
    ) -> None:
        super().__init__(detail)
        self.status, self.detail, self.retry_after = status, detail, retry_after
        self.body = body


def is_queue_full(failure: HttpFailure) -> bool:
    """HTTP 400 whose body says the service's job queue is full (``QUEUE_FULL_MARKER``).

    A transient saturation of Gaia@AIP's anonymous queue, not a refused query. Any other
    HTTP 400 (malformed ADQL, a bad parameter) is a refusal and is never retried.
    """
    text = f"{failure.detail} {failure.body}".lower()
    return failure.status == 400 and QUEUE_FULL_MARKER in text


# ======================================================================== HTTP
@dataclass(frozen=True)
class HttpReply:
    status: int
    headers: Mapping[str, str]  # lower-case names
    body: bytes


Opener = Callable[[str, str, bytes | None], HttpReply]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is returned to the caller, never followed blindly."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def urllib_opener(
    cookie_jar: http.cookiejar.CookieJar | None = None, max_bytes: int = MAX_TAP_BYTES
) -> Opener:
    """The live opener: ``urllib`` with default TLS verification, no automatic redirect,
    a bounded read and, for an authenticated ESA session, a cookie jar held in memory."""
    handlers: list[Any] = [_NoRedirect()]
    if cookie_jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(cookie_jar))
    director = urllib.request.build_opener(*handlers)

    def open_url(method: str, url: str, data: bytes | None) -> HttpReply:
        request = urllib.request.Request(url, data=data, headers={"User-Agent": UA}, method=method)
        try:
            with director.open(request, timeout=HTTP_TIMEOUT_S) as response:
                body = response.read(max_bytes + 1)
                status, headers = response.status, response.headers
        except urllib.error.HTTPError as exc:
            headers = {k.lower(): v for k, v in exc.headers.items()}
            if exc.code in (301, 302, 303, 307, 308):
                return HttpReply(exc.code, headers, b"")
            text = " ".join(exc.read(ERROR_BODY_BYTES).decode("utf-8", errors="replace").split())
            raise HttpFailure(
                exc.code, text[:200], parse_retry_after(headers.get("retry-after")), text
            ) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise HttpFailure(None, f"{type(exc).__name__}: {exc}"[:200]) from exc
        if len(body) > max_bytes:
            raise ArchiveReplyError(f"a reply is larger than {max_bytes} bytes; not retried")
        return HttpReply(status, {k.lower(): v for k, v in headers.items()}, body)

    return open_url


class RateLimitedClient:
    """docs/V0_3_SPEC.md Section 5.2 rate-limit discipline around one opener.

    - at most one request in flight per endpoint (host), and ``min_interval`` seconds
      between the end of one request and the start of the next to the same host;
    - HTTP 429, 5xx and connection errors are retried at most ``max_retries`` times, after
      ``base_delay * 2**attempt`` seconds with up to 50% seeded jitter, never sooner than
      the server's ``Retry-After``;
    - any other 4xx (400 and 403 included) is not retried: a refusal is not argued with;
    - the one exception is ``is_queue_full``: an HTTP 400 that says the service's job
      queue is full (Gaia@AIP: ``Too many active jobs``) is saturation, not a refusal, and
      is retried under the same ``max_retries`` and back-off as a 429;
    - only URLs under the mission's frozen endpoints are requested.

    The circuit breaker counts failed *batches* and lives in ``Archive``. ``sleep``,
    ``monotonic`` and ``rng`` are injected so the discipline is testable offline; the jitter
    generator is explicit and seeded (it shapes waiting time only). Every retry is appended
    to ``retry_events`` (host, method, status, reason, attempt, delay) and passed to ``log``.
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
        base_delay: float = RETRY_BASE_DELAY_S,
        max_retry_after: float = MAX_RETRY_AFTER_S,
        log: Callable[[str], None] | None = None,
    ) -> None:
        if not isinstance(rng, np.random.Generator):
            raise TypeError("rng must be an explicit numpy.random.Generator")
        if not 0 <= max_retries <= MAX_RETRIES:
            raise ValueError(f"max_retries must be between 0 and {MAX_RETRIES}")
        if min_interval < DEFAULT_MIN_INTERVAL_S:
            raise ValueError(f"min_interval is never below {DEFAULT_MIN_INTERVAL_S} s")
        self.opener, self.rng = opener, rng
        self.allowed_prefixes = tuple(allowed_prefixes)
        self.sleep, self.monotonic = sleep, monotonic
        self.min_interval, self.max_retries = float(min_interval), int(max_retries)
        self.base_delay, self.max_retry_after = float(base_delay), float(max_retry_after)
        self.log = log or (lambda line: None)
        self.n_attempts = 0
        self.n_requests: Counter[str] = Counter()
        self.retry_events: list[dict[str, Any]] = []
        self._in_flight: set[str] = set()
        self._last_end: dict[str, float] = {}

    def request(
        self, method: str, url: str, data: bytes | None = None, *, retries: int | None = None
    ) -> HttpReply:
        if not url.startswith(self.allowed_prefixes):
            raise RunnerError(f"refusing a URL outside the mission's frozen endpoints: {url!r}")
        host = urllib.parse.urlparse(url).netloc
        if host in self._in_flight:
            raise RunnerError(f"a request to {host} is already in flight (max 1 per endpoint)")
        self._in_flight.add(host)
        try:
            return self._request(
                host, method, url, data, self.max_retries if retries is None else retries
            )
        finally:
            self._in_flight.discard(host)
            self._last_end[host] = self.monotonic()

    def _request(
        self, host: str, method: str, url: str, data: bytes | None, retries: int
    ) -> HttpReply:
        last = self._last_end.get(host)
        if last is not None:
            wait = self.min_interval - (self.monotonic() - last)
            if wait > 0:
                self.sleep(wait)
        self.n_requests[host] += 1
        for attempt in range(retries + 1):
            self.n_attempts += 1
            try:
                return self.opener(method, url, data)
            except HttpFailure as exc:
                what = f"{host}: {'HTTP ' + str(exc.status) if exc.status else 'no reply'}"
                queue_full = is_queue_full(exc)
                if queue_full:
                    what += f" job queue full ({QUEUE_FULL_MARKER!r})"
                retryable = (
                    exc.status is None or exc.status == 429 or exc.status >= 500 or queue_full
                )
                if not retryable or attempt == retries:
                    raise TransportError(f"{what} ({exc.detail})", exc.status) from exc
                if exc.retry_after is not None and exc.retry_after > self.max_retry_after:
                    raise TransportError(
                        f"{what}: Retry-After {exc.retry_after:.0f} s exceeds "
                        f"{self.max_retry_after:.0f} s; stop and resume later",
                        exc.status,
                    ) from exc
                delay = self.base_delay * 2**attempt * (1.0 + float(self.rng.uniform(0.0, 0.5)))
                if exc.retry_after is not None:
                    delay = max(delay, exc.retry_after)
                reason = (
                    "queue_full"
                    if queue_full
                    else "no_reply"
                    if exc.status is None
                    else f"http_{exc.status}"
                )
                self.retry_events.append(
                    {
                        "host": host,
                        "method": method,
                        "status": exc.status,
                        "reason": reason,
                        "attempt": attempt + 1,
                        "max_retries": retries,
                        "delay_s": round(delay, 3),
                    }
                )
                self.log(f"      retry {attempt + 1}/{retries}: {what}; waiting {delay:.1f} s")
                self.sleep(delay)
        raise AssertionError("unreachable")


class TapService:
    """One asynchronous TAP (UWS) job at a time on one pinned endpoint.

    ``run`` creates the job with ``PHASE=RUN``, polls ``/phase``, downloads
    ``/results/result`` and deletes the job, whatever happened. The job URL is rebuilt from
    the pinned base URL and the job id of the ``Location`` header; the header's own URL is
    never requested.
    """

    def __init__(
        self,
        base_url: str,
        tap_format: str,
        client: RateLimitedClient,
        *,
        poll_interval: float = POLL_INTERVAL_S,
        job_timeout: float = JOB_TIMEOUT_S,
    ) -> None:
        self.base_url, self.tap_format, self.client = base_url.rstrip("/"), tap_format, client
        self.poll_interval = max(float(poll_interval), client.min_interval)
        self.job_timeout = float(job_timeout)
        self.n_jobs = 0

    def _job_url(self, location: str | None) -> str:
        job_id = (location or "").rstrip("/").rsplit("/", 1)[-1]
        if _JOB_ID_RE.fullmatch(job_id) is None:
            raise ArchiveReplyError(f"the service returned no usable job id ({location!r})")
        return f"{self.base_url}/async/{job_id}"

    def run(self, adql: str, maxrec: int) -> bytes:
        form = {
            "REQUEST": "doQuery",
            "LANG": "ADQL",
            "FORMAT": self.tap_format,
            "PHASE": "RUN",
            "MAXREC": str(int(maxrec)),
            "QUERY": adql,
        }
        created = self.client.request(
            "POST", f"{self.base_url}/async", urllib.parse.urlencode(form).encode("ascii")
        )
        if created.status != 303:
            raise ArchiveReplyError(
                f"job creation answered HTTP {created.status}, not 303 See Other"
            )
        job_url = self._job_url(created.headers.get("location"))
        self.n_jobs += 1
        try:
            started = self.client.monotonic()
            while True:
                phase = self.client.request("GET", f"{job_url}/phase").body
                phase = phase.decode("ascii", errors="replace").strip().upper()
                if phase == "COMPLETED":
                    break
                if phase in FAILED_PHASES:
                    raise JobFailed(f"the job ended in phase {phase}{self._error_text(job_url)}")
                if phase not in WAITING_PHASES:
                    raise ArchiveReplyError(f"unknown UWS phase {phase[:40]!r}")
                if self.client.monotonic() - started > self.job_timeout:
                    raise JobTimeout(f"the job did not complete within {self.job_timeout:.0f} s")
                self.client.sleep(self.poll_interval)
            result = self.client.request("GET", f"{job_url}/results/result")
            if result.status in (301, 302, 303, 307, 308):
                # One hop, and only to a URL under the same pinned endpoint.
                result = self.client.request("GET", str(result.headers.get("location")))
            if result.status != 200:
                raise ArchiveReplyError(f"the result download answered HTTP {result.status}")
            return result.body
        finally:
            # The outcome above is what matters; a job that cannot be deleted expires.
            with contextlib.suppress(RunnerError):
                self.client.request("DELETE", job_url, retries=0)

    def _error_text(self, job_url: str) -> str:
        try:
            body = self.client.request("GET", f"{job_url}/error", retries=0).body
        except RunnerError:
            return ""
        text = " ".join(body.decode("utf-8", errors="replace").split())
        return f": {text[:200]}" if text else ""


# ======================================================================= cache
class Cache:
    """Raw archive replies under a SHA-256 manifest.

    ``root=None`` keeps everything in memory (dry run and tests: nothing touches the disk).
    An entry is reused only if its bytes still hash to the manifest entry. A cache is bound
    to one (spec, mirror, role): it is never reused for another freeze and never shared
    between the primary run and the mirror verification.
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
                "reused across freezes, mirrors or roles"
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

    def get(self, name: str) -> tuple[bytes, dict[str, Any]] | None:
        entry, raw = self.manifest.get(name), self._read(name)
        if not entry or raw is None or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            return None
        return raw, entry

    def put(self, name: str, data: bytes, entry: Mapping[str, Any]) -> dict[str, Any]:
        self._write(name, data)
        self.manifest[name] = {
            **entry,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
        self._flush()
        return self.manifest[name]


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
            "archive replies never enter Git"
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
    # The null value each FIELD declares in ``<VALUES null="..."/>`` (``None`` when none).
    declared_nulls: tuple[str | None, ...] = ()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _declared_null(field: ET.Element) -> str | None:
    """The ``null`` attribute of a FIELD's ``<VALUES>`` child (IVOA VOTable), if it has one."""
    for child in field:
        if _local(child.tag) == "VALUES":
            value = (child.get("null") or "").strip()
            if value:
                return value
    return None


def _merge_status(current: str | None, new: str) -> str:
    return new if current is None or current == "OK" else current


def parse_votable(raw: bytes) -> TapReply:
    """Decode a TABLEDATA VOTable into text cells, statuses and row counts.

    ``declared_row_count`` is the ``nrows`` attribute of the TABLE when the service writes
    one, otherwise the number of ``<TR>`` elements the stream holds. ``rows`` holds only the
    rows that decoded (one cell per FIELD), so a malformed row shows up as a count
    disagreement. A truncated or malformed stream is ``votable_complete = False``. A
    document type declaration or a binary serialization is refused outright. Every cell
    stays text: a 64-bit id is never parsed as a number here.

    A FIELD may declare how it writes null (``<VALUES null="..."/>``, IVOA VOTable): a cell
    of that column whose text is exactly the declared value is read as an empty cell
    (``None``). Nothing else is interpreted, and ``raw_sha256`` is the digest of the
    unmodified bytes. A null spelling that is not declared (Gaia@AIP writes ``0`` in a null
    id cell) is left as the archive's text for the kernel's ``archive_optional_id``.
    """
    digest = hashlib.sha256(raw).hexdigest()
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ArchiveReplyError("the reply carries a document type declaration; refused")
    parser = ET.XMLPullParser(events=("start", "end"))
    fields: list[str] = []
    nulls: list[str | None] = []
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
                nulls.append(_declared_null(elem))
            elif tag == "TR" and in_table:
                n_tr += 1
                cells = [
                    ("".join(td.itertext()).strip() or None)
                    for td in elem
                    if _local(td.tag) == "TD"
                ]
                if len(cells) == len(fields):
                    rows.append(
                        tuple(
                            None if null is not None and cell == null else cell
                            for cell, null in zip(cells, nulls, strict=True)
                        )
                    )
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
        tuple(nulls),
    )


def render_votable(
    columns: Sequence[str],
    rows: Sequence[Sequence[str | None]],
    *,
    status: str | None = "OK",
    trailing: str | None = None,
    nrows: bool = False,
    truncate: bool = False,
    nulls: Mapping[str, str] | None = None,
) -> bytes:
    """A TABLEDATA VOTable (SYNTHETIC archive and tests only).

    ``nulls`` maps a column to the value its FIELD declares in ``<VALUES null="..."/>``;
    the cells are written as given.
    """
    out = ['<?xml version="1.0" encoding="UTF-8"?>']
    out.append('<VOTABLE version="1.4" xmlns="http://www.ivoa.net/xml/VOTable/v1.3">')
    out.append('<RESOURCE type="results">')
    if status is not None:
        out.append(f'<INFO name="QUERY_STATUS" value={quoteattr(status)}/>')
    out.append(f"<TABLE{f' nrows={quoteattr(str(len(rows)))}' if nrows else ''}>")
    for column in columns:
        field = f'<FIELD name={quoteattr(column)} datatype="char" arraysize="*"'
        if nulls and column in nulls:
            out.append(f"{field}><VALUES null={quoteattr(nulls[column])}/></FIELD>")
        else:
            out.append(f"{field}/>")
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


def reply_problems(
    reply: TapReply, count_star: int, columns: Sequence[str] | None = None
) -> list[str]:
    """Ruling v0.3.0-P4 on one reply: every reason it cannot be accepted (empty if none)."""
    problems = []
    present = [s for s in (reply.query_status_leading, reply.query_status_trailing) if s]
    if not present:
        problems.append("missing_query_status")
    for status in present:
        if status == "OVERFLOW":
            problems.append("overflow")
        elif status == "ERROR":
            problems.append("query_error")
        elif status != "OK":
            problems.append(f"unknown_query_status:{status[:24]}")
    if not reply.votable_complete:
        problems.append("votable_incomplete")
    if not reply.declared_row_count == count_star == len(reply.rows) == reply.n_tr:
        problems.append("row_count_mismatch")
    if columns is not None and tuple(reply.columns) != tuple(columns):
        problems.append("unexpected_columns")
    return problems


def count_star_adql(adql: str) -> str:
    """``SELECT COUNT(*)`` over exactly the FROM / WHERE of a rendered template."""
    head, sep, body = adql.partition(" FROM ")
    if not head.startswith("SELECT ") or not sep:
        raise RunnerError("the ADQL is not SELECT ... FROM ...")
    return f"{COUNT_HEAD} FROM {body}"


def adql_sha256(adql: str) -> str:
    return hashlib.sha256(adql.encode("utf-8")).hexdigest()


# ============================================================== frozen mission
@dataclass(frozen=True)
class Frozen:
    """Everything read (never written) from the registry and the locked inputs."""

    root: Path
    spec_sha256: str
    inputs: GaiaDr4AuditInputs
    queries: Mapping[str, Any]
    endpoints: Mapping[str, str]
    probe_adql: str
    transport: Any
    n_pins: int
    output_max_bytes: int

    def binding(self, mirror: str, role: str) -> dict[str, str]:
        return {
            "job_id": JOB_ID,
            "spec_sha256": self.spec_sha256,
            "mirror": mirror,
            "role": role,
        }


def load_frozen(root: Path = ROOT) -> Frozen:
    """Load and verify the frozen mission and its locked inputs; refuse on any drift.

    The spec must hash to the digest pinned in this script and pass the registry loader;
    its pinned inputs must hold; its rules must be the kernel's; its transport block must
    be the discipline this script implements. Any difference is a refusal, never a silent
    substitution.
    """
    mission = load_mission(root, JOB_ID)
    if mission is None:
        raise ProvenanceError(f"no mission spec at data/missions/{JOB_ID}/spec.json")
    if mission.spec_sha256 != SPEC_SHA256:
        raise ProvenanceError(
            f"spec.json hashes to {mission.spec_sha256}, this script runs the freeze {SPEC_SHA256}"
        )
    fixed = mission.spec.fixed_catalog
    if fixed is None or mission.assignment is not None:
        raise ProvenanceError(f"{JOB_ID} is not a fixed-catalog mission without an assignment")
    n_pins = check_pinned_artifacts(mission, root)
    if fixed.rules.model_dump(mode="json") != audit.frozen_rules():
        raise ProvenanceError("the spec's rules are not the audit kernel's frozen rules")
    transport = fixed.transport
    if (
        transport.id_batch_size != DEFAULT_ID_BATCH
        or transport.pos_batch_size != DEFAULT_POS_BATCH
        or transport.max_rows_per_query != MAX_ROWS_PER_QUERY
        or transport.min_request_interval_s != DEFAULT_MIN_INTERVAL_S
        or transport.max_retries != MAX_RETRIES
        or transport.breaker_threshold != BREAKER_THRESHOLD
    ):
        raise ProvenanceError("the spec's transport block is not the one this script implements")
    queries = {query.query_id: query for query in fixed.queries}
    for query_id, columns in audit.QUERY_COLUMNS.items():
        if query_id not in queries or tuple(queries[query_id].columns) != columns:
            raise ProvenanceError(f"query {query_id} does not return the kernel's columns")
    if fixed.output_path != GAIA_DR4_OVERLAY_PATH or fixed.output_data_tier != "reproduced_archive":
        raise ProvenanceError("the spec's output is not the reproduced_archive overlay path")
    endpoints = {e.service_id: e.url.rstrip("/") for e in mission.spec.service_endpoints}
    if set(endpoints) != set(MIRRORS.values()) or set(TAP_FORMAT) != set(endpoints):
        raise ProvenanceError("the spec does not pin exactly the ESA and Gaia@AIP endpoints")
    inputs = load_gaia_dr4_audit_inputs(load_factor_graph(root), gaia_dr4_sentinels(fixed))
    return Frozen(
        root=Path(root),
        spec_sha256=mission.spec_sha256,
        inputs=inputs,
        queries=queries,
        endpoints=endpoints,
        probe_adql=fixed.schema_probe_adql,
        transport=transport,
        n_pins=n_pins,
        output_max_bytes=min(int(fixed.output_max_bytes), GAIA_DR4_OVERLAY_MAX_BYTES - 1),
    )


# ============================================================== ADQL rendering
def id_adql(frozen: Frozen, query_id: str, ids: Sequence[str]) -> str:
    """A ``by_id`` template with one batch of ids (decimal strings, never numbers)."""
    for value in ids:
        audit.require_id(value, f"{query_id} id")
    return frozen.queries[query_id].adql_template.replace("{id_list}", ", ".join(ids))


def cone_centre(target: audit.AuditTarget) -> tuple[str, str]:
    """The cone centre as it is written into the ADQL (7 decimals: 0.36 mas)."""
    return f"{target.ra_j2000_deg:.7f}", f"{target.dec_j2000_deg:.7f}"


def cone_adql(frozen: Frozen, targets: Sequence[audit.AuditTarget], radius: u.Quantity) -> str:
    """The ``by_cone`` template with one cone per target of the batch, joined with OR."""
    query = frozen.queries[audit.QUERY_LAYERS_BY_CONE]
    radius_deg = f"{radius.to_value(u.deg):.7f}"
    terms = []
    for target in targets:
        ra, dec = cone_centre(target)
        terms.append(
            query.cone_term_template.replace("{ra_deg}", ra)
            .replace("{dec_deg}", dec)
            .replace("{radius_deg}", radius_deg)
        )
    return query.adql_template.replace("{cone_predicate}", " OR ".join(terms))


def validate_templates(frozen: Frozen) -> list[str]:
    """Render every frozen template once and check what the transport relies on."""
    lines = []
    sample_ids = [str(SYNTHETIC_ID_BASE + 1), str(SYNTHETIC_ID_BASE + 2)]
    for query_id, query in frozen.queries.items():
        if query.kind == "by_id":
            adql = id_adql(frozen, query_id, sample_ids)
        elif query.kind == "by_cone":
            adql = cone_adql(frozen, frozen.inputs.targets[:2], audit.CONE_RADIUS)
        else:
            adql = query.adql_template
        twin = count_star_adql(adql)
        if "{" in adql or "}" in adql or re.search(r"\bTOP\b", adql, re.IGNORECASE):
            raise RunnerError(f"query {query_id} renders with a brace or TOP")
        if adql.partition(" FROM ")[2] != twin.partition(" FROM ")[2]:
            raise RunnerError(f"query {query_id}: the COUNT(*) twin has another FROM / WHERE")
        lines.append(
            f"{query_id:<24}{query.kind:<11}{len(query.columns):>2} columns; "
            f"{', '.join(t.split('.', 1)[1] for t in query.table_names)}"
        )
    worst = cone_adql(
        frozen, frozen.inputs.targets[: frozen.transport.pos_batch_size], audit.CONE_RADIUS
    )
    lines.append(
        f"longest request: {len(worst):,} characters "
        f"({frozen.transport.pos_batch_size} cones in one by_cone batch)"
    )
    return lines


# ===================================================================== archive
class Clock:
    """UTC timestamps (wall clock; recorded, never used by a rule)."""

    def __call__(self) -> str:
        return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Archive:
    """Batched, cached, fail-closed queries on one mirror.

    Every batch is a ``COUNT(*)`` job followed by the data job with ``MAXREC = COUNT(*) +
    1``, judged by ruling v0.3.0-P4. An accepted reply is cached with its count; a cached
    reply is never requested again. ``batches`` records every batch, accepted or failed;
    ``events`` records bisections. ``breaker_threshold`` consecutive failed batches open the
    circuit and nothing more is sent.
    """

    def __init__(
        self,
        frozen: Frozen,
        mirror: str,
        service: Any,
        cache: Cache,
        *,
        clock: Callable[[], str],
        code_git_sha: str,
        max_new_batches: int | None = None,
        max_rows: int = MAX_ROWS_PER_QUERY,
        id_batch: int = DEFAULT_ID_BATCH,
        pos_batch: int = DEFAULT_POS_BATCH,
        breaker_threshold: int = BREAKER_THRESHOLD,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.frozen, self.mirror, self.service, self.cache = frozen, mirror, service, cache
        self.clock, self.code_git_sha = clock, code_git_sha
        self.max_new_batches, self.max_rows = max_new_batches, int(max_rows)
        self.id_batch, self.pos_batch = int(id_batch), int(pos_batch)
        self.breaker_threshold = int(breaker_threshold)
        self.progress = progress or (lambda line: None)
        self.batches: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.cache_names: dict[str, str] = {}
        self.consecutive_failures = 0
        self.open = False
        self.n_new = 0
        self.n_cached = 0

    # ------------------------------------------------------------ one batch
    def _entry(self, query_id: str, adql: str, n_keys: int) -> dict[str, Any]:
        seq = sum(batch["query_id"] == query_id for batch in self.batches)
        return {
            "batch_id": f"{query_id}:{seq:04d}",
            "query_id": query_id,
            "mirror": self.mirror,
            "adql_sha256": adql_sha256(adql),
            "n_keys": int(n_keys),
            "count_star": None,
            "maxrec": None,
            "n_rows": None,
            "query_status_leading": None,
            "query_status_trailing": None,
            "votable_complete": None,
            "raw_sha256": None,
            "fetched_at_utc": None,
            "status": "failed",
            "failure": None,
        }

    def _accept(self, entry: dict[str, Any], reply: TapReply, count: int, when: str) -> None:
        entry.update(
            count_star=count,
            maxrec=count + 1,
            n_rows=len(reply.rows),
            query_status_leading=reply.query_status_leading,
            query_status_trailing=reply.query_status_trailing,
            votable_complete=reply.votable_complete,
            raw_sha256=reply.raw_sha256,
            fetched_at_utc=when,
            status="ok",
        )
        self.batches.append(entry)
        self.consecutive_failures = 0

    def _fail(self, entry: dict[str, Any], exc: Exception) -> None:
        entry["failure"] = f"{type(exc).__name__}: {exc}"[:300]
        entry["fetched_at_utc"] = self.clock()
        self.batches.append(entry)
        self.consecutive_failures += 1
        self.progress(f"      FAILED {entry['batch_id']}: {entry['failure']}")
        if self.consecutive_failures >= self.breaker_threshold:
            self.open = True
            raise CircuitOpenError(
                f"{self.consecutive_failures} consecutive failed batches on {self.mirror}: "
                "circuit breaker open, nothing more is sent"
            ) from exc
        raise BatchFailed(f"{entry['batch_id']}: {entry['failure']}") from exc

    def _count(self, adql: str) -> int:
        reply = parse_votable(self.service.run(count_star_adql(adql), 2))
        problems = reply_problems(reply, 1)
        cell = reply.rows[0][0] if len(reply.rows) == 1 and len(reply.rows[0]) == 1 else None
        if problems or cell is None or re.fullmatch(r"[0-9]{1,12}", cell) is None:
            raise ReplyRefused([f"count:{p}" for p in problems] or ["count:not_a_count"])
        return int(cell)

    def fetch(
        self, query_id: str, adql: str, n_keys: int, columns: Sequence[str] | None = None
    ) -> TapReply:
        """One batch, from the cache or from the archive.

        Raises ``TooManyRows`` / ``JobTimeout`` (the caller bisects; nothing is recorded),
        ``BatchFailed`` (recorded as failed), ``CircuitOpenError`` or ``BudgetReached``.
        """
        columns = audit.QUERY_COLUMNS[query_id] if columns is None else columns
        name = f"{query_id}-{adql_sha256(adql)[:40]}.vot"
        entry = self._entry(query_id, adql, n_keys)
        cached = self.cache.get(name)
        if cached is not None:
            raw, meta = cached
            reply = parse_votable(raw)
            problems = reply_problems(reply, int(meta["count_star"]), columns)
            if problems:
                raise ProvenanceError(f"cached reply {name} no longer passes: {problems}")
            self._accept(entry, reply, int(meta["count_star"]), str(meta["fetched_at_utc"]))
            self.cache_names[entry["batch_id"]] = name
            self.n_cached += 1
            return reply
        if self.open:
            raise CircuitOpenError("circuit breaker open: no further request is sent")
        if self.max_new_batches is not None and self.n_new >= self.max_new_batches:
            raise BudgetReached(
                f"--max-batches {self.max_new_batches} new batches were sent; re-run to resume"
            )
        try:
            count = self._count(adql)
            if count > self.max_rows:
                raise TooManyRows(f"{count} rows exceed {self.max_rows} per query")
            entry["count_star"], entry["maxrec"] = count, count + 1
            raw = self.service.run(adql, count + 1)
            reply = parse_votable(raw)
            entry.update(
                n_rows=len(reply.rows),
                query_status_leading=reply.query_status_leading,
                query_status_trailing=reply.query_status_trailing,
                votable_complete=reply.votable_complete,
                raw_sha256=reply.raw_sha256,
            )
            problems = reply_problems(reply, count, columns)
            if problems:
                raise ReplyRefused(problems)
        except (TooManyRows, JobTimeout):
            raise
        except (TransportError, JobFailed, ReplyRefused, ArchiveReplyError) as exc:
            self.n_new += 1
            self._fail(entry, exc)
            raise AssertionError("unreachable") from exc
        self.n_new += 1
        when = self.clock()
        self.cache.put(
            name,
            raw,
            {
                "kind": query_id,
                "adql_sha256": entry["adql_sha256"],
                "count_star": count,
                "maxrec": count + 1,
                "fetched_at_utc": when,
                "code_git_sha": self.code_git_sha,
            },
        )
        self._accept(entry, reply, count, when)
        self.cache_names[entry["batch_id"]] = name
        return reply

    # ------------------------------------------------------- batches of keys
    def _fetch_split(
        self, query_id: str, keys: Sequence[Any], render: Callable[[Sequence[Any]], str]
    ) -> list[tuple[Sequence[Any], TapReply]]:
        adql = render(keys)
        try:
            return [(keys, self.fetch(query_id, adql, len(keys)))]
        except (TooManyRows, JobTimeout) as exc:
            if len(keys) == 1:
                self.n_new += 1
                self._fail(self._entry(query_id, adql, 1), exc)
            self.events.append(
                {
                    "event": "bisected",
                    "query_id": query_id,
                    "n_keys": len(keys),
                    "reason": f"{type(exc).__name__}: {exc}"[:200],
                }
            )
            self.progress(f"      bisecting {query_id} ({len(keys)} keys): {exc}")
            middle = len(keys) // 2
            return self._fetch_split(query_id, keys[:middle], render) + self._fetch_split(
                query_id, keys[middle:], render
            )

    def fetch_keys(
        self,
        query_id: str,
        keys: Sequence[Any],
        render: Callable[[Sequence[Any]], str],
        batch_size: int,
    ) -> list[tuple[Sequence[Any], TapReply]]:
        """Every batch of ``keys``; a failed batch does not stop the others of its stage.

        Raises ``RunIncomplete`` after the stage when any batch failed (the cache keeps what
        arrived), and immediately when the breaker opens or the budget is spent.
        """
        out: list[tuple[Sequence[Any], TapReply]] = []
        failed: list[str] = []
        for start in range(0, len(keys), batch_size):
            try:
                out += self._fetch_split(query_id, keys[start : start + batch_size], render)
            except BatchFailed as exc:
                failed.append(str(exc))
        if failed:
            raise RunIncomplete(
                f"{len(failed)} batch(es) of {query_id} failed; no overlay is assembled from "
                f"partial data ({failed[0]})"
            )
        return out

    def fetch_one(self, query_id: str, adql: str, columns: Sequence[str] | None = None) -> TapReply:
        """A query with no key list (whole table, schema probe): it cannot be bisected."""
        try:
            return self.fetch(query_id, adql, 0, columns)
        except (TooManyRows, JobTimeout) as exc:
            self.n_new += 1
            try:
                self._fail(self._entry(query_id, adql, 0), exc)
            except BatchFailed as failed:
                raise RunIncomplete(str(failed)) from exc
            raise AssertionError("unreachable") from exc
        except BatchFailed as exc:
            raise RunIncomplete(str(exc)) from exc

    def manifest_sha256(self) -> str:
        """Digest of what this run read: the cache binding and each batch's reply digest."""
        return audit.canonical_sha256(
            {
                "binding": self.cache.manifest[BINDING_KEY],
                "entries": {
                    self.cache_names[b["batch_id"]]: b["raw_sha256"]
                    for b in self.batches
                    if b["status"] == "ok"
                },
            }
        )


def cells_of(reply: TapReply) -> list[dict[str, str | None]]:
    return [dict(zip(reply.columns, row, strict=True)) for row in reply.rows]


# ==================================================================== pipeline
@dataclass(frozen=True)
class RunResult:
    records: list[dict[str, Any]]
    hipparcos2_tables_present: bool
    n_published_tables: int


def probe_schema(frozen: Frozen, archive: Archive) -> tuple[bool, int]:
    """The release's published tables and columns; refuse if a pinned one is missing.

    Returns ``(hipparcos2_tables_present, number of published gaiadr4 tables)``.
    """
    reply = archive.fetch_one(SCHEMA_PROBE_QUERY_ID, frozen.probe_adql, audit.SCHEMA_PROBE_COLUMNS)
    published: dict[str, set[str]] = defaultdict(set)
    for cells in cells_of(reply):
        schema = (cells["schema_name"] or "").lower()
        table = (cells["table_name"] or "").lower()
        if schema != audit.RELEASE or not table or not cells["column_name"]:
            raise ArchiveReplyError("the schema probe returned a row outside gaiadr4")
        name = table if "." in table else f"{schema}.{table}"
        published[name].add(cells["column_name"].lower())
    missing = []
    for table in audit.PINNED_TABLES:
        if table not in published:
            missing.append(table)
            continue
        missing += [
            f"{table}.{column}"
            for column in audit.TABLE_COLUMNS[table]
            if column not in published[table]
        ]
    if missing:
        raise RunnerError(
            f"{archive.mirror} does not publish {len(missing)} pinned table(s) / column(s): "
            f"{missing[:8]}; no science query is sent"
        )
    hipparcos2 = any(name.split(".", 1)[1].startswith("hipparcos2") for name in published)
    return hipparcos2, len(published)


def _unit_vectors(ra_deg: Sequence[float], dec_deg: Sequence[float]) -> np.ndarray:
    ra, dec = np.radians(np.asarray(ra_deg, float)), np.radians(np.asarray(dec_deg, float))
    return np.stack([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)], axis=-1)


def _separation_arcsec(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Pairwise separations of unit vectors ``a`` (n, 3) and ``b`` (m, 3), shape (n, m)."""
    cross = np.linalg.norm(np.cross(a[:, None, :], b[None, :, :]), axis=-1)
    dot = np.einsum("ik,jk->ij", a, b)
    return np.degrees(np.arctan2(cross, dot)) * 3600.0


def cone_search(
    frozen: Frozen, archive: Archive, targets: Sequence[audit.AuditTarget], radius: u.Quantity
) -> dict[int, list[dict[str, Any]]]:
    """Layer-join rows of every target's cone, assigned to the target(s) they belong to.

    One query carries up to ``pos_batch`` cones. A row is assigned to each target of its
    batch whose cone (as written into the ADQL) contains it; a row inside no cone of its
    batch is an archive error, never silently dropped.
    """
    out: dict[int, list[dict[str, Any]]] = {t.target_index: [] for t in targets}
    replies = archive.fetch_keys(
        audit.QUERY_LAYERS_BY_CONE,
        list(targets),
        lambda chunk: cone_adql(frozen, chunk, radius),
        archive.pos_batch,
    )
    limit = float(f"{radius.to_value(u.deg):.7f}") * 3600.0 + CONE_SLACK_ARCSEC
    for chunk, reply in replies:
        layers = [audit.layers_from_join_row(cells) for cells in cells_of(reply)]
        if not layers:
            continue
        inputs = [audit.candidate_inputs(row) for row in layers]
        centres = [tuple(float(x) for x in cone_centre(t)) for t in chunk]
        separation = _separation_arcsec(
            _unit_vectors([i["ra_deg"] for i in inputs], [i["dec_deg"] for i in inputs]),
            _unit_vectors([c[0] for c in centres], [c[1] for c in centres]),
        )
        inside = separation <= limit
        if not inside.any(axis=1).all():
            raise ArchiveReplyError("a cone query returned a row outside every cone of its batch")
        for row_index, row in enumerate(layers):
            for target_index in np.flatnonzero(inside[row_index]):
                out[chunk[int(target_index)].target_index].append(row)
    return out


def _stage_b(
    target: audit.AuditTarget,
    rows: Sequence[Mapping[str, Any]],
    radius: u.Quantity,
    escalated: bool,
) -> dict[str, Any]:
    return audit.resolve_stage_b(
        target.target_block(),
        [audit.candidate_inputs(row) for row in rows],
        cone_radius=radius,
        escalated=escalated,
    )


def run_pipeline(
    frozen: Frozen, archive: Archive, progress: Callable[[str], None] | None = None
) -> RunResult:
    """The whole audit on one mirror. Raises ``RunIncomplete`` when a batch is missing."""
    say = progress or (lambda line: None)
    targets = frozen.inputs.targets
    hipparcos2, n_tables = probe_schema(frozen, archive)
    say(f"      schema probe: {n_tables} gaiadr4 tables published, every pinned column present")

    bright_query = frozen.queries[audit.QUERY_BRIGHT]
    bright_layers = [
        layer
        for cells in cells_of(archive.fetch_one(audit.QUERY_BRIGHT, bright_query.adql_template))
        if (layer := audit.layer_from_cells("bright", cells)) is not None
    ]
    bright_ids = [layer["source_id"] for layer in bright_layers]
    if len(set(bright_ids)) != len(bright_ids):
        raise ArchiveReplyError("the bright-star table lists a source twice")
    say(f"      bright-star table: {len(bright_layers)} rows")

    # ------------------------------------------------------------ Stage A
    bridge = [t for t in targets if t.bridge_dr3_source_id is not None]
    wanted = {t.bridge_dr3_source_id for t in bridge}
    forward: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for _, reply in archive.fetch_keys(
        audit.QUERY_BRIDGE_FORWARD,
        [t.bridge_dr3_source_id for t in bridge],
        lambda ids: id_adql(frozen, audit.QUERY_BRIDGE_FORWARD, ids),
        archive.id_batch,
    ):
        for cells in cells_of(reply):
            edge = audit.edge_from_cells(cells)
            if edge["dr3_source_id"] not in wanted:
                raise ArchiveReplyError("a neighbourhood row names a DR3 id that was not asked")
            forward[edge["dr3_source_id"]].append(edge)
    dr4_ids = sorted({e["source_id"] for edges in forward.values() for e in edges}, key=int)
    pointing_at: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for _, reply in archive.fetch_keys(
        audit.QUERY_BRIDGE_REVERSE,
        dr4_ids,
        lambda ids: id_adql(frozen, audit.QUERY_BRIDGE_REVERSE, ids),
        archive.id_batch,
    ):
        for cells in cells_of(reply):
            edge = audit.edge_from_cells(cells)
            pointing_at[edge["source_id"]][edge["dr3_source_id"]] = edge
    stage_a: dict[int, dict[str, Any]] = {}
    for target in bridge:
        dr3 = str(target.bridge_dr3_source_id)
        edges = forward.get(dr3, [])
        reverse = [
            edge
            for source_id in sorted({e["source_id"] for e in edges}, key=int)
            for other, edge in pointing_at.get(source_id, {}).items()
            if other != dr3
        ]
        stage_a[target.target_index] = audit.resolve_stage_a(
            dr3, str(target.bridge_id_origin), edges, reverse
        )
    say(
        f"      Stage A: {len(bridge)} DR3 ids -> "
        f"{sum(len(v) for v in forward.values())} forward edges, {len(dr4_ids)} DR4 sources"
    )

    # ------------------------------------------------------------ Stage B
    positional = [t for t in targets if audit.needs_stage_b(stage_a.get(t.target_index))]
    cone_rows = cone_search(frozen, archive, positional, audit.CONE_RADIUS)
    stage_b = {
        t.target_index: _stage_b(t, cone_rows[t.target_index], audit.CONE_RADIUS, False)
        for t in positional
    }
    escalate = [t for t in positional if stage_b[t.target_index]["status"] == "unmatched"]
    wide_rows = cone_search(frozen, archive, escalate, audit.ESCALATED_CONE_RADIUS)
    for target in escalate:
        cone_rows[target.target_index] = wide_rows[target.target_index]
        stage_b[target.target_index] = _stage_b(
            target, wide_rows[target.target_index], audit.ESCALATED_CONE_RADIUS, True
        )
    say(
        f"      Stage B: {len(positional)} positional searches at "
        f"{audit.CONE_RADIUS.to_value(u.arcsec):g} arcsec, {len(escalate)} repeated at "
        f"{audit.ESCALATED_CONE_RADIUS.to_value(u.arcsec):g} arcsec"
    )

    # ------------------------------------------- Stage C and the identity
    bright_rows = [audit.bright_inputs(layer) for layer in bright_layers]
    bright_by_id = {layer["source_id"]: layer for layer in bright_layers}
    stage_c: dict[int, dict[str, Any]] = {}
    identity: dict[int, dict[str, Any]] = {}
    for target in targets:
        index = target.target_index
        _, _, resolved = audit.resolve_ladder(stage_a.get(index), stage_b.get(index))
        stage_c[index] = audit.resolve_stage_c(target.target_block(), bright_rows, resolved)
        identity[index] = audit.resolve_identity(
            stage_a.get(index), stage_b.get(index), stage_c[index]
        )

    # -------------------------------------------------------------- layers
    empty = {"core": None, "consolidated": None, "flags": None}
    layers: dict[int, dict[str, Any]] = {}
    by_id_needed: list[str] = []
    for target in targets:
        index, who = target.target_index, identity[target.target_index]
        layer_id = who["layer_source_id"]
        if layer_id is None:
            layers[index] = dict(empty)
        elif who["resolution_stage"] == "B":
            layers[index] = next(
                row for row in cone_rows[index] if row["core"]["source_id"] == layer_id
            )
        else:
            by_id_needed.append(layer_id)
    fetched: dict[str, dict[str, Any]] = {}
    for _, reply in archive.fetch_keys(
        audit.QUERY_LAYERS_BY_ID,
        sorted(set(by_id_needed), key=int),
        lambda ids: id_adql(frozen, audit.QUERY_LAYERS_BY_ID, ids),
        archive.id_batch,
    ):
        for cells in cells_of(reply):
            row = audit.layers_from_join_row(cells)
            source_id = row["core"]["source_id"] if row["core"] else None
            if source_id is None or source_id in fetched:
                raise ArchiveReplyError("the layer join returned a missing or repeated source")
            fetched[source_id] = row
    for target in targets:
        index, who = target.target_index, identity[target.target_index]
        if index not in layers:
            layers[index] = dict(fetched.get(who["layer_source_id"], empty))
        bright_id = who["bright_source_id"]
        layers[index] = {
            **layers[index],
            "bright": bright_by_id[bright_id] if bright_id is not None else None,
        }
    say(f"      layers: {len(fetched)} sources read by id, the rest from their cone")

    # ----------------------------------------------------------------- NSS
    owners: dict[str, list[int]] = defaultdict(list)
    for target in targets:
        for source_id in audit.identity_source_ids(identity[target.target_index]):
            owners[source_id].append(target.target_index)
    owned_ids = sorted(owners, key=int)
    nss: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for table in audit.NSS_TABLES:
        query_id = audit.NSS_QUERY_IDS[table]
        for _, reply in archive.fetch_keys(
            query_id,
            owned_ids,
            lambda ids, query_id=query_id: id_adql(frozen, query_id, ids),
            archive.id_batch,
        ):
            for cells in cells_of(reply):
                primary = owners.get(str(cells.get("source_id")), [])
                secondary = owners.get(str(cells.get("source_id_secondary")), [])
                if not primary and not secondary:
                    raise ArchiveReplyError(f"{table} returned a row for a source not asked")
                for index in primary:
                    nss[index].append(audit.nss_row(table, cells, "primary"))
                for index in secondary:
                    nss[index].append(audit.nss_row(table, cells, "secondary"))
    say(
        f"      NSS: {len(owned_ids)} sources x {len(audit.NSS_TABLES)} tables, "
        f"{sum(len(v) for v in nss.values())} matched rows"
    )

    records = [
        audit.build_target_record(
            target.target_block(),
            target.baseline_block(),
            stage_a=stage_a.get(target.target_index),
            stage_b=stage_b.get(target.target_index),
            stage_c=stage_c[target.target_index],
            dr4=layers[target.target_index],
            nss=nss.get(target.target_index, []),
        )
        for target in targets
    ]
    return RunResult(records, hipparcos2, n_tables)


CAVEATS = (
    "Distances are inverse parallaxes under one signal-to-noise rule (>= 5); no prior-based "
    "distance estimate and no zero-point correction is applied to the canonical column.",
    "The identity of a target without a Gaia DR3 id rests on a positional match at J2000.0 "
    "after proper-motion propagation only (no radial-velocity or parallax term).",
    "outcome_class attributes a major EIRP shift to the first cause in a fixed order; it is "
    "a label for triage, not a physical model of the change.",
    "This overlay is not read by any likelihood: the locked catalog and every committed "
    "result are unchanged by it.",
)


def assemble_overlay(
    frozen: Frozen,
    result: RunResult,
    archive: Archive,
    *,
    data_tier: str,
    code_git_sha: str,
    clock: Callable[[], str],
) -> dict[str, Any]:
    """The overlay document of a complete run, sealed. Every count comes from the kernel."""
    failed = [b["batch_id"] for b in archive.batches if b["status"] != "ok"]
    if failed:
        raise RunIncomplete(f"{len(failed)} failed batch(es): no overlay is assembled")
    summary = audit.summarize(result.records)
    controls = audit.control_summary(result.records)
    times = sorted(b["fetched_at_utc"] for b in archive.batches)
    synthetic = data_tier != "reproduced_archive"
    doc = {
        "id": "bl_692_gaia_dr4_overlay" + ("_rehearsal" if synthetic else ""),
        "schema_version": 1,
        "data_tier": data_tier,
        "description": (
            ("SYNTHETIC REHEARSAL (no archive row; not a measurement). " if synthetic else "")
            + "Gaia DR4 astrometric audit of the 692 Breakthrough Listen primaries: DR4 "
            "identity, core / consolidated / bright astrometry and NSS solutions beside the "
            "locked Gaia DR3 baseline, the inverse-parallax distance under the frozen rule "
            "and the EIRP ratio (d_dr4 / d_baseline)^2. A non-destructive overlay: the "
            "locked catalog is not edited."
        ),
        "job_id": JOB_ID,
        "rule_version": audit.RULE_VERSION,
        "mission_spec_sha256": frozen.spec_sha256,
        "code_git_sha": code_git_sha,
        "fetched_at_utc": times[-1],
        "assembled_at_utc": clock(),
        "primary_mirror": archive.mirror,
        "verifier_mirror": None,
        "mirror_verification": None,
        "endpoints": dict(frozen.endpoints),
        "reference_epoch": f"J{audit.DR4_REFERENCE_EPOCH.to_value(u.yr):.1f}",
        "bl_692_csv_sha256": frozen.inputs.catalog_sha256,
        "isaacson_overlay_sha256": frozen.inputs.overlay_sha256,
        "hipparcos2_tables_present": bool(result.hipparcos2_tables_present),
        "pinned_tables": [
            {"table_name": table, "release_tag": audit.RELEASE} for table in audit.PINNED_TABLES
        ],
        "cache_manifest_sha256": archive.manifest_sha256(),
        "query_window_utc": [times[0], times[-1]],
        "n_targets": len(result.records),
        "rules": audit.frozen_rules(),
        "query_batches": list(archive.batches),
        "summary": summary,
        "controls": controls,
        "decision": audit.decide(summary, controls),
        "sentinels": audit.sentinel_audit(result.records),
        "targets": result.records,
        "caveats": list(CAVEATS),
    }
    return audit.seal_overlay(doc)


def check_document(frozen: Frozen, doc: Mapping[str, Any]) -> tuple[Any, str]:
    """Schema and full offline verification of an overlay document of either tier."""
    model = (
        GaiaDr4Bl692OverlayFile
        if doc.get("data_tier") == "reproduced_archive"
        else GaiaDr4Bl692RehearsalFile
    )
    record = model.model_validate(doc)
    detail = verify_gaia_dr4_overlay(
        doc, record, frozen.inputs, mission_spec_sha256=frozen.spec_sha256
    )
    return record, detail


# ========================================================== mirror verification
_IDENTITY_KEYS = ("identity_status", "resolution_stage", "dr4_source_id", "layer_source_id")


def _same(a: object, b: object) -> bool:
    """Equal, with floats compared to 1e-9 (two mirrors may print a float differently)."""
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return set(a) == set(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    return a == b and type(a) is type(b)


def mirror_diff(subject: Mapping[str, Any], verifier: Mapping[str, Any]) -> dict[str, Any]:
    """Compare a candidate with an independent re-query on the other mirror.

    Row counts per data query, source-id sets (the bridge edges, each cone's id digest, the
    resolved identity) and every astrometric value (layers and NSS rows) per target.

    The schema probe is not a data query: it lists every table a mirror publishes under
    the release, and a mirror may publish tables this audit never reads (Gaia@AIP served
    130 ``gaiadr4`` tables and ESA 120 on 2026-12-09, with identical columns in the 120
    they share). Its row count is therefore not compared. The schema check stays closed
    without it: ``probe_schema`` refuses a run whose mirror lacks a pinned table or column
    before any science query is sent, and the two documents' ``pinned_tables`` must be the
    same list here (a mismatch is counted in ``n_batch_count_differences``).
    """
    details: list[str] = []

    def totals(doc: Mapping[str, Any]) -> dict[str, int]:
        out: Counter[str] = Counter()
        for batch in doc["query_batches"]:
            out[batch["query_id"]] += int(batch["n_rows"] or 0)
        return dict(out)

    a_counts, b_counts = totals(subject), totals(verifier)
    count_diff = sorted(
        q
        for q in (set(a_counts) | set(b_counts)) - {SCHEMA_PROBE_QUERY_ID}
        if a_counts.get(q) != b_counts.get(q)
    )
    details += [f"rows of {q}: {a_counts.get(q)} vs {b_counts.get(q)}" for q in count_diff]
    n_count = len(count_diff)
    if subject["pinned_tables"] != verifier["pinned_tables"]:
        n_count += 1
        details.append("the two documents pin different tables")
    n_identity = n_astrometry = 0
    pairs = list(zip(subject["targets"], verifier["targets"], strict=False))
    for a, b in pairs:
        name = a["target_name"]
        ids_a = {
            "identity": {k: a["identity"].get(k) for k in _IDENTITY_KEYS},
            "bright": a["identity"].get("bright_source_id"),
            "edges": sorted(
                (e["dr3_source_id"], e["source_id"])
                for key in ("forward_edges", "reverse_edges")
                for e in (a["stage_a"] or {}).get(key, [])
            ),
            "cone": (a["stage_b"] or {}).get("cone_source_ids_sha256"),
        }
        ids_b = {
            "identity": {k: b["identity"].get(k) for k in _IDENTITY_KEYS},
            "bright": b["identity"].get("bright_source_id"),
            "edges": sorted(
                (e["dr3_source_id"], e["source_id"])
                for key in ("forward_edges", "reverse_edges")
                for e in (b["stage_a"] or {}).get(key, [])
            ),
            "cone": (b["stage_b"] or {}).get("cone_source_ids_sha256"),
        }
        if name != b["target_name"] or ids_a != ids_b:
            n_identity += 1
            details.append(f"{name}: source ids differ")
        if not _same(a["dr4"], b["dr4"]) or not _same(a["nss"], b["nss"]):
            n_astrometry += 1
            details.append(f"{name}: astrometric values differ")
    if len(subject["targets"]) != len(verifier["targets"]):
        n_identity += abs(len(subject["targets"]) - len(verifier["targets"]))
        details.append("the two documents hold a different number of targets")
    return {
        "n_targets_compared": len(pairs),
        "n_identity_differences": n_identity,
        "n_astrometry_differences": n_astrometry,
        "n_batch_count_differences": n_count,
        "identical": n_identity == 0 and n_astrometry == 0 and n_count == 0,
        "differences": details[:50],
    }


def verification_report(
    subject: Mapping[str, Any], verifier: Mapping[str, Any], *, clock: Callable[[], str]
) -> dict[str, Any]:
    if subject["primary_mirror"] == verifier["primary_mirror"]:
        raise RunnerError("a mirror does not verify itself: choose the other mirror")
    return {
        "job_id": JOB_ID,
        "subject_content_sha256": subject["content_sha256"],
        "subject_mirror": subject["primary_mirror"],
        "verifier_mirror": verifier["primary_mirror"],
        "verifier_code_git_sha": verifier["code_git_sha"],
        "verifier_cache_manifest_sha256": verifier["cache_manifest_sha256"],
        "verifier_query_window_utc": verifier["query_window_utc"],
        "verified_at_utc": clock(),
        **mirror_diff(subject, verifier),
    }


# =================================================================== promotion
def promotion_problems(frozen: Frozen, raw: bytes) -> tuple[dict[str, Any] | None, list[str]]:
    """Every reason a candidate cannot be promoted (empty when it can)."""
    problems: list[str] = []
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        return None, [f"the candidate is not JSON ({exc})"]
    if not isinstance(doc, dict):
        return None, ["the candidate is not a JSON object"]
    if doc.get("data_tier") != "reproduced_archive":
        problems.append(
            f"data_tier is {doc.get('data_tier')!r}: only a live reproduced_archive run is "
            "promoted (a synthetic rehearsal never is)"
        )
    sha = doc.get("code_git_sha")
    if not isinstance(sha, str) or _GIT_SHA_RE.fullmatch(sha) is None:
        problems.append(f"code_git_sha is {sha!r}: not a clean 40-hex commit (dirty or unknown)")
    targets = doc.get("targets") if isinstance(doc.get("targets"), list) else []
    names = {t.get("target_name") for t in targets if isinstance(t, dict)}
    if len(targets) != audit.N_TARGETS or len(names) != audit.N_TARGETS:
        problems.append(
            f"{len(targets)} target rows, {len(names)} distinct: exactly {audit.N_TARGETS} "
            "distinct targets are required"
        )
    batches = doc.get("query_batches") if isinstance(doc.get("query_batches"), list) else []
    failed = [b.get("batch_id") for b in batches if isinstance(b, dict) and b.get("status") != "ok"]
    if failed:
        problems.append(f"{len(failed)} failed batch(es): {failed[:5]}")
    overflow = [
        b.get("batch_id")
        for b in batches
        if isinstance(b, dict)
        and "OVERFLOW" in (b.get("query_status_leading"), b.get("query_status_trailing"))
    ]
    if overflow:
        problems.append(f"OVERFLOW in batch(es) {overflow[:5]}")
    try:
        size = len(audit.overlay_bytes(doc))
    except (TypeError, ValueError) as exc:
        size = len(raw)
        problems.append(f"the candidate cannot be serialised canonically ({exc})")
    if size > frozen.output_max_bytes:
        problems.append(
            f"{size} bytes: the overlay must be at most {frozen.output_max_bytes} bytes (< 5 MB)"
        )
    if problems:
        return doc, problems
    try:
        check_document(frozen, doc)
    except (FermiDeskError, ValidationError, KeyError, TypeError, ValueError) as exc:
        problems.append(f"offline re-verification failed: {type(exc).__name__}: {str(exc)[:400]}")
    return doc, problems


def with_verification(frozen: Frozen, doc: Mapping[str, Any], report_raw: bytes) -> dict[str, Any]:
    """The candidate with a passing mirror verification recorded, re-sealed."""
    report = json.loads(report_raw)
    if report.get("job_id") != JOB_ID or report.get("subject_content_sha256") != doc.get(
        "content_sha256"
    ):
        raise RunnerError("the verification report is not about this candidate")
    if report.get("identical") is not True:
        raise RunnerError("the mirror verification found differences: nothing is promoted")
    updated = {
        **doc,
        "verifier_mirror": report["verifier_mirror"],
        "mirror_verification": {
            "report_sha256": hashlib.sha256(report_raw).hexdigest(),
            "subject_content_sha256": report["subject_content_sha256"],
            "verified_at_utc": report["verified_at_utc"],
            "n_targets_compared": report["n_targets_compared"],
            "n_identity_differences": report["n_identity_differences"],
            "n_astrometry_differences": report["n_astrometry_differences"],
            "n_batch_count_differences": report["n_batch_count_differences"],
            "identical": True,
        },
    }
    sealed = audit.seal_overlay(updated)
    check_document(frozen, sealed)
    return sealed


def promote(candidate: Path, *, root: Path = ROOT, verification: Path | None = None) -> int:
    """Re-verify a candidate and write the overlay under ``root``. Refusals print why."""
    frozen = load_frozen(root)
    raw = Path(candidate).read_bytes()
    doc, problems = promotion_problems(frozen, raw)
    target = Path(root) / GAIA_DR4_OVERLAY_PATH
    if target.exists():
        problems.append(f"{GAIA_DR4_OVERLAY_PATH} already exists: a promoted overlay is locked")
    if problems or doc is None:
        print(f"REFUSED: {candidate} is not promoted")
        for problem in problems:
            print(f"  - {problem}")
        return EXIT_REFUSED
    if verification is not None:
        doc = with_verification(frozen, doc, Path(verification).read_bytes())
    data = audit.overlay_bytes(doc)
    if len(data) > frozen.output_max_bytes:
        print(f"REFUSED: {len(data)} bytes; the overlay must be at most {frozen.output_max_bytes}")
        return EXIT_REFUSED
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    print(f"Promoted -> {GAIA_DR4_OVERLAY_PATH} ({len(data):,} bytes)")
    print(f"  file sha256    : {digest}")
    print(f"  content_sha256 : {doc['content_sha256']}")
    print(f"  decision       : {doc['decision']['outcome']}")
    print(f"Pin it in data/surveys/{frozen.inputs.survey_id}.yaml:")
    print(f"  gaia_dr4_overlay_path: {GAIA_DR4_OVERLAY_PATH}")
    print(f"  gaia_dr4_overlay_sha256: {digest}")
    print("then run `uv run fermi-desk validate`.")
    return EXIT_OK


# =========================================================== SYNTHETIC archive
def _text(value: float | None) -> str | None:
    return None if value is None else repr(float(value))


def _propagate(
    ra: float, dec: float, pmra: float, pmdec: float, epoch_from: float, epoch_to: float
):
    ra_new, dec_new, _ = audit.back_propagate(
        ra * u.deg,
        dec * u.deg,
        pmra * u.mas / u.yr,
        pmdec * u.mas / u.yr,
        epoch_from * u.yr,
        epoch_to * u.yr,
    )
    return float(ra_new.to_value(u.deg)), float(dec_new.to_value(u.deg))


def _offset(ra: float, dec: float, east_arcsec: float, north_arcsec: float) -> tuple[float, float]:
    """A position displaced on the tangent plane (SYNTHETIC rows only)."""
    return _propagate(ra, dec, east_arcsec * 1000.0, north_arcsec * 1000.0, 0.0, 1.0)


SCRIPTED_BRIDGE = (
    "split_one_probable",
    "split_two_probable",
    "merge",
    "disappeared_recovered",
    "disappeared_unmatched",
    "no_probable_recovered",
    "core_only",
    "origin_change",
    "nss_two_body_shift",
    "nss_resolved_pair_secondary",
    "nss_acceleration_unchanged",
    "ruwe_null",
    "astrometric_params_63",
    "hip1692_class_jump",
    "measurement_shift",
    "low_snr_fallback",
    "bright_id_link",
    "position_inconsistent",
    "bias_null",
)
SCRIPTED_POSITIONAL = (
    "high_pm_2arcsec",
    "very_high_pm_escalated",
    "ambiguous_pair",
    "no_proper_motion",
    "magnitude_interloper",
    "unmatched_faint",
)


class SyntheticTables:
    """SYNTHETIC ``gaiadr4`` tables for the dry run and the tests (``synthetic_proxy``).

    Built deterministically from the real 692 target names, positions and magnitudes and a
    seeded generator. Every source id is at or above ``SYNTHETIC_ID_BASE`` and differs from
    the DR3 id it bridges, so no row can be mistaken for an archive row. Scripted cases are
    assigned by position in the catalog (``cases`` maps a case name to its target), never by
    a target's name; the sentinels get ordinary rows and are judged by the same rules.
    """

    def __init__(self, frozen: Frozen, seed: int = SYNTHETIC_SEED) -> None:
        self.rng = np.random.default_rng(seed)
        self.rows: dict[str, list[dict[str, str | None]]] = {t: [] for t in audit.PINNED_TABLES}
        self.cases: dict[str, str] = {}
        self._next = 0
        targets = frozen.inputs.targets
        plain = [t for t in targets if t.bridge_dr3_source_id and t.sentinel_role is None]
        for n, case in enumerate(SCRIPTED_BRIDGE):
            self.cases[case] = plain[7 + 23 * n].target_name
        idless = [t for t in targets if t.bridge_dr3_source_id is None]
        bright = sorted(
            (t for t in idless if t.vmag is not None and t.vmag <= audit.BRIGHT_VMAG),
            key=lambda t: (t.vmag, t.target_index),
        )
        faint = [t for t in idless if t not in bright]
        for n, case in enumerate(SCRIPTED_POSITIONAL):
            self.cases[case] = faint[5 + 17 * n].target_name
        self.cases["bright_position"] = bright[0].target_name
        self.cases["bright_matched_source"] = bright[5].target_name
        for name in (t.target_name for t in bright[-3:]):
            self.cases.setdefault("bright_absent", name)
        absent = {t.target_name for t in bright[-3:]}
        by_case = {name: case for case, name in self.cases.items() if case != "bright_absent"}
        for target in targets:
            case = by_case.get(target.target_name)
            if target.bridge_dr3_source_id is not None:
                self._bridge_target(target, case)
            elif target in bright:
                if target.target_name not in absent:
                    self._bright_target(target, case)
            else:
                self._positional_target(target, case)
            self._field_stars(target)

    # -------------------------------------------------------------- helpers
    def new_id(self) -> str:
        self._next += 1
        return str(SYNTHETIC_ID_BASE + self._next)

    def _motion(self) -> tuple[float, float]:
        pm = np.clip(self.rng.normal(0.0, 300.0, 2), -1500.0, 1500.0)
        return float(pm[0]), float(pm[1])

    def _place(self, target: audit.AuditTarget, pm: tuple[float, float], miss: float = 0.6):
        """A DR4 (epoch 2017.5) position whose back-propagation lands near the target."""
        east, north = (float(x) for x in self.rng.uniform(-miss, miss, 2))
        ra0, dec0 = _offset(target.ra_j2000_deg, target.dec_j2000_deg, east, north)
        return _propagate(ra0, dec0, pm[0], pm[1], 2000.0, 2017.5)

    def _source(
        self,
        source_id: str,
        position: tuple[float, float],
        pm: tuple[float, float] | None,
        parallax: float | None,
        parallax_error: float | None,
        g_mag: float | None,
        *,
        consolidated: bool = True,
        consolidated_parallax: float | None = None,
        ruwe: str | None = "1.02",
        params: str = "31",
        bias: str | None = "-0.017",
        non_single_star: str = "0",
        origin: str = "core",
    ) -> None:
        pmra, pmdec = pm if pm is not None else (None, None)
        common = {
            "solution_id": str(SYNTHETIC_ID_BASE + 999_000_001),
            "source_id": source_id,
            "designation": f"SYNTHETIC-DR4-{source_id}",
            "ref_epoch": "2017.5",
            "ra": _text(position[0]),
            "ra_error": "0.02",
            "dec": _text(position[1]),
            "dec_error": "0.02",
            "parallax": _text(parallax),
            "parallax_error": _text(parallax_error),
            # The archive's own rounded ratio: never what the distance rule uses.
            "parallax_over_error": (
                None
                if parallax is None or not parallax_error
                else f"{parallax / parallax_error:.2f}"
            ),
            "pmra": _text(pmra),
            "pmra_error": None if pm is None else "0.03",
            "pmdec": _text(pmdec),
            "pmdec_error": None if pm is None else "0.03",
            "pm": None if pm is None else _text(math.hypot(pm[0], pm[1])),
            "astrometric_params": params,
            "tentative_parallax_bias": bias,
            "blended": "false",
            "astrometric_gof_al": "1.1",
            "astrometric_excess_noise": "0.05",
            "ruwe": ruwe,
            "unreliable_astrometry": "false",
        }
        self.rows["gaiadr4.all_source_astrometry"].append(
            {
                **common,
                "quality_flag": "0",
                "spurious_class": "0",
                "in_gaia_source": "true" if consolidated else "false",
                "astro_pipeline": "synthetic",
                "duplicated_source": "false",
                "astrometric_duplicate_source_id": None,
                "raw_g_mean_mag": _text(g_mag),
            }
        )
        if consolidated:
            plx = parallax if consolidated_parallax is None else consolidated_parallax
            self.rows["gaiadr4.gaia_source"].append(
                {
                    **common,
                    "parallax": _text(plx),
                    "parallax_over_error": (
                        None if plx is None or not parallax_error else f"{plx / parallax_error:.2f}"
                    ),
                    "winning_source_id_astro": source_id,
                    "astrometry_origin": origin,
                    "phot_g_mean_mag": _text(g_mag),
                    "bp_rp": "1.1",
                }
            )
        self.rows["gaiadr4.all_source_flags"].append(
            {
                "source_id": source_id,
                "in_gaia_source": "true" if consolidated else "false",
                "non_single_star": non_single_star,
                "sea_env_flag": "0",
                "has_epoch_astrometry": "true",
            }
        )

    def _edge(self, dr3: str, source_id: str, *, probable: bool = True, mas: float = 12.0) -> None:
        self.rows["gaiadr4.dr3_neighbourhood"].append(
            {
                "dr3_source_id": dr3,
                "source_id": source_id,
                "angular_distance": _text(mas),  # milliarcseconds, as the archive gives it
                "magnitude_difference": "0.01",
                "proper_motion_propagation": "true",
                "probable_match": "true" if probable else "false",
            }
        )

    def _bright_row(
        self,
        position: tuple[float, float],
        pm: tuple[float, float],
        parallax: float,
        matched: str | None,
    ) -> str:
        source_id = self.new_id()
        self.rows["gaiadr4.bright_source_astrometry"].append(
            {
                "solution_id": str(SYNTHETIC_ID_BASE + 999_000_002),
                "source_id": source_id,
                "designation": f"SYNTHETIC-DR4-BRIGHT-{source_id}",
                "ref_epoch": "2017.5",
                "matched_source_id": matched,
                "ra": _text(position[0]),
                "ra_error": "0.3",
                "dec": _text(position[1]),
                "dec_error": "0.3",
                "parallax": _text(parallax),
                "parallax_error": "0.25",
                "parallax_over_error": f"{parallax / 0.25:.2f}",
                "pmra": _text(pm[0]),
                "pmra_error": "0.2",
                "pmdec": _text(pm[1]),
                "pmdec_error": "0.2",
                "pm": _text(math.hypot(pm[0], pm[1])),
                "astrometric_params": "31",
                "ruwe": "1.4",
            }
        )
        return source_id

    def _nss(self, table: str, **cells: str | None) -> None:
        row = dict.fromkeys(audit.TABLE_COLUMNS[table])
        row["solution_id"] = str(SYNTHETIC_ID_BASE + 999_000_003)
        row.update(cells)
        self.rows[table].append(row)

    def _parallax(self, target: audit.AuditTarget) -> tuple[float, float]:
        """An ordinary SYNTHETIC DR4 parallax near the locked baseline, by the same rule
        for every target: a baseline that is a Gaia DR3 parallax is repeated closely; a
        legacy distance with a low-significance DR3 parallax stays low-significance; any
        other legacy distance gets the parallax of that distance."""
        noise = float(self.rng.normal(0.0, 1.0))
        if target.dist_source == audit.BASELINE_DR3_PARALLAX and target.gaia_parallax_mas:
            return target.gaia_parallax_mas * (1.0 + 0.002 * noise), 0.02
        if target.gaia_parallax_mas is not None:
            plx = max(abs(target.gaia_parallax_mas), 0.05)
            return plx, plx / 2.0
        return 1000.0 / target.dist_pc * (1.0 + 0.01 * noise), 0.03

    def _g(self, target: audit.AuditTarget) -> float:
        return (target.vmag if target.vmag is not None else 12.0) - 0.3

    # ---------------------------------------------------------- populations
    def _bridge_target(self, target: audit.AuditTarget, case: str | None) -> None:
        dr3, source_id = str(target.bridge_dr3_source_id), self.new_id()
        pm = self._motion()
        plx, err = self._parallax(target)
        position = self._place(target, pm)
        options: dict[str, Any] = {}
        if case == "disappeared_unmatched":
            return
        if case == "position_inconsistent":
            position = _propagate(
                *_offset(target.ra_j2000_deg, target.dec_j2000_deg, 8.0, 0.0), *pm, 2000.0, 2017.5
            )
        if case == "core_only":
            options["consolidated"] = False
        if case == "origin_change":
            options.update(consolidated_parallax=plx / 1.6, origin="nss")
        if case in ("nss_two_body_shift", "nss_resolved_pair_secondary", "measurement_shift"):
            plx /= 1.5
        if case == "hip1692_class_jump":
            plx /= 4.0
        if case == "low_snr_fallback":
            err = plx / 3.0
        if case == "ruwe_null":
            options["ruwe"] = None
        if case == "astrometric_params_63":
            options["params"] = "63"
        if case == "bias_null":
            options["bias"] = None
        if case == "nss_two_body_shift":
            options["non_single_star"] = "2"
        self._source(source_id, position, pm, plx, err, self._g(target), **options)
        if case == "no_probable_recovered":
            self._edge(dr3, source_id, probable=False, mas=900.0)
        elif case != "disappeared_recovered":
            self._edge(dr3, source_id)
        if case in ("split_one_probable", "split_two_probable"):
            second = self.new_id()
            self._source(
                second,
                _propagate(
                    *_offset(target.ra_j2000_deg, target.dec_j2000_deg, 1.4, 0.9),
                    *pm,
                    2000.0,
                    2017.5,
                ),
                pm,
                plx,
                err,
                self._g(target) + 1.5,
            )
            self._edge(dr3, second, probable=case == "split_two_probable", mas=1650.0)
        if case == "merge":
            self._edge(self.new_id(), source_id, mas=140.0)  # another DR3 source, not a target
        if case == "nss_two_body_shift":
            self._nss(
                "gaiadr4.nss_two_body_orbit",
                source_id=source_id,
                solution_type="Orbital",
                parallax=_text(plx),
                parallax_error=_text(err),
                period="412.5",
                eccentricity="0.31",
                significance="38.0",
                gof="1.2",
                tuwe="1.05",
                flags="0",
            )
            self._nss(
                "gaiadr4.nss_multiplicity",
                source_id=source_id,
                number_of_pairs="1",
                related_sources=source_id,
            )
        if case == "nss_resolved_pair_secondary":
            self._nss(
                "gaiadr4.nss_resolved_pair",
                source_id=self.new_id(),  # the pair's primary is another source
                source_id_secondary=source_id,
                solution_type="ResolvedPair",
                parallax=_text(plx),
                parallax_error=_text(err),
                separation="820.0",
                separation_au="14.0",
                tuwe_primary="1.1",
                tuwe_secondary="1.3",
                flags="0",
            )
        if case == "nss_acceleration_unchanged":
            self._nss(
                "gaiadr4.nss_acceleration_astro",
                source_id=source_id,
                solution_type="Acceleration7",
                parallax=_text(plx),
                parallax_error=_text(err),
                ruwe="1.9",
                tuwe="1.0",
                significance="22.0",
                gof="0.9",
                flags="0",
            )
        if case == "bright_id_link":
            self._bright_row(position, pm, plx, source_id)

    def _positional_target(self, target: audit.AuditTarget, case: str | None) -> None:
        if case == "unmatched_faint":
            return
        pm: tuple[float, float] | None = self._motion()
        if case == "high_pm_2arcsec":
            pm = (1414.2135623730951, 1414.2135623730951)  # 2.0 arcsec/yr: 35 arcsec in 17.5 yr
        if case == "very_high_pm_escalated":
            pm = (4242.640687119285, -4242.640687119285)  # 6.0 arcsec/yr: 105 arcsec
        plx, err = self._parallax(target)
        if case == "no_proper_motion":
            position = _offset(target.ra_j2000_deg, target.dec_j2000_deg, 0.3, -0.2)
            self._source(self.new_id(), position, None, None, None, self._g(target), params="3")
            return
        self._source(self.new_id(), self._place(target, pm), pm, plx, err, self._g(target))
        if case in ("ambiguous_pair", "magnitude_interloper"):
            place = _propagate(
                *_offset(target.ra_j2000_deg, target.dec_j2000_deg, -1.1, 0.8), *pm, 2000.0, 2017.5
            )
            fainter = 0.4 if case == "ambiguous_pair" else 7.5
            self._source(self.new_id(), place, pm, plx, err, self._g(target) + fainter)

    def _bright_target(self, target: audit.AuditTarget, case: str | None) -> None:
        pm = self._motion()
        position = self._place(target, pm, miss=1.0)
        matched = None
        if case == "bright_matched_source":
            # Its faint-pipeline counterpart sits 5 arcsec off at J2000.0: Stage B does not
            # match it, the bright row does, and the layers are then read by id.
            matched = self.new_id()
            place = _propagate(
                *_offset(target.ra_j2000_deg, target.dec_j2000_deg, 5.0, 0.0), *pm, 2000.0, 2017.5
            )
            self._source(matched, place, pm, 1000.0 / target.dist_pc, 0.4, self._g(target))
        self._bright_row(position, pm, 1000.0 / target.dist_pc, matched)

    def _field_stars(self, target: audit.AuditTarget) -> None:
        """Unrelated faint sources around the target (never within 3.5 arcsec of it)."""
        for _ in range(3):
            distance = float(self.rng.uniform(3.6, 55.0))
            angle = float(self.rng.uniform(0.0, 2.0 * math.pi))
            position = _offset(
                target.ra_j2000_deg,
                target.dec_j2000_deg,
                distance * math.sin(angle),
                distance * math.cos(angle),
            )
            pm = (float(self.rng.normal(0.0, 4.0)), float(self.rng.normal(0.0, 4.0)))
            g_mag = (target.vmag if target.vmag is not None else 12.0) + float(
                self.rng.uniform(5.0, 8.0)
            )
            self._source(self.new_id(), position, pm, 0.6, 0.2, g_mag)


SYNTHETIC_QUEUE_FULL_BODY = (
    'SYNTHETIC: <INFO name="QUERY_STATUS" value="ERROR">QUERY: Too many active jobs. '
    "Please abort some of your active jobs.</INFO>"
)


def _is_id_column(column: str) -> bool:
    """Whether a reply column (join prefix included) holds a 64-bit Gaia id."""
    return "source_id" in column or column.endswith("solution_id")


# The columns both live mirrors declare as VOTable ``boolean``: the stored flags and the two
# bridge booleans.
SYNTHETIC_BOOLEAN_COLUMNS = (
    *audit.BOOL_FLAG_COLUMNS,
    "proper_motion_propagation",
    "probable_match",
)
SYNTHETIC_BOOLEAN_TF = {"true": "T", "false": "F"}


def _is_boolean_column(column: str) -> bool:
    """Whether a reply column (join prefix included) is a VOTable ``boolean``."""
    return any(column == name or column.endswith(f"_{name}") for name in SYNTHETIC_BOOLEAN_COLUMNS)


class SyntheticTapServer:
    """An in-memory asynchronous TAP (UWS) service over ``SyntheticTables``.

    It answers the frozen ADQL and nothing else: each request body is matched against the
    spec's templates (data query or its ``COUNT(*)`` twin) and evaluated on the SYNTHETIC
    rows. ``MAXREC`` is honoured the way TAP does: a result cut by it is marked
    ``OVERFLOW``. ``faults`` injects transport failures for the refusal rehearsals.

    ``null_id_zero`` reproduces how Gaia@AIP was observed to serialise SQL NULL in a 64-bit
    id column (2026-12-03): the text ``0``, with no ``<VALUES null>`` declaration. It covers
    stored nulls and the id columns of a LEFT JOIN miss; every other null stays empty.

    ``boolean_tf`` reproduces how ESA was observed to serialise a VOTable ``boolean`` cell
    (2026-12-09): ``T`` / ``F``, where Gaia@AIP writes ``true`` / ``false`` (the spelling the
    SYNTHETIC tables hold).
    """

    def __init__(
        self,
        frozen: Frozen,
        tables: SyntheticTables,
        base_url: str,
        *,
        qualified_table_names: bool = True,
        hipparcos2: bool = False,
        faults: Sequence[Mapping[str, Any]] = (),
        null_id_zero: bool = False,
        boolean_tf: bool = False,
    ) -> None:
        self.null_id_zero = bool(null_id_zero)
        self.n_null_ids_as_zero = 0
        self.boolean_tf = bool(boolean_tf)
        self.n_booleans_as_tf = 0
        self.base_url = base_url.rstrip("/")
        self.tables, self.qualified, self.hipparcos2 = (
            tables.rows,
            qualified_table_names,
            hipparcos2,
        )
        self.faults = [dict(fault) for fault in faults]
        self.jobs: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []
        self.adql_log: list[str] = []
        self.form_log: list[dict[str, str]] = []
        self.max_live_jobs = 0
        self.n_created = self.n_deleted = 0
        self._probe_body = frozen.probe_adql.partition(" FROM ")[2]
        self._matchers = []
        for query_id, query in frozen.queries.items():
            head, _, body = query.adql_template.partition(" FROM ")
            pattern = re.escape(body)
            pattern = pattern.replace(re.escape("{id_list}"), r"([0-9, ]+)")
            pattern = pattern.replace(re.escape("{cone_predicate}"), r"(.+)")
            self._matchers.append((query_id, head, re.compile(pattern)))
        core = self.tables["gaiadr4.all_source_astrometry"]
        self._core_vectors = _unit_vectors(
            [float(r["ra"]) for r in core], [float(r["dec"]) for r in core]
        )
        self._consolidated = {r["source_id"]: r for r in self.tables["gaiadr4.gaia_source"]}
        self._flags = {r["source_id"]: r for r in self.tables["gaiadr4.all_source_flags"]}

    # ------------------------------------------------------------ evaluation
    def _join(self, core: Mapping[str, str | None]) -> dict[str, str | None]:
        row: dict[str, str | None] = {}
        sources = {
            "core": core,
            "consolidated": self._consolidated.get(core["source_id"], {}),
            "flags": self._flags.get(core["source_id"], {}),
        }
        for layer, prefix in audit.JOIN_PREFIXES.items():
            for column in audit.TABLE_COLUMNS[audit.LAYER_TABLE[layer]]:
                row[f"{prefix}{column}"] = sources[layer].get(column)
        return row

    def _select(self, query_id: str, match: re.Match) -> list[dict[str, str | None]]:
        ids = set()
        if match.groups() and query_id != audit.QUERY_LAYERS_BY_CONE:
            ids = {part.strip() for part in match.group(1).split(",")}
        if query_id == audit.QUERY_BRIDGE_FORWARD:
            return [
                r for r in self.tables["gaiadr4.dr3_neighbourhood"] if r["dr3_source_id"] in ids
            ]
        if query_id == audit.QUERY_BRIDGE_REVERSE:
            return [r for r in self.tables["gaiadr4.dr3_neighbourhood"] if r["source_id"] in ids]
        core = self.tables["gaiadr4.all_source_astrometry"]
        if query_id == audit.QUERY_LAYERS_BY_ID:
            return [self._join(r) for r in core if r["source_id"] in ids]
        if query_id == audit.QUERY_LAYERS_BY_CONE:
            cones = _CIRCLE_RE.findall(match.group(1))
            if not cones or len(cones) != match.group(1).count("CONTAINS("):
                raise ValueError("unreadable cone predicate")
            centres = _unit_vectors([float(c[0]) for c in cones], [float(c[1]) for c in cones])
            radii = np.array([float(c[2]) for c in cones]) * 3600.0
            inside = (_separation_arcsec(self._core_vectors, centres) <= radii[None, :]).any(axis=1)
            return [self._join(core[int(i)]) for i in np.flatnonzero(inside)]
        if query_id == audit.QUERY_BRIGHT:
            return list(self.tables["gaiadr4.bright_source_astrometry"])
        table = next(t for t, q in audit.NSS_QUERY_IDS.items() if q == query_id)
        return [
            r
            for r in self.tables[table]
            if r["source_id"] in ids
            or (table.endswith("nss_resolved_pair") and r.get("source_id_secondary") in ids)
        ]

    def _probe(self) -> list[dict[str, str | None]]:
        published = {table: audit.TABLE_COLUMNS[table] for table in audit.PINNED_TABLES}
        published["gaiadr4.epoch_astrometry"] = ("source_id", "transit_id")
        if self.hipparcos2:
            published[audit.ABSENT_HIPPARCOS2_TABLES[0]] = ("source_id", "original_ext_source_id")
        return [
            {
                "schema_name": audit.RELEASE,
                "table_name": table if self.qualified else table.split(".", 1)[1],
                "column_name": column,
            }
            for table, columns in published.items()
            for column in columns
        ]

    def execute(self, adql: str) -> tuple[str, tuple[str, ...], list[tuple[str | None, ...]]]:
        """``(query_id, columns, rows)`` of one ADQL string; ``ValueError`` if it is not
        one of the frozen queries."""
        head, _, body = adql.partition(" FROM ")
        is_count = head == COUNT_HEAD
        if body == self._probe_body:
            query_id, columns, rows = (
                SCHEMA_PROBE_QUERY_ID,
                audit.SCHEMA_PROBE_COLUMNS,
                self._probe(),
            )
        else:
            for query_id, select_head, pattern in self._matchers:
                match = pattern.fullmatch(body)
                if match is not None and (is_count or head == select_head):
                    columns, rows = audit.QUERY_COLUMNS[query_id], self._select(query_id, match)
                    break
            else:
                raise ValueError("not a frozen query of this mission")
        if is_count:
            return query_id, ("n",), [(str(len(rows)),)]
        cells = [tuple(r.get(c) for c in columns) for r in rows]
        if self.null_id_zero and query_id != SCHEMA_PROBE_QUERY_ID:
            is_id = [_is_id_column(c) for c in columns]
            self.n_null_ids_as_zero += sum(
                flag and value is None
                for row in cells
                for flag, value in zip(is_id, row, strict=True)
            )
            cells = [
                tuple(
                    audit.ARCHIVE_NULL_ID_CELL if flag and value is None else value
                    for flag, value in zip(is_id, row, strict=True)
                )
                for row in cells
            ]
        if self.boolean_tf and query_id != SCHEMA_PROBE_QUERY_ID:
            is_boolean = [_is_boolean_column(c) for c in columns]
            self.n_booleans_as_tf += sum(
                flag and value in SYNTHETIC_BOOLEAN_TF
                for row in cells
                for flag, value in zip(is_boolean, row, strict=True)
            )
            cells = [
                tuple(
                    SYNTHETIC_BOOLEAN_TF.get(value, value) if flag else value
                    for flag, value in zip(is_boolean, row, strict=True)
                )
                for row in cells
            ]
        return query_id, tuple(columns), cells

    # ------------------------------------------------------------------ UWS
    def _fault(self, query_id: str, is_count: bool, n_rows: int, stage: str) -> str | None:
        for fault in self.faults:
            if (
                fault.get("stage", "result") == stage
                and fault.get("query_id") in (None, query_id)
                and bool(fault.get("count", False)) == is_count
                and n_rows >= int(fault.get("min_rows", 0))
                and int(fault.get("times", 1)) > 0
            ):
                fault["times"] = int(fault.get("times", 1)) - 1
                return str(fault["kind"])
        return None

    def _render(self, job: Mapping[str, Any]) -> bytes:
        columns, rows, maxrec = job["columns"], job["rows"], job["maxrec"]
        kind = job["fault"]
        if kind == "count_mismatch":
            rows = rows[:-1] if rows else [tuple(None for _ in columns)]
        status, trailing = "OK", None
        if len(rows) > maxrec or kind == "overflow":
            rows, trailing = rows[:maxrec], "OVERFLOW"
        if kind == "error":
            status = "ERROR"
        if kind == "missing_status":
            status = None
        if kind == "unknown_status":
            status = "PARTIAL"
        return render_votable(
            columns, rows, status=status, trailing=trailing, truncate=kind == "truncated"
        )

    def open(self, method: str, url: str, data: bytes | None) -> HttpReply:
        self.requests.append((method, url))
        if not url.startswith(self.base_url + "/async"):
            raise HttpFailure(404, "SYNTHETIC: unknown path")
        tail = url[len(self.base_url) + len("/async") :].strip("/")
        if method == "POST" and not tail:
            form = dict(urllib.parse.parse_qsl((data or b"").decode("ascii")))
            if form.get("PHASE") != "RUN" or form.get("REQUEST") != "doQuery":
                raise HttpFailure(400, "SYNTHETIC: PHASE=RUN and REQUEST=doQuery are required")
            adql = form.get("QUERY", "")
            self.adql_log.append(adql)
            self.form_log.append(form)
            job: dict[str, Any] = {"polls": 0, "fault": None, "phase": "COMPLETED"}
            try:
                query_id, columns, rows = self.execute(adql)
            except ValueError as exc:
                job.update(phase="ERROR", error=f"SYNTHETIC: {exc}", query_id=None)
            else:
                is_count = adql.startswith(COUNT_HEAD)
                n_rows = int(rows[0][0]) if is_count else len(rows)
                http_fault = self._fault(query_id, is_count, n_rows, "create")
                if http_fault == "queue_full":
                    raise HttpFailure(400, SYNTHETIC_QUEUE_FULL_BODY, None)
                if http_fault == "bad_request":
                    raise HttpFailure(400, "SYNTHETIC: ADQL syntax error near FROM", None)
                if http_fault is not None:
                    raise HttpFailure(int(http_fault), "SYNTHETIC: injected", None)
                job.update(
                    query_id=query_id,
                    columns=columns,
                    rows=rows,
                    maxrec=int(form.get("MAXREC", "0")),
                    fault=self._fault(query_id, is_count, n_rows, "result"),
                )
                if job["fault"] == "job_error":
                    job.update(phase="ERROR", error="SYNTHETIC: injected job error")
            self.n_created += 1
            job_id = f"synthetic{self.n_created:06d}"
            self.jobs[job_id] = job
            self.max_live_jobs = max(self.max_live_jobs, len(self.jobs))
            return HttpReply(303, {"location": f"{self.base_url}/async/{job_id}"}, b"")
        job_id, _, rest = tail.partition("/")
        job = self.jobs.get(job_id)
        if job is None:
            raise HttpFailure(404, "SYNTHETIC: no such job")
        if method == "DELETE" and not rest:
            del self.jobs[job_id]
            self.n_deleted += 1
            return HttpReply(200, {}, b"")
        if method == "GET" and rest == "phase":
            job["polls"] += 1
            if job["fault"] == "timeout":
                return HttpReply(200, {}, b"EXECUTING")
            return HttpReply(200, {}, b"EXECUTING" if job["polls"] == 1 else job["phase"].encode())
        if method == "GET" and rest == "error":
            return HttpReply(200, {}, str(job.get("error", "")).encode())
        if method == "GET" and rest == "results/result" and job["phase"] == "COMPLETED":
            return HttpReply(200, {}, self._render(job))
        raise HttpFailure(404, "SYNTHETIC: unknown job resource")


class VirtualTime:
    """A clock that advances only when something sleeps (dry run and tests: no waiting)."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(float(seconds))
        self.now += float(seconds)

    def monotonic(self) -> float:
        return self.now


def synthetic_archive(
    frozen: Frozen,
    tables: SyntheticTables,
    mirror: str = audit.PRIMARY_SERVICE_ID,
    *,
    faults: Sequence[Mapping[str, Any]] = (),
    clock: Callable[[], str] | None = None,
    job_timeout: float = JOB_TIMEOUT_S,
    **archive_options: Any,
) -> tuple[Archive, SyntheticTapServer, VirtualTime]:
    """An ``Archive`` whose every byte comes from the SYNTHETIC in-memory service.

    Each endpoint is served the way the live one was observed to answer. Gaia@AIP: bare
    table names, the text ``0`` in a null id cell, booleans as ``true`` / ``false``. ESA:
    qualified table names, an empty null id cell, booleans as ``T`` / ``F``.
    """
    server = SyntheticTapServer(
        frozen,
        tables,
        frozen.endpoints[mirror],
        qualified_table_names=mirror == audit.PRIMARY_SERVICE_ID,
        faults=faults,
        null_id_zero=mirror == audit.MIRROR_SERVICE_ID,
        boolean_tf=mirror == audit.PRIMARY_SERVICE_ID,
    )
    virtual = VirtualTime()
    client = RateLimitedClient(
        server.open,
        allowed_prefixes=(frozen.endpoints[mirror],),
        rng=np.random.default_rng(np.random.SeedSequence([SYNTHETIC_SEED, 0x474149])),
        sleep=virtual.sleep,
        monotonic=virtual.monotonic,
    )
    service = TapService(
        frozen.endpoints[mirror], TAP_FORMAT[mirror], client, job_timeout=job_timeout
    )
    archive = Archive(
        frozen,
        mirror,
        service,
        Cache(None, frozen.binding(mirror, "rehearsal")),
        clock=clock or Clock(),
        code_git_sha="synthetic",
        **archive_options,
    )
    return archive, server, virtual


def rehearse(
    frozen: Frozen, tables: SyntheticTables, mirror: str = audit.PRIMARY_SERVICE_ID, **options: Any
) -> tuple[dict[str, Any], Archive, SyntheticTapServer]:
    """One complete SYNTHETIC pass: the rehearsal document, its archive and its server."""
    archive, server, _ = synthetic_archive(frozen, tables, mirror, **options)
    result = run_pipeline(frozen, archive)
    doc = assemble_overlay(
        frozen,
        result,
        archive,
        data_tier="synthetic_proxy",
        code_git_sha="synthetic",
        clock=archive.clock,
    )
    return doc, archive, server


# ===================================================================== dry run
def _file_digest(path: Path) -> str | None:
    """SHA-256 of a file, or None when it does not exist."""
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _snapshot(root: Path) -> set[str]:
    """Every file under the paths a run could write to (dry-run proof of zero writes)."""
    out: set[str] = set()
    for rel in ("data/catalogs", "data/cache", "data/surveys", "runs/gaia_dr4_audit"):
        base = root / rel
        if base.is_dir():
            out |= {
                f"{p.relative_to(root).as_posix()}:{p.stat().st_size}"
                for p in base.rglob("*")
                if p.is_file()
            }
    return out


def refusal_rehearsal(frozen: Frozen, tables: SyntheticTables) -> list[str]:
    """Every transport refusal, each on a fresh SYNTHETIC service. Returns report lines."""
    lines = []
    ids = [t.bridge_dr3_source_id for t in frozen.inputs.targets if t.bridge_dr3_source_id][:100]
    query_id = audit.QUERY_BRIDGE_FORWARD
    adql = id_adql(frozen, query_id, ids)
    for kind, expected in (
        ("overflow", "overflow"),
        ("error", "query_error"),
        ("missing_status", "missing_query_status"),
        ("unknown_status", "unknown_query_status"),
        ("truncated", "votable_incomplete"),
        ("count_mismatch", "row_count_mismatch"),
        ("job_error", "JobFailed"),
    ):
        archive, _, _ = synthetic_archive(
            frozen, tables, faults=[{"query_id": query_id, "kind": kind}]
        )
        try:
            archive.fetch(query_id, adql, len(ids))
        except BatchFailed as exc:
            if expected not in str(exc):
                raise RunnerError(f"{kind}: refused for the wrong reason ({exc})") from exc
            lines.append(f"{kind:<16} refused ({expected}); batch recorded as failed")
        else:
            raise RunnerError(f"the {kind} reply was accepted")
    # MAXREC is the reply's only row bound: a reply cut by it is OVERFLOW and refused.
    archive, server, _ = synthetic_archive(frozen, tables)
    raw = archive.service.run(adql, 3)
    cut = parse_votable(raw)
    if "overflow" not in reply_problems(cut, len(ids)) or len(cut.rows) != 3:
        raise RunnerError("a reply cut by MAXREC was not marked OVERFLOW")
    lines.append("MAXREC too small  the service marks OVERFLOW; refused")
    # Bisection above the row limit.
    archive, _, _ = synthetic_archive(frozen, tables, max_rows=40)
    replies = archive.fetch_keys(query_id, ids, lambda chunk: id_adql(frozen, query_id, chunk), 100)
    if len(replies) < 2 or sum(len(r.rows) for _, r in replies) < len(ids) - 5:
        raise RunnerError("the over-limit batch was not bisected")
    lines.append(
        f"row limit         {len(ids)}-id batch above 40 rows bisected into {len(replies)} "
        f"accepted batches ({len(archive.events)} bisections)"
    )
    # Bisection on a job timeout.
    archive, _, _ = synthetic_archive(
        frozen,
        tables,
        faults=[{"query_id": query_id, "kind": "timeout", "min_rows": 60, "times": 99}],
        job_timeout=30.0,
    )
    replies = archive.fetch_keys(query_id, ids, lambda chunk: id_adql(frozen, query_id, chunk), 100)
    lines.append(f"job timeout       timed-out batch bisected into {len(replies)} accepted batches")
    # Circuit breaker: three consecutive failed batches, then nothing more is sent.
    archive, server, _ = synthetic_archive(
        frozen,
        tables,
        faults=[{"query_id": query_id, "kind": "error", "times": 99}],
        id_batch=10,
    )
    try:
        archive.fetch_keys(query_id, ids, lambda chunk: id_adql(frozen, query_id, chunk), 10)
    except CircuitOpenError:
        sent = len(server.adql_log)
        with contextlib.suppress(CircuitOpenError):
            archive.fetch(query_id, id_adql(frozen, query_id, ids[:1]), 1)
        if len(server.adql_log) != sent or len(archive.batches) != BREAKER_THRESHOLD:
            raise RunnerError("the open breaker still sent a request") from None
        lines.append(
            f"circuit breaker   opened after {BREAKER_THRESHOLD} consecutive failed batches; "
            "nothing more was sent"
        )
    else:
        raise RunnerError("three failed batches did not open the breaker")
    # A full job queue (HTTP 400 "Too many active jobs") is saturation: retried, bounded.
    create = {"query_id": query_id, "stage": "create", "count": True}
    archive, server, _ = synthetic_archive(
        frozen, tables, faults=[{**create, "kind": "queue_full", "times": MAX_RETRIES}]
    )
    archive.fetch(query_id, adql, len(ids))
    retries = archive.service.client.retry_events
    if [e["reason"] for e in retries] != ["queue_full"] * MAX_RETRIES:
        raise RunnerError("a full job queue was not retried under the retry limit")
    lines.append(
        f"queue full        HTTP 400 'Too many active jobs' retried {len(retries)} times with "
        "seeded back-off, then accepted"
    )
    archive, server, _ = synthetic_archive(
        frozen, tables, faults=[{**create, "kind": "queue_full", "times": 99}]
    )
    try:
        archive.fetch(query_id, adql, len(ids))
    except BatchFailed as exc:
        if "job queue full" not in str(exc) or len(server.requests) != MAX_RETRIES + 1:
            raise RunnerError(f"a persistently full queue was mishandled ({exc})") from exc
        lines.append(
            f"queue still full  stopped after {MAX_RETRIES} retries; batch recorded as failed "
            "(counts toward the breaker)"
        )
    else:
        raise RunnerError("a persistently full job queue was accepted")
    # Any other HTTP 400 is a refusal: one request, no retry.
    archive, server, _ = synthetic_archive(
        frozen, tables, faults=[{**create, "kind": "bad_request"}]
    )
    try:
        archive.fetch(query_id, adql, len(ids))
    except BatchFailed:
        if len(server.requests) != 1 or archive.service.client.retry_events:
            raise RunnerError("a generic HTTP 400 was retried") from None
        lines.append("generic 400       refused on the first attempt; not retried")
    else:
        raise RunnerError("a generic HTTP 400 was accepted")
    return lines


def dry_run(args: argparse.Namespace) -> int:
    root = ROOT
    before = _snapshot(root)
    overlay_before = _file_digest(root / GAIA_DR4_OVERLAY_PATH)
    print(f"DRY RUN (offline): {JOB_ID}")
    frozen = load_frozen(root)
    inputs = frozen.inputs
    print("[1/7] mission registry and locked inputs")
    print(f"      spec.json  sha256 {frozen.spec_sha256}  OK (fixed catalog, no sky draw)")
    print(f"      {frozen.n_pins} of 2 pinned inputs verified:")
    print(f"        {inputs.catalog_path}  sha256 {inputs.catalog_sha256[:16]}...")
    print(f"        {inputs.overlay_path}  sha256 {inputs.overlay_sha256[:16]}...")

    n_bridge = sum(t.bridge_dr3_source_id is not None for t in inputs.targets)
    n_supplied = sum(t.bridge_id_origin == "known_two_parameter_dr3" for t in inputs.targets)
    print("[2/7] targets (the locked catalog is read, never written)")
    print(
        f"      {len(inputs.targets)} distinct targets; {inputs.n_corrections} pointing "
        f"corrections applied in memory; {n_bridge} bridge by Gaia DR3 id "
        f"({n_supplied} known two-parameter ids from the spec), "
        f"{len(inputs.targets) - n_bridge} by position"
    )
    print(
        f"      {len(inputs.sentinels)} sentinels pre-registered by the spec: "
        f"{', '.join(s.target_name for s in inputs.sentinels)}"
    )

    print("[3/7] frozen ADQL templates and endpoints")
    for line in validate_templates(frozen):
        print(f"      OK  {line}")
    for service_id, url in sorted(frozen.endpoints.items()):
        print(f"      endpoint {service_id}: {url} (FORMAT {TAP_FORMAT[service_id]})")

    print("[4/7] SYNTHETIC pipeline on an in-memory asynchronous TAP service (synthetic_proxy)")
    tables = SyntheticTables(frozen)
    archive, server, virtual = synthetic_archive(frozen, tables)
    result = run_pipeline(frozen, archive, progress=print)
    doc = assemble_overlay(
        frozen,
        result,
        archive,
        data_tier="synthetic_proxy",
        code_git_sha="synthetic",
        clock=Clock(),
    )
    n_count = sum(q.startswith(COUNT_HEAD) for q in server.adql_log)
    print(
        f"      {len(archive.batches)} batches, all accepted under ruling v0.3.0-P4; "
        f"{server.n_created} async jobs ({n_count} COUNT(*) twins), {server.n_deleted} deleted, "
        f"at most {server.max_live_jobs} alive at once; {len(server.requests)} requests, "
        f"{virtual.now:,.0f} s of spacing skipped by the virtual clock"
    )
    if server.max_live_jobs != 1 or server.n_created != server.n_deleted:
        raise RunnerError("more than one job was alive at once, or a job was left behind")
    if any(re.search(r"\bTOP\b", q, re.IGNORECASE) for q in server.adql_log):
        raise RunnerError("a query used TOP")

    print("[5/7] rehearsal document: overlay schema, offline recomputation, size")
    _, detail = check_document(frozen, doc)
    recomputed = audit.recompute_gaia_dr4_overlay(doc)
    if audit.overlay_mismatches(doc, recomputed):
        raise RunnerError("the rehearsal document disagrees with its own recomputation")
    size = len(audit.overlay_bytes(doc))
    if size > frozen.output_max_bytes:
        raise RunnerError(f"the rehearsal document is {size} bytes: above the frozen bound")
    print(
        f"      {size:,} bytes (frozen bound {frozen.output_max_bytes:,}, < 5 MB); "
        "content_sha256 recomputed"
    )
    print(f"      {detail}")
    summary = doc["summary"]
    for key in ("stage_a_topology", "resolution_stage", "outcome_class", "dr4_basis"):
        print(f"      {key}: " + ", ".join(f"{k} {v}" for k, v in summary[key].items()))
    by_name = {t["target_name"]: t for t in doc["targets"]}
    print("      scripted cases (SYNTHETIC rows; chosen by catalog position, not by name):")
    for case, name in tables.cases.items():
        record = by_name[name]
        print(
            f"        {case:<30}{name:<12}{record['identity']['identity_status']:<16}"
            f"{record['result']['outcome_class']}"
        )
    print("      sentinel table (SYNTHETIC: says nothing about the real stars):")
    for row in doc["sentinels"]:
        ratio = row["eirp_ratio_dr4_vs_baseline"]
        print(
            f"        {row['target_name']:<11}{row['role']:<24}{row['outcome_class']:<22}"
            f"{row['verdict']:<28}{'-' if ratio is None else f'{ratio:.4g}'}"
        )

    print("[6/7] fail-closed transport rehearsal")
    for line in refusal_rehearsal(frozen, tables):
        print(f"      OK  {line}")

    print("[7/7] mirror verification and promotion gate")
    mirror_doc, _, mirror_server = rehearse(frozen, tables, audit.MIRROR_SERVICE_ID)
    report = verification_report(doc, mirror_doc, clock=Clock())
    if not report["identical"]:
        raise RunnerError(f"the two SYNTHETIC mirrors disagree: {report['differences'][:3]}")
    print(
        f"      OK  {report['verifier_mirror']} re-query (unqualified table names, separate "
        f"cache) identical: {report['n_targets_compared']} targets compared"
    )
    if mirror_server.n_null_ids_as_zero == 0 or server.n_null_ids_as_zero != 0:
        raise RunnerError("the mirror rehearsal did not exercise the null-id zero sentinel")
    print(
        f"      OK  null ids: the mirror wrote {mirror_server.n_null_ids_as_zero:,} null id "
        "cells as the text 0 (Gaia@AIP), the primary left them empty; both decode to null"
    )
    if server.n_booleans_as_tf == 0 or mirror_server.n_booleans_as_tf != 0:
        raise RunnerError("the rehearsal did not exercise the two boolean spellings")
    print(
        f"      OK  booleans: the primary wrote {server.n_booleans_as_tf:,} boolean cells as "
        "T / F (ESA), the mirror as true / false (Gaia@AIP); both store true / false"
    )
    _, problems = promotion_problems(frozen, audit.overlay_bytes(doc))
    if not any("synthetic rehearsal never is" in p for p in problems):
        raise RunnerError("the promotion gate did not refuse the synthetic rehearsal")
    print("      OK  promotion refuses the rehearsal: " + "; ".join(problems))

    if _snapshot(root) != before:
        raise RunnerError("the dry run changed a file in the repository")
    # v0.3.0e: a promoted overlay may exist (it is locked); a rehearsal never writes it.
    if _file_digest(root / GAIA_DR4_OVERLAY_PATH) != overlay_before:
        raise RunnerError(f"the dry run changed {GAIA_DR4_OVERLAY_PATH}")
    print("DRY RUN PASSED: no network request, nothing written to the repository")
    return EXIT_OK


# ==================================================================== live run
def require_clean(root: Path) -> str:
    """The commit a live run records, or a refusal."""
    sha, _ = git_state(root)
    if _GIT_SHA_RE.fullmatch(sha or "") is None:
        raise RunnerError(
            f"git_sha is {sha!r}: a live run records the exact commit that produced it. "
            "Commit or stash local changes first"
        )
    return sha


def esa_login(opener: Opener, env: Mapping[str, str]) -> bool:
    """Log in to the ESA archive when both environment variables are set.

    Returns whether a session was opened. The credentials are read here and nowhere else;
    they are never printed, logged or returned, and a failure says only that it failed.
    """
    user, password = env.get(ENV_USER), env.get(ENV_PASSWORD)
    if not user or not password:
        return False
    body = urllib.parse.urlencode({"username": user, "password": password}).encode("utf-8")
    try:
        reply = opener("POST", ESA_LOGIN_URL, body)
    except HttpFailure as exc:
        raise RunnerError(
            f"the ESA archive login failed (HTTP {exc.status or 'no reply'}); the credentials "
            f"come only from {ENV_USER} / {ENV_PASSWORD}"
        ) from None
    if reply.status not in (200, 204, 302, 303):
        raise RunnerError(f"the ESA archive login answered HTTP {reply.status}")
    return True


def live_archive(
    frozen: Frozen, mirror: str, cache_dir: Path, role: str, args: argparse.Namespace, sha: str
) -> tuple[Archive, RateLimitedClient, bool, Opener]:
    cache = Cache(check_cache_root(cache_dir, frozen.root), frozen.binding(mirror, role))
    jar = http.cookiejar.CookieJar()
    opener = urllib_opener(jar)
    authenticated = mirror == audit.PRIMARY_SERVICE_ID and esa_login(opener, os.environ)
    client = RateLimitedClient(
        opener,
        allowed_prefixes=(frozen.endpoints[mirror],),
        rng=np.random.default_rng(np.random.SeedSequence([args.jitter_seed, 0x474149])),
        sleep=time.sleep,
        monotonic=time.monotonic,
        min_interval=args.min_interval,
        log=print,
    )
    service = TapService(frozen.endpoints[mirror], TAP_FORMAT[mirror], client)
    archive = Archive(
        frozen,
        mirror,
        service,
        cache,
        clock=Clock(),
        code_git_sha=sha,
        max_new_batches=args.max_batches,
        id_batch=args.id_batch_size,
        pos_batch=args.pos_batch_size,
        progress=print,
    )
    return archive, client, authenticated, opener


def _rel(path: Path, root: Path = ROOT) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _stamp() -> str:
    now = datetime.now(UTC)
    return f"{now:%Y%m%dT%H%M%S}{now.microsecond // 1000:03d}Z"


def _write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:  # never overwrites
        handle.write(data)


def _live_pass(
    frozen: Frozen, archive: Archive, opener: Opener, authenticated: bool
) -> tuple[RunResult | None, str | None]:
    """One live pass: ``(result, None)`` or ``(None, why it stopped)``."""
    try:
        return run_pipeline(frozen, archive, progress=print), None
    except RunnerError as exc:
        print(f"STOPPED: {type(exc).__name__}: {exc}")
        if isinstance(exc, RunIncomplete):
            print(
                "      No overlay is assembled and no address is rotated. The cache keeps every "
                "accepted reply; re-run the same command later to resume from it."
            )
        else:
            print(
                "      No overlay is assembled. This is not a rate limit: the archive answered "
                "something the frozen spec does not describe. Read the message before re-running."
            )
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        if authenticated:
            with contextlib.suppress(HttpFailure, RunnerError):
                opener("POST", ESA_LOGOUT_URL, b"")


def _receipt(
    frozen: Frozen, archive: Archive, client: RateLimitedClient, sha: str, **extra: Any
) -> dict[str, Any]:
    return {
        "job_id": JOB_ID,
        "mission_spec_sha256": frozen.spec_sha256,
        "mirror": archive.mirror,
        "code_git_sha": sha,
        "n_batches_new": archive.n_new,
        "n_batches_from_cache": archive.n_cached,
        "n_http_requests": dict(client.n_requests),
        "http_retries": list(client.retry_events),
        "batches": archive.batches,
        "events": archive.events,
        "written_at_utc": Clock()(),
        **extra,
    }


def live_fetch(args: argparse.Namespace) -> int:
    root = ROOT
    sha = require_clean(root)
    frozen = load_frozen(root)
    mirror = MIRRORS[args.mirror or "esa"]
    cache_dir = args.cache_dir or CACHE_DIR / mirror
    print(f"LIVE FETCH: {JOB_ID} on {mirror} ({frozen.endpoints[mirror]}), commit {sha[:12]}")
    archive, client, authenticated, opener = live_archive(
        frozen, mirror, cache_dir, "primary", args, sha
    )
    print(f"      archive login: {'session opened' if authenticated else 'anonymous'}")
    result, stopped = _live_pass(frozen, archive, opener, authenticated)
    stamp = _stamp()
    receipt_path = RUNS_DIR / f"receipt_{mirror}_{stamp}.json"
    if result is None:
        receipt = _receipt(
            frozen,
            archive,
            client,
            sha,
            status="incomplete",
            reason=stopped,
            authenticated=authenticated,
            candidate_path=None,
        )
        _write_new(receipt_path, (json.dumps(receipt, indent=1) + "\n").encode())
        print(f"receipt (incomplete): {receipt_path}")
        return EXIT_STOPPED
    doc = assemble_overlay(
        frozen, result, archive, data_tier="reproduced_archive", code_git_sha=sha, clock=Clock()
    )
    _, detail = check_document(frozen, doc)
    candidate_path = RUNS_DIR / f"candidate_{mirror}_{stamp}.json"
    _write_new(candidate_path, audit.overlay_bytes(doc))
    receipt = _receipt(
        frozen,
        archive,
        client,
        sha,
        status="complete",
        reason=None,
        authenticated=authenticated,
        candidate_path=_rel(candidate_path, root),
        candidate_content_sha256=doc["content_sha256"],
    )
    _write_new(receipt_path, (json.dumps(receipt, indent=1) + "\n").encode())
    print(f"candidate overlay: {candidate_path}")
    print(f"receipt:           {receipt_path}")
    print(f"      {detail}")
    print("Next: --verify-mirror --candidate <candidate>, then --promote-from <candidate>.")
    return EXIT_OK


def verify_mirror(args: argparse.Namespace) -> int:
    root = ROOT
    if args.candidate is None:
        raise RunnerError("--verify-mirror needs --candidate <candidate overlay>")
    sha = require_clean(root)
    frozen = load_frozen(root)
    subject = json.loads(Path(args.candidate).read_bytes())
    check_document(frozen, subject)
    other = next(m for m in MIRRORS.values() if m != subject["primary_mirror"])
    mirror = MIRRORS[args.mirror] if args.mirror else other
    if mirror == subject["primary_mirror"]:
        raise RunnerError("a mirror does not verify itself: choose the other mirror")
    cache_dir = args.cache_dir or VERIFIER_CACHE_DIR / mirror
    if cache_dir.resolve() == (CACHE_DIR / subject["primary_mirror"]).resolve():
        raise RunnerError("the verifier never shares the primary run's cache")
    print(f"LIVE MIRROR VERIFICATION: {JOB_ID} on {mirror} against {args.candidate}")
    archive, _client, authenticated, opener = live_archive(
        frozen, mirror, cache_dir, "verifier", args, sha
    )
    result, stopped = _live_pass(frozen, archive, opener, authenticated)
    if result is None:
        print(f"no verification report is written ({stopped})")
        return EXIT_STOPPED
    doc = assemble_overlay(
        frozen, result, archive, data_tier="reproduced_archive", code_git_sha=sha, clock=Clock()
    )
    report = verification_report(subject, doc, clock=Clock())
    path = RUNS_DIR / f"mirror_verification_{mirror}_{_stamp()}.json"
    _write_new(path, (json.dumps(report, indent=1, sort_keys=True) + "\n").encode())
    print(f"verification report: {path}")
    print(
        f"      identical: {report['identical']} ({report['n_identity_differences']} identity, "
        f"{report['n_astrometry_differences']} astrometry, "
        f"{report['n_batch_count_differences']} row-count difference(s))"
    )
    for line in report["differences"][:10]:
        print(f"      - {line}")
    return EXIT_OK if report["identical"] else EXIT_STOPPED


# ========================================================================= CLI
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"Opt-in runner for {JOB_ID}.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="100%% offline rehearsal.")
    mode.add_argument("--fetch", action="store_true", help="LIVE run on one mirror.")
    mode.add_argument(
        "--verify-mirror", action="store_true", help="LIVE re-query on the other mirror."
    )
    mode.add_argument("--promote-from", type=Path, metavar="CANDIDATE", help="Promote a candidate.")
    parser.add_argument(
        "--mirror", choices=sorted(MIRRORS), help="esa (default for --fetch) or aip."
    )
    parser.add_argument("--candidate", type=Path, help="--verify-mirror: the candidate overlay.")
    parser.add_argument(
        "--verification", type=Path, help="--promote-from: a passing mirror report."
    )
    parser.add_argument("--max-batches", type=int, help="--fetch: stop after N new batches.")
    parser.add_argument("--id-batch-size", type=int, default=DEFAULT_ID_BATCH)
    parser.add_argument("--pos-batch-size", type=int, default=DEFAULT_POS_BATCH)
    parser.add_argument("--cache-dir", type=Path, help="Cache directory (default data/cache/...).")
    parser.add_argument(
        "--min-interval",
        type=float,
        default=DEFAULT_MIN_INTERVAL_S,
        help="Seconds between requests to one endpoint (default %(default)s; never below it).",
    )
    parser.add_argument("--jitter-seed", type=int, default=0, help="Seed of the retry jitter.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.min_interval < DEFAULT_MIN_INTERVAL_S:
        print(f"REFUSED: --min-interval is never below {DEFAULT_MIN_INTERVAL_S:g} s")
        return EXIT_REFUSED
    if (
        not 1 <= args.id_batch_size <= DEFAULT_ID_BATCH
        or not 1 <= args.pos_batch_size <= DEFAULT_POS_BATCH
    ):
        print(
            f"REFUSED: batch sizes are at most the frozen {DEFAULT_ID_BATCH} ids and "
            f"{DEFAULT_POS_BATCH} cones"
        )
        return EXIT_REFUSED
    if args.max_batches is not None and args.max_batches < 1:
        print("REFUSED: --max-batches must be at least 1")
        return EXIT_REFUSED
    try:
        if args.dry_run:
            return dry_run(args)
        if args.fetch:
            return live_fetch(args)
        if args.verify_mirror:
            return verify_mirror(args)
        return promote(args.promote_from, verification=args.verification)
    except (FermiDeskError, ValidationError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"REFUSED: {type(exc).__name__}: {str(exc)[:600]}")
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
